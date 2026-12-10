from datetime import date, datetime

import pandas as pd
import pytest

import bot
import config
import synth
from bot import NY


class FakeFetcher:
    """Ersetzt Yahoo: liefert synthetische Kurse, Termine und Wechselkurse."""

    def __init__(self, frames, universe, sectors=None, earnings=None, fx=1.10):
        self.frames, self._universe = frames, universe
        self.sectors, self.earnings, self.fx = sectors or {}, earnings or {}, fx

    def universe(self, cfg):
        return list(self._universe), dict(self.sectors), None

    def history(self, tickers):
        return {t: self.frames[t].copy() for t in tickers if t in self.frames}

    def next_earnings(self, ticker):
        return self.earnings.get(ticker)

    def currency(self, ticker):
        return "USD"

    def fx_rate(self, account_ccy, instrument_ccy):
        return self.fx


def make_market(index_drift=0.0008):
    frames = {"^GSPC": synth.to_df(synth.trend(305, drift=index_drift, start=5000, volume=1e9))}
    universe = []
    # T00–T02: starker Trend mit Rücksetzer und Drehung -> Signale
    for k in range(3):
        frames[f"T{k:02d}"] = synth.with_pullback(drift=0.003 + k * 0.0001)
    # T03: stärkster Trend, aber kein Rücksetzer -> kein Signal
    frames["T03"] = synth.to_df(synth.trend(305, drift=0.0045))
    # T04–T19: schwächere Aktien
    for k in range(4, 20):
        frames[f"T{k:02d}"] = synth.to_df(synth.trend(305, drift=-0.001 + k * 0.0001))
    universe = [t for t in frames if t != "^GSPC"]
    return frames, universe


FRIDAY_EVENING = datetime(2026, 12, 4, 18, 0, tzinfo=NY)


def test_full_run_with_signals():
    frames, universe = make_market()
    sectors = {"T00": "Tech", "T01": "Tech", "T02": "Health Care"}
    msg = bot.run(config, FakeFetcher(frames, universe, sectors), FRIDAY_EVENING, 10_000, None)
    print(msg)
    assert "Swing-Bot · Fr 04.12.2026" in msg
    assert "Marktfilter S&P 500: positiv" in msg
    assert "KAUFSIGNALE (3)" in msg
    for t in ("T00", "T01", "T02"):
        assert f") {t}" in msg
    assert ") T03" not in msg
    assert "Stückzahl" in msg and "EUR" in msg
    assert "vorläufig" not in msg


def test_sector_limit_and_earnings_skip():
    frames, universe = make_market()
    sectors = {"T00": "Tech", "T01": "Tech", "T02": "Tech"}
    earnings = {"T02": date(2026, 12, 10)}
    msg = bot.run(config, FakeFetcher(frames, universe, sectors, earnings), FRIDAY_EVENING, 10_000, None)
    print(msg)
    # stärkste RS zuerst: T02 (Zahlen in 6 Tagen -> raus), dann T01, T00 (max. 2 Tech)
    assert "Ausgelassen wegen Quartalszahlen: T02 (10.12.)" in msg
    assert "KAUFSIGNALE (2)" in msg


def test_sector_limit_hides_third():
    frames, universe = make_market()
    sectors = {"T00": "Tech", "T01": "Tech", "T02": "Tech"}
    msg = bot.run(config, FakeFetcher(frames, universe, sectors), FRIDAY_EVENING, 10_000, None)
    assert "KAUFSIGNALE (2)" in msg
    assert "Weitere 1 Setup(s)" in msg


def test_market_filter_negative_blocks_buys():
    frames, universe = make_market(index_drift=-0.001)
    msg = bot.run(config, FakeFetcher(frames, universe), FRIDAY_EVENING, 10_000, None)
    assert "Marktfilter S&P 500: NEGATIV" in msg
    assert "Keine neuen Käufe" in msg
    assert "KAUFSIGNALE" not in msg


