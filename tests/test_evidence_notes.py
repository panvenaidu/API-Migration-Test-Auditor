import hashlib
import io
import json
from pathlib import Path

import pytest

from auditor.evidence import notes as notes_module
from auditor.evidence.notes import Corpus, build, main, parse
from auditor.records import load_record

ROOT = Path(__file__).parents[1]
CORPUS = Corpus.model_validate_json((ROOT / "evaluation/retrieval/notes.json").read_bytes())
NOTES = {note.number: note for note in CORPUS.notes}


def test_corpus_has_githubs_26_changes_in_order():
    assert list(NOTES) == list(range(1, 27))
    assert "`rate`" in NOTES[1].title
    assert "`merge_commit_sha`" in NOTES[22].title
    assert len(NOTES[12].endpoints) == 131
    assert NOTES[1].endpoints == ["GET /rate_limit"]


def test_corpus_comes_from_the_rules_citation():
    for rule_file in (ROOT / "rules/github").glob("*.json"):
        citation = load_record(rule_file.read_bytes()).citation
        assert (CORPUS.source_url, CORPUS.source_sha256) == (
            citation.source_url,
            citation.source_sha256,
        )


def test_rule_endpoints_appear_in_their_note():
    for number, rule_file in (
        (1, "2026-03-10-rate-limit-rate"),
        (22, "2026-03-10-pull-merge-commit-sha"),
    ):
        rule = json.loads((ROOT / f"rules/github/{rule_file}.json").read_text())
        for match in rule["matches"]:
            assert f"{match['method']} {match['route']}" in NOTES[number].endpoints


CHANGELOG = """\
{% ifversion fpt %}
## Version 2026-03-10

- **Remove `a` property**
  The `a` property is gone.

  <details>
  <summary><strong>Affected endpoints</strong></summary>

  - `GET /things`
  - `POST /things/{id}`

  </details>

- **Remove `/old` endpoint**
- **Deprecate `b`**
  Reasons:

  - `b` is old, and this sub-list is text, not an endpoint

{% endif %}
## Version 2022-11-28

- **Not part of the section**
## Version 2026-03-10

- **A later product's copy, ignored**
"""


def test_parse_reads_titles_bodies_and_endpoints_of_the_first_section_only():
    notes = parse(CHANGELOG, "2026-03-10")
    assert [note.title for note in notes] == [
        "Remove `a` property",
        "Remove `/old` endpoint",
        "Deprecate `b`",
    ]
    assert notes[0].body == "The `a` property is gone."
    assert notes[0].endpoints == ["GET /things", "POST /things/{id}"]
    assert (notes[1].body, notes[1].endpoints) == ("", [])
    assert notes[2].body == "Reasons: - `b` is old, and this sub-list is text, not an endpoint"
    assert notes[2].endpoints == []


def test_parse_reads_a_section_that_ends_the_file():
    text = "## Version 2026-03-10\n\n- **Only change**\n  Its text.\n"
    assert [(n.title, n.body) for n in parse(text, "2026-03-10")] == [("Only change", "Its text.")]


RULE = load_record((ROOT / "rules/github/2026-03-10-rate-limit-rate.json").read_bytes())


def serve(monkeypatch, data: bytes) -> None:
    monkeypatch.setattr(
        notes_module.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(data)
    )


def pinned_to(data: bytes):
    citation = RULE.citation.model_copy(update={"source_sha256": hashlib.sha256(data).hexdigest()})
    return RULE.model_copy(update={"citation": citation})


def test_build_parses_the_download_when_its_digest_matches(monkeypatch):
    data = CHANGELOG.encode()
    serve(monkeypatch, data)
    corpus = build(pinned_to(data))
    assert (corpus.api_version, len(corpus.notes)) == ("2026-03-10", 3)


def test_build_refuses_a_download_with_the_wrong_digest(monkeypatch):
    serve(monkeypatch, CHANGELOG.encode() + b"changed")
    with pytest.raises(ValueError, match="expected sha256"):
        build(pinned_to(CHANGELOG.encode()))


def test_main_writes_the_corpus_from_a_rule_file(monkeypatch, tmp_path):
    data = CHANGELOG.encode()
    serve(monkeypatch, data)
    rule_file = tmp_path / "rule.json"
    rule_file.write_text(pinned_to(data).model_dump_json())
    main([str(rule_file), str(tmp_path / "out" / "notes.json")])
    written = Corpus.model_validate_json((tmp_path / "out" / "notes.json").read_bytes())
    assert len(written.notes) == 3
