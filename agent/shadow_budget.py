"""Process-local incident accounting shared across read-only evidence epochs."""

import math
import threading
import time
from types import MappingProxyType

PROFILES = ("legacy", "two-epoch-v1")


def epoch_limits(profile):
    """A fixed protocol, not automatic limit growth after a failure."""
    from agent.investigation import InvestigationLimits
    from agent.shadow import ShadowLimits

    if profile not in PROFILES:
        raise ValueError("Unknown replanning profile")
    if profile == "two-epoch-v1":
        return (InvestigationLimits(max_seconds=360),
                ShadowLimits(max_seconds=360, max_reported_tokens=32768))
    return InvestigationLimits(), ShadowLimits()


class SharedShadowBudget:
    """No reset/refund API. Not a durable ledger, billing cap or hard deadline."""

    def __init__(self, evidence_limits, shadow_limits, *, profile="legacy", clock=time.monotonic):
        from agent.investigation import InvestigationLimits
        from agent.shadow import ShadowLimits

        self.evidence_limits = InvestigationLimits.model_validate(evidence_limits.model_dump())
        self.shadow_limits = ShadowLimits.model_validate(shadow_limits.model_dump())
        if profile not in PROFILES:
            raise ValueError("Unknown replanning profile")
        if profile == "two-epoch-v1" and (self.evidence_limits, self.shadow_limits) != epoch_limits(profile):
            raise ValueError("The two-epoch profile requires its frozen per-epoch limits")
        self.profile = profile
        multiplier = 2 if profile == "two-epoch-v1" else 1
        self.caps = MappingProxyType({
            "max_tool_calls": multiplier * self.evidence_limits.max_tool_calls,
            "max_decisions": multiplier * self.shadow_limits.max_decisions,
            "max_total_bytes": multiplier * self.evidence_limits.max_total_bytes,
            "max_admission_units": multiplier * self.shadow_limits.max_admission_units,
            "max_reported_tokens": multiplier * self.shadow_limits.max_reported_tokens,
            "max_seconds": multiplier * min(self.evidence_limits.max_seconds, self.shadow_limits.max_seconds),
        })
        self.clock = clock
        self.started = clock()
        if type(self.started) not in (int, float) or not math.isfinite(self.started):
            raise ValueError("A finite monotonic clock is required")
        self._last = self._floor_at = self.started
        self._evidence_elapsed = 0.0
        self._accounted_floor = 0.0
        self._calls = self._bytes = self._decisions = self._admission = self._tokens = 0
        self._usage_complete, self._in_flight = True, False
        self._halt = None
        self._lock = threading.RLock()

    def check_evidence_limits(self, limits):
        if limits != self.evidence_limits:
            raise ValueError("Evidence epochs must use the same incident limits")

    @classmethod
    def from_completed_checkpoint(cls, evidence_limits, shadow_limits, snapshot, *, downtime, clock=time.monotonic):
        """Trusted completed history only; never restores an unknown in-flight allowance."""
        budget = cls(evidence_limits, shadow_limits, profile=snapshot["profile"], clock=clock)
        if (snapshot["scope"] != "process-local-incident" or snapshot["limits"] != dict(budget.caps)
                or snapshot["usage_complete"] is not True or snapshot["decision_in_flight"] is not False
                or snapshot["stop_reason"] is not None or snapshot["execution_authorized"] is not False
                or snapshot["durable"] is not False):
            raise ValueError("completed_known_budget_required")
        counts = {"_calls": ("calls_used", "max_tool_calls"), "_bytes": ("response_bytes", "max_total_bytes"),
                  "_decisions": ("decisions_used", "max_decisions"), "_admission": ("admission_units", "max_admission_units"),
                  "_tokens": ("known_reported_tokens", "max_reported_tokens")}
        for attribute, (key, cap) in counts.items():
            value = snapshot[key]
            if type(value) is not int or not 0 <= value <= budget.caps[cap]:
                raise ValueError("invalid_checkpoint_budget_counter")
            setattr(budget, attribute, value)
        remaining, evidence = snapshot["remaining_seconds"], snapshot["evidence_elapsed_seconds"]
        if (any(type(value) not in (int, float) or not math.isfinite(value) for value in (remaining, evidence, downtime))
                or not 0 < remaining <= budget.caps["max_seconds"] or evidence < 0 or downtime < 0
                or evidence > budget.caps["max_seconds"] - remaining + 0.001):
            raise ValueError("invalid_checkpoint_budget_clock")
        budget._evidence_elapsed = evidence
        budget._accounted_floor = budget.caps["max_seconds"] - remaining + downtime
        if budget.blocked_reason() or not budget.remaining_decisions() or not budget.remaining_calls() or not budget.remaining_tokens():
            raise ValueError("checkpoint_budget_exhausted")
        return budget

    def check_shadow_limits(self, limits):
        if limits != self.shadow_limits:
            raise ValueError("Decision epochs must use the same incident limits")

    def _elapsed(self):
        now = self.clock()
        if type(now) not in (int, float) or not math.isfinite(now) or now < self._last:
            self._halt = "clock_invalid"
            return self.caps["max_seconds"]
        self._last = now
        return max(now - self.started, self._accounted_floor + now - self._floor_at)

    def remaining_seconds(self):
        with self._lock:
            remaining = self.caps["max_seconds"] - self._elapsed()
            if remaining <= 0 and self._halt is None:
                self._halt = "time_exhausted"
            return max(0.0, remaining)

    def advance_evidence_time(self, elapsed):
        with self._lock:
            accounted = self._elapsed()
            if (type(elapsed) not in (int, float) or not math.isfinite(elapsed)
                    or elapsed < self._evidence_elapsed):
                raise ValueError("Evidence time must advance monotonically")
            self._evidence_elapsed, self._floor_at = elapsed, self._last
            self._accounted_floor = max(accounted, elapsed)
            return self.blocked_reason()

    def blocked_reason(self):
        with self._lock:
            self.remaining_seconds()
            return self._halt

    def halt(self, reason):
        with self._lock:
            if self._halt is None:
                self._halt = reason

    def remaining_calls(self):
        with self._lock:
            return max(0, self.caps["max_tool_calls"] - self._calls)

    def claim_tool(self):
        with self._lock:
            if reason := self.blocked_reason():
                return reason
            if not self.remaining_calls():
                return "budget_exhausted"
            self._calls += 1
            return None

    def charge_bytes(self, size):
        with self._lock:
            if type(size) is not int or size < 0:
                raise ValueError("Invalid context charge")
            if self._bytes + size > self.caps["max_total_bytes"]:
                return False
            self._bytes += size
            return True

    def remaining_decisions(self):
        with self._lock:
            return max(0, self.caps["max_decisions"] - self._decisions)

    def remaining_tokens(self):
        with self._lock:
            return max(0, self.caps["max_reported_tokens"] - self._tokens)

    def check_decision(self, admission_units):
        with self._lock:
            if reason := self.blocked_reason():
                return reason
            if self._in_flight:
                return "decision_in_flight"
            if not self.remaining_decisions():
                return "decision_budget_exhausted"
            if (type(admission_units) is not int or admission_units < 0
                    or self._admission + admission_units > self.caps["max_admission_units"]
                    or not self.remaining_tokens()):
                return "admission_budget_exhausted"
            return None

    def claim_decision(self, admission_units):
        with self._lock:
            if reason := self.check_decision(admission_units):
                return reason
            self._decisions += 1
            self._admission += admission_units
            self._in_flight = True
            return None

    def record_usage(self, usage):
        with self._lock:
            if not self._in_flight:
                raise ValueError("No charged decision awaits usage")
            if usage is None:
                self._in_flight = False
                self._usage_complete = False
                self.halt("usage_unknown")
            else:
                from core.llm_usage import Usage

                try:
                    measured = Usage.model_validate(usage)
                except (ValueError, TypeError):
                    self._in_flight, self._usage_complete = False, False
                    self.halt("usage_unknown")
                    raise ValueError("Decision usage is invalid") from None
                self._in_flight = False
                self._tokens += measured.total_tokens
                if self._tokens > self.caps["max_reported_tokens"]:
                    self.halt("reported_token_limit")

    def abandon_in_flight(self):
        with self._lock:
            if self._in_flight:
                self.record_usage(None)

    def snapshot(self):
        with self._lock:
            remaining = self.remaining_seconds()
            return {"scope": "process-local-incident", "profile": self.profile, "limits": dict(self.caps),
                    "calls_used": self._calls,
                    "response_bytes": self._bytes, "decisions_used": self._decisions,
                    "admission_units": self._admission, "known_reported_tokens": self._tokens,
                    "usage_complete": self._usage_complete, "decision_in_flight": self._in_flight,
                    "remaining_seconds": remaining, "evidence_elapsed_seconds": self._evidence_elapsed,
                    "stop_reason": self._halt, "durable": False, "execution_authorized": False}
