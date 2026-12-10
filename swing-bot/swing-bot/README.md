# Swing-Bot: Trend-Pullback-Signale aufs Handy

Der Bot durchsucht jeden Abend nach US-Börsenschluss die S&P-500-Aktien nach dem Trend-Pullback-Setup und schickt dir die Treffer als Push-Nachricht aufs Handy, über die App ntfy oder über Telegram. Er läuft kostenlos auf GitHub Actions. Du brauchst keinen Server, und dein Computer muss nicht eingeschaltet sein.

Der Bot **handelt nicht selbst**. Er meldet Signale, und du entscheidest und ordert selbst.

## Was in der Nachricht steht

Beispiel (erfundene Zahlen):

```
Swing-Bot · Fr 04.12.2026
Marktfilter S&P 500: positiv (Schluss 6.389,75 über 200-Tage-Schnitt 5.894,21)

KAUFSIGNALE (2)
1) MSFT · Information Technology
   Stärker als 95 % des Universums · Rücksetzer 4 Tage
   Kauf am nächsten Handelstag zur Eröffnung, nur bis max. 418,30 USD (Schluss 412,50)
   Stop 398,20 · Ziel +2R ca. 441,10
   Stückzahl 5 (≈ 1.901 EUR, Risiko ≈ 91 EUR)
   Nächste Quartalszahlen: 28.01.2027
2) ...
Ausgelassen wegen Quartalszahlen: NVDA (10.12.)

OFFENE POSITIONEN
>> AMZN: +2,1R · ZIEL +2R (245,80) erreicht: Hälfte verkaufen, danach partial_done=ja eintragen
META: +0,4R · halten (Tag 4)

Nur Signale, keine Anlageberatung. Prüfe jeden Chart selbst.
```

`>>` markiert Positionen, bei denen du etwas tun musst.

## Die Regeln im Bot

| Schritt | Regel | Einstellung in `config.py` |
|---|---|---|
| Marktfilter | S&P 500 über seinem 200-Tage-Schnitt, sonst keine Käufe | `MARKET_INDEX` |
| Liquidität | Kurs ≥ 10, Ø-Tagesumsatz ≥ 20 Mio. | `MIN_PRICE`, `MIN_DOLLAR_VOLUME` |
| Trend | Schluss > SMA200, SMA50 > SMA200, Schluss > SMA50 | – |
| Relative Stärke | stärkste 20 % nach 6-Monats-Performance | `RS_TOP_FRACTION` |
| Rücksetzer | Hoch liegt 3–10 Tage zurück, mind. 1 ATR tief, 20-Tage-EMA berührt, max. 3 % unter SMA50 | `PULLBACK_*`, `MA_TOUCH_TOLERANCE` |
| Drehung | Schluss über dem Vortageshoch | – |
| Stop | 0,1 ATR unter dem Rücksetzer-Tief (mind. 1 ATR, max. 3 ATR Abstand) | `STOP_*`, `MIN/MAX_STOP_ATR` |
| Einstieg | nächster Handelstag zur Eröffnung, aber nicht über Schluss + 0,5 ATR | `MAX_GAP_ATR` |
| Größe | 1 % Risiko, gerechnet mit dem Höchstkurs, max. 25 % des Kontos pro Position, in EUR umgerechnet | `RISK_PER_TRADE`, `MAX_POSITION_FRACTION` |
| Quartalszahlen | kein Signal, wenn Zahlen in den nächsten 14 Tagen | `EARNINGS_BUFFER_DAYS` |
| Liste | max. 5 Signale pro Tag, max. 2 pro Branche, sortiert nach Stärke | `MAX_SIGNALS`, `MAX_PER_SECTOR` |
| Ausstieg | Stop · Hälfte bei +2R · Rest bei Schluss unter EMA20 · Zeit-Stop nach 10 Tagen ohne +1R | `TARGET_R`, `TIME_STOP_*` |

---

## Einrichtung (ca. 20 Minuten)

### 1. Push-Nachrichten einrichten

Du hast zwei Möglichkeiten. **ntfy ist einfacher**: kein Konto, keine Telefonnummer, kein Code.

#### Variante A: ntfy (empfohlen)

1. Die App **ntfy** installieren (App Store bzw. Google Play, kostenlos, Entwickler Philipp Heckel).
2. In der App auf **+** tippen und ein **Thema** (Topic) abonnieren. Den Server auf `ntfy.sh` lassen.
3. Als Thema einen langen, zufälligen Namen nehmen, z. B. `swingbot-` plus 20 zufällige Zeichen. **Das Thema ist dein Passwort**: Wer den Namen kennt, kann die Nachrichten mitlesen. Also keine Namen wie `swingbot` oder `oliver`.
4. Diesen Namen trägst du in Schritt 3 als Secret `NTFY_TOPIC` ein.

Kurzer Test vorab im Terminal (Mac/Linux): `curl -d "Test" ntfy.sh/<DEIN_THEMA>`. Die Nachricht sollte sofort auf dem Handy auftauchen.

