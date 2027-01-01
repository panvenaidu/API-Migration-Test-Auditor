"""Download and unpack a project that nobody has checked, without risk to this computer.

The project decides how large its archive is and what is in it. So every limit here holds while
the bytes arrive, and nothing relies on the sizes that the archive claims. Size limits do not
bound time, so downloading and unpacking have deadlines of their own.
"""

import gzip
import hashlib
import shutil
import sys
import tarfile
import time
import urllib.request
from collections.abc import Callable, Iterator
from http.client import HTTPException, HTTPResponse
from pathlib import Path
from typing import BinaryIO

MB = 1024**2
MAX_ARCHIVE = 500 * MB
MAX_UNPACKED = 2048 * MB
MAX_ENTRIES = 200_000
MAX_READ = 16 * MB
"""Largest single read while unpacking. Files are read in small parts."""
MAX_HEADERS = 64 * 1024
"""Most bytes that may describe one entry. tarfile keeps them in memory, and copies some of them
for each further header, so a small archive could fill it. Two longest names need 11,000."""
MAX_SHARED = 100
"""Most values that an archive may set for all its entries at once. GitHub's archives set one."""
MAX_NAME = 4096
"""Linux cannot open a longer path."""
MAX_NAMES = 64 * MB
"""Most memory for all names and link targets together. tarfile keeps them until the end."""
OVERHEAD = 4096
"""More bytes than one entry adds to a tar besides its content: headers, a long name, padding."""
DOWNLOAD_SECONDS = 900
"""Longest time for one download. The largest allowed archive needs 600 KB a second for it."""
UNPACK_SECONDS = 120
"""Longest time for unpacking one archive. Real projects take seconds. A made-up archive of a few
MB can keep Python busy for many minutes within every size limit."""

type Filter = Callable[[tarfile.TarInfo, str], tarfile.TarInfo | None]
"""Checks one entry before it is written. None leaves it out, and an error stops everything."""


class ArchiveError(ValueError):
    """The archive cannot be used. The message says why."""


class TooLarge(ArchiveError):
    """It is over a limit."""


class TooSlow(ArchiveError):
    """It took longer than a deadline."""


class Deadline:
    """A time limit that the work checks itself, between small steps, so that it stops in a clean
    place and removes what it made."""

    def __init__(self, seconds: float, what: str = "it") -> None:
        self.seconds, self.what = seconds, what
        self.end = time.monotonic() + seconds

    def check(self) -> None:
        if time.monotonic() > self.end:
            raise TooSlow(f"{self.what} took more than {self.seconds:g} seconds")


def pieces(
    file: BinaryIO, name: str, limit: int, deadline: Deadline | None = None
) -> Iterator[bytes]:
    """Read a file piece by piece, and stop as soon as it has more than limit bytes."""
    size = 0
    # read() of an HTTP answer waits for the whole piece, and a server that sends a byte now and
    # then would keep it for ever. read1() gives what has arrived.
    read = file.read1 if deadline and isinstance(file, HTTPResponse) else file.read
    while data := read(min(MB, limit + 1)):
        if deadline:
            deadline.check()
        size += len(data)
        if size > limit:
            raise TooLarge(f"{name}: larger than {limit} bytes")
        yield data


def sha256(path: Path, limit: int = MAX_ARCHIVE) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for data in pieces(file, str(path), limit):
            digest.update(data)
    return digest.hexdigest()


def save(
    source: BinaryIO,
    name: str,
    target: Path,
    wanted: str | None,
    limit: int,
    deadline: Deadline | None = None,
) -> None:
    """Write source to target. The file appears there only when it is complete and right."""
    part = target.with_name(target.name + ".part")
    try:
        with part.open("wb") as file:
            for data in pieces(source, name, limit, deadline):
                file.write(data)
        if wanted and (actual := sha256(part, limit)) != wanted:
            raise ArchiveError(f"{name}: expected sha256 {wanted}, got {actual}")
        part.replace(target)
    finally:
        part.unlink(missing_ok=True)


