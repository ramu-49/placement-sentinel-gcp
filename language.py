import hashlib
import os
import re
import time
from collections import Counter

from google import genai
from google.genai import types

import state
import telegram_io

DEFAULT_LANGUAGE = "english"
LANGUAGES = {
    "english": {"label": "English", "native": "English", "range": None},
    "hindi": {"label": "Hindi", "native": "हिन्दी", "range": (0x0900, 0x097F)},
    "telugu": {"label": "Telugu", "native": "తెలుగు", "range": (0x0C00, 0x0C7F)},
    "malayalam": {"label": "Malayalam", "native": "മലയാളം", "range": (0x0D00, 0x0D7F)},
    "tamil": {"label": "Tamil", "native": "தமிழ்", "range": (0x0B80, 0x0BFF)},
}
CONFIRMATIONS = {
    "english": "Language set to English. Alerts will arrive in English.",
    "hindi": "भाषा हिंदी में बदल दी गई है। अब से अलर्ट हिंदी में आएंगे।",
    "telugu": "భాష తెలుగుకు మార్చబడింది. ఇకపై హెచ్చరికలు తెలుగులో వస్తాయి.",
    "malayalam": "ഭാഷ മലയാളത്തിലേക്ക് മാറ്റി. ഇനി മുതൽ അലർട്ടുകൾ മലയാളത്തിൽ വരും.",
    "tamil": "மொழி தமிழுக்கு மாற்றப்பட்டது. இனி அலர்ட்டுகள் தமிழில் வரும்.",
}
CHANGE_COMMANDS = {"/change-language", "/change_language", "/changelanguage", "/language"}
VOICE_CONFIRMATIONS = {
    "/voice_on": "Voice notes are on. You will get a voice note after important alerts, such as a shortlist or an offer.",
    "/voice_off": "Voice notes are off. You will still get every text alert.",
}
HELP_LINE = (
    "/change_language - choose the language of your alerts\n"
    "/voice_on and /voice_off - voice notes for important alerts"
)
RECIPIENT_HELP = "Commands:\n" + HELP_LINE
TRANSLATE_MODEL = os.environ.get("TRANSLATE_MODEL", "gemini-3.5-flash-lite")
FALLBACK_MODEL = os.environ.get("GEMINI_FALLBACK_MODEL", "gemini-3.1-flash-lite")
RETRY_DELAYS = (2, 5)
MAX_MESSAGE_CHARS = 4000
MIN_SCRIPT_RATIO = 0.2
CACHE_LIMIT = 200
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
URL_PATTERN = re.compile(r"https?://[^\s<>\"']+")
TAG_PATTERN = re.compile(r"</?[a-zA-Z][^>]*>")
TAG_NAME_PATTERN = re.compile(r"<(/?)([a-zA-Z]+)")
FENCE_PATTERN = re.compile(r"^```[a-zA-Z]*\n(.*)\n```$", re.S)
PROMPT = (
    "Translate the Telegram message below into {label}.\n\n"
    "Rules:\n"
    "- The message uses Telegram HTML. Keep every HTML tag exactly as it is, in the same order, "
    "and translate only the text between tags.\n"
    "- Do not change URLs, email addresses, numbers, times, currency amounts, emojis, or line breaks.\n"
    "- Keep company names, job role titles, and product names in their original English form.\n"
    "- Month and weekday names may be written in {label}.\n"
    "- Do not add notes or explanations, and do not use code fences. Return only the translated message.\n\n"
    "Message:\n{text}"
)

prefs = state.db.collection("language_prefs")
_client = None
_cache = {}


def get_client():
    global _client
    if _client is None:
        _client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    return _client


def is_registered(chat_id):
    chat_id = str(chat_id).strip()
    if not chat_id:
        return False
    if chat_id == telegram_io.OWNER_CHAT_ID:
        return True
    snapshot = state.recipients.document(chat_id).get()
    return snapshot.exists and (snapshot.to_dict() or {}).get("active", True) is not False


def get_language(chat_id):
    try:
        snapshot = prefs.document(str(chat_id)).get()
    except Exception as e:
        print(f"WARN: could not read language for {chat_id}: {e}")
        return DEFAULT_LANGUAGE
    value = (snapshot.to_dict() or {}).get("language") if snapshot.exists else None
    return value if value in LANGUAGES else DEFAULT_LANGUAGE


def set_language(chat_id, language):
    prefs.document(str(chat_id)).set({"language": language, "updated_at": state.now()}, merge=True)


