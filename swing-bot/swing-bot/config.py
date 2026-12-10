"""Einstellungen des Swing-Bots.

Alles in dieser Datei darfst du anpassen. Geheime Werte (Telegram-Token,
Chat-ID, Kontogröße, offene Positionen) gehören NICHT hierher, sondern in
die GitHub Secrets (siehe README).
"""

# --- Universum ---------------------------------------------------------------
# "sp500" = aktuelle S&P-500-Liste von Wikipedia (inkl. Sektoren)
# "file"  = eigene Liste aus tickers.txt (z. B. für europäische Aktien)
UNIVERSE = "sp500"
TICKERS_FILE = "tickers.txt"

# Marktfilter: Yahoo-Symbol des Leitindex und Anzeigename
MARKET_INDEX = "^GSPC"
MARKET_INDEX_NAME = "S&P 500"

# Börsenzeit: wann der Handelstag als abgeschlossen gilt (Zeitzone der Börse)
MARKET_TIMEZONE = "America/New_York"
MARKET_CLOSE = "16:15"           # für Xetra z. B. "Europe/Berlin" und "17:45"

# Währung, falls Yahoo für eine Aktie keine liefert
DEFAULT_CURRENCY = "USD"

# --- Liquidität --------------------------------------------------------------
MIN_PRICE = 10.0                 # keine Aktien unter 10 (Handelswährung)
MIN_DOLLAR_VOLUME = 20_000_000   # Ø Tagesumsatz (Kurs × Volumen, 20 Tage)

# --- Trend und relative Stärke ----------------------------------------------
RS_LOOKBACK_DAYS = 126           # ca. 6 Monate
RS_TOP_FRACTION = 0.20           # nur die stärksten 20 % des Universums

# --- Rücksetzer (Setup) -----------------------------------------------------
PULLBACK_MIN_DAYS = 3            # Rücksetzer dauert 3 ...
PULLBACK_MAX_DAYS = 10           # ... bis 10 Handelstage
MIN_PULLBACK_ATR = 1.0           # mindestens 1 ATR vom Hoch zurückgekommen
MA_TOUCH_TOLERANCE = 0.01        # Tief höchstens 1 % über dem 20-Tage-EMA
MAX_BELOW_SMA50 = 0.03           # Tief höchstens 3 % unter dem 50-Tage-Schnitt
REQUIRE_VOLUME_DRYUP = False     # True = Volumen im Rücksetzer muss sinken

# --- Risiko und Trade-Plan --------------------------------------------------
RISK_PER_TRADE = 0.01            # 1 % des Kontos pro Trade
MAX_POSITION_FRACTION = 0.25     # keine Position größer als 25 % des Kontos
ACCOUNT_CURRENCY = "EUR"         # Währung deiner Kontogröße
STOP_BUFFER_ATR = 0.1            # Stop 0,1 ATR unter dem Rücksetzer-Tief
MIN_STOP_ATR = 1.0               # Stop mindestens 1 ATR entfernt
MAX_STOP_ATR = 3.0               # weiter als 3 ATR = Signal verwerfen
TARGET_R = 2.0                   # Teilverkauf bei +2R
MAX_GAP_ATR = 0.5                # nicht kaufen, wenn höher als Schluss + 0,5 ATR

# --- Signalliste ------------------------------------------------------------
MAX_SIGNALS = 5                  # höchstens so viele Signale pro Tag
MAX_PER_SECTOR = 2               # höchstens 2 Signale aus einer Branche
EARNINGS_BUFFER_DAYS = 14        # kein Signal, wenn Quartalszahlen so nah sind

# --- Ausstieg (offene Positionen) -------------------------------------------
EXIT_MA = "ema20"                # Rest verkaufen bei Schluss unter dem 20-Tage-EMA
TIME_STOP_DAYS = 10              # Zeit-Stop nach 10 Handelstagen ...
TIME_STOP_MIN_R = 1.0            # ... wenn bis dahin nie +1R erreicht wurde
POSITION_EARNINGS_WARN_DAYS = 7  # Warnung, wenn Zahlen in den nächsten 7 Tagen

# --- Nachrichten ------------------------------------------------------------
NTFY_SERVER = "https://ntfy.sh"  # Server der ntfy-App (so lassen, außer du betreibst einen eigenen)
SEND_EMPTY_REPORT = True         # auch an Tagen ohne Signal kurz melden
SEND_STALE_NOTICE = True         # melden, wenn es keine neuen Kursdaten gibt
