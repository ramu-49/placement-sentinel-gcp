import html
import os
import re
from dataclasses import dataclass

import requests

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
OWNER_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
TIMEOUT_SECONDS = 10
PERMANENT_MARKERS = (
    "chat not found",
    "user is deactivated",
    "bot was blocked",
    "bot was kicked",
    "peer_id_invalid",
    "chat_write_forbidden",
    "have no rights to send",
)


@dataclass
class SendResult:
    ok: bool
    permanent: bool = False
    error: str = ""


def strip_tags(text):
    return html.unescape(re.sub(r"<[^>]+>", "", text))


def post(chat_id, text, use_html):
    payload = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    if use_html:
        payload["parse_mode"] = "HTML"
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    return requests.post(url, data=payload, timeout=TIMEOUT_SECONDS)


def describe(response):
    try:
        return str(response.json().get("description", ""))
    except ValueError:
        return response.text[:200]


def send(chat_id, text):
    try:
        response = post(chat_id, text, True)
        if response.status_code == 400 and "parse entities" in describe(response).lower():
            response = post(chat_id, strip_tags(text), False)
    except requests.RequestException as e:
        return SendResult(False, False, str(e))
    if response.status_code == 200:
        return SendResult(True)
    description = describe(response)
    permanent = response.status_code == 403 or any(
        marker in description.lower() for marker in PERMANENT_MARKERS
    )
    print(f"DEBUG: Telegram error {response.status_code} for chat {chat_id}: {description}")
    return SendResult(False, permanent, f"{response.status_code} {description}")


def notify_owner(text):
    return send(OWNER_CHAT_ID, text)