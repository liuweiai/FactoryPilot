from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from typing import Any

from celery import Celery, Task
from celery.signals import worker_process_shutdown, worker_shutdown

from .config import Settings, get_settings
from .durable_tasks import RunBusy, RunLeaseLost, now_ms


def create_celery_app(settings: Settings | None = None) -> Celery:
    settings = settings or get_settings()
    broker = settings.celery_broker_url or settings.redis_url
    backend = settings.celery_result_backend or broker
    application = Celery("factorypilot", broker=broker, backend=backend)
    application.conf.update(
        task_default_queue=settings.celery_queue,
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        broker_connection_retry_on_startup=True,
        result_expires=3600,
        task_track_started=True,
        task_ignore_result=True,
        task_time_limit=settings.celery_task_timeout_seconds,
        task_soft_time_limit=max(30, settings.celery_task_timeout_seconds - 15),
        task_publish_retry=False,
        broker_connection_timeout=3,
        broker_transport_options={"socket_connect_timeout": 3, "socket_timeout": 3},
    )
    return application


celery_app = create_celery_app()


@lru_cache(maxsize=1)
def get_worker_service():
    # Imported lazily so every Celery worker process owns its DB/checkpoint clients.
    from .service import AgentService

    return AgentService(get_settings())


class DurableRunTask(Task):
    # Operational busy retries are not business failures. The durable SQL row
    # owns the separate failure budget, surviving redelivery and worker loss.
    max_retries = None
    acks_late = True
    reject_on_worker_lost = True


@celery_app.task(base=DurableRunTask, bind=True, name="factorypilot.run.start")
def start_run_task(self, run_id: str) -> dict[str, Any]:
    service = get_worker_service()
    try:
        service.start_run(run_id, propagate_transient=True)
    except RunBusy as exc:
        raise self.retry(exc=exc, countdown=exc.retry_after, max_retries=None) from exc
    except RunLeaseLost as exc:
        raise self.retry(exc=exc, countdown=2, max_retries=None) from exc
    except Exception as exc:
        if (service.database.get_run_status(run_id) or {}).get("status") == "failed":
            raise
        task = service.database.task(run_id, "START") or {}
        delay = max(1, (task.get("available_at", now_ms()) - now_ms()) / 1000)
        raise self.retry(exc=exc, countdown=min(60, delay), max_retries=None) from exc
    run = service.database.get_run_status(run_id) or {}
    return {"run_id": run_id, "status": run.get("status", "unknown")}


@celery_app.task(base=DurableRunTask, bind=True, name="factorypilot.run.resume")
def resume_run_task(self, run_id: str, approval_json: str) -> dict[str, Any]:
    service = get_worker_service()
    approval = json.loads(approval_json)
    try:
        service.resume_run(run_id, approval, propagate_transient=True)
    except RunBusy as exc:
        raise self.retry(exc=exc, countdown=exc.retry_after, max_retries=None) from exc
    except RunLeaseLost as exc:
        raise self.retry(exc=exc, countdown=2, max_retries=None) from exc
    except Exception as exc:
        if (service.database.get_run_status(run_id) or {}).get("status") == "failed":
            raise
        task = service.database.task(run_id, "RESUME") or {}
        delay = max(1, (task.get("available_at", now_ms()) - now_ms()) / 1000)
        raise self.retry(exc=exc, countdown=min(60, delay), max_retries=None) from exc
    run = service.database.get_run_status(run_id) or {}
    return {"run_id": run_id, "status": run.get("status", "unknown")}


