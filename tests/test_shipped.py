"""Check that an installed copy of the tool brings its data files. No network is used."""

import os
import tomllib
from pathlib import Path

from auditor import cli, shipped

ROOT = Path(__file__).parents[1]
FILES = ("rules/github", "evaluation/retrieval/notes.json", "cases/requirements.txt")


def test_a_clone_uses_the_files_that_people_review():
    assert not shipped.INSTALLED
    used = (shipped.RULES, shipped.NOTES, shipped.REQUIREMENTS)
    assert used == tuple(ROOT / name for name in FILES)
    assert all(path.exists() for path in used)


def test_the_build_copies_every_file_the_tool_looks_for():
    build = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["hatch"]["build"]
    copied = build["targets"]["wheel"]["force-include"]
    assert copied == {name: f"auditor/shipped/{name}" for name in FILES}
    # The source package holds the same files and the code, but no working notes.
    assert set(build["targets"]["sdist"]["only-include"]) == {"src/auditor", *FILES}


def test_an_installed_copy_looks_inside_the_package(monkeypatch):
    monkeypatch.setattr(shipped, "INSTALLED", True)
    assert shipped.shipped("rules/github") == ROOT / "src/auditor/shipped/rules/github"


def test_an_installed_copy_does_not_change_its_own_rules(monkeypatch, tmp_path, capsys):
    asked = []
    monkeypatch.setattr(cli.draft_rule, "run_approve", lambda *args: asked.append(args) or 0)
    command = ["approve-rule", "assignee", "--reviewer", "A person"]
    assert cli.main(command) == 0
    monkeypatch.setattr(shipped, "INSTALLED", True)
    assert cli.main(command) == 1
    assert "Run it in a clone" in capsys.readouterr().err
    assert cli.main([*command, "--rules", str(tmp_path)]) == 0
    assert len(asked) == 2


def test_another_way_to_write_the_path_is_refused_too(monkeypatch, tmp_path):
    asked = []
    monkeypatch.setattr(cli.draft_rule, "run_approve", lambda *args: asked.append(args) or 0)
    monkeypatch.setattr(shipped, "INSTALLED", True)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "linked").symlink_to(shipped.RULES, target_is_directory=True)
    relative = os.path.relpath(shipped.RULES)
    dotted = shipped.RULES / ".." / "github"
    for path in ("linked", relative, dotted, shipped.RULES / "deeper"):
        command = ["approve-rule", "assignee", "--reviewer", "A person", "--rules", str(path)]
        assert cli.main(command) == 1
    assert asked == []
