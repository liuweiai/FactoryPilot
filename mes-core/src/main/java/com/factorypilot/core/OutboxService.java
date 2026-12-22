package com.factorypilot.core;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.ObjectMapper;
import io.micrometer.core.instrument.Counter;
import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.Timer;
import jakarta.annotation.PreDestroy;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import org.springframework.web.client.RestClientResponseException;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.Semaphore;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import static com.factorypilot.core.Models.*;

/** Bounded dispatch across aggregates, with per-order sequence and lease fencing. */
@Service
public class OutboxService {
    private static final Logger LOG = LoggerFactory.getLogger(OutboxService.class);
    private final JdbcTemplate jdbc;
    private final ObjectMapper json;
    private final AgentClient agent;
    private final MeterRegistry metrics;
    private final PaginationPolicy pagination;
    private final boolean enabled;
    private final int maxAttempts;
    private final int workers;
    private final int batchSize;
    private final int shutdownSeconds;
    private final long leaseMillis;
    private final Semaphore capacity;
    private final ThreadPoolExecutor executor;
    private final AtomicBoolean accepting = new AtomicBoolean(true);
    private final Counter capacityRejected;
    private final Counter executorRejected;
    private final Timer batchDuration;
    private final Timer deliveryDuration;

    public OutboxService(
            JdbcTemplate jdbc, ObjectMapper json, AgentClient agent, MeterRegistry metrics,
            PaginationPolicy pagination,
            @Value("${factorypilot.outbox.enabled}") boolean enabled,
            @Value("${factorypilot.outbox.max-attempts}") int maxAttempts,
            @Value("${factorypilot.outbox.lease-seconds}") long leaseSeconds,
            @Value("${factorypilot.outbox.workers:4}") int workers,
            @Value("${factorypilot.outbox.batch-size:20}") int batchSize,
            @Value("${factorypilot.outbox.shutdown-seconds:10}") int shutdownSeconds) {
        if (maxAttempts < 1 || maxAttempts > 100 || leaseSeconds < 10 || leaseSeconds > 3600
                || workers < 1 || workers > 32 || batchSize < 1 || batchSize > 1000
                || shutdownSeconds < 1 || shutdownSeconds > 60) {
            throw new IllegalArgumentException("Invalid outbox worker, batch, attempt or lease policy");
        }
        this.jdbc = jdbc;
        this.json = json;
        this.agent = agent;
        this.metrics = metrics;
        this.pagination = pagination;
        this.enabled = enabled;
        this.maxAttempts = maxAttempts;
        this.workers = workers;
        this.batchSize = batchSize;
        this.shutdownSeconds = shutdownSeconds;
        this.leaseMillis = leaseSeconds * 1000;
        this.capacity = new Semaphore(workers);
        AtomicInteger sequence = new AtomicInteger();
        this.executor = new ThreadPoolExecutor(
                workers, workers, 0, TimeUnit.MILLISECONDS, new ArrayBlockingQueue<>(workers),
                task -> {
                    Thread thread = new Thread(task, "mes-outbox-" + sequence.incrementAndGet());
                    thread.setDaemon(false);
                    return thread;
                }, new ThreadPoolExecutor.AbortPolicy());
        capacityRejected = metrics.counter("mes.outbox.rejected", "reason", "capacity");
        executorRejected = metrics.counter("mes.outbox.rejected", "reason", "shutdown");
        batchDuration = metrics.timer("mes.outbox.batch.duration");
        deliveryDuration = metrics.timer("mes.outbox.delivery.duration");
        metrics.gauge("mes.outbox.active", executor, ThreadPoolExecutor::getActiveCount);
        metrics.gauge("mes.outbox.reserved", capacity, slots -> workers - slots.availablePermits());
        metrics.gauge("mes.outbox.pending", jdbc, database -> database.queryForObject(
                "SELECT COUNT(*) FROM mes_outbox WHERE status IN ('PENDING','RETRY','IN_FLIGHT')", Long.class));
        metrics.gauge("mes.outbox.oldest.pending.seconds", this, OutboxService::oldestPendingSeconds);
    }

    public void append(WorkOrder order, String eventType) {
        append(order.id(), order.version(), eventType, order, System.currentTimeMillis());
    }