def voice_enabled(chat_id):
    try:
        snapshot = prefs.document(str(chat_id)).get()
    except Exception as e:
        print(f"WARN: could not read the voice setting for {chat_id}: {e}")
        return True
    data = (snapshot.to_dict() or {}) if snapshot.exists else {}
    return data.get("voice", True) is not False


def set_voice(chat_id, enabled):
    prefs.document(str(chat_id)).set({"voice": bool(enabled), "updated_at": state.now()}, merge=True)


def menu_text(current):
    lines = ["\U0001F310 <b>Choose a language</b>", ""]
    for key, info in LANGUAGES.items():
        name = info["label"] if key == DEFAULT_LANGUAGE else f"{info['native']} ({info['label']})"
        mark = " \u2705" if key == current else ""
        lines.append(f"/{key} - {name}{mark}")
    lines += [
        "",
        "Tap a language to switch. Your alerts will arrive in the language you choose.",
        "Voice notes for important alerts: /voice_on or /voice_off",
    ]
    return "\n".join(lines)


def handle_command(chat_id, command):
    if command in VOICE_CONFIRMATIONS:
        set_voice(chat_id, command == "/voice_on")
        telegram_io.send(chat_id, VOICE_CONFIRMATIONS[command])
        return True
    if command in CHANGE_COMMANDS:
        telegram_io.send(chat_id, menu_text(get_language(chat_id)))
        return True
    name = command[1:] if command.startswith("/") else ""
    if name in LANGUAGES:
        set_language(chat_id, name)
        telegram_io.send(chat_id, CONFIRMATIONS[name])
        return True
    return False


def is_transient(error):
    text = str(error).lower()
    return any(marker in text for marker in TRANSIENT_MARKERS)


def clean_url(url):
    return url.rstrip(".,;:!?)\u0964")


def urls_of(text):
    return {clean_url(url) for url in URL_PATTERN.findall(text)}


def tag_counts(text):
    return Counter((m.group(1), m.group(2).lower()) for m in TAG_NAME_PATTERN.finditer(text))


def script_ratio(text, language):
    low, high = LANGUAGES[language]["range"]
    plain = URL_PATTERN.sub(" ", TAG_PATTERN.sub(" ", text))
    letters = [c for c in plain if c.isalpha()]
    if not letters:
        return 0.0
    return sum(1 for c in letters if low <= ord(c) <= high) / len(letters)


def reject_reason(original, candidate, language):
    if not candidate:
        return "empty reply"
    if len(candidate) > MAX_MESSAGE_CHARS:
        return f"too long ({len(candidate)} characters)"
    if not urls_of(original) <= urls_of(candidate):
        return "a link was changed or missing"
    if tag_counts(original) != tag_counts(candidate):
        return "formatting tags changed"
    ratio = script_ratio(candidate, language)
    if ratio < MIN_SCRIPT_RATIO:
        return f"too little {language} text (ratio {ratio:.2f})"
    return None


def acceptable(original, candidate, language):
    return reject_reason(original, candidate, language) is None


def unfence(text):
    match = FENCE_PATTERN.match(text.strip())
    return match.group(1).strip() if match else text.strip()


def translate(text, language):
    key = (language, hashlib.sha1(text.encode("utf-8")).hexdigest())
    if key in _cache:
        return _cache[key]
    prompt = PROMPT.format(label=LANGUAGES[language]["label"], text=text)
    models = [TRANSLATE_MODEL]
    if FALLBACK_MODEL and FALLBACK_MODEL != TRANSLATE_MODEL:
        models.append(FALLBACK_MODEL)
    for model in models:
        for attempt, delay in enumerate((0,) + RETRY_DELAYS):
            if delay:
                time.sleep(delay)
            try:
                response = get_client().models.generate_content(
                    model=model,
                    contents=prompt,
                    config=types.GenerateContentConfig(temperature=0.1),
                )
                candidate = unfence(response.text or "")
            except Exception as e:
                print(f"WARN: translation by {model} attempt {attempt + 1} failed: {str(e)[:160]}")
                if is_transient(e):
                    continue
                break
            reason = reject_reason(text, candidate, language)
            if reason is None:
                if len(_cache) >= CACHE_LIMIT:
                    _cache.clear()
                _cache[key] = candidate
                return candidate
            print(f"WARN: translation by {model} into {language} failed validation: {reason}")
            break
    return None


def localize(chat_id, text):
    language = get_language(chat_id)
    if language == DEFAULT_LANGUAGE:
        return text
    translated = translate(text, language)
    if translated is None:
        print(f"WARN: sending the English alert to {chat_id}, {language} translation unavailable")
        return text
    return translated
