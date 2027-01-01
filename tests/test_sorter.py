import json
import os
from pathlib import Path

import pytest

from auditor.discover import detector, sorter
from auditor.replay.case import Source, fetch

ROOT = Path(__file__).resolve().parents[1]
RULES = {rule.id: rule for rule in detector.load_rules(detector.RULES)}
MERGE = RULES["github-2026-03-10-pull-merge-commit-sha"]

READ = 'def sha(get, n):\n    return get(f"/repos/o/r/pulls/{n}")["merge_commit_sha"]\n'
APP = 'VERSION = "2026-03-10"\n' + READ
NEW = "githubkit>=0.15.0\n"
KIT = "from githubkit import GitHub\n" + READ


def found(root: Path, files: dict[str, str], *changes: str, rule=MERGE) -> dict[str, bool]:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    return sorter.signals(root, detector.read_project(root), rule, changes)


def test_todays_signals_are_the_detectors_three(tmp_path):
    assert found(tmp_path, {"app/a.py": APP}) == {"version": True, "read": True, "route": True}


def test_a_missing_signal_lowers_the_points_and_never_drops_the_case(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app/a.py").write_text("X = 1\n")
    assert sorter.points(tmp_path, detector.read_project(tmp_path), MERGE) == 0


def test_route_files_agrees_with_the_detectors_routes(tmp_path):
    text = 'A = "/repos/o/r/pulls/1"\nB = "pulls?page=1"\nC = "pulls_total"\n'
    found(tmp_path, {"app/a.py": text, "app/b.json": '{"u": "x/issues"}', "app/c.py": "pulls = 1"})
    project = detector.read_project(tmp_path)
    segments = {"pulls", "issues"}
    expected = {hit.path for segment in segments for hit in detector.routes(project, segment)}
    assert sorter.route_files(project, segments) == expected == {"app/a.py", "app/b.json"}


def test_tests_give_no_points(tmp_path):
    assert not any(found(tmp_path, {"tests/test_a.py": APP}, *sorter.CHANGES).values())


def test_an_unknown_change_is_refused(tmp_path):
    with pytest.raises(ValueError, match="unknown changes"):
        found(tmp_path, {"app/a.py": APP}, "typo")


# The version inside longer text.


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ('H = ["-H", "X-GitHub-Api-Version: 2026-03-10"]', True),
        ('H = "x-github-api-version=2026-03-10"', True),
        ('H = \'{"X-GitHub-Api-Version": "2026-03-10"}\'', True),
        ('H = "X-GitHub-Api-Version: 2022-11-28"', False),
        ('"""Not moved to 2026-03-10 yet."""', False),
        ('"""X-GitHub-Api-Version stays old. Not moved to 2026-03-10 yet."""', False),
        ("# X-GitHub-Api-Version: 2026-03-10", False),
        ('H = "curl -H X-GitHub-Api-Version:2026-03-10 https://api.github.com"', True),
        ('H = "GET / HTTP/1.1\\n  X-GitHub-Api-Version: 2026-03-10"', True),
        ('"""Do not use X-GitHub-Api-Version: 2026-03-10; production uses the old API."""', False),
        ('"""Old notes.\n\nX-GitHub-Api-Version: 2026-03-10\n"""', False),
        ('M = "Do not use X-GitHub-Api-Version: 2026-03-10; production uses the old API."', False),
    ],
)
def test_version_inside_longer_text(tmp_path, line, expected):
    files = {"app/a.py": f"{line}\n{READ}"}
    assert found(tmp_path, files)["version"] is False
    assert found(tmp_path, files, sorter.VERSION_IN_TEXT)["version"] is expected


# The version set by a library.


