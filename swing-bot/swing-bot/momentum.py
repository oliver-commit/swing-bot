#!/usr/bin/env python3
"""Backtest eines wöchentlichen Momentum-Depots.

Die Regeln wurden VOR dem ersten Lauf festgelegt und werden danach nicht mehr
verändert (sonst passt man sie nur an die Vergangenheit an):

  - Universum: heutiger S&P 500, Kurs >= 10, Ø-Tagesumsatz >= 20 Mio.
  - Momentum: Rendite der letzten 12 Monate OHNE den letzten Monat
    (Kurs vor 21 Tagen / Kurs vor 252 Tagen − 1)
  - Nur Aktien über ihrem 200-Tage-Durchschnitt
  - Einmal pro Woche (letzter Handelstag) bewerten, handeln zur Eröffnung am Folgetag
  - Depot: 10 Aktien, beim Kauf je 10 % des Depotwerts
  - Verkaufen, wenn eine Aktie aus den Top 20 fällt oder unter den SMA200 rutscht
  - Marktfilter: S&P 500 unter SMA200 -> keine neuen Käufe (Bestand bleibt nach den Regeln)
  - Kosten 0,1 % je Kauf/Verkauf

Entwicklungszeitraum 2010–2018 und Prüfzeitraum ab 2019 werden getrennt ausgewiesen.

Aufruf:  python momentum.py --start 2010-01-01 --out results
"""
from __future__ import annotations

import argparse
import math
import os

import numpy as np
import pandas as pd

import config as default_config
from backtest import COST_PER_SIDE, START_CAPITAL, curve_stats, download_range, yearly_returns, _num, _pct

N_HOLDINGS = 10
SELL_RANK = 20
MOM_LONG, MOM_SKIP = 252, 21
TEST_START = "2019-01-01"
WARMUP_DAYS = 420


def prepare(frames: dict, cfg) -> dict[str, pd.DataFrame]:
    """Kurs-Tabellen (Datum × Ticker) für Eröffnung, Schluss, SMA200, Umsatz, Momentum."""
    opens = pd.DataFrame({t: d["Open"] for t, d in frames.items()}).sort_index()
    closes = pd.DataFrame({t: d["Close"] for t, d in frames.items()}).sort_index()
    volume = pd.DataFrame({t: d["Volume"] for t, d in frames.items()}).sort_index()
    return {
        "open": opens,
        "close": closes,
        "sma200": closes.rolling(200, min_periods=200).mean(),
        "dollar_vol": (closes * volume).rolling(20).mean(),
        "mom": closes.shift(MOM_SKIP) / closes.shift(MOM_LONG) - 1,
    }


def rebalance_days(calendar: pd.DatetimeIndex) -> set:
    """Letzter Handelstag jeder Kalenderwoche."""
    s = pd.Series(calendar, index=calendar)
    iso = calendar.isocalendar()
    return set(s.groupby([iso.year.values, iso.week.values]).max())


