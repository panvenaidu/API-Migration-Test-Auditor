"""Command line entry point."""

import argparse
import math
import re
import shutil
import signal
import subprocess
import sys
import threading
from datetime import date
from importlib.metadata import version
from ipaddress import ip_address
from pathlib import Path
from unicodedata import bidirectional, category
from urllib.parse import unquote, urlsplit

import idna
from pydantic import ValidationError

from auditor import shipped
from auditor.apifiles import compare, draft_rule
from auditor.audit import run as audits
from auditor.audit.workspace import AuditError, archive_url, below_zero
from auditor.discover import detector
from auditor.records import Review, load_record
from auditor.replay.runner import replay
from auditor.reports.load import ReportError, load
from auditor.reports.page import REVIEWS, render
from auditor.terminal import printable

SIGNED = frozenset({"approve", "review", "approve-rule"})
"""Commands that record who decided. A name of spaces is no name."""

UNSEEN = re.compile(
    r"[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u3164\ufe00-\ufe0f\uffa0"
    r"\U000e0000-\U000e0fff\u2800\U0001d159]"
)
"""What Python calls printable although it shows nothing: the characters that Unicode lets programs
ignore (Default_Ignorable_Code_Point), and two blank signs."""

WRONG_PATH = "must have a valid path, such as /owner/my%20name"


def check(paths: list[Path]) -> int:
    """Validate record files. A directory means every .json file below it."""
    files: list[Path] = []
    failed = False
    for path in paths:
        found = sorted(path.rglob("*.json")) if path.is_dir() else [path]
        if not found:
            print(f"{path}: no .json files", file=sys.stderr)
            failed = True
        files += found
    for file in files:
        try:
            record = load_record(file.read_bytes())
        except (OSError, ValidationError) as error:
            print(f"{file}: {error}", file=sys.stderr)
            failed = True
        else:
            print(f"{file}: valid {record.kind} {record.id}")
    return 1 if failed else 0


def report(results: Path, candidates: Path, rules: Path, out: Path) -> int:
    """Write one HTML page from saved replay results."""
    try:
        cases = load(results, candidates, rules)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render(cases), encoding="utf-8")
    except (OSError, ReportError) as error:
        print(error, file=sys.stderr)
        return 1
    print(f"{out}: {len(cases)} case{'s' if len(cases) != 1 else ''}")
    return 0


def attempts(text: str) -> int:
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def duration(text: str) -> float:
    try:
        number = float(text)
    except ValueError:
        number = math.nan
    if not math.isfinite(number) or below_zero(text):
        raise argparse.ArgumentTypeError("must be a number, 0 or more")
    return abs(number)  # So -0 is saved as 0.


