"""Risk sizing and transparent trade-plan state machine; not investment advice."""
from __future__ import annotations
from dataclasses import dataclass
from enum import Enum

class SignalState(str, Enum):
    UNAVAILABLE = "unavailable"
    STALE = "stale"
    WAITING = "waiting"
    TRIGGERED_PENDING_CONFIRMATION = "triggered_pending_confirmation"
    ACTIVE = "active"
    INVALIDATED = "invalidated"

@dataclass(frozen=True)
class RiskPlan:
    entry: float
    stop: float
    target: float
    shares: int
    risk_dollars: float
    reward_risk: float

def size_position(equity: float, risk_fraction: float, entry: float, stop: float, target: float) -> RiskPlan:
    if equity <= 0 or not 0 < risk_fraction <= 0.05:
        raise ValueError("equity must be positive and risk_fraction must be in (0, 5%]")
    if not (entry > stop > 0 and target > entry):
        raise ValueError("require 0 < stop < entry < target for a long plan")
    risk_per_share = entry - stop
    shares = int((equity * risk_fraction) // risk_per_share)
    risk_dollars = shares * risk_per_share
    return RiskPlan(entry, stop, target, shares, risk_dollars, (target-entry)/risk_per_share)

def evaluate_state(*, price: float | None, trigger: float | None, stop: float | None,
                   data_age_seconds: float | None, max_age_seconds: float,
                   session: str, confirmed: bool = False) -> SignalState:
    if price is None or trigger is None or stop is None or data_age_seconds is None:
        return SignalState.UNAVAILABLE
    if data_age_seconds < 0 or max_age_seconds <= 0 or data_age_seconds > max_age_seconds:
        return SignalState.STALE
    if price <= stop:
        return SignalState.INVALIDATED
    if price < trigger:
        return SignalState.WAITING
    if session.lower() in {"premarket", "after_hours", "overnight"} and not confirmed:
        return SignalState.TRIGGERED_PENDING_CONFIRMATION
    return SignalState.ACTIVE if confirmed else SignalState.TRIGGERED_PENDING_CONFIRMATION
