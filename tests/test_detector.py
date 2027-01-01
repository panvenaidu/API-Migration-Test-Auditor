import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from auditor import cli
from auditor.discover import detector
from auditor.replay.case import Source, fetch

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "discover"
RULES = detector.load_rules(ROOT / "rules" / "github")
MERGE = "github-2026-03-10-pull-merge-commit-sha"
RATE = "github-2026-03-10-rate-limit-rate"
REPOSITORY = "https://github.com/fixture/positive"
COMMIT = "a" * 40


def discover(folder: Path) -> list:
    return detector.detect(detector.read_project(folder), RULES, REPOSITORY, COMMIT)


def write(root: Path, files: dict[str, str | bytes]) -> Path:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content)
    return root


APP = (
    'VERSION = "2026-03-10"\n'
    "def merge_sha(get, number):\n"
    '    return get(f"/repos/o/r/pulls/{number}")["merge_commit_sha"]\n'
)


# The made-up fixtures behave as their README says.


@pytest.mark.parametrize(
    ("fixture", "merge", "rate"),
    [
        ("positive", 1, 0),
        ("old-version", 0, 0),
        ("app-only", 0, 0),
        ("comment-only", 0, 0),
        ("rate-word", 0, 0),
    ],
)
def test_each_fixture_gives_the_expected_candidates(fixture, merge, rate):
    candidates = discover(FIXTURES / fixture)
    assert sum(c.rule_id == MERGE for c in candidates) == merge
    assert sum(c.rule_id == RATE for c in candidates) == rate


def test_every_fixture_is_labelled_as_made_up():
    for folder in [FIXTURES, *(p for p in FIXTURES.iterdir() if p.is_dir())]:
        assert "made up" in (folder / "README.md").read_text().lower().replace("-", " ")


def test_the_positive_candidate_records_every_signal():
    (candidate,) = discover(FIXTURES / "positive")
    assert candidate.id == f"positive-{MERGE}-1"
    assert candidate.test_id == "tests/test_client.py::test_merge_sha_reads_the_pull"
    assert candidate.scenario == "current_version"
    assert candidate.observed_version == "2026-03-10"
    assert candidate.target_version is None
    assert [(loc.role, loc.path, loc.line) for loc in candidate.locations] == [
        ("mock", "tests/test_client.py", 7),
        ("version_header", "app/client.py", 3),
        ("field_read", "app/client.py", 9),
        ("test", "tests/test_client.py", 6),
    ]
    found = "App code asks for 2026-03-10 and reads merge_commit_sha, and this test's fake answer"
    assert candidate.reasons == [
        f"{found} still has it.",
        "App code also names the route part pulls at app/client.py:8.",
    ]
    assert candidate.coverage_gaps == [detector.STATIC_GAP]


def test_the_route_is_what_keeps_rate_as_a_word_from_alerting(tmp_path):
    """rate-word has the version, a .rate read and a {"rate": ...} mock. Only the route is missing."""
    shutil.copytree(FIXTURES / "rate-word", tmp_path, dirs_exist_ok=True)
    assert discover(tmp_path) == []
    write(tmp_path, {"app/limits.py": 'LIMITS = "/rate_limit"\n'})
    candidates = discover(tmp_path)
    assert {c.rule_id for c in candidates} == {RATE}
    assert sorted(c.locations[0].line for c in candidates) == [7, 9]


def test_the_baseline_alerts_on_any_test_line_with_the_word():
    def alerts(fixture):
        found = detector.baseline(detector.read_project(FIXTURES / fixture), RULES)
        return {rule_id for rule_id, hits in found.items() if hits}

    assert alerts("positive") == {MERGE}
    assert alerts("old-version") == {MERGE}
    assert alerts("app-only") == set()
    assert alerts("comment-only") == {MERGE}
    assert alerts("rate-word") == {RATE}


# Which files are read.


@pytest.mark.parametrize(
    ("path", "is_test"),
    [
        ("tests/test_a.py", True),
        ("src/test/helpers.py", True),
        ("app/fixtures/pull.json", True),
        ("test_client.py", True),
        ("pkg/client_test.py", True),
        ("conftest.py", True),
        ("app/client.py", False),
        ("app/testing.py", False),
        ("app/latest_tests.py", False),
        ("test_data.json", False),
    ],
)
def test_test_files_are_named_by_folder_or_file_name(path, is_test):
    assert detector.is_test_path(path) is is_test


