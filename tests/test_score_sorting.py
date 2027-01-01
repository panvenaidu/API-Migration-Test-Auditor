"""Checks on evaluation/score_sorting.py. Made-up data only: no real test case is used."""

import hashlib
import importlib.util
import io
import json
import tarfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "score_sorting", ROOT / "evaluation" / "score_sorting.py"
)
scoring = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scoring)

APP = """VERSION = "2026-03-10"
def sha(get, n):
    return get(f"/repos/o/r/pulls/{n}")["merge_commit_sha"]
"""
OLD_CODE = (ROOT / "tests" / "fixtures" / "detector-2969d0e.py.txt").read_bytes()
"""The exact old detector. CI has no history, so git cannot give it there."""
FAKE = 'def test_sha():\n    assert sha(lambda _: {"merge_commit_sha": "a"}, 1) == "a"\n'


def case(number: int, field: str, label: str, checked: bool = True) -> dict:
    return {
        "repository": f"example/p{number}",
        "commit": "0" * 40,
        "archive_url": f"https://example.com/{number}.tar.gz",
        "archive_sha256": f"{number:064d}",
        "field": field,
        "label": label,
        "checked_by_owner": checked,
    }


def thirty(confirmed: int = 6, lead: int = 1) -> list[dict]:
    """The first cases are confirmed, then the leads. The rest are harmless.

    The owner checked every confirmed case and lead, and the first 5 harmless ones."""
    result = []
    for number in range(30):
        label = "confirmed" if number < confirmed else "harmless"
        if confirmed <= number < confirmed + lead:
            label = "lead"
        field = "merge_commit_sha" if number < 15 else "assignee"
        result.append(case(number, field, label, label != "harmless"))
    for harmless in [c for c in scoring.shuffled(result) if c["label"] == "harmless"][:5]:
        harmless["checked_by_owner"] = True
    return result


def rows(points: dict[str, list[int]], labels: list[str]) -> list[dict]:
    return [
        {"field": "assignee", "label": label, "points": dict(zip(points, given, strict=True))}
        for label, *given in zip(labels, *points.values(), strict=True)
    ]


@pytest.fixture
def ready(tmp_path, monkeypatch):
    """A labels file that would be accepted, and no result yet."""
    labels = tmp_path / "test.json"
    monkeypatch.setattr(scoring, "PUBLIC", tmp_path / "detection-2.md")
    monkeypatch.setattr(scoring, "ATTEMPTS", tmp_path / "attempts")
    monkeypatch.setattr(scoring, "PYTHON", scoring.platform.python_version())
    # The real test has run, so the detector may change again. A real run still refuses it.
    detector_file = "src/auditor/discover/detector.py"
    now = scoring.sha256((ROOT / detector_file).read_bytes())
    monkeypatch.setitem(scoring.FROZEN, detector_file, now)

    def write(cases: list[dict]) -> list[str]:
        labels.write_text(json.dumps(cases))
        digest = hashlib.sha256(labels.read_bytes()).hexdigest()
        monkeypatch.setattr(scoring, "LABELS_SHA256", digest)
        return ["--labels", str(labels), "--cache", str(tmp_path / "cache")]

    return write


@pytest.fixture
def old_code(monkeypatch):
    """CI has no history, so git's answers are made up. The old detector is the exact file."""
    answers = {"show": OLD_CODE, "status": b"", "rev-parse": b"c" * 40}
    monkeypatch.setattr(
        scoring,
        "git",
        lambda *args: scoring.subprocess.CompletedProcess(args, 0, stdout=answers[args[0]]),
    )
    return answers


def test_the_saved_old_detector_is_the_frozen_one():
    assert scoring.sha256(OLD_CODE) == scoring.OLD_SHA256


def never(*args, **kwargs):
    raise AssertionError("must stop before this")


@pytest.mark.skipif(
    (ROOT / "evaluation" / "results" / "detection-2.md").exists(), reason="the test has run"
)
def test_nothing_frozen_has_changed():
    """If this fails, undo the change. The sorter stays as it is until the final test has run."""
    assert scoring.not_frozen() == []


@pytest.mark.parametrize("reason", ["not final", "inside", "wrong Python"])
def test_a_refused_run_never_opens_the_labels(
    tmp_path, monkeypatch, capsys, ready, old_code, reason
):
    arguments = ready(thirty())
    if reason == "not final":
        monkeypatch.setattr(scoring, "LABELS_SHA256", None)
    elif reason == "inside":
        monkeypatch.setattr(scoring, "ROOT", tmp_path)
        monkeypatch.setattr(scoring, "FROZEN", {})
    else:
        monkeypatch.setattr(scoring, "PYTHON", "3.0.0")
    read = Path.read_bytes
    monkeypatch.setattr(
        Path, "read_bytes", lambda path: never() if path.name == "test.json" else read(path)
    )
    assert scoring.main(arguments) == 2
    assert "refused" in capsys.readouterr().err