    void append(String orderId, long version, String eventType, Object payload, long now) {
        try {
            jdbc.update("""
                    INSERT INTO mes_outbox
                        (id,aggregate_id,aggregate_version,event_type,payload,status,
                         attempts,available_at,lease_until,created_at)
                    VALUES(?,?,?,?,?,'PENDING',0,?,0,?)
                    """, UUID.randomUUID().toString(), orderId, version, eventType,
                    json.writeValueAsString(payload), now, now);
        } catch (JsonProcessingException exception) {
            throw new IllegalStateException("Unable to serialize outbox event", exception);
        }
    }

    @Scheduled(fixedDelayString = "${factorypilot.outbox.poll-ms}")
    public void scheduledDispatch() {
        if (enabled && accepting.get()) {
            dispatchOnce();
        }
    }

    /**
     * Polling only scans/submits bounded work. Reserve capacity before submission;
     * acquire the DB lease inside the running worker, never while waiting in queue.
     */
    public synchronized void dispatchOnce() {
        if (!accepting.get()) {
            return;
        }
        Timer.Sample sample = Timer.start(metrics);
        try {
            long now = System.currentTimeMillis();
            jdbc.update("""
                    UPDATE mes_outbox SET status='DEAD',lease_owner=NULL,
                        last_error='Lease expired after final attempt'
                    WHERE status='IN_FLIGHT' AND lease_until<=? AND attempts>=?
                    """, now, maxAttempts);
            List<String> candidates = jdbc.queryForList("""
                    SELECT o.id FROM mes_outbox o
                    WHERE o.attempts<? AND
                      ((o.status IN ('PENDING','RETRY') AND o.available_at<=?)
                        OR (o.status='IN_FLIGHT' AND o.lease_until<=?))
                      AND NOT EXISTS (
                        SELECT 1 FROM mes_outbox prior
                        WHERE prior.aggregate_id=o.aggregate_id
                          AND prior.aggregate_version<o.aggregate_version
                          AND prior.status<>'DELIVERED')
                    ORDER BY o.created_at,o.id LIMIT ?
                    """, String.class, maxAttempts, now, now, batchSize);
            for (String id : candidates) {
                if (!capacity.tryAcquire()) {
                    capacityRejected.increment();
                    break;
                }
                DeliveryTask task = new DeliveryTask(id);
                try {
                    executor.execute(task);
                } catch (RejectedExecutionException exception) {
                    task.releaseCapacity();
                    executorRejected.increment();
                    break;
                }
            }
        } finally {
            sample.stop(batchDuration);
        }
    }

    private final class DeliveryTask implements Runnable {
        private final String id;
        private final AtomicBoolean released = new AtomicBoolean();

        private DeliveryTask(String id) {
            this.id = id;
        }

        @Override
        public void run() {
            try {
                if (accepting.get()) {
                    claimAndDeliver(id);
                }
            } catch (RuntimeException exception) {
                // A DB outage after claim leaves a recoverable expiring lease.
                LOG.warn("Outbox interrupted eventId={} failureType={}",
                        id, exception.getClass().getSimpleName());
            } finally {
                releaseCapacity();
            }
        }

        private void releaseCapacity() {
            if (released.compareAndSet(false, true)) {
                capacity.release();
            }
        }
    }

