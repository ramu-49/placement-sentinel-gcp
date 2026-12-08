import hashlib
import re
from dataclasses import dataclass
from datetime import timedelta

from rapidfuzz import fuzz

WHERE_MIN_RATIO = 80
MIN_IMAGE_BYTES = 30000
REMINDER_GAP = timedelta(hours=12)
URGENT_WINDOW = timedelta(hours=24)
TOPIC_TYPES = {"drive_announcement", "registration", "jd"}
NEVER_SUPPRESS_TYPES = {"shortlist_result", "offer"}
DECISIVE_LIST_STATUSES = {"FOUND", "NEAR_MATCH", "NAME_ONLY", "NOT_FOUND"}
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp")
COMPANY_SUFFIXES = {
    "technologies", "technology", "tech", "pvt", "private", "ltd", "limited", "inc", "llp",
    "solutions", "services", "corp", "corporation", "india", "company", "co", "the",
}
MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
TIME_12H = re.compile(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*([ap])\.?m\b\.?", re.I)
TIME_24H = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
DATE_DAY_FIRST = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s*(?:of\s+)?(" + MONTHS + r")[a-z]*\b", re.I)
DATE_MONTH_FIRST = re.compile(r"\b(" + MONTHS + r")[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b", re.I)


@dataclass
class Decision:
    action: str
    kind: str
    duplicate_of: str = ""


def normalize_subject(subject):
    text = (subject or "").lower()
    text = re.sub(r"\[[^\]]*\]", " ", text)
    text = re.sub(r"^\s*((re|fw|fwd)\s*:\s*)+", "", text)
    text = re.sub(r"\b(gentle |final |last )?reminder\b|\burgent\b|\bimportant\b|\bfinal call\b", " ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def attachment_hashes(attachments):
    hashes = []
    for filename, raw in attachments:
        if filename.lower().endswith(IMAGE_SUFFIXES) and len(raw) < MIN_IMAGE_BYTES:
            continue
        hashes.append(hashlib.sha1(raw).hexdigest())
    return sorted(hashes)


def body_hash(body):
    return hashlib.sha1(" ".join((body or "").lower().split()).encode("utf-8")).hexdigest()


def find_exact_duplicate(candidates, subject_key, hashes, digest):
    if not subject_key:
        return None
    for candidate in candidates:
        same_files = sorted(candidate.get("attach_hashes", [])) == hashes
        if same_files and candidate.get("body_hash") == digest:
            return candidate
    return None


def company_key(name):
    tokens = re.findall(r"[a-z0-9]+", (name or "").lower())
    return " ".join(t for t in tokens if t not in COMPANY_SUFFIXES)


def time_signature(text):
    signature = set()
    value = text or ""
    for hour, minute, meridiem in (m.groups() for m in TIME_12H.finditer(value)):
        hour = int(hour) % 12 + (12 if meridiem.lower() == "p" else 0)
        signature.add(f"{hour:02d}:{minute or '00'}")
    rest = TIME_12H.sub(" ", value)
    for hour, minute in (m.groups() for m in TIME_24H.finditer(rest)):
        signature.add(f"{int(hour):02d}:{minute}")
    dates_only = TIME_24H.sub(" ", rest)
    for day, month in (m.groups() for m in DATE_DAY_FIRST.finditer(dates_only)):
        signature.add(f"{int(day):02d}-{month.lower()}")
    for month, day in (m.groups() for m in DATE_MONTH_FIRST.finditer(dates_only)):
        signature.add(f"{int(day):02d}-{month.lower()}")
    return sorted(signature)


def signature_changed(previous, current):
    return bool(current) and set(current) != set(previous or [])


def where_changed(previous, current):
    if not (current or "").strip():
        return False
    if not (previous or "").strip():
        return True
    return fuzz.token_set_ratio(previous.lower(), current.lower()) < WHERE_MIN_RATIO


def details_changed(previous, current):
    return (
        signature_changed(previous.get("deadline_sig"), current["deadline_sig"])
        or signature_changed(previous.get("when_sig"), current["when_sig"])
        or where_changed(previous.get("where"), current["where"])
    )


def decide(candidates, current, now, list_status):
    if list_status in DECISIVE_LIST_STATUSES or current["email_type"] in NEVER_SUPPRESS_TYPES:
        return Decision("send", "new")
    if not current["company_key"]:
        return Decision("send", "new")
    related = [
        c
        for c in candidates
        if c.get("company_key") == current["company_key"]
        and (c.get("email_type") == current["email_type"] or current["is_reminder"])
    ]
    if not related:
        return Decision("send", "new")
    if not current["is_reminder"] and current["email_type"] not in TOPIC_TYPES:
        return Decision("send", "new")
    if all(details_changed(candidate, current) for candidate in related):
        return Decision("send", "update")
    previous = related[0]
    deadline = current["deadline_dt"]
    if (
        deadline is not None
        and now <= deadline <= now + URGENT_WINDOW
        and now - previous["finished_at"] >= REMINDER_GAP
    ):
        return Decision("send", "reminder")
    return Decision("suppress", "repeat", previous.get("id", ""))