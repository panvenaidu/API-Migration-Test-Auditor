"""Find tests whose fake GitHub answers still hold a field that the requested version removed.

Follows docs/detector-spec.md. A project is read without running it: Python files only through
ast.parse and JSON files only through json.loads. Nothing in the project is imported, executed
or evaluated.

The detector alerts for a rule when, across the whole project, app code asks for a version on
or after the rule's version, reads the field and names the route, and a test file still fakes
the field. The plain-search baseline alerts when any test file contains the field as a word.
Both read the same files.

An alert is called less likely when no imports connect the code that reads the field to the code
that names the version. Such candidates come last. They are never dropped. The third test was too
small to tell if this check is right, so everything that shows it says "unproven".
"""

import ast
import json
import os
import re
import sys
import warnings
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from auditor.archives import Deadline, TooSlow
from auditor.records import Candidate, Model, Rule, SourceLocation, load_record
from auditor.terminal import one_line

GITHUB_VERSIONS = ("2022-11-28", "2026-03-10")
"""Every GitHub REST API version. Versions are dates, so comparing them as strings works."""

MAX_BYTES = 1024 * 1024
SKIP_FOLDERS = frozenset({".git", "node_modules", "site-packages", ".venv", "venv"})
TEST_FOLDERS = frozenset({"tests", "test", "fixtures"})
RULES = Path(__file__).resolve().parents[3] / "rules" / "github"

STATIC_GAP = (
    "Read without running. The version, route and field read were not observed together "
    "at run time."
)

INCOMPLETE = 4
"""Exit code of a scan that could not read every file, so its answer does not cover the project."""

SCAN_SECONDS = 600
"""Longest time for reading a project and finding its candidates. A project that takes longer gets
no answer at all, because a part of one would look like the whole."""

LISTED = 20
"""Most unread files to name in the terminal. A summary file and the report name all of them."""

LESS_LIKELY = "Less likely:"
"""How the reason starts that puts a candidate in the second group."""


@dataclass(frozen=True, order=True)
class Hit:
    """One signal: a value found at a line of a file. Paths are relative to the project."""

    path: str
    line: int
    value: str
    test_id: str = ""
    """For a mock: the test it belongs to, or the file path when it is not inside a test."""
    test_line: int | None = None
    """For a mock inside a test function: the line of that function."""
    column: int = 0
    """For a key in a JSON file: its place in the line, from 1. One line can hold many objects."""


@dataclass
class SourceFile:
    path: str
    is_test: bool
    text: str
    strings: list[tuple[str, int]] = field(default_factory=list)
    """Python: every string constant, with its line."""
    attributes: list[tuple[str, int]] = field(default_factory=list)
    keys: list[Hit] = field(default_factory=list)
    """Python: dict literal keys and keyword arguments of calls."""
    imports: set[str] = field(default_factory=set)
    """Python: dotted names this file imports, such as app.github and app.github.read."""
    json_values: set[str] = field(default_factory=set)
    json_keys: set[str] = field(default_factory=set)

    def string_hits(self, wanted: Callable[[str], bool]) -> list[Hit]:
        """String constants (in JSON, string values) for which wanted is true."""
        if self.path.endswith(".py"):
            return [Hit(self.path, line, value) for value, line in self.strings if wanted(value)]
        return [
            Hit(self.path, line, value)
            for value in sorted(filter(wanted, self.json_values))
            for line, _ in json_places(self.text, value, key=False)
        ]

    def key_hits(self, name: str) -> list[Hit]:
        """Dict keys and keyword arguments (in JSON, object keys) equal to name."""
        if self.path.endswith(".py"):
            return [hit for hit in self.keys if hit.value == name]
        if name not in self.json_keys:
            return []
        return [
            Hit(self.path, line, name, self.path, column=column)
            for line, column in json_places(self.text, name)
        ]


@dataclass
class Project:
    files: list[SourceFile]
    skipped: list[str]
    """One sentence for each file that could not be read, for coverage_gaps."""

    def app(self) -> list[SourceFile]:
        return [file for file in self.files if not file.is_test]

    def tests(self) -> list[SourceFile]:
        return [file for file in self.files if file.is_test]


class Scan(Model):
    """How much of a project was read. It is complete only when no file was skipped."""

    complete: bool
    files_read: int
    files_skipped: int
    skipped: list[str]
    """One sentence for each file or folder that was not read."""


