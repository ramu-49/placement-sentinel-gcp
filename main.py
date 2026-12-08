import os
import json
import base64
import time
from google import genai
from google.genai import types
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

import composer
import dedupe
import delivery
import doc_reader
import eligibility
import grounding
import links as link_tools
import matcher
import message
import language
import spam_filter
import state
import summarizer
import telegram_io
import unseen
import voice

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")

client = genai.Client(api_key=GEMINI_API_KEY)
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-flash-lite-latest")

USER_NAME = os.environ["USER_NAME"]
USER_REG_NO = os.environ["USER_REG_NO"]
USER_NEO_ID = os.environ["USER_NEO_ID"]
IDENTITY = matcher.Identity(USER_NAME, USER_REG_NO, USER_NEO_ID)
PROFILE = eligibility.load_profile()

DOCUMENT_CHARS = 8000
LIST_PREVIEW_ROWS = 12
APPLY_EMAIL_TYPES = {"drive_announcement", "registration", ""}


def get_gmail_service():
    token_info = json.loads(os.environ.get("GMAIL_TOKEN_JSON"))
    creds = Credentials.from_authorized_user_info(token_info)
    return build("gmail", "v1", credentials=creds)


def decode_part(data):
    return base64.urlsafe_b64decode(data).decode("utf-8", errors="ignore")


def collect_bodies(payload, plain, html):
    if payload.get("filename"):
        return
    mime = payload.get("mimeType", "")
    data = payload.get("body", {}).get("data", "")
    if data and mime == "text/plain":
        plain.append(decode_part(data))
    elif data and mime == "text/html":
        html.append(decode_part(data))
    for part in payload.get("parts", []):
        collect_bodies(part, plain, html)


def get_email_bodies(payload):
    plain, html = [], []
    collect_bodies(payload, plain, html)
    return "\n".join(plain), "\n".join(html)


def get_attachments(service, msg_id, payload):
    attachments = []

    def walk(part):
        filename = part.get("filename", "")
        body = part.get("body", {})
        if filename and body.get("attachmentId"):
            att = service.users().messages().attachments().get(
                userId="me", messageId=msg_id, id=body["attachmentId"]
            ).execute()
            attachments.append((filename, base64.urlsafe_b64decode(att["data"])))
        elif filename and body.get("data"):
            attachments.append((filename, base64.urlsafe_b64decode(body["data"])))
        for sub in part.get("parts", []):
            walk(sub)

    walk(payload)
    return attachments


def ocr_with_gemini(raw_bytes, mime_type):
    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=[types.Part.from_bytes(data=raw_bytes, mime_type=mime_type), doc_reader.OCR_PROMPT],
    )
    return response.text


def build_attachment_text(documents, check_result):
    list_files = {s["source"] for s in check_result["sources"] if s["list_like"]}
    chunks = []
    for doc in documents:
        header = f"[{doc.kind}: {doc.filename}]"
        if doc.filename in list_files:
            preview = "\n".join(doc.lines[:LIST_PREVIEW_ROWS])
            chunks.append(f"{header} list with {len(doc.lines)} rows, first rows only:\n{preview}")
        else:
            chunks.append(f"{header}\n{doc.text[:DOCUMENT_CHARS]}")
    return "\n\n".join(chunks)


def fetch_history_ids(service, start_id):
    ids = []
    page_token = None
    while True:
        response = service.users().history().list(
            userId="me",
            startHistoryId=start_id,
            historyTypes=["messageAdded"],
            labelId="INBOX",
            pageToken=page_token,
        ).execute()
        for record in response.get("history", []):
            for added in record.get("messagesAdded", []):
                ids.append(added["message"]["id"])
        page_token = response.get("nextPageToken")
        if not page_token:
            return ids


def fetch_recent_ids(service):
    response = service.users().messages().list(
        userId="me", labelIds=["INBOX"], q="newer_than:1d", maxResults=25
    ).execute()
    return [m["id"] for m in response.get("messages", [])]


def resolve_message_ids(service, new_history_id):
    last_id = state.get_history_id()
    if last_id is None:
        if new_history_id:
            state.advance_history_id(new_history_id)
        return []
    try:
        ids = fetch_history_ids(service, last_id)
    except HttpError as e:
        if e.resp.status != 404:
            raise
        ids = fetch_recent_ids(service)
    return list(dict.fromkeys(ids))


