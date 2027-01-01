"""Turn GitHub's pinned changelog into one note per breaking change. These notes are what
retrieval searches.

Build the corpus once, from the citation of a rule, and commit it, so experiments run offline:

    uv run python -m auditor.evidence.notes rules/github/2026-03-10-rate-limit-rate.json \\
        evaluation/retrieval/notes.json
"""

import hashlib
import re
import sys
import urllib.request
from pathlib import Path
from typing import Annotated

from pydantic import Field

from auditor import shipped
from auditor.records import Model, Rule, Sha256, Text, Url, load_record

ENDPOINT = re.compile(r"^\s+- `((?:GET|POST|PUT|PATCH|DELETE) /\S*)`$")
TITLE = re.compile(r"^- \*\*(.+)\*\*$")


class Note(Model):
    number: Annotated[int, Field(ge=1)]
    """Position in GitHub's list, counted from 1."""
    title: Text
    body: str
    """The explanation under the title, without the endpoint list. Empty for some notes."""
    endpoints: list[Text]


class Corpus(Model):
    api_version: Text
    source_url: Url
    source_sha256: Sha256
    notes: Annotated[list[Note], Field(min_length=1)]


def section(changelog: str, version: str) -> list[str]:
    """Lines of the first section for a version, which is the github.com one.

    The file repeats sections for other GitHub products further down. The first section ends
    where the next version heading starts, or at the end of the file.
    """
    lines = changelog.splitlines()
    start = lines.index(f"## Version {version}") + 1
    headings = (i for i in range(start, len(lines)) if lines[i].startswith("## Version "))
    end = next(headings, len(lines))
    return lines[start:end]


def parse(changelog: str, version: str) -> list[Note]:
    notes: list[Note] = []
    title, body, endpoints = None, [], []

    def finish() -> None:
        if title is not None:
            text = " ".join(body)
            notes.append(Note(number=len(notes) + 1, title=title, body=text, endpoints=endpoints))

    for line in section(changelog, version):
        if match := TITLE.match(line):
            finish()
            title, body, endpoints = match.group(1), [], []
        elif title is None:
            continue
        elif match := ENDPOINT.match(line):
            endpoints.append(match.group(1))
        elif (text := line.strip()) and not text.startswith(("<", "{%")):
            body.append(text)
    finish()
    return notes


def build(rule: Rule) -> Corpus:
    """Download the rule's cited changelog, check its digest and parse it."""
    citation = rule.citation
    with urllib.request.urlopen(citation.source_url, timeout=60) as response:
        data = response.read()
    if (actual := hashlib.sha256(data).hexdigest()) != citation.source_sha256:
        raise ValueError(f"expected sha256 {citation.source_sha256}, got {actual}")
    return Corpus(
        api_version=rule.api_version,
        source_url=citation.source_url,
        source_sha256=citation.source_sha256,
        notes=parse(data.decode("utf-8"), rule.api_version),
    )


def saved_notes() -> Corpus:
    """The notes that come with the tool."""
    return Corpus.model_validate_json(shipped.NOTES.read_bytes())


def main(argv: list[str]) -> None:
    rule_file, out = map(Path, argv)
    rule = load_record(rule_file.read_bytes())
    if not isinstance(rule, Rule):
        raise SystemExit(f"{rule_file} is not a rule")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(build(rule).model_dump_json(indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1:])
