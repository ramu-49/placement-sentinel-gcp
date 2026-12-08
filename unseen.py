import hmac
import html
import os
from datetime import datetime, timedelta

from google.cloud.firestore_v1.base_query import FieldFilter

import state
import telegram_io

IST = state.IST
WINDOW_DAYS = int(os.environ.get("UNSEEN_WINDOW_DAYS", "14"))
REMINDER_AFTER_HOURS = float(os.environ.get("REMINDER_AFTER_HOURS", "12"))
REMINDER_MAX_HOURS = float(os.environ.get("REMINDER_MAX_HOURS", "72"))
WEBHOOK_SECRET = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
MAX_ITEMS = 50
CHUNK_CHARS = 3500
BATCH_SIZE = 50
GMAIL_LINK = "https://mail.google.com/mail/u/0/#all/{}"
HELP_TEXT = "Commands:\n/unseen - alerts you have not read in Gmail yet"


def verify_secret(given):
    return bool(WEBHOOK_SECRET) and hmac.compare_digest(given or "", WEBHOOK_SECRET)


def is_owner(message):
    return str(message.get("chat", {}).get("id", "")) == telegram_io.OWNER_CHAT_ID


def command_of(text):
    if not text or not text.startswith("/"):
        return ""
    return text.split()[0].split("@")[0].lower()


def parse_time(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=IST)
    return parsed


def list_sent_alerts():
    cutoff = state.now() - timedelta(days=WINDOW_DAYS)
    query = state.emails.where(filter=FieldFilter("status", "==", "sent")).limit(1000)
    rows = []
    for doc in query.stream():
        data = doc.to_dict() or {}
        finished = data.get("finished_at")
        if finished and finished >= cutoff:
            data["id"] = doc.id
            rows.append(data)
    return rows


def read_states(service, ids):
    states = {}

    def callback(request_id, response, exception):
        if exception is None:
            labels = set(response.get("labelIds", []))
            if "TRASH" in labels:
                states[request_id] = "deleted"
            elif "UNREAD" in labels:
                states[request_id] = "unread"
            else:
                states[request_id] = "read"
        elif getattr(getattr(exception, "resp", None), "status", None) == 404:
            states[request_id] = "deleted"
        else:
            states[request_id] = "unknown"

    for start in range(0, len(ids), BATCH_SIZE):
        batch = service.new_batch_http_request(callback=callback)
        for msg_id in ids[start:start + BATCH_SIZE]:
            batch.add(
                service.users().messages().get(userId="me", id=msg_id, format="minimal"),
                request_id=msg_id,
            )
        batch.execute()
    return states


def collect(service):
    rows = list_sent_alerts()
    states = read_states(service, [row["id"] for row in rows]) if rows else {}
    unseen = [row for row in rows if states.get(row["id"]) == "unread"]
    unknown = sum(1 for row in rows if states.get(row["id"], "unknown") == "unknown")
    unseen.sort(key=lambda row: row["finished_at"], reverse=True)
    return unseen, unknown


def age_text(finished):
    seconds = max(0, (state.now() - finished).total_seconds())
    if seconds < 3600:
        return f"{int(seconds // 60)}m ago"
    hours = int(seconds // 3600)
    return f"{hours}h ago" if hours < 48 else f"{hours // 24}d ago"


def deadline_text(row):
    parsed = parse_time(row.get("deadline_iso"))
    if not parsed:
        return ""
    label = parsed.astimezone(IST).strftime("%d %b, %I:%M %p")
    return f"deadline passed ({label})" if parsed < state.now() else f"deadline {label}"


def format_item(index, row):
    subject = html.escape((row.get("subject") or "(no subject)")[:120])
    company = html.escape((row.get("company") or "")[:80])
    lines = [f"{index}. <b>{company or subject}</b>"]
    if company:
        lines.append(f"   {subject}")
    details = [f"alerted {age_text(row['finished_at'])}"]
    deadline = deadline_text(row)
    if deadline:
        details.append(deadline)
    if row.get("spam"):
        details.append("found in Spam")
    lines.append("   " + " \u00b7 ".join(details))
    lines.append(f'   <a href="{GMAIL_LINK.format(row["id"])}">Open in Gmail</a>')
    return "\n".join(lines)


def build_messages(title, rows, footer=""):
    shown = rows[:MAX_ITEMS]
    blocks = [format_item(i, row) for i, row in enumerate(shown, 1)]
    if len(rows) > len(shown):
        footer = f"+{len(rows) - len(shown)} more not shown.\n{footer}".strip()
    chunks = []
    current = title
    for block in blocks:
        if len(current) + len(block) + 2 > CHUNK_CHARS:
            chunks.append(current)
            current = block
        else:
            current = f"{current}\n\n{block}"
    chunks.append(current)
    if footer:
        chunks[-1] = f"{chunks[-1]}\n\n{footer}"
    return chunks


def respond_unseen(service, chat_id):
    unseen, unknown = collect(service)
    footer = f"\u26a0\ufe0f Could not check {unknown} mail(s) right now." if unknown else ""
    if not unseen:
        text = "\u2705 No unseen alerts. Everything is read or deleted."
        telegram_io.send(chat_id, f"{text}\n\n{footer}" if footer else text)
        return
    title = f"\U0001F4EC <b>Unseen alerts ({len(unseen)})</b>"
    for chunk in build_messages(title, unseen, footer):
        telegram_io.send(chat_id, chunk)


def remind(service):
    unseen, _ = collect(service)
    now = state.now()
    due = []
    for row in unseen:
        age_hours = (now - row["finished_at"]).total_seconds() / 3600
        if age_hours < REMINDER_AFTER_HOURS or age_hours > REMINDER_MAX_HOURS:
            continue
        if row.get("reminded_at"):
            continue
        deadline = parse_time(row.get("deadline_iso"))
        if deadline and deadline < now:
            continue
        due.append(row)
    due.sort(key=lambda row: row["finished_at"])
    due = due[:MAX_ITEMS]
    if not due:
        return 0
    title = f"\U0001F514 <b>Reminder: {len(due)} alert(s) still unread in Gmail</b>"
    results = [telegram_io.notify_owner(chunk).ok for chunk in build_messages(title, due)]
    if all(results):
        for row in due:
            state.emails.document(row["id"]).set({"reminded_at": now}, merge=True)
    return len(due)