def test_dependency_and_environment_folders_are_skipped(tmp_path):
    write(
        tmp_path,
        {
            "app/client.py": APP,
            ".github/bridge/api.py": "A = 1\n",
            ".git/hooks/x.py": "A = 1\n",
            "node_modules/pkg/x.json": "{}",
            "lib/site-packages/pkg/x.py": "A = 1\n",
            ".venv/x.py": "A = 1\n",
            "venv/x.py": "A = 1\n",
            "env/pyvenv.cfg": "home = /usr\n",
            "env/lib/x.py": "A = 1\n",
            "notes.txt": "merge_commit_sha",
        },
    )
    project = detector.read_project(tmp_path)
    assert [f.path for f in project.files] == [".github/bridge/api.py", "app/client.py"]
    assert project.skipped == []


def test_unreadable_files_are_coverage_gaps(tmp_path):
    write(
        tmp_path,
        {
            "app/client.py": APP,
            "app/big.json": "[" + "1," * detector.MAX_BYTES + "1]",
            "app/latin.py": b"NAME = '\xe9'\n",
            "app/broken.py": "def (:\n",
            "tests/broken.json": "{",
            "tests/test_client.py": 'PULL = {"merge_commit_sha": "x"}\n',
        },
    )
    project = detector.read_project(tmp_path)
    assert project.skipped == [
        "Skipped app/big.json: it is larger than 1 MB.",
        f"Skipped app/broken.py: Python 3.{sys.version_info.minor} cannot parse it.",
        "Skipped app/latin.py: it is not valid UTF-8.",
        "Skipped tests/broken.json: it could not be parsed.",
    ]
    (candidate,) = detector.detect(project, RULES, REPOSITORY, COMMIT)
    assert candidate.coverage_gaps == [detector.STATIC_GAP, *project.skipped]


