import os
from email.utils import parseaddr

DEFAULT_DOMAINS = "vitap.ac.in"
DEFAULT_KEYWORDS = "placement,campus,internship,hiring,recruit,shortlist,interview,registration,walk-in,fresher,job opening"


def split_env(name, default):
    raw = os.environ.get(name, default)
    return [item.strip().lower() for item in raw.split(",") if item.strip()]


DOMAINS = split_env("SPAM_ALERT_DOMAINS", DEFAULT_DOMAINS)
KEYWORDS = split_env("SPAM_ALERT_KEYWORDS", DEFAULT_KEYWORDS)


def sender_domain(from_header):
    address = parseaddr(from_header)[1].lower()
    return address.rsplit("@", 1)[-1] if "@" in address else ""


def domain_match(domain):
    return any(domain == d or domain.endswith("." + d) for d in DOMAINS)


def keyword_match(subject, snippet):
    text = f"{subject} {snippet}".lower()
    return any(k in text for k in KEYWORDS)


def is_candidate(from_header, subject, snippet):
    return domain_match(sender_domain(from_header)) or keyword_match(subject, snippet)