def download(
    url: str,
    target: Path,
    wanted: str | None = None,
    limit: int = MAX_ARCHIVE,
    seconds: float = DOWNLOAD_SECONDS,
) -> None:
    """Save one file of at most limit bytes. wanted is its sha256, when that is known.

    seconds is checked between the pieces of the content. Headers, or the line that gives a piece's
    size, sent a byte at a time, are bounded only by the 60 seconds that each wait may take.
    """
    deadline = Deadline(seconds)
    try:
        with urllib.request.urlopen(url, timeout=60) as response:
            # The first download of a project has no digest to check yet.
            if url.startswith("https://") and not response.url.startswith("https://"):
                raise ArchiveError(f"{url}: was sent on to an address without https")
            save(response, url, target, wanted, limit, deadline)
    except TooSlow as error:
        raise TooSlow(f"{url}: the download was stopped, because {error}") from error
    except HTTPException as error:
        raise ArchiveError(f"{url}: the download stopped halfway ({error!r})") from error


def copy(source: Path, target: Path, limit: int = MAX_ARCHIVE) -> None:
    """Copy a local archive with the same limit as a download."""
    with source.open("rb") as file:
        save(file, str(source), target, None, limit)


def without_outside_links(member: tarfile.TarInfo, folder: str) -> tarfile.TarInfo | None:
    """Python's "data" filter, but a symbolic link that points outside is left out, not an error.

    Such a link is of no use here, and must not lead to our own files.
    """
    try:
        return tarfile.data_filter(member, folder)
    except (tarfile.AbsoluteLinkError, tarfile.LinkOutsideDestinationError):
        if not member.issym():
            raise
        return None


class Timed:
    """The compressed bytes of an archive. gzip comes here again and again while it unpacks, also
    when it finds nothing to give back, so each time the deadline is checked."""

    def __init__(self, file: BinaryIO, deadline: Deadline) -> None:
        self.file, self.deadline = file, deadline
        self.seek, self.tell = file.seek, file.tell

    def read(self, size: int = -1) -> bytes:
        self.deadline.check()
        return self.file.read(size)


class Capped:
    """Unpacks no more than limit bytes, whatever the archive says about its size.

    tarfile sees only these three methods, so it can read nothing that is not counted. Each byte
    outside the content of the current file counts as a header. Nothing switches that off: a link
    that points nowhere, for example, makes tarfile look through the rest of the archive.
    """

    def __init__(self, file: BinaryIO, limit: int) -> None:
        self.file, self.limit = file, limit
        self.tell = file.tell
        self.next_entry()

    def next_entry(self) -> None:
        self.left = MAX_HEADERS
        self.content = range(0)
        """Where the content of the current file is."""

    def read(self, size: int) -> bytes:
        start = self.tell()
        inside = self.content.start <= start and start + size <= self.content.stop
        if not 0 <= size <= (MAX_READ if inside else MAX_HEADERS):
            raise TooLarge("a header in it is too large")
        if not inside:
            self.left -= size
            if self.left < 0:
                raise ArchiveError("a file in it has too many headers")
        self.check(start + size)
        return self.file.read(size)

    def seek(self, offset: int) -> int:
        if offset < self.tell():  # A .gz goes back only by starting again, so this takes long.
            raise ArchiveError("a file in it has less content than it says")
        self.check(offset)
        return self.file.seek(offset)

    def check(self, position: int) -> None:
        if position > self.limit:
            raise TooLarge("it unpacks to more than the limit")


