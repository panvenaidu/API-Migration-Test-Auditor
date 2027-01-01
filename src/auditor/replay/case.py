"""Read a reviewed case and prepare its pinned inputs. Never runs the target's code."""

import re
import subprocess
import tomllib
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, Field, ValidationError, model_validator

from auditor.archives import download, sha256, top_folder, unpack
from auditor.records import Id, Model, ResponseMatch, Sha256, Text, Url

Count = Annotated[int, Field(ge=0)]


class Source(Model):
    url: Url
    sha256: Sha256


class Expect(Model):
    passed: Count = 0
    failed: Count = 0
    matches: Count | None = None
    """Fields the replay plugin must match. Set for control and change steps only."""
    output: Text | None = None
    """Text the log must contain, so that an unrelated failure does not count."""

    @model_validator(mode="after")
    def expects_a_result(self) -> Self:
        if self.passed == 0 and self.failed == 0:
            raise ValueError("expect at least one passed or failed test")
        return self


class Step(Model):
    name: Id
    arm: Literal["original", "control", "change"] | None
    """Null for a check that is not part of the controlled comparison."""
    app: Id
    """Source that provides the application."""
    tests: Id
    """Source that provides the tests."""
    # Relative, never above the source, and never starting with a dash that pytest could misread.
    test_id: Annotated[str, Field(pattern=r"^(\.?\w[\w.-]*/)*\w[\w.-]*\.py(::\w+)+$")]
    expect: Expect | None = None
    """Null when nobody knows the result yet, as in a case drafted from a candidate."""

    @model_validator(mode="after")
    def replay_arms_expect_matches(self) -> Self:
        if self.expect is None:
            if self.arm is None:
                raise ValueError("a step outside the comparison must say what it expects")
            return self
        if (self.arm in ("control", "change")) != bool(self.expect.matches):
            raise ValueError("control and change steps, and only those, must expect matches")
        return self

    @property
    def test_file(self) -> str:
        return self.test_id.partition("::")[0]


class FakeAnswer(Model):
    """A dictionary in the test that stands for one API answer.

    Nothing observes the request here. A person must confirm from the application's code that
    the version and route are right, and record where in the candidate.
    """

    file: Annotated[str, Field(pattern=r"^(\.?\w[\w.-]*/)*\w[\w.-]*\.py$")] | None = None
    """File that holds the dictionary, such as a shared helper. Null means the test file."""
    line: Annotated[int, Field(ge=1)]
    """Line of that file, in the original source, that sets the field."""
    field: Text
    api_version: Annotated[str, Field(pattern=r"^\S+$")]
    route: Annotated[str, Field(pattern=r"^/\S+$")]


class HttpAnswer(Model):
    """Answers that a test gives through an HTTPX mock transport, matched while the test runs.

    Unlike a dictionary, the request is seen, so the version and route are checked, not assumed.
    """

    api_version: Annotated[str, Field(pattern=r"^\S+$")]
    matches: Annotated[list[ResponseMatch], Field(min_length=1)]
    host: Annotated[str, Field(pattern=r"^[a-z0-9.-]+$")] = "api.github.com"
    version_header: Annotated[str, Field(pattern=r"^[A-Za-z0-9-]+$")] = "X-GitHub-Api-Version"


class Case(Model):
    candidate_id: Id
    image: Annotated[str, Field(pattern=r"^[a-z0-9./:-]+@sha256:[0-9a-f]{64}$")]
    python_version: Annotated[str, Field(pattern=r"^3\.\d+$")]
    sources: dict[Id, Source]
    layout: Literal["src", "in_place"] = "src"
    """src: the app is imported from app_folder. in_place: tests load it from its own folder."""
    app_folder: Annotated[str, Field(pattern=r"^(\.?\w[\w.-]*/)*\w[\w.-]*$")] = "src"
    """Folder of the source that holds the app's packages. Only the src layout uses it."""
    lockfile_from: Id | None = None
    """Source whose uv.lock pins the packages."""
    skip_packages: list[Text] = Field(default_factory=list)
    """Locked packages the tests do not need, or that have no Linux wheel."""
    requirements: Annotated[str, Field(pattern=r"^[a-z][a-z-]*\.txt$")] | None = None
    """File in cases/ that pins the packages, for a target without a uv.lock."""
    pytest_plugins: list[Annotated[str, Field(pattern=r"^\w+(\.\w+)*$")]] = Field(
        default_factory=list
    )
    fake_answer: FakeAnswer | None = None
    http_answer: HttpAnswer | None = None
    """When neither is set, the case has its own replay.py plugin."""
    reviewed_failure: Text | None = None
    """Text a person read in the log of an earlier run and accepted as the reason for the failure.
    Used only for a change step with no expected result."""
    steps: Annotated[list[Step], Field(min_length=1)]

    @model_validator(mode="after")
    def settings_fit_together(self) -> Self:
        if (self.lockfile_from is None) == (self.requirements is None):
            raise ValueError("set either lockfile_from or requirements")
        if self.fake_answer and self.http_answer:
            raise ValueError("set fake_answer or http_answer, not both")
        used = set().union(*({step.app, step.tests} for step in self.steps))
        used |= {self.lockfile_from} - {None}
        if unknown := used - self.sources.keys():
            raise ValueError(f"not in sources: {', '.join(sorted(unknown))}")
        # Logs are named after the step, and Run records after the arm.
        if repeated := duplicates([step.name for step in self.steps]):
            raise ValueError(f"repeated step names: {', '.join(repeated)}")
        if repeated := duplicates([step.arm for step in self.steps if step.arm]):
            raise ValueError(f"repeated arms: {', '.join(repeated)}")
        return self


