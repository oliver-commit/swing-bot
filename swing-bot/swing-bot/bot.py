#!/usr/bin/env python3
"""Swing-Bot: sucht Trend-Pullback-Setups und schickt Signale aufs Handy (ntfy oder Telegram).

Aufrufe:
  python bot.py             normaler Lauf (sendet per Telegram)
  python bot.py --dry-run   nur anzeigen, nichts senden (lokal testen)
  python bot.py --test      Testnachricht senden
  python bot.py --chat-id   deine Telegram-Chat-ID anzeigen

Geheime Werte kommen aus Umgebungsvariablen (GitHub Secrets):
  NTFY_TOPIC                            Push über die ntfy-App (ohne Konto)
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID  oder/und Telegram
  ACCOUNT_SIZE, POSITIONS               optional
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import date, datetime, time as dtime
from zoneinfo import ZoneInfo

import pandas as pd

import config as default_config
import strategy
from notify import get_chat_ids, send_message, send_ntfy

NY = ZoneInfo("America/New_York")
WEEKDAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
TRUE_WORDS = {"ja", "j", "yes", "y", "true", "1", "x"}
POSITIONS_FILE = "positions.csv"


# --- Formatierung ----------------------------------------------------------------

def fmt(x: float, decimals: int = 2) -> str:
    return strategy._num(x, decimals)


def fmt_date(d: date) -> str:
    return d.strftime("%d.%m.%Y")


def fmt_r(r: float | None) -> str:
    if r is None:
        return "–"
    return ("+" if r >= 0 else "−") + fmt(abs(r), 1) + "R"


# --- Eingaben -----------------------------------------------------------------

def parse_number(text: str) -> float:
    text = text.strip().replace(" ", "").replace("€", "").replace("'", "")
    if "," in text and "." in text:  # 10.000,50 oder 10,000.50
        text = text.replace(".", "").replace(",", ".") if text.rfind(",") > text.rfind(".") else text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    return float(text)


def parse_date(text: str) -> date:
    """2026-12-01 oder 01.12.2026"""
    text = text.strip()
    if re.fullmatch(r"\d{1,2}\.\d{1,2}\.\d{4}", text):
        return datetime.strptime(text, "%d.%m.%Y").date()
    return date.fromisoformat(text)


def parse_account(value: str | None) -> float | None:
    if not value or not value.strip():
        return None
    try:
        amount = parse_number(value)
        return amount if amount > 0 else None
    except ValueError:
        return None


def parse_positions(text: str | None) -> tuple[list[dict], list[str]]:
    """CSV: ticker,entry_date,entry_price,stop,partial_done (Trennzeichen , oder ;)."""
    positions, errors = [], []
    if not text:
        return positions, errors
    lines = [ln.strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln and not ln.startswith("#")]
    if not lines:
        return positions, errors
    sep = ";" if ";" in lines[0] else ","
    header = [h.strip().lower() for h in lines[0].split(sep)]
    if "ticker" not in header:
        header = ["ticker", "entry_date", "entry_price", "stop", "partial_done"]
        rows = lines
    else:
        rows = lines[1:]
    for line in rows:
        values = [v.strip() for v in line.split(sep)]
        rec = dict(zip(header, values))
        try:
            positions.append({
                "ticker": rec["ticker"].upper(),
                "entry_date": parse_date(rec["entry_date"]),
                "entry_price": parse_number(rec["entry_price"]),
                "stop": parse_number(rec["stop"]),
                "partial_done": rec.get("partial_done", "").strip().lower() in TRUE_WORDS,
            })
        except (KeyError, ValueError) as exc:
            errors.append(f"'{line}' ({exc.__class__.__name__})")
    return positions, errors


def load_positions_text() -> str | None:
    text = os.environ.get("POSITIONS", "").strip()
    if text:
        return text
    if os.path.exists(POSITIONS_FILE):
        with open(POSITIONS_FILE, encoding="utf-8") as fh:
            return fh.read()
    return None


# --- Hauptlogik -----------------------------------------------------------------

def run(cfg, fetcher, now_ny: datetime, account: float | None, positions_text: str | None) -> str | None:
    """Führt den Scan aus und gibt die Telegram-Nachricht zurück (oder None)."""
    today = now_ny.date()

    # 1. Marktfilter
    idx_df = fetcher.history([cfg.MARKET_INDEX]).get(cfg.MARKET_INDEX)
    if idx_df is None or len(idx_df) < 210:
        raise RuntimeError(f"Keine ausreichenden Kursdaten für {cfg.MARKET_INDEX}. Ist Yahoo erreichbar?")
    idx_ind = strategy.add_indicators(idx_df, cfg.RS_LOOKBACK_DAYS)
    last_day = idx_ind.index[-1].date()

    close_h, close_m = (int(x) for x in cfg.MARKET_CLOSE.split(":"))
    market_closed = now_ny.time() >= dtime(close_h, close_m)

    # Nur "keine neuen Daten", wenn die Börse heute schon geschlossen hat.
    # Vor Börsenschluss ist der letzte Handelstag (z. B. gestern) der aktuelle Stand.
    if last_day < today and today.weekday() < 5 and market_closed:
        print(f"Keine neuen Daten für {today} (letzter Handelstag {last_day}).")
        if not cfg.SEND_STALE_NOTICE:
            return None
        return (f"Swing-Bot: Keine neuen Kursdaten für {fmt_date(today)} "
                f"(Börsenfeiertag oder Yahoo noch nicht aktualisiert). "
                f"Letzter Handelstag: {fmt_date(last_day)}.")

    market_ok, idx_close, idx_sma = strategy.market_trend(idx_ind)
    header = f"Swing-Bot · {WEEKDAYS[last_day.weekday()]} {fmt_date(last_day)}"
    if last_day == today and not market_closed:
        header += " (Börse noch offen, Signale vorläufig!)"
    lines = [header,
             f"Marktfilter {cfg.MARKET_INDEX_NAME}: {'positiv' if market_ok else 'NEGATIV'} "
             f"(Schluss {fmt(idx_close)} {'über' if market_ok else 'unter'} 200-Tage-Schnitt {fmt(idx_sma)})"]

    # 2. Universum laden und Indikatoren berechnen
    tickers, sectors, note = fetcher.universe(cfg)
    if note:
        lines.append(note)
    data = fetcher.history(tickers)
    inds = {}
    for ticker, df in data.items():
        if len(df) >= 260 and df.index[-1].date() == last_day:
            inds[ticker] = strategy.add_indicators(df, cfg.RS_LOOKBACK_DAYS)
    print(f"Universum: {len(tickers)} Ticker, davon {len(inds)} mit aktuellen Daten")
    if not inds:
        raise RuntimeError("Keine aktuellen Kursdaten für das Universum erhalten")

    # 3. Relative Stärke (Rang innerhalb des Universums)
    rs = pd.Series({t: d["ret_rs"].iloc[-1] for t, d in inds.items()}, dtype=float).dropna()
    rs_pct = rs.rank(pct=True)
    strong = rs_pct[rs_pct >= 1 - cfg.RS_TOP_FRACTION].index

    # 4. Signale suchen
    signals, skipped_earnings, candidates = [], [], []
    if market_ok:
        for ticker in strong:
            setup = strategy.find_setup(inds[ticker], cfg)
            if setup:
                setup.update(ticker=ticker, rs_pct=float(rs_pct[ticker]), sector=sectors.get(ticker, ""))
                candidates.append(setup)
        candidates.sort(key=lambda s: s["rs_pct"], reverse=True)
        per_sector: dict[str, int] = {}
        for s in candidates:
            if len(signals) >= cfg.MAX_SIGNALS:
                break
            if s["sector"] and per_sector.get(s["sector"], 0) >= cfg.MAX_PER_SECTOR:
                continue
            earnings = fetcher.next_earnings(s["ticker"])
            if earnings and 0 <= (earnings - today).days <= cfg.EARNINGS_BUFFER_DAYS:
                skipped_earnings.append((s["ticker"], earnings))
                continue
            s["earnings"] = earnings
            per_sector[s["sector"]] = per_sector.get(s["sector"], 0) + 1
            signals.append(s)
    print(f"Kandidaten: {len(candidates)}, Signale: {len(signals)}")

    # 5. Positionsgröße
    for s in signals:
        s["currency"] = fetcher.currency(s["ticker"]) or cfg.DEFAULT_CURRENCY
        fx = fetcher.fx_rate(cfg.ACCOUNT_CURRENCY, s["currency"]) if account else None
        s["size"] = strategy.size_position(s["max_entry"], s["stop"], account, cfg, fx)
        s["fx_missing"] = bool(account) and not fx

    # 6. Nachricht: Signale
    lines.append("")
    if not market_ok:
        lines.append("Keine neuen Käufe, solange der Marktfilter negativ ist.")
    elif signals:
        lines.append(f"KAUFSIGNALE ({len(signals)})")
        for n, s in enumerate(signals, 1):
            lines += format_signal(n, s, cfg)
    else:
        lines.append("Heute keine Kaufsignale.")
    if skipped_earnings:
        lines.append("Ausgelassen wegen Quartalszahlen: "
                     + ", ".join(f"{t} ({e.strftime('%d.%m.')})" for t, e in skipped_earnings))
    hidden = len(candidates) - len(signals) - len(skipped_earnings)
    if hidden > 0:
        lines.append(f"Weitere {hidden} Setup(s) wegen Tages- oder Branchenlimit nicht angezeigt.")

    # 7. Offene Positionen
    positions, errors = parse_positions(positions_text)
    actions = 0
    if positions or errors:
        lines += ["", "OFFENE POSITIONEN"]
        missing = [p["ticker"] for p in positions if p["ticker"] not in data]
        if missing:
            data.update(fetcher.history(missing))
        for p in positions:
            df = data.get(p["ticker"])
            if df is None or len(df) < 30:
                lines.append(f"{p['ticker']}: keine Kursdaten")
                continue
            res = strategy.check_position(strategy.add_indicators(df, cfg.RS_LOOKBACK_DAYS), p, cfg)
            text = res["text"]
            earnings = fetcher.next_earnings(p["ticker"])
            if earnings and 0 <= (earnings - today).days <= cfg.POSITION_EARNINGS_WARN_DAYS:
                text += f" · Achtung: Quartalszahlen am {fmt_date(earnings)}"
            actions += res["action"]
            lines.append(f"{'>> ' if res['action'] else ''}{p['ticker']}: {fmt_r(res['r_now'])} · {text}")
        for e in errors:
            lines.append(f"Eintrag nicht lesbar: {e}")

    if not signals and not actions and not cfg.SEND_EMPTY_REPORT:
        return None

    lines += ["", "Nur Signale, keine Anlageberatung. Prüfe jeden Chart selbst."]
    return "\n".join(lines)


def format_signal(n: int, s: dict, cfg) -> list[str]:
    ccy = s.get("currency", "")
    head = f"{n}) {s['ticker']}" + (f" · {s['sector']}" if s["sector"] else "")
    out = [
        head,
        f"   Stärker als {s['rs_pct'] * 100:.0f} % des Universums · Rücksetzer {s['pullback_days']} Tage",
        f"   Kauf am nächsten Handelstag zur Eröffnung, nur bis max. {fmt(s['max_entry'])} {ccy} (Schluss {fmt(s['entry'])})",
        f"   Stop {fmt(s['stop'])} · Ziel +{fmt(cfg.TARGET_R, 0)}R ca. {fmt(s['target'])}",
    ]
    size = s.get("size")
    if size and size["shares"] > 0:
        extra = ", durch Max.-Positionsgröße begrenzt" if size["capped"] else ""
        out.append(f"   Stückzahl {size['shares']} (≈ {fmt(size['value'], 0)} {cfg.ACCOUNT_CURRENCY}, "
                   f"Risiko ≈ {fmt(size['risk'], 0)} {cfg.ACCOUNT_CURRENCY}{extra})")
    elif size:
        out.append("   Stückzahl 0: Konto zu klein für dieses Risiko")
    elif s.get("fx_missing"):
        out.append(f"   Stückzahl: Wechselkurs {cfg.ACCOUNT_CURRENCY}/{ccy} nicht verfügbar")
    else:
        out.append("   Stückzahl: Secret ACCOUNT_SIZE fehlt")
    if s.get("earnings"):
        out.append(f"   Nächste Quartalszahlen: {fmt_date(s['earnings'])}")
    return out


# --- Kommandozeile --------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Swing-Bot")
    parser.add_argument("--dry-run", action="store_true", help="Nachricht nur anzeigen, nicht senden")
    parser.add_argument("--test", action="store_true", help="Testnachricht senden")
    parser.add_argument("--chat-id", action="store_true", help="Chat-ID(s) anzeigen")
    args = parser.parse_args(argv)

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    ntfy_topic = os.environ.get("NTFY_TOPIC", "").strip()
    ntfy_token = os.environ.get("NTFY_TOKEN", "").strip() or None

    channels = []
    if ntfy_topic:
        channels.append("ntfy")
    if token and chat_id:
        channels.append("telegram")
    elif token or chat_id:
        print("Hinweis: Für Telegram braucht es TELEGRAM_BOT_TOKEN und TELEGRAM_CHAT_ID, Telegram wird übersprungen.")

    def deliver(text: str, urgent: bool = False) -> None:
        errors = []
        for channel in channels:
            try:
                if channel == "ntfy":
                    send_ntfy(ntfy_topic, text, server=default_config.NTFY_SERVER,
                              priority=4 if urgent else 3, token=ntfy_token)
                else:
                    send_message(token, chat_id, text)
                print(f"Gesendet über {channel}.")  # Inhalt bewusst nicht ins (öffentliche) Log
            except RuntimeError as exc:
                errors.append(f"{channel}: {exc}")
        if errors:
            raise RuntimeError("Versand fehlgeschlagen: " + "; ".join(errors))

    if args.chat_id:
        if not token:
            sys.exit("Bitte zuerst TELEGRAM_BOT_TOKEN setzen.")
        chats = get_chat_ids(token)
        if not chats:
            print("Keine Chats gefunden. Schreib deinem Bot in Telegram eine Nachricht und starte erneut.")
        for cid, name in chats:
            print(f"Chat-ID {cid}  ({name})")
        return 0

    if not args.dry_run and not channels:
        sys.exit("Kein Benachrichtigungsweg eingerichtet: Secret NTFY_TOPIC setzen "
                 "(oder TELEGRAM_BOT_TOKEN und TELEGRAM_CHAT_ID).")

    if args.test:
        deliver("Swing-Bot: Testnachricht. Die Verbindung funktioniert.")
        return 0

    from data import YahooFetcher  # erst hier, damit --test ohne yfinance läuft

    account = parse_account(os.environ.get("ACCOUNT_SIZE"))
    now = datetime.now(ZoneInfo(default_config.MARKET_TIMEZONE))
    message = run(default_config, YahooFetcher(), now, account, load_positions_text())
    if message is None:
        print("Nichts zu senden.")
    elif args.dry_run:
        print("\n" + message)
    else:
        urgent = "KAUFSIGNALE" in message or "\n>> " in message
        deliver(message, urgent=urgent)
    return 0


if __name__ == "__main__":
    sys.exit(main())