def unpack(
    archive: Path,
    folder: Path,
    keep: Filter = without_outside_links,
    limit: int = MAX_UNPACKED,
    max_entries: int = MAX_ENTRIES,
    seconds: float = UNPACK_SECONDS,
) -> list[str]:
    """Unpack a .tar.gz into a new folder. Returns the names of the entries that keep left out.

    limit is the size of all files together, in bytes. A tar holds exactly as many bytes of a file
    as it says, so adding up these sizes before each file is written is safe. max_entries is
    for two counts: the entries of the tar, and the files and folders that they make, also folders
    that only appear in the path of a file. The whole unpacked
    stream has a limit too, with room for max_entries small files, so a project within the first
    two limits never meets it. seconds is the deadline for all of it. When anything goes wrong,
    also when a person stops the command, the folder is removed again.

    tarfile keeps each entry in memory until the end. So the bytes that describe the entries have
    limits too, and everything that is not needed any more is dropped once an entry is written.
    """
    left_out: dict[str, None] = {}
    current: tarfile.TarInfo | None = None

    def within_limits(tar: tarfile.TarFile, data: Capped) -> Iterator[tarfile.TarInfo]:
        """Each entry, checked just before it is written."""
        nonlocal current
        paths = size = names = 0
        tree: dict[str, dict] = {}
        for members, current in enumerate(tar, start=1):
            deadline.check()
            if current.size < 0:
                raise ArchiveError("a file in it says that it has less than no bytes")
            if max(len(current.name), len(current.linkname)) > MAX_NAME:
                raise ArchiveError("a file name in it is too long")
            names += sys.getsizeof(current.name) + sys.getsizeof(current.linkname)
            if names > MAX_NAMES or len(tar.pax_headers) > MAX_SHARED:
                raise TooLarge("what describes its files is too large")
            place = tree
            for part in current.name.split("/"):
                if part not in ("", ".") and part not in place:
                    paths += 1
                    place[part] = {}
                place = place.get(part, place)
            # The same path may come again and again. It takes no more room on the disk, but tarfile
            # keeps every entry in memory.
            if max(members, paths) > max_entries:
                raise TooLarge(f"it holds more than {max_entries} files and folders")
            if not (current.isdir() or current.issym() or current.islnk()):
                size += current.size
            if size > limit:
                raise TooLarge(f"its files have more than {limit} bytes")
            if current.isreg():  # Only a file has content, whatever size the others tell.
                data.content = range(current.offset_data, current.offset_data + current.size)
            yield current
            data.next_entry()
            current.pax_headers, current.sparse, current.size = {}, None, 0
            current.uid, current.gid, current.uname, current.gname = 0, 0, "", ""

    def check(member: tarfile.TarInfo, path: str) -> tarfile.TarInfo | None:
        # tarfile asks about folders a second time at the end. It asks about another entry when a
        # hard link cannot be made, to write a copy of the file, and no limit would count that.
        deadline.check()
        if member is not current and not member.isdir():
            raise ArchiveError("a hard link in it has no file to point to")
        kept = keep(member, path)
        if kept is None:
            left_out[member.name] = None
        return kept

    folder.mkdir()
    whole = limit + max_entries * OVERHEAD
    try:
        deadline = Deadline(seconds, "unpacking")
        with (
            archive.open("rb") as compressed,
            gzip.GzipFile(fileobj=Timed(compressed, deadline), mode="rb") as file,
        ):
            data = Capped(file, whole)
            with tarfile.open(fileobj=data, mode="r:") as tar:
                tar.extractall(folder, within_limits(tar, data), filter=check)
    except BaseException as error:
        shutil.rmtree(folder, ignore_errors=True)
        if isinstance(error, TooSlow):
            raise TooSlow(f"the project's archive was not unpacked, because {error}") from error
        if isinstance(error, TooLarge):
            raise TooLarge(f"the project's archive is too large: {error}") from error
        if isinstance(error, Exception):
            # Bad archives cause many kinds of errors, also a KeyError or a RecursionError.
            reason = str(error) or type(error).__name__
            raise ArchiveError(f"the project's archive cannot be unpacked: {reason}") from error
        raise
    return list(left_out)


def top_folder(folder: Path) -> Path:
    """The one folder that an archive from GitHub holds."""
    found = list(folder.iterdir())
    if len(found) != 1 or found[0].is_symlink() or not found[0].is_dir():
        raise ArchiveError("the project's archive must hold exactly one folder, as GitHub's do")
    return found[0]
