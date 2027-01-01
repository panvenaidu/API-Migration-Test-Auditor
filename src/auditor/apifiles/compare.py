"""Compare two OpenAPI files and list every response field that only the older one has.

The files describe each answer as a schema. The comparison lists all field paths of every
successful JSON answer in both files. A path that is only in the older file is a removed field.
When a whole object is gone, only the object is reported, not each field inside it.

Neither GitHub's files nor its change notes are complete, so each removed field is also matched
with the notes, and every difference is kept for a person to read.
"""

import hashlib
import json
import re
import sys
import urllib.request
from collections import defaultdict
from datetime import date
from email.message import Message
from http.client import HTTPException
from pathlib import Path
from typing import Any, Literal

from pydantic import JsonValue

from auditor.evidence.notes import Corpus, Note
from auditor.records import Model, Sha256, Text, Url

LARGEST = 100 * 1024 * 1024
"""Most bytes to read from one download. GitHub's files have about 15 MB."""
METHODS = ("get", "post", "put", "patch", "delete")
ANY_KEY = "*"
"""Stands for a key that the API chooses, such as a digest. A rule cannot express this yet."""
FILES = (
    "https://raw.githubusercontent.com/github/rest-api-description/{revision}"
    "/descriptions/api.github.com/api.github.com.{version}.json"
)

type Fields = dict[str, dict[str, Any]]
"""Field path, written as in a rule, to the schema of its value."""


class ApiFile(Model):
    api_version: Text
    url: Url
    sha256: Sha256


class NoteOnly(Model):
    """An endpoint that a note lists, but where the files show no removal."""

    endpoint: Text
    reason: Literal[
        "the older file does not have the field here",
        "the newer file still has the field here",
        "the older file does not have this endpoint",
        "the newer file does not have this endpoint",
        "something larger that held the field is gone here",
    ]


class NoteLink(Model):
    number: int
    names_field: bool
    """False when the note names no field at all, and only its endpoints fit."""
    both: list[Text]
    notes_only: list[NoteOnly]
    files_only: list[Text]


class RemovedField(Model):
    field: Text
    paths: dict[Text, list[Text]]
    """Field path to the answers that lost it, each written as "GET /rate_limit 200"."""
    still_there: list[Text]
    """Of those answers, the ones that keep a field with this name in another place."""
    sample: JsonValue
    """A made-up value of the right type, for the examples of a rule."""
    notes: list[NoteLink]

    @property
    def endpoints(self) -> list[str]:
        return sorted({endpoint(answer) for found in self.paths.values() for answer in found})


class Comparison(Model):
    older: ApiFile
    newer: ApiFile
    compared: date
    notes_url: Url
    notes_sha256: Sha256
    answers_compared: int
    not_compared: list[Text]
    """Successful JSON answers of the older file that the newer one does not have."""
    removed: list[RemovedField]


def endpoint(answer: str) -> str:
    """Drop the status: "GET /rate_limit 200" gives "GET /rate_limit"."""
    return answer.rpartition(" ")[0]


def same(text: str) -> str:
    """Placeholders may have another name in the notes than in the files."""
    return re.sub(r"\{[^}]*\}", "{}", text)


def join(before: str, after: str) -> str:
    return f"{before}.{after}" if after else before


def part(
    node: dict[str, Any], key: str, kind: type | tuple[type, ...], default: Any, label: str = ""
) -> Any:
    """One part of the file, which must have the right type. A wrong one would hold no fields, and
    then look like an answer that lost nothing."""
    value = node.get(key, default)
    if not isinstance(value, kind):
        raise TypeError(f"{label or key} has the wrong type: {json.dumps(value)[:40]}")
    return value