def test_a_labels_file_that_does_not_exist_is_refused(tmp_path, capsys, ready, old_code):
    arguments = ready(thirty())
    (tmp_path / "test.json").unlink()
    assert scoring.main(arguments) == 2
    assert "does not exist" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("LABELS_SHA256", "0" * 64, "not the final labels file"),
        ("PYTHON", "3.0.0", "Python is"),
        ("FROZEN", {"evaluation/sorting.py": "0" * 64}, "sorting.py is not the frozen file"),
        ("OLD_SHA256", "0" * 64, "the old detector is not in this copy"),
        ("ROOT", None, "must be outside this folder"),
    ],
)
def test_a_run_that_is_not_the_frozen_one_is_refused(
    tmp_path, monkeypatch, capsys, ready, old_code, name, value, message
):
    arguments = ready(thirty())
    if name == "ROOT":  # as if the private files were inside the repository
        value = tmp_path
        monkeypatch.setattr(scoring, "FROZEN", {})
    monkeypatch.setattr(scoring, name, value)
    monkeypatch.setattr(scoring.json, "loads", never)
    monkeypatch.setattr(scoring, "fetch", never)
    assert scoring.main(arguments) == 2
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("name", ["detection-2.md", "detection-2-private.json"])
def test_a_second_run_is_refused(tmp_path, capsys, ready, old_code, name):
    arguments = ready(thirty())
    (tmp_path / name).write_text("done")
    assert scoring.main(arguments) == 2
    assert "runs only once" in capsys.readouterr().err


def test_changes_that_are_not_committed_and_a_used_cache_are_refused(
    tmp_path, capsys, ready, old_code
):
    old_code["status"] = b" M a.py"
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache" / "left").write_text("x")
    assert scoring.main(ready(thirty())) == 2
    errors = capsys.readouterr().err
    assert "not committed" in errors
    assert "empty folder" in errors


def test_check_stops_before_any_download(monkeypatch, capsys, tmp_path, ready, old_code):
    monkeypatch.setattr(scoring, "fetch", never)
    assert scoring.main([*ready(thirty()), "--check"]) == 0
    assert "ready" in capsys.readouterr().out
    assert not (tmp_path / "attempts").exists()
    assert not (tmp_path / "cache").exists()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"field": "rate"}, "cases for each field"),
        ({"repository": "https://github.com/example/p1"}, "not written as owner/name"),
        ({"repository": "Example/P1"}, "two cases of one field"),
        ({"label": "maybe"}, "a label is unknown"),
        ({"checked_by_owner": False}, "every confirmed case and lead"),
        ({"checked_by_owner": "yes"}, "every confirmed case and lead"),
    ],
)
def test_wrong_cases_are_refused(change, message):
    cases = thirty()
    assert scoring.wrong_cases(cases) == []
    cases[0] |= change
    assert any(message in problem for problem in scoring.wrong_cases(cases))


def test_the_first_five_harmless_cases_must_be_checked_not_any_five():
    cases = thirty()
    harmless = [case for case in scoring.shuffled(cases) if case["label"] == "harmless"]
    harmless[0]["checked_by_owner"] = False
    harmless[5]["checked_by_owner"] = True  # five are checked, but not the first five
    assert scoring.wrong_cases(cases) == [
        "the owner has not checked the first 5 harmless cases, in shuffled order"
    ]


def test_the_shuffled_order_is_the_one_in_the_rules():
    names = ["Example/One", "example/two", "example/three"]
    cases = [case(1, "assignee", "harmless") | {"repository": name} for name in names]
    expected = sorted(
        (name.lower() for name in names),
        key=lambda name: hashlib.sha256(f"detection-test-2:{name}".encode()).hexdigest(),
    )
    for given in (cases, cases[::-1]):
        assert [c["repository"].lower() for c in scoring.shuffled(given)] == expected


def test_two_fields_of_one_project_have_a_fixed_order():
    both = [case(1, field, "harmless") for field in ("assignee", "merge_commit_sha")]
    for given in (both, both[::-1]):
        fields = [c["field"] for c in scoring.shuffled(given)]
        assert fields == ["merge_commit_sha", "assignee"]


# The pass mark.

MANY = ["confirmed"] * 5 + ["harmless"] * 5


