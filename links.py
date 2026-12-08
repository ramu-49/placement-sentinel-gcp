import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import parse_qs, unquote, urlparse

MAX_LINKS = 3
CONTEXT_BEFORE = 150
CONTEXT_AFTER = 100
NEAR_BEFORE = 35
NEAR_AFTER = 25

URL_PATTERN = re.compile(r"https?://[^\s\"'<>\[\]{}()]+", re.I)
TRAILING_PUNCTUATION = ".,;:!?)]}>\"'"

FORM_HOSTS = (
    "forms.gle",
    "docs.google.com/forms",
    "forms.office.com",
    "forms.microsoft.com",
    "typeform.com",
    "airtable.com",
    "surveymonkey.com",
    "jotform.com",
    "tally.so",
    "zfrmz.in",
    "forms.zohopublic.com",
)
MEETING_HOSTS = ("meet.google.com", "zoom.us", "teams.microsoft.com", "teams.live.com", "webex.com")
FILE_HOSTS = (
    "docs.google.com/spreadsheets",
    "docs.google.com/document",
    "docs.google.com/presentation",
    "drive.google.com",
    "onedrive.live.com",
    "1drv.ms",
    "sharepoint.com",
    "dropbox.com",
)
NOISE_HOSTS = (
    "facebook.com",
    "instagram.com",
    "twitter.com",
    "x.com",
    "youtube.com",
    "youtu.be",
    "groups.google.com",
)
NOISE_WORDS = re.compile(r"unsubscribe|opt-?out|manage.?preferences|view.?in.?browser|mailto:|tel:", re.I)
IMAGE_EXTENSION = re.compile(r"\.(png|jpe?g|gif|svg|ico|webp)(\?|$)", re.I)

APPLY_STRONG = re.compile(r"\b(apply|application|register|registration|enrol|enroll|sign.?up)\b", re.I)
APPLY_WEAK = re.compile(r"\b(apply|register|registration|fill|form|enrol|enroll)\b", re.I)
GENERIC_TEXT = re.compile(r"\b(here|link|this|below|click|tap|now|more)\b", re.I)
JD_WORDS = re.compile(r"\bJD\b|job.?description", re.I)
LIST_WORDS = re.compile(r"list|shortlist|selected|result", re.I)
APPLY_CUE = re.compile(
    r"(fill|submit|complete)\b.{0,60}\b(form|details)"
    r"|\bregister\b.{0,40}\b(here|below|link|portal|using|through)"
    r"|\bapply\b.{0,40}\b(here|below|link|portal|through|using)"
    r"|registration (link|form)|google form",
    re.I | re.S,
)

BLOCK_TAGS = {"p", "div", "li", "tr", "br", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol"}
CATEGORY_ORDER = {"apply": 0, "meeting": 1, "jd": 2, "list": 3}


@dataclass
class Link:
    url: str
    text: str
    context: str
    category: str


class _AnchorParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.buffer = ""
        self.anchors = []
        self.skip = 0
        self.href = None
        self.start = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag == "a":
            self.href = dict(attrs).get("href")
            self.start = len(self.buffer)
        elif tag == "img":
            alt = dict(attrs).get("alt")
            if alt and not self.skip:
                self.buffer += f" {alt} "
        elif tag in BLOCK_TAGS:
            self.buffer += " "

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif tag == "a" and self.href:
            self.anchors.append((self.href, self.start, len(self.buffer)))
            self.href = None

    def handle_data(self, data):
        if not self.skip:
            self.buffer += data


def collapse(text):
    return " ".join((text or "").split())


def unwrap(url, depth=0):
    if depth > 3:
        return url
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    query = parse_qs(parsed.query)
    if host.endswith("google.com") and parsed.path == "/url":
        for key in ("q", "url"):
            if key in query:
                return unwrap(query[key][0], depth + 1)
    if host.endswith("safelinks.protection.outlook.com") and "url" in query:
        return unwrap(query["url"][0], depth + 1)
    if host.endswith("urldefense.com"):
        match = re.search(r"/v\d/__(.+?)__;", url)
        if match:
            return unwrap(unquote(match.group(1)), depth + 1)
    return url


def clean_url(raw):
    url = (raw or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        return ""
    url = unwrap(url.rstrip(TRAILING_PUNCTUATION))
    return url.rstrip(TRAILING_PUNCTUATION)


def is_noise(url):
    lower = url.lower()
    host_path = re.sub(r"^https?://(www\.)?", "", lower)
    if any(host_path.startswith(h) or host_path.startswith("www." + h) for h in NOISE_HOSTS):
        return True
    return bool(NOISE_WORDS.search(lower) or IMAGE_EXTENSION.search(lower))


def host_path(url):
    return re.sub(r"^https?://(www\.)?", "", url.lower())


def matches_host(url, hosts):
    target = host_path(url)
    return any(target.startswith(h) for h in hosts)


def is_generic(text):
    return not text or (len(text.split()) <= 4 and bool(GENERIC_TEXT.search(text)))


def categorize(url, text, near):
    generic = is_generic(text)
    if matches_host(url, FORM_HOSTS):
        return "apply"
    if matches_host(url, MEETING_HOSTS):
        return "meeting"
    if JD_WORDS.search(f"{text} {url}") or (generic and matches_host(url, FILE_HOSTS) and JD_WORDS.search(near)):
        return "jd"
    if matches_host(url, FILE_HOSTS) and LIST_WORDS.search(text):
        return "list"
    if APPLY_STRONG.search(text) or APPLY_STRONG.search(urlparse(url).path):
        return "apply"
    if matches_host(url, FILE_HOSTS):
        return "list"
    if generic and APPLY_WEAK.search(near) and not matches_host(url, FILE_HOSTS):
        return "apply"
    return "other"


def extract_links(html_body, plain_body):
    found = {}

    def add(raw, text, source, start, end):
        url = clean_url(raw)
        if not url or is_noise(url):
            return
        key = url.rstrip("/")
        text = collapse(text)
        context = collapse(source[max(0, start - CONTEXT_BEFORE):end + CONTEXT_AFTER])
        near = collapse(
            source[max(0, start - NEAR_BEFORE):start] + " " + text + " " + source[end:end + NEAR_AFTER]
        )
        existing = found.get(key)
        if existing and (existing.text or not text):
            return
        found[key] = Link(url, text, context, categorize(url, text, near))

    parser = _AnchorParser()
    parser.feed(html_body or "")
    parser.close()
    buffer = parser.buffer
    for href, start, end in parser.anchors:
        add(href, buffer[start:end], buffer, start, end)
    for source in (buffer, plain_body or ""):
        for match in URL_PATTERN.finditer(source):
            add(match.group(0), "", source, match.start(), match.end())
    return list(found.values())


def select_links(links):
    useful = [link for link in links if link.category in CATEGORY_ORDER]
    useful.sort(key=lambda link: CATEGORY_ORDER[link.category])
    return useful[:MAX_LINKS]


def mentions_apply(text):
    return bool(APPLY_CUE.search(text or ""))