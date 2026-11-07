"""Serialize checkpoint writes with the durable run ownership check.

The business lease row stays locked while the local checkpoint commit occurs,
so takeover cannot interleave between checking ownership and writing state.
"""
from langgraph.checkpoint.sqlite import SqliteSaver

from .durable_tasks import ExecutionLease, RunLeaseLost


class FencedSqliteSaver(SqliteSaver):
    def __init__(self, connection, database):
        super().__init__(connection)
        self.database = database

    def _ownership(self, config):
        values = config["configurable"]
        if not values.get("execution_owner") or not values.get("execution_generation"):
            raise RunLeaseLost("Checkpoint write is missing its execution ownership token")
        return ExecutionLease(str(values["thread_id"]), "", values["execution_owner"], int(values["execution_generation"]))

    def put(self, config, checkpoint, metadata, new_versions):
        ownership = self._ownership(config)
        with self.database.execution_session(ownership.run_id, guard_override=ownership):
            result = super().put(config, checkpoint, metadata, new_versions)
        result["configurable"].update(execution_owner=ownership.owner, execution_generation=ownership.generation)
        return result

    def put_writes(self, config, writes, task_id, task_path=""):
        ownership = self._ownership(config)
        with self.database.execution_session(ownership.run_id, guard_override=ownership):
            return super().put_writes(config, writes, task_id, task_path)