def describe_sources(check_result):
    return [
        f"{s['source']}:{s['rows']}rows:{'full' if s['complete'] else 'partial'}"
        for s in check_result["sources"]
        if s["kind"] != "body" or s["rows"]
    ]


def build_decision_input(result, now):
    return {
        "company_key": dedupe.company_key(result.company),
        "email_type": result.email_type,
        "is_reminder": result.is_reminder,
        "deadline_sig": dedupe.time_signature(result.deadline),
        "when_sig": dedupe.time_signature(result.event_when),
        "where": result.event_where.strip(),
        "deadline_dt": grounding.parse_iso(result.deadline_iso),
    }


GEMINI_FALLBACK_MODEL = os.environ.get("GEMINI_FALLBACK_MODEL", "gemini-3.1-flash-lite")
RETRY_DELAYS = (2, 5)
TRANSIENT_MARKERS = (
    "503",
    "429",
    "unavailable",
    "resource_exhausted",
    "high demand",
    "overloaded",
    "timed out",
    "deadline",
)


def is_transient(error):
    text = str(error).lower()
    return any(marker in text for marker in TRANSIENT_MARKERS)


def summarize_with_retry(from_address, inputs, recent):
    models = [GEMINI_MODEL]
    if GEMINI_FALLBACK_MODEL and GEMINI_FALLBACK_MODEL != GEMINI_MODEL:
        models.append(GEMINI_FALLBACK_MODEL)
    last_error = None
    for model in models:
        delays = (0,) + RETRY_DELAYS
        for attempt, delay in enumerate(delays):
            if delay:
                time.sleep(delay)
            try:
                return summarizer.summarize(client, model, from_address, inputs, recent)
            except Exception as e:
                last_error = e
                print(f"WARN: Gemini {model} attempt {attempt + 1} failed: {str(e)[:160]}")
                if not is_transient(e):
                    break
    raise last_error