@pytest.mark.parametrize(
    ("labels", "old", "new", "expected"),
    [
        (MANY, [0] * 10, [4] * 5 + [0] * 5, "passed"),
        (MANY, [0] * 10, [0] * 10, "not shown to be better"),
        (MANY, [1] * 5 + [0] * 5, [4] * 5 + [0] * 5, "not shown to be better"),  # ties the old one
        (MANY, [0] * 10, [4] * 9 + [0], "not shown to be better"),  # better, but not by 20%
        (MANY[1:], [0] * 9, [4] * 4 + [0] * 5, "too small to tell"),
    ],
)
def test_the_verdict_follows_the_frozen_pass_mark(labels, old, new, expected):
    points = {scoring.PLAIN: [0] * len(labels), scoring.OLD: old, scoring.NEW: new}
    assert scoring.verdict(rows(points, labels)) == expected


def test_exactly_20_percent_lower_passes():
    """Plain search: 5 x 15 / 6 = 12.5 cases. The sorter: 10, because 2 of the first 11 are left."""
    labels = ["confirmed"] * 5 + ["harmless"] * 9
    new = [4] * 5 + [4] * 6 + [0] * 3
    points = {scoring.PLAIN: [0] * 14, scoring.OLD: [0] * 14, scoring.NEW: new}
    data = rows(points, labels)
    assert scoring.sorting.cases_read(scoring.ranked(data, scoring.PLAIN)) == pytest.approx(12.5)
    assert scoring.sorting.cases_read(scoring.ranked(data, scoring.NEW)) == pytest.approx(10)
    assert scoring.verdict(data) == "passed"


def test_leads_do_not_count_in_the_numbers():
    points = {scoring.PLAIN: [0, 0, 0], scoring.OLD: [1, 1, 0], scoring.NEW: [4, 4, 3]}
    data = rows(points, ["lead", "confirmed", "harmless"])
    assert "| Plain search | 1.5 | 1.5 |" in scoring.reading_table(data)
    assert "| Old detector: any alert | 1 of 1 | 1 of 1 | 1.00 | 1 of 1 |" in (
        scoring.alert_table(data)
    )


@pytest.fixture
def projects(monkeypatch):
    """Made-up projects. Confirmed cases show every signal, and the others show nothing."""
    monkeypatch.setattr(scoring, "ProcessPoolExecutor", ThreadPoolExecutor)

    def fetch(name, source, cache):
        folder = cache / name
        (folder / "app").mkdir(parents=True)
        (folder / "tests").mkdir()
        good = int(source.sha256) < 6
        (folder / "app" / "client.py").write_text(APP if good else "X = 1\n")
        (folder / "tests" / "test_client.py").write_text(FAKE)
        return folder

    monkeypatch.setattr(scoring, "fetch", fetch)


def status(tmp_path) -> str:
    (attempt,) = (tmp_path / "attempts").iterdir()
    return json.loads(attempt.read_text())["status"]


def another_try(tmp_path, arguments: list[str], number: int) -> list[str]:
    """The same labels in another folder, with a new cache, so no result is in the way."""
    folder = tmp_path / f"try{number}"
    folder.mkdir()
    (folder / "copy.json").write_bytes((tmp_path / "test.json").read_bytes())
    return ["--labels", str(folder / "copy.json"), "--cache", str(folder / "cache")]


def test_a_whole_run_on_made_up_projects(tmp_path, capsys, ready, old_code, projects):
    arguments = ready(thirty())
    assert scoring.main(arguments) == 0
    text = capsys.readouterr().out
    assert text.strip() == scoring.PUBLIC.read_text().strip()
    assert "- Cases: 6 confirmed, 1 leads, 23 harmless." in text
    assert "| Plain search | 25.7 | 15.0 |" in text
    assert "| New sorter | 6.0 | 3.5 |" in text
    assert "| New sorter: 4 of 4 points | 6 of 6 | 6 of 6 | 1.00 | 0 of 1 |" in text
    assert "confirmed by reading the code" in text
    assert "showed them to a reviewer AI" in text
    assert "example/p" not in text
    assert len(json.loads((tmp_path / "detection-2-private.json").read_text())) == 30
    assert status(tmp_path) == "finished"
    scoring.PUBLIC.unlink()
    assert scoring.main(another_try(tmp_path, arguments, 1)) == 2
    assert "runs only once" in capsys.readouterr().err