def scan_of(project: Project) -> Scan:
    return Scan(
        complete=not project.skipped,
        files_read=len(project.files),
        files_skipped=len(project.skipped),
        skipped=project.skipped,
    )


def incomplete(files_read: int, files_skipped: int, skipped: list[str]) -> list[str]:
    """What to print about a scan that skipped files. skipped may be shorter than the count."""
    lines = [
        (
            f"incomplete scan: {files_skipped} of {files_read + files_skipped} files could not be "
            "read, so nothing is known about them"
        )
    ]
    lines += [f"  {one_line(sentence)}" for sentence in skipped[:LISTED]]
    if len(skipped) > LISTED:
        lines.append(f"  and {len(skipped) - LISTED} more")
    return lines


# Which files are read.


def is_test_path(path: str) -> bool:
    """A test file has a folder named tests, test or fixtures, or a test-like file name."""
    parts = PurePosixPath(path).parts
    name = parts[-1]
    return (
        any(part in TEST_FOLDERS for part in parts[:-1])
        or (name.startswith("test_") and name.endswith(".py"))
        or name.endswith("_test.py")
        or name == "conftest.py"
    )


def read_project(root: Path, deadline: Deadline | None = None) -> Project:
    """Read every .py and .json file below root, skipping dependency and environment folders.

    Everything else that is not read is named in the result, so no scan looks complete when it
    is not.
    """
    files: list[SourceFile] = []
    skipped: list[str] = []
    top = root.resolve()

    def skip(path: Path, problem: str, end: str = "") -> None:
        skipped.append(skip_sentence(path.relative_to(root).as_posix() + end, problem))

    def unlisted(error: OSError) -> None:
        skip(Path(error.filename), "the folder could not be listed", "/")

    deadline = deadline or Deadline(SCAN_SECONDS, "the scan")
    for folder, subfolders, names in os.walk(root, onerror=unlisted):
        subfolders[:] = [
            name
            for name in subfolders
            if name not in SKIP_FOLDERS and not (Path(folder, name) / "pyvenv.cfg").exists()
        ]
        for name in subfolders:
            # os.walk does not follow a link.
            link = Path(folder, name)
            if link.is_symlink() and not read_anyway(link, root, top):
                skip(link, "it is a link to a folder that is not read", "/")
        for name in names:
            deadline.check()
            if name.endswith((".py", ".json")):
                path = Path(folder, name)
                relative = path.relative_to(root).as_posix()
                if path.is_symlink() and read_anyway(path, root, top):
                    continue
                file, problem = read_file(path, relative)
                if file is not None:
                    files.append(file)
                else:
                    skip(path, problem)
    files.sort(key=lambda file: file.path)
    return Project(files, sorted(skipped))


def skip_sentence(relative: str, problem: str) -> str:
    # A record can only hold text, so an odd byte in a name is written as \udcff.
    return f"Skipped {relative.encode('utf-8', 'backslashreplace').decode()}: {problem}."


def read_anyway(link: Path, root: Path, top: Path) -> bool:
    """Whether what a link points at is read in its own place, so that nothing is lost.

    It must be inside the project and outside the folders that are left out. A link among the
    tests must also point at tests.
    """
    target = link.resolve()
    folder = target.is_dir()
    if not target.is_relative_to(top):
        return False
    if not folder and not (target.is_file() and target.name.endswith((".py", ".json"))):
        return False
    parts = target.relative_to(top).parts
    for depth, name in enumerate(parts if folder else parts[:-1], start=1):
        if name in SKIP_FOLDERS or (top.joinpath(*parts[:depth]) / "pyvenv.cfg").exists():
            return False
    end = ("x.py",) if folder else ()
    linked = PurePosixPath(link.relative_to(root).as_posix(), *end).as_posix()
    return is_test_path(PurePosixPath(*parts, *end).as_posix()) or not is_test_path(linked)


def outside_links(root: Path, left_out: list[str]) -> list[str]:
    """One sentence for each link that unpacking left out, because it points outside the project.

    left_out holds the names in the archive, which start with its top folder. Links in folders
    that are never read are not named.
    """
    sentences = []
    for member in left_out:
        parts = PurePosixPath(member).parts[1:]
        folders = [root.joinpath(*parts[:depth]) for depth in range(1, len(parts))]
        if not parts or not SKIP_FOLDERS.isdisjoint(parts):
            continue
        if any((folder / "pyvenv.cfg").exists() for folder in folders):
            continue
        sentences.append(skip_sentence("/".join(parts), "it is a link to outside the project"))
    return sentences


