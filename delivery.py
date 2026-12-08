import html
import time
from dataclasses import dataclass

import language
import state
import telegram_io

PAUSE_SECONDS = 0.05


@dataclass
class Recipient:
    chat_id: str
    name: str
    owner: bool


class DeliveryError(Exception):
    pass


def load_recipients():
    owner = Recipient(telegram_io.OWNER_CHAT_ID, "Owner", True)
    others = []
    for chat_id, data in state.list_recipients():
        chat_id = str(chat_id).strip()
        if not chat_id or chat_id == owner.chat_id or data.get("active", True) is False:
            continue
        others.append(Recipient(chat_id, str(data.get("name") or chat_id), False))
    return [owner] + others


def deliver(msg_id, text):
    delivered = set(state.get_delivered(msg_id))
    failed = []
    paused = []
    for recipient in load_recipients():
        if recipient.chat_id in delivered:
            continue
        result = telegram_io.send(recipient.chat_id, language.localize(recipient.chat_id, text))
        if result.ok:
            state.mark_delivered(msg_id, recipient.chat_id)
        elif result.permanent and not recipient.owner:
            state.deactivate_recipient(recipient.chat_id, result.error)
            paused.append(recipient)
        else:
            failed.append(recipient)
        time.sleep(PAUSE_SECONDS)
    if paused:
        names = html.escape(", ".join(r.name for r in paused), quote=False)
        telegram_io.notify_owner(
            f"⚠️ I couldn't deliver to {names} (the bot is blocked or the chat was not found), "
            "so their alerts are paused. Set active to true in the Firestore recipients "
            "collection once they press Start again."
        )
    if failed:
        raise DeliveryError("delivery failed for " + ", ".join(r.name for r in failed))