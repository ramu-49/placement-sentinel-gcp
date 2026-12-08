import html

MAX_HEADLINE_CHARS = 200
MAX_NOTE_CHARS = 80
MAX_LABEL_CHARS = 120
MAX_FIELD_CHARS = 100
MAX_ACTION_CHARS = 160
MAX_RULES_CHARS = 350
MAX_SUMMARY_CHARS = 700
MAX_SENDER_CHARS = 120

DEFAULT_LABELS = {
    "apply": "Apply or register",
    "meeting": "Meeting link",
    "jd": "Job description",
    "list": "List or sheet",
}
MISSING_LINK_LINE = "🔗 The email asks you to apply or fill a form, but I couldn't find the link. Please open the email."


def esc(text, limit=None):
    cleaned = " ".join(str(text or "").split())
    if limit:
        cleaned = cleaned[:limit]
    return html.escape(cleaned, quote=False)


def list_line(status, check_result):
    if status == "FOUND":
        matched = ", ".join(check_result.get("matched_on", []))
        line = "✅ You are on the list"
        if matched:
            line += f" (matched on {esc(matched)})"
        if any(item.get("via_ocr") for item in check_result.get("evidence", [])):
            line += ". It was read from a scanned copy, so please double-check"
        return line
    if status == "NEAR_MATCH":
        return "❓ An ID very similar to yours appears on the list, possibly a typo. Please check the file"
    if status == "NAME_ONLY":
        return "❓ Your name appears on the list, but nothing confirms it is you. Please check the file"
    if status == "NOT_FOUND":
        return "📋 You are not on this list"
    if status == "UNVERIFIABLE":
        return "⚠️ I couldn't check the list automatically. Please open the email or attachment"
    return ""


def link_lines(selected, notes):
    by_id = {item.id: item.note for item in notes}
    lines = []
    for index, link in enumerate(selected, start=1):
        note = esc(by_id.get(index, ""), MAX_NOTE_CHARS) or DEFAULT_LABELS[link.category]
        lines.append(f"🔗 {note}: {esc(link.url)}")
    return lines


def choose_emoji(status, mode, urgent, is_reminder):
    if status == "FOUND":
        return "✅"
    if mode == "update":
        return "🔄"
    if urgent:
        return "⚠️"
    if mode == "reminder" or is_reminder:
        return "🔔"
    return "📩"


def build_alert(result, status, check_result, selected, missing_link, subject, mode="new", urgent=False):
    headline = result.headline.strip() or subject
    if mode == "update":
        headline = f"Update: {headline}"
    emoji = choose_emoji(status, mode, urgent, result.is_reminder)
    parts = [f"{emoji} <b>{esc(headline, MAX_HEADLINE_CHARS)}</b>", ""]
    facts = []
    label = " | ".join(x for x in (result.company.strip(), result.role.strip()) if x)
    if label:
        facts.append(f"📌 {esc(label, MAX_LABEL_CHARS)}")
    if result.event_when.strip():
        facts.append(f"🗓 When: {esc(result.event_when, MAX_FIELD_CHARS)}")
    if result.event_where.strip():
        facts.append(f"📍 Where: {esc(result.event_where, MAX_FIELD_CHARS)}")
    if result.deadline.strip():
        facts.append(f"📅 Deadline: {esc(result.deadline, MAX_FIELD_CHARS)}")
    line = list_line(status, check_result)
    if line:
        facts.append(line)
    if result.action.strip():
        facts.append(f"👉 Action: {esc(result.action, MAX_ACTION_CHARS)}")
    if result.instructions.strip() and status != "NOT_FOUND":
        facts.append(f"📝 Rules: {esc(result.instructions, MAX_RULES_CHARS)}")
    facts.extend(link_lines(selected, result.link_notes))
    if missing_link:
        facts.append(MISSING_LINK_LINE)
    if facts:
        parts.extend(facts)
        parts.append("")
    if result.summary.strip():
        parts.append(esc(result.summary, MAX_SUMMARY_CHARS))
    return "\n".join(parts).strip()


def build_fallback(sender, subject, status, check_result, selected, missing_link):
    parts = [f"📩 <b>{esc(subject, MAX_HEADLINE_CHARS)}</b>", f"From: {esc(sender, MAX_SENDER_CHARS)}", ""]
    facts = []
    line = list_line(status, check_result)
    if line:
        facts.append(line)
    facts.extend(link_lines(selected, []))
    if missing_link:
        facts.append(MISSING_LINK_LINE)
    if facts:
        parts.extend(facts)
        parts.append("")
    parts.append("ℹ️ The summary service is unavailable right now, so this is a basic alert.")
    return "\n".join(parts).strip()