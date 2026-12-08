import base64
import hashlib
import io
import os
import re
import time
import wave

import requests

import delivery
import language
import state
import telegram_io


def split_env(name, default):
    raw = os.environ.get(name, default)
    return [item.strip() for item in raw.split(",") if item.strip()]


ENABLED = os.environ.get("VOICE_ENABLED", "true").strip().lower() not in ("false", "0", "no", "off")
EMAIL_TYPES = split_env("VOICE_EMAIL_TYPES", "shortlist_result,interview_schedule,test_schedule,offer")
LIST_STATUSES = [item.upper() for item in split_env("VOICE_LIST_STATUSES", "FOUND")]
TTS_MODEL = os.environ.get("TTS_MODEL", "gemini-3.8-flash-lite-tts")
TTS_FALLBACK_MODEL = os.environ.get("TTS_FALLBACK_MODEL", "gemini-3.1-flash-tts-preview")
TTS_VOICE = os.environ.get("TTS_VOICE", "Sulafat")
TTS_STYLE = os.environ.get("TTS_STYLE", "warm, calm and clear, at a relaxed pace")
TTS_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
TTS_TIMEOUT = 90
RETRY_DELAYS = (2, 5)
MP3_KBPS = 64
MAX_ALERT_CHARS = 2500
MAX_SCRIPT_CHARS = 700
MAX_WORDS = 70
MIN_SCRIPT_RATIO = 0.3
CACHE_LIMIT = 100
STUDENT_NAME = (os.environ.get("VOICE_STUDENT_NAME") or " ".join(os.environ.get("USER_NAME", "").split()[:1])).title()

EVENT_HINTS = {
    "shortlist_result": "the student is on the shortlist for the next round, such as an online test or an interview",
    "test_schedule": "the student has a test or assessment scheduled",
    "interview_schedule": "the student has an interview scheduled",
    "offer": "the student has been selected for the role",
}
SCRIPT_PROMPT = (
    "You write a short spoken message for a Telegram voice note. A college placement alert was already "
    "sent as text, and the voice note repeats the key point for a family member who finds reading difficult.\n\n"
    "Language: {label}. Use simple, warm, everyday spoken {label}.\n"
    "Listener: {audience}\n"
    "What happened: {event}\n\n"
    "Rules:\n"
    "- At most {max_words} words, in 2 to 4 short sentences.\n"
    "- Say the company name and what happened, then the date, time or place and what to do next, "
    "but only if the alert states them.\n"
    "- Never invent facts. Use only what the alert says.\n"
    "- Do not read out links, email addresses, ID numbers or emojis. If there are links or more details, "
    "say that they are in the text message above.\n"
    "- Keep company names in English letters.\n"
    "- Plain text only, with no markup, no quotation marks and no notes. Return only the spoken message.\n\n"
    "Alert text:\n{alert}"
)

_script_cache = {}


class TtsError(Exception):
    def __init__(self, status, detail):
        super().__init__(f"{status} {detail}")
        self.status = status


def is_high_priority(fields):
    if not ENABLED or fields.get("fallback"):
        return False
    return (
        fields.get("email_type") in EMAIL_TYPES
        and str(fields.get("shown_status", "")).upper() in LIST_STATUSES
        and fields.get("decision_kind", "new") == "new"
    )


def plain_alert(text):
    plain = language.URL_PATTERN.sub("", telegram_io.strip_tags(text))
    plain = re.sub(r"[ \t]+", " ", plain)
    plain = re.sub(r"\n{3,}", "\n\n", plain).strip()
    return plain[:MAX_ALERT_CHARS]


def audience_text(owner):
    name = STUDENT_NAME or "the student"
    if owner:
        return f"speak directly to {name}, using 'you'."
    return f"speak to {name}'s family about {name}, using the name {name} instead of 'you'."


def valid_script(script, lang):
    if not script or len(script) > MAX_SCRIPT_CHARS:
        return False
    if re.search(r"https?://|<[a-zA-Z/]|\S+@\S+\.\S+", script):
        return False
    if lang != language.DEFAULT_LANGUAGE and language.script_ratio(script, lang) < MIN_SCRIPT_RATIO:
        return False
    return True


def make_script(text, fields, lang, owner):
    alert = plain_alert(text)
    key = (lang, owner, hashlib.sha1(alert.encode("utf-8")).hexdigest())
    if key in _script_cache:
        return _script_cache[key]
    prompt = SCRIPT_PROMPT.format(
        label=language.LANGUAGES[lang]["label"],
        audience=audience_text(owner),
        event=EVENT_HINTS.get(fields.get("email_type"), "an important placement update"),
        max_words=MAX_WORDS,
        alert=alert,
    )
    models = [language.TRANSLATE_MODEL]
    if language.FALLBACK_MODEL and language.FALLBACK_MODEL != language.TRANSLATE_MODEL:
        models.append(language.FALLBACK_MODEL)
    for model in models:
        for attempt, delay in enumerate((0,) + RETRY_DELAYS):
            if delay:
                time.sleep(delay)
            try:
                response = language.get_client().models.generate_content(
                    model=model,
                    contents=prompt,
                    config=language.types.GenerateContentConfig(temperature=0.3),
                )
                script = language.unfence(response.text or "").strip()
            except Exception as e:
                print(f"WARN: voice script by {model} attempt {attempt + 1} failed: {str(e)[:160]}")
                if language.is_transient(e):
                    continue
                break
            if valid_script(script, lang):
                if len(_script_cache) >= CACHE_LIMIT:
                    _script_cache.clear()
                _script_cache[key] = script
                return script
            print(f"WARN: voice script by {model} for {lang} failed validation")
            break
    return None