def test_stale_data_on_weekday():
    frames, universe = make_market()
    monday = datetime(2026, 12, 7, 18, 0, tzinfo=NY)
    msg = bot.run(config, FakeFetcher(frames, universe), monday, 10_000, None)
    assert msg.startswith("Swing-Bot: Keine neuen Kursdaten für 07.12.2026")


def test_weekend_run_uses_last_trading_day():
    frames, universe = make_market()
    saturday = datetime(2026, 12, 5, 10, 0, tzinfo=NY)
    msg = bot.run(config, FakeFetcher(frames, universe), saturday, 10_000, None)
    assert "KAUFSIGNALE" in msg


def test_intraday_run_is_marked_preliminary():
    frames, universe = make_market()
    noon = datetime(2026, 12, 4, 12, 0, tzinfo=NY)
    msg = bot.run(config, FakeFetcher(frames, universe), noon, 10_000, None)
    assert "vorläufig" in msg


def test_without_account_size():
    frames, universe = make_market()
    msg = bot.run(config, FakeFetcher(frames, universe), FRIDAY_EVENING, None, None)
    assert "Secret ACCOUNT_SIZE fehlt" in msg


def test_positions_section():
    frames, universe = make_market()
    t05 = frames["T05"]
    day = t05.index[-10]
    close = float(t05.loc[day, "Close"])
    positions = (
        "ticker,entry_date,entry_price,stop,partial_done\n"
        f"T05,{day.date().isoformat()},{close},{close * 0.999},nein\n"   # Stop wird berührt
        f"T03,{t05.index[-3].strftime('%d.%m.%Y')},{frames['T03']['Close'].iloc[-3]},1,nein\n"  # halten
        "KAPUTT,abc,1,1,nein\n"
    )
    msg = bot.run(config, FakeFetcher(frames, universe), FRIDAY_EVENING, 10_000, positions)
    print(msg)
    assert "OFFENE POSITIONEN" in msg
    assert ">> T05" in msg and "STOP erreicht" in msg
    assert "T03: +" in msg and "halten" in msg
    assert "Eintrag nicht lesbar" in msg


def test_empty_report_can_be_suppressed(monkeypatch):
    frames, universe = make_market(index_drift=-0.001)
    monkeypatch.setattr(config, "SEND_EMPTY_REPORT", False)
    assert bot.run(config, FakeFetcher(frames, universe), FRIDAY_EVENING, 10_000, None) is None


def test_missing_index_data_raises():
    frames, universe = make_market()
    del frames["^GSPC"]
    with pytest.raises(RuntimeError):
        bot.run(config, FakeFetcher(frames, universe), FRIDAY_EVENING, 10_000, None)


# --- Eingaben -------------------------------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    ("10000", 10000.0), ("10.000", 10.0), ("10.000,50", 10000.5), ("10,000.50", 10000.5),
    ("12 500 €", 12500.0), ("", None), ("abc", None), ("-5", None),
])
def test_parse_account(raw, expected):
    assert bot.parse_account(raw) == expected


def test_parse_positions_semicolon_and_german_format():
    text = "ticker;entry_date;entry_price;stop;partial_done\nmsft;01.12.2026;412,50;398,20;ja\n"
    positions, errors = bot.parse_positions(text)
    assert errors == []
    assert positions == [{"ticker": "MSFT", "entry_date": date(2026, 12, 1),
                          "entry_price": 412.5, "stop": 398.2, "partial_done": True}]


def test_parse_positions_without_header_and_comments():
    text = "# Kommentar\nAAPL,2026-11-30,230.1,221.4\n"
    positions, errors = bot.parse_positions(text)
    assert positions[0]["ticker"] == "AAPL" and positions[0]["partial_done"] is False


# --- Kommandozeile -------------------------------------------------------------

def _clear_channels(monkeypatch):
    for name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "NTFY_TOPIC", "NTFY_TOKEN"):
        monkeypatch.delenv(name, raising=False)


