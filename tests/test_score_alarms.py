"""Checks on evaluation/score_alarms.py. Made-up data only: no real test case is used."""

import hashlib
import importlib.util
import io
import json
import os
import tarfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "score_alarms", ROOT / "evaluation" / "score_alarms.py"
)
scoring = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scoring)

COMMIT = "f" * 40
VERSION = 'HEADERS = {"X-GitHub-Api-Version": "2026-03-10"}\n'
READS = {
    "merge_commit_sha": 'def f(get):\n    return get("/repos/o/r/pulls/1")["merge_commit_sha"]\n',
    "assignee": 'def f(get):\n    return get("/repos/o/r/issues/1")["assignee"]\n',
}


def case(number: int, field: str, label: str) -> dict:
    return {
        "repository": f"example/p{number}",
        "commit": f"{number:040d}",
        "archive_url": f"https://codeload.github.com/example/p{number}/tar.gz/{number:040d}",
        "archive_sha256": f"{number:064d}",
        "field": field,
        "label": label,
        "checked_by_owner": label != "harmless",
    } | ({"change": "crash"} if label == "confirmed" else {})


def labels(confirmed: int = 8, lead: int = 1) -> dict:
    """30 cases: first the confirmed ones, then the leads. The rest are harmless."""
    cases = []
    for number in range(30):
        label = "confirmed" if number < confirmed else "harmless"
        if confirmed <= number < confirmed + lead:
            label = "lead"
        cases.append(case(number, "merge_commit_sha" if number < 20 else "assignee", label))
    for harmless in [c for c in scoring.once.shuffled(cases) if c["label"] == "harmless"][:5]:
        harmless["checked_by_owner"] = True
    walk = {"projects": 700, "left_out": 1, "too_large": 30, "not_unpacked": 2}
    return {
        "commit": COMMIT,
        "walk": {**walk, "gone": 3, "read": 664, "no_alert": 630},
        "cases": cases,
    }


@pytest.fixture
def ready(tmp_path, monkeypatch):
    """A labels file that would be accepted, and no result yet. Git's answers are made up."""
    file = tmp_path / "test-3.json"
    monkeypatch.setattr(scoring, "PUBLIC", tmp_path / "detection-3.md")
    monkeypatch.setattr(scoring, "FREEZE_COMMIT", COMMIT)
    monkeypatch.setattr(scoring.once, "ATTEMPTS", tmp_path / "attempts")
    monkeypatch.setattr(scoring.screen, "PYTHON", scoring.platform.python_version())
    # The frozen files may change after the real test. Other tests check them until then.
    monkeypatch.setattr(scoring.screen, "FROZEN", {})
    answers = {
        "status": (0, b""),
        "--show-toplevel": (0, str(ROOT).encode()),
        "HEAD": (0, b"c" * 40 + b"\n"),
    }

    def git(*args):
        code, out = answers[args[-1] if args[0] == "rev-parse" else args[0]]
        return scoring.once.subprocess.CompletedProcess(args, code, stdout=out)

    monkeypatch.setattr(scoring.once, "git", git)

    def write(data: dict) -> list[str]:
        file.write_text(json.dumps(data))
        digest = hashlib.sha256(file.read_bytes()).hexdigest()
        monkeypatch.setattr(scoring, "LABELS_SHA256", digest)
        return ["--labels", str(file), "--cache", str(tmp_path / "cache")]

    write.git = answers
    return write


@pytest.fixture
def projects(monkeypatch):
    """Made-up projects. From number 20 on, the version is in an unrelated file."""
    monkeypatch.setattr(scoring, "ProcessPoolExecutor", ThreadPoolExecutor)

    def fetch(name, source, cache, saved=None):
        folder, number = cache / name, int(source.sha256)
        field = "merge_commit_sha" if number < 20 else "assignee"
        files = {"tests/test_a.py": f'FAKE = {{"{field}": 1}}\n'}
        if number < 20:
            files["app/client.py"] = VERSION + READS[field]
        else:
            files |= {"app/client.py": READS[field], "tools/board.py": VERSION}
        for path, text in files.items():
            (folder / path).parent.mkdir(parents=True, exist_ok=True)
            (folder / path).write_text(text)
        return folder

    monkeypatch.setattr(scoring, "fetch", fetch)


def never(*args, **kwargs):
    raise AssertionError("must stop before this")


