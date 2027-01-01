import hashlib
import importlib.util
import itertools
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("sorting", ROOT / "evaluation" / "sorting.py")
sorting = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sorting)


def by_hand(cases):
    """Try every reading order that respects the points, and average."""
    last, places = [], []
    for order in itertools.permutations(range(len(cases))):
        scores = [cases[i][0] for i in order]
        if scores == sorted(scores, reverse=True):
            found = [place for place, i in enumerate(order, start=1) if cases[i][1]]
            last.append(max(found))
            places.append(sum(found) / len(found))
    return sum(last) / len(last), sum(places) / len(places)


@pytest.mark.parametrize(
    "cases",
    [
        [(0, True), (0, False), (0, False)],
        [(0, True), (0, True), (0, False), (0, False)],
        [(3, True), (3, False), (1, True), (1, False), (1, False), (0, False)],
        [(2, False), (1, True), (0, False)],
    ],
)
def test_the_numbers_match_trying_every_order(cases):
    expected = by_hand(cases)
    assert sorting.cases_read(cases) == pytest.approx(expected[0])
    assert sorting.average_place(cases) == pytest.approx(expected[1])


def test_the_first_tests_counts_give_the_numbers_in_the_rules():
    plain = [(0, True)] * 8 + [(0, False)] * 5
    old = [(1, True)] * 6 + [(1, False)] * 3 + [(0, True)] * 2 + [(0, False)] * 2
    assert round(sorting.cases_read(plain), 1) == 12.4
    assert round(sorting.cases_read(old), 1) == 12.3


def test_without_a_bug_there_is_no_number():
    assert sorting.cases_read([(1, False)]) is None
    assert sorting.average_place([]) is None


def test_leads_are_taken_out_of_the_table():
    rows = [
        {"label": "confirmed", "points": {"Plain search": 0}},
        {"label": "lead", "points": {"Plain search": 0}},
        {"label": "harmless", "points": {"Plain search": 0}},
    ]
    text = sorting.table(rows)
    assert "3 cases: 1 confirmed, 1 lead, 1 harmless." in text
    assert "| Plain search | 1.5 | 1.5 |" in text


def test_each_method_adds_one_change():
    assert [len(changes) for changes in sorting.methods().values()] == [0, 1, 2, 3]


def test_every_tested_field_has_one_rule():
    rules = sorting.detector.load_rules(sorting.detector.RULES)
    for field in ("merge_commit_sha", "assignee"):
        assert sorting.rule_for(rules, field).id


def test_unknown_labels_are_refused_before_any_download(tmp_path, capsys, monkeypatch):
    labels = tmp_path / "labels.json"
    labels.write_text('[{"label": "maybe"}]')
    digest = hashlib.sha256(labels.read_bytes()).hexdigest()
    monkeypatch.setattr(sorting, "PRACTICE_SHA256", digest)
    assert sorting.main(["--labels", str(labels), "--cache", str(tmp_path / "cache")]) == 2
    assert "unknown labels" in capsys.readouterr().err


@pytest.mark.parametrize("content", ["not even JSON", '[{"label": "confirmed"}]'])
def test_any_other_labels_file_is_refused_before_it_is_parsed(
    tmp_path, capsys, monkeypatch, content
):
    def never(*args, **kwargs):
        raise AssertionError("must stop before this")

    monkeypatch.setattr(sorting.json, "loads", never)
    monkeypatch.setattr(sorting, "fetch", never)
    labels, cache = tmp_path / "labels.json", tmp_path / "cache"
    labels.write_text(content)
    assert sorting.main(["--labels", str(labels), "--cache", str(cache)]) == 2
    assert "not the frozen practice file" in capsys.readouterr().err
    assert not cache.exists()
