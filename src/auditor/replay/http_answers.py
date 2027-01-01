"""Runs inside the container as a pytest plugin. Changes HTTPX mock responses that a rule matches.

Both replay arms use it, so the plugin itself cannot explain a difference. It also logs every
request with its status and a digest. The runner compares the two arms, to see whether the application asked
for something new once the field was gone.
"""

import hashlib
import json
import os
import re
import sys
import weakref
from datetime import date
from urllib.parse import quote

import httpx
import pytest

MODE = os.environ["AUDITOR_MODE"]
RULE = json.loads(os.environ["AUDITOR_HTTP"])
CHECKED = weakref.WeakSet()
"""Answers that came through HTTPX's own fake, so changed() has already seen them."""


def say(*words):
    # Tests may redirect sys.stdout. The real one still reaches the log.
    print("\n" + " ".join(words), file=sys.__stdout__, flush=True)


def matches_route(route, path):
    """Each {name} in a documented route stands for one path segment."""
    pattern = re.sub(r"\\\{\w+\\\}", "[^/]+", re.escape(route))
    return re.fullmatch(pattern, path) is not None


def remove(body, field_path):
    """Remove a field and say how often it was there. [] means every item of a list."""
    head, _, rest = field_path.partition(".")
    if head == "[]":
        return sum(remove(item, rest) for item in body) if isinstance(body, list) else 0
    if not isinstance(body, dict) or head not in body:
        return 0
    if rest:
        return remove(body[head], rest)
    del body[head]
    return 1


def last_key(field_path):
    """The key that remove() takes out, read in the same way. Only a part that is [] and nothing
    else means a list, so in name[old] each letter belongs to the key."""
    key = None
    while field_path:
        head, _, field_path = field_path.partition(".")
        if head != "[]":
            key = head
    return key


def is_empty(response):
    """Whether an answer holds nothing at all. Nobody knows that of a stream before it is read."""
    try:
        return not response.content.strip()
    except httpx.StreamError:
        return False


def has_key(body, fields):
    """Whether a field name is anywhere in the body, including outside the rule's paths."""
    keys = {last_key(field) for field in fields}
    pending = [body]
    while pending:
        part = pending.pop()
        if isinstance(part, dict):
            if keys.intersection(part):
                return True
            pending.extend(part.values())
        elif isinstance(part, list):
            pending.extend(part)
    return False


def rebuilt(response, body, request):
    """The response with this body. Both arms use the same JSON round trip, so the encoding cannot
    explain the result."""
    headers = [
        (name, value)
        for name, value in response.headers.multi_items()
        if name not in ("content-length", "content-encoding")
    ]
    return httpx.Response(response.status_code, headers=headers, json=body, request=request)


def is_older(version):
    """Whether a request clearly asks for a version from before the rule's one. A missing header, a
    newer version or a text that is no date does not say that."""
    try:
        asked = date.fromisoformat(version)
        target = date.fromisoformat(RULE["api_version"])
    except ValueError:
        return False
    return version == asked.isoformat() and asked < target


def word(value):
    """A host or a version as one word of the log. The runner must never miss such a line."""
    return value if re.fullmatch(r"[\w.:-]{1,253}", value) else "unreadable"


def changed(request, response, ours_to_change=True):
    """The response after a JSON round trip, without the removed fields in the change arm.

    With ours_to_change=False it takes nothing out and only logs that the field is there.

    Only an answer that the tool changed is known to be without the field. The log names every
    other one that may still have it, in both arms.
    """
    path = request.url.path
    fields = {
        match["field_path"]
        for match in RULE["matches"]
        if request.method == match["method"]
        and response.status_code == match["status"]
        and matches_route(match["route"], path)
    }
    if not fields or is_empty(response):
        return response
    try:
        data = response.json()
        same = rebuilt(response, data, request)
    except (ValueError, RecursionError, httpx.StreamError):
        same = None
    host, version = request.url.host, request.headers.get(RULE["version_header"], "none")
    ours, older = host == RULE["host"], is_older(version)
    # The tool takes fields out of JSON only. The test gets any other answer as it is, in both arms.
    # What the app can read there is not ours to guess: names can be escaped, packed or encoded.
    if not same:
        if not (ours and older):
            say("unread", request.method, shown(path))
        return response
    # The right route with the wrong host or version is left alone, but a person should hear why.
    # The two are told apart, because only an older version of the API itself is no doubt.
    if not ours or version != RULE["api_version"]:
        if has_key(data, fields):
            if not ours:
                say("other", "host", word(host))
            if version != RULE["api_version"]:
                say("other" if older else "unclear", "version", word(version))
        return response
    for field in sorted(fields) if ours_to_change else ():
        for _ in range(remove(data, field)):
            say(MODE, RULE["api_version"], shown(path), field)
    # A copy can be left in a place that the rule does not name. The app can still read it there.
    if has_key(data, fields):
        say("unread", request.method, shown(path))
    return rebuilt(response, data, request) if MODE == "omit" else same