def audio_from_response(data):
    blocks = []
    for step in data.get("steps", []):
        if step.get("type") != "model_output":
            continue
        for block in step.get("content", []):
            if block.get("type") == "audio" and block.get("data"):
                blocks.append(block["data"])
    if not blocks:
        raise TtsError(200, "no audio in the response")
    return base64.b64decode(blocks[-1])


def request_audio(model, script, with_style):
    item = {"type": "text", "text": script}
    if with_style and TTS_STYLE:
        item["annotations"] = [{"type": "speech_metadata", "style": TTS_STYLE}]
    body = {
        "model": model,
        "input": [{"type": "user_input", "content": [item]}],
        "response_format": {"type": "audio", "mime_type": "audio/l16", "sample_rate": 24000},
        "generation_config": {"speech_config": [{"voice": TTS_VOICE}]},
    }
    response = requests.post(
        TTS_URL,
        headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"], "Content-Type": "application/json"},
        json=body,
        timeout=TTS_TIMEOUT,
    )
    if response.status_code != 200:
        raise TtsError(response.status_code, response.text[:300])
    return audio_from_response(response.json())


def tts_transient(error):
    return getattr(error, "status", None) in (429, 500, 502, 503, 504) or language.is_transient(error)


def synthesize(script):
    models = [TTS_MODEL]
    if TTS_FALLBACK_MODEL and TTS_FALLBACK_MODEL != TTS_MODEL:
        models.append(TTS_FALLBACK_MODEL)
    last_error = None
    for model in models:
        with_style = True
        for attempt, delay in enumerate((0,) + RETRY_DELAYS):
            if delay:
                time.sleep(delay)
            try:
                return request_audio(model, script, with_style)
            except (TtsError, requests.RequestException) as e:
                last_error = e
                print(f"WARN: voice model {model} attempt {attempt + 1} failed: {str(e)[:200]}")
                if getattr(e, "status", None) == 400 and with_style:
                    with_style = False
                    continue
                if not tts_transient(e):
                    break
    raise last_error


def pcm_from_audio(raw):
    if raw[:4] == b"RIFF":
        with wave.open(io.BytesIO(raw)) as reader:
            if reader.getsampwidth() != 2:
                raise ValueError("unsupported sample width")
            return reader.readframes(reader.getnframes()), reader.getframerate(), reader.getnchannels()
    return raw, 24000, 1


def to_mp3(pcm, rate, channels):
    import lameenc

    encoder = lameenc.Encoder()
    encoder.set_bit_rate(MP3_KBPS)
    encoder.set_in_sample_rate(rate)
    encoder.set_channels(channels)
    encoder.set_quality(2)
    return bytes(encoder.encode(pcm) + encoder.flush())


def build_audio(text, fields, lang, owner):
    script = make_script(text, fields, lang, owner)
    if script is None:
        print(f"WARN: no {lang} voice script, skipping the voice note")
        return None
    try:
        pcm, rate, channels = pcm_from_audio(synthesize(script))
        seconds = max(1, int(round(len(pcm) / (rate * 2 * channels))))
        return to_mp3(pcm, rate, channels), seconds
    except Exception as e:
        print(f"WARN: could not make a {lang} voice note: {str(e)[:200]}")
        return None


def post_file(method, field, chat_id, audio, extra):
    url = f"https://api.telegram.org/bot{telegram_io.BOT_TOKEN}/{method}"
    return requests.post(
        url,
        data={"chat_id": chat_id, **extra},
        files={field: ("alert.mp3", audio, "audio/mpeg")},
        timeout=30,
    )


def send_audio_message(chat_id, mp3, seconds):
    attempts = (("sendVoice", "voice", {"duration": seconds}), ("sendAudio", "audio", {"duration": seconds, "title": "Alert"}))
    last = telegram_io.SendResult(False, False, "not sent")
    for method, field, extra in attempts:
        try:
            response = post_file(method, field, chat_id, mp3, extra)
        except requests.RequestException as e:
            last = telegram_io.SendResult(False, False, str(e))
            continue
        if response.status_code == 200:
            return telegram_io.SendResult(True)
        description = telegram_io.describe(response)
        permanent = response.status_code == 403 or any(
            marker in description.lower() for marker in telegram_io.PERMANENT_MARKERS
        )
        last = telegram_io.SendResult(False, permanent, f"{response.status_code} {description}")
        print(f"WARN: Telegram {method} failed for chat {chat_id}: {last.error}")
        if permanent:
            break
    return last


def delivered_voice(msg_id):
    snapshot = state.emails.document(msg_id).get()
    return set((snapshot.to_dict() or {}).get("voice_delivered", [])) if snapshot.exists else set()


def mark_voice(msg_id, done, chat_id):
    done.add(chat_id)
    state.emails.document(msg_id).set({"voice_delivered": sorted(done)}, merge=True)


def send_voice_notes(msg_id, text, fields):
    try:
        if not is_high_priority(fields):
            return
        done = delivered_voice(msg_id)
        texted = set(state.get_delivered(msg_id))
        built = {}
        for recipient in delivery.load_recipients():
            chat_id = recipient.chat_id
            if chat_id in done or chat_id not in texted or not language.voice_enabled(chat_id):
                continue
            lang = language.get_language(chat_id)
            key = (lang, recipient.owner)
            if key not in built:
                built[key] = build_audio(text, fields, lang, recipient.owner)
            if built[key] is None:
                continue
            mp3, seconds = built[key]
            result = send_audio_message(chat_id, mp3, seconds)
            if result.ok:
                mark_voice(msg_id, done, chat_id)
                print(f"INFO: {lang} voice note sent to {chat_id} for {msg_id}")
            time.sleep(0.05)
    except Exception as e:
        print(f"WARN: voice notes failed for {msg_id}: {str(e)[:200]}")
