"""Multi-pattern stuck-loop detection for bounded agent exploration and chat.

Inspired by OpenHands ``StuckDetector`` and mini-SWE-agent convergence guards,
this pure state machine tracks tool-call signatures and categorized outcomes
across rounds to stop unproductive loops early before wasting LLM turns:

1. ``exact_repeat``: consecutive rounds where every tool call is an exact
   duplicate of an earlier call.
2. ``repeated_errors``: consecutive rounds where every tool result is an error,
   skipped file, or rejected/timed-out search.
3. ``budget_exhausted_loop``: consecutive rounds where every tool result hits
   the file-count or source-context limit.
4. ``alternating_cycle``: A -> B -> A -> B ping-pong across consecutive rounds.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Literal

StuckReason = Literal["exact_repeat", "repeated_errors", "budget_exhausted_loop", "alternating_cycle"]
ResultKind = Literal["ok", "duplicate", "error", "budget"]

_BUDGET_PREFIXES = (
    "File limit reached",
    "Source context limit reached",
)
_ERROR_PREFIXES = (
    "Error:",
    "File skipped:",
    "Refusing to run",
    "Unknown tool:",
    "Search unavailable:",
    "Search timed out",
)
_DUPLICATE_PREFIX = "Duplicate tool call skipped"


@dataclass(frozen=True)
class StuckDetection:
    """Structured explanation emitted when exploration should converge early."""

    reason: StuckReason
    rounds: int
    detail: str


def normalize_round_signature(calls: list[tuple[str, dict]]) -> tuple[str, ...]:
    """Build a canonical, order-stable signature for one round of tool calls."""
    signature: list[str] = []
    for name, arguments in calls:
        try:
            rendered = json.dumps(arguments, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError):
            rendered = repr(arguments)
        signature.append(f"{name}:{rendered}")
    return tuple(signature)


def classify_tool_result(result: str) -> ResultKind:
    """Classify a single tool execution string into a stuck-detection category."""
    text = result or ""
    if text.startswith(_BUDGET_PREFIXES):
        return "budget"
    if text.startswith(_DUPLICATE_PREFIX):
        return "duplicate"
    if text.startswith(_ERROR_PREFIXES):
        return "error"
    return "ok"


class StuckDetector:
    """Stateful round-by-round detector for unproductive tool loops."""

    def __init__(
        self,
        *,
        max_exact_repeat_rounds: int = 2,
        max_error_rounds: int = 3,
        max_budget_rounds: int = 2,
        cycle_window: int = 4,
    ) -> None:
        if max_exact_repeat_rounds < 1:
            raise ValueError("max_exact_repeat_rounds must be >= 1")
        if max_error_rounds < 1:
            raise ValueError("max_error_rounds must be >= 1")
        if max_budget_rounds < 1:
            raise ValueError("max_budget_rounds must be >= 1")
        if cycle_window < 4 or cycle_window % 2 != 0:
            raise ValueError("cycle_window must be an even integer >= 4")

        self._max_exact_repeat_rounds = max_exact_repeat_rounds
        self._max_error_rounds = max_error_rounds
        self._max_budget_rounds = max_budget_rounds
        self._cycle_window = cycle_window

        self._exact_repeat_streak = 0
        self._error_streak = 0
        self._budget_streak = 0
        self._signatures: list[tuple[str, ...]] = []
        self.last_detection: StuckDetection | None = None

    def record_round(
        self,
        calls: list[tuple[str, dict]],
        results: list[str],
        *,
        duplicate_count: int = 0,
    ) -> StuckDetection | None:
        """Record one completed tool round and return a detection if stuck."""
        if not calls or not results:
            return None

        kinds = [classify_tool_result(result) for result in results]
        signature = normalize_round_signature(calls)
        self._signatures.append(signature)

        is_exact_repeat = duplicate_count == len(calls) or all(kind == "duplicate" for kind in kinds)
        self._exact_repeat_streak = self._exact_repeat_streak + 1 if is_exact_repeat else 0

        is_budget = all(kind == "budget" for kind in kinds)
        self._budget_streak = self._budget_streak + 1 if is_budget else 0

        is_error = all(kind == "error" for kind in kinds)
        self._error_streak = self._error_streak + 1 if is_error else 0

        if self._has_alternating_cycle():
            detection = StuckDetection(
                reason="alternating_cycle",
                rounds=self._cycle_window,
                detail=f"Detected alternating A<->B tool-call cycle across {self._cycle_window} consecutive rounds.",
            )
            self.last_detection = detection
            return detection

        if self._exact_repeat_streak >= self._max_exact_repeat_rounds:
            detection = StuckDetection(
                reason="exact_repeat",
                rounds=self._exact_repeat_streak,
                detail=f"Repeated identical cached tool calls for {self._exact_repeat_streak} consecutive rounds.",
            )
            self.last_detection = detection
            return detection

        if self._budget_streak >= self._max_budget_rounds:
            detection = StuckDetection(
                reason="budget_exhausted_loop",
                rounds=self._budget_streak,
                detail=f"Hit file/context budget limits for {self._budget_streak} consecutive rounds.",
            )
            self.last_detection = detection
            return detection

        if self._error_streak >= self._max_error_rounds:
            detection = StuckDetection(
                reason="repeated_errors",
                rounds=self._error_streak,
                detail=f"All tool calls failed or were skipped for {self._error_streak} consecutive rounds.",
            )
            self.last_detection = detection
            return detection

        return None

    def _has_alternating_cycle(self) -> bool:
        window = self._cycle_window
        if len(self._signatures) < window:
            return False
        recent = self._signatures[-window:]
        first, second = recent[0], recent[1]
        if first == second:
            return False
        return all(recent[idx] == (first if idx % 2 == 0 else second) for idx in range(window))
