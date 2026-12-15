#!/usr/bin/env python3
"""Backtest: Kaufen, wenn mehrere Insider ihre eigenen Aktien kaufen, 12 Monate halten.

Die Regeln wurden VOR dem ersten Lauf festgelegt und werden danach nicht verändert:

  - Daten: SEC Insider Transactions Data Sets (Form 4), ab 2006
  - Nur echte Börsenkäufe (Transaktionscode P, erworben) aus Original-Form-4-Meldungen
  - Nur Officer (Vorstand/Management) oder Director (Aufsichtsrat/Board)
  - Cluster: mind. 2 verschiedene Insider melden Käufe innerhalb von 30 Tagen,
    zusammen mind. 100.000 USD. Danach 365 Tage kein neues Signal für dieselbe Firma
  - Handelbar: Kurs >= 5 USD, Ø-Tagesumsatz (20 Tage) >= 1 Mio. USD am Signaltag
  - Kauf zur Eröffnung am Handelstag NACH der Meldung, Verkauf zur Eröffnung nach 12 Monaten
  - Depot: max. 20 Positionen, je 1/20 des Depotwerts, bei Andrang größter Kaufbetrag zuerst
  - Kosten 0,2 % je Kauf/Verkauf (viele kleine Firmen mit größeren Spreads)
  - Vergleich: S&P 500 (SPY) und Russell 2000 (IWM), jeweils inkl. Dividenden
  - Entwicklung 2006–2015, Prüfung ab 2016

Aufruf:  python insider.py --out results
"""
from __future__ import annotations

import argparse
import csv
import io
import math
import os
import re
import time
import zipfile
from datetime import date

import numpy as np
import pandas as pd

from backtest import curve_stats, yearly_returns, _num, _pct

START_YEAR = 2006
TEST_START = pd.Timestamp("2016-01-01")
WINDOW_DAYS = 30
MIN_INSIDERS = 2
MIN_VALUE = 100_000
COOLDOWN_DAYS = 365
MIN_PRICE = 5.0
MIN_DOLLAR_VOLUME = 1_000_000
HOLD_DAYS = 365
MAX_POSITIONS = 20
COST_PER_SIDE = 0.002
START_CAPITAL = 100_000

SEC_URLS = [
    "https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/{q}_form345.zip",
    "https://www.sec.gov/files/datastandardsinnovation/data/insider-transactions-data-sets/{q}_form345.zip",
]
FAIL_FAST_AFTER = 3  # so viele Quartale am Anfang ohne Erfolg -> abbrechen statt stundenlang probieren

# Spaltenreihenfolge laut SEC-Dokumentation (falls eine Datei keine Kopfzeile hat)
COLUMNS = {
    "SUBMISSION": ["ACCESSION_NUMBER", "FILING_DATE", "PERIOD_OF_REPORT", "DATE_OF_ORIG_SUB", "NO_SECURITIES_OWNED",
                   "NOT_SUBJECT_SEC16", "FORM3_HOLDING_REPORTED", "FORM4_TRANS_REPORTED", "DOCUMENT_TYPE",
                   "ISSUERCIK", "ISSUERNAME", "ISSUERTRADINGSYMBOL", "REMARKS"],
    "REPORTINGOWNER": ["ACCESSION_NUMBER", "RPTOWNERCIK", "RPTOWNERNAME", "RPTOWNER_RELATIONSHIP", "RPTOWNER_TITLE",
                       "RPTOWNER_TXT", "RPTOWNER_STREET1", "RPTOWNER_STREET2", "RPTOWNER_CITY", "RPTOWNER_STATE",
                       "RPTOWNER_ZIPCODE", "RPTOWNER_STATE_DESC", "FILE_NUMBER"],
    "NONDERIV_TRANS": ["ACCESSION_NUMBER", "NONDERIV_TRANS_SK", "SECURITY_TITLE", "SECURITY_TITLE_FN", "TRANS_DATE",
                       "TRANS_DATE_FN", "DEEMED_EXECUTION_DATE", "DEEMED_EXECUTION_DATE_FN", "TRANS_FORM_TYPE",
                       "TRANS_CODE", "EQUITY_SWAP_INVOLVED", "EQUITY_SWAP_TRANS_CD_FN", "TRANS_TIMELINESS",
                       "TRANS_TIMELINESS_FN", "TRANS_SHARES", "TRANS_SHARES_FN", "TRANS_PRICEPERSHARE",
                       "TRANS_PRICEPERSHARE_FN", "TRANS_ACQUIRED_DISP_CD", "TRANS_ACQUIRED_DISP_CD_FN",
                       "SHRS_OWND_FOLWNG_TRANS", "SHRS_OWND_FOLWNG_TRANS_FN", "VALU_OWND_FOLWNG_TRANS",
                       "VALU_OWND_FOLWNG_TRANS_FN", "DIRECT_INDIRECT_OWNERSHIP", "DIRECT_INDIRECT_OWNERSHIP_FN",
                       "NATURE_OF_OWNERSHIP", "NATURE_OF_OWNERSHIP_FN"],
}


