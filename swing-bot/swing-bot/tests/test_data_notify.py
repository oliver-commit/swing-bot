from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

import data
import notify
from notify import split_message

FIELDS = ["Open", "High", "Low", "Close", "Adj Close", "Volume"]


def _frame(tickers, field_first=True, tz=None):
    idx = pd.date_range("2026-11-30", periods=5, freq="B", tz=tz, name="Date")
    if field_first:
        cols = pd.MultiIndex.from_product([FIELDS, tickers], names=["Price", "Ticker"])
    else:
        cols = pd.MultiIndex.from_product([tickers, FIELDS], names=["Ticker", "Price"])
    values = np.arange(len(idx) * len(cols), dtype=float).reshape(len(idx), len(cols)) + 1
    return pd.DataFrame(values, index=idx, columns=cols)


def test_split_download_field_first_layout():
    out = data.split_download(_frame(["AAPL", "MSFT"]), ["AAPL", "MSFT"])
    assert set(out) == {"AAPL", "MSFT"}
    assert list(out["AAPL"].columns) == ["Open", "High", "Low", "Close", "Volume"]


def test_split_download_ticker_first_layout_and_timezone():
    out = data.split_download(_frame(["SAP.DE"], field_first=False, tz="Europe/Berlin"), ["SAP.DE"])
    assert out["SAP.DE"].index.tz is None
    assert out["SAP.DE"].index[0] == pd.Timestamp("2026-11-30")


def test_split_download_drops_failed_ticker():
    raw = _frame(["AAPL", "DEAD"])
    raw.loc[:, (slice(None), "DEAD")] = np.nan
    assert set(data.split_download(raw, ["AAPL", "DEAD"])) == {"AAPL"}


def test_split_download_flat_single_ticker():
    raw = _frame(["AAPL"]).droplevel("Ticker", axis=1)
    assert set(data.split_download(raw, ["AAPL"])) == {"AAPL"}


def test_split_download_empty():
    assert data.split_download(pd.DataFrame(), ["AAPL"]) == {}
    assert data.split_download(None, ["AAPL"]) == {}


def test_read_tickers_file(tmp_path):
    f = tmp_path / "t.txt"
    f.write_text("# Kommentar\nsap.de, Information Technology\n\nOMV.VI  # Wien\n", encoding="utf-8")
    tickers, sectors = data.read_tickers_file(str(f))
    assert tickers == ["SAP.DE", "OMV.VI"]
    assert sectors == {"SAP.DE": "Information Technology"}


def test_shipped_tickers_file_is_valid():
    tickers, sectors = data.read_tickers_file("tickers.txt")
    assert len(tickers) >= 40 and len(set(tickers)) == len(tickers)
    assert all(t in sectors for t in tickers)


def test_next_earnings_handles_dates_and_datetimes(monkeypatch):
    soon = date.today() + timedelta(days=5)

    class FakeTicker:
        def __init__(self, symbol):
            self.calendar = {"Earnings Date": [datetime.combine(soon, datetime.min.time()), soon + timedelta(days=1)]}

    monkeypatch.setattr(data.yf, "Ticker", FakeTicker)
    assert data.YahooFetcher().next_earnings("AAPL") == soon


def test_next_earnings_ignores_past_and_errors(monkeypatch):
    class Past:
        def __init__(self, symbol):
            self.calendar = {"Earnings Date": [date.today() - timedelta(days=3)]}

    monkeypatch.setattr(data.yf, "Ticker", Past)
    assert data.YahooFetcher().next_earnings("AAPL") is None

    def boom(symbol):
        raise ConnectionError("offline")

    monkeypatch.setattr(data.yf, "Ticker", boom)
    assert data.YahooFetcher().next_earnings("AAPL") is None


def test_fx_same_currency_needs_no_download():
    f = data.YahooFetcher()
    assert f.fx_rate("EUR", "EUR") == 1.0


def test_split_message_respects_limit():
    text = "\n".join(f"Zeile {i} " + "x" * 50 for i in range(300))
    parts = split_message(text, limit=1000)
    assert all(len(p) <= 1000 for p in parts)
    assert "\n".join(parts) == text


def test_split_message_by_bytes():
    text = "\n".join("Ä·≈ Zeile " + "ü" * 40 for _ in range(200))
    parts = split_message(text, limit=1000, measure=lambda s: len(s.encode("utf-8")))
    assert all(len(p.encode("utf-8")) <= 1000 for p in parts)
    assert "\n".join(parts) == text


class _Resp:
    def __init__(self, status=200, text="{}"):
        self.status_code, self.text = status, text


def test_send_ntfy_posts_utf8_with_headers(monkeypatch):
    calls = []
    monkeypatch.setattr(notify.requests, "post",
                        lambda url, data, headers, timeout: calls.append((url, data, headers)) or _Resp())
    notify.send_ntfy("swingbot-abc", "Stückzahl 5 · Risiko ≈ 91 EUR", priority=4, token="tk_x")
    url, data, headers = calls[0]
    assert url == "https://ntfy.sh/swingbot-abc"
    assert data.decode("utf-8") == "Stückzahl 5 · Risiko ≈ 91 EUR"
    assert headers["Priority"] == "4" and headers["Title"] == "Swing-Bot"
    assert headers["Authorization"] == "Bearer tk_x"
    assert all(v.isascii() for v in headers.values())


def test_send_ntfy_splits_long_messages(monkeypatch):
    calls = []
    monkeypatch.setattr(notify.requests, "post",
                        lambda url, data, headers, timeout: calls.append((data, headers)) or _Resp())
    notify.send_ntfy("t", "\n".join("Zeile ≈ " + "x" * 80 for _ in range(120)))
    assert len(calls) == 3
    assert all(len(d) <= notify.NTFY_LIMIT_BYTES for d, _ in calls)
    assert calls[0][1]["Title"] == "Swing-Bot (1/3)"


def test_send_ntfy_error_hides_topic(monkeypatch):
    monkeypatch.setattr(notify.requests, "post",
                        lambda *a, **kw: _Resp(429, "limit reached for topic swingbot-geheim"))
    with pytest.raises(RuntimeError) as err:
        notify.send_ntfy("swingbot-geheim", "hallo")
    assert "swingbot-geheim" not in str(err.value) and "429" in str(err.value)