def status(tmp_path) -> str:
    (attempt,) = (tmp_path / "attempts").iterdir()
    assert attempt.name.startswith("third-test-")
    return json.loads(attempt.read_text())["status"]


def another_try(tmp_path, number: int) -> list[str]:
    """The same labels in another folder, with a new cache, so no result is in the way."""
    folder = tmp_path / f"try{number}"
    folder.mkdir()
    (folder / "copy.json").write_bytes((tmp_path / "test-3.json").read_bytes())
    return ["--labels", str(folder / "copy.json"), "--cache", str(folder / "cache")]


# Downloading and unpacking.


def packed(tmp_path, *entries: tuple[str, str, str]):
    """An archive like GitHub's. Each entry is a name, "file" or "link", and its text or target."""
    path = tmp_path / "made-up.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        for name, kind, text in entries:
            member = tarfile.TarInfo(f"top/{name}")
            if kind == "link":
                member.type, member.linkname = tarfile.SYMTYPE, text
                tar.addfile(member)
            else:
                member.size = len(text)
                tar.addfile(member, io.BytesIO(text.encode()))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    (tmp_path / "cache").mkdir()
    return scoring.Source.model_construct(url=path.as_uri(), sha256=digest)


def test_the_limit_is_the_one_of_the_collection():
    assert scoring.LARGEST == 500_000_000


def test_exactly_the_limit_is_allowed_and_one_byte_more_is_not(tmp_path, monkeypatch):
    source = packed(tmp_path, ("a.py", "file", "x" * 600), ("b.py", "file", "y" * 400))
    monkeypatch.setattr(scoring, "LARGEST", 1000)
    top = scoring.fetch("p01", source, tmp_path / "cache")
    assert sorted(path.name for path in top.iterdir()) == ["a.py", "b.py"]
    monkeypatch.setattr(scoring, "LARGEST", 999)
    with pytest.raises(scoring.archives.TooLarge):
        scoring.fetch("p02", source, tmp_path / "cache")
    assert not (tmp_path / "cache" / "p02" / "top" / "b.py").exists()


def test_a_download_stops_at_the_limit_and_is_never_unpacked(tmp_path, monkeypatch):
    source = packed(tmp_path, ("a.py", "file", "x = 1"))
    monkeypatch.setattr(scoring, "LARGEST", Path(tmp_path / "made-up.tar.gz").stat().st_size - 1)
    with pytest.raises(scoring.archives.TooLarge):
        scoring.fetch("p01", source, tmp_path / "cache")
    assert list((tmp_path / "cache").iterdir()) == []


def test_another_archive_is_never_unpacked(tmp_path):
    source = packed(tmp_path, ("a.py", "file", "x = 1"))
    other = source.model_copy(update={"sha256": "0" * 64})
    with pytest.raises(scoring.archives.ArchiveError):
        scoring.fetch("p01", other, tmp_path / "cache")
    assert list((tmp_path / "cache").iterdir()) == []


def save_copy(tmp_path, source, content: bytes | None = None) -> Path:
    """A folder with one saved archive, the right one or another content."""
    saved = tmp_path / "saved"
    saved.mkdir(exist_ok=True)
    content = content or (tmp_path / "made-up.tar.gz").read_bytes()
    (saved / f"{source.sha256}.tar.gz").write_bytes(content)
    return saved


def test_a_saved_copy_is_used_instead_of_a_download(tmp_path, monkeypatch):
    source = packed(tmp_path, ("a.py", "file", "x = 1"))
    saved = save_copy(tmp_path, source)
    monkeypatch.setattr(scoring.archives, "download", never)
    top = scoring.fetch("p01", source, tmp_path / "cache", saved)
    assert (top / "a.py").read_text() == "x = 1"
    monkeypatch.setattr(scoring, "LARGEST", 4)
    with pytest.raises(scoring.archives.TooLarge):
        scoring.fetch("p02", source, tmp_path / "cache", saved)


def test_a_wrong_copy_is_refused_and_not_replaced_by_a_download(tmp_path, monkeypatch):
    source = packed(tmp_path, ("a.py", "file", "x = 1"))
    saved = save_copy(tmp_path, source, b"something else")
    monkeypatch.setattr(scoring.archives, "download", never)
    with pytest.raises(scoring.archives.ArchiveError):
        scoring.fetch("p01", source, tmp_path / "cache", saved)
    assert list((tmp_path / "cache").iterdir()) == []