def prepare_alert(service, msg_id):
    stored_text = state.get_alert_text(msg_id)
    if stored_text:
        return "alert", {"important": True}, stored_text

    msg = service.users().messages().get(userId="me", id=msg_id, format="full").execute()
    headers = msg["payload"]["headers"]
    from_address = next((h["value"] for h in headers if h["name"] == "From"), "")
    subject = next((h["value"] for h in headers if h["name"] == "Subject"), "")

    plain_body, html_body = get_email_bodies(msg["payload"])
    body = plain_body if plain_body.strip() else doc_reader.html_to_text(html_body)
    clean_body = doc_reader.strip_boilerplate(body) or body
    attachments = get_attachments(service, msg_id, msg["payload"])

    subject_key = dedupe.normalize_subject(subject)
    hashes = dedupe.attachment_hashes(attachments)
    digest = dedupe.body_hash(body)
    base_fields = {
        "from": from_address,
        "subject": subject,
        "subject_key": subject_key,
        "attach_hashes": hashes,
        "body_hash": digest,
    }

    duplicate = dedupe.find_exact_duplicate(
        state.find_alerts("subject_key", subject_key), subject_key, hashes, digest
    )
    if duplicate:
        print(f"DEBUG: exact duplicate of {duplicate['id']}, subject={subject}")
        fields = {**base_fields, "important": True, "reason": "exact_duplicate", "duplicate_of": duplicate["id"]}
        return "suppressed", fields, ""

    documents = []
    for filename, raw_bytes in attachments:
        doc = doc_reader.read_attachment(filename, raw_bytes, ocr_with_gemini)
        if doc:
            documents.append(doc)

    check_result = matcher.check(
        IDENTITY, subject, body, documents, f"{plain_body}\n{html_body}"
    )
    selected = link_tools.select_links(link_tools.extract_links(html_body, plain_body))
    has_apply_link = any(link.category == "apply" for link in selected)
    mentions_apply = link_tools.mentions_apply(body)

    now = state.now()
    inputs = summarizer.build_inputs(
        subject, clean_body, build_attachment_text(documents, check_result), selected
    )
    result = None
    dropped = []
    try:
        result = summarize_with_retry(from_address, inputs, state.recent_from(from_address))
        result, dropped = grounding.clean(result, summarizer.source_text(inputs, from_address), now)
    except Exception as e:
        result = None
        print(f"ERROR: Gemini summary failed for {msg_id}: {e}")

    email_type = result.email_type if result else ""
    shown_status = matcher.display_status(check_result["status"], email_type, subject, body)
    missing_link = not has_apply_link and mentions_apply and (email_type in APPLY_EMAIL_TYPES)

    fields = {
        **base_fields,
        "list_status": check_result["status"],
        "email_type": email_type,
        "company": result.company if result else "",
        "company_key": dedupe.company_key(result.company) if result else "",
        "link_count": len(selected),
        "fallback": result is None,
        "eligibility": "unknown",
    }

    if result is None:
        important = shown_status == "FOUND" or summarizer.looks_placement_related(
            from_address, subject, body
        )
        decision = dedupe.Decision("send", "new")
    else:
        important = result.important or shown_status in ("FOUND", "NEAR_MATCH")
        fields["eligibility"] = eligibility.resolve(
            PROFILE, result.eligible_branches, result.eligible_programs
        )
        if (
            important
            and fields["eligibility"] == "no"
            and shown_status not in ("FOUND", "NEAR_MATCH", "NAME_ONLY")
        ):
            important = False
            fields["reason"] = "not_eligible"
        current = build_decision_input(result, now)
        candidates = state.find_alerts("company_key", current["company_key"])
        decision = dedupe.decide(candidates, current, now, shown_status)
        fields.update(
            {
                "deadline_sig": current["deadline_sig"],
                "when_sig": current["when_sig"],
                "where": current["where"],
                "deadline_iso": result.deadline_iso,
            }
        )
    fields["important"] = important
    fields["shown_status"] = shown_status
    fields["decision_kind"] = decision.kind

    print(
        f"DEBUG: from={from_address}, subject={subject}, list_status={check_result['status']}, "
        f"shown_status={shown_status}, email_type={email_type}, sources={describe_sources(check_result)}, "
        f"links={[(l.category, l.url) for l in selected]}, issues={check_result['issues']}, "
        f"gemini_ok={result is not None}, dropped={dropped}, eligibility={fields['eligibility']}, "
        f"decision={decision.action}/{decision.kind}"
    )

    if not important:
        return "skipped", fields, ""

    if decision.action == "suppress":
        fields.update({"reason": decision.kind, "duplicate_of": decision.duplicate_of})
        return "suppressed", fields, ""

    if result is None:
        text = message.build_fallback(
            from_address, subject, shown_status, check_result, selected, missing_link
        )
        fields["fallback"] = True
        return "alert", fields, text

    urgent = grounding.within_window(
        grounding.parse_iso(result.deadline_iso), now
    ) or grounding.within_window(grounding.parse_iso(result.event_iso), now)
    urgent = urgent and shown_status != "NOT_FOUND"

    text = None
    try:
        composed = composer.compose(
            client,
            GEMINI_MODEL,
            composer.build_facts(result, decision.kind, shown_status, selected),
            from_address,
            inputs,
        )
        text, problems = composer.assemble(
            composed,
            summarizer.source_text(inputs, from_address),
            shown_status,
            message.list_line(shown_status, check_result),
            selected,
            {item.id: item.note for item in result.link_notes},
            message.DEFAULT_LABELS,
            message.MISSING_LINK_LINE if missing_link else "",
            subject,
            message.choose_emoji(shown_status, decision.kind, urgent, result.is_reminder),
            decision.kind == "update",
            result.instructions if shown_status != "NOT_FOUND" else "",
        )
        fields["compose_problems"] = problems
    except Exception as e:
        print(f"ERROR: Gemini compose failed for {msg_id}: {e}")
    if text is None:
        text = message.build_alert(
            result, shown_status, check_result, selected, missing_link, subject, decision.kind, urgent
        )
        fields["compose_fallback"] = True
    return "alert", fields, text


SPAM_NOTICE = (
    "\u26a0\ufe0f The alert above came from your Spam folder. Open that mail in Gmail "
    "and choose Not spam so future mails from this sender reach your Inbox."
)


def list_spam_ids(service):
    response = service.users().messages().list(
        userId="me",
        labelIds=["SPAM"],
        includeSpamTrash=True,
        q="newer_than:1d",
        maxResults=25,
    ).execute()
    return [m["id"] for m in response.get("messages", [])]