@pytest.mark.parametrize(
    ("name", "content", "expected"),
    [
        ("requirements.txt", "githubkit==0.15.0\n", True),
        ("requirements.txt", "githubkit==0.14.7\n", False),
        ("requirements.txt", "githubkit\n", False),
        ("requirements.txt", "githubkit>=0.14\n", False),
        ("requirements.txt", "githubkit[auth-app] >= 0.15, < 1\n", True),
        ("requirements.txt", "githubkit<0.15\n", False),
        ("requirements.txt", "# githubkit==0.15.0\n", False),
        ("requirements.txt", "githubkit-schemas==26.5.7\n", False),
        ("requirements-dev.txt", "githubkit~=0.16.1\n", True),
        ("pyproject.toml", '[project]\ndependencies = ["githubkit>=0.15.2"]\n', True),
        ("pyproject.toml", '[tool.poetry.dependencies]\ngithubkit = "^0.15"\n', True),
        ("pyproject.toml", '[tool.poetry.dependencies]\ngithubkit = "0.14.7"\n', False),
        ("pyproject.toml", '[tool.poetry.dependencies]\ngithubkit = {version = "0.17.0"}\n', True),
        ("setup.py", 'setup(install_requires=["githubkit==0.18.0"])\n', True),
        ("uv.lock", '[[package]]\nname = "githubkit"\nversion = "0.15.5"\n', True),
        ("uv.lock", '[[package]]\nname = "githubkit"\nversion = "0.14.7"\n', False),
        ("requirements.txt", "githubkit==0.15.0rc1\n", False),
        ("requirements.txt", "githubkit>=0.15.0.dev1\n", False),
        ("requirements.txt", "githubkit==0.15.1rc1\n", True),
        ("requirements.txt", "githubkit==0.15.0.post1\n", True),
        ("pyproject.toml", '[tool.poetry.dependencies]\ngithubkit = "^0.15 || ^0.14"\n', False),
        ("pyproject.toml", '[tool.poetry.dependencies]\ngithubkit = "^0.15 || ^0.16"\n', True),
        ("poetry.lock", "not toml [", False),
    ],
)
def test_version_set_by_a_library(tmp_path, name, content, expected):
    files = {"app/a.py": KIT, name: content}
    assert found(tmp_path, files)["version"] is False
    assert found(tmp_path, files, sorter.LIBRARY_VERSION)["version"] is expected


def test_a_lock_file_wins_over_the_requirement(tmp_path):
    files = {
        "app/a.py": KIT,
        "requirements.txt": "githubkit>=0.15\n",
        "uv.lock": '[[package]]\nname = "githubkit"\nversion = "0.14.7"\n',
    }
    assert found(tmp_path, files, sorter.LIBRARY_VERSION)["version"] is False


def lock(*versions: str) -> str:
    return "".join(f'[[package]]\nname = "githubkit"\nversion = "{v}"\n' for v in versions)


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({"requirements.txt": "githubkit==0.14.7\n", "requirements-dev.txt": NEW}, False),
        ({"requirements.txt": "githubkit\n", "requirements-dev.txt": NEW}, False),
        ({"requirements.txt": "githubkit==0.16.0\n", "requirements-dev.txt": NEW}, True),
        ({"uv.lock": lock("0.14.7", "0.15.5")}, False),
        ({"uv.lock": lock("0.15.5", "0.16.0")}, True),
        ({"a/uv.lock": lock("0.15.5"), "b/poetry.lock": lock("0.14.7")}, False),
        ({"uv.lock": lock("0.15.5"), "requirements.txt": "githubkit>=0.14\n"}, True),
        ({"uv.lock": lock("0.15.5"), "requirements.txt": "githubkit==0.14.7\n"}, False),
        ({"uv.lock": "not a lock file [", "requirements.txt": NEW}, False),
        ({"uv.lock": '[[package]]\nname = "githubkit"\n', "requirements.txt": NEW}, False),
        ({"uv.lock": '[package]\nname = "githubkit"\n', "requirements.txt": NEW}, False),
    ],
)
def test_the_library_counts_only_when_no_file_allows_an_older_version(tmp_path, files, expected):
    assert (
        found(tmp_path, {"app/a.py": KIT, **files}, sorter.LIBRARY_VERSION)["version"] is expected
    )


