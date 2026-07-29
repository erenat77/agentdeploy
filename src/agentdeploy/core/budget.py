"""
BudgetGuard — per-deployment LLM cost guardrails.

Tracks cumulative spend across invocations and either pauses execution
or swaps to a cheaper fallback model when the budget is exceeded.
An alert webhook is fired (once) when spend crosses a configurable
percentage of the limit.

Usage:
    guard = BudgetGuard(
        limit_usd=10.00,
        alert_at_pct=80,
        on_exceed="swap",
        fallback_model="gpt-4o-mini",
        alert_webhook="https://yourapp.com/api/budget-alert",
    )

    telemetry = Telemetry("my-agent", budget=guard)

    async with telemetry.trace("invoke") as span:
        model = guard.active_model("gpt-4o")   # swaps to fallback if over budget
        result = await call_llm(model=model, ...)
        span.set_tokens(prompt=500, completion=100, model=model)
    # budget.record() is called automatically when the span exits
"""

from __future__ import annotations

import contextlib

import httpx


class BudgetExceededError(Exception):
    """Raised by BudgetGuard.active_model() when on_exceed='pause' and limit is hit."""


class BudgetGuard:
    """
    Tracks cumulative LLM spend and enforces a hard budget cap.

    Thread-safety: not thread-safe. For concurrent agents, create one
    BudgetGuard per agent instance.
    """

    def __init__(
        self,
        *,
        limit_usd: float,
        alert_at_pct: float = 80.0,
        on_exceed: str = "pause",
        fallback_model: str = "",
        alert_webhook: str = "",
    ) -> None:
        if on_exceed not in ("pause", "swap"):
            raise ValueError(
                f"on_exceed must be 'pause' or 'swap', got {on_exceed!r}. "
                "'pause' raises BudgetExceededError; 'swap' routes to fallback_model."
            )
        if on_exceed == "swap" and not fallback_model:
            raise ValueError(
                "fallback_model is required when on_exceed='swap'. "
                "Example: fallback_model='gpt-4o-mini'."
            )
        if not (0 < alert_at_pct <= 100):
            raise ValueError(f"alert_at_pct must be between 1 and 100, got {alert_at_pct!r}.")
        if limit_usd <= 0:
            raise ValueError(f"limit_usd must be positive, got {limit_usd!r}.")

        self.limit_usd = limit_usd
        self.alert_at_pct = alert_at_pct
        self.on_exceed = on_exceed
        self.fallback_model = fallback_model
        self.alert_webhook = alert_webhook

        self._spent_usd: float = 0.0
        self._alert_fired: bool = False

    @property
    def spent_usd(self) -> float:
        return self._spent_usd

    @property
    def remaining_usd(self) -> float:
        return max(0.0, self.limit_usd - self._spent_usd)

    @property
    def exceeded(self) -> bool:
        return self._spent_usd >= self.limit_usd

    def active_model(self, preferred: str) -> str:
        """Return the model to use for the next invocation.

        Returns `preferred` when under budget. When the budget is exceeded:
        - on_exceed='pause' → raises BudgetExceededError
        - on_exceed='swap'  → returns fallback_model
        """
        if self.exceeded:
            if self.on_exceed == "pause":
                raise BudgetExceededError(
                    f"Budget of ${self.limit_usd:.2f} exceeded "
                    f"(spent: ${self._spent_usd:.4f}, "
                    f"remaining: ${self.remaining_usd:.4f}). "
                    "Set on_exceed='swap' to automatically route to a cheaper model."
                )
            return self.fallback_model
        return preferred

    def record(self, cost_usd: float) -> None:
        """Record the cost of a completed invocation and check thresholds."""
        self._spent_usd += cost_usd
        alert_threshold = self.limit_usd * self.alert_at_pct / 100
        if not self._alert_fired and self._spent_usd >= alert_threshold:
            self._alert_fired = True
            self._fire_alert()

    def reset(self) -> None:
        """Reset accumulated spend and alert state (e.g. for a new billing period)."""
        self._spent_usd = 0.0
        self._alert_fired = False

    def _fire_alert(self) -> None:
        if not self.alert_webhook:
            return
        with contextlib.suppress(Exception):
            httpx.post(
                self.alert_webhook,
                json={
                    "event": "budget_alert",
                    "spent_usd": round(self._spent_usd, 6),
                    "limit_usd": self.limit_usd,
                    "alert_at_pct": self.alert_at_pct,
                    "remaining_usd": round(self.remaining_usd, 6),
                },
                timeout=5.0,
            )