def test_main_requires_secrets(monkeypatch):
    _clear_channels(monkeypatch)
    with pytest.raises(SystemExit):
        bot.main([])


def test_main_sends_without_printing_message(monkeypatch, capsys):
    frames, universe = make_market()
    import data
    monkeypatch.setattr(data, "YahooFetcher", lambda: FakeFetcher(frames, universe))
    monkeypatch.setattr(bot, "datetime", type("D", (), {"now": staticmethod(lambda tz=None: FRIDAY_EVENING)}))
    sent = []
    _clear_channels(monkeypatch)
    monkeypatch.setattr(bot, "send_message", lambda token, chat, text: sent.append(text))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:ABC")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    monkeypatch.setenv("ACCOUNT_SIZE", "10000")
    assert bot.main([]) == 0
    out = capsys.readouterr().out
    assert len(sent) == 1 and "KAUFSIGNALE" in sent[0]
    assert "KAUFSIGNALE" not in out and "Stückzahl" not in out  # nichts Privates im Log


def _patch_market(monkeypatch):
    frames, universe = make_market()
    import data
    monkeypatch.setattr(data, "YahooFetcher", lambda: FakeFetcher(frames, universe))
    monkeypatch.setattr(bot, "datetime", type("D", (), {"now": staticmethod(lambda tz=None: FRIDAY_EVENING)}))


def test_main_with_ntfy_only(monkeypatch, capsys):
    _patch_market(monkeypatch)
    _clear_channels(monkeypatch)
    calls = []
    monkeypatch.setattr(bot, "send_ntfy", lambda topic, text, **kw: calls.append((topic, text, kw)))
    monkeypatch.setattr(bot, "send_message", lambda *a: pytest.fail("Telegram darf nicht genutzt werden"))
    monkeypatch.setenv("NTFY_TOPIC", "swingbot-geheim123")
    assert bot.main([]) == 0
    topic, text, kw = calls[0]
    assert topic == "swingbot-geheim123" and "KAUFSIGNALE" in text
    assert kw["priority"] == 4                      # Signale = hohe Priorität
    assert kw["server"] == "https://ntfy.sh"
    out = capsys.readouterr().out
    assert "swingbot-geheim123" not in out and "KAUFSIGNALE" not in out


def test_main_test_message_goes_to_all_channels(monkeypatch):
    _clear_channels(monkeypatch)
    got = []
    monkeypatch.setattr(bot, "send_ntfy", lambda topic, text, **kw: got.append("ntfy"))
    monkeypatch.setattr(bot, "send_message", lambda token, chat, text: got.append("telegram"))
    monkeypatch.setenv("NTFY_TOPIC", "t")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:ABC")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    assert bot.main(["--test"]) == 0
    assert got == ["ntfy", "telegram"]


def test_main_incomplete_telegram_is_skipped(monkeypatch):
    _clear_channels(monkeypatch)
    got = []
    monkeypatch.setattr(bot, "send_ntfy", lambda topic, text, **kw: got.append("ntfy"))
    monkeypatch.setenv("NTFY_TOPIC", "t")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:ABC")   # Chat-ID fehlt
    assert bot.main(["--test"]) == 0
    assert got == ["ntfy"]


def test_main_fails_loudly_if_one_channel_fails(monkeypatch):
    _clear_channels(monkeypatch)
    got = []

    def broken(*a, **kw):
        raise RuntimeError("Telegram-Fehler 401: Unauthorized")

    monkeypatch.setattr(bot, "send_message", broken)
    monkeypatch.setattr(bot, "send_ntfy", lambda topic, text, **kw: got.append("ntfy"))
    monkeypatch.setenv("NTFY_TOPIC", "t")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:ABC")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    with pytest.raises(RuntimeError, match="telegram"):
        bot.main(["--test"])
    assert got == ["ntfy"]   # ntfy wurde trotzdem zugestellt
