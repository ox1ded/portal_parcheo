import json
from datetime import datetime

from core import database


class Job:
    def __init__(self, id=None, server_id=None, batch_id=None, action_type="",
                 executor_method=None, external_run_id=None, parameters=None,
                 scheduled_time=None, status="pendiente", progress_pct=0,
                 status_detail="", started_at=None, heartbeat_at=None,
                 finished_at=None, created_at=None):
        self.id = id
        self.server_id = server_id
        self.batch_id = batch_id
        self.action_type = action_type
        self.executor_method = executor_method
        self.external_run_id = external_run_id
        self.parameters = parameters or {}
        self.scheduled_time = scheduled_time
        self.status = status
        self.progress_pct = progress_pct
        self.status_detail = status_detail
        self.started_at = started_at
        self.heartbeat_at = heartbeat_at
        self.finished_at = finished_at
        self.created_at = created_at

    def save(self):
        params_json = json.dumps(self.parameters) if isinstance(self.parameters, (dict, list)) else str(self.parameters)
        sched = self.scheduled_time
        if isinstance(sched, datetime):
            sched = sched.isoformat(sep=" ", timespec="seconds")

        if self.id is None:
            self.id = database.execute(
                "INSERT INTO jobs "
                "(server_id, batch_id, action_type, executor_method, external_run_id, parameters, "
                "scheduled_time, status, progress_pct, status_detail, started_at, heartbeat_at, finished_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    self.server_id,
                    self.batch_id,
                    self.action_type,
                    self.executor_method,
                    self.external_run_id,
                    params_json,
                    sched,
                    self.status,
                    self.progress_pct,
                    self.status_detail,
                    self.started_at,
                    self.heartbeat_at,
                    self.finished_at,
                ],
            )
        else:
            database.execute(
                "UPDATE jobs SET server_id=?, batch_id=?, action_type=?, executor_method=?, "
                "external_run_id=?, parameters=?, scheduled_time=?, status=?, progress_pct=?, "
                "status_detail=?, started_at=?, heartbeat_at=?, finished_at=? WHERE id=?",
                [
                    self.server_id,
                    self.batch_id,
                    self.action_type,
                    self.executor_method,
                    self.external_run_id,
                    params_json,
                    sched,
                    self.status,
                    self.progress_pct,
                    self.status_detail,
                    self.started_at,
                    self.heartbeat_at,
                    self.finished_at,
                    self.id,
                ],
            )
        return self.id

    @staticmethod
    def from_row(row):
        try:
            params = json.loads(row["parameters"]) if row["parameters"] else {}
        except Exception:
            params = row["parameters"]
        return Job(
            id=row["id"],
            server_id=row["server_id"],
            batch_id=row.get("batch_id"),
            action_type=row["action_type"],
            executor_method=row.get("executor_method"),
            external_run_id=row.get("external_run_id"),
            parameters=params,
            scheduled_time=row["scheduled_time"],
            status=row["status"],
            progress_pct=row.get("progress_pct") or 0,
            status_detail=row.get("status_detail") or "",
            started_at=row.get("started_at"),
            heartbeat_at=row.get("heartbeat_at"),
            finished_at=row.get("finished_at"),
            created_at=row["created_at"],
        )

    @staticmethod
    def all():
        rows = database.fetch_all("SELECT * FROM jobs ORDER BY scheduled_time DESC")
        return [Job.from_row(r) for r in rows]

    @staticmethod
    def pending():
        rows = database.fetch_all("SELECT * FROM jobs WHERE status='pendiente' ORDER BY scheduled_time ASC")
        return [Job.from_row(r) for r in rows]
