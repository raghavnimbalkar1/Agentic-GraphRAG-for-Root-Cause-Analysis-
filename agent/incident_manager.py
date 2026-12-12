"""Serialize simulation changes and deduplicate acknowledged incident IDs."""

import asyncio
from contextlib import closing
import hashlib
import json
import math
from pathlib import Path
import sqlite3

from core.audit import read_report
from core.schemas import AlertPayload


class IncidentConflict(ValueError):
    pass


class IncidentBusy(IncidentConflict):
    """The queue has no slot; an unclaimed alert can be retried."""


class IncidentManager:
    def __init__(self, database: Path, *, max_pending: int = 4, queue_wait: float = 30.0):
        if (type(max_pending) is not int or max_pending < 1 or type(queue_wait) not in (int, float)
                or not math.isfinite(queue_wait) or queue_wait <= 0):
            raise ValueError("Incident admission bounds must be positive")
        self.max_pending = max_pending
        self.queue_wait = queue_wait
        self.database = database
        database.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(database)) as connection:
            connection.execute("CREATE TABLE IF NOT EXISTS incidents (id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL)")
            connection.commit()
        self.registration = asyncio.Lock()
        self.execution = asyncio.Lock()
        self.jobs = {}

    def _claim(self, alert: AlertPayload, allow_new: bool = True) -> bool:
        payload = alert.model_dump(mode="json", exclude={"timestamp"})
        fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        with closing(sqlite3.connect(self.database)) as connection:
            stored = connection.execute("SELECT fingerprint FROM incidents WHERE id=?", (alert.alert_id,)).fetchone()
            if stored is not None:
                if stored[0] != fingerprint:
                    raise IncidentConflict("Incident ID already belongs to a different alert")
                return False
            if not allow_new:
                raise IncidentConflict("Existing report has no registered alert fingerprint; review before reusing its ID")
            if len(self.jobs) >= self.max_pending:
                raise IncidentBusy("Incident queue is full")
            connection.execute("INSERT OR IGNORE INTO incidents VALUES (?, ?)", (alert.alert_id, fingerprint))
            created = connection.total_changes == 1
            stored = connection.execute("SELECT fingerprint FROM incidents WHERE id=?", (alert.alert_id,)).fetchone()[0]
            connection.commit()
        if stored != fingerprint:
            raise IncidentConflict("Incident ID already belongs to a different alert")
        return created

    async def submit(self, alert: AlertPayload, runner):
        async with self.registration:
            existing = read_report(alert.alert_id)
            created = self._claim(alert, allow_new=existing is None)
            report = existing or read_report(alert.alert_id)
            if report is not None:
                return report
            task = self.jobs.get(alert.alert_id)
            if task is None:
                if not created:
                    raise IncidentConflict("Interrupted incident requires review before another execution")

                clock = asyncio.get_running_loop().time
                deadline = clock() + self.queue_wait

                async def run():
                    remaining = deadline - clock()
                    if remaining <= 0:
                        raise IncidentConflict("Incident expired before execution; review required")
                    try:
                        await asyncio.wait_for(self.execution.acquire(), timeout=remaining)
                    except TimeoutError:
                        raise IncidentConflict("Incident expired before execution; review required") from None
                    try:
                        if clock() >= deadline:
                            raise IncidentConflict("Incident expired before execution; review required")
                        return await runner(alert)
                    finally:
                        self.execution.release()

                task = asyncio.create_task(run())
                self.jobs[alert.alert_id] = task

                def finished(job, identifier=alert.alert_id):
                    self.jobs.pop(identifier, None)
                    if not job.cancelled():
                        job.exception()

                task.add_done_callback(finished)
        return await asyncio.shield(task)