def process_spam(service):
    alerted = 0
    for msg_id in list_spam_ids(service):
        if not state.claim_message(msg_id):
            continue
        try:
            meta = service.users().messages().get(
                userId="me", id=msg_id, format="metadata", metadataHeaders=["From", "Subject"]
            ).execute()
            headers = meta.get("payload", {}).get("headers", [])
            from_address = next((h["value"] for h in headers if h["name"] == "From"), "")
            subject = next((h["value"] for h in headers if h["name"] == "Subject"), "")
            if not spam_filter.is_candidate(from_address, subject, meta.get("snippet", "")):
                state.finish_message(msg_id, "spam_skipped", {"spam": True})
                continue
            status, fields, text = prepare_alert(service, msg_id)
            fields["spam"] = True
            if status == "alert":
                state.save_alert(msg_id, text, fields)
                delivery.deliver(msg_id, text)
                voice.send_voice_notes(msg_id, text, fields)
                state.finish_message(msg_id, "sent", fields)
                telegram_io.notify_owner(SPAM_NOTICE)
                alerted += 1
            else:
                state.finish_message(msg_id, status, fields)
        except Exception as e:
            print(f"ERROR: spam message {msg_id} failed: {e}")
            state.finish_message(msg_id, "error", {"error": str(e)[:500], "spam": True})
    return alerted


def telegram_webhook(request):
    if not unseen.verify_secret(request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")):
        return "Forbidden", 403
    update = request.get_json(silent=True) or {}
    message = update.get("message") or {}
    chat_id = str(message.get("chat", {}).get("id", ""))
    if not message:
        return "OK", 200
    try:
        registered = language.is_registered(chat_id)
    except Exception as e:
        print(f"ERROR: could not check chat {chat_id}: {e}")
        return "OK", 200
    if not registered:
        return "OK", 200
    owner = unseen.is_owner(message)
    command = unseen.command_of(message.get("text", ""))
    if command == "/unseen":
        if not owner:
            telegram_io.send(chat_id, "This command is only available to the owner.")
            return "OK", 200
        try:
            unseen.respond_unseen(get_gmail_service(), telegram_io.OWNER_CHAT_ID)
        except Exception as e:
            print(f"ERROR: /unseen failed: {e}")
            telegram_io.notify_owner("Sorry, I could not check Gmail right now. Please try /unseen again in a minute.")
    elif command in ("/start", "/help"):
        telegram_io.send(chat_id, f"{unseen.HELP_TEXT}\n{language.HELP_LINE}" if owner else language.RECIPIENT_HELP)
    else:
        try:
            language.handle_command(chat_id, command)
        except Exception as e:
            print(f"ERROR: language command failed: {e}")
            telegram_io.send(chat_id, "Sorry, something went wrong. Please try again in a minute.")
    return "OK", 200


def renew_watch():
    topic = os.environ["PUBSUB_TOPIC"]
    service = get_gmail_service()
    body = {"labelIds": ["INBOX", "SPAM"], "labelFilterBehavior": "INCLUDE", "topicName": topic}
    response = service.users().watch(userId="me", body=body).execute()
    return json.dumps(response), 200


def gmail_push_handler(request):
    envelope = request.get_json(silent=True)
    if envelope and envelope.get("action") == "renew_watch":
        return renew_watch()
    if envelope and envelope.get("action") == "remind_unseen":
        return str(unseen.remind(get_gmail_service())), 200
    if not envelope or "message" not in envelope:
        return "Bad request", 400

    new_history_id = None
    data_b64 = envelope["message"].get("data", "")
    if data_b64:
        notification = json.loads(base64.b64decode(data_b64).decode("utf-8"))
        new_history_id = notification.get("historyId")

    service = get_gmail_service()
    message_ids = resolve_message_ids(service, new_history_id)

    sent = 0
    suppressed = 0
    had_error = False
    for msg_id in message_ids:
        if not state.claim_message(msg_id):
            continue
        try:
            status, fields, text = prepare_alert(service, msg_id)
            if status == "alert":
                state.save_alert(msg_id, text, fields)
                delivery.deliver(msg_id, text)
                voice.send_voice_notes(msg_id, text, fields)
                state.finish_message(msg_id, "sent", fields)
                sent += 1
            else:
                state.finish_message(msg_id, status, fields)
                suppressed += status == "suppressed"
        except Exception as e:
            print(f"ERROR: message {msg_id} failed: {e}")
            state.finish_message(msg_id, "error", {"error": str(e)[:500]})
            had_error = True

    try:
        process_spam(service)
    except Exception as e:
        print(f"ERROR: spam sweep failed: {e}")

    if had_error:
        return "Retry", 500

    if new_history_id:
        state.advance_history_id(new_history_id)
    return f"Processed {len(message_ids)} messages, sent {sent} alerts, suppressed {suppressed}", 200