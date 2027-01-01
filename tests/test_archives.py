"""Archives and lockfiles come from projects that nobody has checked. None may harm this computer."""

import errno
import gzip
import io
import json
import os
import sys
import tarfile
import tracemalloc
from hashlib import sha256
from http.client import IncompleteRead
from pathlib import Path

import pytest

from auditor import archives
from auditor.cli import main
from auditor.replay import case as cases
from auditor.replay.case import Source, fetch

URL = "https://example.com/project.tar.gz"
LINK, HARD = tarfile.SYMTYPE, tarfile.LNKTYPE


def packed(*entries):
    """A .tar.gz of (name, content) files and (name, target, type) links."""
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        for name, content, *kind in entries:
            entry = tarfile.TarInfo(name)
            if kind:
                entry.type, entry.linkname = kind[0], content
                tar.addfile(entry)
            else:
                entry.size = len(content)
                tar.addfile(entry, io.BytesIO(content))
    return data.getvalue()


def open_it(tmp_path, data, say=None):
    saved = tmp_path / "saved.tar.gz"
    saved.write_bytes(data)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    return fetch("base", Source(url=URL, sha256=sha256(data).hexdigest()), scratch, saved, say)


def test_only_links_that_point_outside_are_left_out(tmp_path):
    data = packed(
        ("p/a.py", b"x = 1\n"),
        ("p/inside", "a.py", LINK),
        ("p/venv", "/usr/bin/python3", LINK),
        ("p/up", "../../secret", LINK),
    )
    said = []
    top = open_it(tmp_path, data, said.append)
    assert top.name == "p"
    assert sorted(path.name for path in top.iterdir()) == ["a.py", "inside"]
    assert (top / "inside").read_text() == "x = 1\n"
    assert said == ["Left out 2 links that point outside the project: 'p/venv'"]


