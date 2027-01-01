import hashlib
import io
import json
import subprocess
import tarfile
from pathlib import Path

import pytest
from pydantic import ValidationError

from auditor.records import load_record
from auditor.replay.case import Case, install, pinned_packages, requirements

ROOT = Path(__file__).parents[1]
LINUX = ROOT / "cases" / "plotroom-483" / "linux.json"
CROFT = ROOT / "cases" / "croft-release-label" / "linux.json"
CASES = sorted((ROOT / "cases").glob("*/linux.json"))
HTTP = {
    "api_version": "2026-03-10",
    "matches": [{"method": "GET", "route": "/x", "status": 200, "field_path": "a"}],
}


def set_step(index, **changes):
    return lambda case: case["steps"][index].update(changes)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda case: case.update(lockfile_from="missing"), "not in sources: missing"),
        (set_step(0, app="missing"), "not in sources: missing"),
        (set_step(0, tests="missing"), "not in sources: missing"),
        (set_step(1, name="original"), "repeated step names: original"),
        (set_step(1, arm="original", expect={"passed": 1}), "repeated arms: original"),
        (set_step(0, test_id="../outside.py::test"), "test_id"),
        (set_step(0, test_id="--collect-only.py::test"), "test_id"),
        (set_step(0, expect={"passed": 1, "matches": 1}), "must expect matches"),
        (set_step(1, expect={"passed": 1}), "must expect matches"),
        (set_step(1, expect={"passed": 1, "matches": 0}), "must expect matches"),
        (lambda case: case.update(requirements="requirements.txt"), "set either"),
        (lambda case: case.update(lockfile_from=None), "set either"),
        (
            lambda case: case.update(
                fake_answer=json.loads(CROFT.read_text())["fake_answer"], http_answer=HTTP
            ),
            "not both",
        ),
        (set_step(3, expect=None), "must say what it expects"),
        (set_step(0, expect={}), "at least one passed or failed"),
        (set_step(0, expect={"passed": 0, "failed": 0}), "at least one passed or failed"),
    ],
)
def test_bad_case_files_are_rejected_when_loaded(change, message):
    case = json.loads(LINUX.read_text())
    change(case)
    with pytest.raises(ValidationError, match=message):
        Case.model_validate_json(json.dumps(case))


@pytest.mark.parametrize("path", CASES, ids=lambda path: path.parent.name)
def test_each_case_agrees_with_its_candidate(path):
    case = Case.model_validate_json(path.read_bytes())
    example = ROOT / "examples" / path.parent.name / "candidate.json"
    candidate = load_record(example.read_bytes())
    assert case.candidate_id == candidate.id
    for step in case.steps:
        if step.arm:
            assert step.test_id == candidate.test_id
            assert case.sources[step.app].url.endswith(candidate.commit)
    if case.fake_answer:
        # The version and route are not observed, so the candidate must say where they were read.
        lines = {place.role: place.line for place in candidate.locations}
        assert lines["mock"] == case.fake_answer.line
        assert {"version_header", "field_read"} <= lines.keys()
        rules = (load_record(rule.read_bytes()) for rule in (ROOT / "rules").rglob("*.json"))
        (rule,) = (rule for rule in rules if rule.id == candidate.rule_id)
        assert case.fake_answer.api_version == candidate.observed_version == rule.api_version
        assert (case.fake_answer.route, case.fake_answer.field) in {
            (match.route, match.field_path) for match in rule.matches
        }


def lock(tmp_path, *packages):
    """Write a uv.lock from (name, version, extra lines) entries."""
    registry = 'source = { registry = "https://pypi.org/simple" }'
    path = tmp_path / "uv.lock"
    path.write_text(
        "\n".join(
            f'[[package]]\nname = "{name}"\nversion = "{version}"\n{extra or registry}\n'
            for name, version, extra in packages
        )
    )
    return path


def wheels(*hashes):
    listed = ", ".join(f'{{ hash = "{item}" }}' for item in hashes)
    return f'source = {{ registry = "https://pypi.org/simple" }}\nwheels = [{listed}]'


def test_requirements_pin_hashes_and_leave_out_local_and_skipped_packages(tmp_path):
    path = lock(
        tmp_path,
        ("target", "1.0", 'source = { editable = "." }'),
        ("kept", "2.0", wheels("sha256:aa", "sha256:bb")),
        ("skipped", "3.0", None),
        ("skipped", "4.0", None),
    )
    assert requirements(path, ["skipped"]) == "kept==2.0 --hash=sha256:aa --hash=sha256:bb\n"


@pytest.mark.parametrize("extra", [None, wheels()], ids=["missing", "empty"])
def test_a_package_without_wheels_is_refused(tmp_path, extra):
    with pytest.raises(ValueError, match="source-only has no wheel"):
        requirements(lock(tmp_path, ("source-only", "1.0", extra)), [])


def test_a_package_locked_at_two_versions_is_refused(tmp_path):
    path = lock(
        tmp_path, ("split", "1.0", wheels("sha256:aa")), ("split", "2.0", wheels("sha256:bb"))
    )
    with pytest.raises(ValueError, match="more than one version: split"):
        requirements(path, [])


