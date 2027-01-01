from pathlib import Path

import pytest

from auditor import cli

ROOT = Path(__file__).parents[1]
PROJECT = ["--repository", "https://github.com/a/b", "--commit", "1" * 40]


@pytest.fixture
def replays(monkeypatch):
    """Record calls to replay instead of running it."""
    calls = []
    monkeypatch.setattr(cli.shutil, "which", lambda name: name)
    monkeypatch.setattr(cli, "replay", lambda *args: calls.append(args) or True)
    return calls


@pytest.mark.parametrize("value", ["0", "-1", "two", "1.5"])
def test_replay_refuses_a_bad_repeat(replays, capsys, value):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["replay", "case.json", "--out", "results", "--repeat", value])
    assert stopped.value.code == 2
    assert "--repeat" in capsys.readouterr().err
    assert replays == []


@pytest.mark.parametrize(("extra", "repeat"), [([], 1), (["--repeat", "3"], 3)])
def test_replay_passes_the_number_of_attempts(replays, extra, repeat):
    assert cli.main(["replay", "case.json", "--out", "results", *extra]) == 0
    assert replays == [(Path("case.json"), Path("results"), repeat)]


@pytest.mark.parametrize("rules", ["empty", "examples"])
@pytest.mark.parametrize("command", ["discover", "audit"])
def test_a_wrong_rule_folder_gives_a_sentence_and_not_a_crash(tmp_path, capsys, command, rules):
    (tmp_path / "empty").mkdir()
    folder = tmp_path / "empty" if rules == "empty" else ROOT / "examples/plotroom-483"
    line = [command, str(tmp_path / "empty"), *PROJECT, "--rules", str(folder)]
    line += ["--out", str(tmp_path / "out")] if command == "discover" else []
    assert cli.main(line) == 1
    error = capsys.readouterr().err
    assert "no rule files" in error if rules == "empty" else "not a rule" in error
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("content", [None, "{", "{}"], ids=["missing", "broken", "not a case"])
def test_a_case_that_cannot_be_read_gives_a_sentence_and_not_a_crash(
    tmp_path, monkeypatch, capsys, content
):
    monkeypatch.setattr(cli.shutil, "which", lambda name: name)
    if content is not None:
        (tmp_path / "case.json").write_text(content)
    assert cli.main(["replay", str(tmp_path / "case.json"), "--out", str(tmp_path / "out")]) == 1
    assert capsys.readouterr().err.startswith("replay: ")


@pytest.mark.parametrize(
    "command",
    [
        ["approve", "work", "case-1"],
        ["review", "work", "case-1", "--verdict", "not_a_bug", "--basis", "read it"],
        ["approve-rule", "assignee"],
    ],
    ids=lambda command: command[0],
)
def test_nobody_can_decide_without_a_name(command, capsys):
    assert cli.main([*command, "--reviewer", "  "]) == 1
    assert "--reviewer may not be empty" in capsys.readouterr().err
