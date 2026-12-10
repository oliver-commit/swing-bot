import math
from datetime import date

import pytest

import config
import strategy
import synth


def setup_for(df):
    return strategy.find_setup(strategy.add_indicators(df), config)


# --- Einstiegssignal -----------------------------------------------------------

def test_signal_on_trend_pullback_reversal():
    s = setup_for(synth.with_pullback())
    assert s is not None
    assert s["pullback_days"] == 4
    assert s["stop"] < s["pullback_low"] < s["entry"]
    assert s["target"] == pytest.approx(s["entry"] + 2 * s["risk"])
    assert s["max_entry"] == pytest.approx(s["entry"] + 0.5 * s["atr"])
    assert config.MIN_STOP_ATR * s["atr"] <= s["risk"] <= config.MAX_STOP_ATR * s["atr"] + 1e-9


@pytest.mark.parametrize("days", [3, 6, 10])
def test_signal_for_allowed_pullback_lengths(days):
    assert setup_for(synth.with_pullback(pullback_days=days)) is not None


@pytest.mark.parametrize("kwargs, reason", [
    ({"trigger": False}, "keine Drehung"),
    ({"pullback_days": 1}, "Rücksetzer zu kurz"),
    ({"pullback_days": 2}, "Rücksetzer zu kurz"),
    ({"depth": 1.03}, "EMA20 nicht berührt"),
    ({"depth": 0.90}, "zu tief unter SMA50"),
])
def test_no_signal(kwargs, reason):
    assert setup_for(synth.with_pullback(**kwargs)) is None, reason


def test_no_signal_in_downtrend():
    assert setup_for(synth.to_df(synth.trend(305, drift=-0.002))) is None


def test_no_signal_in_trend_without_pullback():
    assert setup_for(synth.to_df(synth.trend(305, drift=0.003))) is None


def test_no_signal_when_illiquid():
    df = synth.with_pullback()
    df["Volume"] = 1_000  # ~240 USD × 1.000 = 240k Umsatz
    assert setup_for(df) is None


def test_volume_dryup_rule(monkeypatch):
    df = synth.with_pullback()
    monkeypatch.setattr(config, "REQUIRE_VOLUME_DRYUP", True)
    assert setup_for(df) is not None          # Rücksetzer hat weniger Volumen
    df.loc[df.index[-5:-1], "Volume"] = 5e6    # jetzt mehr Volumen im Rücksetzer
    assert setup_for(df) is None


def test_find_setup_works_for_any_day():
    """Wichtig für einen späteren Backtest: Tag i statt nur letzter Tag."""
    df = synth.with_pullback()
    longer = synth.to_df(list(df.to_dict("records")) + synth.trend(3, start=df["Close"].iloc[-1]),
                         end="2026-12-09")
    ind = strategy.add_indicators(longer)
    assert strategy.find_setup(ind, config, i=len(ind) - 4) is not None


def test_market_trend():
    up = strategy.add_indicators(synth.to_df(synth.trend(305, drift=0.001)))
    down = strategy.add_indicators(synth.to_df(synth.trend(305, drift=-0.001)))
    assert strategy.market_trend(up)[0] is True
    assert strategy.market_trend(down)[0] is False


# --- Positionsgröße -----------------------------------------------------------

def test_size_position_example_from_chat():
    # 10.000 € Konto, Einstieg 50, Stop 47, gleiche Währung -> 33 Stück
    size = strategy.size_position(50, 47, 10_000, config, fx=1.0)
    assert size["shares"] == 33
    assert size["risk"] == pytest.approx(99)
    assert not size["capped"]


def test_size_position_with_fx():
    # 10.000 EUR, Aktie in USD, EURUSD 1,10: Risiko je Aktie 3 USD = 2,727 EUR
    size = strategy.size_position(50, 47, 10_000, config, fx=1.10)
    assert size["shares"] == math.floor(100 / (3 / 1.10))
    assert size["risk"] <= 100


def test_size_position_capped_by_max_position():
    # sehr enger Stop -> 1 % Risiko wären 1.000 Stück, max. 25 % Konto = 50 Stück
    size = strategy.size_position(50, 49.9, 10_000, config, fx=1.0)
    assert size["shares"] == 50 and size["capped"]


def test_size_position_without_account():
    assert strategy.size_position(50, 47, None, config) is None
    assert strategy.size_position(50, 47, 10_000, config, fx=None) is None


# --- Ausstiege ------------------------------------------------------------------

def _pos(df, days_ago, stop_factor, partial=False, entry_factor=1.0):
    entry_day = df.index[-1 - days_ago]
    entry = float(df["Close"].loc[entry_day]) * entry_factor
    return {"ticker": "X", "entry_date": entry_day.date(), "entry_price": entry,
            "stop": entry * stop_factor, "partial_done": partial}


def test_exit_hold():
    df = synth.to_df(synth.trend(305, drift=0.003))
    res = strategy.check_position(strategy.add_indicators(df), _pos(df, 2, 0.90), config)
    assert not res["action"] and res["text"].startswith("halten")


def test_exit_stop_hit():
    df = synth.with_pullback()
    res = strategy.check_position(strategy.add_indicators(df), _pos(df, 6, 0.995), config)
    assert res["action"] and res["text"].startswith("STOP")


def test_exit_target_hit():
    df = synth.to_df(synth.trend(305, drift=0.003))
    res = strategy.check_position(strategy.add_indicators(df), _pos(df, 20, 0.97), config)
    assert res["action"] and res["text"].startswith("ZIEL")


def test_exit_trailing_after_partial():
    df = synth.with_pullback(trigger=False, depth=0.99)  # Schluss unter EMA20
    ind = strategy.add_indicators(df)
    assert ind["Close"].iloc[-1] < ind["ema20"].iloc[-1]
    res = strategy.check_position(ind, _pos(df, 15, 0.80, partial=True), config)
    assert res["action"] and "Rest verkaufen" in res["text"]


def test_exit_time_stop():
    df = synth.to_df(synth.trend(305, drift=0.0))  # Seitwärts
    res = strategy.check_position(strategy.add_indicators(df), _pos(df, 12, 0.95), config)
    assert res["action"] and res["text"].startswith("ZEIT-STOP")


def test_exit_invalid_stop():
    df = synth.to_df(synth.trend(305))
    res = strategy.check_position(strategy.add_indicators(df), _pos(df, 2, 1.05), config)
    assert res["action"] and "prüfen" in res["text"]


def test_exit_future_entry_date():
    df = synth.to_df(synth.trend(305))
    pos = {"ticker": "X", "entry_date": date(2030, 1, 1), "entry_price": 100, "stop": 90}
    res = strategy.check_position(strategy.add_indicators(df), pos, config)
    assert not res["action"]