@pytest.mark.parametrize("kind", ["pipe", "link", "link to a device", "broken link", "folder"])
def test_a_copy_that_is_not_a_real_file_stops_the_run_at_once(
    tmp_path, monkeypatch, capsys, ready, kind
):
    saved = tmp_path / "saved"
    saved.mkdir()
    data = labels()
    path = saved / f"{data['cases'][0]['archive_sha256']}.tar.gz"
    if kind == "pipe":
        os.mkfifo(path)
    elif kind == "folder":
        path.mkdir()
    else:
        (tmp_path / "real").write_bytes(b"x")
        targets = {"link": tmp_path / "real", "link to a device": Path("/dev/zero")}
        path.symlink_to(targets.get(kind, tmp_path / "nothing"))
    asked = []

    def download(url, *args):
        asked.append(url)
        raise scoring.archives.ArchiveError

    monkeypatch.setattr(scoring.archives, "download", download)
    assert scoring.main([*ready(data), "--saved", str(saved)]) == 3
    assert "stopped before scoring" in capsys.readouterr().err
    assert len(asked) == 29
    assert data["cases"][0]["archive_url"] not in asked
    assert not (tmp_path / "attempts").exists()


def test_a_copy_that_is_swapped_after_the_first_check_is_refused(tmp_path, monkeypatch):
    os.mkfifo(tmp_path / "pipe")
    monkeypatch.setattr(scoring.os, "lstat", lambda path: os.stat(ROOT / "README.md"))
    with pytest.raises(scoring.archives.ArchiveError, match="real file"):
        scoring.open_copy(tmp_path / "pipe")


def test_without_a_copy_the_archive_is_downloaded(tmp_path):
    source = packed(tmp_path, ("a.py", "file", "x = 1"))
    (tmp_path / "saved").mkdir()
    top = scoring.fetch("p01", source, tmp_path / "cache", tmp_path / "saved")
    assert (top / "a.py").exists()


def test_a_whole_run_with_saved_copies_downloads_nothing(tmp_path, monkeypatch, capsys, ready):
    monkeypatch.setattr(scoring, "ProcessPoolExecutor", ThreadPoolExecutor)
    monkeypatch.setattr(scoring.archives, "download", never)
    data = labels()
    (tmp_path / "saved").mkdir()
    for number, one in enumerate(data["cases"]):
        app = VERSION + READS[one["field"]] + f"# {number}\n"
        test = f'FAKE = {{"{one["field"]}": 1}}\n'
        (tmp_path / str(number)).mkdir()
        entries = [("app/client.py", "file", app), ("tests/test_a.py", "file", test)]
        source = packed(tmp_path / str(number), *entries)
        archive = tmp_path / str(number) / "made-up.tar.gz"
        archive.rename(tmp_path / "saved" / f"{source.sha256}.tar.gz")
        one["archive_sha256"] = source.sha256
    arguments = [*ready(data), "--saved", str(tmp_path / "saved")]
    assert scoring.main(arguments) == 0
    assert "0 of 8 | 0 of 21" in capsys.readouterr().out
    assert status(tmp_path) == "finished"


def test_the_folder_with_copies_must_exist_and_be_outside(tmp_path, monkeypatch, capsys, ready):
    arguments = ready(labels())
    assert scoring.main([*arguments, "--saved", str(tmp_path / "nothing")]) == 2
    assert "the folder with the saved archives does not exist" in capsys.readouterr().err
    assert scoring.main([*arguments, "--saved", str(ROOT / "evaluation")]) == 2
    assert "must be outside this folder" in capsys.readouterr().err


def test_links_are_handled_as_in_the_collection(tmp_path):
    """The collection used the second test's own fetch()."""
    second = scoring.load("score_sorting")
    entries = [("a.py", "file", "x"), ("in", "link", "a.py"), ("out", "link", "../../secret")]
    source = packed(tmp_path, *entries)
    kept = []
    for name, fetch in (("p01", scoring.fetch), ("p02", second.fetch)):
        top = fetch(name, source, tmp_path / "cache")
        kept.append(sorted((path.name, path.is_symlink()) for path in top.iterdir()))
    assert kept[0] == kept[1] == [("a.py", False), ("in", True)]