def simulate(tables: dict, market_ok: pd.Series, calendar: pd.DatetimeIndex, cfg,
             n: int = N_HOLDINGS, sell_rank: int = SELL_RANK, cost: float = COST_PER_SIDE,
             start_capital: float = START_CAPITAL) -> tuple[pd.Series, pd.Series, list[dict]]:
    o = tables["open"].reindex(calendar)
    c = tables["close"].reindex(calendar)
    c_ff = c.ffill()
    sma, dv, mom = (tables[k].reindex(calendar) for k in ("sma200", "dollar_vol", "mom"))
    rebal = rebalance_days(calendar)

    cash, equity_prev = float(start_capital), float(start_capital)
    holdings: dict[str, dict] = {}
    pending_sell, pending_buy = [], []
    trades, curve, invested = [], [], []
    for day in calendar:
        # 1. Aufträge vom letzten Bewertungstag zur Eröffnung ausführen
        for t in pending_sell:
            px = o.at[day, t]
            if t in holdings and not np.isnan(px):
                h = holdings.pop(t)
                cash += h["shares"] * px * (1 - cost)
                trades.append({"ticker": t, "entry_date": h["date"], "entry": h["entry"], "exit_date": day,
                               "exit": px, "return": px * (1 - cost) / (h["entry"] * (1 + cost)) - 1,
                               "days": (day - h["date"]).days})
        for t in pending_buy:
            px = o.at[day, t]
            if t in holdings or np.isnan(px) or len(holdings) >= n:
                continue
            budget = min(equity_prev / n, cash)
            shares = math.floor(budget / (px * (1 + cost)))
            if shares < 1:
                continue
            cash -= shares * px * (1 + cost)
            holdings[t] = {"shares": shares, "entry": px, "date": day}
        pending_sell, pending_buy = [], []

        # 2. Bewertung zum Schlusskurs
        stock_value = sum(h["shares"] * c_ff.at[day, t] for t, h in holdings.items())
        equity_prev = cash + stock_value
        curve.append(equity_prev)
        invested.append(stock_value / equity_prev if equity_prev > 0 else 0.0)

        # 3. Wöchentliche Bewertung -> Aufträge für den nächsten Handelstag
        if day in rebal:
            eligible = (
                mom.loc[day].notna() & (c.loc[day] >= cfg.MIN_PRICE)
                & (dv.loc[day] >= cfg.MIN_DOLLAR_VOLUME) & (c.loc[day] > sma.loc[day])
            )
            ranking = mom.loc[day][eligible].sort_values(ascending=False)
            rank = {t: k + 1 for k, t in enumerate(ranking.index)}
            pending_sell = [t for t in holdings if rank.get(t, math.inf) > sell_rank]
            if bool(market_ok.get(day, False)):
                free = n - (len(holdings) - len(pending_sell))
                pending_buy = [t for t in ranking.index if t not in holdings][:max(free, 0)]

    return (pd.Series(curve, index=calendar, name="Momentum"),
            pd.Series(invested, index=calendar, name="investiert"), trades)


def period_rows(curve: pd.Series, bench: pd.Series, label: str, start, end) -> list[str]:
    seg_c = curve[(curve.index >= start) & (curve.index <= end)]
    seg_b = bench[(bench.index >= start) & (bench.index <= end)]
    if len(seg_c) < 30:
        return []
    cs, bs = curve_stats(seg_c), curve_stats(seg_b)
    return [f"| {label} | {_pct(cs['cagr'])} | {_pct(bs['cagr'])} | {_pct(cs['max_dd']).lstrip('+')} | "
            f"{_pct(bs['max_dd']).lstrip('+')} | {_num(cs['sharpe'])} | {_num(bs['sharpe'])} |"]


def build_report(curve, bench, invested, trades, n_universe, n_data) -> str:
    end = curve.index[-1]
    test_start = pd.Timestamp(TEST_START)
    lines = [
        "# Backtest Momentum-Depot (wöchentlich)",
        "",
        f"Zeitraum **{curve.index[0]:%d.%m.%Y} – {end:%d.%m.%Y}** · Universum: {n_data} von {n_universe} Aktien "
        f"des heutigen S&P 500 · {N_HOLDINGS} Aktien · Kosten 0,10 % je Kauf/Verkauf",
        "",
        "## Ergebnis nach Zeitraum",
        "",
        "Der **Prüfzeitraum** zählt. Die Regeln standen fest, bevor irgendein Ergebnis bekannt war.",
        "",
        "| Zeitraum | CAGR Strategie | CAGR S&P 500 | Max. DD Strategie | Max. DD S&P 500 | Sharpe Strategie | Sharpe S&P 500 |",
        "|---|---|---|---|---|---|---|",
    ]
    lines += period_rows(curve, bench, f"Entwicklung {curve.index[0]:%Y}–2018", curve.index[0], test_start - pd.Timedelta(days=1))
    lines += period_rows(curve, bench, f"**Prüfung 2019–{end:%Y}**", test_start, end)
    lines += period_rows(curve, bench, "Gesamt", curve.index[0], end)

    cs, bs = curve_stats(curve), curve_stats(bench)
    rets = [t["return"] for t in trades]
    years = (end - curve.index[0]).days / 365.25
    lines += [
        "",
        "## Kennzahlen gesamt",
        "",
        "| | Strategie | S&P 500 (SPY inkl. Dividenden) |",
        "|---|---|---|",
        f"| Gesamtrendite | {_pct(cs['total'], 0)} | {_pct(bs['total'], 0)} |",
        f"| Schwankung pro Jahr | {_pct(cs['vol']).lstrip('+')} | {_pct(bs['vol']).lstrip('+')} |",
        f"| Ø investiert | {_pct(float(invested.mean())).lstrip('+')} | 100 % |",
    ]
    if rets:
        wins = [r for r in rets if r > 0]
        lines += [
            f"| Abgeschlossene Trades | {len(rets)} ({_num(len(rets) / years, 0)} pro Jahr) | – |",
            f"| Trefferquote | {_pct(len(wins) / len(rets)).lstrip('+')} | – |",
            f"| Ø Gewinn / Ø Verlust | {_pct(float(np.mean(wins)) if wins else 0)} / "
            f"{_pct(float(np.mean([r for r in rets if r <= 0])) if len(wins) < len(rets) else 0)} | – |",
            f"| Ø Haltedauer | {_num(float(np.mean([t['days'] for t in trades])), 0)} Kalendertage | – |",
        ]
    lines += ["", "| Jahr | Strategie | S&P 500 |", "|---|---|---|"]
    yr, yb = yearly_returns(curve), yearly_returns(bench)
    for year in yr.index:
        lines.append(f"| {year} | {_pct(yr[year])} | {_pct(yb.get(year, float('nan')))} |")
    lines += [
        "",
        "## So liest du das",
        "",
        "- Entscheidend ist der **Prüfzeitraum**: Schlägt die Strategie dort den S&P 500 bei Rendite *oder* "
        "liefert ähnliche Rendite mit klar kleinerem Drawdown?",
        "- Ist sie nur im Entwicklungszeitraum gut, war es vermutlich Glück.",
        "",
        "## Grenzen",
        "",
        "- **Survivorship Bias:** nur Firmen des *heutigen* S&P 500. Bei Momentum wiegt das schwer, weil "
        "gerade die heutigen Gewinner in der Vergangenheit stark gestiegen sind. Die echten Ergebnisse wären schlechter.",
        "- Dividenden der gehaltenen Aktien fehlen, der Vergleichsindex enthält sie.",
        "- Steuern (27,5 % KESt auf jeden realisierten Gewinn) sind nicht berücksichtigt. Sie treffen eine "
        "Strategie mit vielen Verkäufen härter als Kaufen und Halten.",
    ]
    return "\n".join(lines)


