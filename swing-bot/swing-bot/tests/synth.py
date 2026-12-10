"""Synthetische Kursreihen für die Tests (kein Netzwerk nötig)."""
from __future__ import annotations

import math

import pandas as pd

import strategy

END = "2026-12-04"  # ein Freitag


def _bar(o: float, c: float, wick: float = 0.004, volume: float = 2e6) -> dict:
    return {"Open": o, "High": max(o, c) * (1 + wick), "Low": min(o, c) * (1 - wick), "Close": c, "Volume": volume}


def trend(n: int = 305, drift: float = 0.003, start: float = 100.0, volume: float = 2e6) -> list[dict]:
    bars, prev = [], start
    for k in range(n):
        c = start * (1 + drift) ** k * (1 + 0.003 * math.sin(k / 3))
        bars.append(_bar(prev, c, volume=volume))
        prev = c
    return bars


def to_df(bars: list[dict], end: str = END) -> pd.DataFrame:
    idx = pd.bdate_range(end=end, periods=len(bars))
    return pd.DataFrame(bars, index=idx)


def with_pullback(base_n: int = 300, pullback_days: int = 4, trigger: bool = True,
                  depth: float = 1.004, drift: float = 0.003, end: str = END) -> pd.DataFrame:
    """Aufwärtstrend, dann Rücksetzer Richtung EMA20 (depth × EMA), dann Drehung.

    Die Gesamtlänge ist immer base_n + 5 Bars, damit alle Reihen gleich lang sind.
    """
    bars = trend(base_n, drift=drift)
    for d in range(pullback_days):
        df = to_df(bars)
        ema = strategy.add_indicators(df)["ema20"].iloc[-1]
        last = bars[-1]["Close"]
        remaining = pullback_days - d
        c = last - (last - ema * depth) / remaining
        bars.append(_bar(last, c, wick=0.002, volume=1.5e6))
    if trigger:
        prev_high = bars[-1]["High"]
        o = bars[-1]["Close"]
        c = prev_high * 1.004
        bars.append({"Open": o, "High": c * 1.002, "Low": o * 0.998, "Close": c, "Volume": 2.5e6})
    # auf gleiche Länge auffüllen (vorne mit Trendbars)
    missing = base_n + 5 - len(bars)
    if missing > 0:
        first = bars[0]["Open"]
        pad = [_bar(first, first) for _ in range(missing)]
        bars = pad + bars
    return to_df(bars, end=end)