class Schemas:
    """Reads the schemas of one file. Shared parts are worked out once."""

    def __init__(self, document: dict[str, Any]) -> None:
        self.document = document
        self.known: dict[str, Fields] = {}
        self.open: set[str] = set()
        self.cuts = 0

    def target(self, reference: str) -> dict[str, Any]:
        """The object that a reference means. What may refer to another place is always an object,
        so anything else there would be passed over as if it held nothing."""
        if not reference.startswith("#/"):
            raise ValueError(f"{reference}: only references inside the file are supported")
        node: Any = self.document
        for part in reference[2:].split("/"):
            node = node[part.replace("~1", "/").replace("~0", "~")]
        if not isinstance(node, dict):
            raise TypeError(f"{reference} has the wrong type: {json.dumps(node)[:40]}")
        return node

    def resolve(self, node: dict[str, Any]) -> dict[str, Any]:
        seen = set()
        while "$ref" in node:
            reference = node["$ref"]
            if reference in seen:
                raise ValueError(f"{reference}: only refers to itself")
            seen.add(reference)
            node = self.target(reference)
        return node

    def fields(self, node: dict[str, Any]) -> Fields:
        """Every field below a schema. If an answer has several forms, a field of any counts."""
        if "$ref" in node:
            reference = node["$ref"]
            if reference in self.known:
                return self.known[reference]
            if reference in self.open:
                self.cuts += 1
                return {}  # The schema contains itself. Its fields are already being listed.
            before = self.cuts
            self.open.add(reference)
            inside = self.fields(self.target(reference))
            self.open.remove(reference)
            if self.cuts == before:  # A list that was cut short depends on where it started.
                self.known[reference] = inside
            return inside
        found: Fields = {}
        for form in ("allOf", "oneOf", "anyOf"):
            for one in part(node, form, list, []):
                found = {**self.fields(one), **found}
        children = dict(part(node, "properties", dict, {}))
        # True and False are allowed here. They say if there may be more, but not what.
        for key, name in (("items", "[]"), ("additionalProperties", ANY_KEY)):
            if isinstance(inner := part(node, key, (dict, bool), True), dict):
                children[name] = inner
        for name, child in children.items():
            found[name] = child
            found.update({join(name, path): one for path, one in self.fields(child).items()})
        return found

    def routes(self) -> list[tuple[str, dict[str, Any]]]:
        return [item for item in self.document["paths"].items() if not item[0].startswith("x-")]

    def answers(self) -> dict[str, Fields]:
        """The fields of every successful JSON answer, by method, route and status."""
        found = {}
        for route, methods in self.routes():
            for method in METHODS:
                for status, response in methods.get(method, {}).get("responses", {}).items():
                    if status.startswith("x-"):
                        continue
                    content = part(self.resolve(response), "content", dict, {})
                    # Every JSON entry must be an object, also one that names no schema.
                    kinds = [
                        self.resolve(part(content, name, dict, None, f"{name} media entry"))
                        for name in content
                        if "json" in name.lower()
                    ]
                    schemas = [
                        part(kind, "schema", dict, None) for kind in kinds if "schema" in kind
                    ]
                    if status.startswith("2") and schemas:
                        fields: Fields = {}
                        for schema in schemas:
                            fields = {**self.fields(schema), **fields}
                        found[f"{method.upper()} {route} {status}"] = fields
        return found

    def endpoints(self) -> set[str]:
        return {
            f"{method.upper()} {route}"
            for route, methods in self.routes()
            for method in METHODS
            if method in methods
        }

    def first_form(self, node: dict[str, Any]) -> dict[str, Any]:
        """The schema itself, or the first of its forms."""
        seen: list[dict[str, Any]] = []
        while True:
            node = self.resolve(node)
            if any(node is known for known in seen):
                raise ValueError("a schema has itself as its first form")
            seen.append(node)
            parts = next((node[f] for f in ("allOf", "oneOf", "anyOf") if node.get(f)), None)
            if not parts:
                return node
            node = parts[0]

    def sample(self, node: dict[str, Any], deep: bool = True) -> JsonValue:
        """A small made-up value. An object gets its first two simple required fields."""
        node = self.first_form(node)
        kind = node.get("type", "string")
        if isinstance(kind, list):  # OpenAPI 3.1 may list several types, such as null.
            kind = next((name for name in kind if name != "null"), "string")
        if "properties" in node or kind == "object":
            if not deep:
                return {}
            simple = [
                (name, value)
                for name, part in node.get("properties", {}).items()
                if name in node.get("required", [])
                and not isinstance(value := self.sample(part, False), dict | list)
            ]
            return dict(simple[:2])
        kinds: dict[str, JsonValue] = {"boolean": True, "integer": 1, "number": 1, "array": []}
        return kinds.get(kind, "example")


def field_name(path: str) -> str:
    """The last named part: [].assignee gives assignee."""
    return next((p for p in reversed(path.split(".")) if p not in ("[]", ANY_KEY)), path)


def named_in(note: Note) -> set[str]:
    """Words a note marks as names, such as `rate` or "assignee"."""
    text = f"{note.title}\n{note.body}"
    return set(re.findall(r"`(\w+)`", text)) | set(re.findall(r'"(\w+)"', text))


def names_by_endpoint(answers: dict[str, Fields]) -> dict[str, set[str]]:
    """The field names in every successful answer of an endpoint, whatever its status."""
    found: dict[str, set[str]] = defaultdict(set)
    for answer, fields in answers.items():
        found[same(endpoint(answer))] |= {field_name(path) for path in fields}
    return found