class TaskDispatcher:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.distributed = settings.task_queue_backend == "celery"
        self.stop = threading.Event()
        self.wakeup = threading.Event()
        self.thread = None
        self.pool = None
        self.slots = threading.BoundedSemaphore(settings.local_task_workers)
        self.dispatch_lock = threading.Lock()

    def start(self, service) -> None:
        if not self.distributed:
            self.pool = ThreadPoolExecutor(max_workers=self.settings.local_task_workers, thread_name_prefix="agent-local")

        def loop():
            while not self.stop.is_set():
                self.wakeup.clear()
                try:
                    self.dispatch_once(service)
                except Exception:
                    logging.getLogger(__name__).warning("Durable dispatch poll failed; will retry")
                self.wakeup.wait(self.settings.task_dispatch_poll_seconds)

        self.thread = threading.Thread(target=loop, name="agent-dispatch", daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        self.wakeup.set()
        if self.thread:
            self.thread.join(timeout=15)
        if self.pool:
            self.pool.shutdown(wait=True, cancel_futures=True)

    def dispatch_once(self, service):
        if not self.dispatch_lock.acquire(blocking=False):
            return
        reserved = 0
        try:
            service.database.recover_tasks(self.settings.task_recovery_seconds)
            if not self.distributed:
                if self.pool is None:
                    self.pool = ThreadPoolExecutor(max_workers=self.settings.local_task_workers, thread_name_prefix="agent-local")
                while reserved < self.settings.local_task_workers and self.slots.acquire(blocking=False):
                    reserved += 1
                if not reserved:
                    return
            tasks = service.database.claim_publications(20 if self.distributed else reserved,
                                                       self.settings.task_dispatch_lease_seconds)
            if not self.distributed:
                for _ in range(reserved - len(tasks)):
                    self.slots.release()
                reserved = len(tasks)
            for index, task in enumerate(tasks):
                try:
                    if self.distributed:
                        arguments = [task["run_id"]]
                        if task["kind"] == "RESUME":
                            arguments.append(task["approval_json"])
                        celery_app.send_task("factorypilot.run." + task["kind"].lower(), args=arguments,
                                             queue=self.settings.celery_queue, task_id=task["task_id"], ignore_result=True)
                    else:
                        self.pool.submit(self._run_local, service, task)
                        reserved -= 1
                    service.database.publication_result(task, True, self.settings.task_recovery_seconds)
                except Exception as exc:
                    service.database.publication_result(task, False, self.settings.task_recovery_seconds, exc)
                    # Do not spend one connection timeout for every queued job while
                    # the broker is down. The unattempted claims remain retryable.
                    if self.distributed:
                        for remaining in tasks[index + 1:]:
                            service.database.publication_result(remaining, False, self.settings.task_recovery_seconds, exc)
                        break
        finally:
            for _ in range(reserved):
                self.slots.release()
            self.dispatch_lock.release()

    def _run_local(self, service, task):
        try:
            if task["kind"] == "START":
                service.start_run(task["run_id"], propagate_transient=True)
            else:
                service.resume_run(task["run_id"], json.loads(task["approval_json"]), propagate_transient=True)
        except RunBusy as exc:
            service.database.execute(
                "UPDATE agent_tasks SET status='PENDING',available_at=?,publish_owner=NULL,publish_lease_until=0 "
                "WHERE task_id=? AND status IN ('SENDING','SENT')",
                (now_ms() + int(exc.retry_after * 1000), task["task_id"]),
            )
        except Exception:
            logging.getLogger(__name__).warning("Local task interrupted; durable recovery retains its state")
        finally:
            self.slots.release()

    def enqueue_start(self, run_id: str, background_tasks, local_service) -> str:
        task_id = f"run-start-{run_id}"
        if local_service is not None:
            # The request only signals the lifespan publisher; no broker I/O is
            # attached to either the response or its BackgroundTasks completion.
            self.wakeup.set()
            return task_id
        if self.distributed:
            celery_app.send_task(
                "factorypilot.run.start",
                args=[run_id],
                queue=self.settings.celery_queue,
                task_id=task_id,
            )
        else:
            background_tasks.add_task(local_service.start_run, run_id)
        return task_id

    def enqueue_resume(
        self, run_id: str, approval: dict[str, Any], background_tasks, local_service
    ) -> str:
        approval_id = str(approval.get("approval_id", "unknown"))
        task_id = f"run-resume-{run_id}-{approval_id}"
        if local_service is not None:
            self.wakeup.set()
            return task_id
        if self.distributed:
            celery_app.send_task(
                "factorypilot.run.resume",
                args=[run_id, json.dumps(approval, ensure_ascii=False)],
                queue=self.settings.celery_queue,
                task_id=task_id,
            )
        else:
            background_tasks.add_task(local_service.resume_run, run_id, approval)
        return task_id


def worker_main() -> None:
    celery_app.worker_main(
        ["worker", "--loglevel=INFO", "--queues", get_settings().celery_queue]
    )


@worker_process_shutdown.connect
@worker_shutdown.connect
def close_worker_service(**_kwargs):
    if get_worker_service.cache_info().currsize:
        get_worker_service().close()
        get_worker_service.cache_clear()
