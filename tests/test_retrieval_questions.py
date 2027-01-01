"""Checks on the retrieval split and questions in evaluation/retrieval/."""

import hashlib
import importlib.util
import json
import re
from pathlib import Path

import pytest

FOLDER = Path(__file__).parents[1] / "evaluation" / "retrieval"
NOTES = {n["number"]: n for n in json.loads((FOLDER / "notes.json").read_text())["notes"]}
SPLIT = json.loads((FOLDER / "split.json").read_text())
QUESTIONS = json.loads((FOLDER / "questions.json").read_text())["questions"]
EXACT = [q for q in QUESTIONS if q["kind"] == "exact"]
PLAIN = [q for q in QUESTIONS if q["kind"] == "plain"]


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, FOLDER / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


split, hints = load("split"), load("hints")


def test_split_is_reproducible_and_covers_every_note_once():
    assert SPLIT == {"seed": split.SEED, **split.split(list(NOTES.values()))}
    assert len(SPLIT["tune"]) == len(SPLIT["test"]) == 13
    assert sorted(SPLIT["tune"] + SPLIT["test"]) == list(NOTES)
    assert {1, 22} <= set(SPLIT["tune"])


def test_split_gives_each_half_its_share_of_every_group():
    for name, size in split.TUNE_PER_GROUP.items():
        members = {n for n, note in NOTES.items() if split.group(note) == name}
        assert len(members & set(SPLIT["tune"])) == size, name
    assert sum(split.TUNE_PER_GROUP.values()) == 13


def test_questions_have_the_expected_shape():
    ids = [q["id"] for q in QUESTIONS]
    texts = [q["text"].strip().lower() for q in QUESTIONS]
    assert len(ids) == len(set(ids)) and len(texts) == len(set(texts))
    for question in QUESTIONS:
        assert set(question) == {"id", "note", "kind", "text"}
        assert question["kind"] in ("exact", "plain")
        assert question["note"] in NOTES
        assert question["id"] == f"q{question['note']:02d}-{question['kind']}"
        assert question["text"].strip() == question["text"] and question["text"]


def test_every_note_has_one_exact_question():
    assert sorted(q["note"] for q in EXACT) == list(NOTES)


def test_every_note_has_one_plain_question():
    assert sorted(q["note"] for q in PLAIN) == list(NOTES)


# The freeze. Any edit to questions.json after this point fails CI.
QUESTIONS_SHA256 = "318205bc334af9963c70defc47979576dfe6d7ab44abfe610b3f7472a0dece1f"


def test_questions_are_frozen():
    digest = hashlib.sha256((FOLDER / "questions.json").read_bytes()).hexdigest()
    assert digest == QUESTIONS_SHA256, "questions.json changed after the freeze"


@pytest.mark.parametrize("question", EXACT, ids=lambda q: q["id"])
def test_exact_question_quotes_only_real_names_from_its_note(question):
    note = NOTES[question["note"]]
    quoted = re.findall(r"`([^`]+)`", question["text"])
    names = set(re.findall(r"`([^`]+)`", f"{note['title']} {note['body']}")) | set(
        note["endpoints"]
    )
    assert quoted, "an exact question must quote at least one field or route"
    assert set(quoted) <= names, f"not in note {note['number']}: {set(quoted) - names}"


@pytest.mark.parametrize("question", PLAIN, ids=lambda q: q["id"])
def test_plain_question_gives_no_name_away(question):
    assert hints.leaks(question["text"], NOTES[question["note"]]) == []


# Made-up sentences. They are not the real plain questions.
LEAKS = [
    (1, "Calling https://api.github.com/rate_limit stopped returning the rate_limit summary"),
    (1, "The rate_limit summary went blank"),
    (2, "Sending POST /orgs/acme/teams fails when setting a default access level"),
    (18, "Calling GET / no longer includes the legacy hub link"),
    (20, "Calling GET /orgs/acme/migrations omits repository details"),
    (21, "The old hub endpoint now returns 404"),
    (22, "My PR tool expects a merge commit sha on /repos/acme/app/pulls/42"),
    (22, "My PR tool expects a merge commit sha"),
    (9, "Deleting an install now answers 202"),
]
FINE = [
    (2, "Creating a new team fails when I pass a default permission level"),
    (3, "Listing a folder now labels a linked repo with a different type"),
    (4, "The server will not accept my scan download header format"),
    (7, "The repository owner and user emails look different on the old preview header"),
    (11, "Code scanning setup stopped listing JavaScript and TypeScript as separate languages"),
    (24, "Our tracker stopped showing the single assignee on an issue"),
]


@pytest.mark.parametrize(("number", "text"), LEAKS)
def test_leak_check_catches_names_routes_and_urls(number, text):
    assert hints.leaks(text, NOTES[number])


@pytest.mark.parametrize(("number", "text"), FINE)
def test_leak_check_allows_ordinary_words(number, text):
    assert hints.leaks(text, NOTES[number]) == []