def commit_sha(text: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{40}", text):
        raise argparse.ArgumentTypeError("must be a full 40-character lowercase commit sha")
    return text


def api_version(text: str) -> str:
    # Python also reads dates such as 20260310, so the pattern stays.
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
            raise ValueError
        date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a date such as 2026-03-10") from None
    return text


def is_sign(letter: str) -> bool:
    """Whether this is a sign that shows, such as a heart or a plus, and no letter. Unicode also
    calls the Greek numeral sign one, but RFC 5892 allows that one, before a Greek letter."""
    return category(letter).startswith("S") and letter != "\u0375" and not UNSEEN.match(letter)


def hides(text: str) -> bool:
    """Whether it holds a character that nobody sees. U+FE0F may follow a sign, because keyboards
    add it to a heart to make it red."""
    return any(
        not letter.isprintable() or UNSEEN.match(letter)
        for before, letter in zip(" " + text, text, strict=False)
        if not (letter == "\ufe0f" and is_sign(before))
    )


def readable(part: str) -> str:
    """One part of a host name, in its own letters: münchen for xn--mnchen-3ya. Raises ValueError
    if it is malformed. The rules are those of RFC 5891 and 5892. Only signs such as a heart stay
    allowed, as in browsers."""
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", part):
        raise ValueError
    if not part.startswith("xn--"):
        return part
    text = part[4:].encode().decode("punycode")
    # There is one right way to write a name, and plain letters need no xn--.
    exact = text.encode("punycode").decode() == part[4:] and idna.uts46_remap(text) == text
    # idna knows newer letters than Python does, and cannot check them all without it.
    if text.isascii() or not exact or "Cn" in map(category, text):
        raise ValueError
    try:
        # Checks every letter, and its place where that matters: Persian and Indian names need
        # invisible joiners, but only between some letters. A q stands in for each sign.
        idna.check_label("".join("q" if is_sign(letter) else letter for letter in text))
    except idna.IDNABidiError:
        pass  # Its last check. host_name() makes it for all parts together, with the signs.
    return text


def host_name(text: str) -> str:
    """The host as a server knows it, or nothing if it is malformed. Asks no server. Browsers read
    letters in another width as the usual ones, so an address may look different and mean GitHub."""
    if "%" in text:  # ip_address() takes any text after it, as the zone of an IPv6 address.
        return ""
    try:
        return str(ip_address(text))
    except ValueError:
        pass
    try:
        letters = idna.uts46_remap(text).removesuffix(".").split(".")
        name = ".".join(
            part if part.isascii() else "xn--" + part.encode("punycode").decode()
            for part in letters
        )
        parts = [readable(part) for part in name.split(".")]
        # One part that is read from right to left, as in Hebrew, sets a rule for all parts.
        leftward = any(bidirectional(letter) in {"R", "AL", "AN"} for letter in "".join(parts))
        for part in parts:
            idna.check_bidi(part, check_ltr=leftward)
    except ValueError:  # Also every error of idna.
        return ""
    # A number as the last part, also a hex one, means an IPv4 address. A right one returned above.
    number = re.fullmatch(r"[0-9]+|0x[0-9a-f]*", parts[-1])
    return name if len(name) <= 253 and not number else ""


def repository_url(text: str) -> str:
    """An https address of a repository on any host. No message repeats the address, because a
    wrong one may hold a password."""
    if not text.startswith("https://"):
        raise argparse.ArgumentTypeError("must start with https://")
    # urlsplit() drops some of these without a word, so they are looked for first. The two joiners
    # may stand in a name. host_name() checks them there, and the path may not hide anything.
    seen = text.replace("\u200c", "").replace("\u200d", "")
    if "\\" in seen or " " in seen or hides(seen):
        raise argparse.ArgumentTypeError("must not hold spaces, backslashes or hidden characters")
    try:
        url = urlsplit(text)
        host, port = host_name(url.hostname or ""), url.port
    except ValueError:
        raise argparse.ArgumentTypeError("must have a valid host and port") from None
    if "@" in url.netloc:
        raise argparse.ArgumentTypeError("must not hold a user name, password or token")
    # urlsplit() drops the brackets, also those of the [v1.x] form that no server uses.
    if not host or ("[" in url.netloc and ":" not in host):
        raise argparse.ArgumentTypeError("must have a valid host, such as github.com")
    if port == 0 or url.netloc.endswith(":"):
        raise argparse.ArgumentTypeError("must have a port from 1 to 65535, or none")
    if "?" in text or "#" in text:
        raise argparse.ArgumentTypeError("must not hold a query (?) or a fragment (#)")
    try:
        path = unquote(url.path, errors="strict")
        # The name is read before decoding, so that %2F stays a part of it and separates nothing.
        name = unquote(url.path.rstrip("/").rsplit("/", 1)[-1], errors="strict")
    except UnicodeDecodeError:
        raise argparse.ArgumentTypeError(WRONG_PATH) from None
    broken = re.search(r'%(?![0-9A-Fa-f]{2})|["<>^`{|}\[\]]', url.path)
    if broken or "\\" in path or hides(path):
        raise argparse.ArgumentTypeError(WRONG_PATH)
    # Without .git, something must be left to be the name.
    name = re.sub(r"(\.git)+$", "", name, flags=re.IGNORECASE)
    if not name.strip() or "/" in name or {".", ".."} & {name, *path.split("/")}:
        raise argparse.ArgumentTypeError("must name a repository after the host")
    if host in {"github.com", "www.github.com"}:
        # An encoded slash separates nothing. So it stays encoded, and the pattern refuses it.
        shown = url.path if "%2F" in url.path.upper() else path
        on_github(f"https://github.com{shown}")
    return text


def on_github(text: str) -> None:
    try:
        archive_url(text, "")
    except AuditError:
        raise argparse.ArgumentTypeError("must be https://github.com/<owner>/<name>") from None


def github_url(text: str) -> str:
    """The audit downloads the project, and it can do that from GitHub only."""
    on_github(repository_url(text))
    return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="auditor", description="Audit tests for outdated API mocks."
    )
    parser.add_argument(
        "--version", action="version", version=version("api-migration-test-auditor")
    )
    commands = parser.add_subparsers(dest="command", required=True)
    check_parser = commands.add_parser("check", help="validate rule and result files")
    check_parser.add_argument("paths", nargs="+", type=Path)
    replay_parser = commands.add_parser("replay", help="run a reviewed case in isolated containers")
    replay_parser.add_argument("case", type=Path)
    replay_parser.add_argument("--out", type=Path, required=True, help="folder for results")
    replay_parser.add_argument(
        "--repeat", type=attempts, default=1, help="times to run each step (default 1)"
    )
    discover_parser = commands.add_parser(
        "discover", help="find tests whose fake answers still hold a removed field"
    )
    discover_parser.add_argument("folder", type=Path, help="project folder at a pinned commit")
    discover_parser.add_argument("--repository", type=repository_url, required=True)
    discover_parser.add_argument("--commit", type=commit_sha, required=True)
    discover_parser.add_argument("--out", type=Path, required=True, help="folder for candidates")
    discover_parser.add_argument(
        "--rules", type=Path, default=shipped.RULES, help="rule folder (default rules/github)"
    )
    discover_parser.add_argument(
        "--baseline", action="store_true", help="also print the plain-search baseline"
    )
    discover_parser.add_argument(
        "--summary", type=Path, help="JSON file that says how much was read and what was skipped"
    )
    report_parser = commands.add_parser("report", help="write an HTML page from saved results")
    report_parser.add_argument("results", type=Path, help="folder with runs and findings")
    report_parser.add_argument("--out", type=Path, required=True, help="HTML file to write")
    report_parser.add_argument(
        "--candidates", type=Path, default=Path("examples"), help="default examples"
    )
    report_parser.add_argument(
        "--rules", type=Path, default=shipped.RULES, help="rule folder (default rules/github)"
    )
    audit_parser = commands.add_parser(
        "audit", help="go from a project to a report, stopping for a person's approval"
    )
    audit_parser.add_argument("folder", type=Path, help="folder that keeps this audit")
    audit_parser.add_argument("--repository", type=github_url, help="needed the first time")
    audit_parser.add_argument("--commit", type=commit_sha, help="needed the first time")
    audit_parser.add_argument(
        "--archive", type=Path, help="use this .tar.gz of the commit instead of a download"
    )
    audit_parser.add_argument(
        "--repeat", type=attempts, default=3, help="times to run each step (default 3)"
    )
    audit_parser.add_argument("--again", action="store_true", help="replay finished cases again")
    audit_parser.add_argument(
        "--explain-with-ai",
        action="store_true",
        help="let a free AI model on this computer (Ollama) say what the app does with the field",
    )
    approve_parser = commands.add_parser(
        "approve", help="allow one drafted case to run, after reading it"
    )
    approve_parser.add_argument("folder", type=Path, help="folder that keeps the audit")
    approve_parser.add_argument("candidate", help="candidate id")
    approve_parser.add_argument("--reviewer", required=True, help="your name")
    approve_parser.add_argument("--minutes", type=duration, help="how long this case took you")
    approve_parser.add_argument(
        "--note", help="how the permission was given, if someone else runs this for you"
    )
    review_parser = commands.add_parser(
        "review", help="record what you concluded about one result, after checking the app's code"
    )
    review_parser.add_argument("folder", type=Path, help="folder that keeps the audit")
    review_parser.add_argument("candidate", help="candidate id")
    review_parser.add_argument("--reviewer", required=True, help="your name")
    review_parser.add_argument("--verdict", required=True, choices=REVIEWS)
    review_parser.add_argument(
        "--basis", required=True, help="what you checked yourself. A failed replay is not enough"
    )
    compare_parser = commands.add_parser(
        "compare", help="list the response fields that a newer GitHub API version removed"
    )
    compare_parser.add_argument("older", type=api_version, help="API version, such as 2022-11-28")
    compare_parser.add_argument("newer", type=api_version, help="API version, such as 2026-03-10")
    compare_parser.add_argument(
        "--revision", type=commit_sha, required=True, help="commit of github/rest-api-description"
    )
    draft_parser = commands.add_parser(
        "draft-rule", help="write a draft rule for one removed field, for a person to read"
    )
    yes_parser = commands.add_parser("approve-rule", help="use one draft rule, after reading it")
    yes_parser.add_argument("--reviewer", required=True, help="your name")
    yes_parser.add_argument(
        "--note", help="how the permission was given, if someone else runs this for you"
    )
    for rule_parser in (draft_parser, yes_parser):
        rule_parser.add_argument("field", help="name of the removed field, such as assignee")
    for file_parser in (compare_parser, draft_parser, yes_parser):
        file_parser.add_argument(
            "--folder", type=Path, default=Path("evaluation/api-files"), help="comparison folder"
        )
        file_parser.add_argument("--notes", type=Path, default=shipped.NOTES)
    for parser_with_rules in (
        audit_parser,
        approve_parser,
        review_parser,
        draft_parser,
        yes_parser,
    ):
        parser_with_rules.add_argument(
            "--rules", type=Path, default=shipped.RULES, help="rule folder (default rules/github)"
        )
    args = parser.parse_args(argv)
    before = stop_cleanly()
    try:
        return run(args)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(printable(f"{args.command}: {error}"), file=sys.stderr)
        return 1
    finally:
        if before is not None:
            signal.signal(signal.SIGTERM, before)


