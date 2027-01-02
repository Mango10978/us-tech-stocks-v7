"""Deterministic technical indicators. Inputs must be chronological (oldest first)."""
from __future__ import annotations
from math import isfinite
from typing import Iterable

def _valid(values: Iterable[float]) -> list[float]:
    out = [float(x) for x in values]
    if any(not isfinite(x) for x in out):
        raise ValueError("indicator inputs must be finite")
    return out

def ema(values: Iterable[float], period: int) -> list[float | None]:
    xs = _valid(values)
    if period < 1:
        raise ValueError("period must be >= 1")
    out: list[float | None] = [None] * len(xs)
    if len(xs) < period:
        return out
    seed = sum(xs[:period]) / period
    out[period - 1] = seed
    alpha = 2.0 / (period + 1.0)
    prev = seed
    for i in range(period, len(xs)):
        prev = alpha * xs[i] + (1.0 - alpha) * prev
        out[i] = prev
    return out

def rsi(closes: Iterable[float], period: int = 14) -> list[float | None]:
    xs = _valid(closes)
    if period < 1:
        raise ValueError("period must be >= 1")
    out: list[float | None] = [None] * len(xs)
    if len(xs) <= period:
        return out
    gains = [max(xs[i] - xs[i-1], 0.0) for i in range(1, len(xs))]
    losses = [max(xs[i-1] - xs[i], 0.0) for i in range(1, len(xs))]
    avg_g = sum(gains[:period]) / period
    avg_l = sum(losses[:period]) / period
    def value(g: float, l: float) -> float:
        if l == 0:
            return 100.0 if g > 0 else 50.0
        return 100.0 - 100.0 / (1.0 + g / l)
    out[period] = value(avg_g, avg_l)
    for i in range(period + 1, len(xs)):
        j = i - 1
        avg_g = (avg_g * (period - 1) + gains[j]) / period
        avg_l = (avg_l * (period - 1) + losses[j]) / period
        out[i] = value(avg_g, avg_l)
    return out

def atr(highs: Iterable[float], lows: Iterable[float], closes: Iterable[float], period: int = 14) -> list[float | None]:
    h, l, c = _valid(highs), _valid(lows), _valid(closes)
    if not (len(h) == len(l) == len(c)):
        raise ValueError("OHLC arrays must have equal length")
    if period < 1:
        raise ValueError("period must be >= 1")
    out: list[float | None] = [None] * len(c)
    if len(c) <= period:
        return out
    tr = [max(h[i]-l[i], abs(h[i]-c[i-1]), abs(l[i]-c[i-1])) for i in range(1, len(c))]
    prev = sum(tr[:period]) / period
    out[period] = prev
    for i in range(period + 1, len(c)):
        prev = (prev * (period - 1) + tr[i-1]) / period
        out[i] = prev
    return out

def vwap(highs: Iterable[float], lows: Iterable[float], closes: Iterable[float], volumes: Iterable[float]) -> float | None:
    h, l, c, v = map(_valid, (highs, lows, closes, volumes))
    if not (len(h) == len(l) == len(c) == len(v)):
        raise ValueError("OHLCV arrays must have equal length")
    total_v = sum(v)
    if not c or total_v <= 0:
        return None
    return sum(((h[i] + l[i] + c[i]) / 3.0) * v[i] for i in range(len(c))) / total_v

def relative_volume(volumes: Iterable[float], lookback: int = 20) -> float | None:
    xs = _valid(volumes)
    if lookback < 1:
        raise ValueError("lookback must be >= 1")
    if len(xs) <= lookback:
        return None
    baseline = sum(xs[-lookback-1:-1]) / lookback
    return xs[-1] / baseline if baseline > 0 else None