# --- 1. SEC-Daten -------------------------------------------------------------------

def _parse_dates(s: pd.Series) -> pd.Series:
    """SEC-Format DD-MON-YYYY (z. B. 05-JAN-2015), sonst automatische Erkennung."""
    s = s.astype(str).str.strip()
    out = pd.to_datetime(s.str.title(), format="%d-%b-%Y", errors="coerce")
    missing = out.isna() & s.ne("") & s.ne("nan")
    if missing.any():
        out[missing] = pd.to_datetime(s[missing], errors="coerce")
    return out


def read_table(zf: zipfile.ZipFile, name: str, usecols: list[str]) -> pd.DataFrame:
    member = next((m for m in zf.namelist()
                   if os.path.basename(m).upper().startswith(name) and m.lower().endswith((".tsv", ".txt"))), None)
    if member is None:
        raise ValueError(f"{name} nicht im ZIP gefunden: {zf.namelist()}")
    with zf.open(member) as fh:
        first = fh.readline().decode("utf-8", errors="replace")
    has_header = "ACCESSION_NUMBER" in first.upper()
    with zf.open(member) as fh:
        df = pd.read_csv(
            io.TextIOWrapper(fh, encoding="utf-8", errors="replace"), sep="\t", dtype=str,
            quoting=csv.QUOTE_NONE, on_bad_lines="skip", keep_default_na=False,
            header=0 if has_header else None, names=None if has_header else COLUMNS[name],
        )
    df.columns = [str(c).strip().upper() for c in df.columns]
    return df[[c for c in usecols if c in df.columns]]


def parse_quarter(raw: bytes) -> pd.DataFrame:
    """Alle Insider-Börsenkäufe eines Quartals (eine Zeile pro Transaktion)."""
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        nd = read_table(zf, "NONDERIV_TRANS", ["ACCESSION_NUMBER", "NONDERIV_TRANS_SK", "TRANS_DATE", "TRANS_CODE",
                                               "TRANS_SHARES", "TRANS_PRICEPERSHARE", "TRANS_ACQUIRED_DISP_CD"])
        nd = nd[(nd["TRANS_CODE"].str.strip().str.upper() == "P")
                & (nd["TRANS_ACQUIRED_DISP_CD"].str.strip().str.upper() == "A")]
        sub = read_table(zf, "SUBMISSION", ["ACCESSION_NUMBER", "FILING_DATE", "DOCUMENT_TYPE", "ISSUERCIK",
                                            "ISSUERNAME", "ISSUERTRADINGSYMBOL"])
        sub = sub[sub["DOCUMENT_TYPE"].str.strip() == "4"]
        own = read_table(zf, "REPORTINGOWNER", ["ACCESSION_NUMBER", "RPTOWNERCIK", "RPTOWNER_RELATIONSHIP",
                                                "RPTOWNER_TITLE"])
        own = own.drop_duplicates("ACCESSION_NUMBER")  # gemeinsame Meldungen: erster Eigentümer

    df = nd.merge(sub, on="ACCESSION_NUMBER").merge(own, on="ACCESSION_NUMBER")
    df = df.drop_duplicates(["ACCESSION_NUMBER", "NONDERIV_TRANS_SK"])
    rel = df["RPTOWNER_RELATIONSHIP"].str.upper()
    df = df[rel.str.contains("OFFICER") | rel.str.contains("DIRECTOR")]
    shares = pd.to_numeric(df["TRANS_SHARES"], errors="coerce")
    price = pd.to_numeric(df["TRANS_PRICEPERSHARE"], errors="coerce")
    out = pd.DataFrame({
        "filing_date": _parse_dates(df["FILING_DATE"]),
        "trans_date": _parse_dates(df["TRANS_DATE"]),
        "issuer_cik": df["ISSUERCIK"].str.strip().str.lstrip("0"),
        "issuer": df["ISSUERNAME"].str.strip(),
        "ticker": df["ISSUERTRADINGSYMBOL"].map(clean_ticker),
        "owner_cik": df["RPTOWNERCIK"].str.strip().str.lstrip("0"),
        "relationship": df["RPTOWNER_RELATIONSHIP"].str.strip(),
        "title": df["RPTOWNER_TITLE"].str.strip(),
        "shares": shares,
        "price": price,
        "value": shares * price,
    })
    return out[(out["value"] > 0) & out["filing_date"].notna() & out["issuer_cik"].ne("")].reset_index(drop=True)