def stop_cleanly():
    """Make a request to end, such as a cancelled CI job or `timeout`, stop like an error does, so
    that containers and half-made files are removed. Returns the handler to put back."""
    # Only the main thread may set it. Whoever started us with the signal ignored keeps that.
    if threading.current_thread() is not threading.main_thread():
        return None
    if signal.getsignal(signal.SIGTERM) is signal.SIG_IGN:
        return None

    def stop(number: int, _) -> None:
        signal.signal(number, signal.SIG_IGN)  # A second one must not break the cleaning up.
        raise SystemExit(128 + number)

    return signal.signal(signal.SIGTERM, stop)


def run(args: argparse.Namespace) -> int:
    """Start one command. Most of them report their own errors, and main() the rest."""
    if args.command in SIGNED and not args.reviewer.strip():
        raise ValueError("--reviewer may not be empty")
    if args.command == "audit":
        return audits.audit(
            args.folder,
            args.rules,
            args.repository,
            args.commit,
            args.archive,
            args.repeat,
            args.again,
            args.explain_with_ai,
        )
    if args.command == "approve":
        return audits.approve(
            args.folder, args.rules, args.candidate, args.reviewer, args.minutes, args.note
        )
    if args.command == "review":
        if not args.basis.strip():
            raise ValueError("--basis may not be empty")
        given = Review(
            reviewer=args.reviewer, reviewed=date.today(), verdict=args.verdict, basis=args.basis
        )
        return audits.review(args.folder, args.rules, args.candidate, given)
    if args.command == "compare":
        out = args.folder / "comparison.json"
        return compare.run(args.older, args.newer, args.revision, args.notes, out)
    if args.command == "draft-rule":
        return draft_rule.run_draft(args.folder, args.field, args.notes, args.rules)
    if args.command == "approve-rule":
        if shipped.own_rules(args.rules):
            print(
                "approve-rule would change the installed tool, and an update would undo it. "
                "Run it in a clone of the repository, or name your own folder with --rules",
                file=sys.stderr,
            )
            return 1
        return draft_rule.run_approve(
            args.folder, args.field, args.notes, args.rules, args.reviewer, args.note
        )
    if args.command == "check":
        return check(args.paths)
    if args.command == "report":
        return report(args.results, args.candidates, args.rules, args.out)
    if args.command == "discover":
        return detector.run(
            args.folder,
            args.repository,
            args.commit,
            args.out,
            args.rules,
            args.baseline,
            args.summary,
        )
    if not (shutil.which("docker") and shutil.which("uv")):
        print("replay needs Docker and uv", file=sys.stderr)
        return 2
    return 0 if replay(args.case, args.out, args.repeat) else 1
