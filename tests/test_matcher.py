"""Finding the student in shortlists: exact, near (OCR-style typos), absent, no list."""
import doc_reader
import matcher

ME = matcher.Identity("Asha Kumari", "22BCE7001", "VTP1234")
OTHERS = ["S.No,Name,Reg No"] + [f"{i},Student {chr(65 + i)} Rao,21MEC5{300 + i * 7}" for i in range(8)]


def csv(rows):
    return doc_reader.read_attachment("shortlist.csv", "\n".join(rows).encode())


def test_found_in_attached_list():
    r = matcher.check(ME, "Acme shortlist", "Shortlisted students attached.", [csv(OTHERS + ["9,Asha Kumari,22BCE7001"])])
    assert r["status"] == "FOUND"
    assert r["evidence"][0]["source"] == "shortlist.csv"


def test_not_found_when_list_has_only_others():
    assert matcher.check(ME, "Acme shortlist", "Shortlisted students attached.", [csv(OTHERS)])["status"] == "NOT_FOUND"


def test_near_match_for_ocr_style_typo():
    r = matcher.check(ME, "Acme shortlist", "Shortlisted students attached.", [csv(OTHERS + ["9,Asha Kumari,22BCE7O01"])])
    assert r["status"] == "NEAR_MATCH"


def test_no_list_for_a_drive_announcement():
    assert matcher.check(ME, "Acme drive", "Acme is visiting campus. Register by Friday.", [])["status"] == "NO_LIST"