def test_a_failed_download_can_be_tried_again(
    tmp_path, monkeypatch, capsys, ready, old_code, projects
):
    arguments = ready(thirty())
    works, observe = scoring.fetch, scoring.observe

    def fails(name, *args):
        if name == "p02":
            raise OSError("https://example.com/secret-name")
        if name in ("p03", "p04"):
            raise ValueError("secret-name")

    monkeypatch.setattr(scoring, "fetch", fails)
    monkeypatch.setattr(scoring, "observe", never)
    assert scoring.main(arguments) == 3
    errors = capsys.readouterr().err
    assert "stopped before scoring (1 x OSError, 2 x ValueError)" in errors
    assert "secret-name" not in errors
    assert not (tmp_path / "attempts").exists()
    monkeypatch.setattr(scoring, "fetch", works)
    monkeypatch.setattr(scoring, "observe", observe)
    assert scoring.main(another_try(tmp_path, arguments, 1)) == 0
    assert status(tmp_path) == "finished"


@pytest.mark.parametrize("error", [RuntimeError, KeyboardInterrupt])
@pytest.mark.parametrize("where", ["observe", "report"])
def test_after_scoring_starts_a_failure_blocks_every_new_try(
    tmp_path, monkeypatch, capsys, ready, old_code, projects, error, where
):
    arguments = ready(thirty())

    def fails(*args):
        raise error

    monkeypatch.setattr(scoring, where, fails)
    with pytest.raises(error):
        scoring.main(arguments)
    assert status(tmp_path) == f"failed after scoring started: {error.__name__}"
    monkeypatch.setattr(scoring, "fetch", never)
    assert scoring.main(another_try(tmp_path, arguments, 1)) == 2
    assert scoring.main([*another_try(tmp_path, arguments, 2), "--check"]) == 2
    assert "an attempt is in" in capsys.readouterr().err


def test_an_attempt_that_lost_power_blocks_a_new_try(tmp_path, capsys, ready, old_code):
    arguments = ready(thirty())
    (tmp_path / "attempts").mkdir()
    scoring.attempt_file().write_text("")  # created, but nothing more reached the disk
    assert scoring.main(arguments) == 2
    assert "runs only once" in capsys.readouterr().err


def test_of_two_runs_at_the_same_time_only_one_scores(
    tmp_path, monkeypatch, ready, old_code, projects
):
    """Both pass every check and download. Then they wait for each other before scoring."""
    arguments = ready(thirty())
    both, scored = Barrier(2, timeout=30), []
    reserve, score = scoring.reserve, scoring.score

    def together(details):
        both.wait()
        return reserve(details)

    def counted(*args):
        scored.append(1)
        return score(*args)

    monkeypatch.setattr(scoring, "reserve", together)
    monkeypatch.setattr(scoring, "score", counted)
    tries = [another_try(tmp_path, arguments, number) for number in (1, 2)]
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(scoring.main, tries)) == [0, 2]
    assert scored == [1]
    assert status(tmp_path) == "finished"


# Links inside an archive.


def link(name: str, target: str, kind: bytes = tarfile.SYMTYPE) -> tarfile.TarInfo:
    member = tarfile.TarInfo(f"top/{name}")
    member.type, member.linkname = kind, target
    return member


def get(tmp_path, monkeypatch, *links: tarfile.TarInfo) -> Path:
    """Run fetch() on a made-up project with these links."""
    content = io.BytesIO()
    with tarfile.open(fileobj=content, mode="w:gz") as tar:
        for name, text in {"app/client.py": APP, "tests/test_client.py": FAKE}.items():
            member = tarfile.TarInfo(f"top/{name}")
            member.size = len(text.encode())
            tar.addfile(member, io.BytesIO(text.encode()))
        for member in links:
            tar.addfile(member)
    archive = content.getvalue()
    monkeypatch.setattr(scoring.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(archive))
    source = scoring.Source(url="https://example.com/a", sha256=scoring.sha256(archive))
    return scoring.fetch("p01", source, tmp_path)


def test_a_link_out_of_the_project_is_left_out_and_the_rest_is_kept(tmp_path, monkeypatch):
    links = [
        link("app/abs.py", "/etc/hosts"),
        link("app/out.py", "../../../x"),
        link("etc", "/etc"),
    ]
    folder = get(tmp_path, monkeypatch, *links, link("app/inside.py", "client.py"))
    names = sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*.py"))
    assert names == ["app/client.py", "app/inside.py", "tests/test_client.py"]
    assert not (folder / "etc").is_symlink()