@pytest.mark.parametrize("target", ["a.py", "../../secret"])
def test_a_link_that_could_change_what_is_read_is_refused(tmp_path, target):
    entries = [("a.py", "file", "x"), ("out", "link", "/secret"), ("e/pyvenv.cfg", "link", target)]
    source = packed(tmp_path, *entries)
    with pytest.raises(scoring.once.VenvLinkError):
        scoring.fetch("p01", source, tmp_path / "cache")


def test_a_project_over_the_limit_stops_the_run_before_scoring(
    tmp_path, monkeypatch, capsys, ready
):
    source = packed(tmp_path, ("a.py", "file", "x" * 1000))
    data = labels()
    monkeypatch.setattr(scoring, "LARGEST", 999)
    monkeypatch.setattr(scoring, "is_likely", never)
    download = scoring.archives.download
    monkeypatch.setattr(
        scoring.archives,
        "download",
        lambda url, target, wanted, limit: download(source.url, target, source.sha256, limit),
    )
    arguments = [*ready(data)[:3], str(tmp_path / "empty")]
    assert scoring.main(arguments) == 3
    assert "stopped before scoring (30 x TooLarge)" in capsys.readouterr().err
    assert not (tmp_path / "attempts").exists()


# When a run is refused.


@pytest.mark.parametrize(
    ("reason", "message"),
    [
        ("labels", "LABELS_SHA256 is not set"),
        ("commit", "FREEZE_COMMIT is not set"),
        ("python", "Python is"),
        ("detector", "not the frozen file"),
        ("changes", "not committed"),
        ("status fails", "could not say if this copy has changes"),
        ("not a checkout", "not a checkout"),
        ("another checkout", "not a checkout"),
        ("no commit", "could not name the commit"),
        ("half a commit", "could not name the commit"),
        ("inside", "must be outside this folder"),
    ],
)
def test_a_refused_run_never_opens_the_labels(
    tmp_path, monkeypatch, capsys, ready, reason, message
):
    arguments = ready(labels())
    if reason == "labels":
        monkeypatch.setattr(scoring, "LABELS_SHA256", None)
    elif reason == "commit":
        monkeypatch.setattr(scoring, "FREEZE_COMMIT", None)
    elif reason == "python":
        monkeypatch.setattr(scoring.screen, "PYTHON", "3.0.0")
    elif reason == "detector":
        frozen = {"src/auditor/discover/detector.py": "0" * 64}
        monkeypatch.setattr(scoring.screen, "FROZEN", frozen)
    elif reason == "changes":
        ready.git["status"] = (0, b" M a.py")
    elif reason == "status fails":
        ready.git["status"] = (128, b"")
    elif reason == "not a checkout":
        ready.git |= dict.fromkeys(ready.git, (128, b""))
    elif reason == "another checkout":
        ready.git["--show-toplevel"] = (0, str(ROOT.parent).encode())
    elif reason == "no commit":
        ready.git["HEAD"] = (128, b"")
    elif reason == "half a commit":
        ready.git["HEAD"] = (0, b"c" * 7)
    else:
        monkeypatch.setattr(scoring, "ROOT", tmp_path)
    read = Path.read_bytes
    monkeypatch.setattr(
        Path, "read_bytes", lambda path: never() if path.name == "test-3.json" else read(path)
    )
    assert scoring.main(arguments) == 2
    assert message in capsys.readouterr().err


def test_a_folder_without_git_is_refused_by_the_real_git(tmp_path, monkeypatch):
    monkeypatch.setattr(scoring, "ROOT", tmp_path)
    monkeypatch.setattr(scoring.once, "ROOT", tmp_path)
    assert scoring.head() is None
    assert scoring.wrong_checkout() == ["this folder is not a checkout of the repository"]


def test_another_labels_file_is_refused(tmp_path, capsys, ready):
    arguments = ready(labels())
    (tmp_path / "test-3.json").write_text("{}")
    assert scoring.main(arguments) == 2
    assert "not the final labels file" in capsys.readouterr().err


