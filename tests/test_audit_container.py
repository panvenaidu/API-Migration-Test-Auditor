"""Run the whole path on the made-up project in real containers. Needs Docker on Linux."""

import json
import os

import pytest
from test_audit import (
    COMMIT,
    FIXTURES,
    REPOSITORY,
    ROUTE,
    approve,
    audit,
    fill,
    finding,
    pack,
)

from auditor import cli
from auditor.audit.run import DONE, WAITING

pytestmark = pytest.mark.skipif(
    os.environ.get("AUDITOR_CONTAINER_TESTS") != "1", reason="set AUDITOR_CONTAINER_TESTS=1"
)
# Written in tests/fixtures/audit/README.md before the first run.
EXPECTED = {
    "broken": ["replay_failed", "no_regression_observed", "inconclusive"],
    "fixed": ["no_regression_observed", "no_regression_observed", "inconclusive"],
}


@pytest.mark.parametrize("version", EXPECTED)
def test_the_made_up_project_gives_the_expected_answers(tmp_path, version):
    work = tmp_path / "work"
    archive = pack(FIXTURES / version, tmp_path / "a.tar.gz")
    args = ["--repository", REPOSITORY, "--commit", COMMIT, "--archive", str(archive)]
    assert cli.main(["audit", str(work), *args]) == WAITING
    names = [f"shipper-github-2026-03-10-pull-merge-commit-sha-{n}" for n in (1, 2, 3)]
    for name in names:
        # The same accepted reason in both versions, so it cannot explain the difference.
        fill(work, name, route=ROUTE, reviewed_failure="AssertionError: assert 'Not merged' ==")
        assert approve(work, name) == DONE
    assert audit(work) == DONE
    assert [finding(work, name).observation for name in names] == EXPECTED[version]
    assert json.loads((work / "audit.json").read_text())["files_read"] == 3