def is_text(name: str) -> bool:
    """Whether a file name can be written in a record. On Linux a name can hold any bytes."""
    try:
        name.encode()
    except UnicodeEncodeError:
        return False
    return True


def read_file(path: Path, relative: str) -> tuple[SourceFile | None, str]:
    """Parse one file without running it, or return why it was skipped."""
    if not is_text(relative):
        return None, "its name is not valid UTF-8"
    if path.is_symlink():
        return None, "it is a symbolic link"
    # Reading a named pipe or a device would wait for ever, and no deadline can stop that.
    if path.exists() and not path.is_file():
        return None, "it is not a regular file"
    try:
        if path.stat().st_size > MAX_BYTES:
            return None, "it is larger than 1 MB"
        text = path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError:
        return None, "it is not valid UTF-8"
    except OSError:
        return None, "it could not be read"
    file = SourceFile(relative, is_test_path(relative), text)
    try:
        if relative.endswith(".py"):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                tree = ast.parse(text, filename=relative)
            python_facts(tree, file)
        else:
            json_facts(json.loads(text), file)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        # Python says MemoryError for code that is nested too deeply, however much memory there is.
        if relative.endswith(".py"):
            # Syntax newer than the Python that runs this tool cannot be read.
            return None, f"Python {sys.version_info.major}.{sys.version_info.minor} cannot parse it"
        return None, "it could not be parsed"
    return file, ""


# Facts gathered from one file. Signals for a rule are picked from these.


def python_facts(tree: ast.Module, file: SourceFile) -> None:
    """Collect string constants, attributes, dict keys and keyword arguments, with lines.

    The literal parts of an f-string are string constants too, so they are collected.
    Comments are not in the syntax tree, so a field named only in a comment is never seen.
    """
    stack: list[tuple[ast.AST, tuple[ast.AST, ...]]] = [(tree, ())]
    while stack:
        node, scope = stack.pop()
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            file.strings.append((node.value, node.lineno))
        elif isinstance(node, ast.Attribute):
            file.attributes.append((node.attr, node.end_lineno or node.lineno))
        elif isinstance(node, ast.Import):
            file.imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            # The name may be a module too: "from app import github" may mean app/github.py.
            module = node.module or ""
            names = [f"{module}.{alias.name}".lstrip(".") for alias in node.names]
            file.imports.update(filter(None, [module, *names]))
        elif isinstance(node, ast.Dict):
            for key in node.keys:
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    file.keys.append(mock_hit(file.path, key.lineno, key.value, scope))
        elif isinstance(node, ast.Call):
            for keyword in node.keywords:
                if keyword.arg is not None:
                    file.keys.append(mock_hit(file.path, keyword.lineno, keyword.arg, scope))
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            scope = (*scope, node)
        stack.extend((child, scope) for child in ast.iter_child_nodes(node))


def mock_hit(path: str, line: int, value: str, scope: tuple[ast.AST, ...]) -> Hit:
    """Name the test that holds a mock: path::Class::function, or only the path."""
    for index, node in enumerate(scope):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith(
            "test"
        ):
            classes = [outer.name for outer in scope[:index] if isinstance(outer, ast.ClassDef)]
            test_id = "::".join([path, *classes, node.name])
            return Hit(path, line, value, test_id, node.lineno)
    return Hit(path, line, value, path)


def json_facts(data: Any, file: SourceFile) -> None:
    """Collect the string values and object keys of a JSON document.

    json.loads gives no lines, so json_places finds them later, only for values that matter.
    """
    values, keys = file.json_values, file.json_keys
    stack = [data]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            keys.update(item)
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, str):
            values.add(item)


JSON_PART = re.compile(r'(?P<string>"[^"\\]*(?:\\.[^"\\]*)*")(?P<colon>[ \t\r\n]*:)?|[{}]')
"""One string of a document that json.loads could read, or the start or end of an object.

Only the name of a key has a colon next.
"""


