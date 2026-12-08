import os
import re
from dataclasses import dataclass, field

NEGATION = re.compile(r"\b(except|excluding|other than|apart from|not eligible|excluded)\b", re.I)
ALL_WORDS = re.compile(
    r"\b(all|any|every)\s+(the\s+)?(branches|branch|streams|stream|disciplines|discipline|programs?|programmes?|courses|students|engineering|b\.?\s*tech)\b",
    re.I,
)

BRANCHES = {
    "cse": (
        r"\b(CSE|CS|CSBS|AIML|AI\s*[/&]\s*ML|AI\s+and\s+ML)\b",
        r"computer science|artificial intelligence|machine learning|data science|software engineering|cyber\s*security",
    ),
    "it": (r"\b(IT|ISE)\b", r"information technology|information science"),
    "ece": (r"\b(ECE|ECM|EIE|ETC|ENTC|VLSI)\b", r"electronics|communication engineering|instrumentation"),
    "eee": (r"\b(EEE|EE)\b", r"electrical"),
    "mech": (r"\b(ME|MECH)\b", r"mechanical|automobile|mechatronics"),
    "civil": (r"\b(CE|CIVIL)\b", r"civil"),
    "chem": (r"\b(CHE|CHEM)\b", r"chemical|petroleum"),
    "bio": (r"\b(BT|BIO)\b", r"biotech|biomedical|bioengineering"),
}
PROGRAMS = {
    "btech": (r"\bB\.?\s?E\b", r"b\.?\s*tech|bachelor of (technology|engineering)"),
    "mtech": (r"", r"m\.?\s*tech|master of technology"),
    "mba": (r"\bMBA\b", r"pgdm|master of business"),
    "mca": (r"\bMCA\b", r""),
    "bba": (r"\bBBA\b", r""),
    "bsc": (r"", r"b\.?\s*sc\b"),
    "msc": (r"", r"m\.?\s*sc\b"),
    "phd": (r"", r"ph\.?\s*d"),
}


@dataclass
class Profile:
    programs: set = field(default_factory=set)
    branches: set = field(default_factory=set)


def build_pattern(exact, loose):
    parts = []
    if exact:
        parts.append(f"(?:{exact})")
    if loose:
        parts.append(f"(?i:{loose})")
    return re.compile("|".join(parts)) if parts else None


COMPILED_BRANCHES = {key: build_pattern(*value) for key, value in BRANCHES.items()}
COMPILED_PROGRAMS = {key: build_pattern(*value) for key, value in PROGRAMS.items()}


def found_in(text, compiled):
    return {key for key, pattern in compiled.items() if pattern and pattern.search(text or "")}


def branches_in(text):
    return found_in(text, COMPILED_BRANCHES)


def programs_in(text):
    return found_in(text, COMPILED_PROGRAMS)


def load_profile():
    program = os.environ.get("USER_PROGRAM", "")
    branch = os.environ.get("USER_BRANCH", "")
    eligible = os.environ.get("USER_ELIGIBLE_BRANCHES", "")
    return Profile(programs_in(program), branches_in(branch) | branches_in(eligible))


def check_dimension(text, user_values, finder):
    if not (text or "").strip() or not user_values:
        return None
    if NEGATION.search(text):
        return None
    if ALL_WORDS.search(text):
        return True
    found = finder(text)
    if not found:
        return None
    return bool(found & user_values)


def resolve(profile, branches_text, programs_text):
    branch_ok = check_dimension(branches_text, profile.branches, branches_in)
    program_ok = check_dimension(programs_text, profile.programs, programs_in)
    if branch_ok is False or program_ok is False:
        return "no"
    if branch_ok or program_ok:
        return "yes"
    return "unknown"