def duplicates(names: list[str]) -> list[str]:
    return sorted(name for name, count in Counter(names).items() if count > 1)


def fetch(
    name: str,
    source: Source,
    root: Path,
    saved: Path | None = None,
    say: Callable[[str], None] | None = None,
    left: list[str] | None = None,
) -> Path:
    """Get one archive, check its digest before opening it, and return its top folder.

    A saved copy is used instead of a download. It must have the same digest. say gets a sentence
    when something was left out, and left gets the names of all that was.
    """
    archive = saved or root / f"{name}.tar.gz"
    if not saved:
        download(source.url, archive, source.sha256)
    elif (actual := sha256(archive)) != source.sha256:
        raise ValueError(f"{name}: expected sha256 {source.sha256}, got {actual}")
    left_out = unpack(archive, root / name)
    if left is not None:
        left += left_out
    if left_out and say:
        say(f"Left out {len(left_out)} links that point outside the project: {left_out[0]!r}")
    return top_folder(root / name)


class Wheel(BaseModel):
    url: str = ""
    hash: str = ""


class Locked(BaseModel):
    """One package of a uv.lock. Everything the tool does not use is ignored."""

    name: str
    version: str = ""
    source: dict[str, Any]
    wheels: list[Wheel] = []


class Lockfile(BaseModel):
    package: list[Locked]


MAX_LOCKFILE = 10 * 1024**2


def locked_packages(lockfile: Path) -> list[Locked]:
    try:
        with lockfile.open("rb") as file:
            data = file.read(MAX_LOCKFILE + 1)
        if len(data) > MAX_LOCKFILE:
            raise ValueError(f"larger than {MAX_LOCKFILE // 1024**2} MB")
        return Lockfile.model_validate(tomllib.loads(data.decode())).package
    except ValidationError as error:
        first = error.errors()[0]
        place = ".".join(map(str, first["loc"]))
        raise ValueError(f"{lockfile.name} cannot be read: {place}: {first['msg']}") from error
    except (OSError, ValueError, RecursionError) as error:
        raise ValueError(f"{lockfile.name} cannot be read: {error}") from error


def requirements(lockfile: Path, skip: list[str]) -> str:
    """Turn a uv.lock into pinned requirements with wheel hashes."""
    packages = [
        package
        for package in locked_packages(lockfile)
        if "registry" in package.source and package.name not in skip
    ]
    if repeated := duplicates([package.name for package in packages]):
        raise ValueError(f"locked at more than one version: {', '.join(repeated)}")
    lines = []
    for package in packages:
        if not package.wheels:
            raise ValueError(f"{package.name} has no wheel, and source builds are refused")
        hashes = [f"--hash={wheel.hash}" for wheel in package.wheels]
        lines.append(" ".join([f"{package.name}=={package.version}", *hashes]))
    return "\n".join(lines) + "\n"


PACKAGE = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,._-]+\])?==[A-Za-z0-9][A-Za-z0-9.!+_-]*"
    r"( ?; ?[A-Za-z0-9 _.<>=!'\"()]+)?"  # when it applies, such as python_version < '3.14'
    r"([ \t]+--hash=sha(256:[0-9a-f]{64}|384:[0-9a-f]{96}|512:[0-9a-f]{128}))+[ \t]*"
)


def pinned_packages(text: str) -> str:
    """Read a package list and write it again, with one package on each line and nothing else.

    A requirements file may also hold options, addresses and folders. The option --no-binary turns
    source builds on again, and those run the package's own code here, outside the container. The
    text comes from the target's lockfile, so any other line is refused. uv gets only the text
    written here, never the original, so it cannot read anything that this function did not see.
    """
    packages = []
    entry = ""
    for line in text.replace("\r\n", "\n").split("\n"):
        if not entry and (line.strip(" \t") == "" or line.lstrip(" \t").startswith("#")):
            # For uv a comment ends with its line, whatever stands at the end of it.
            if not line.endswith("\\") and "\r" not in line:
                continue
        elif line.endswith("\\"):
            entry += line[:-1] + " "
            continue
        entry += line
        if not PACKAGE.fullmatch(entry):
            raise ValueError(
                "every line of a package list must be one package with its exact version and "
                f"hashes. Refused: {entry[:80]!r}"
            )
        packages.append(" ".join(entry.split()))
        entry = ""
    if entry:
        raise ValueError(f"the package list stops in the middle of a package: {entry[:80]!r}")
    return "".join(f"{package}\n" for package in packages)


def install(requirements_file: Path, python_version: str, target: Path) -> None:
    """Unpack Linux wheels into a folder. Source builds are refused, so no setup code runs."""
    checked = target.with_name(f"{target.name}-checked.txt")
    checked.write_text(pinned_packages(requirements_file.read_bytes().decode()), encoding="ascii")
    subprocess.run(
        ["uv", "pip", "install", "--quiet", "--no-config", "--no-deps", "--require-hashes"]
        + ["--only-binary", ":all:", "--python-platform", "x86_64-manylinux_2_28"]
        + ["--python-version", python_version, "--target", str(target)]
        + ["--requirement", str(checked)],
        check=True,
        cwd=checked.parent,
    )
