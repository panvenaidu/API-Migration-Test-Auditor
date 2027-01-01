"""Turn a candidate into a draft case, and an approved draft into a case. Runs nothing.

A draft keeps what the project's files say and leaves the rest empty. Only a person fills the
empty parts, because they are judgements: which test to run, which route the fake stands for, and
later why the test failed.
"""

import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

from auditor.audit.suggest import MAX_TESTS, tests_using
from auditor.discover.detector import Project, field_name
from auditor.records import Candidate, Id, Model, Rule, Text
from auditor.replay import fake_answer
from auditor.replay.case import Case, FakeAnswer, HttpAnswer, Locked, Source, Step, locked_packages

IMAGE = (
    "python:3.14.4-bookworm@sha256:786d12398a4b61918e68bc30d93d0bd679a95136bbbd1dbe4d96f116636516bc"
)
UNSUPPORTED = "The tool cannot change this kind of fake answer yet."
PYTHON = "3.14"
REQUIREMENTS = "requirements.txt"
PLUGINS = {"pytest-asyncio": "pytest_asyncio.plugin"}
"""Locked packages whose pytest plugin a test may need. Plugins never load on their own."""


class Draft(Model):
    """What a person reviews. blanks() names the null parts they must fill before it can run."""

    candidate_id: Id
    adapter: Literal["dictionary", "httpx"] | None
    """How the fake answer is changed. Null when the tool cannot change this kind of fake.
    A person cannot fill this in."""
    test_id: Text | None
    route: Text | None
    """For a dictionary: the documented route it stands for. The HTTPX adapter checks the route
    itself, so it needs none."""
    api_version: Text | None
    api_host: Text = "api.github.com"
    """The host the tests use for GitHub's API. Only the HTTPX adapter checks it. Change it only
    if the app's code shows that a made-up test address stands for GitHub."""
    fake_file: Text
    fake_line: Annotated[int, Field(ge=1)]
    """Where the fake answer sets the field. It must stay the place that the candidate names. Every
    fake answer has its own candidate, so another place belongs to another draft."""
    reviewed_failure: Text | None
    """Leave null at first. If the replay fails, read the log and put the reason here."""
    image: Text
    python_version: Text
    layout: Literal["src", "in_place"]
    app_folder: Text = "src"
    """Folder that holds the app's packages. Only the src layout uses it. Change it if the project
    keeps the app deeper, such as service/src."""
    lockfile_from: Id | None
    requirements: Text | None
    skip_packages: list[Text]
    pytest_plugins: list[Text]
    test_choices: list[Text]
    route_choices: list[Text]
    notes: list[Text]

    def blanks(self) -> list[str]:
        """What a person still has to fill in."""
        needed = ["test_id", "api_version"]
        if self.adapter == "dictionary":
            needed.append("route")
        return [name for name in needed if getattr(self, name) is None]


def spot(candidate: Candidate, role: str) -> tuple[str, int]:
    for place in candidate.locations:
        if place.role == role:
            return place.path, place.line
    raise ValueError(f"{candidate.id}: the candidate names no {role} line, so its file is damaged")


def choose_adapter(
    project: Project, candidate: Candidate, field: str
) -> tuple[Literal["dictionary", "httpx"] | None, str]:
    """Prefer HTTPX when the file uses its mock transport, because then the request is seen."""
    path, line = spot(candidate, "mock")
    text = next((file.text for file in project.files if file.path == path), "")
    if path.endswith(".py"):
        if "MockTransport" in text:
            return "httpx", (
                "The test file uses an HTTPX mock transport. The version and route are checked "
                "while the test runs."
            )
        try:
            fake_answer.wrap(text, line, field)
        except ValueError:
            pass
        else:
            return "dictionary", (
                "The fake answer is a dictionary. The request is not seen, so a person must "
                "confirm the version and the route from the app's code."
            )
    return None, UNSUPPORTED


def linux_wheel(name: str) -> bool:
    """Whether a wheel can be installed on x86-64 Linux."""
    platform = name.removesuffix(".whl").rpartition("-")[2]
    return platform == "any" or ("linux" in platform and "x86_64" in platform)