def test_check_stops_before_any_download(tmp_path, monkeypatch, capsys, ready):
    monkeypatch.setattr(scoring, "fetch", never)
    assert scoring.main([*ready(labels()), "--check"]) == 0
    assert "ready" in capsys.readouterr().out
    assert not (tmp_path / "attempts").exists()
    assert not (tmp_path / "cache").exists()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"field": "rate"}, "more than"),
        ({"field": "assignee"}, "more than"),
        ({"repository": "https://github.com/example/p1"}, "not written as owner/name"),
        ({"archive_url": None}, "everything it needs"),
        ({"commit": "0" * 7}, "not a full id"),
        ({"commit": "0" * 41}, "not a full id"),
        ({"archive_sha256": "0" * 63 + "G"}, "no full sha256"),
        ({"archive_url": "https://codeload.github.com/a/b/tar.gz/main"}, "not the one of its"),
        ({"label": "maybe"}, "a label is unknown"),
        ({"change": "slow"}, "no known kind of change"),
        ({"label": "harmless"}, "another case has one"),
        ({"checked_by_owner": "yes"}, "every confirmed case and lead"),
    ],
)
def test_wrong_cases_are_refused(ready, change, message):
    data = labels()
    ready(data)
    assert scoring.wrong_labels(data) == []
    data["cases"][0] |= change
    assert any(message in problem for problem in scoring.wrong_labels(data))


def two_fields_of_one_project() -> dict:
    """The last case becomes the second field of the first case's project."""
    data = labels()
    first, last = data["cases"][0], data["cases"][-1]
    last |= {k: first[k] for k in ("repository", "commit", "archive_url", "archive_sha256")}
    for one in data["cases"]:
        one["checked_by_owner"] = True
    return data


def test_one_project_can_have_a_case_for_each_field(ready):
    data = two_fields_of_one_project()
    ready(data)
    assert scoring.wrong_labels(data) == []
    data["cases"][-1]["field"] = "merge_commit_sha"
    assert "a project has two cases of one field" in scoring.wrong_labels(data)


def test_both_fields_of_a_project_need_the_same_commit_and_archive(ready):
    data = two_fields_of_one_project()
    ready(data)
    first, last = data["cases"][0], data["cases"][-1]
    last["archive_sha256"] = "e" * 64
    assert scoring.wrong_labels(data) == ["a project has two commits or two archives"]
    last |= {"commit": "e" * 40, "repository": "Example/P0"}
    last["archive_url"] = scoring.ARCHIVE.format(**last)
    assert scoring.wrong_labels(data) == ["a project has two commits or two archives"]
    last["archive_sha256"] = first["archive_sha256"]
    assert "a project has two commits or two archives" in scoring.wrong_labels(data)


def test_a_commit_id_can_have_64_characters(ready):
    data = labels()
    ready(data)
    case = data["cases"][0]
    case["commit"] = "a" * 64
    case["archive_url"] = scoring.ARCHIVE.format(**case)
    assert scoring.wrong_labels(data) == []


def test_two_projects_cannot_share_an_archive(ready):
    data = labels()
    ready(data)
    data["cases"][1]["archive_sha256"] = data["cases"][0]["archive_sha256"]
    assert scoring.wrong_labels(data) == [
        "two cases share an archive, but not the project and the commit"
    ]


@pytest.mark.parametrize("data", [[], {}, {"commit": COMMIT, "walk": {}, "cases": [1]}])
def test_a_file_with_another_form_is_refused(data):
    assert len(scoring.wrong_labels(data)) == 1


def test_wrong_sources_stop_the_run_before_any_download(monkeypatch, capsys, ready):
    data = labels()
    del data["cases"][0]["archive_sha256"]
    monkeypatch.setattr(scoring, "fetch", never)
    assert scoring.main(ready(data)) == 2
    assert "everything it needs" in capsys.readouterr().err


def change(what: str, ready, monkeypatch) -> None:
    """Change the made-up copy of the repository, as another session could."""
    if what == "a file":
        ready.git["status"] = (0, b" M a.py")
    elif what == "the commit":  # a clean switch to another commit
        ready.git["HEAD"] = (0, b"d" * 40)
    else:
        frozen = {"src/auditor/discover/detector.py": "0" * 64}
        monkeypatch.setattr(scoring.screen, "FROZEN", frozen)