@pytest.mark.parametrize(
    ("member", "error"),
    [
        (link("app/hard.py", "/etc/hosts", tarfile.LNKTYPE), tarfile.AbsoluteLinkError),
        (link("../../up.py", "client.py"), tarfile.OutsideDestinationError),
        (link("pipe", "", tarfile.FIFOTYPE), tarfile.SpecialFileError),
    ],
)
def test_everything_else_that_is_unsafe_is_still_refused(tmp_path, monkeypatch, member, error):
    with pytest.raises(error):
        get(tmp_path, monkeypatch, member)


def test_another_archive_is_refused_before_it_is_opened(tmp_path, monkeypatch):
    monkeypatch.setattr(scoring.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(b"x"))
    monkeypatch.setattr(scoring.tarfile, "open", never)
    source = scoring.Source(url="https://example.com/a", sha256="0" * 64)
    with pytest.raises(ValueError, match="not the expected archive"):
        scoring.fetch("p01", source, tmp_path)


@pytest.fixture
def points(tmp_path):
    """The points of a folder, with the exact old detector and the frozen sorter."""
    old_file = tmp_path / "old" / "src" / "auditor" / "discover" / "detector.py"
    old_file.parent.mkdir(parents=True)
    old_file.write_bytes(OLD_CODE)
    rule = scoring.Rule.model_validate_json((ROOT / scoring.RULES["merge_commit_sha"]).read_bytes())
    return lambda folder: scoring.observe(folder, rule, old_file)


NOTHING = {scoring.PLAIN: 0, scoring.OLD: 0, scoring.NEW: 0}
EVERYTHING = {scoring.PLAIN: 0, scoring.OLD: 1, scoring.NEW: 4}


def test_no_method_reads_a_symbolic_link(tmp_path, points):
    """So leaving such a link out does not change the points."""
    outside, project = tmp_path / "outside", tmp_path / "project"
    for folder in (outside / "more", project / "app", project / "tests"):
        folder.mkdir(parents=True)
    (outside / "more" / "client.py").write_text(APP)
    (outside / "requirements.txt").write_text("githubkit==0.15.0\n")
    (project / "app" / "small.py").write_text("import githubkit\n")
    (project / "tests" / "test_client.py").write_text(FAKE)
    assert points(project) == NOTHING
    (project / "app" / "client.py").symlink_to(outside / "more" / "client.py")
    (project / "more").symlink_to(outside / "more")
    (project / "requirements.txt").symlink_to(outside / "requirements.txt")
    assert points(project) == NOTHING


def test_a_pyvenv_link_does_change_the_points(tmp_path, points):
    """The one exception: the check for this name follows the link and skips the folder."""
    (tmp_path / "outside").write_text("x")
    project = tmp_path / "project"
    for name, text in {"app/client.py": APP, "tests/test_client.py": FAKE}.items():
        (project / name).parent.mkdir(parents=True)
        (project / name).write_text(text)
    assert points(project) == EVERYTHING
    (project / "app" / "pyvenv.cfg").symlink_to(tmp_path / "outside")
    assert points(project) == NOTHING


@pytest.mark.parametrize(
    "links",
    [
        [link("app/pyvenv.cfg", "/etc/hosts")],
        [link("app/pyvenv.cfg", "../../../x")],
        [link("app/PyVenv.cfg", "/etc/hosts")],  # the same name on a Mac
        [link("other", "/etc/hosts"), link("app/pyvenv.cfg", "../other")],  # through another link
        [link("app/pyvenv.cfg", "../etc/hosts"), link("etc", "/etc")],
    ],
)
def test_a_project_is_refused_when_a_pyvenv_link_could_change_the_points(
    tmp_path, monkeypatch, links
):
    with pytest.raises(scoring.VenvLinkError):
        get(tmp_path, monkeypatch, *links)


def test_a_pyvenv_link_is_fine_when_nothing_was_left_out(tmp_path, monkeypatch):
    folder = get(tmp_path, monkeypatch, link("app/pyvenv.cfg", "client.py"))
    assert (folder / "app" / "pyvenv.cfg").exists()


def test_a_saved_virtual_environment_is_still_skipped(tmp_path, monkeypatch, points):
    """Its pyvenv.cfg is a file, and only its python is a link out of the project."""
    config = tarfile.TarInfo("top/app/pyvenv.cfg")
    folder = get(tmp_path, monkeypatch, config, link("app/bin/python", "/usr/bin/python3"))
    assert (folder / "app" / "pyvenv.cfg").is_file()
    assert points(folder) == NOTHING


def test_a_link_that_is_left_out_keeps_the_points(tmp_path, monkeypatch, points):
    folder = get(tmp_path, monkeypatch, link("app/abs.py", "/etc/hosts"), link("etc", "/etc"))
    assert points(folder) == EVERYTHING
