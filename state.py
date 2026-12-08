from datetime import datetime, timedelta, timezone
from google.cloud import firestore
from google.cloud.firestore_v1.base_query import FieldFilter

IST = timezone(timedelta(hours=5, minutes=30))
LEASE = timedelta(minutes=5)
MAX_ATTEMPTS = 3
RETENTION = timedelta(days=60)
RECENT_WINDOW = timedelta(days=7)
FINAL_STATUSES = {"sent", "skipped", "suppressed", "spam_skipped"}

db = firestore.Client()
emails = db.collection("processed_emails")
meta = db.collection("meta")
daily = db.collection("daily_counts")
recipients = db.collection("recipients")


def now():
    return datetime.now(timezone.utc)


def today_key():
    return datetime.now(IST).strftime("%Y-%m-%d")


@firestore.transactional
def _claim(tx, ref, ts):
    snap = ref.get(transaction=tx)
    attempts = 0
    if snap.exists:
        data = snap.to_dict()
        status = data.get("status")
        attempts = data.get("attempts", 0)
        if status in FINAL_STATUSES or attempts >= MAX_ATTEMPTS:
            return False
        claimed_at = data.get("claimed_at")
        if status == "processing" and claimed_at and ts - claimed_at < LEASE:
            return False
    tx.set(
        ref,
        {
            "status": "processing",
            "claimed_at": ts,
            "attempts": attempts + 1,
            "expire_at": ts + RETENTION,
        },
        merge=True,
    )
    return True


def claim_message(msg_id):
    return _claim(db.transaction(), emails.document(msg_id), now())


def finish_message(msg_id, status, fields=None):
    payload = dict(fields or {})
    payload["status"] = status
    payload["finished_at"] = now()
    emails.document(msg_id).set(payload, merge=True)
    counters = {}
    if status == "sent":
        counters["count"] = firestore.Increment(1)
    if status == "suppressed":
        counters["suppressed"] = firestore.Increment(1)
    if payload.get("important"):
        counters["placement_emails"] = firestore.Increment(1)
    if payload.get("spam") and status != "error":
        counters["spam_total"] = firestore.Increment(1)
        if status == "sent":
            counters["spam_alerted"] = firestore.Increment(1)
    if counters:
        daily.document(today_key()).set(counters, merge=True)


def today_count():
    snap = daily.document(today_key()).get()
    return snap.to_dict().get("count", 0) if snap.exists else 0


def find_alerts(field, value, days=7):
    if not value:
        return []
    cutoff = now() - timedelta(days=days)
    docs = emails.where(filter=FieldFilter(field, "==", value)).limit(30).stream()
    rows = []
    for doc in docs:
        data = doc.to_dict()
        finished = data.get("finished_at")
        if data.get("status") == "sent" and finished and finished >= cutoff:
            data["id"] = doc.id
            rows.append(data)
    rows.sort(key=lambda r: r["finished_at"], reverse=True)
    return rows


def recent_from(from_address):
    rows = find_alerts("from", from_address, days=RECENT_WINDOW.days)
    return [{"from": from_address, "subject": r.get("subject", "")} for r in reversed(rows[:3])]


def save_alert(msg_id, text, fields):
    payload = dict(fields or {})
    payload["alert_text"] = text
    emails.document(msg_id).set(payload, merge=True)


def get_alert_text(msg_id):
    snap = emails.document(msg_id).get()
    return snap.to_dict().get("alert_text") if snap.exists else None


def get_delivered(msg_id):
    snap = emails.document(msg_id).get()
    return list(snap.to_dict().get("delivered", [])) if snap.exists else []


def mark_delivered(msg_id, chat_id):
    emails.document(msg_id).set({"delivered": firestore.ArrayUnion([chat_id])}, merge=True)


def list_recipients():
    return [(doc.id, doc.to_dict() or {}) for doc in recipients.stream()]


def deactivate_recipient(chat_id, reason):
    recipients.document(chat_id).set(
        {"active": False, "deactivated_reason": reason[:300], "deactivated_at": now()}, merge=True
    )


def get_history_id():
    snap = meta.document("gmail_history").get()
    return snap.to_dict().get("history_id") if snap.exists else None


def advance_history_id(new_id):
    ref = meta.document("gmail_history")

    @firestore.transactional
    def _advance(tx):
        snap = ref.get(transaction=tx)
        current = snap.to_dict().get("history_id") if snap.exists else None
        if current is None or int(new_id) > int(current):
            tx.set(ref, {"history_id": str(new_id), "updated_at": now()})

    _advance(db.transaction())