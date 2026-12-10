"""Signal- und Ausstiegslogik der Trend-Pullback-Strategie.

Reine Rechenfunktionen ohne Netzwerkzugriff. Dadurch lassen sie sich testen
und später auch für einen Backtest wiederverwenden: find_setup() bewertet
jeden beliebigen Tag i, nicht nur den letzten.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

OHLCV = ["Open", "High", "Low", "Close", "Volume"]


def add_indicators(df: pd.DataFrame, rs_lookback: int = 126) -> pd.DataFrame:
    """Ergänzt Durchschnitte, ATR, relative Stärke und Liquidität."""
    out = df[OHLCV].astype(float).copy()
    close = out["Close"]
    out["sma50"] = close.rolling(50).mean()
    out["sma200"] = close.rolling(200).mean()
    out["ema20"] = close.ewm(span=20, adjust=False).mean()

    prev_close = close.shift(1)
    true_range = pd.concat(
        [
            out["High"] - out["Low"],
            (out["High"] - prev_close).abs(),
            (out["Low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    out["atr14"] = true_range.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()

    out["ret_rs"] = close / close.shift(rs_lookback) - 1
    out["vol20"] = out["Volume"].rolling(20).mean()
    out["dollar_vol20"] = (close * out["Volume"]).rolling(20).mean()
    return out


def market_trend(index_ind: pd.DataFrame) -> tuple[bool, float, float]:
    """Marktfilter: Index schließt über seinem 200-Tage-Durchschnitt."""
    last = index_ind.iloc[-1]
    close, sma200 = float(last["Close"]), float(last["sma200"])
    if math.isnan(sma200):
        raise ValueError("Zu wenig Indexdaten für den 200-Tage-Durchschnitt")
    return close > sma200, close, sma200


def find_setup(ind: pd.DataFrame, cfg, i: int | None = None) -> dict | None:
    """Prüft, ob am Tag i ein Trend-Pullback-Signal vorliegt.

    Regeln (alle müssen erfüllt sein):
      1. Liquidität: Kurs und Ø-Tagesumsatz über den Mindestwerten
      2. Trend: Schluss > SMA200, SMA50 > SMA200, Schluss > SMA50
      3. Drehung: Schluss heute über dem Hoch von gestern
      4. Rücksetzer: letztes Hoch liegt 3–10 Tage zurück, mindestens 1 ATR tief,
         hat den 20-Tage-EMA berührt und ist nicht deutlich unter den SMA50 gefallen
    Rückgabe: Trade-Plan als dict oder None.
    """
    if i is None:
        i = len(ind) - 1
    lookback = cfg.PULLBACK_MAX_DAYS + 5
    if i < max(200, lookback + 1):
        return None

    row = ind.iloc[i]
    prev = ind.iloc[i - 1]
    needed = ["sma50", "sma200", "ema20", "atr14", "dollar_vol20", "vol20"]
    if row[needed].isna().any():
        return None
    atr = float(row["atr14"])
    if atr <= 0:
        return None

    # 1. Liquidität
    if row["Close"] < cfg.MIN_PRICE or row["dollar_vol20"] < cfg.MIN_DOLLAR_VOLUME:
        return None

    # 2. Trend intakt
    if not (row["Close"] > row["sma200"] and row["sma50"] > row["sma200"] and row["Close"] > row["sma50"]):
        return None

    # 3. Drehung: Schluss über dem Vortageshoch
    if not row["Close"] > prev["High"]:
        return None

    # 4. Rücksetzer: Position des letzten Hochs vor heute
    window = ind.iloc[i - lookback:i]
    hh_pos = int(np.argmax(window["High"].to_numpy()))
    pullback_days = lookback - 1 - hh_pos  # Tage zwischen Hoch und gestern
    if not (cfg.PULLBACK_MIN_DAYS <= pullback_days <= cfg.PULLBACK_MAX_DAYS):
        return None
    swing_high = float(window["High"].iloc[hh_pos])

    pullback = ind.iloc[i - pullback_days:i + 1]  # Tage nach dem Hoch inkl. heute
    pullback_low = float(pullback["Low"].min())
    if swing_high - pullback_low < cfg.MIN_PULLBACK_ATR * atr:
        return None
    touched_ema = bool((pullback["Low"] <= pullback["ema20"] * (1 + cfg.MA_TOUCH_TOLERANCE)).any())
    if not touched_ema:
        return None
    if (pullback["Low"] < pullback["sma50"] * (1 - cfg.MAX_BELOW_SMA50)).any():
        return None

    # Volumen im Rücksetzer im Vergleich zum Ø-Volumen am Hoch
    vol_base = float(ind["vol20"].iloc[i - pullback_days - 1])
    pullback_vol = float(ind["Volume"].iloc[i - pullback_days:i].mean())
    vol_ratio = pullback_vol / vol_base if vol_base > 0 else None
    if cfg.REQUIRE_VOLUME_DRYUP and (vol_ratio is None or vol_ratio >= 1):
        return None

    # Trade-Plan
    entry = float(row["Close"])
    stop = pullback_low - cfg.STOP_BUFFER_ATR * atr
    risk = entry - stop
    if risk > cfg.MAX_STOP_ATR * atr:
        return None
    if risk < cfg.MIN_STOP_ATR * atr:
        stop = entry - cfg.MIN_STOP_ATR * atr
        risk = entry - stop

    return {
        "date": ind.index[i],
        "entry": entry,
        "max_entry": entry + cfg.MAX_GAP_ATR * atr,
        "stop": stop,
        "target": entry + cfg.TARGET_R * risk,
        "risk": risk,
        "atr": atr,
        "pullback_days": pullback_days,
        "swing_high": swing_high,
        "pullback_low": pullback_low,
        "vol_ratio": vol_ratio,
    }


def size_position(price: float, stop: float, account: float | None, cfg, fx: float | None = 1.0) -> dict | None:
    """Stückzahl für RISK_PER_TRADE des Kontos.

    price/stop sind in Handelswährung, account in Kontowährung.
    fx = Einheiten Handelswährung pro 1 Einheit Kontowährung (z. B. EURUSD = 1,08).
    Gerechnet wird mit dem Höchstkurs (max_entry), damit das Risiko auch bei
    einer höheren Eröffnung nicht über 1 % steigt.
    """
    if not account or account <= 0 or not fx or fx <= 0:
        return None
    per_share_risk = (price - stop) / fx
    if per_share_risk <= 0:
        return None
    shares = math.floor(account * cfg.RISK_PER_TRADE / per_share_risk)
    max_shares = math.floor(account * cfg.MAX_POSITION_FRACTION / (price / fx))
    capped = shares > max_shares
    shares = max(min(shares, max_shares), 0)
    return {
        "shares": shares,
        "value": shares * price / fx,
        "risk": shares * per_share_risk,
        "capped": capped,
    }


def check_position(ind: pd.DataFrame, pos: dict, cfg) -> dict:
    """Prüft eine offene Position auf Ausstiegssignale.

    pos: ticker, entry_date (date), entry_price, stop, partial_done (bool)
    Rückgabe: {"action": bool, "text": str, "r_now": float | None}
    """
    entry, stop = float(pos["entry_price"]), float(pos["stop"])
    r = entry - stop
    if r <= 0:
        return {"action": True, "r_now": None, "text": "Stop liegt nicht unter dem Einstieg, bitte Eintrag prüfen"}

    held = ind.loc[ind.index >= pd.Timestamp(pos["entry_date"])]
    if held.empty:
        return {"action": False, "r_now": None, "text": "noch keine Kursdaten seit dem Einstieg"}

    last = held.iloc[-1]
    r_now = (float(last["Close"]) - entry) / r
    days = len(held)
    target = entry + cfg.TARGET_R * r
    partial = bool(pos.get("partial_done"))

    if float(held["Low"].min()) <= stop:
        return {"action": True, "r_now": r_now,
                "text": f"STOP erreicht ({_num(stop)}). Falls die Stop-Order nicht gegriffen hat: verkaufen und Position austragen"}
    if not partial and float(held["High"].max()) >= target:
        return {"action": True, "r_now": r_now,
                "text": f"ZIEL +{_num(cfg.TARGET_R, 0)}R ({_num(target)}) erreicht: Hälfte verkaufen, danach partial_done=ja eintragen"}
    if partial and float(last["Close"]) < float(last[cfg.EXIT_MA]):
        return {"action": True, "r_now": r_now,
                "text": "Schluss unter dem 20-Tage-EMA: Rest verkaufen"}
    if not partial and days >= cfg.TIME_STOP_DAYS and float(held["Close"].max()) < entry + cfg.TIME_STOP_MIN_R * r:
        return {"action": True, "r_now": r_now,
                "text": f"ZEIT-STOP: {days} Handelstage ohne +{_num(cfg.TIME_STOP_MIN_R, 0)}R, verkaufen"}

    trail = f", Rest läuft bis Schluss unter EMA20 ({_num(float(last[cfg.EXIT_MA]))})" if partial else ""
    return {"action": False, "r_now": r_now, "text": f"halten (Tag {days}){trail}"}


def _num(x: float, decimals: int = 2) -> str:
    """Zahl im deutschen Format: 1.234,56"""
    s = f"{x:,.{decimals}f}"
    return s.replace(",", "§").replace(".", ",").replace("§", ".")
