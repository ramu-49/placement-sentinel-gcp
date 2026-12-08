import re
from datetime import datetime, timedelta, timezone

from rapidfuzz import fuzz

from dedupe import time_signature

IST = timezone(timedelta(hours=5, minutes=30))
TEXT_MIN_RATIO = 85
URGENT_WINDOW = timedelta(hours=24)
MONTH_PATTERN = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b", re.I)
EMAIL_TYPES = {
    "drive_announcement",
    "registration",
    "shortlist_result",
    "test_schedule",
    "interview_schedule",
    "offer",
    "jd",
    "other",
}


def normalize(text):
    return " ".join((text or "").lower().split())


def number_set(source):
    return {str(int(n)) for n in re.findall(r"\d{1,9}", source)}


def numbers_supported(value, numbers):
    for found in re.findall(r"\d{1,9}", value):
        if int(found) != 0 and str(int(found)) not in numbers:
            return False
    return True


def months_supported(value, source):
    for match in MONTH_PATTERN.finditer(value):
        if not re.search(r"\b" + match.group(1).lower() + r"[a-z]*", source):
            return False
    return True


def text_supported(value, source):
    return fuzz.partial_ratio(normalize(value), source) >= TEXT_MIN_RATIO


SEGMENT_SPLIT = re.compile(r"\s*[\(\[,;|]\s*|\s+[-–—]\s+")


def trim_to_supported(value, source):
    value = (value or "").strip()
    if not value:
        return ""
    if text_supported(value, source):
        return value
    first = SEGMENT_SPLIT.split(value)[0].strip()
    if len(first) >= 2 and text_supported(first, source):
        return first
    return ""


def parse_iso(value):
    try:
        parsed = datetime.fromisoformat((value or "").strip())
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=IST)


def moments_supported(value, source_signature):
    return set(time_signature(value)) <= source_signature


def iso_supported(value, source, numbers, source_signature):
    parsed = parse_iso(value)
    if not parsed:
        return False
    pairs = {s for s in source_signature if "-" in s}
    month_name = parsed.strftime("%b").lower()
    if pairs and f"{parsed.day:02d}-{month_name}" not in pairs:
        return False
    month_ok = str(parsed.month) in numbers or any(
        m.group(1).lower() == parsed.strftime("%b").lower() for m in MONTH_PATTERN.finditer(source)
    )
    return str(parsed.day) in numbers and month_ok


def within_window(moment, now):
    return moment is not None and now <= moment <= now + URGENT_WINDOW


def clean(result, source_text, now):
    source = normalize(source_text)
    numbers = number_set(source)
    source_signature = set(time_signature(source))
    updates = {}
    dropped = []

    def drop(name):
        updates[name] = ""
        dropped.append(name)

    for name in ("company", "role", "event_where"):
        value = getattr(result, name)
        trimmed = trim_to_supported(value, source)
        if value.strip() and trimmed != value.strip():
            if trimmed:
                updates[name] = trimmed
                dropped.append(f"{name}_trimmed")
            else:
                drop(name)

    for name in ("eligible_branches", "eligible_programs"):
        value = getattr(result, name)
        if value.strip() and not text_supported(value, source):
            drop(name)

    for name in ("event_when", "deadline"):
        value = getattr(result, name)
        if value.strip() and not (
            numbers_supported(value, numbers)
            and months_supported(value, source)
            and moments_supported(value, source_signature)
        ):
            drop(name)

    for name in ("action", "headline", "summary", "instructions"):
        value = getattr(result, name)
        if value.strip() and not (
            numbers_supported(value, numbers) and moments_supported(value, source_signature)
        ):
            drop(name)

    for name in ("event_iso", "deadline_iso"):
        value = getattr(result, name)
        if value.strip() and not iso_supported(value, source, numbers, source_signature):
            drop(name)

    notes = []
    for note in result.link_notes:
        if (
            numbers_supported(note.note, numbers)
            and months_supported(note.note, source)
            and moments_supported(note.note, source_signature)
        ):
            notes.append(note)
        else:
            dropped.append(f"link_note_{note.id}")
    updates["link_notes"] = notes

    if result.email_type not in EMAIL_TYPES:
        updates["email_type"] = "other"
        dropped.append("email_type")

    return result.model_copy(update=updates), dropped