@pytest.mark.parametrize(
    "code",
    [
        pytest.param("-" * 200_000 + "1", id="signs"),
        pytest.param("if a:\n    pass\n" + "elif a:\n    pass\n" * 20_000, id="branches"),
        pytest.param("(" * 5_000 + "1" + ")" * 5_000, id="brackets"),
    ],
)
def test_code_that_is_nested_too_deeply_is_skipped(tmp_path, code):
    fake = 'PULL = {"merge_commit_sha": 1}\n'
    write(tmp_path, {"app/client.py": APP, "app/deep.py": code, "tests/test_a.py": fake})
    (candidate,) = discover(tmp_path)
    skipped = f"Skipped app/deep.py: Python 3.{sys.version_info.minor} cannot parse it."
    assert candidate.coverage_gaps == [detector.STATIC_GAP, skipped]


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS refuses such a name")
def test_a_file_whose_name_is_not_text_is_skipped(tmp_path):
    fake = b'PULL = {"merge_commit_sha": 1}\n'
    write(tmp_path, {"app/client.py": APP, "tests/test_a.py": fake})
    for folder, name in ((b"tests", b"test_\xff.py"), (b"tests/\xfe", b"test_b.py")):
        path = os.path.join(os.fsencode(tmp_path), folder, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as file:
            file.write(fake)
    (candidate,) = discover(tmp_path)
    assert candidate.locations[0].path == "tests/test_a.py"
    assert candidate.coverage_gaps == [
        detector.STATIC_GAP,
        r"Skipped tests/\udcfe/test_b.py: its name is not valid UTF-8.",
        r"Skipped tests/test_\udcff.py: its name is not valid UTF-8.",
    ]


def test_a_rule_folder_with_another_record_is_refused(tmp_path):
    rules = tmp_path / "rules"
    write(rules, {"a.json": (ROOT / "examples" / "plotroom-483" / "candidate.json").read_text()})
    with pytest.raises(ValueError, match="a.json: not a rule"):
        detector.load_rules(rules)


def test_the_newest_python_syntax_is_read(tmp_path):
    """Python 3.14 allows this except line. An older Python would skip the whole app file.

    This is why pyproject.toml requires Python 3.14.
    """
    newer = (
        APP
        + "\n\ndef safe(f):\n    try:\n        f()\n    except KeyError, ValueError:\n        pass\n"
    )
    test = 'PULL = {"merge_commit_sha": "x"}\n'
    write(tmp_path, {"app/client.py": newer, "tests/test_client.py": test})
    project = detector.read_project(tmp_path)
    assert project.skipped == []
    assert len(detector.detect(project, RULES, REPOSITORY, COMMIT)) == 1


def test_paths_are_relative_to_the_project_folder():
    """The repository's own tests/fixtures/ prefix must not make fixture app code a test."""
    project = detector.read_project(FIXTURES / "positive")
    assert {f.path: f.is_test for f in project.files} == {
        "app/client.py": False,
        "tests/test_client.py": True,
    }


# Signals.


def test_field_name_and_route_segment():
    assert detector.field_name("[].merge_commit_sha") == "merge_commit_sha"
    assert detector.field_name("rate") == "rate"
    assert detector.route_segment("/repos/{owner}/{repo}/pulls/{pull_number}") == "pulls"
    assert detector.route_segment("/repos/{owner}/{repo}/pulls") == "pulls"
    assert detector.route_segment("/rate_limit") == "rate_limit"


@pytest.mark.parametrize(
    ("test", "line", "test_id"),
    [
        ("pull.update(state='closed', merge_commit_sha=SHA)\n", 1, "tests/test_a.py"),
        ("PULL = dict({'merged': True, 'merge_commit_sha': SHA})\n", 1, "tests/test_a.py"),
        ("PULL = dict(merged=True,\n  merge_commit_sha=SHA)\n", 2, "tests/test_a.py"),
        (
            "class Pulls:\n    def test_merged(self):\n        return {'merge_commit_sha': 1}\n",
            3,
            "tests/test_a.py::Pulls::test_merged",
        ),
        (
            "async def test_merged():\n    def fake():\n        return {'merge_commit_sha': 1}\n",
            3,
            "tests/test_a.py::test_merged",
        ),
        ("def setUp(self):\n    self.pull = {'merge_commit_sha': 1}\n", 2, "tests/test_a.py"),
    ],
)
def test_python_mocks(tmp_path, test, line, test_id):
    write(tmp_path, {"app/client.py": APP, "tests/test_a.py": test})
    (candidate,) = discover(tmp_path)
    assert (candidate.locations[0].line, candidate.test_id) == (line, test_id)


@pytest.mark.parametrize(
    "test",
    [
        "SHA = pull.merge_commit_sha\n",
        "assert row['merged'] == 'merge_commit_sha'\n",
        "# {'merge_commit_sha': 1}\n",
        "class Pull(merge_commit_sha=1):\n    pass\n",
    ],
)
def test_reads_and_comments_in_tests_are_not_mocks(tmp_path, test):
    write(tmp_path, {"app/client.py": APP, "tests/test_a.py": test})
    assert discover(tmp_path) == []


def test_a_json_fake_answer_is_a_mock_at_its_key_line(tmp_path):
    answer = {"number": 4, "note": 'has "merge_commit_sha": 1', "merge_commit_sha": "b" * 40}
    write(
        tmp_path,
        {"app/client.py": APP, "tests/fixtures/pull.json": json.dumps(answer, indent=2)},
    )
    (candidate,) = discover(tmp_path)
    assert candidate.locations[0].model_dump() == {
        "role": "mock",
        "path": "tests/fixtures/pull.json",
        "line": 4,
    }
    assert candidate.test_id == "tests/fixtures/pull.json"


@pytest.mark.parametrize(
    ("text", "lines"),
    [
        pytest.param('{\n  "a": 1,\n  "merge_commit_sh\\u0061": "b"\n}', [3], id="escaped"),
        pytest.param('{\n  "a": 1,\n  "\\u006Derge\\u005fcommit_sha": 2}', [3], id="two escapes"),
        pytest.param(
            '[\n{"merge_commit_sha": 1},\n{"merge_commit_sh\\u0061": 2}\n]', [2, 3], id="both ways"
        ),
        pytest.param('[\n[{"a": [\n{"merge_commit_sha": 1}]}]]', [3], id="nested in lists"),
        pytest.param(
            '{"a": {\n"merge_commit_sha": {\n"merge_commit_sha": 1}}}', [2, 3], id="twice"
        ),
        pytest.param('{\n"merge_commit_sha"\n\t :\r\n 1}', [2], id="colon on another line"),
        pytest.param('{\r\n"a": 1,\r\n"merge_commit_sha": 1}', [3], id="Windows lines"),
        pytest.param('{"a":"merge_commit_sha",\n"merge_commit_sha":1}', [2], id="also a value"),
        pytest.param(
            r'{"a": "\"merge_commit_sha\": 1", "b": "\\",' + '\n"merge_commit_sha": 1}',
            [2],
            id="also in a text",
        ),
        pytest.param('{"ü": "é",\n"merge_commit_sha": 1}', [2], id="other letters"),
        pytest.param('\ufeff{\n"merge_commit_sha": 1}', [2], id="byte order mark"),
        pytest.param('{"merge_commit_sha": 1}', [1], id="compact"),
        # Not the field.
        pytest.param(r'{"merge_commit_sh\\u0061": 1}', [], id="an escaped backslash"),
        pytest.param(r'{"merge_commit_sh\u0041": 1}', [], id="another letter"),
        pytest.param('{"a": "merge_commit_sha", "b": ["merge_commit_sha"]}', [], id="only values"),
        pytest.param('{"a": 1,\n"merge_commit_sha": }', [], id="broken file"),
    ],
)
def test_a_json_field_is_found_at_its_own_line(tmp_path, text, lines):
    write(tmp_path, {"app/client.py": APP, "tests/pull.json": text.encode()})
    assert [candidate.locations[0].line for candidate in discover(tmp_path)] == lines


F = "merge_commit_sha"


@pytest.mark.parametrize(
    ("text", "places"),
    [
        pytest.param(f'[{{"{F}":1}},{{"{F}":2}}]', [(1, 3), (1, 26)], id="two in a list"),
        pytest.param(f'{{"{F}":{{"{F}":1}}}}', [(1, 2), (1, 22)], id="one in the other"),
        pytest.param(f'{{"a":{{"{F}":1}},"b":[[{{"{F}":2}}]]}}', [(1, 7), (1, 36)], id="apart"),
        pytest.param(
            f'[\r\n{{"{F}":1}}, {{"{F}":2}},\r\n{{"{F}":3}}]',
            [(2, 2), (2, 26), (3, 2)],
            id="two lines",
        ),
        pytest.param(
            f'[{{"{F}":1}},{{"merge_commit_sh\\u0061":2}}]', [(1, 3), (1, 26)], id="one escaped"
        ),
        pytest.param(
            f'["é{{", {{"{F}":1}}, "}}", {{"{F}":2}}]', [(1, 9), (1, 38)], id="braces in texts"
        ),
        # json.loads keeps the last of two equal keys, so an app only ever gets that one.
        pytest.param(f'{{"{F}":1,"{F}":2}}', [(1, 23)], id="same key twice"),
        pytest.param(f'{{"{F}":1,\n"merge_commit_sh\\u0061":2}}', [(2, 1)], id="twice, escaped"),
        pytest.param(f'{{"a":{{"{F}":1}},"a":{{"{F}":2}}}}', [(1, 34)], id="in the value of one"),
        pytest.param(f'{{"a":[{{"{F}":1}}],"a":[]}}', [], id="only in a lost value"),
    ],
)
def test_each_json_object_is_a_fake_answer_of_its_own(tmp_path, text, places):
    write(tmp_path, {"app/client.py": APP, "tests/pull.json": text.encode()})
    candidates = discover(tmp_path)
    assert [c.locations[0].line for c in candidates] == [line for line, _ in places]
    assert [c.id for c in candidates] == [f"positive-{MERGE}-{n + 1}" for n in range(len(places))]
    for candidate, (line, column) in zip(candidates, places, strict=True):
        together = [place for place in places if place[0] == line]
        said = (
            f"This line holds {len(together)} such fake answers. This one is at character {column}."
        )
        assert (said in candidate.reasons) == (len(together) > 1)
        assert text.replace("\r", "").split("\n")[line - 1][column - 1 :].startswith('"merge')


@pytest.mark.parametrize("version", ["2026-03-10", r"2026\u002d03-10", r"\u0032026-03-10"])
def test_a_json_version_is_found_at_its_own_line(tmp_path, version):
    app = APP.replace('VERSION = "2026-03-10"\n', "")
    settings = f'{{\n  "2026-03-10": 0,\n  "api_version":\n "{version}"\n}}'
    fake = 'PULL = {"merge_commit_sha": 1}\n'
    write(tmp_path, {"app/client.py": app, "app/settings.json": settings, "tests/test_a.py": fake})
    (candidate,) = discover(tmp_path)
    assert (candidate.locations[1].path, candidate.locations[1].line) == ("app/settings.json", 4)


def test_versions_and_routes_count_in_f_strings_and_json_settings(tmp_path):
    write(
        tmp_path,
        {
            "app/settings.json": '{\n  "api_version": "2026-03-10"\n}\n',
            "app/client.py": (
                "def read(get, n):\n"
                '    pull = get(f"repos/o/r/pulls/{n}?per_page=1")\n'
                '    return pull["merge_commit_sha"]\n'
            ),
            "tests/test_a.py": 'PULL = {"merge_commit_sha": 1}\n',
        },
    )
    (candidate,) = discover(tmp_path)
    assert candidate.locations[1].model_dump() == {
        "role": "version_header",
        "path": "app/settings.json",
        "line": 2,
    }
    assert candidate.reasons[1] == "App code also names the route part pulls at app/client.py:2."


def test_a_field_only_in_app_json_is_not_a_read(tmp_path):
    write(
        tmp_path,
        {
            "app/client.py": 'VERSION = "2026-03-10"\nURL = "/repos/o/r/pulls/1"\n',
            "app/sample.json": '{"merge_commit_sha": "x"}',
            "tests/test_a.py": 'PULL = {"merge_commit_sha": 1}\n',
        },
    )
    assert discover(tmp_path) == []


def test_the_newest_version_is_observed_and_more_than_one_is_a_gap(tmp_path):
    write(
        tmp_path,
        {
            "app/a.py": 'OLD = "2022-11-28"\n',
            "app/client.py": APP,
            "tests/test_a.py": 'PULL = {"merge_commit_sha": 1}\n',
        },
    )
    (candidate,) = discover(tmp_path)
    assert candidate.observed_version == "2026-03-10"
    assert candidate.locations[1].path == "app/client.py"
    assert candidate.coverage_gaps[-1] == (
        "App code holds more than one version (2022-11-28, 2026-03-10). "
        "Some requests may ask for an older one."
    )


def test_versions_in_tests_do_not_count(tmp_path):
    write(
        tmp_path,
        {
            "app/client.py": APP.replace("2026-03-10", "latest"),
            "tests/test_a.py": 'V = "2026-03-10"\nPULL = {"merge_commit_sha": 1}\n',
        },
    )
    assert discover(tmp_path) == []


def test_candidates_are_numbered_per_rule(tmp_path):
    write(
        tmp_path,
        {
            "app/client.py": APP,
            "tests/test_a.py": "A = {'merge_commit_sha': 1}\nB = dict(merge_commit_sha=2)\n",
        },
    )
    ids = [
        c.id
        for c in detector.detect(
            detector.read_project(tmp_path), RULES, "https://github.com/Org/My_Repo.git", COMMIT
        )
    ]
    assert ids == [f"my-repo-{MERGE}-1", f"my-repo-{MERGE}-2"]


def test_repository_names_fit_the_id_pattern():
    assert detector.repository_name("https://github.com/bolens/.github") == "github"
    assert detector.repository_name("https://github.com/ARSI-LAB/ARSI/") == "arsi"


# The command.


def test_discover_writes_valid_candidates_and_prints_a_count_per_rule(tmp_path, capsys):
    out = tmp_path / "out"
    args = ["discover", str(FIXTURES / "positive"), "--repository", REPOSITORY, "--commit", COMMIT]
    assert cli.main([*args, "--out", str(out), "--baseline"]) == 0
    printed = capsys.readouterr().out.splitlines()
    names = [rule.id for rule in RULES]
    assert printed == [
        *(f"{name}: {int(name == MERGE)} candidates" for name in names),
        *(
            f"baseline {name}: {'alert, 2 matching lines' if name == MERGE else 'no alert'}"
            for name in names
        ),
    ]
    assert [p.name for p in out.iterdir()] == [f"positive-{MERGE}-1.json"]
    assert cli.check([out]) == 0


def test_discover_exits_0_with_no_candidates(tmp_path, capsys):
    out = tmp_path / "out"
    args = ["discover", str(FIXTURES / "old-version"), "--repository", REPOSITORY]
    assert cli.main([*args, "--commit", COMMIT, "--out", str(out)]) == 0
    assert capsys.readouterr().out == "".join(f"{rule.id}: 0 candidates\n" for rule in RULES)
    assert list(out.iterdir()) == []


@pytest.mark.parametrize(
    "bad",
    [["--commit", "abc"], ["--commit", "A" * 40], ["--repository", "http://github.com/a/b"]],
)
def test_discover_refuses_bad_arguments(tmp_path, bad):
    args = {"--repository": REPOSITORY, "--commit": COMMIT, "--out": str(tmp_path)}
    args.update(dict(zip(bad[::2], bad[1::2], strict=True)))
    with pytest.raises(SystemExit) as stopped:
        cli.main(["discover", str(FIXTURES / "positive"), *sum(args.items(), ())])
    assert stopped.value.code == 2


def test_discover_refuses_a_folder_that_already_holds_results(tmp_path):
    (tmp_path / "old.json").write_text("{}")
    args = ["discover", str(FIXTURES / "positive"), "--repository", REPOSITORY]
    assert cli.main([*args, "--commit", COMMIT, "--out", str(tmp_path)]) == 2
    assert [p.name for p in tmp_path.iterdir()] == ["old.json"]


# The 4 development cases. Downloads about 30 MB, so it runs only when asked.

DEV_CASES = {
    "plotroom-483": "tests/test_outside_merge.py",
    "croft-release-label": "scripts/tests/test_release_now.py",
    "bolens-codeql-publish": "tests/test_native_codeql_publication.py",
    "arsi-native-merge": ".github/workflows/bridge/tests/test_import_plan.py",
}


@pytest.mark.skipif(os.environ.get("AUDITOR_DEV_CASES") != "1", reason="set AUDITOR_DEV_CASES=1")
@pytest.mark.parametrize(("case", "mock_file"), DEV_CASES.items())
def test_each_dev_case_alerts_with_the_right_mock_file(tmp_path, case, mock_file):
    source = Source(
        **json.loads((ROOT / "cases" / case / "linux.json").read_text())["sources"]["base"]
    )
    folder = fetch(case, source, tmp_path)
    candidates = discover(folder)
    assert mock_file in {c.locations[0].path for c in candidates if c.rule_id == MERGE}
    assert not any(c.rule_id == RATE for c in candidates)


# Which app line a person sees first. The alerts themselves stay the same.


def places(candidate) -> dict[str, tuple[str, int]]:
    return {place.role: (place.path, place.line) for place in candidate.locations}


def test_app_lines_come_from_the_file_that_the_fake_answers_file_imports(tmp_path):
    write(
        tmp_path,
        {
            "deploy/mirror.py": APP,
            "src/app/github/__init__.py": "\n" + APP,
            "tests/test_a.py": 'from app import github\n\nPULL = {"merge_commit_sha": 1}\n',
            "tests/test_b.py": 'import deploy.mirror\n\nPULL = {"merge_commit_sha": 1}\n',
        },
    )
    first, second = discover(tmp_path)
    assert places(first)["version_header"] == ("src/app/github/__init__.py", 2)
    assert places(first)["field_read"] == ("src/app/github/__init__.py", 4)
    assert first.reasons[1].endswith("src/app/github/__init__.py:4.")
    assert places(second)["field_read"] == ("deploy/mirror.py", 3)


def test_without_an_import_the_file_with_the_most_signals_comes_first(tmp_path):
    write(
        tmp_path,
        {
            "app/a_model.py": "def sha(pull):\n    return pull.merge_commit_sha\n",
            "app/client.py": APP,
            "tests/test_a.py": 'import json\n\nPULL = {"merge_commit_sha": 1}\n',
        },
    )
    (candidate,) = discover(tmp_path)
    assert places(candidate)["field_read"] == ("app/client.py", 3)


def test_a_file_whose_name_only_ends_like_an_import_is_not_imported():
    assert detector.is_imported("src/app/client.py", {"app.client"})
    assert detector.is_imported(".github/bridge/plan.py", {"plan"})
    assert not detector.is_imported("src/app/old_client.py", {"client"})
    assert not detector.is_imported("src/app/client.py", {"other.client"})


# Alerts whose field read is not connected to the new version are less likely.

FAKE = 'PULL = {"merge_commit_sha": 1}\n'
ASKS = 'HEADERS = {"X-GitHub-Api-Version": "2026-03-10"}\n'
READS = 'def sha(get):\n    return get("/repos/o/r/pulls/1")["merge_commit_sha"]\n'


@pytest.mark.parametrize(
    ("app", "likely"),
    [
        pytest.param({"app/client.py": ASKS + READS}, True, id="one file"),
        pytest.param(
            {"app/client.py": ASKS, "app/merge.py": "from app.client import HEADERS\n" + READS},
            True,
            id="the read imports the version",
        ),
        pytest.param(
            {"app/client.py": "from .merge import sha\n" + ASKS, "app/merge.py": READS},
            True,
            id="the version imports the read",
        ),
        pytest.param(
            {
                "app/client.py": ASKS,
                "app/api.py": "from app import client\n",
                "app/merge.py": READS,
                "app/main.py": "import app.api\nimport app.merge\n",
            },
            True,
            id="a third file imports both, one of them through another file",
        ),
        pytest.param({"app/settings.json": '{"v": "2026-03-10"}', "app/merge.py": READS}, True),
        pytest.param(
            {
                "app/__init__.py": ASKS,
                "app/github/merge.py": READS,
                "main.py": "import app.github.merge\n",
            },
            True,
            id="the version is in the package that Python loads first",
        ),
        pytest.param(
            {
                "app/__init__.py": "from .settings import HEADERS\n",
                "app/settings.py": ASKS,
                "app/merge.py": READS,
            },
            True,
            id="the package itself imports the version",
        ),
        pytest.param(
            {"tools/__init__.py": ASKS, "app/__init__.py": "", "app/merge.py": READS},
            False,
            id="the version is in another package",
        ),
        pytest.param({"tools/board.py": ASKS, "app/merge.py": READS}, False, id="unrelated files"),
        pytest.param(
            {
                "app/log.py": "import logging\n",
                "tools/board.py": "from app import log\n" + ASKS,
                "app/merge.py": "from app import log\n" + READS,
            },
            False,
            id="both import the same helper, and nothing uses both",
        ),
        pytest.param(
            {
                "app/old.py": 'HEADERS = {"X-GitHub-Api-Version": "2022-11-28"}\n',
                "tools/board.py": ASKS,
                "app/merge.py": "from app.old import HEADERS\n" + READS,
            },
            False,
            id="connected to the old version only",
        ),
    ],
)
def test_a_read_that_no_import_connects_to_the_version_is_less_likely(tmp_path, app, likely):
    write(tmp_path, {**app, "tests/test_a.py": FAKE})
    (candidate,) = discover(tmp_path)
    assert detector.is_less_likely(candidate) is not likely
    assert len(candidate.reasons) == (2 if likely else 3)


def test_a_test_that_imports_both_files_does_not_connect_them(tmp_path):
    imports = "import app.merge\nimport tools.board\n"
    write(
        tmp_path,
        {"tools/board.py": ASKS, "app/merge.py": READS, "tests/test_a.py": imports + FAKE},
    )
    (candidate,) = discover(tmp_path)
    assert detector.is_less_likely(candidate)
    assert "unproven" in candidate.reasons[-1]


def test_imports_in_a_circle_end(tmp_path):
    write(
        tmp_path,
        {
            "app/a.py": "import app.b\n" + READS,
            "app/b.py": "import app.a\n",
            "tools/board.py": ASKS,
            "tests/test_a.py": FAKE,
        },
    )
    (candidate,) = discover(tmp_path)
    assert detector.is_less_likely(candidate)


def test_less_likely_candidates_are_kept_and_come_last(tmp_path, capsys):
    """The assignee rule comes first by name. Its read is unrelated, so it moves behind."""
    write(
        tmp_path / "project",
        {
            "app/client.py": ASKS + READS,
            "todo/task.py": 'def who(task):\n    return task["assignee"]\n',
            "tests/test_a.py": FAKE + 'TASK = {"assignee": "me"}\n',
        },
    )
    first, last = discover(tmp_path / "project")
    assert (first.rule_id, detector.is_less_likely(first)) == (MERGE, False)
    assert (last.id, detector.is_less_likely(last)) == (
        "positive-github-2026-03-10-assignee-1",
        True,
    )
    out = tmp_path / "out"
    args = ["discover", str(tmp_path / "project"), "--repository", REPOSITORY]
    assert cli.main([*args, "--commit", COMMIT, "--out", str(out)]) == 0
    printed = capsys.readouterr().out.splitlines()
    assert "github-2026-03-10-assignee: 1 candidates, 1 less likely (unproven)" in printed
    assert f"{MERGE}: 1 candidates" in printed
    assert cli.check([out]) == 0
