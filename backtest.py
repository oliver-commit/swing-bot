#!/usr/bin/env python3
"""Backtest der Trend-Pullback-Strategie.

Nutzt exakt dieselbe Signal-Funktion wie der Bot (strategy.find_setup) und
spielt die Regeln Tag für Tag über die Vergangenheit durch:

  1. Signale finden: Marktfilter, relative Stärke, Setup, Tagesliste wie im Bot
  2. Jeden Trade simulieren: Einstieg zur Eröffnung am Folgetag (nur bis max.-Kurs),
     Stop, Hälfte bei +2R, Rest bei Schluss unter EMA20, Zeit-Stop
  3. Depot simulieren: 100.000 Startkapital, 1 % Risiko, max. 6 Positionen,
     max. 2 pro Branche, Vergleich mit dem S&P 500 (SPY inkl. Dividenden)

Aufruf:  python backtest.py --start 2010-01-01 --out results

Grenzen (stehen auch im Bericht):
  - Aktienliste = HEUTIGER S&P 500 (Survivorship Bias, Ergebnisse zu optimistisch)
  - Quartalszahlen-Filter fehlt (keine historischen Termine verfügbar)
  - Dividenden der gehaltenen Aktien fehlen (leicht zu pessimistisch)
"""
from __future__ import annotations

import argparse
import itertools
import math
import os
import time
from collections import Counter, defaultdict

import numpy as np
import pandas as pd

import config as default_config
import strategy

START_CAPITAL = 100_000
COST_PER_SIDE = 0.001        # 0,1 % je Kauf/Verkauf (Gebühr + Spread + Slippage)
MAX_OPEN_POSITIONS = 6
MAX_SECTOR_POSITIONS = 2
WARMUP_DAYS = 420            # Kalendertage Vorlauf für SMA200 und 6-Monats-Stärke


# --- 1. Signale ----------------------------------------------------------------

def find_signals(inds: dict, index_ind: pd.DataFrame, sectors: dict, cfg, start=None) -> list[dict]:
    """Alle Signale, die der Bot an den jeweiligen Tagen geschickt hätte."""
    market_ok = index_ind["Close"] > index_ind["sma200"]
    rs_rank = pd.DataFrame({t: d["ret_rs"] for t, d in inds.items()}).rank(axis=1, pct=True)

    rows = []
    for ticker, ind in inds.items():
        # schnelle Vorauswahl mit notwendigen Bedingungen, Details prüft find_setup
        cond = (
            (ind["Close"] > ind["sma200"]) & (ind["sma50"] > ind["sma200"]) & (ind["Close"] > ind["sma50"])
            & (ind["Close"] > ind["High"].shift(1))
            & (ind["Close"] >= cfg.MIN_PRICE) & (ind["dollar_vol20"] >= cfg.MIN_DOLLAR_VOLUME)
        )
        cond &= market_ok.reindex(ind.index, fill_value=False).astype(bool)
        rank = rs_rank[ticker].reindex(ind.index)
        cond &= rank >= 1 - cfg.RS_TOP_FRACTION
        if start is not None:
            cond &= ind.index >= pd.Timestamp(start)
        for i in np.flatnonzero(cond.to_numpy()):
            setup = strategy.find_setup(ind, cfg, int(i))
            if setup:
                setup.update(ticker=ticker, i=int(i), rs_pct=float(rank.iloc[i]), sector=sectors.get(ticker, ""))
                rows.append(setup)

    # Tagesliste wie im Bot: stärkste zuerst, max. Anzahl, max. pro Branche
    rows.sort(key=lambda s: (s["date"], -s["rs_pct"]))
    signals = []
    for _, group in itertools.groupby(rows, key=lambda s: s["date"]):
        per_sector: dict[str, int] = {}
        for s in group:
            if sum(per_sector.values()) >= cfg.MAX_SIGNALS:
                break
            if s["sector"] and per_sector.get(s["sector"], 0) >= cfg.MAX_PER_SECTOR:
                continue
            per_sector[s["sector"]] = per_sector.get(s["sector"], 0) + 1
            signals.append(s)
    return signals


# --- 2. Einzelner Trade ------------------------------------------------------------