def identity(request):
    """A short digest that tells two requests to the same path apart. It shows none of its parts,
    because an address or a body may hold a key."""
    try:
        body = request.content
    except httpx.RequestNotRead:
        # Nobody can say if this is the same request, so it never equals another one.
        body = os.urandom(16)
    url = request.url
    chosen = [request.headers.get(name) for name in (RULE["version_header"], "accept")]
    parts = [request.method, url.scheme, url.raw_host, url.port, url.raw_path, *chosen, body]
    return hashlib.sha256(repr(parts).encode()).hexdigest()[:16]


def shown(path):
    """A path on one line. A line break or another control character inside it stays escaped, so
    it cannot split a line of the log. Spaces and letters stay readable."""
    return "".join(char if char.isprintable() else quote(char, errors="replace") for char in path)


def log(request, status):
    say("request", request.method, shown(request.url.path), status, identity(request))


def finish(request, response):
    log(request, str(response.status_code))
    answer = changed(request, response)
    CHECKED.add(answer)
    return answer


def refuse(request):
    """Many fakes raise an error for a request they do not know."""
    log(request, "error")


def is_api(request):
    return request.url.host == RULE["host"]


def look(request, response):
    """Check an answer that the client got in another way, such as a fake with its own transport
    class. The tool does not change it, so the field may still be in it.

    Requests to other hosts are not logged here. One can go to the app itself, through a test
    client, and an error there is the app's own answer.
    """
    if response in CHECKED:
        return
    if is_api(request):
        log(request, str(response.status_code))
    # In the control arm the field belongs in every answer. Only the other arm can be wrong.
    if MODE == "omit":
        changed(request, response, ours_to_change=False)


def watch(monkeypatch):
    """Every answer that a client gets passes here, whatever made it. If HTTPX ever renames this
    method, each replayed test ends with an error, and never with a wrong result."""
    synchronous = httpx.Client._send_single_request
    asynchronous = httpx.AsyncClient._send_single_request

    def send(client, request, *args, **kwargs):
        try:
            response = synchronous(client, request, *args, **kwargs)
        except Exception:
            if is_api(request):
                refuse(request)
            raise
        look(request, response)
        return response

    async def send_async(client, request, *args, **kwargs):
        try:
            response = await asynchronous(client, request, *args, **kwargs)
        except Exception:
            if is_api(request):
                refuse(request)
            raise
        look(request, response)
        return response

    monkeypatch.setattr(httpx.Client, "_send_single_request", send)
    monkeypatch.setattr(httpx.AsyncClient, "_send_single_request", send_async)


@pytest.fixture(autouse=True)
def auditor_http_answers(monkeypatch):
    watch(monkeypatch)
    synchronous = httpx.MockTransport.handle_request
    asynchronous = httpx.MockTransport.handle_async_request

    def handle(transport, request):
        try:
            response = synchronous(transport, request)
        except Exception:
            refuse(request)
            raise
        return finish(request, response)

    async def handle_async(transport, request):
        try:
            response = await asynchronous(transport, request)
        except Exception:
            refuse(request)
            raise
        return finish(request, response)

    monkeypatch.setattr(httpx.MockTransport, "handle_request", handle)
    monkeypatch.setattr(httpx.MockTransport, "handle_async_request", handle_async)