@pytest.mark.parametrize("what", ["a file", "the commit", "the detector"])
@pytest.mark.parametrize(
    ("step", "message"),
    [("fetch", "changed during the downloads"), ("has_alert", "changed before scoring")],
)
def test_a_copy_that_changes_before_scoring_is_refused_and_can_be_tried_again(
    tmp_path, monkeypatch, capsys, ready, projects, step, message, what
):
    arguments = ready(labels())
    works, score = getattr(scoring, step), scoring.is_likely

    def changes(*args):
        change(what, ready, monkeypatch)
        return works(*args)

    monkeypatch.setattr(scoring, step, changes)
    monkeypatch.setattr(scoring, "is_likely", never)
    assert scoring.main(arguments) == 2
    assert message in capsys.readouterr().err
    assert not (tmp_path / "attempts").exists()

    ready.git |= {"status": (0, b""), "HEAD": (0, b"c" * 40)}
    monkeypatch.setattr(scoring.screen, "FROZEN", {})
    monkeypatch.setattr(scoring, step, works)
    monkeypatch.setattr(scoring, "is_likely", score)
    assert scoring.main(another_try(tmp_path, 1)) == 0


@pytest.mark.parametrize("what", ["a file", "the commit", "the detector"])
def test_code_that_changes_during_scoring_gives_no_result(
    tmp_path, monkeypatch, ready, projects, what
):
    arguments, works = ready(labels()), scoring.is_likely

    def changes(*args):
        change(what, ready, monkeypatch)
        return works(*args)

    monkeypatch.setattr(scoring, "is_likely", changes)
    with pytest.raises(RuntimeError, match="not a result"):
        scoring.main(arguments)
    assert not scoring.PUBLIC.exists()
    assert not (tmp_path / "detection-3-private.json").exists()
    assert status(tmp_path) == "failed after scoring started: RuntimeError"


def test_the_first_five_harmless_cases_must_be_checked(ready):
    data = labels()
    ready(data)
    harmless = [c for c in scoring.once.shuffled(data["cases"]) if c["label"] == "harmless"]
    harmless[0]["checked_by_owner"], harmless[5]["checked_by_owner"] = False, True
    assert "first 5 harmless" in scoring.wrong_labels(data)[0]


def test_cases_found_with_another_commit_are_refused(ready):
    data = labels() | {"commit": "e" * 40}
    ready(data)
    assert scoring.wrong_labels(data) == [
        "the cases were not found at the commit that froze the rules"
    ]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"read": 660}, "do not add up"),
        ({"gone": 0}, "do not add up"),
        ({"no_alert": 650}, "more projects than it read"),
        ({"read": 2000, "projects": 2033}, "went past 2000"),
        ({"read": "667"}, "exactly the counts"),
        ({"seen": 1}, "exactly the counts"),
    ],
)
def test_a_walk_that_does_not_add_up_is_refused(change, message):
    data = labels()
    assert scoring.wrong_walk(data["walk"], data["cases"]) == []
    problems = scoring.wrong_walk(data["walk"] | change, data["cases"])
    assert any(message in problem for problem in problems)


def test_fewer_cases_are_allowed_only_when_the_walk_reached_its_end():
    data = labels()
    fewer = data["cases"][:-1]
    assert "stopped early" in scoring.wrong_walk(data["walk"], fewer)[0]
    end = data["walk"] | {"projects": 2000, "read": 1964}
    assert scoring.wrong_walk(end, fewer) == []


# The pass mark.


def rows(**counts: tuple[int, int]) -> list[dict]:
    """For each label: how many cases moved down, and how many stayed."""
    return [
        {"field": "assignee", "label": label, "change": None, "likely": likely}
        for label, (down, stayed) in counts.items()
        for likely in [False] * down + [True] * stayed
    ]


@pytest.mark.parametrize(
    ("confirmed", "harmless", "expected"),
    [
        ((0, 9), (7, 14), "passed"),  # exactly 1 in 3
        ((0, 9), (6, 15), "not passed"),
        ((1, 8), (21, 0), "not passed"),
        ((1, 2), (5, 5), "not passed"),  # a small sample does not excuse it
        ((0, 4), (10, 0), "too small to tell"),
        ((0, 9), (9, 0), "too small to tell"),
        ((0, 9), (0, 9), "too small to tell"),
        ((0, 5), (4, 6), "passed"),
    ],
)
def test_the_verdict_is_the_first_line_that_fits(confirmed, harmless, expected):
    assert scoring.verdict(rows(confirmed=confirmed, harmless=harmless)) == expected