def simulate_trade(ind: pd.DataFrame, s: dict, cfg, cost: float = COST_PER_SIDE) -> dict | None:
    """Spielt einen Trade nach den Bot-Regeln durch.

    R wird auf das geplante Risiko (max.-Kurs − Stop) bezogen, weil der Bot die
    Stückzahl genau damit berechnet. Ein Stop-Verlust ist daher höchstens −1R.
    """
    i = s["i"]
    j = i + 1
    base = {"ticker": s["ticker"], "sector": s["sector"], "rs_pct": s["rs_pct"],
            "signal_date": ind.index[i], "stop": s["stop"], "max_entry": s["max_entry"]}
    if j >= len(ind):
        return None  # Signal am letzten Tag der Daten
    o, h, l, c, e = (ind[col].to_numpy() for col in ("Open", "High", "Low", "Close", "ema20"))
    if o[j] > s["max_entry"] or o[j] <= s["stop"]:
        return {**base, "filled": False, "entry_date": ind.index[j]}

    entry, stop = float(o[j]), float(s["stop"])
    r = entry - stop
    target = entry + cfg.TARGET_R * r
    partial_k = partial_px = exit_k = exit_px = reason = pending = None
    max_close = -math.inf
    for k in range(j, len(ind)):
        if pending:
            exit_k, exit_px, reason = k, float(o[k]), pending
            break
        if l[k] <= stop:
            exit_k, exit_px, reason = k, float(min(o[k], stop) if k > j else stop), "Stop"
            break
        if partial_px is None and h[k] >= target:
            partial_k, partial_px = k, float(max(o[k], target) if k > j else target)
        max_close = max(max_close, c[k])
        if partial_px is not None:
            if c[k] < e[k]:
                pending = "EMA20"
        elif k - j + 1 >= cfg.TIME_STOP_DAYS and max_close < entry + cfg.TIME_STOP_MIN_R * r:
            pending = "Zeit-Stop"
    else:
        exit_k, exit_px, reason = len(ind) - 1, float(c[-1]), "offen"

    avg_exit = 0.5 * partial_px + 0.5 * exit_px if partial_px is not None else exit_px
    planned_risk = s["max_entry"] - stop
    gross_r = (avg_exit - entry) / planned_risk
    cost_r = cost * (entry + avg_exit) / planned_risk
    return {
        **base, "filled": True,
        "entry_date": ind.index[j], "entry": entry,
        "partial_date": ind.index[partial_k] if partial_k is not None else None, "partial_px": partial_px,
        "exit_date": ind.index[exit_k], "exit_px": exit_px, "reason": reason,
        "days": exit_k - j + 1, "R": gross_r - cost_r,
    }


# --- 3. Depot ------------------------------------------------------------------

def simulate_portfolio(trades: list[dict], closes: pd.DataFrame, cfg, start_capital: float = START_CAPITAL,
                       cost: float = COST_PER_SIDE, max_open: int = MAX_OPEN_POSITIONS,
                       max_sector: int = MAX_SECTOR_POSITIONS) -> tuple[pd.Series, list[dict]]:
    """Depot mit festen Regeln. closes: Schlusskurse (Kalender × Ticker), vorwärts aufgefüllt."""
    by_entry = defaultdict(list)
    for t in trades:
        if t and t["filled"]:
            by_entry[t["entry_date"]].append(t)

    cash, equity_prev = float(start_capital), float(start_capital)
    positions: list[dict] = []
    taken, curve = [], []
    for day in closes.index:
        # 1. Käufe zur Eröffnung (mit Kapital vom Vortag)
        for t in sorted(by_entry.get(day, []), key=lambda t: -t["rs_pct"]):
            if len(positions) >= max_open:
                break
            if any(p["t"]["ticker"] == t["ticker"] for p in positions):
                continue
            if t["sector"] and sum(p["t"]["sector"] == t["sector"] for p in positions) >= max_sector:
                continue
            shares = min(
                math.floor(equity_prev * cfg.RISK_PER_TRADE / (t["max_entry"] - t["stop"])),
                math.floor(equity_prev * cfg.MAX_POSITION_FRACTION / t["entry"]),
                math.floor(cash / (t["entry"] * (1 + cost))),
            )
            if shares < 1:
                continue
            cash -= shares * t["entry"] * (1 + cost)
            pos = {"t": t, "shares": shares, "pnl": -shares * t["entry"] * cost}
            positions.append(pos)

        # 2. Verkäufe des Tages (Teilverkauf, Ausstieg)
        for pos in list(positions):
            t = pos["t"]
            if t["partial_date"] is not None and t["partial_date"] <= day and not pos.get("half"):
                q = pos["shares"] // 2
                cash += q * t["partial_px"] * (1 - cost)
                pos["pnl"] += q * (t["partial_px"] * (1 - cost) - t["entry"])
                pos["shares"] -= q
                pos["half"] = True
            if t["exit_date"] <= day:
                cash += pos["shares"] * t["exit_px"] * (1 - cost)
                pos["pnl"] += pos["shares"] * (t["exit_px"] * (1 - cost) - t["entry"])
                taken.append({**t, "pnl": pos["pnl"]})
                positions.remove(pos)

        # 3. Bewertung zum Schlusskurs
        value = cash + sum(p["shares"] * closes.at[day, p["t"]["ticker"]] for p in positions)
        curve.append(value)
        equity_prev = value
    return pd.Series(curve, index=closes.index, name="Depot"), taken


