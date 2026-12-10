"""Datenabruf: Aktienliste, Kursdaten, Quartalszahlen-Termine, Währungen.

Nutzt yfinance (inoffizieller Zugriff auf Yahoo Finance). Wenn Yahoo etwas
ändert, hilft meist ein Update: pip install -U yfinance
"""
from __future__ import annotations

import io
import time
from datetime import date, datetime

import pandas as pd
import requests
import yfinance as yf

FIELDS = ["Open", "High", "Low", "Close", "Volume"]
WIKI_SP500 = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
USER_AGENT = "swing-bot/1.0 (private screener; python-requests)"


# --- Universum ---------------------------------------------------------------

def get_sp500() -> tuple[list[str], dict[str, str]]:
    """Aktuelle S&P-500-Liste mit Sektoren von Wikipedia."""
    resp = requests.get(WIKI_SP500, headers={"User-Agent": USER_AGENT}, timeout=30)
    resp.raise_for_status()
    for table in pd.read_html(io.StringIO(resp.text)):
        if "Symbol" not in table.columns:
            continue
        symbols = [str(s).strip().replace(".", "-") for s in table["Symbol"]]
        sector_col = next((c for c in table.columns if "Sector" in str(c)), None)
        sectors = dict(zip(symbols, table[sector_col].astype(str))) if sector_col else {}
        return symbols, sectors
    raise ValueError("Keine Tabelle mit der Spalte 'Symbol' gefunden")


def read_tickers_file(path: str) -> tuple[list[str], dict[str, str]]:
    """tickers.txt: ein Symbol pro Zeile, optional ', Sektor'. # = Kommentar."""
    tickers, sectors = [], {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            parts = [p.strip() for p in line.split(",", 1)]
            symbol = parts[0].upper()
            tickers.append(symbol)
            if len(parts) > 1 and parts[1]:
                sectors[symbol] = parts[1]
    return tickers, sectors


# --- Kursdaten -----------------------------------------------------------------

def _clean(df: pd.DataFrame) -> pd.DataFrame | None:
    if not set(FIELDS).issubset(df.columns):
        return None
    df = df[FIELDS].dropna(subset=["Open", "High", "Low", "Close"]).copy()
    if df.empty:
        return None
    idx = pd.DatetimeIndex(df.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    df.index = idx.normalize()
    df = df[~df.index.duplicated(keep="last")].sort_index()
    df["Volume"] = df["Volume"].fillna(0)
    return df


def split_download(raw: pd.DataFrame | None, tickers: list[str]) -> dict[str, pd.DataFrame]:
    """Zerlegt das Ergebnis von yf.download in ein DataFrame pro Ticker.

    Kommt mit beiden Spalten-Layouts zurecht: (Feld, Ticker) und (Ticker, Feld).
    """
    out: dict[str, pd.DataFrame] = {}
    if raw is None or raw.empty:
        return out
    cols = raw.columns
    if isinstance(cols, pd.MultiIndex):
        level0 = {str(v) for v in cols.get_level_values(0)}
        field_level = 0 if level0 & set(FIELDS) else 1
        ticker_level = 1 - field_level
        for ticker in cols.get_level_values(ticker_level).unique():
            sub = raw.xs(ticker, axis=1, level=ticker_level)
            cleaned = _clean(sub)
            if cleaned is not None:
                out[str(ticker)] = cleaned
    elif len(tickers) == 1:
        cleaned = _clean(raw)
        if cleaned is not None:
            out[tickers[0]] = cleaned
    return out


class YahooFetcher:
    """Alle Netzwerkzugriffe an einer Stelle (in den Tests durch Fakes ersetzt)."""

    def __init__(self, period: str = "2y", chunk_size: int = 100, retries: int = 3):
        self.period = period
        self.chunk_size = chunk_size
        self.retries = retries
        self._currency: dict[str, str | None] = {}
        self._fx: dict[tuple[str, str], float | None] = {}

    def universe(self, cfg) -> tuple[list[str], dict[str, str], str | None]:
        """Liefert (Ticker, Sektoren, Hinweis für die Nachricht)."""
        if cfg.UNIVERSE == "sp500":
            try:
                tickers, sectors = get_sp500()
                if len(tickers) > 400:
                    return tickers, sectors, None
                raise ValueError(f"nur {len(tickers)} Symbole gefunden")
            except Exception as exc:  # noqa: BLE001
                print(f"S&P-500-Liste nicht ladbar ({exc}), nutze {cfg.TICKERS_FILE}")
                tickers, sectors = read_tickers_file(cfg.TICKERS_FILE)
                return tickers, sectors, f"Hinweis: S&P-500-Liste nicht ladbar, Ersatzliste {cfg.TICKERS_FILE} genutzt"
        tickers, sectors = read_tickers_file(cfg.TICKERS_FILE)
        return tickers, sectors, None

    def history(self, tickers: list[str]) -> dict[str, pd.DataFrame]:
        result: dict[str, pd.DataFrame] = {}
        tickers = list(dict.fromkeys(tickers))
        for start in range(0, len(tickers), self.chunk_size):
            chunk = tickers[start:start + self.chunk_size]
            for attempt in range(1, self.retries + 1):
                try:
                    raw = yf.download(
                        chunk, period=self.period, interval="1d", auto_adjust=False,
                        actions=False, group_by="column", threads=True, progress=False,
                        multi_level_index=True,
                    )
                    result.update(split_download(raw, chunk))
                    break
                except Exception as exc:  # noqa: BLE001
                    print(f"Download-Fehler (Versuch {attempt}/{self.retries}): {exc}")
                    time.sleep(10 * attempt)
            time.sleep(1)
        return result

    def next_earnings(self, ticker: str) -> date | None:
        """Nächster Termin für Quartalszahlen (falls Yahoo einen kennt)."""
        try:
            cal = yf.Ticker(ticker).calendar
            dates = cal.get("Earnings Date") if isinstance(cal, dict) else None
            if not dates:
                return None
            days = []
            for d in dates:
                if isinstance(d, datetime):  # auch pd.Timestamp
                    d = d.date()
                if isinstance(d, date):
                    days.append(d)
            upcoming = [d for d in days if d >= date.today()]
            return min(upcoming) if upcoming else None
        except Exception:  # noqa: BLE001
            return None

    def currency(self, ticker: str) -> str | None:
        if ticker not in self._currency:
            try:
                self._currency[ticker] = yf.Ticker(ticker).fast_info["currency"]
            except Exception:  # noqa: BLE001
                self._currency[ticker] = None
        return self._currency[ticker]

    def fx_rate(self, account_ccy: str, instrument_ccy: str) -> float | None:
        """Einheiten Handelswährung pro 1 Einheit Kontowährung (EURUSD ≈ 1,08)."""
        key = (account_ccy, instrument_ccy)
        if key in self._fx:
            return self._fx[key]
        factor, ccy = 1.0, instrument_ccy
        if ccy == "GBp":  # britische Kurse in Pence
            factor, ccy = 100.0, "GBP"
        if ccy.upper() == account_ccy.upper():
            rate = factor
        else:
            symbol = f"{account_ccy.upper()}{ccy.upper()}=X"
            try:
                raw = yf.download(symbol, period="5d", interval="1d", auto_adjust=False,
                                  progress=False, multi_level_index=True)
                data = split_download(raw, [symbol]).get(symbol)
                rate = float(data["Close"].iloc[-1]) * factor if data is not None else None
            except Exception:  # noqa: BLE001
                rate = None
        self._fx[key] = rate
        return rate