@pytest.mark.parametrize(
    ("wanted", "expected"),
    [
        ("githubkit", True),
        ("githubkit>=0.14", True),
        ("githubkit>=0.14,<1  --hash=sha256:0a1b", True),
        ("githubkit==0.15.*", True),
        ("githubkit!=0.14.*", True),
        ("githubkit~=0.14", True),
        ("githubkit (>=0.14,<0.16)", True),
        ("githubkit<0.15", False),
        ("githubkit!=0.15.5", False),
        ("githubkit!=0.15.*", False),
        ("githubkit<=0.15.4", False),
        ("githubkit>0.15.5", False),
        ("githubkit>=0.14,<0.15", False),
        ("githubkit~=0.14.1", False),
        ("githubkit==0.14.*", False),
        ("githubkit (<0.15)", False),
        ("githubkit>=0.14,<what", False),
    ],
)
def test_a_requirement_that_rules_out_the_locked_version_gives_no_point(tmp_path, wanted, expected):
    files = {"app/a.py": KIT, "uv.lock": lock("0.15.5"), "requirements.txt": wanted + "\n"}
    assert found(tmp_path, files, sorter.LIBRARY_VERSION)["version"] is expected


@pytest.mark.parametrize(
    ("wanted", "expected"),
    [
        ('"^0.15"', True),
        ('"~0.15.1"', True),
        ('"0.15.5"', True),
        ('"^0.14 || ^0.15"', True),
        ('{git = "https://example.com/kit"}', True),
        ('"^0.14"', False),
        ('"~0.14"', False),
        ('"0.14.7"', False),
        ('{version = "<0.15"}', False),
    ],
)
def test_poetry_ranges_are_checked_against_the_lock_too(tmp_path, wanted, expected):
    project = f"[tool.poetry.dependencies]\ngithubkit = {wanted}\n"
    files = {"app/a.py": KIT, "poetry.lock": lock("0.15.5"), "pyproject.toml": project}
    assert found(tmp_path, files, sorter.LIBRARY_VERSION)["version"] is expected


def test_the_apps_own_version_wins_over_the_library(tmp_path):
    files = {"app/a.py": 'V = "2022-11-28"\n' + KIT, "requirements.txt": "githubkit==0.15.0\n"}
    assert found(tmp_path, files, sorter.LIBRARY_VERSION)["version"] is False


def test_the_app_must_import_the_library(tmp_path):
    files = {"app/a.py": READ, "requirements.txt": "githubkit==0.15.0\n"}
    assert found(tmp_path, files, sorter.LIBRARY_VERSION)["version"] is False


# The read is near the request.


def test_the_read_and_the_route_in_one_file_give_a_point(tmp_path):
    assert found(tmp_path, {"app/a.py": APP}, sorter.READ_NEAR_ROUTE)["read_near_route"]


def test_the_read_and_the_route_in_unrelated_files_give_no_point(tmp_path):
    files = {"app/a.py": 'URL = "/repos/o/r/pulls"\n', "app/b.py": 'X = row["merge_commit_sha"]\n'}
    signals = found(tmp_path, files, sorter.READ_NEAR_ROUTE)
    assert signals == {"version": False, "read": True, "route": True, "read_near_route": False}


# The 4 development cases, all real bugs. Downloads about 30 MB, so it runs only when asked.


@pytest.mark.skipif(os.environ.get("AUDITOR_DEV_CASES") != "1", reason="set AUDITOR_DEV_CASES=1")
@pytest.mark.parametrize(
    "case", ["plotroom-483", "croft-release-label", "bolens-codeql-publish", "arsi-native-merge"]
)
def test_each_change_keeps_todays_points_on_the_dev_cases(tmp_path, case):
    source = json.loads((ROOT / "cases" / case / "linux.json").read_text())["sources"]["base"]
    folder = fetch(case, Source(**source), tmp_path)
    project = detector.read_project(folder)
    for count in range(len(sorter.CHANGES) + 1):
        signals = sorter.signals(folder, project, MERGE, sorter.CHANGES[:count])
        print(case, count, signals)
        assert signals["version"] and signals["read"] and signals["route"]