# --- Kennzahlen und Bericht --------------------------------------------------------

def trade_stats(trades: list[dict]) -> dict:
    rs = [t["R"] for t in trades if t and t["filled"]]
    if not rs:
        return {"n": 0}
    wins, losses = [r for r in rs if r > 0], [r for r in rs if r <= 0]
    streak = longest = 0
    for r in rs:
        streak = streak + 1 if r <= 0 else 0
        longest = max(longest, streak)
    return {
        "n": len(rs),
        "winrate": len(wins) / len(rs),
        "avg_win": float(np.mean(wins)) if wins else 0.0,
        "avg_loss": float(np.mean(losses)) if losses else 0.0,
        "expectancy": float(np.mean(rs)),
        "profit_factor": sum(wins) / -sum(losses) if losses and sum(losses) < 0 else math.inf,
        "longest_losing": longest,
        "avg_days": float(np.mean([t["days"] for t in trades if t and t["filled"]])),
        "reasons": Counter(t["reason"] for t in trades if t and t["filled"]),
    }


def curve_stats(curve: pd.Series) -> dict:
    years = (curve.index[-1] - curve.index[0]).days / 365.25
    total = curve.iloc[-1] / curve.iloc[0] - 1
    daily = curve.pct_change().dropna()
    return {
        "total": total,
        "cagr": (1 + total) ** (1 / years) - 1 if years > 0 and total > -1 else float("nan"),
        "max_dd": float((curve / curve.cummax() - 1).min()),
        "vol": float(daily.std() * math.sqrt(252)),
        "sharpe": float(daily.mean() / daily.std() * math.sqrt(252)) if daily.std() > 0 else float("nan"),
    }


def yearly_returns(curve: pd.Series) -> pd.Series:
    year_end = curve.groupby(curve.index.year).last()
    prev = year_end.shift(1)
    prev.iloc[0] = curve.iloc[0]
    return year_end / prev - 1


def _pct(x: float, digits: int = 1) -> str:
    return "–" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x * 100:+.{digits}f} %".replace(".", ",")


def _num(x: float, digits: int = 2) -> str:
    return "∞" if x == math.inf else strategy._num(x, digits)