def clean_ticker(raw) -> str | None:
    t = str(raw or "").strip().upper().replace(" ", "").replace(".", "-")
    if not t or t in {"NONE", "N/A", "NA", "NAN", "-"} or not re.fullmatch(r"[A-Z0-9\-]{1,8}", t):
        return None
    return t


def quarters(start_year: int, today: date) -> list[str]:
    return [f"{y}q{q}" for y in range(start_year, today.year + 1) for q in range(1, 5)
            if (y, q) <= (today.year, (today.month - 1) // 3 + 1)]


def _snippet(text: str, n: int = 160) -> str:
    """Kurzer, lesbarer Auszug aus einer Fehlerseite."""
    plain = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", plain).strip()[:n]


def fetch_quarter(q: str, session, headers: dict) -> tuple[bytes | None, list[str]]:
    import requests

    problems = []
    for url in SEC_URLS:
        for attempt in range(3):
            try:
                resp = session.get(url.format(q=q), headers=headers, timeout=120)
            except requests.RequestException as exc:
                problems.append(f"Verbindungsfehler {exc.__class__.__name__}")
                time.sleep(3 * (attempt + 1))
                continue
            if resp.status_code == 200 and resp.content[:2] == b"PK":
                return resp.content, problems
            problems.append(f"HTTP {resp.status_code}: {_snippet(resp.text)}")
            if resp.status_code in (429, 503):
                time.sleep(10 * (attempt + 1))
                continue
            break
    return None, problems


def download_sec(start_year: int, user_agent: str, cache_dir: str | None = None, session=None) -> pd.DataFrame:
    import requests

    session = session or requests.Session()
    headers = {"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"}
    print(f"Absenderkennung für die SEC: {user_agent!r}")
    frames, missing, failed_in_row = [], [], 0
    for q in quarters(start_year, date.today()):
        cached = os.path.join(cache_dir, f"{q}.parquet") if cache_dir else None
        if cached and os.path.exists(cached):
            frames.append(pd.read_parquet(cached))
            continue
        raw, problems = fetch_quarter(q, session, headers)
        if raw is None:
            missing.append(q)
            print(f"  {q}: nicht geladen. {' | '.join(dict.fromkeys(problems))}")
            failed_in_row += 1
            if not frames and failed_in_row >= FAIL_FAST_AFTER:
                raise SystemExit(
                    "Die SEC liefert keine Daten (siehe Antworten oben). Abbruch nach "
                    f"{FAIL_FAST_AFTER} Quartalen. Häufigste Ursache: Absenderkennung. Lege das Secret "
                    "SEC_USER_AGENT mit deinem Namen und deiner E-Mail an, z. B. 'Max Muster max@example.com'."
                )
            continue
        failed_in_row = 0
        part = parse_quarter(raw)
        print(f"  {q}: {len(part)} Insider-Käufe")
        if cached:
            part.to_parquet(cached)
        frames.append(part)
        time.sleep(0.3)
    if missing:
        print(f"Nicht verfügbare Quartale: {', '.join(missing)}")
    if not frames:
        raise SystemExit("Keine SEC-Daten erhalten.")
    return pd.concat(frames, ignore_index=True)


# --- 2. Signale ------------------------------------------------------------------

def find_clusters(purchases: pd.DataFrame, window_days: int = WINDOW_DAYS, min_insiders: int = MIN_INSIDERS,
                  min_value: float = MIN_VALUE, cooldown_days: int = COOLDOWN_DAYS) -> pd.DataFrame:
    """Signal am ersten Meldetag, an dem die Cluster-Bedingung erfüllt ist."""
    rows = []
    p = purchases.sort_values(["issuer_cik", "filing_date"])
    for cik, g in p.groupby("issuer_cik", sort=False):
        dates = g["filing_date"].to_numpy()
        owners = g["owner_cik"].to_numpy()
        values = g["value"].to_numpy()
        last_signal = None
        for d in np.unique(dates):
            if last_signal is not None and d < last_signal + np.timedelta64(cooldown_days, "D"):
                continue
            mask = (dates > d - np.timedelta64(window_days, "D")) & (dates <= d)
            n_ins = len(set(owners[mask]))
            total = float(values[mask].sum())
            if n_ins >= min_insiders and total >= min_value:
                tickers = [t for t in g["ticker"].to_numpy()[mask] if isinstance(t, str)]
                rows.append({"signal_date": pd.Timestamp(d), "issuer_cik": cik, "issuer": g["issuer"].iloc[-1],
                             "ticker": tickers[-1] if tickers else None, "insiders": n_ins, "value": total})
                last_signal = d
    return pd.DataFrame(rows, columns=["signal_date", "issuer_cik", "issuer", "ticker", "insiders", "value"])


# --- 3. Trades ----------------------------------------------------------------------

def evaluate_signals(signals: pd.DataFrame, prices: dict, bench: dict, cost: float = COST_PER_SIDE) -> pd.DataFrame:
    """Ein Trade pro Signal. Status: ok / ohne Kursdaten / nicht handelbar."""
    out = []
    for s in signals.itertuples(index=False):
        rec = s._asdict()
        df = prices.get(s.ticker) if s.ticker else None
        if df is None or df.empty:
            out.append({**rec, "status": "ohne Kursdaten"})
            continue
        idx = df.index
        before = idx[idx <= s.signal_date]
        after = np.flatnonzero(idx > s.signal_date)
        # Kurse müssen den Signaltag abdecken (sonst evtl. Ticker später neu vergeben)
        if len(before) == 0 or len(after) == 0 or (s.signal_date - before[-1]).days > 7:
            out.append({**rec, "status": "ohne Kursdaten"})
            continue
        last = df.loc[before[-1]]
        if last["Close"] < MIN_PRICE or last["dollar_vol"] < MIN_DOLLAR_VOLUME or np.isnan(last["dollar_vol"]):
            out.append({**rec, "status": "nicht handelbar"})
            continue
        j = after[0]
        entry_date, entry = idx[j], float(df["Open"].iloc[j])
        if not entry > 0:
            out.append({**rec, "status": "ohne Kursdaten"})
            continue
        target = entry_date + pd.Timedelta(days=HOLD_DAYS)
        later = np.flatnonzero(idx >= target)
        if len(later):
            k = later[0]
            exit_date, exit_px, how = idx[k], float(df["Open"].iloc[k]), "12 Monate"
        else:
            exit_date, exit_px, how = idx[-1], float(df["Close"].iloc[-1]), "Daten enden"
        if exit_date < target and exit_date >= pd.Timestamp(date.today()) - pd.Timedelta(days=10):
            how = "offen"
        ret = exit_px * (1 - cost) / (entry * (1 + cost)) - 1
        row = {**rec, "status": "ok", "entry_date": entry_date, "entry": entry, "exit_date": exit_date,
               "exit": exit_px, "exit_reason": how, "return": ret}
        for name, b in bench.items():
            b_entry, b_exit = _bench_price(b, entry_date, "Open"), _bench_price(b, exit_date, "Open" if how == "12 Monate" else "Close")
            row[f"excess_{name}"] = ret - (b_exit / b_entry - 1) if b_entry and b_exit else np.nan
        out.append(row)
    return pd.DataFrame(out)


def _bench_price(b: pd.DataFrame, day, col: str) -> float | None:
    sub = b.loc[b.index <= day, col]
    return float(sub.iloc[-1]) if len(sub) else None


# --- 4. Depot --------------------------------------------------------------------

def simulate_portfolio(trades: pd.DataFrame, prices: dict, calendar: pd.DatetimeIndex,
                       max_positions: int = MAX_POSITIONS, cost: float = COST_PER_SIDE,
                       start_capital: float = START_CAPITAL) -> tuple[pd.Series, int]:
    ok = trades[trades["status"] == "ok"].sort_values(["entry_date", "value"], ascending=[True, False])
    by_entry = {d: g for d, g in ok.groupby("entry_date")}
    closes = {t: prices[t]["Close"] for t in ok["ticker"].unique()}
    cash, equity_prev = float(start_capital), float(start_capital)
    positions, curve, taken = [], [], 0
    for day in calendar:
        # Verkäufe zur Eröffnung (12 Monate)
        for pos in [p for p in positions if p["exit_date"] <= day and p["reason"] == "12 Monate"]:
            cash += pos["shares"] * pos["exit"] * (1 - cost)
            positions.remove(pos)
        # Käufe zur Eröffnung
        if day in by_entry:
            for t in by_entry[day].itertuples(index=False):
                if len(positions) >= max_positions:
                    break
                if any(p["ticker"] == t.ticker for p in positions):
                    continue
                budget = min(equity_prev / max_positions, cash)
                shares = math.floor(budget / (t.entry * (1 + cost)))
                if shares < 1:
                    continue
                cash -= shares * t.entry * (1 + cost)
                positions.append({"ticker": t.ticker, "shares": shares, "exit_date": t.exit_date,
                                  "exit": t.exit, "reason": t.exit_reason})
                taken += 1
        # Bewertung zum Schluss
        value = cash
        for p in positions:
            c = closes[p["ticker"]]
            sub = c.loc[:day]
            value += p["shares"] * (float(sub.iloc[-1]) if len(sub) else 0.0)
        # Kursdaten enden (Übernahme, Delisting): zum letzten Schlusskurs raus
        for pos in [p for p in positions if p["reason"] != "12 Monate" and p["exit_date"] <= day]:
            if pos["reason"] == "Daten enden":
                cash += pos["shares"] * pos["exit"] * (1 - cost)
                positions.remove(pos)
        curve.append(value)
        equity_prev = value
    return pd.Series(curve, index=calendar, name="Insider"), taken


# --- 5. Bericht --------------------------------------------------------------------

def _event_table(ok: pd.DataFrame, label: str) -> str:
    if ok.empty:
        return f"| {label} | 0 | – | – | – | – | – |"
    return (f"| {label} | {len(ok)} | {_pct(ok['return'].mean())} | {_pct(ok['return'].median())} | "
            f"{_pct(ok['excess_SPY'].mean())} | {_pct(ok['excess_IWM'].mean())} | "
            f"{_pct((ok['excess_IWM'] > 0).mean()).lstrip('+')} |")


def build_report(purchases: pd.DataFrame, trades: pd.DataFrame, curve: pd.Series, bench_curves: dict,
                 taken: int) -> str:
    counts = trades["status"].value_counts()
    n_all = len(trades)
    ok = trades[(trades["status"] == "ok") & (trades["exit_reason"] != "offen")]
    lines = [
        "# Backtest Insider-Käufe (Cluster, 12 Monate halten)",
        "",
        f"Insider-Börsenkäufe in den SEC-Daten: {len(purchases):,} · Cluster-Signale: {n_all:,}".replace(",", "."),
        "",
        "| Status | Anzahl | Anteil |",
        "|---|---|---|",
    ]
    for status in ("ok", "nicht handelbar", "ohne Kursdaten"):
        n = int(counts.get(status, 0))
        lines.append(f"| {status} | {n} | {_pct(n / n_all if n_all else 0).lstrip('+')} |")
    ended = int((trades.get("exit_reason") == "Daten enden").sum()) if "exit_reason" in trades else 0
    lines += [
        "",
        f"**Achtung:** Für {int(counts.get('ohne Kursdaten', 0))} Signale hat Yahoo keine Kurse, meist weil die Firma "
        f"nicht mehr existiert (Pleite, Übernahme, Delisting). Bei weiteren {ended} Trades enden die Kurse vor Ablauf "
        "der 12 Monate. Pleiten fehlen dadurch zum Teil, die echten Ergebnisse wären schlechter.",
        "",
        "## 1. Alle Signale (je 12 Monate gehalten)",
        "",
        "Überrendite = Rendite der Aktie minus Rendite des Index im selben Zeitraum, nach 0,2 % Kosten je Seite.",
        "",
        "| Zeitraum | Trades | Ø Rendite | Median | Ø Überrendite vs. S&P 500 | Ø Überrendite vs. Russell 2000 | Anteil besser als Russell 2000 |",
        "|---|---|---|---|---|---|---|",
        _event_table(ok[ok["entry_date"] < TEST_START], f"Entwicklung {START_YEAR}–2015"),
        _event_table(ok[ok["entry_date"] >= TEST_START], "**Prüfung 2016–heute**"),
        _event_table(ok, "Gesamt"),
        "",
        "Der **Median** ist wichtig: Wenn der Durchschnitt deutlich über dem Median liegt, tragen wenige "
        "Ausreißer das Ergebnis.",
        "",
        "| Signaljahr | Trades | Ø Überrendite vs. Russell 2000 |",
        "|---|---|---|",
    ]
    for year, g in ok.groupby(ok["entry_date"].dt.year):
        lines.append(f"| {year} | {len(g)} | {_pct(g['excess_IWM'].mean())} |")

    cs = curve_stats(curve)
    lines += [
        "",
        f"## 2. Depot ({_num(START_CAPITAL, 0)} Start, max. {MAX_POSITIONS} Positionen à 1/{MAX_POSITIONS})",
        "",
        "| Zeitraum | Strategie | S&P 500 | Russell 2000 |",
        "|---|---|---|---|",
    ]
    end = curve.index[-1]
    for label, a, b in (("Entwicklung", curve.index[0], TEST_START - pd.Timedelta(days=1)),
                        ("**Prüfung**", TEST_START, end), ("Gesamt", curve.index[0], end)):
        segs = [s[(s.index >= a) & (s.index <= b)] for s in (curve, bench_curves["SPY"], bench_curves["IWM"])]
        if min(len(s) for s in segs) < 30:
            continue
        st = [curve_stats(s) for s in segs]
        lines.append(f"| {label} CAGR | {_pct(st[0]['cagr'])} | {_pct(st[1]['cagr'])} | {_pct(st[2]['cagr'])} |")
        lines.append(f"| {label} max. Drawdown | {_pct(st[0]['max_dd']).lstrip('+')} | "
                     f"{_pct(st[1]['max_dd']).lstrip('+')} | {_pct(st[2]['max_dd']).lstrip('+')} |")
    lines += [
        f"| Sharpe Ratio gesamt | {_num(cs['sharpe'])} | {_num(curve_stats(bench_curves['SPY'])['sharpe'])} | "
        f"{_num(curve_stats(bench_curves['IWM'])['sharpe'])} |",
        f"| Trades im Depot | {taken} | – | – |",
        "",
        "| Jahr | Strategie | S&P 500 | Russell 2000 |",
        "|---|---|---|---|",
    ]
    yr = yearly_returns(curve)
    ys, yi = yearly_returns(bench_curves["SPY"]), yearly_returns(bench_curves["IWM"])
    for year in yr.index:
        lines.append(f"| {year} | {_pct(yr[year])} | {_pct(ys.get(year, float('nan')))} | "
                     f"{_pct(yi.get(year, float('nan')))} |")
    lines += [
        "",
        "## 3. Grenzen",
        "",
        "- **Fehlende Pleiten:** siehe Achtung oben. Je höher der Anteil „ohne Kursdaten“, desto mehr ist das "
        "Ergebnis geschönt.",
        "- **Wiederverwendete Ticker:** Wird ein Kürzel später an eine andere Firma vergeben, kann es falsche "
        "Kurse geben. Signale ohne Kurse rund um den Signaltag werden deshalb verworfen.",
        "- **Kosten:** 0,2 % je Seite sind für kleine Firmen eher optimistisch.",
        "- **Steuern** (27,5 % KESt) sind nicht berücksichtigt.",
    ]
    return "\n".join(lines)


# --- 6. Ablauf ----------------------------------------------------------------------

def download_prices(tickers: list[str], start: str) -> dict:
    """Bereinigte Kurse (inkl. Dividenden) von Yahoo, mit Pause bei Sperren."""
    import yfinance as yf
    from data import split_download

    result: dict[str, pd.DataFrame] = {}
    for k in range(0, len(tickers), 100):
        chunk = tickers[k:k + 100]
        got: dict = {}
        for attempt in range(3):
            try:
                raw = yf.download(chunk, start=start, interval="1d", auto_adjust=True, actions=False,
                                  group_by="column", threads=True, progress=False, multi_level_index=True)
                got = split_download(raw, chunk)
            except Exception as exc:  # noqa: BLE001
                print(f"  Download-Fehler: {exc}")
            if len(got) >= 0.2 * len(chunk) or attempt == 2:
                break
            print("  Wenige Kurse erhalten, vermutlich Sperre bei Yahoo: warte 60 s")
            time.sleep(60)
        for t, df in got.items():
            small = pd.DataFrame({"Open": df["Open"], "Close": df["Close"]}, dtype="float32")
            small["dollar_vol"] = (df["Close"] * df["Volume"]).rolling(20).mean().astype("float32")
            result[t] = small
        print(f"  Kurse: {min(k + 100, len(tickers))}/{len(tickers)} Ticker abgefragt, {len(result)} gefunden")
        time.sleep(1)
    return result


def run(purchases: pd.DataFrame, prices: dict, bench: dict) -> tuple[str, pd.DataFrame, pd.DataFrame]:
    signals = find_clusters(purchases)
    print(f"Cluster-Signale: {len(signals)}")
    trades = evaluate_signals(signals, prices, bench)
    calendar = bench["SPY"].index[bench["SPY"].index >= pd.Timestamp(f"{START_YEAR}-01-01")]
    curve, taken = simulate_portfolio(trades, prices, calendar)
    bench_curves = {}
    for name, b in bench.items():
        s = b["Close"].reindex(calendar).ffill().bfill().astype(float)
        bench_curves[name] = s / s.iloc[0] * START_CAPITAL
    report = build_report(purchases, trades, curve, bench_curves, taken)
    equity = pd.DataFrame({"Insider": curve, **{k: v for k, v in bench_curves.items()}})
    return report, trades, equity


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backtest Insider-Käufe")
    parser.add_argument("--out", default="backtest_results")
    parser.add_argument("--cache", default=None, help="Ordner zum Zwischenspeichern der SEC-Daten")
    args = parser.parse_args(argv)
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER", "swingbot")
    user_agent = os.environ.get("SEC_USER_AGENT", "").strip() or f"SwingBot Research {owner}@users.noreply.github.com"

    print("Lade SEC-Insiderdaten …")
    if args.cache:
        os.makedirs(args.cache, exist_ok=True)
    purchases = download_sec(START_YEAR, user_agent, args.cache)
    signals_tickers = sorted({t for t in find_clusters(purchases)["ticker"] if isinstance(t, str)})
    print(f"Lade Kurse für {len(signals_tickers)} Ticker …")
    start = f"{START_YEAR - 1}-10-01"
    prices = download_prices(signals_tickers, start)
    bench = {k: v for k, v in download_prices(["SPY", "IWM"], start).items()}
    if set(bench) != {"SPY", "IWM"}:
        raise SystemExit("Keine Indexdaten (SPY/IWM) erhalten. Ist Yahoo erreichbar?")

    report, trades, equity = run(purchases, prices, bench)
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "insider_bericht.md"), "w", encoding="utf-8") as fh:
        fh.write(report)
    trades.to_csv(os.path.join(args.out, "insider_signale.csv"), index=False)
    equity.to_csv(os.path.join(args.out, "insider_depotverlauf.csv"))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(report + "\n")
    print("\n" + report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
