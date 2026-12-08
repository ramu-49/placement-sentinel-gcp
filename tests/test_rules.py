"""Pure helper modules: dedupe keys, links, spam filter, eligibility, text clean-up, grounding."""
from datetime import datetime, timedelta, timezone

import dedupe
import doc_reader
import eligibility
import grounding
import links
import message
import spam_filter
import summarizer
import telegram_io
import unseen


def test_subject_key_ignores_reply_and_forward_prefixes():
    assert dedupe.normalize_subject("Re: FW: Acme Drive - Registration [Reminder]") == "acme drive registration"


def test_company_key_ignores_suffixes_and_case():
    assert dedupe.company_key("Acme Technologies Pvt. Ltd.") == dedupe.company_key("ACME") == "acme"


def test_time_signature_is_format_independent():
    assert dedupe.time_signature("Register by 12th Dec, 5 PM") == dedupe.time_signature("Dec 12 at 17:00")


def test_links_keep_apply_and_meeting_drop_unsubscribe():
    html = ('<p>Register: <a href="https://forms.gle/abc123">Apply now</a></p>'
            '<a href="https://acme.com/unsubscribe">Unsubscribe</a>'
            '<a href="https://meet.google.com/xyz-abcd-efg">Join</a>')
    chosen = [(l.category, l.url) for l in links.select_links(links.extract_links(html, ""))]
    assert chosen == [("apply", "https://forms.gle/abc123"), ("meeting", "https://meet.google.com/xyz-abcd-efg")]


def test_mentions_apply():
    assert links.mentions_apply("Please fill the form to apply.")
    assert not links.mentions_apply("Results announced.")


def test_spam_candidates():
    assert spam_filter.is_candidate("CDC <cdc@vitap.ac.in>", "hello", "")       # college domain
    assert spam_filter.is_candidate("hr@acme.io", "Internship opening", "")     # placement keyword
    assert not spam_filter.is_candidate("x@promo.com", "Win a phone", "cheap")


def test_eligibility_from_branches_and_programs():
    profile = eligibility.load_profile()  # B.Tech CSE from the test environment
    assert eligibility.resolve(profile, "CSE, IT", "B.Tech") == "yes"
    assert eligibility.resolve(profile, "Mechanical, Civil", "B.Tech") == "no"
    assert eligibility.resolve(profile, "All branches", "") == "yes"
    assert eligibility.resolve(profile, "", "") == "unknown"
    assert eligibility.resolve(profile, "all except CSE", "") == "unknown"  # negations are never guessed


def test_html_to_text_and_boilerplate():
    assert doc_reader.html_to_text("<p>Hi</p><p>Drive on <b>Monday</b></p><script>x()</script>") == "Hi\nDrive on Monday"
    body = "Dear students,\nAcme drive on Monday.\nRegister soon.\n\nRegards,\nCDC Team\nQS World University Rankings"
    assert doc_reader.strip_boilerplate(body) == "Dear students,\nAcme drive on Monday.\nRegister soon."


def test_grounding_dates():
    now = datetime(2026, 12, 12, 10, tzinfo=timezone.utc)
    assert grounding.parse_iso("2026-12-12T17:00:00+05:30") is not None
    assert grounding.parse_iso("bad") is None
    assert grounding.within_window(now + timedelta(hours=5), now)
    assert not grounding.within_window(now + timedelta(days=3), now)


def test_fallback_alert_escapes_html():
    text = message.build_fallback("CDC <cdc@vitap.ac.in>", "Acme <drive>", "NO_LIST",
                                  {"status": "NO_LIST", "sources": [], "evidence": [], "issues": []}, [], True)
    assert "Acme &lt;drive&gt;" in text and message.MISSING_LINK_LINE in text


def test_telegram_helpers():
    assert telegram_io.strip_tags("<b>Hi</b> &amp; bye") == "Hi & bye"
    assert unseen.command_of("/unseen@MyBot now") == "/unseen"
    assert unseen.command_of("hello") == ""
    assert unseen.verify_secret("s3cret") and not unseen.verify_secret("wrong")


def test_keyword_fallback_when_gemini_is_down():
    assert summarizer.looks_placement_related("cdc@vitap.ac.in", "x", "")
    assert not summarizer.looks_placement_related("a@b.com", "Lunch", "menu")