    private void claimAndDeliver(String id) {
        long now = System.currentTimeMillis();
        String owner = UUID.randomUUID().toString();
        int claimed = jdbc.update("""
                UPDATE mes_outbox SET status='IN_FLIGHT',attempts=attempts+1,
                    lease_owner=?,lease_until=?
                WHERE id=? AND attempts<? AND
                    ((status IN ('PENDING','RETRY') AND available_at<=?)
                      OR (status='IN_FLIGHT' AND lease_until<=?))
                """, owner, now + leaseMillis, id, maxAttempts, now, now);
        if (claimed != 1) {
            return;
        }
        Timer.Sample sample = Timer.start(metrics);
        int attempts = 1;
        try {
            var row = jdbc.queryForMap("SELECT * FROM mes_outbox WHERE id=?", id);
            attempts = ((Number) row.get("attempts")).intValue();
            OutboxEvent event = new OutboxEvent(
                    id, (String) row.get("aggregate_id"), (String) row.get("event_type"),
                    json.readTree((String) row.get("payload")),
                    Instant.ofEpochMilli(((Number) row.get("created_at")).longValue()));
            agent.deliver(event);
            int acknowledged = jdbc.update("""
                    UPDATE mes_outbox SET status='DELIVERED',delivered_at=?,
                        lease_owner=NULL,lease_until=0,last_error=NULL
                    WHERE id=? AND status='IN_FLIGHT' AND lease_owner=?
                    """, System.currentTimeMillis(), id, owner);
            if (acknowledged == 1) {
                metrics.counter("mes.outbox.delivered").increment();
            }
        } catch (Exception exception) {
            // Never persist remote headers or response bodies containing business data.
            String error = exception instanceof RestClientResponseException http
                    ? "HTTP_" + http.getStatusCode().value() : exception.getClass().getSimpleName();
            long delay = Math.min(300_000L, 1000L << Math.min(attempts, 8));
            int changed = jdbc.update("""
                    UPDATE mes_outbox SET status=CASE WHEN attempts>=? THEN 'DEAD' ELSE 'RETRY' END,
                        available_at=?,lease_owner=NULL,lease_until=0,last_error=?
                    WHERE id=? AND status='IN_FLIGHT' AND lease_owner=?
                    """, maxAttempts, System.currentTimeMillis() + delay, error, id, owner);
            if (changed == 1) {
                metrics.counter("mes.outbox.failures").increment();
            }
        } finally {
            sample.stop(deliveryDuration);
        }
    }

    /** Controlled test/shutdown helper; polling never waits for remote delivery. */
    public boolean awaitIdle(Duration timeout) throws InterruptedException {
        boolean idle = capacity.tryAcquire(workers, timeout.toMillis(), TimeUnit.MILLISECONDS);
        if (idle) {
            capacity.release(workers);
        }
        return idle;
    }

    public Page<OutboxItem> list(int page, int size) {
        long offset = pagination.offset(page, size);
        List<OutboxItem> rows = jdbc.query("""
                SELECT id,aggregate_id,event_type,status,attempts,available_at,
                    lease_until,last_error,created_at,delivered_at
                FROM mes_outbox ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?
                """, (row, index) -> new OutboxItem(
                row.getString("id"), row.getString("aggregate_id"), row.getString("event_type"),
                row.getString("status"), row.getInt("attempts"),
                Instant.ofEpochMilli(row.getLong("available_at")),
                Instant.ofEpochMilli(row.getLong("lease_until")), row.getString("last_error"),
                Instant.ofEpochMilli(row.getLong("created_at")),
                row.getObject("delivered_at") == null ? null : Instant.ofEpochMilli(row.getLong("delivered_at"))),
                size, offset);
        Long count = jdbc.queryForObject("SELECT COUNT(*) FROM mes_outbox", Long.class);
        return new Page<>(rows, count == null ? 0 : count, page, size);
    }

    public void retry(String id) {
        int changed = jdbc.update("""
                UPDATE mes_outbox SET status='PENDING',attempts=0,available_at=?,
                    lease_owner=NULL,lease_until=0,last_error=NULL
                WHERE id=? AND status='DEAD'
                """, System.currentTimeMillis(), id);
        if (changed != 1) {
            throw BusinessException.conflict("Only DEAD events can be manually retried");
        }
    }

    private double oldestPendingSeconds() {
        Long oldest = jdbc.queryForObject(
                "SELECT MIN(created_at) FROM mes_outbox WHERE status<>'DELIVERED'", Long.class);
        return oldest == null ? 0 : Math.max(0, System.currentTimeMillis() - oldest) / 1000.0;
    }

    @PreDestroy
    public void close() {
        if (!accepting.compareAndSet(true, false)) {
            return;
        }
        executor.shutdown();
        try {
            if (!executor.awaitTermination(shutdownSeconds, TimeUnit.SECONDS)) {
                releaseDiscarded(executor.shutdownNow());
                executor.awaitTermination(shutdownSeconds, TimeUnit.SECONDS);
            }
        } catch (InterruptedException exception) {
            releaseDiscarded(executor.shutdownNow());
            Thread.currentThread().interrupt();
        }
    }

    private void releaseDiscarded(List<Runnable> discarded) {
        for (Runnable task : discarded) {
            if (task instanceof DeliveryTask delivery) {
                delivery.releaseCapacity();
            }
        }
    }
}