#### Variante B: Telegram

1. In Telegram den Kontakt **@BotFather** öffnen (blauer Haken!) und `/newbot` schreiben.
2. Einen Namen und dann einen Benutzernamen wählen. Der Benutzername muss auf `bot` enden und darf noch nicht vergeben sein, z. B. `oliver_swing_2026_bot`. Erst danach schickt BotFather den Token.
3. BotFather schickt dir einen **Token** (sieht aus wie `123456789:AAH...`). Den behandelst du wie ein Passwort.
4. Öffne deinen neuen Bot, tippe auf **Start** und schreib ihm eine Nachricht, z. B. „Hallo". Ohne diesen Schritt darf er dir nicht schreiben.
5. Chat-ID holen: Im Browser `https://api.telegram.org/bot<DEIN_TOKEN>/getUpdates` öffnen (das Wort `bot` direkt vor dem Token, ohne `<` `>`). In der Antwort steht `"chat":{"id":123456789,...`. Die Zahl ist deine **Chat-ID**. Steht dort nur `"result":[]`, dem Bot noch einmal schreiben und neu laden.

Du kannst auch beide Varianten gleichzeitig nutzen, dann kommt die Nachricht doppelt.

### 2. GitHub-Repository anlegen

1. Auf github.com: **New repository**, Name z. B. `swing-bot`.
2. **Public oder Private?**
   - **Public (empfohlen):** GitHub Actions ist dann unbegrenzt kostenlos. Sichtbar ist nur der Code. ntfy-Thema, Token, Kontogröße und Positionen liegen in den Secrets und erscheinen nie im Log. Der Bot schreibt bewusst keine Signale ins Log.
   - **Private:** 2.000 Gratis-Minuten pro Monat (der Bot braucht ca. 50–100). Es gibt Berichte, dass Zeitpläne in privaten Repos von Gratis-Konten nicht starten. Falls nachts keine Nachricht kommt, auf Public umstellen.
3. Alle Dateien aus diesem Ordner hochladen: **Add file → Upload files**, den gesamten Inhalt hineinziehen, **Commit changes**.
   **Wichtig:** Der Ordner `.github` muss mit. Auf dem Mac ist er im Finder versteckt, mit `Cmd + Shift + .` wird er sichtbar. Alternativ per `git push`.

### 3. Secrets eintragen

Im Repo: **Settings → Secrets and variables → Actions → New repository secret**

| Name | Inhalt | Pflicht |
|---|---|---|
| `NTFY_TOPIC` | dein ntfy-Thema | ja, bei Variante A |
| `TELEGRAM_BOT_TOKEN` | Token von BotFather | ja, bei Variante B |
| `TELEGRAM_CHAT_ID` | deine Chat-ID | ja, bei Variante B |
| `ACCOUNT_SIZE` | Kontogröße in EUR, z. B. `10000` | nein (ohne gibt es keine Stückzahl) |
| `POSITIONS` | deine offenen Positionen (siehe unten) | nein |

### 4. Testen

1. Reiter **Actions** öffnen. Falls GitHub fragt, Workflows aktivieren.
2. Links **Swing-Bot** wählen → **Run workflow** → Modus `test` → **Run workflow**.
   Nach ca. 1 Minute kommt eine Testnachricht aufs Handy.
3. Dasselbe mit Modus `normal`: Das ist ein kompletter Scan. Läuft er während der US-Handelszeit (15:30–22:00 Uhr bei uns), steht „vorläufig" in der Nachricht, weil der Tag noch nicht abgeschlossen ist.

Fertig. Ab jetzt läuft der Bot automatisch.

---

## Wenn keine Nachricht ankommt

- **Testlauf in GitHub rot?** Den Lauf anklicken, im Schritt „Bot ausführen" steht der Grund, z. B. „Kein Benachrichtigungsweg eingerichtet" (Secret fehlt oder ist falsch geschrieben) oder „Telegram-Fehler 401" (Token falsch).
- **ntfy:** Stimmt das Thema in der App exakt mit dem Secret überein (Groß- und Kleinschreibung)? Ist der Server in der App `ntfy.sh`? Mitteilungen für ntfy in den Handy-Einstellungen erlauben.
- **Telegram, kein Anmeldecode per SMS:** Telegram schickt den Code oft in die Telegram-App auf einem anderen Gerät, auf dem du schon angemeldet bist, statt per SMS. Sonst die Option „Code per Anruf" wählen und Spamfilter für SMS prüfen. Wenn es nicht klappt: Variante A (ntfy) nehmen.
- **Telegram, BotFather antwortet nicht mit Token:** Erst nach Name **und** freiem Benutzernamen (endet auf `bot`) kommt der Token. Prüfen, dass du mit dem echten @BotFather (blauer Haken) schreibst.
- **Telegram, getUpdates zeigt `"result":[]`:** Dem eigenen Bot zuerst auf **Start** tippen und eine Nachricht schicken, dann die Seite neu laden.

## Wann der Bot läuft