def link(
    note: Note,
    name: str,
    endpoints: list[str],
    older: Schemas,
    newer: Schemas,
    older_names: dict[str, set[str]],
    newer_names: dict[str, set[str]],
) -> NoteLink | None:
    """How a note and the files agree about one field, or None when the note is about another."""
    ours = {same(text): text for text in endpoints}
    theirs = {same(text): text for text in note.endpoints}
    both = ours.keys() & theirs.keys()
    names = named_in(note)
    if not both or (name not in names if names else both != ours.keys()):
        return None
    in_older, in_newer = ({same(e) for e in part.endpoints()} for part in (older, newer))
    only = []
    for text in sorted(theirs.keys() - ours.keys()) if names else []:
        if text not in in_older:
            reason = "the older file does not have this endpoint"
        elif text not in in_newer:
            reason = "the newer file does not have this endpoint"
        elif name not in older_names.get(text, ()):
            reason = "the older file does not have the field here"
        elif name in newer_names.get(text, ()):
            reason = "the newer file still has the field here"
        else:
            reason = "something larger that held the field is gone here"
        only.append(NoteOnly(endpoint=theirs[text], reason=reason))
    return NoteLink(
        number=note.number,
        names_field=bool(names),
        both=sorted(ours[text] for text in both),
        notes_only=only,
        files_only=sorted(ours[text] for text in ours.keys() - theirs.keys()),
    )


def compare(
    older_file: dict[str, Any], newer_file: dict[str, Any], notes: list[Note]
) -> tuple[list[RemovedField], int, list[str]]:
    """The removed fields, the number of answers compared, and the answers that were not."""
    older, newer = Schemas(older_file), Schemas(newer_file)
    before, after = older.answers(), newer.answers()
    shared = [answer for answer in before if answer in after]
    places: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    samples: dict[str, JsonValue] = {}
    keeps: dict[str, set[str]] = defaultdict(set)
    names = names_by_endpoint(before), names_by_endpoint(after)
    for answer in shared:
        gone = before[answer].keys() - after[answer].keys()
        left = {field_name(path) for path in after[answer] if not path.endswith(("[]", ANY_KEY))}
        for path in sorted(gone):
            parts = path.split(".")
            if parts[-1] in ("[]", ANY_KEY):
                continue  # The list itself changed or is gone. Its fields are reported.
            around = (parts[:end] for end in range(1, len(parts)))
            if any(".".join(p) in gone for p in around if p[-1] not in ("[]", ANY_KEY)):
                continue  # The object around it is gone, and that is reported.
            name = parts[-1]
            places[name][path].append(answer)
            samples.setdefault(name, older.sample(before[answer][path]))
            if name in left:
                keeps[name].add(answer)
    removed = []
    for name in sorted(places):
        paths = {path: sorted(found) for path, found in sorted(places[name].items())}
        endpoints = sorted({endpoint(answer) for found in paths.values() for answer in found})
        links = (link(note, name, endpoints, older, newer, *names) for note in notes)
        removed.append(
            RemovedField(
                field=name,
                paths=paths,
                still_there=sorted(keeps[name]),
                sample=samples[name],
                notes=[found for found in links if found],
            )
        )
    return removed, len(shared), sorted(before.keys() - after.keys())


def ask(url: str) -> Any:
    """The server's answer. Some versions of Python fail by themselves on a very long size."""
    try:
        return urllib.request.urlopen(url, timeout=60)
    except ValueError as error:
        raise ValueError(f"{url}: the server told no usable size of the download") from error


def download(url: str) -> tuple[bytes, str]:
    try:
        with ask(url) as response:
            if not response.url.startswith("https://"):
                raise ValueError(f"{url}: was sent on to an address without https")
            data = response.read(LARGEST + 1)
            told = None if response.chunked else told_length(response.headers)
    except HTTPException as error:
        raise ValueError(f"{url}: the download stopped halfway ({error!r})") from error
    if len(data) > LARGEST:
        raise ValueError(f"{url}: larger than {LARGEST} bytes")
    # Python says nothing when a download with a known length ends early and we read in parts.
    if told not in (None, len(data)):
        raise ValueError(f"{url}: the download stopped halfway ({len(data)} of {told} bytes)")
    return data, hashlib.sha256(data).hexdigest()


def told_length(headers: Message) -> int | None:
    """The size that the server told, or None if it told none. HTTP allows spaces around the number,
    and the same number twice. Anything else leaves the end of the answer unknown."""
    lines = headers.get_all("Content-Length", [])
    told = {number.strip(" \t") for line in lines for number in line.split(",")}
    if not told:
        return None
    if len(told) > 1 or not re.fullmatch("[0-9]{1,18}", number := told.pop()):
        raise ValueError(f"the server told no usable size of the download: {lines}")
    return int(number)