def test_leads_are_shown_and_never_decide():
    data = rows(confirmed=(0, 9), harmless=(7, 14))
    assert scoring.verdict(data + rows(lead=(5, 0))) == "passed"
    assert "| All | 0 of 9 | 7 of 21 | 5 of 5 | 9 of 30 | 9 of 23 |" in (
        scoring.results_table(data + rows(lead=(5, 0)))
    )


# A whole run.


def test_a_whole_run_on_made_up_projects(tmp_path, capsys, ready, projects):
    assert scoring.main(ready(labels())) == 0
    text = capsys.readouterr().out
    assert text.strip() == scoring.PUBLIC.read_text().strip()
    assert "**Result: passed.**" in text
    assert "- Cases: 8 confirmed, 1 leads, 21 harmless." in text
    assert "| All | 0 of 8 | 10 of 21 | 0 of 1 | 8 of 29 | 8 of 19 |" in text
    assert "| `assignee` | 0 of 0 | 10 of 10 | 0 of 0 | 0 of 10 | 0 of 0 |" in text
    assert "crash 8, different result 0" in text
    assert "2 could not be unpacked, 3 gone from GitHub, 664 read." in text
    assert "It does not count single alarms" in text
    assert "example/p" not in text
    assert len(json.loads((tmp_path / "detection-3-private.json").read_text())) == 30
    assert status(tmp_path) == "finished"
    scoring.PUBLIC.unlink()
    assert scoring.main(another_try(tmp_path, 1)) == 2
    assert "runs only once" in capsys.readouterr().err


def test_a_confirmed_case_in_the_second_group_fails_the_test(capsys, ready, projects):
    data = labels()
    last = data["cases"][-1]
    last |= {"label": "confirmed", "change": "slower fallback", "checked_by_owner": True}
    for harmless in [c for c in scoring.once.shuffled(data["cases"]) if c["label"] == "harmless"]:
        harmless["checked_by_owner"] = True
    assert scoring.main(ready(data)) == 0
    text = capsys.readouterr().out
    assert "**Result: not passed.** The check is taken out" in text
    assert "| All | 1 of 9 |" in text


def test_a_failed_download_or_a_case_without_an_alert_can_be_tried_again(
    tmp_path, monkeypatch, capsys, ready, projects
):
    arguments, works = ready(labels()), scoring.fetch

    def fails(name, *args):
        raise OSError("https://example.com/secret-name")

    monkeypatch.setattr(scoring, "is_likely", never)
    monkeypatch.setattr(scoring, "fetch", fails)
    assert scoring.main(arguments) == 3

    def empties(name, *args):
        folder = works(name, *args)
        if name == "p02":
            (folder / "tests" / "test_a.py").write_text("")
        return folder

    monkeypatch.setattr(scoring, "fetch", empties)
    assert scoring.main(another_try(tmp_path, 1)) == 3
    errors = capsys.readouterr().err
    assert "stopped before scoring (30 x OSError)" in errors
    assert "1 cases have no alert" in errors
    assert "secret-name" not in errors
    assert not (tmp_path / "attempts").exists()


@pytest.mark.parametrize("error", [RuntimeError, KeyboardInterrupt])
@pytest.mark.parametrize("where", ["is_likely", "report"])
def test_after_scoring_starts_a_failure_blocks_every_new_try(
    tmp_path, monkeypatch, capsys, ready, projects, error, where
):
    arguments = ready(labels())

    def fails(*args):
        raise error

    monkeypatch.setattr(scoring, where, fails)
    with pytest.raises(error):
        scoring.main(arguments)
    assert status(tmp_path) == f"failed after scoring started: {error.__name__}"
    monkeypatch.setattr(scoring, "fetch", never)
    assert scoring.main(another_try(tmp_path, 1)) == 2
    assert "an attempt is in" in capsys.readouterr().err


def test_of_two_runs_at_the_same_time_only_one_scores(tmp_path, monkeypatch, ready, projects):
    ready(labels())
    both, reserve = Barrier(2, timeout=30), scoring.once.reserve

    def together(details):
        both.wait()
        return reserve(details)

    monkeypatch.setattr(scoring.once, "reserve", together)
    tries = [another_try(tmp_path, number) for number in (1, 2)]
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(scoring.main, tries)) == [0, 2]
    assert status(tmp_path) == "finished"


def test_the_scorer_and_the_screen_use_the_same_rules():
    assert scoring.CASES.keys() == scoring.screen.RULES.keys()