def run(cfg, frames: dict, index_df: pd.DataFrame, bench_close: pd.Series, start: str, n_universe: int):
    tables = prepare({t: d for t, d in frames.items() if len(d) > 260}, cfg)
    idx_close = index_df["Close"].sort_index()
    market_ok = idx_close > idx_close.rolling(200).mean()
    calendar = idx_close.index[idx_close.index >= pd.Timestamp(start)]
    curve, invested, trades = simulate(tables, market_ok, calendar, cfg)
    bench = bench_close.reindex(calendar).ffill().bfill()
    bench = bench / bench.iloc[0] * START_CAPITAL
    report = build_report(curve, bench, invested, trades, n_universe, tables["close"].shape[1])
    return report, pd.DataFrame(trades), pd.DataFrame({"Momentum": curve, "SP500": bench, "investiert": invested})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backtest Momentum-Depot")
    parser.add_argument("--start", default="2010-01-01")
    parser.add_argument("--end", default=None)
    parser.add_argument("--out", default="backtest_results")
    args = parser.parse_args(argv)
    warmup = (pd.Timestamp(args.start) - pd.Timedelta(days=WARMUP_DAYS)).strftime("%Y-%m-%d")

    from data import YahooFetcher

    cfg = default_config
    tickers, _, note = YahooFetcher().universe(cfg)
    if note:
        print(note)
    print(f"Lade Kurse für {len(tickers)} Aktien ab {warmup} …")
    frames = download_range(tickers, warmup, args.end)
    index_df = download_range([cfg.MARKET_INDEX], warmup, args.end).get(cfg.MARKET_INDEX)
    spy = download_range(["SPY"], warmup, args.end, adjusted=True).get("SPY")
    if index_df is None or spy is None or not frames:
        raise SystemExit("Keine Kursdaten erhalten. Ist Yahoo erreichbar?")

    report, trades_df, equity_df = run(cfg, frames, index_df, spy["Close"], args.start, len(tickers))
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "momentum_bericht.md"), "w", encoding="utf-8") as fh:
        fh.write(report)
    trades_df.to_csv(os.path.join(args.out, "momentum_trades.csv"), index=False)
    equity_df.to_csv(os.path.join(args.out, "momentum_depotverlauf.csv"))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(report + "\n")
    print("\n" + report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
