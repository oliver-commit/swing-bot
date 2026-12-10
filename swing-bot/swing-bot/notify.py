"""Versand per ntfy (ohne Konto) oder Telegram-Bot-API."""
from __future__ import annotations

import requests

API = "https://api.telegram.org/bot{token}/{method}"
LIMIT = 4000  # Telegram erlaubt 4096 Zeichen pro Nachricht


def split_message(text: str, limit: int = LIMIT, measure=len) -> list[str]:
    """Teilt lange Nachrichten an Zeilenumbrüchen (measure = Längenmaß, z. B. Bytes)."""
    parts, current = [], ""
    for line in text.splitlines():
        while measure(line) > limit:
            if current:
                parts.append(current)
                current = ""
            cut = limit
            while measure(line[:cut]) > limit:
                cut -= 1
            parts.append(line[:cut])
            line = line[cut:]
        candidate = f"{current}\n{line}" if current else line
        if measure(candidate) > limit:
            parts.append(current)
            current = line
        else:
            current = candidate
    if current:
        parts.append(current)
    return parts or [""]


def _call(token: str, method: str, payload: dict | None = None) -> dict:
    try:
        resp = requests.post(API.format(token=token, method=method), json=payload or {}, timeout=30)
    except requests.RequestException as exc:
        # Token aus der Fehlermeldung entfernen, damit er nie im Log landet
        raise RuntimeError(f"Telegram nicht erreichbar: {str(exc).replace(token, '***')}") from None
    data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
    if resp.status_code != 200 or not data.get("ok"):
        raise RuntimeError(f"Telegram-Fehler {resp.status_code}: {data.get('description', resp.text[:200])}")
    return data


def send_message(token: str, chat_id: str, text: str) -> None:
    for part in split_message(text):
        _call(token, "sendMessage", {"chat_id": chat_id, "text": part, "disable_web_page_preview": True})


def get_chat_ids(token: str) -> list[tuple[str, str]]:
    """Chats, die dem Bot zuletzt geschrieben haben: [(chat_id, name)]."""
    data = _call(token, "getUpdates")
    seen = {}
    for update in data.get("result", []):
        msg = update.get("message") or update.get("channel_post") or {}
        chat = msg.get("chat") or {}
        if "id" in chat:
            name = chat.get("title") or " ".join(filter(None, [chat.get("first_name"), chat.get("last_name")]))
            seen[str(chat["id"])] = name or chat.get("username", "")
    return list(seen.items())


# --- ntfy ---------------------------------------------------------------------

NTFY_LIMIT_BYTES = 3900  # ntfy macht aus Nachrichten über 4.096 Bytes einen Dateianhang


def _utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def send_ntfy(topic: str, text: str, server: str = "https://ntfy.sh", title: str = "Swing-Bot",
              priority: int = 3, token: str | None = None) -> None:
    """Schickt eine Push-Nachricht an ein ntfy-Thema (App: ntfy, iOS/Android)."""
    url = f"{server.rstrip('/')}/{topic}"
    parts = split_message(text, NTFY_LIMIT_BYTES, measure=_utf8_len)
    for n, part in enumerate(parts, 1):
        headers = {
            "Title": title if len(parts) == 1 else f"{title} ({n}/{len(parts)})",
            "Priority": str(priority),
            "Tags": "chart_with_upwards_trend",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            resp = requests.post(url, data=part.encode("utf-8"), headers=headers, timeout=30)
        except requests.RequestException as exc:
            # Thema wirkt wie ein Passwort: nie im Log ausgeben
            raise RuntimeError(f"ntfy nicht erreichbar: {str(exc).replace(topic, '***')}") from None
        if resp.status_code != 200:
            raise RuntimeError(f"ntfy-Fehler {resp.status_code}: {resp.text[:200].replace(topic, '***')}")
