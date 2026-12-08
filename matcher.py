import re
from dataclasses import dataclass

from rapidfuzz import fuzz, process

from doc_reader import Document

FUZZY_TOKEN_MIN = 88
NEAR_ID_MIN = 80
LIST_MIN_ID_TOKENS = 3
LIST_MIN_ROWS = 6
HEADER_SCAN_LINES = 15
MAX_EVIDENCE = 3
SNIPPET_CHARS = 200

ID_HEADER = re.compile(
    r"\b(neo\s*-?\s*id|reg(d|istration)?\.?\s*(no|number|num)\b\.?|roll\s*(no|number)\b|student\s*id)", re.I
)
URL_IN_LINE = re.compile(r"https?://\S+", re.I)
MAX_HEADER_CHARS = 150
LIST_CUE = re.compile(
    r"shortlist|selected|selection|qualif|cleared|result|list of|final list|eligible|round", re.I
)
STRONG_LIST_CUE = re.compile(
    r"shortlist|selection list|selected list|selected (students|candidates)|final list|qualified (students|candidates)",
    re.I,
)
URL = re.compile(r"https?://[^\s\"'<>)\]]+", re.I)
EXTERNAL_HOSTS = (
    "docs.google.com/spreadsheets",
    "docs.google.com/document",
    "drive.google.com",
    "onedrive.live.com",
    "1drv.ms",
    "sharepoint.com",
    "dropbox.com",
)

BODY_LIST_CUE = re.compile(
    r"(attached|enclosed|below|following)\s+(the\s+)?(final\s+)?(shortlist|selection list|list of|selected)"
    r"|(shortlist|selection list)\s+(is\s+|are\s+)?(attached|enclosed|below)"
    r"|find\s+(the\s+)?(below\s+)?(attached\s+)?(shortlist|list)",
    re.I,
)

MEANINGS = {
    "FOUND": "The user IS on the list. Say so plainly.",
    "NEAR_MATCH": (
        "An ID very similar to the user's appears on the list, possibly a typo. "
        "Say so and ask the user to check the file."
    ),
    "NAME_ONLY": (
        "The user's name appears but no ID confirms it is them. "
        "Say the name appears without confirmation and suggest opening the file."
    ),
    "NOT_FOUND": "Every list was fully read and the user is NOT on it. Say so plainly and kindly.",
    "UNVERIFIABLE": (
        "The list could not be checked automatically. Say that plainly and tell the user to open "
        "the attachment or link. Never claim the user is or is not on the list."
    ),
    "NO_LIST": "There is no list of people in this email. Say nothing about list membership.",
}


@dataclass
class Identity:
    name: str
    reg_no: str
    neo_id: str


def alnum(value):
    return re.sub(r"[^A-Za-z0-9]", "", value)


def id_pattern(value):
    body = r"[\s\-_.]*".join(re.escape(c) for c in alnum(value))
    return re.compile(r"(?<![A-Za-z0-9])" + body + r"(?![A-Za-z0-9])", re.I)


def shape_pattern(value):
    body = "".join(r"\d" if c.isdigit() else "[A-Za-z]" for c in alnum(value))
    return re.compile(r"(?<![A-Za-z0-9])" + body + r"(?![A-Za-z0-9])")


def alpha_tokens(text):
    return [t for t in re.split(r"[^A-Za-z]+", text.upper()) if t]


def token_matches(token, line_tokens):
    best = process.extractOne(token, line_tokens, scorer=fuzz.ratio)
    return bool(best) and best[1] >= FUZZY_TOKEN_MIN


def name_match(name_tokens, line_tokens):
    if not line_tokens:
        return None
    long_tokens = [t for t in name_tokens if len(t) >= 3]
    if long_tokens and all(token_matches(t, line_tokens) for t in long_tokens):
        if len(long_tokens) >= 2 or len(name_tokens) == 1:
            return "full"
    if len(name_tokens) >= 2:
        longest = max(name_tokens, key=len)
        others = list(name_tokens)
        others.remove(longest)
        singles = {t for t in line_tokens if len(t) == 1}
        if token_matches(longest, line_tokens) and all(o[0] in singles for o in others):
            return "initial"
    return None