def fetch(version: str, revision: str) -> tuple[ApiFile, dict[str, Any]]:
    """Download GitHub's file for one version, at a fixed revision."""
    url = FILES.format(revision=revision, version=version)
    data, digest = download(url)
    document = json.loads(data)
    try:
        problem = not_openapi(document)
    except (LookupError, TypeError, AttributeError, ValueError) as error:
        problem = repr(error)
    if problem:
        raise ValueError(f"{url}: not an OpenAPI file that this tool can read ({problem})")
    return ApiFile(api_version=version, url=url, sha256=digest), document


def not_openapi(document: Any) -> str | None:
    """Why this is no OpenAPI 3 file with answers in it, or None. Without this check, another file
    could look like an API that lost nothing."""
    if not isinstance(document, dict):
        return "it is not an object"
    version = document.get("openapi")
    if not (isinstance(version, str) and re.fullmatch(r"3\.\d+\.\d+(-\S+)?", version)):
        return "it does not say that it uses OpenAPI 3"
    info, routes = document.get("info"), document.get("paths")
    if not isinstance(info, dict) or not (
        is_text(info.get("title")) and is_text(info.get("version"))
    ):
        return "it has no title and version"
    if not (isinstance(routes, dict) and routes):
        return "it has no paths"
    schemas = Schemas(document)
    for route, methods in schemas.routes():
        if not (route.startswith("/") and isinstance(methods, dict)):
            return f"{route} is not a path with methods"
        if "$ref" in methods:
            return f"{route} only refers to another place, and this tool does not follow that"
        # A method that is not there is fine. One that is there must say what it answers.
        for method in METHODS:
            if method in methods and (problem := bad_responses(schemas, methods[method])):
                return f"{method.upper()} {route} {problem}"
    return None


def is_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def bad_responses(schemas: Schemas, operation: Any) -> str | None:
    """What is wrong with the answers of one method, or None."""
    responses = operation.get("responses") if isinstance(operation, dict) else None
    if not (isinstance(responses, dict) and responses):
        return "has no responses"
    for status, response in responses.items():
        if status.startswith("x-"):
            continue
        if not re.fullmatch(r"[1-5](\d\d|XX)|default", status):
            return f"has a response with the status {status!r}"
        if not isinstance(response, dict):
            return f"has no usable response {status}"
        if not isinstance(schemas.resolve(response).get("description"), str):
            return f"has a response {status} without a description"
    return None


def table(comparison: Comparison) -> str:
    """One line per removed field that a note names. The others are only counted."""
    lines = [f"{'field':<52} {'files':>5} {'notes':>5} {'both':>5}  note"]
    unnamed = []
    for item in comparison.removed:
        named = [note for note in item.notes if note.names_field]
        if not named:
            unnamed.append(item.field)
        for note in named:
            listed = len(note.both) + len(note.notes_only)
            counts = f"{len(item.endpoints):>5} {listed:>5} {len(note.both):>5}"
            lines.append(f"{item.field:<52} {counts}  {note.number}")
    lines.append(f"Removed fields that no note names: {len(unnamed)}")
    return "\n".join(lines)


def run(older: str, newer: str, revision: str, notes_file: Path, out: Path) -> int:
    """The compare command: download both files, compare them and save the result."""
    try:
        corpus = Corpus.model_validate_json(notes_file.read_bytes())
        if corpus.api_version != newer:
            raise ValueError(f"{notes_file}: has notes for {corpus.api_version}, not {newer}")
        if (actual := download(corpus.source_url)[1]) != corpus.source_sha256:
            raise ValueError(f"notes: expected sha256 {corpus.source_sha256}, got {actual}")
        older_file, older_document = fetch(older, revision)
        newer_file, newer_document = fetch(newer, revision)
        try:
            removed, count, missing = compare(older_document, newer_document, corpus.notes)
        except (LookupError, TypeError, AttributeError, ValueError, RecursionError) as error:
            raise ValueError(
                f"one of the files is not an OpenAPI file that this tool can read ({error!r})"
            ) from error
        if not count:
            raise ValueError("the two files have no JSON answer in common, so nothing was compared")
        comparison = Comparison(
            older=older_file,
            newer=newer_file,
            compared=date.today(),
            notes_url=corpus.source_url,
            notes_sha256=corpus.source_sha256,
            answers_compared=count,
            not_compared=missing,
            removed=removed,
        )
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(comparison.model_dump_json(indent=1) + "\n", encoding="utf-8")
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    print(table(comparison))
    print(f"{out}: {len(removed)} removed fields in {count} answers")
    return 0