Montag bis Freitag um **22:37 UTC**, also 23:37 Uhr in Wien im Winter und 00:37 Uhr im Sommer, jeweils nach US-Börsenschluss. GitHub startet geplante Läufe manchmal einige Minuten später.

- An US-Feiertagen meldet er „Keine neuen Kursdaten".
- Schlägt ein Lauf fehl (z. B. Yahoo nicht erreichbar), schickt GitHub dir eine E-Mail.
- **Achtung:** In öffentlichen Repos deaktiviert GitHub Zeitpläne, wenn 60 Tage lang nichts im Repo geändert wurde. Dann im Reiter Actions wieder aktivieren oder einfach eine Datei ändern (z. B. eine Einstellung).

Die Uhrzeit änderst du in `.github/workflows/swing-bot.yml` (Zeile `cron`, Zeitangabe in UTC).

## Offene Positionen eintragen

Damit der Bot dir Ausstiege meldet, trägst du nach jedem Kauf eine Zeile ein. Am besten im Secret `POSITIONS`, das du unter Settings → Secrets jederzeit mit **Update** bearbeiten kannst:

```
ticker,entry_date,entry_price,stop,partial_done
MSFT,2026-12-07,414.20,398.20,nein
AAPL,2026-12-01,231.00,221.40,ja
```

- `entry_date` = Kauftag (auch `07.12.2026` geht), `stop` = dein Stop
- Nach dem Teilverkauf bei +2R: `partial_done` auf `ja` setzen. Danach meldet der Bot, wenn der Rest unter den EMA20 fällt.
- Nach dem kompletten Verkauf: Zeile löschen.
- Deutsches Format mit `;` als Trennzeichen geht auch: `MSFT;07.12.2026;414,20;398,20;nein`

In einem **privaten** Repo kannst du stattdessen die Datei `positions.csv` bearbeiten. In einem öffentlichen Repo wäre sie für alle sichtbar.

## Eigene Einstellungen

Alle Regeln stehen kommentiert in `config.py`. Einige Beispiele:

- Strengere Signale: `REQUIRE_VOLUME_DRYUP = True` (Volumen muss im Rücksetzer sinken)
- Weniger Nachrichten: `SEND_EMPTY_REPORT = False` (nur noch melden, wenn es etwas zu tun gibt)
- Mehr Risiko pro Trade: lieber nicht über `0.01`

**Europäische Aktien:** `UNIVERSE = "file"` setzen und in `tickers.txt` Yahoo-Symbole mit Börsen-Suffix eintragen (`SAP.DE`, `OMV.VI`). Dazu `MARKET_INDEX` auf einen passenden Index setzen (Symbol auf finance.yahoo.com nachschlagen), `MARKET_TIMEZONE = "Europe/Berlin"`, `MARKET_CLOSE = "17:45"`, `MIN_DOLLAR_VOLUME` senken und den `cron` auf nach 17:45 Uhr verlegen.

## Lokal ausführen

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
python bot.py --dry-run     # Scan, Nachricht nur anzeigen
pytest                      # 68 Tests mit künstlichen Kursdaten
```

Für `--dry-run` mit Stückzahl: `ACCOUNT_SIZE=10000 python bot.py --dry-run`

## Wichtig zu wissen

- **Datenquelle:** Kurse kommen über `yfinance`, einen inoffiziellen Zugang zu Yahoo Finance. Das kann zeitweise ausfallen oder nach Änderungen bei Yahoo brechen. Meist hilft ein Update der Version in `requirements.txt`. Für echtes Geld ist langfristig eine offizielle Datenquelle (z. B. die API deines Brokers) besser.
- **Der Bot kennt dein Depot nicht.** Die Grenzen „max. 5–6 Positionen" und „max. 2 pro Branche im Depot" musst du selbst einhalten.
- **Nicht blind folgen:** Schau dir jeden Chart an, bevor du kaufst. Starte mit einem Demokonto oder kleinem Risiko (z. B. `RISK_PER_TRADE = 0.0025`).
- **Backtest:** `strategy.find_setup(ind, config, i)` bewertet jeden beliebigen Tag und lässt sich deshalb für einen Backtest wiederverwenden. Achtung: Mit der heutigen S&P-500-Liste fehlen Firmen, die früher rausgeflogen sind. Die Ergebnisse sehen dadurch besser aus, als sie waren.
- Keine Anlageberatung.

## Dateien

| Datei | Inhalt |
|---|---|
| `bot.py` | Hauptprogramm: Scan, Nachricht, Versand |
| `strategy.py` | Regeln: Indikatoren, Einstieg, Stop, Größe, Ausstieg |
| `data.py` | Datenabruf (Yahoo, Wikipedia) |
| `notify.py` | Versand über ntfy und Telegram |
| `config.py` | alle Einstellungen |
| `tickers.txt` | eigene Aktienliste bzw. Ersatzliste |
| `positions.csv` | Positionen (nur für private Repos) |
| `.github/workflows/swing-bot.yml` | Zeitplan für GitHub Actions |
| `tests/` | Tests mit künstlichen Kursdaten |