def token_pattern(value):
    size = len(alnum(value))
    return re.compile(
        r"(?<![A-Za-z0-9])(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-Z0-9]{%d}(?![A-Za-z0-9])" % size
    )


def looks_like_list(lines, shape, token):
    reg_ids = set()
    neo_ids = set()
    for line in lines:
        stripped = URL_IN_LINE.sub(" ", line)
        for found in shape.findall(stripped):
            reg_ids.add(found.upper())
        for found in token.findall(stripped):
            neo_ids.add(found)
        if len(reg_ids) >= LIST_MIN_ID_TOKENS or len(neo_ids) >= LIST_MIN_ID_TOKENS:
            return True
    if len(lines) >= LIST_MIN_ROWS:
        for line in lines[:HEADER_SCAN_LINES]:
            if len(line) <= MAX_HEADER_CHARS and ID_HEADER.search(line):
                return True
    return False


DIGIT_LOOKALIKES = {"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1", "S": "5", "B": "8", "Z": "2", "G": "6"}
LETTER_LOOKALIKES = {"0": "O", "1": "I", "5": "S", "8": "B", "2": "Z", "6": "G"}
ANY_TOKEN = re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9]{6,12}(?![A-Za-z0-9])")


def positional_form(candidate, template):
    chars = alnum(candidate).upper()
    reference = alnum(template).upper()
    if len(chars) != len(reference):
        return ""
    out = []
    for char, ref in zip(chars, reference):
        if ref.isdigit():
            out.append(DIGIT_LOOKALIKES.get(char, char))
        else:
            out.append(LETTER_LOOKALIKES.get(char, char))
    return "".join(out)


def near_identifier(line, identifiers):
    for token in ANY_TOKEN.findall(URL_IN_LINE.sub(" ", line)):
        if not (re.search(r"\d", token) and re.search(r"[A-Za-z]", token)):
            continue
        for identifier in identifiers:
            reference = alnum(identifier).upper()
            if token.upper() == reference:
                continue
            form = positional_form(token, identifier)
            if form and (form == reference or fuzz.ratio(form, reference) >= NEAR_ID_MIN):
                return token
    return ""


def scan_document(doc, patterns, identifiers):
    reg_pattern, neo_pattern, shape, name_tokens, reg_norm = patterns
    id_rows = []
    matched_on = set()
    name_rows = []
    near_rows = []
    for line in doc.lines:
        reg_hit = reg_pattern.search(line)
        neo_hit = neo_pattern.search(line)
        if reg_hit or neo_hit:
            if reg_hit:
                matched_on.add("registration number")
            if neo_hit:
                matched_on.add("NEO ID")
            id_rows.append(line)
            continue
        similar = near_identifier(line, identifiers)
        if similar:
            near_rows.append((line, similar))
            continue
        kind = name_match(name_tokens, alpha_tokens(line))
        if not kind:
            continue
        others = [alnum(t).upper() for t in shape.findall(line)]
        if others and not any(fuzz.ratio(t, reg_norm) >= NEAR_ID_MIN for t in others):
            continue
        name_rows.append((line, kind))
    return id_rows, matched_on, name_rows, near_rows


def snippet(line):
    return line if len(line) <= SNIPPET_CHARS else line[:SNIPPET_CHARS] + "..."


def external_list_links(text):
    found = []
    for url in URL.findall(text or ""):
        if any(host in url.lower() for host in EXTERNAL_HOSTS):
            found.append(url)
    return found