def json_places(text: str, wanted: str, key: bool = True) -> list[tuple[int, int]]:
    """Each line and column where wanted stands as an object key, or as a string value.

    A string is read like json.loads reads it, so "merge_commit_sh\\u0061" is merge_commit_sha. If one
    object has the same key twice, json.loads keeps only the last one with its value, so the first
    one and everything in it do not count.
    """
    line, line_start, counted = 1, 0, 0
    top: list = []
    here, objects = top, []  # where a place is added, and the objects that are still open
    for match in JSON_PART.finditer(text):
        start = match.start()
        if new_lines := text.count("\n", counted, start):
            line += new_lines
            line_start = text.rindex("\n", counted, start) + 1
        counted = start
        if match.group() == "{":
            objects.append((here, {}))
        elif match.group() == "}":
            here, members = objects.pop()
            here.append(members)
        else:
            written, is_key = match["string"], match["colon"] is not None
            value = json.loads(written) if "\\" in written else written[1:-1]
            if is_key:
                here = objects[-1][1][value] = []
            if value == wanted and is_key == key:
                here.append((line, start - line_start + 1))
    places, waiting = [], [top]
    while waiting:
        for item in waiting.pop():
            if isinstance(item, dict):
                waiting.extend(item.values())
            else:
                places.append(item)
    return sorted(places)


# Signals for one rule.


def field_name(field_path: str) -> str:
    """The last part of a field path, without []: [].merge_commit_sha gives merge_commit_sha."""
    return field_path.split(".")[-1].replace("[]", "")


def route_segment(route: str) -> str:
    """The last part of a route that is not a {placeholder}: .../pulls/{pull_number} gives pulls."""
    parts = [part for part in route.split("/") if part and not part.startswith("{")]
    return parts[-1] if parts else ""


def versions(project: Project) -> list[Hit]:
    """Every GitHub API version in app code, in path and line order."""
    return sorted(
        hit for file in project.app() for hit in file.string_hits(lambda s: s in GITHUB_VERSIONS)
    )


def field_reads(project: Project, name: str) -> list[Hit]:
    """The string "<name>" or an attribute .<name> in app code. JSON files cannot read fields."""
    return sorted(
        Hit(file.path, line, value)
        for file in project.app()
        if file.path.endswith(".py")
        for value, line in [*file.strings, *file.attributes]
        if value == name
    )


def routes(project: Project, segment: str) -> list[Hit]:
    """String constants in app code that have the segment as a part, split on / and ?."""
    return sorted(
        hit
        for file in project.app()
        for hit in file.string_hits(lambda s: segment in re.split(r"[/?]", s))
    )


def mocks(project: Project, name: str) -> list[Hit]:
    """Dict keys, keyword arguments and JSON keys equal to the field, in test files."""
    return sorted(hit for file in project.tests() for hit in file.key_hits(name))


# The detector and the baseline.


def repository_name(repository: str) -> str:
    """The last part of the repository URL, made safe for a record id."""
    name = repository.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git").lower()
    return re.sub(r"[^a-z0-9.-]+", "-", name).strip(".-") or "repository"


@dataclass(frozen=True)
class Alert:
    """The app-code signals behind a rule's alert, shared by all its candidates."""

    rule: Rule
    field: str
    versions: list[Hit]
    """Every location of the newest version."""
    reads: list[Hit]
    routes: list[Hit]
    segment: str


def alerts(project: Project, rules: list[Rule]) -> list[Alert]:
    """Rules whose version, field read and route are all in app code. Mocks are checked later."""
    found = versions(project)
    if not found:
        return []
    newest = max(hit.value for hit in found)
    asked = [hit for hit in found if hit.value == newest]
    result = []
    for rule in rules:
        if newest < rule.api_version:
            continue
        segments = sorted({route_segment(match.route) for match in rule.matches})
        named = next(((s, hits) for s in segments if (hits := routes(project, s))), None)
        for name in sorted({field_name(match.field_path) for match in rule.matches}):
            reads = field_reads(project, name)
            if reads and named is not None:
                result.append(Alert(rule, name, asked, reads, named[1], named[0]))
    return result


def is_imported(path: str, imports: set[str]) -> bool:
    """Whether an import may mean this file. app.github fits src/app/github.py."""
    module = "/" + path.removesuffix(".py").removesuffix("/__init__")
    return any(module.endswith("/" + name.replace(".", "/")) for name in imports)


