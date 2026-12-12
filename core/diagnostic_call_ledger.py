"""Write-ahead accounting for one locally owned, checkpointed diagnostic run."""

from datetime import datetime, timezone

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from core.llm_usage import Usage

MAX_CALLS = 6
LEDGER_VERSION = "write-ahead-v1"


class DiagnosticCallError(PermissionError):
    """Fixed accounting categories; never provider or SQLite exception text."""


class CallAdmission(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    number: int = Field(strict=True, ge=1, le=MAX_CALLS)
    prompt_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    prompt_bytes: int = Field(strict=True, ge=1, le=32768)
    estimated_input_tokens: int | None = Field(strict=True, gt=0)
    reserved_admission_units: int = Field(strict=True, ge=1, le=131072)
    max_output_tokens: int = Field(strict=True, ge=1, le=1024)
    recorded_at: AwareDatetime

    @classmethod
    def from_attempt(cls, attempt):
        return cls.model_validate({key: attempt[key] for key in cls.model_fields})


def enroll_call_ledger(db, thread_id):
    db.execute("CREATE TABLE IF NOT EXISTS diagnostic_provider_runs (thread_id TEXT PRIMARY KEY "
               "REFERENCES diagnostic_runs(thread_id), ledger_version TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS diagnostic_provider_calls (thread_id TEXT NOT NULL "
               "REFERENCES diagnostic_runs(thread_id), number INTEGER NOT NULL, admission TEXT NOT NULL, "
               "disposition TEXT NOT NULL, usage TEXT, resolved_at TEXT, PRIMARY KEY(thread_id, number))")
    db.execute("INSERT INTO diagnostic_provider_runs VALUES (?,?)", (thread_id, LEDGER_VERSION))


def _read_calls(db, thread_id):
    rows = db.execute("SELECT number,admission,disposition,usage,resolved_at FROM diagnostic_provider_calls "
                      "WHERE thread_id=? ORDER BY number LIMIT ?", (thread_id, MAX_CALLS + 1)).fetchall()
    if len(rows) > MAX_CALLS:
        raise DiagnosticCallError("provider_ledger_call_limit")
    result = []
    for expected, (number, admission, role, usage, resolved) in enumerate(rows, start=1):
        if not isinstance(admission, str) or len(admission) > 1024 or (usage is not None and
                (not isinstance(usage, str) or len(usage) > 1024)):
            raise DiagnosticCallError("provider_ledger_invalid_record")
        record = CallAdmission.model_validate_json(admission)
        if (number != expected or number != record.number
                or role not in {"admitted", "usage_reported", "usage_unknown", "not_dispatched"}
                or (usage is not None) != (role == "usage_reported")
                or (resolved is None) != (role == "admitted")
                or (expected < len(rows) and role != "usage_reported")):
            raise DiagnosticCallError("provider_ledger_invalid_sequence")
        if resolved is not None and datetime.fromisoformat(resolved).utcoffset() is None:
            raise DiagnosticCallError("provider_ledger_invalid_record")
        result.append((record, role, Usage.model_validate_json(usage) if usage is not None else None, resolved))
    return result


def inspect_calls(db, thread_id, values, *, completed):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='diagnostic_provider_runs' AND type='table'").fetchone():
        return None
    enrollment = db.execute("SELECT ledger_version FROM diagnostic_provider_runs WHERE thread_id=?", (thread_id,)).fetchone()
    if enrollment is None:
        if db.execute("SELECT 1 FROM diagnostic_provider_calls WHERE thread_id=?", (thread_id,)).fetchone():
            raise DiagnosticCallError("provider_ledger_missing_enrollment")
        return None
    if enrollment[0] != LEDGER_VERSION:
        raise DiagnosticCallError("unsupported_provider_ledger")
    rows = _read_calls(db, thread_id)
    attempts = values.get("attempts", [])
    # Synchronous checkpoints prevent a second decision before the first is retained.
    if not 0 <= len(rows) - len(attempts) <= (0 if completed else 1):
        raise DiagnosticCallError("provider_ledger_checkpoint_mismatch")
    for attempt, (admission, role, usage, _) in zip(attempts, rows):
        if (CallAdmission.from_attempt(attempt) != admission or role not in {"usage_reported", "usage_unknown"}
                or (usage.model_dump() if usage is not None else None) != attempt["usage"]):
            raise DiagnosticCallError("provider_ledger_checkpoint_mismatch")
    checkpointed = rows[:len(attempts)]
    known = sum(usage.total_tokens for _, _, usage, _ in checkpointed if usage is not None)
    if (known != values.get("known_tokens", 0) or
            sum(item.reserved_admission_units for item, _, _, _ in checkpointed) != values.get("admission_units", 0)
            or (completed and values.get("usage_complete") is not all(usage is not None for _, _, usage, _ in rows))):
        raise DiagnosticCallError("provider_ledger_checkpoint_mismatch")
    return {"mode": LEDGER_VERSION, "admissions": len(rows),
            "unresolved_admissions": sum(role == "admitted" for _, role, _, _ in rows),
            "unknown_usage_calls": sum(role == "usage_unknown" for _, role, _, _ in rows),
            "not_dispatched": sum(role == "not_dispatched" for _, role, _, _ in rows),
            "known_reported_tokens": sum(usage.total_tokens for _, _, usage, _ in rows if usage is not None),
            "reserved_admission_units": sum(item.reserved_admission_units for item, _, _, _ in rows),
            "calls": [{**item.model_dump(mode="json"), "disposition": role, "resolved_at": resolved,
                       "usage": usage.model_dump() if usage is not None else None} for item, role, usage, resolved in rows]}


class DiagnosticCallLedger:
    def __init__(self, db, writer, thread_id, guard):
        self._db, self._writer, self._thread_id, self._guard = db, writer, thread_id, guard

    def admit(self, attempt):
        admission = CallAdmission.from_attempt(attempt)
        with self._writer:
            with self._db:
                self._guard()
                self._db.execute("BEGIN IMMEDIATE")
                rows = _read_calls(self._db, self._thread_id)
                if admission.number != len(rows) + 1 or (rows and rows[-1][1] != "usage_reported"):
                    raise DiagnosticCallError("provider_ledger_admission_not_eligible")
                self._db.execute("INSERT INTO diagnostic_provider_calls VALUES (?,?,?,'admitted',NULL,NULL)",
                                 (self._thread_id, admission.number, admission.model_dump_json()))
            self._guard()

    def settle(self, number, *, usage=None, not_dispatched=False):
        role = "usage_reported" if usage is not None else "not_dispatched" if not_dispatched else "usage_unknown"
        encoded = usage.model_dump_json() if usage is not None else None
        if encoded is not None and len(encoded) > 1024:
            raise DiagnosticCallError("provider_ledger_usage_limit")
        with self._writer, self._db:
            self._guard()
            self._db.execute("BEGIN IMMEDIATE")
            result = self._db.execute("UPDATE diagnostic_provider_calls SET disposition=?,usage=?,resolved_at=? "
                "WHERE thread_id=? AND number=? AND disposition='admitted'",
                (role, encoded, datetime.now(timezone.utc).isoformat(), self._thread_id, number))
            if result.rowcount != 1:
                raise DiagnosticCallError("provider_ledger_settlement_not_eligible")