def without_linux_wheel(packages: list[Locked]) -> list[str]:
    """Locked packages that cannot be installed on Linux, such as Windows-only ones."""
    found = set()
    for package in packages:
        wheels = [wheel.url.rpartition("/")[2] for wheel in package.wheels]
        if "registry" in package.source and not any(map(linux_wheel, wheels)):
            found.add(package.name)
    return sorted(found)


def write_draft(project: Project, root: Path, candidate: Candidate, rule: Rule) -> Draft:
    """Fill what the files say. Everything else stays null, with a list of choices."""
    path, line = spot(candidate, "mock")
    names = {field_name(match.field_path) for match in rule.matches}
    if len(names) != 1:
        raise ValueError(f"{rule.id}: a draft needs a rule about one field, found {len(names)}")
    adapter, why = choose_adapter(project, candidate, *names)
    notes = [why]

    tests = tests_using(project, path, line)
    if "::" in candidate.test_id:
        test_id = candidate.test_id
    else:
        test_id = tests[0] if len(tests) == 1 else None
        if len(tests) == MAX_TESTS:
            notes.append(f"Many tests may use this fake answer. Only {MAX_TESTS} are listed.")
        notes.append(
            "The fake answer sits outside any test. The choices were found by following names, so "
            "check that the test really uses it."
        )

    lockfile = root / "uv.lock"
    packages, why_not = [], "The project has no uv.lock"
    if lockfile.is_file():
        try:
            packages = locked_packages(lockfile)
        except ValueError as error:
            why_not = f"The project's {error}"
    locked = bool(packages)
    skip = without_linux_wheel(packages)
    names = {package.name for package in packages}
    plugins = [plugin for name, plugin in PLUGINS.items() if name in names]
    if not locked:
        notes.append(
            f"{why_not}, so only pytest is installed. If its tests need more, add "
            f"pinned packages with hashes to {REQUIREMENTS} beside the case folders."
        )
    if skip:
        notes.append(f"Left out, because they have no Linux wheel: {', '.join(skip)}.")
    return Draft(
        candidate_id=candidate.id,
        adapter=adapter,
        test_id=test_id,
        route=None,
        api_version=candidate.observed_version,
        fake_file=path,
        fake_line=line,
        reviewed_failure=None,
        image=IMAGE,
        python_version=PYTHON,
        layout="src" if (root / "src").is_dir() else "in_place",
        lockfile_from="base" if locked else None,
        requirements=None if locked else REQUIREMENTS,
        skip_packages=skip,
        pytest_plugins=plugins,
        test_choices=tests,
        route_choices=sorted({match.route for match in rule.matches}),
        notes=notes,
    )


def build_case(draft: Draft, source: Source, rule: Rule) -> Case:
    """The case that runs. It predicts nothing, so the runs alone decide the finding."""
    if draft.adapter is None:
        raise ValueError(UNSUPPORTED)
    if blanks := draft.blanks():
        raise ValueError(f"still empty: {', '.join(blanks)}")
    fake = http = None
    if draft.adapter == "dictionary":
        match = next((match for match in rule.matches if match.route == draft.route), None)
        if match is None:
            raise ValueError(f"{draft.route} is not a route of {rule.id}")
        fake = FakeAnswer(
            file=draft.fake_file,
            line=draft.fake_line,
            field=field_name(match.field_path),
            api_version=draft.api_version,
            route=draft.route,
        )
    else:
        http = HttpAnswer(api_version=draft.api_version, matches=rule.matches, host=draft.api_host)
    if draft.api_version < rule.api_version:
        raise ValueError(f"version {draft.api_version} is older than {rule.id}")
    arms = {"original": "original", "control": "control", "omit": "change"}
    case = Case(
        candidate_id=draft.candidate_id,
        image=draft.image,
        python_version=draft.python_version,
        sources={"base": source},
        layout=draft.layout,
        app_folder=draft.app_folder,
        lockfile_from=draft.lockfile_from,
        skip_packages=draft.skip_packages,
        requirements=draft.requirements,
        pytest_plugins=draft.pytest_plugins,
        fake_answer=fake,
        http_answer=http,
        reviewed_failure=draft.reviewed_failure,
        steps=[
            Step(name=name, arm=arm, app="base", tests="base", test_id=draft.test_id)
            for name, arm in arms.items()
        ],
    )
    # Read it back, so a case that would not load from disk is refused here.
    return Case.model_validate_json(json.dumps(case.model_dump(mode="json")))