def importers(project: Project) -> dict[str, set[str]]:
    """For each Python app file, the app files that may import it.

    An import that fits several files counts for each of them. That can only connect too much.
    Python runs the __init__.py of every folder above a module before the module itself, so each
    file also imports those.
    """
    by_name = defaultdict(list)
    for file in project.app():
        if file.path.endswith(".py"):
            module = file.path.removesuffix(".py").removesuffix("/__init__")
            by_name[module.rsplit("/", 1)[-1]].append(file.path)
    found = defaultdict(set)
    for file in project.app():
        for name in file.imports:
            for path in by_name.get(name.rsplit(".", 1)[-1], ()):
                if is_imported(path, {name}):
                    found[path].add(file.path)
    paths = {file.path for file in project.app() if file.path.endswith(".py")}
    for path in paths:
        for folder in PurePosixPath(path).parents:
            if (package := (folder / "__init__.py").as_posix()) in paths:
                found[package].add(path)
    return found


def reached_from(paths: set[str], importing: dict[str, set[str]]) -> set[str]:
    """These files, and every file that imports one of them, directly or through others."""
    seen, waiting = set(paths), list(paths)
    while waiting:
        new = importing.get(waiting.pop(), set()) - seen
        seen |= new
        waiting.extend(new)
    return seen


def connected(alert: Alert, importing: dict[str, set[str]]) -> bool:
    """Whether one app file imports both a read of the field and the newest version.

    A file counts as importing itself, so one file with both is connected. A version in a JSON
    file is connected too, because no import could show who uses it.
    """
    named = {hit.path for hit in alert.versions}
    if any(not path.endswith(".py") for path in named):
        return True
    reads = {hit.path for hit in alert.reads}
    return not reached_from(reads, importing).isdisjoint(reached_from(named, importing))


def is_less_likely(candidate: Candidate) -> bool:
    return any(reason.startswith(LESS_LIKELY) for reason in candidate.reasons)


def closest(alert: Alert, hits: list[Hit], imports: set[str]) -> Hit:
    """The app line to show a person first. It never changes whether there is an alert.

    Files that the fake answer's own file imports come first, then files with more of the three
    signals, then the first path and line.
    """
    groups = [{hit.path for hit in found} for found in (alert.versions, alert.reads, alert.routes)]
    return min(
        hits,
        key=lambda hit: (
            not is_imported(hit.path, imports),
            -sum(hit.path in paths for paths in groups),
            hit,
        ),
    )


def gaps(project: Project) -> list[str]:
    """What static reading cannot know, for every candidate of this project."""
    found = sorted({hit.value for hit in versions(project)})
    result = [STATIC_GAP, *project.skipped]
    if len(found) > 1:
        result.append(
            f"App code holds more than one version ({', '.join(found)}). "
            "Some requests may ask for an older one."
        )
    return result


def detect(
    project: Project,
    rules: list[Rule],
    repository: str,
    commit: str,
    deadline: Deadline | None = None,
) -> list[Candidate]:
    """One candidate for each test mock of a field, for each rule that alerts.

    The less likely ones come last. The numbers in the ids do not depend on that.
    """
    candidates = []
    importing, unknown = importers(project), gaps(project)
    numbers = dict.fromkeys((rule.id for rule in rules), 0)
    imports = {file.path: file.imports for file in project.tests()}
    for alert in alerts(project, rules):
        likely = connected(alert, importing)
        found = mocks(project, alert.field)
        on_line = Counter((mock.path, mock.line) for mock in found)
        for mock in found:
            if deadline:
                deadline.check()
            numbers[alert.rule.id] += 1
            number = numbers[alert.rule.id]
            version, read, route = (
                closest(alert, hits, imports[mock.path])
                for hits in (alert.versions, alert.reads, alert.routes)
            )
            candidates.append(
                candidate(
                    alert,
                    mock,
                    version,
                    read,
                    route,
                    number,
                    repository,
                    commit,
                    unknown,
                    likely,
                    on_line[mock.path, mock.line],
                )
            )
    return sorted(candidates, key=is_less_likely)