def test_nothing_is_written_through_a_link_that_was_left_out(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    top = open_it(tmp_path, packed(("p/out", str(target), LINK), ("p/out/file", b"mine")))
    assert list(target.iterdir()) == []
    assert (top / "out" / "file").read_bytes() == b"mine"


WHOLE = packed(("p/a.py", b"x = 1\n" * 1000))
BAD = {
    "a web page": (b"<html>", "Not a gzipped file"),
    "not a tar": (gzip.compress(b"hello" * 1000), "cannot be unpacked"),
    "stopped halfway": (WHOLE[: len(WHOLE) // 2], "ended before"),
    "damaged": (WHOLE[:30] + bytes(8) + WHOLE[38:], "unpacked"),
    "empty": (packed(), "exactly one folder"),
    "two folders": (packed(("p/a", b""), ("q/a", b"")), "exactly one folder"),
    "one file": (packed(("p", b"")), "exactly one folder"),
    "one link": (packed(("p", ".", LINK)), "exactly one folder"),
    "a path outside": (packed(("../p/a", b"")), "outside the destination"),
    "a hard link outside": (packed(("p/a", "/etc/passwd", HARD)), "absolute path"),
    "a device": (packed(("p/a", "", tarfile.CHRTYPE)), "special file"),
}


@pytest.mark.parametrize(("data", "message"), BAD.values(), ids=BAD)
def test_a_bad_archive_is_refused_with_a_reason(tmp_path, data, message):
    with pytest.raises(ValueError, match=message):
        open_it(tmp_path, data)


@pytest.mark.parametrize("name", BAD)
def test_the_audit_command_stops_cleanly_and_leaves_nothing(tmp_path, capsys, name):
    archive = tmp_path / "bad.tar.gz"
    archive.write_bytes(BAD[name][0])
    folder = tmp_path / "work"
    new = ["--repository", "https://github.com/a/b", "--commit", "a" * 40]
    assert main(["audit", str(folder), *new, "--archive", str(archive)]) == 1
    assert "archive" in capsys.readouterr().err
    assert not folder.exists()


def unpack_it(tmp_path, data, **options):
    archive = tmp_path / "saved.tar.gz"
    archive.write_bytes(data)
    return archives.unpack(archive, tmp_path / "new", **options)


THREE = packed(*((f"p/{number}", bytes(30_000)) for number in range(3)))
"""Four entries: the folder p, which only the paths name, and three files."""


@pytest.mark.parametrize(
    ("options", "message"),
    [({"limit": 89_999}, "more than 89999 bytes"), ({"max_entries": 3}, "more than 3 files and")],
)
def test_an_archive_may_not_fill_the_disk(tmp_path, options, message):
    assert len(THREE) < 1000
    with pytest.raises(archives.TooLarge, match=message):
        unpack_it(tmp_path, THREE, **options)
    assert not (tmp_path / "new").exists()


def test_the_file_that_goes_over_the_limit_is_never_written(tmp_path, monkeypatch):
    written = []
    make = tarfile.TarFile.makefile

    def makefile(tar, member, path):
        written.append(member.name)
        make(tar, member, path)

    monkeypatch.setattr(tarfile.TarFile, "makefile", makefile)
    with pytest.raises(archives.TooLarge):
        unpack_it(tmp_path, THREE, limit=89_999)
    assert written == ["p/0", "p/1"]


def test_an_archive_exactly_at_the_limits_is_fine(tmp_path):
    assert unpack_it(tmp_path, THREE, limit=90_000, max_entries=4) == []


def test_a_listed_folder_counts_once(tmp_path):
    """GitHub's archives list each folder before its files."""
    folder = tmp_path / "p"
    (folder / "a/b").mkdir(parents=True)
    (folder / "a/b/file").write_text("x")
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        tar.add(folder, "p")
    assert unpack_it(tmp_path, data.getvalue(), max_entries=4) == []


@pytest.mark.parametrize("fits", [True, False])
def test_folders_that_only_a_path_names_count_too(tmp_path, fits):
    data = packed(("p/a/b/c/d/file", b""), ("p/e/f/g/h/file", b""))
    if fits:
        assert unpack_it(tmp_path, data, max_entries=11) == []
    else:
        with pytest.raises(archives.TooLarge, match="more than 10 files and folders"):
            unpack_it(tmp_path, data, max_entries=10)


@pytest.mark.parametrize("fits", [True, False])
def test_the_same_path_again_and_again_counts_each_time(tmp_path, fits):
    data = packed(*[("p/a", b"")] * 50)
    if fits:
        assert unpack_it(tmp_path, data, max_entries=50) == []
    else:
        with pytest.raises(archives.TooLarge, match="more than 49 files and folders"):
            unpack_it(tmp_path, data, max_entries=49)
        assert not (tmp_path / "new").exists()


def test_a_negative_size_gives_no_extra_room(tmp_path, monkeypatch):
    """Python's tarfile may refuse this by itself. We do not rely on it."""
    monkeypatch.setattr(tarfile.TarInfo, "_block", lambda self, count: 0)
    entry = tarfile.TarInfo("p/a")
    entry.size = -(10**6)
    data = gzip.compress(entry.tobuf(tarfile.GNU_FORMAT) + bytes(1024))
    with pytest.raises(archives.ArchiveError, match="less than no bytes"):
        unpack_it(tmp_path, data)
    assert not (tmp_path / "new").exists()


def test_many_tiny_files_with_long_names_meet_no_hidden_limit(tmp_path):
    """Headers and padding are far larger than the content here. They must not count as content."""
    names = [f"p/{'folder' * 20}/{'n' * 200}{number}" for number in range(500)]
    data = packed(*((name, b"x") for name in names))
    assert unpack_it(tmp_path, data, limit=500, max_entries=502) == []


LINKS = packed(("p/a", bytes(1000)), ("p/b", "p/a", HARD), ("p/c", "p/a", HARD))


def test_a_hard_link_takes_no_space(tmp_path):
    assert unpack_it(tmp_path, LINKS, limit=1000) == []
    first, second = (tmp_path / "new/p" / name for name in "ab")
    assert first.stat().st_ino == second.stat().st_ino


def test_a_hard_link_never_becomes_an_uncounted_copy(tmp_path, monkeypatch):
    """Where the system allows no more links, tarfile would write the file again for each one."""

    def full(*_):
        raise OSError("too many links")

    monkeypatch.setattr(tarfile.os, "link", full)
    with pytest.raises(archives.ArchiveError, match="no file to point to"):
        unpack_it(tmp_path, LINKS, limit=1000)
    assert not (tmp_path / "new").exists()


def nested_headers():
    """Each of these headers only says that another one follows."""
    header = tarfile.TarInfo("p/a")
    header.type = tarfile.XHDTYPE
    return gzip.compress(header.tobuf(tarfile.GNU_FORMAT) * 5000 + bytes(1024))


def negative_size():
    entry = tarfile.TarInfo("p/a")
    entry.size = -512
    return gzip.compress(entry.tobuf(tarfile.GNU_FORMAT) + bytes(1024))


STRANGE = {
    "a negative size": negative_size(),
    "a hard link to nothing": packed(("p/a", b""), ("p/b", "p/missing", HARD)),
    "headers without end": nested_headers(),
    "a file inside a file": packed(("p/a", b""), ("p/a/b", b"")),
    "a name that is too long": packed(("p/" + "a/" * 5000 + "b", b"")),
}


@pytest.mark.parametrize("data", STRANGE.values(), ids=STRANGE)
def test_a_strange_archive_is_refused_and_leaves_nothing(tmp_path, data):
    with pytest.raises(archives.ArchiveError, match="cannot be unpacked"):
        unpack_it(tmp_path, data)
    assert not (tmp_path / "new").exists()


def test_a_folder_that_already_exists_is_never_removed(tmp_path):
    (tmp_path / "new").mkdir()
    (tmp_path / "new/mine").write_text("x")
    with pytest.raises(FileExistsError):
        unpack_it(tmp_path, THREE)
    assert (tmp_path / "new/mine").exists()


def test_what_is_left_out_cannot_grow_without_end(tmp_path):
    """An entry that is not a file may still carry content, and skipping it takes time."""
    entry = tarfile.TarInfo("p/a")
    entry.type, entry.size = b"?", 10**7
    data = gzip.compress(entry.tobuf(tarfile.GNU_FORMAT) + bytes(10**7 + 1024))
    with pytest.raises(archives.TooLarge):
        unpack_it(tmp_path, data, keep=lambda member, path: None, limit=1000, max_entries=10)


def test_a_caller_can_bring_its_own_filter(tmp_path):
    data = packed(("p/a", b"1"), ("p/b", b"2"))
    kept = unpack_it(tmp_path, data, keep=lambda m, path: None if m.name == "p/b" else m)
    assert kept == ["p/b"]
    assert [path.name for path in (tmp_path / "new/p").iterdir()] == ["a"]


def test_a_huge_header_never_goes_into_memory(tmp_path):
    header = tarfile.TarInfo("p/a")
    header.type, header.size = tarfile.XHDTYPE, 8 * 1024**3
    data = gzip.compress(header.tobuf(tarfile.GNU_FORMAT) + bytes(10_000))
    with pytest.raises(archives.TooLarge, match="header in it is too large"):
        unpack_it(tmp_path, data)


def header(values, kind=tarfile.XHDTYPE):
    """A header that only sets values: for the next entry, or for all of them."""
    body = b""
    for key, value in values.items():
        size = len(f" {key}={value}\n")
        size += len(str(size + len(str(size))))
        body += f"{size} {key}={value}\n".encode()
    entry = tarfile.TarInfo("p/a")
    entry.type, entry.size = kind, len(body)
    return entry.tobuf(tarfile.GNU_FORMAT) + body + bytes(-len(body) % 512)


def described(*headers, entries=1, kind=tarfile.REGTYPE):
    """Empty files or links, each with the same headers in front."""
    entry = tarfile.TarInfo("p/a")
    entry.type, entry.linkname = kind, "" if kind == tarfile.REGTYPE else "b"
    data = b"".join(headers) + entry.tobuf(tarfile.GNU_FORMAT)
    return gzip.compress(data * entries + bytes(1024), 1)


SHARED = [header({f"key{number}": "x"}, tarfile.XGLTYPE) for number in range(101)]
LARGE = "header in it is too large"
SHARED_TOO_MUCH = "what describes its files is too large"


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (described(header({"comment": "x" * 15 * archives.MB})), LARGE),
        (described(header({str(key): "x" for key in range(10_000)}, tarfile.XGLTYPE)), LARGE),
        (described(*[header({"comment": "x" * 1000})] * 50), "too many headers"),
        (described(*SHARED), "too many headers"),
        (described(header({key: "x" for key in map(str, range(101))}, b"g")), SHARED_TOO_MUCH),
    ],
    ids=["one", "one for all files", "many", "many for all files", "many values for all files"],
)
def test_what_describes_a_file_may_not_fill_the_memory(tmp_path, data, message):
    """tarfile keeps it all, and copies what is for all files to each of them."""
    with pytest.raises(archives.ArchiveError, match=message):
        unpack_it(tmp_path, data)
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize(
    ("values", "kind"),
    [
        ({"comment": "x" * 60_000}, tarfile.REGTYPE),
        ({"uname": "x" * 60_000}, tarfile.REGTYPE),
        ({"uid": "9" * 4300, "gid": "9" * 4300}, tarfile.REGTYPE),
        ({"GNU.sparse.size": "0", "GNU.sparse.map": "0," * 29_999 + "0"}, tarfile.REGTYPE),
        ({"size": "9" * 4300}, LINK),
    ],
    ids=["a comment", "an owner", "an owner's number", "a list of holes", "the size of a link"],
)
def test_memory_does_not_grow_with_each_file(tmp_path, values, kind):
    def most(entries):
        (work := tmp_path / str(entries)).mkdir()
        data = described(header(values), entries=entries, kind=kind)
        tracemalloc.start()
        try:
            assert unpack_it(work, data) == []
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    assert most(210) - most(10) < 200 * 1500


LATER = {
    "a large header": header({"comment": "x" * 15 * archives.MB}),
    "values for all files": SHARED[0] + tarfile.TarInfo("p/b").tobuf(tarfile.GNU_FORMAT) * 5000,
}


@pytest.mark.parametrize("later", LATER.values(), ids=LATER)
@pytest.mark.parametrize(
    "start",
    [
        [("p/a", "p/missing", HARD)],
        [("p/a", "", tarfile.DIRTYPE), ("p/a", "b", LINK)],
    ],
    ids=["a hard link to nothing", "a link in the place of a folder"],
)
def test_a_broken_link_does_not_switch_the_limit_off(tmp_path, start, later):
    """To find another file for it, tarfile looks through the rest of the archive at once."""
    data = gzip.decompress(packed(*start)).rstrip(b"\0")
    data += bytes(-len(data) % 512) + later + bytes(1024)
    with pytest.raises(archives.ArchiveError, match=f"{LARGE}|too many headers"):
        unpack_it(tmp_path, gzip.compress(data, 1))
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize(
    "entry",
    [("p/a", bytes(10**6)), ("p/a", "", tarfile.DIRTYPE), ("p/a", "b", LINK)],
    ids=["a file", "a folder", "a link"],
)
def test_tarfile_can_never_look_far_ahead(tmp_path, monkeypatch, entry):
    """A later version of Python may look ahead in other places than today."""
    found = []
    extractall = tarfile.TarFile.extractall

    def remember(tar, *args, **options):
        found.append(tar)
        extractall(tar, *args, **options)

    monkeypatch.setattr(tarfile.TarFile, "extractall", remember)
    data = packed(entry, *[("p/b", b"")] * 1000)
    with pytest.raises(archives.ArchiveError, match="too many headers"):
        unpack_it(tmp_path, data, keep=lambda member, path: found[0].getmembers() and member)


@pytest.mark.parametrize("letter", ["a", "😀"])
def test_all_names_together_have_a_limit(tmp_path, monkeypatch, letter):
    """One such letter makes Python keep four bytes for each letter of the name."""
    names = f"p/{letter}{'a' * 200}", f"p/b{'a' * 200}"
    data = packed((names[0], b""), (names[1], names[0], HARD))
    size = sum(map(sys.getsizeof, [*names, "", names[0]]))
    assert (size > 2000) == (letter != "a")
    monkeypatch.setattr(archives, "MAX_NAMES", size)
    assert unpack_it(tmp_path, data) == []
    monkeypatch.setattr(archives, "MAX_NAMES", size - 1)
    (tmp_path / "again").mkdir()
    with pytest.raises(archives.TooLarge, match=SHARED_TOO_MUCH):
        unpack_it(tmp_path / "again", data)


def test_a_link_target_has_the_same_limit_as_a_name(tmp_path):
    with pytest.raises(archives.ArchiveError, match="file name in it is too long"):
        unpack_it(tmp_path, packed(("p/a", "a/" * 2500, LINK)))


def with_long_names(folders, file):
    """An archive that names its commit for all files, as GitHub's do. It has a file and a link."""
    names = ["p/" + f"{letter * 200}/" * folders + file for letter in "ab"]
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz", pax_headers={"comment": "a" * 40}) as tar:
        entry = tarfile.TarInfo(names[0])
        entry.size = 5
        tar.addfile(entry, io.BytesIO(b"hello"))
        entry = tarfile.TarInfo(names[1])
        entry.type, entry.linkname = HARD, names[0]
        tar.addfile(entry)
    return names, data.getvalue()


def test_the_longest_names_and_the_header_of_github_are_fine(tmp_path):
    """Linux opens paths of 4,095 bytes, macOS only of 1,023. So macOS gets fewer folders."""
    room = os.pathconf(tmp_path, "PC_PATH_MAX") - len(f"{tmp_path}/new/p/file") - 1
    (_, second), data = with_long_names(min(18, room // 201), "file")
    assert unpack_it(tmp_path, data) == []
    assert (tmp_path / "new" / second).read_bytes() == b"hello"


def test_a_name_that_only_the_system_refuses(tmp_path):
    """Our own limits allow it on every system. What cannot be written leaves nothing behind."""
    names, data = with_long_names(20, "f" * 74)
    assert [len(name) for name in names] == [archives.MAX_NAME] * 2
    (tmp_path / "look").mkdir()
    assert unpack_it(tmp_path / "look", data, keep=lambda member, path: None) == names
    with pytest.raises(archives.ArchiveError, match=os.strerror(errno.ENAMETOOLONG)):
        unpack_it(tmp_path, data)
    assert not (tmp_path / "new").exists()


def test_a_file_with_holes_keeps_its_content(tmp_path):
    """tar can store such a file without its empty parts."""
    holes = {"GNU.sparse.size": "9", "GNU.sparse.map": "1,2,6,1"}
    file = tarfile.TarInfo("p/a")
    file.size = 3
    data = header(holes) + file.tobuf(tarfile.GNU_FORMAT) + b"abc" + bytes(509)
    assert unpack_it(tmp_path, gzip.compress(data * 2 + bytes(1024))) == []
    assert (tmp_path / "new/p/a").read_bytes() == b"\0ab\0\0\0c\0\0"


def test_a_false_size_does_not_make_the_archive_start_again(tmp_path):
    """A .gz can only go back by starting again, so many such files would take hours."""
    size = header({"size": "300000"}, tarfile.XGLTYPE)
    files = tarfile.TarInfo("p/a").tobuf(tarfile.GNU_FORMAT) * 20
    with pytest.raises(archives.ArchiveError, match="less content than it says"):
        unpack_it(tmp_path, gzip.compress(size + files + bytes(10**6)))
    assert not (tmp_path / "new").exists()


class Answer(io.BytesIO):
    """A download that may break after its first part."""

    broken = False
    url = URL

    def read(self, size=-1):
        if self.broken and self.tell():
            raise IncompleteRead(b"")
        return super().read(size)


TEN = b"0123456789"


@pytest.fixture
def answer(monkeypatch):
    found = Answer(TEN)
    monkeypatch.setattr(archives.urllib.request, "urlopen", lambda url, timeout: found)
    return found


@pytest.mark.parametrize(
    ("options", "broken", "message"),
    [
        ({"limit": 9}, False, "larger than 9 bytes"),
        ({}, True, "stopped halfway"),
        ({"wanted": "0" * 64}, False, "expected sha256 0000"),
    ],
)
def test_a_refused_download_leaves_nothing(answer, tmp_path, options, broken, message):
    answer.broken = broken
    with pytest.raises(archives.ArchiveError, match=message):
        archives.download(URL, tmp_path / "source.tar.gz", **options)
    assert list(tmp_path.iterdir()) == []


def test_a_right_download_is_saved(answer, tmp_path):
    archives.download(URL, tmp_path / "a", sha256(TEN).hexdigest(), limit=10)
    assert [path.name for path in tmp_path.iterdir()] == ["a"]
    assert (tmp_path / "a").read_bytes() == TEN


def test_a_local_archive_has_the_same_limit(tmp_path):
    source, target = tmp_path / "source", tmp_path / "target"
    source.write_bytes(TEN)
    archives.copy(source, target, limit=10)
    assert target.read_bytes() == TEN
    target.unlink()
    with pytest.raises(archives.TooLarge):
        archives.copy(source, target, limit=9)
    with pytest.raises(archives.TooLarge):
        archives.sha256(source, limit=9)
    assert [path.name for path in tmp_path.iterdir()] == ["source"]


def test_a_local_archive_that_never_ends_is_refused(tmp_path):
    """Its size says 0, so only counting while reading helps."""
    with pytest.raises(archives.TooLarge):
        archives.copy(Path("/dev/zero"), tmp_path / "target", limit=10**6)
    assert list(tmp_path.iterdir()) == []


def test_the_audit_command_refuses_a_large_local_archive(tmp_path, monkeypatch, capsys):
    archive = tmp_path / "project.tar.gz"
    archive.write_bytes(THREE)
    monkeypatch.setattr(archives.copy, "__defaults__", (100,))
    new = ["--repository", "https://github.com/a/b", "--commit", "a" * 40]
    assert main(["audit", str(tmp_path / "work"), *new, "--archive", str(archive)]) == 1
    assert "larger than 100 bytes" in capsys.readouterr().err
    assert not (tmp_path / "work").exists()


def test_a_saved_archive_that_grew_is_refused_before_it_is_opened(tmp_path, monkeypatch):
    monkeypatch.setattr(archives.sha256, "__defaults__", (100,))
    with pytest.raises(archives.TooLarge):
        open_it(tmp_path, THREE)


def test_a_large_or_unreadable_lockfile_is_refused(tmp_path, monkeypatch):
    file = tmp_path / "uv.lock"
    file.write_text("package = []\n")
    assert cases.locked_packages(file) == []
    monkeypatch.setattr(cases, "MAX_LOCKFILE", 5)
    with pytest.raises(ValueError, match=r"^uv\.lock cannot be read: larger than"):
        cases.locked_packages(file)
    # A folder stands in for a file that the system refuses to read.
    file.unlink()
    file.mkdir()
    with pytest.raises(ValueError, match=r"^uv\.lock cannot be read: .*directory"):
        cases.locked_packages(file)


@pytest.mark.parametrize(
    "text",
    [
        "not a lock file [",
        "version = 1",
        "package = 3",
        '[[package]]\nname = "a"',
        "a = " + "[" * 5000,
    ],
)
def test_an_unreadable_lockfile_is_named(tmp_path, text):
    file = tmp_path / "uv.lock"
    file.write_text(text)
    with pytest.raises(ValueError, match=r"^uv\.lock cannot be read"):
        cases.requirements(file, [])


def test_the_draft_says_why_it_ignores_an_unreadable_lockfile(tmp_path):
    root = "tests/fixtures/audit/broken"
    archive = tmp_path / "project.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(root, "p")
        entry = tarfile.TarInfo("p/uv.lock")
        tar.addfile(entry)
    folder = tmp_path / "work"
    new = ["--repository", "https://github.com/a/b", "--commit", "a" * 40]
    assert main(["audit", str(folder), *new, "--archive", str(archive)]) == 3
    draft = json.loads(next(folder.glob("cases/*/draft.json")).read_text())
    assert draft["lockfile_from"] is None
    assert draft["requirements"] == "requirements.txt"
    assert any(note.startswith("The project's uv.lock cannot be read") for note in draft["notes"])


def test_a_download_that_ends_without_https_is_refused(answer, tmp_path):
    answer.url = "http://example.com/project.tar.gz"
    with pytest.raises(archives.ArchiveError, match="without https"):
        archives.download(URL, tmp_path / "a")
    assert list(tmp_path.iterdir()) == []


def test_a_file_address_is_still_downloaded(tmp_path):
    """Only a step away from https is refused. The evaluation scripts read saved archives so."""
    (tmp_path / "saved").write_bytes(TEN)
    archives.download((tmp_path / "saved").as_uri(), tmp_path / "a")
    assert (tmp_path / "a").read_bytes() == TEN