def build_report(signals, trades, stats_all, halves, curve, taken, bench, cfg, start, n_universe, n_data) -> str:
    cs, bs = curve_stats(curve), curve_stats(bench)
    filled = [t for t in trades if t and t["filled"]]
    lines = [
        "# Backtest Trend-Pullback-Strategie",
        "",
        f"Zeitraum **{curve.index[0]:%d.%m.%Y} – {curve.index[-1]:%d.%m.%Y}** · Universum: {n_data} von {n_universe} "
        f"Aktien des heutigen S&P 500 · Kosten {_pct(COST_PER_SIDE, 2).lstrip('+')} je Kauf/Verkauf",
        "",
        "## 1. Alle Signale (Qualität der Regeln)",
        "",
        f"Signale: {len(signals)} · ausgeführt: {len(filled)} · nicht ausgeführt (Eröffnung über max.-Kurs): "
        f"{sum(1 for t in trades if t and not t['filled'])}",
        "",
        "| Kennzahl | Wert |",
        "|---|---|",
    ]
    if stats_all["n"]:
        lines += [
            f"| Trades | {stats_all['n']} |",
            f"| Trefferquote | {_pct(stats_all['winrate']).lstrip('+')} |",
            f"| Ø Gewinn | {_num(stats_all['avg_win'])} R |",
            f"| Ø Verlust | {_num(stats_all['avg_loss'])} R |",
            f"| **Erwartungswert pro Trade** | **{_num(stats_all['expectancy'])} R** |",
            f"| Profit-Faktor | {_num(stats_all['profit_factor'])} |",
            f"| Längste Verlustserie | {stats_all['longest_losing']} |",
            f"| Ø Haltedauer | {_num(stats_all['avg_days'], 1)} Handelstage |",
            "",
            "Ausstiege: " + ", ".join(f"{k} {v}" for k, v in stats_all["reasons"].most_common()),
        ]
    lines += ["", "**Stabilität:** Ist der Erwartungswert in beiden Hälften positiv?", "",
              "| Zeitraum | Trades | Trefferquote | Erwartungswert |", "|---|---|---|---|"]
    for label, st in halves:
        if st["n"]:
            lines.append(f"| {label} | {st['n']} | {_pct(st['winrate']).lstrip('+')} | {_num(st['expectancy'])} R |")
    lines += [
        "",
        f"## 2. Depot ({_num(START_CAPITAL, 0)} Start, {_pct(cfg.RISK_PER_TRADE, 0).lstrip('+')} Risiko pro Trade, "
        f"max. {MAX_OPEN_POSITIONS} Positionen, max. {MAX_SECTOR_POSITIONS} pro Branche)",
        "",
        "| | Strategie | S&P 500 (SPY inkl. Dividenden) |",
        "|---|---|---|",
        f"| Gesamtrendite | {_pct(cs['total'], 0)} | {_pct(bs['total'], 0)} |",
        f"| Rendite pro Jahr (CAGR) | {_pct(cs['cagr'])} | {_pct(bs['cagr'])} |",
        f"| Max. Drawdown | {_pct(cs['max_dd']).lstrip('+')} | {_pct(bs['max_dd']).lstrip('+')} |",
        f"| Schwankung pro Jahr | {_pct(cs['vol']).lstrip('+')} | {_pct(bs['vol']).lstrip('+')} |",
        f"| Sharpe Ratio | {_num(cs['sharpe'])} | {_num(bs['sharpe'])} |",
        f"| Trades im Depot | {len(taken)} | – |",
        "",
        "| Jahr | Strategie | S&P 500 |",
        "|---|---|---|",
    ]
    yr, yb = yearly_returns(curve), yearly_returns(bench)
    for year in yr.index:
        lines.append(f"| {year} | {_pct(yr[year])} | {_pct(yb.get(year, float('nan')))} |")
    lines += [
        "",
        "## 3. So liest du das",
        "",
        "- **Erwartungswert > 0 R** in beiden Hälften: Die Regeln hatten einen Vorteil. Unter ca. +0,1 R fressen "
        "Fehler in der Praxis den Vorteil meist auf.",
        "- **Depot vs. S&P 500:** Lohnt sich der Aufwand? Achte auf Rendite *und* Drawdown. Weniger Rendite bei "
        "deutlich kleinerem Drawdown kann trotzdem attraktiv sein.",
        "- **Längste Verlustserie:** So viele Verluste am Stück musst du aushalten können.",
        "",
        "## 4. Grenzen dieses Backtests",
        "",
        "- **Survivorship Bias:** Getestet werden nur Firmen, die *heute* im S&P 500 sind. Firmen, die "
        "abgestürzt und rausgeflogen sind, fehlen. Die echten Ergebnisse wären schlechter.",
        "- **Kein Quartalszahlen-Filter**, weil es keine historischen Termine gibt. Der Bot lässt diese Trades aus.",
        "- **Dividenden** der gehaltenen Aktien fehlen, der Vergleichsindex enthält sie.",
        "- Ausführung vereinfacht: Wenn Stop und Ziel am selben Tag berührt werden, zählt der Stop zuerst (vorsichtig).",
    ]
    return "\n".join(lines)


# --- Daten und Ablauf ----------------------------------------------------------------