def candidate(
    alert: Alert,
    mock: Hit,
    version: Hit,
    read: Hit,
    route: Hit,
    number: int,
    repository: str,
    commit: str,
    gaps: list[str],
    likely: bool,
    on_line: int,
) -> Candidate:
    """Build the Candidate record for one mock, as section 6 of the spec describes."""
    locations = [
        SourceLocation(role="mock", path=mock.path, line=mock.line),
        SourceLocation(role="version_header", path=version.path, line=version.line),
        SourceLocation(role="field_read", path=read.path, line=read.line),
    ]
    if mock.test_line is not None:
        locations.append(SourceLocation(role="test", path=mock.path, line=mock.test_line))
    name = alert.field
    found = (
        f"App code asks for {version.value} and reads {name}, and this test's fake answer "
        "still has it."
    )
    named = f"App code also names the route part {alert.segment} at {route.path}:{route.line}."
    reasons = [found, named]
    if mock.column and on_line > 1:
        reasons.append(
            f"This line holds {on_line} such fake answers. This one is at character {mock.column}."
        )
    if not likely:
        reasons.append(
            f"{LESS_LIKELY} no imports connect the code that reads {name} to the code that asks "
            f"for {version.value}, so the field may come from another request or mean something "
            "else. This check is unproven."
        )
    return Candidate(
        kind="candidate",
        schema_version=1,
        id=f"{repository_name(repository)}-{alert.rule.id}-{number}",
        rule_id=alert.rule.id,
        repository=repository,
        commit=commit,
        test_id=mock.test_id,
        scenario="current_version",
        observed_version=version.value,
        target_version=None,
        locations=locations,
        reasons=reasons,
        coverage_gaps=gaps,
    )


def baseline(project: Project, rules: list[Rule]) -> dict[str, list[Hit]]:
    """Plain search: every test file line that holds a rule's field as a whole word.

    The rule alerts when the list is not empty. Written before the detector was scored, and
    never tuned.
    """
    result: dict[str, list[Hit]] = {}
    for rule in rules:
        names = sorted({field_name(match.field_path) for match in rule.matches})
        pattern = re.compile("|".join(rf"\b{re.escape(name)}\b" for name in names))
        result[rule.id] = [
            Hit(file.path, number, line.strip())
            for file in project.tests()
            for number, line in enumerate(file.text.splitlines(), start=1)
            if pattern.search(line)
        ]
    return result


def load_rules(folder: Path) -> list[Rule]:
    """Load every rule in a folder, such as rules/github."""
    rules = []
    for path in sorted(folder.glob("*.json")):
        record = load_record(path.read_bytes())
        if not isinstance(record, Rule):
            # The file is wrong, not our code. Every command reports a ValueError in one line.
            raise ValueError(f"{path}: not a rule")  # noqa: TRY004
        rules.append(record)
    if not rules:
        raise ValueError(f"{folder}: no rule files")
    return rules


def run(
    folder: Path,
    repository: str,
    commit: str,
    out: Path,
    rules_folder: Path = RULES,
    show_baseline: bool = False,
    summary: Path | None = None,
) -> int:
    """The discover command: write one JSON file per candidate and print a count per rule.

    summary is a JSON file that says how much was read. Returns 0 when every file was read,
    INCOMPLETE when some were skipped and 2 when the command cannot start.
    """
    if not folder.is_dir():
        print(f"{folder}: not a folder", file=sys.stderr)
        return 2
    if out.is_dir() and any(out.glob("*.json")):
        print(f"{out}: already holds .json files; use an empty folder", file=sys.stderr)
        return 2
    # `auditor check` and `auditor report` read every .json file in the folder as a record.
    if summary and summary.resolve().is_relative_to(out.resolve()):
        print(f"{summary}: --summary must be a file outside the --out folder", file=sys.stderr)
        return 2
    rules = load_rules(rules_folder)
    deadline = Deadline(SCAN_SECONDS, "the scan")
    try:
        project = read_project(folder, deadline)
        candidates = detect(project, rules, repository, commit, deadline)
    except TooSlow as error:
        raise TooSlow(f"{folder}: {error}, so there is no answer") from error
    out.mkdir(parents=True, exist_ok=True)
    for candidate in candidates:
        text = candidate.model_dump_json(indent=2) + "\n"
        (out / f"{candidate.id}.json").write_text(text, encoding="utf-8")
    scan = scan_of(project)
    if summary:
        summary.parent.mkdir(parents=True, exist_ok=True)
        summary.write_text(scan.model_dump_json(indent=2) + "\n", encoding="utf-8")
    for rule in rules:
        found = [candidate for candidate in candidates if candidate.rule_id == rule.id]
        weak = sum(map(is_less_likely, found))
        print(
            f"{rule.id}: {len(found)} candidates"
            + (f", {weak} less likely (unproven)" if weak else "")
        )
    if show_baseline:
        for rule_id, hits in baseline(project, rules).items():
            verdict = f"alert, {len(hits)} matching lines" if hits else "no alert"
            print(f"baseline {rule_id}: {verdict}")
    if scan.complete:
        return 0
    print("\n".join(incomplete(scan.files_read, scan.files_skipped, scan.skipped)))
    return INCOMPLETE
