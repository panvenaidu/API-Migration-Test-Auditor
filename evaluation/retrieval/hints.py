"""Which words would give a change note away. Used to check that plain questions name nothing.

Two rules:
- A plain question may not contain a backtick, a slash (so no route, path or URL) or any
  code name from its note.
- A code name is a backticked name from the note that looks like code: it has an underscore,
  dot, hyphen, plus, slash or digit (merge_commit_sha, resources.core, 451, /hub). The same
  name with spaces for those marks counts too (merge commit sha, hub). Route segments with an
  underscore count as well (rate_limit).

Backticked names that are ordinary words (permission, type, user, assignee, JavaScript) are
allowed, because a person describing a symptom would naturally use them.
"""

import re

CODE_MARK = re.compile(r"[_./+\-0-9]")
SEPARATORS = re.compile(r"[_./+\-]+")


def code_names(note: dict) -> set[str]:
    names = set()
    for span in re.findall(r"`([^`]+)`", f"{note['title']} {note['body']}"):
        span = span.strip().lower()
        if " " in span or not CODE_MARK.search(span):
            continue
        names.add(span)
        if spaced := SEPARATORS.sub(" ", span).strip():
            names.add(spaced)
    for endpoint in note["endpoints"]:
        for segment in endpoint.split(" ", 1)[1].split("/"):
            if "_" in segment and not segment.startswith("{"):
                names.add(segment.lower())
    return names


def uses(text: str, name: str) -> bool:
    return re.search(rf"(?<![a-z0-9_]){re.escape(name)}(?![a-z0-9_])", text.lower()) is not None


def leaks(text: str, note: dict) -> list[str]:
    """Everything in a plain question that gives its note away. Empty means the question is fine."""
    found = [mark for mark in ("`", "/") if mark in text]
    return found + sorted(name for name in code_names(note) if uses(text, name))