def check(identity, subject, body_text, documents, links_text=""):
    patterns = (
        id_pattern(identity.reg_no),
        id_pattern(identity.neo_id),
        shape_pattern(identity.reg_no),
        alpha_tokens(identity.name),
        alnum(identity.reg_no).upper(),
    )
    shape = patterns[2]
    token = token_pattern(identity.neo_id)
    body_doc = Document("email body", "body", [l for l in body_text.splitlines() if l.strip()])
    sources = [body_doc] + list(documents)

    summaries = []
    evidence = []
    matched_on = set()
    name_evidence = []
    near_evidence = []
    issues = []
    identifiers = [identity.neo_id, identity.reg_no]

    for doc in sources:
        id_rows, doc_matched, name_rows, near_rows = scan_document(doc, patterns, identifiers)
        for line, similar in near_rows:
            near_evidence.append(
                {"source": doc.filename, "text": snippet(line), "via_ocr": doc.via_ocr, "similar": similar}
            )
        matched_on |= doc_matched
        for line in id_rows:
            evidence.append({"source": doc.filename, "text": snippet(line), "via_ocr": doc.via_ocr})
        for line, kind in name_rows:
            name_evidence.append(
                {"source": doc.filename, "text": snippet(line), "via_ocr": doc.via_ocr, "match": kind}
            )
        summaries.append(
            {
                "source": doc.filename,
                "kind": doc.kind,
                "rows": len(doc.lines),
                "list_like": looks_like_list(doc.lines, shape, token),
                "complete": doc.complete,
                "via_ocr": doc.via_ocr,
            }
        )
        issues.extend(f"{doc.filename}: {issue}" for issue in doc.issues)

    cue = bool(LIST_CUE.search(subject or "") or LIST_CUE.search(body_text or ""))
    links = external_list_links(f"{body_text} {links_text}") if cue else []
    if links:
        issues.append("the email links to a file or sheet that cannot be read automatically")

    if evidence:
        status = "FOUND"
    elif near_evidence:
        status = "NEAR_MATCH"
        matched_on.add("a very similar ID")
    elif near_evidence:
        status = "NEAR_MATCH"
        matched_on.add("similar ID")
    elif name_evidence:
        status = "NAME_ONLY"
        matched_on.add("name")
    else:
        incomplete = any(not s["complete"] for s in summaries[1:])
        complete_lists = [s for s in summaries if s["list_like"] and s["complete"]]
        if incomplete or links:
            status = "UNVERIFIABLE"
        elif complete_lists:
            status = "NOT_FOUND"
        else:
            status = "NO_LIST"

    shown = {"FOUND": evidence, "NEAR_MATCH": near_evidence}.get(status, name_evidence)
    return {
        "status": status,
        "matched_on": sorted(matched_on),
        "evidence": shown[:MAX_EVIDENCE],
        "sources": summaries,
        "issues": issues,
    }


def display_status(status, email_type, subject, body=""):
    list_email = (
        email_type == "shortlist_result"
        or bool(STRONG_LIST_CUE.search(subject or ""))
        or bool(BODY_LIST_CUE.search((body or "")[:3000]))
    )
    if status == "NO_LIST" and list_email:
        return "UNVERIFIABLE"
    if status == "UNVERIFIABLE" and not list_email:
        return "NO_LIST"
    return status


def describe(result):
    lines = [f"Status: {result['status']}", f"Meaning: {MEANINGS[result['status']]}"]
    if result["matched_on"]:
        lines.append("Matched on: " + ", ".join(result["matched_on"]))
    for item in result["evidence"]:
        note = " (from OCR, verify against the file)" if item["via_ocr"] else ""
        lines.append(f"Row in {item['source']}{note}: {item['text']}")
    checked = [
        f"{s['source']} ({s['kind']}, {s['rows']} rows, "
        f"{'list' if s['list_like'] else 'not a list'}, "
        f"{'fully read' if s['complete'] else 'partly read'})"
        for s in result["sources"]
        if s["kind"] != "body" or s["rows"]
    ]
    if checked:
        lines.append("Sources checked: " + "; ".join(checked))
    if result["issues"]:
        lines.append("Issues: " + "; ".join(result["issues"]))
    return "\n".join(lines)