def download_range(tickers: list[str], start: str, end: str | None, adjusted: bool = False) -> dict:
    import yfinance as yf
    from data import split_download

    result = {}
    for k in range(0, len(tickers), 100):
        chunk = tickers[k:k + 100]
        for attempt in range(3):
            try:
                raw = yf.download(chunk, start=start, end=end, interval="1d", auto_adjust=adjusted,
                                  actions=False, group_by="column", threads=True, progress=False,
                                  multi_level_index=True)
                result.update(split_download(raw, chunk))
                break
            except Exception as exc:  # noqa: BLE001
                print(f"Download-Fehler (Versuch {attempt + 1}/3): {exc}")
                time.sleep(10 * (attempt + 1))
        print(f"  Kurse geladen: {min(k + 100, len(tickers))}/{len(tickers)}")
    return result


def run(cfg, frames: dict, index_df: pd.DataFrame, bench_close: pd.Series, sectors: dict,
        start: str, n_universe: int) -> tuple[str, pd.DataFrame, pd.DataFrame]:
    t0 = time.time()
    inds = {t: strategy.add_indicators(df, cfg.RS_LOOKBACK_DAYS) for t, df in frames.items() if len(df) > 260}
    index_ind = strategy.add_indicators(index_df, cfg.RS_LOOKBACK_DAYS)
    signals = find_signals(inds, index_ind, sectors, cfg, start)
    print(f"Signale: {len(signals)} ({time.time() - t0:.0f} s)")
    trades = [simulate_trade(inds[s["ticker"]], s, cfg) for s in signals]
    trades = [t for t in trades if t]

    calendar = index_ind.index[index_ind.index >= pd.Timestamp(start)]
    closes = pd.DataFrame({t: d["Close"] for t, d in inds.items()}).reindex(calendar).ffill()
    curve, taken = simulate_portfolio(trades, closes, cfg)
    bench = bench_close.reindex(calendar).ffill().bfill()
    bench = bench / bench.iloc[0] * START_CAPITAL

    filled = [t for t in trades if t["filled"]]
    mid = calendar[len(calendar) // 2]
    halves = [
        (f"{calendar[0]:%Y} – {mid:%Y}", trade_stats([t for t in filled if t["entry_date"] < mid])),
        (f"{mid:%Y} – {calendar[-1]:%Y}", trade_stats([t for t in filled if t["entry_date"] >= mid])),
    ]
    report = build_report(signals, trades, trade_stats(filled), halves, curve, taken, bench, cfg,
                          start, n_universe, len(inds))
    trades_df = pd.DataFrame(trades)
    equity_df = pd.DataFrame({"Strategie": curve, "SP500": bench})
    return report, trades_df, equity_df


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backtest der Swing-Bot-Strategie")
    parser.add_argument("--start", default="2010-01-01", help="Startdatum (JJJJ-MM-TT)")
    parser.add_argument("--end", default=None, help="Enddatum (Standard: heute)")
    parser.add_argument("--out", default="backtest_results", help="Ordner für die Ergebnisse")
    args = parser.parse_args(argv)
    start = pd.Timestamp(args.start)  # prüft das Format
    warmup = (start - pd.Timedelta(days=WARMUP_DAYS)).strftime("%Y-%m-%d")

    from data import YahooFetcher

    cfg = default_config
    tickers, sectors, note = YahooFetcher().universe(cfg)
    if note:
        print(note)
    print(f"Lade Kurse für {len(tickers)} Aktien ab {warmup} …")
    frames = download_range(tickers, warmup, args.end)
    index_df = download_range([cfg.MARKET_INDEX], warmup, args.end).get(cfg.MARKET_INDEX)
    spy = download_range(["SPY"], warmup, args.end, adjusted=True).get("SPY")
    if index_df is None or spy is None or not frames:
        raise SystemExit("Keine Kursdaten erhalten. Ist Yahoo erreichbar?")

    report, trades_df, equity_df = run(cfg, frames, index_df, spy["Close"], sectors, args.start, len(tickers))

    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "bericht.md"), "w", encoding="utf-8") as fh:
        fh.write(report)
    trades_df.to_csv(os.path.join(args.out, "trades.csv"), index=False)
    equity_df.to_csv(os.path.join(args.out, "depotverlauf.csv"))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(report + "\n")
    print("\n" + report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