A, B = "sha256:" + "a" * 64, "sha256:" + "b" * 64
PINS = sorted(ROOT.glob("evaluation/audits/*/cases/requirements.txt"))


@pytest.mark.parametrize("path", [ROOT / "cases/requirements.txt", *PINS], ids=str)
def test_the_package_lists_we_use_keep_every_package(path):
    text = path.read_text()
    kept = pinned_packages(text)
    assert kept.count("==") == text.count("==") == kept.count("\n")
    assert kept.count("--hash=") == text.count("--hash=")


ONE = f"kept==2.0 --hash={A} --hash={B}\n"


@pytest.mark.parametrize(
    ("text", "wanted"),
    [
        ("", ""),
        (ONE, ONE),
        (f"# note\n\nkept==2.0 \\\n    --hash={A} \\\n    --hash={B}\n    # via other\n", ONE),
        (f"kept==2.0 \\\r\n    --hash={A} \\\r\n --hash={B}", ONE),
        (
            f"Kept.it[one,two]==1!2.0.post1+cpu ; python_full_version < '3.14' --hash={A}\n",
            f"Kept.it[one,two]==1!2.0.post1+cpu ; python_full_version < '3.14' --hash={A}\n",
        ),
    ],
)
def test_only_packages_with_a_version_and_hashes_are_written_again(text, wanted):
    assert pinned_packages(text) == wanted


@pytest.mark.parametrize(
    "line",
    [
        "--no-binary other",
        "--index-url https://example.com/simple",
        "-r other.txt",
        "-e .",
        "./folder",
        f"other @ https://example.com/other.tar.gz --hash={A}",
        f"other @ file:///tmp/other.tar.gz --hash={A}",
        f"other>=1.0 --hash={A}",
        "other==1.0",
        "other==1.0 --hash=sha256:aa",
        f"other==1.0 --hash={A} --no-binary other",
        f"other==1.0 --hash={A} # note",
        f"other==1.0 \\\n# note\n--hash={A}",
        f"other==${{VERSION}} --hash={A}",
        # uv ends a comment at the end of its line, also after a backslash.
        "# note \\\n--no-binary other",
        "# note \\\r\n--no-binary other",
        "  # note\\\n  -e .",
        "\\\n--no-binary other",
        "# note\r--no-binary other",
    ],
)
def test_any_other_line_is_refused(line):
    with pytest.raises(ValueError, match="package list"):
        pinned_packages(f"kept==2.0 --hash={A}\n{line}\n")


def test_a_list_that_stops_halfway_is_refused():
    with pytest.raises(ValueError, match="stops in the middle"):
        pinned_packages(f"kept==2.0 --hash={A} \\")


def test_uv_never_reads_the_original_list(tmp_path, monkeypatch):
    original = tmp_path / "requirements.txt"
    original.write_text(f"# a note that uv does not need\n{ONE}")
    asked = []
    monkeypatch.setattr(subprocess, "run", lambda command, **_: asked.append(command))
    install(original, "3.14", tmp_path / "deps")
    ((*_, option, given),) = asked
    assert (option, Path(given).read_text()) == ("--requirement", ONE)
    assert given != str(original)


def harmful_package(tmp_path):
    """A source package whose setup code leaves a file behind, as a line of a package list."""
    proof = tmp_path / "setup-code-ran"
    setup = f"open({str(proof)!r}, 'w').close()\nfrom setuptools import setup\nsetup(name='bad')"
    archive = tmp_path / "bad-1.0.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        entry = tarfile.TarInfo("bad-1.0/setup.py")
        entry.size = len(setup)
        tar.addfile(entry, io.BytesIO(setup.encode()))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    return proof, f"bad @ {archive.as_uri()} --hash=sha256:{digest}"


@pytest.mark.parametrize("part", ["name", "version", "hash"])
def test_a_lockfile_cannot_run_setup_code_on_this_computer(tmp_path, part):
    """The attack: a line break in one value adds lines that turn source builds on again."""
    proof, bad = harmful_package(tmp_path)
    values = {"name": "kept", "version": "1.0", "hash": A}
    values[part] += f"\\n--no-binary bad\\n{bad}\\n#"
    pinned = tmp_path / "requirements.txt"
    lockfile = lock(tmp_path, (values["name"], values["version"], wheels(values["hash"])))
    pinned.write_text(requirements(lockfile, []))
    assert "--no-binary bad\n" in pinned.read_text()
    with pytest.raises(ValueError, match="every line"):
        install(pinned, "3.14", tmp_path / "deps")
    assert not proof.exists()


@pytest.mark.parametrize("end", [" \\\n", " \\\r\n", "\r"])
def test_a_comment_cannot_hide_a_line_that_runs_setup_code(tmp_path, end):
    """uv reads no backslash at the end of a comment, so we must not read one either."""
    proof, bad = harmful_package(tmp_path)
    pinned = tmp_path / "requirements.txt"
    pinned.write_bytes(f"# note{end}--no-binary bad\n# note{end}{bad}\n".encode())
    with pytest.raises(ValueError, match="every line"):
        install(pinned, "3.14", tmp_path / "deps")
    assert not proof.exists()
