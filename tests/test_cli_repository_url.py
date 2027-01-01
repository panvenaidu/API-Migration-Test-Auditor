"""The --repository argument of discover and audit."""

import argparse
import sys
import tarfile
import unicodedata
from pathlib import Path
from urllib.parse import quote

import idna
import pytest

from auditor import cli
from auditor.audit.workspace import AuditError, archive_url

PROJECT = Path(__file__).parent / "fixtures/discover/positive"
COMMIT = "1" * 40

NOT_A_REPOSITORY = {
    "empty": "",
    "only the scheme": "https://",
    "only http": "http://",
    "http": "http://github.com/a/b",
    "ssh": "ssh://git@github.com/a/b",
    "git over ssh": "git@github.com:a/b.git",
    "file": "file:///srv/project",
    "no scheme": "github.com/a/b",
    "no host": "https:///repository",
    "a port and no host": "https://:443/a/b",
    "a query and no host": "https://?a/b",
    "no repository": "https://github.com",
    "no repository, only a slash": "https://github.com//",
    "the folder above": "https://github.com/a/..",
    "the folder above with .git": "https://github.com/a/...git",
    "a port that is a word": "https://github.com:port/a/b",
    "a port that is too high": "https://github.com:65536/a/b",
    "a negative port": "https://github.com:-1/a/b",
    "port 0": "https://github.com:0/a/b",
    "an empty port": "https://github.com:/a/b",
    "a name and password": "https://someone:hunter2@github.com/a/b",
    "a token": "https://hunter2@github.com/a/b",
    "an empty name": "https://@github.com/a/b",
    "a space in the host": "https://git hub.com/a/b",
    "a space in the path": "https://github.com/a/b c",
    "a space before": " https://github.com/a/b",
    "a space after": "https://github.com/a/b ",
    "only a space": " ",
    "a line break": "https://github.com/a/b\n",
    "a tab in the host": "https://git\thub.com/a/b",
    "an invisible character": "https://github.com/a/\u200bb",
    "a backslash": "https://github.com\\a\\b",
    "an empty part in the host": "https://github..com/a/b",
    "a dot before the host": "https://.github.com/a/b",
    "a hyphen before the host": "https://-github.com/a/b",
    "an underscore in the host": "https://git_hub.com/a/b",
    "a part of the host that is too long": f"https://{'a' * 64}.com/a/b",
    "a host that is too long": f"https://{'a.' * 127}com/a/b",
    "a wrong IPv4 address": "https://999.1.1.1/a/b",
    "a wrong IPv6 address": "https://[::zz]/a/b",
    "an open bracket": "https://[::1/a/b",
    "only .git as the name": "https://github.com/a/.git",
    "only .git as the name, and a slash": "https://github.com/a/.git/",
    "only .git twice": "https://github.com/a/.git.git",
    "only .git in capitals": "https://github.com/a/.GIT",
    "only .git on another host": "https://example.org/a/.git",
    "only .git, encoded": "https://example.org/a/%2Egit",
    "only a space, encoded": "https://example.org/a/%20",
    "an owner without a repository": "https://github.com/a",
    "a page of a repository": "https://github.com/a/b/tree/main",
    "an owner with a dot": "https://github.com/.git/b",
    "a percent sign and no hex": "https://example.org/a/%ZZ",
    "a percent sign at the end": "https://example.org/a/b%",
    "a percent sign and one digit": "https://example.org/a/%2",
    "the folder above, encoded": "https://example.org/a/%2e%2E",
    "the folder above, with an encoded slash": "https://example.org/a/..%2Fb",
    "an encoded slash for the one before the name": "https://github.com/a%2Fb",
    "the same in small letters": "https://github.com/a%2fb",
    "an encoded slash at the end": "https://github.com/a/b%2F",
    "an encoded slash in the name": "https://github.com/a/b%2Fc",
    "an encoded slash after the owner": "https://github.com/a%2F/b",
    "an encoded slash and .git": "https://github.com/a/b%2F.git",
    "an encoded slash at the end, on another host": "https://example.org/a/b%2F",
    "an encoded slash in the name, on another host": "https://example.org/a%2Fb",
    "an encoded backslash": "https://example.org/a/b%5Cc",
    "an encoded backslash before the name": "https://example.org/a%5cb/c",
    "an encoded backslash on github": "https://github.com/a%5Cb",
    "a slash in two bytes, which UTF-8 forbids": "https://example.org/a/b%C0%AFc",
    "a byte that is no UTF-8": "https://example.org/a/b%FF",
    "github in wide letters, and no name": "https://\uff47ithub.com/a",
    "github with another full stop, and no name": "https://github\u3002com/a",
    "github with www, and no name": "https://www.github.com/a",
    "github with a last dot, and no name": "https://github.com./a",
    "github with a port, and no name": "https://github.com:443/a",
    "an encoded zero byte": "https://example.org/a/b%00",
    "an encoded line break": "https://example.org/a/b%0Ac",
    "an angle bracket": "https://example.org/a/<b>",
    "a quotation mark": 'https://example.org/a/b"c',
    "a square bracket in the path": "https://example.org/a/b[1]",
    "a curly bracket": "https://example.org/{owner}/b",
    "a pipe": "https://example.org/a/b|c",
    "a version in brackets, not IPv6": "https://[v1.x]/a/b",
    "github in brackets": "https://[vF.github.com]/a/b",
    "github in brackets, and a port": "https://[v1.github.com]:443/a/b",
    "a small v in brackets, and no name": "https://[v1.x]",
    "an IPv4 address in brackets": "https://[192.0.2.1]/a/b",
    "a name in brackets": "https://[github.com]/a/b",
    "nothing in brackets": "https://[]/a/b",
    "a name before the brackets": "https://github.com[::1]/a/b",
    "a name after the brackets": "https://[::1].github.com/a/b",
    "an IPv6 address without brackets": "https://2001:db8::1/a/b",
    "an IPv4 address as one hex number": "https://0x7f000001/a/b",
    "an IPv4 address with a hex part": "https://127.0.0.0x1/a/b",
    "an IPv4 address with an empty hex part": "https://127.0.0.0X/a/b",
    "an international name that decodes to nothing": "https://xn--zzzzzzzzz99999.com/a/b",
    "an international name that is not one": "https://xn--a.example/a/b",
    "an international name of one invisible joiner": "https://xn--0ug.example/a/b",
    "an international name of the other joiner": "https://xn--1ug.example/a/b",
    "an accent before the first letter": "https://xn--a-wbb.example/a/b",
    "only an accent": "https://xn--lsa.example/a/b",
    "an Indian vowel sign before the first letter": "https://xn--11b7f.example/a/b",
    "an accent first, typed as it is": "https://\u0301a.example/a/b",
    "a joiner between Latin letters": "https://xn--ab-m1t.example/a/b",
    "the other joiner between Latin letters": "https://xn--ab-j1t.example/a/b",
    "the wrong joiner between Arabic letters": "https://xn--ngba000r.example/a/b",
    "a joiner before the first Arabic letter": "https://xn--ngb963k.example/a/b",
    "a joiner after the last Arabic letter": "https://xn--ngb073k.example/a/b",
    "a joiner after a letter that never joins": "https://xn--mgbc799q.example/a/b",
    "two joiners in a row": "https://xn--ngba799qa.example/a/b",
    "a joiner before the first Indian letter": "https://xn--11b378i.example/a/b",
    "a joiner after an Indian letter without its sign": "https://xn--11b2er09f.example/a/b",
    "the other joiner without the sign": "https://xn--11b2e898f.example/a/b",
    "a joiner between two pictures": "https://xn--1ug1855pcha.example/a/b",
    "a wrong joiner in a later part": "https://git.xn--ab-m1t.example/a/b",
    "a wrong joiner in capitals": "https://XN--AB-M1T.example/a/b",
    "a capital letter inside xn--": "https://xn--wca.example/a/b",
    "a wide letter inside xn--": "https://xn--mi7c.example/a/b",
    "a full stop inside xn--": "https://xn--ab-r13a.example/a/b",
    "a letter and its accent apart": "https://xn--e-xbb.example/a/b",
    "a second spelling of a right name": "https://xn---bbk.example/a/b",
    "a hyphen before an international name": "https://xn----bga.example/a/b",
    "a hyphen after an international name": "https://xn----9fa.example/a/b",
    "xn-- inside xn--": "https://xn--xn---epa.example/a/b",
    "a Hebrew letter and then a Latin one": "https://xn--a-zhc.example/a/b",
    "a digit before a Hebrew letter": "https://xn--1-0hc.example/a/b",
    "a digit first, next to a Hebrew part": "https://1a.xn--4dbrk0ce.example/a/b",
    "a stretched Arabic letter": "https://xn--ngba5e.example/a/b",
    "a stretched Arabic letter, typed": "https://\u0628\u0640\u0628.example/a/b",
    "an NKo stretching sign": "https://xn--ytb.example/a/b",
    "an NKo stretching sign, typed": "https://\u07fa.example/a/b",
    "half a Korean syllable": "https://xn--ypd.example/a/b",
    "half a Korean syllable, typed": "https://\u1100.example/a/b",
    "a Korean tone mark": "https://xn--07jt248a.example/a/b",
    "a Korean tone mark, typed": "https://\uac00\u302e.example/a/b",
    "a kana repeat mark for columns": "https://xn--37j.example/a/b",
    "a kana repeat mark for columns, typed": "https://\u3031.example/a/b",
    "a sign that repeats a Chinese letter": "https://xn--e8j541g.example/a/b",
    "a sign that repeats a Chinese letter, typed": "https://\u4e2d\u303b.example/a/b",
    "a letter of an old Hangul block": "https://xn--hk9a.example/a/b",
    "a letter of an old Hangul block, typed": "https://\ua960.example/a/b",
    "a circle around a letter": "https://xn--a-qsn.example/a/b",
    "a circle around a letter, typed": "https://a\u20dd.example/a/b",
    "a digit in a key": "https://xn--1-2sn.example/a/b",
    "a digit in a key, typed": "https://1\u20e3.example/a/b",
    "a musical stem": "https://xn--a-1k8q.example/a/b",
    "a musical stem, typed": "https://a\U0001d165.example/a/b",
    "a Roman number": "https://xn--n5g.example/a/b",
    "a Roman number, typed": "https://\u2180.example/a/b",
    "a Bengali fraction": "https://xn--f8b.example/a/b",
    "a Bengali fraction, typed": "https://\u09f4.example/a/b",
    "a section sign": "https://xn--eba.example/a/b",
    "a section sign, typed": "https://\u00a7.example/a/b",
    "a question mark upside down": "https://xn--a-vda.example/a/b",
    "a question mark upside down, typed": "https://\u00bfa.example/a/b",
    "a dash": "https://xn--ab-41t.example/a/b",
    "a dash, typed": "https://a\u2013b.example/a/b",
    "a quotation mark in curls": "https://xn--ab-n2t.example/a/b",
    "a quotation mark in curls, typed": "https://a\u2019b.example/a/b",
    "a Hebrew hyphen": "https://xn--mdb9ab.example/a/b",
    "a Hebrew hyphen, typed": "https://\u05d0\u05be\u05d0.example/a/b",
    "an Arabic comma": "https://xn--ufb9cb.example/a/b",
    "an Arabic comma, typed": "https://\u0628\u060c\u0628.example/a/b",
    "a heart next to a forbidden letter": "https://xn--a-o5g350m.example/a/b",
    "a heart next to a forbidden letter, typed": "https://a\u2665\u1100.example/a/b",
    "a middle dot between other letters": "https://xn--ab-0ea.example/a/b",
    "a middle dot between other letters, typed": "https://a\u00b7b.example/a/b",
    "a middle dot at the start": "https://xn--l-fda.example/a/b",
    "a middle dot at the start, typed": "https://\u00b7l.example/a/b",
    "a middle dot at the end": "https://xn--l-gda.example/a/b",
    "a middle dot at the end, typed": "https://l\u00b7.example/a/b",
    "a Greek number sign before a Latin letter": "https://xn--a-jib.example/a/b",
    "a Greek number sign before a Latin letter, typed": "https://\u0375a.example/a/b",
    "a Greek number sign at the end": "https://xn--wva3j.example/a/b",
    "a Greek number sign at the end, typed": "https://\u03b1\u0375.example/a/b",
    "a Hebrew apostrophe without a letter before it": "https://xn--4db3e.example/a/b",
    "a Hebrew apostrophe without a letter before it, typed": "https://\u05f3\u05d0.example/a/b",
    "a Hebrew quotation mark without a letter before it": "https://xn--4db5e.example/a/b",
    "a Hebrew quotation mark without a letter before it, typed": "https://\u05f4\u05d0.example/a/b",
    "a middle dot between l and a heart": "https://xn--l-gda2500a.example/a/b",
    "a middle dot between l and a heart, typed": "https://l\u00b7\u2665.example/a/b",
    "a Japanese dot and nothing Japanese": "https://xn--a-iju.example/a/b",
    "a Japanese dot and nothing Japanese, typed": "https://a\u30fb.example/a/b",
    "a Japanese dot next to a heart": "https://xn--g6h499a.example/a/b",
    "a Japanese dot next to a heart, typed": "https://\u2665\u30fb.example/a/b",
    "two kinds of Arabic digits": "https://xn--ngb6iyr.example/a/b",
    "two kinds of Arabic digits, typed": "https://\u0628\u0660\u06f0.example/a/b",
    "a filler that shows nothing, in the host": "https://git\u3164hub.com/a/b",
    "a filler in the path": "https://example.org/a/\u3164",
    "a filler in the path, encoded": "https://example.org/a/%E3%85%A4",
    "a filler in a name on github": "https://github.com/a/b\u115f",
    "a joiner of accents in the path": "https://example.org/a/b\u034fc",
    "the red of a heart, after a letter": "https://git\ufe0fhub.com/a/b",
    "the red of a heart, in the path": "https://example.org/a/b%EF%B8%8F",
    "a sign that is blank": "https://xn--6ii.example/a/b",
    "a sign that is blank, typed": "https://\u2800.example/a/b",
    "a sign that is blank, in the path": "https://example.org/a/%E2%A0%80",
    "a joiner between Latin letters, typed": "https://a\u200db.example/a/b",
    "a joiner at the end of github": "https://github\u200c.com/a/b",
    "a joiner in the path": "https://example.org/a/\u0628\u200c\u0628",
    "a joiner in the port": "https://example.org:4\u200c43/a/b",
    "a joiner before the name of the project": "https://github.com/a/\u200db",
    "an IPv6 zone": "https://[fe80::1%25eth0]/a/b",
    "a query": "https://github.com/a/b?tab=readme",
    "a fragment": "https://github.com/a/b#readme",
}

ON_GITHUB = [
    "https://github.com/vitali87/croft",
    "https://github.com/vitali87/croft/",
    "https://github.com/vitali87/croft.git",
    "https://github.com/vitali87/croft.git/",
    "https://github.com/bolens/.github",
    "https://github.com/Or-Harari/OGAYN",
    "https://github.com/a/name_with.dots-1",
]

ELSEWHERE = [
    "https://gitlab.com/group/subgroup/project.git",
    "https://GitHub.com/a/b",
    "https://github.com:443/a/b",
    "https://github.com/a/my%2Drepo",
    "https://github.com/a/%2Egithub",
    "https://www.github.com/a/b",
    "https://git.example.com:8443/a/b",
    "https://git.example.com./a/b",
    "https://git.example.com/~someone/project",
    "https://git.example.com/a/.github",
    "https://git.example.com/a/my%20project",
    "https://git.example.com/a/caf%C3%A9.git",
    "https://git.example.com/a%2Fb/project",
    "https://git.example.com/a/b;c=1,(d)+e!$&'*@v1:2",
    "https://git.example.com/a/café",
    "https://git.example.com/a/%E9%A0%85%E7%9B%AE",
    "https://git.example.com/a/100%25",
    "https://localhost/a/b",
    "https://192.0.2.1/a/b",
    "https://[2001:db8::1]:8443/a/b",
    "https://xn--mnchen-3ya.example/a/b",
    "https://XN--MNCHEN-3YA.example/a/b",
    "https://xn--strae-oqa.example/a/b",
    "https://xn--i-7iq.example/a/b",
    "https://xn--mgba3gch31f060k.example/a/b",  # Persian, with a joiner that it needs.
    "https://xn--ngba7iz95i.example/a/b",  # Arabic, with a vowel mark before the joiner.
    "https://xn--11b2ezcw70k.example/a/b",  # Hindi, with one joiner after its sign.
    "https://xn--11b2ezcs70k.example/a/b",  # Hindi, with the other one.
    "https://xn--10cl1a0b660p.example/a/b",  # Sinhala, with a joiner.
    "https://xn--uwc8ep99d.example/a/b",  # Malayalam, with a joiner at the end.
    "https://xn--j2bd4cyah0f.example/a/b",  # Hindi, with marks after the first letter.
    "https://xn--xkc2dl3a5ee0h.example/a/b",  # Tamil.
    "https://xn--q-xbb.example/a/b",  # A letter and an accent that have no single character.
    "https://www.xn--4dbrk0ce.example/a/b",  # Hebrew.
    "https://xn--1-zhc.example/a/b",  # A Hebrew letter and then a digit.
    "https://xn--nxasmm1c.example/a/b",  # Greek, with the s that ends a word.
    "https://xn--fiqs8s.example/a/b",  # Chinese.
    "https://xn--ls8h.example/a/b",  # A picture.
    "https://xn--ll-0ea.example/a/b",  # Catalan, with a dot between two l.
    "https://l·l.example/a/b",
    "https://xn--wva4j.example/a/b",  # A Greek number.
    "https://͵α.example/a/b",
    "https://xn--4db4e.example/a/b",  # Hebrew, with its apostrophe.
    "https://א׳.example/a/b",
    "https://xn--4dba1i.example/a/b",  # Hebrew, with its quotation mark.
    "https://א״א.example/a/b",
    "https://xn--lcka3v.example/a/b",  # Japanese, with a dot.
    "https://カ・カ.example/a/b",
    "https://xn--vekv29fo7f.example/a/b",  # Chinese letters and a Japanese dot.
    "https://中・国.example/a/b",
    "https://xn--ngb6i.example/a/b",  # Arabic, with a digit.
    "https://ب٠.example/a/b",
    "https://xn--ngb41b.example/a/b",  # The same with a Persian digit.
    "https://ب۰.example/a/b",
    "https://xn--zca.example/a/b",  # A letter that RFC 5892 names on its own.
    "https://ß.example/a/b",
    "https://xn--w6j.example/a/b",  # A Chinese zero, another one.
    "https://〇.example/a/b",
    "https://xn--ngba736w.example/a/b",  # A heart between Arabic letters.
    "https://ب❤ب.example/a/b",
    "https://xn--9ca518q.example/a/b",  # A heart and a letter.
    "https://❤é.example/a/b",
    "https://xn--o39a.example/a/b",  # A whole Korean syllable.
    "https://가.example/a/b",
    "https://\u0646\u0627\u0645\u0647\u200c\u0627\u06cc.example/a/b",  # The Persian name above, typed.
    "https://\u0915\u094d\u200d\u0937.example/a/b",  # The Hindi one.
    "https://i\u2764\ufe0f.example/a/b",  # The heart, as a phone types it.
    "https://example.org/a/\u2764\ufe0f",
    "https://example.org/a/%E2%9D%A4%EF%B8%8F",
    "https://भारत.example/a/b",
    "https://ᎣᏏᏲ.example/a/b",  # Cherokee, where Python's own codec picks the wrong letter case.
    "https://straße.example/a/b",
    "https://[2001:db8::1]/a/b",
    "https://[2001:DB8:0:0:0:0:0:1]/a/b",
    "https://[::ffff:192.0.2.1]/a/b",
    "https://0x7f.example/a/b",
    "https://1a.example/a/b",
    "https://münchen.example/a/b",
]


@pytest.fixture
def started(monkeypatch):
    """The addresses that reached a command. Nothing is read, downloaded or written."""
    calls = []
    monkeypatch.setattr(cli.detector, "run", lambda *args: calls.append(args[1]) or 0)
    monkeypatch.setattr(cli.audits, "audit", lambda *args: calls.append(args[2]) or 0)
    return calls


def line(command, address, folder):
    if command == "discover":
        there = [str(PROJECT), "--out", str(folder)]
    else:
        there = [str(folder)]
    return [command, *there, f"--repository={address}", "--commit", COMMIT]


@pytest.mark.parametrize("command", ["discover", "audit"])
@pytest.mark.parametrize("address", NOT_A_REPOSITORY.values(), ids=NOT_A_REPOSITORY)
def test_a_wrong_address_is_refused_before_anything_starts(
    started, tmp_path, capsys, command, address
):
    with pytest.raises(SystemExit) as stopped:
        cli.main(line(command, address, tmp_path / "new"))
    assert stopped.value.code == 2
    error = capsys.readouterr().err
    assert "argument --repository: must " in error
    assert "hunter2" not in error  # A password may not end up in a log.
    assert started == []
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("address", NOT_A_REPOSITORY.values(), ids=NOT_A_REPOSITORY)
def test_discover_writes_no_candidates_for_a_wrong_address(tmp_path, address):
    """The whole command, on a project that does have a candidate."""
    with pytest.raises(SystemExit) as stopped:
        cli.main(line("discover", address, tmp_path / "out"))
    assert stopped.value.code == 2
    assert list(tmp_path.iterdir()) == []
    assert cli.main(line("discover", ON_GITHUB[0], tmp_path / "out")) == 0
    assert len(list((tmp_path / "out").iterdir())) == 1


@pytest.mark.parametrize("address", NOT_A_REPOSITORY.values(), ids=NOT_A_REPOSITORY)
def test_audit_makes_no_folder_for_a_wrong_address(tmp_path, monkeypatch, address):
    """The whole command, with an archive that it could use."""
    archive = tmp_path / "a.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(PROJECT, "project")
    monkeypatch.setattr("auditor.archives.download", lambda *_: pytest.fail("a download"))
    args = ["--commit", COMMIT, "--archive", str(archive)]
    with pytest.raises(SystemExit) as stopped:
        cli.main(["audit", str(tmp_path / "work"), f"--repository={address}", *args])
    assert stopped.value.code == 2
    assert list(tmp_path.iterdir()) == [archive]


@pytest.mark.parametrize("name", [".git", ".git.git", ".git.git.git", "...git", ".", ".."])
def test_the_workspace_itself_refuses_a_name_that_is_none(name):
    with pytest.raises(AuditError, match="is supported"):
        archive_url(f"https://github.com/a/{name}", COMMIT)


@pytest.mark.parametrize("command", ["discover", "audit"])
@pytest.mark.parametrize("address", ON_GITHUB)
def test_a_github_address_reaches_the_command_unchanged(started, tmp_path, command, address):
    assert cli.main(line(command, address, tmp_path / "new")) == 0
    assert started == [address]


@pytest.mark.parametrize("address", ELSEWHERE)
def test_discover_also_takes_other_hosts(started, tmp_path, address):
    assert cli.main(line("discover", address, tmp_path / "new")) == 0
    assert started == [address]


@pytest.mark.parametrize(
    "address",
    [*ELSEWHERE, "https://github.com/é/b", "https://github.com/a/b%20c"],
)
def test_audit_takes_only_what_it_can_download(started, tmp_path, capsys, address):
    with pytest.raises(SystemExit) as stopped:
        cli.main(line("audit", address, tmp_path / "new"))
    assert stopped.value.code == 2
    assert "must be https://github.com/<owner>/<name>" in capsys.readouterr().err
    assert started == []
    assert list(tmp_path.iterdir()) == []


def test_audit_still_needs_no_address_for_an_audit_that_exists(started, tmp_path):
    assert cli.main(["audit", str(tmp_path)]) == 0
    assert started == [None]


def allowed(letter):
    """The answer of RFC 5892, section 3, from Python's own table of letters. Nothing if it depends
    on the letters around it. This does not ask idna, so it can show a mistake in how we use it."""
    code, kind = ord(letter), unicodedata.category(letter)
    if letter in "\u00df\u03c2\u06fd\u06fe\u0f0b\u3007":
        return True
    if letter in "\u0640\u07fa\u302e\u302f\u3031\u3032\u3033\u3034\u3035\u303b":
        return False
    if letter in "\u00b7\u0375\u05f3\u05f4\u30fb\u200c\u200d":
        return None
    if 0x660 <= code <= 0x669 or 0x6F0 <= code <= 0x6F9:
        return None
    # Old Korean letters, and marks for signs and music.
    if any(first <= code <= last for first, last in REFUSED_BLOCKS) or letter in INVISIBLE:
        return False
    plain = unicodedata.normalize("NFKC", letter).casefold()
    return kind in LETTERS and unicodedata.normalize("NFKC", plain) == letter


LETTERS = {"Ll", "Lu", "Lo", "Lm", "Mn", "Mc", "Nd"}
REFUSED_BLOCKS = [
    (0x1100, 0x11FF),
    (0xA960, 0xA97C),
    (0xD7B0, 0xD7FB),
    (0x20D0, 0x20FF),
    (0x1D100, 0x1D24F),
    (0xE0000, 0xE0FFF),  # Variation selectors.
    (0xFE00, 0xFE0F),
]
INVISIBLE = "\u034f\u17b4\u17b5\u180b\u180c\u180d\u180f\u3164\uffa0"


def test_every_letter_of_unicode_gets_the_answer_of_the_standard():
    wrong = []
    for code in range(0x80, sys.maxunicode + 1):
        letter = chr(code)
        kind = unicodedata.category(letter)
        if kind in {"Cn", "Cs", "Co"} or kind.startswith("S") or allowed(letter) is None:
            continue
        if unicodedata.normalize("NFC", f"q{letter}") != f"q{letter}":
            continue
        try:
            taken = bool(cli.readable("xn--" + f"q{letter}".encode("punycode").decode()))
        except ValueError:
            taken = False
        if taken != allowed(letter):
            wrong.append(f"{code:04X}")
    assert wrong == []


def test_a_letter_that_this_python_does_not_know_is_refused_in_both_forms():
    """Python 3.15 gives such a letter a direction, 3.14 did not. idna may know newer letters."""
    unknown = [
        chr(code)
        for code in range(0x80, sys.maxunicode + 1, 7)
        if unicodedata.category(chr(code)) == "Cn"
    ]
    taken = []
    for letter in unknown:
        for name in (f"q{letter}", "xn--" + f"q{letter}".encode("punycode").decode()):
            try:
                cli.repository_url(f"https://{name}.example/a/b")
                taken.append(f"{ord(letter):04X}")
            except argparse.ArgumentTypeError:
                pass
    assert unknown and taken == []


def test_no_ignorable_character_hides_in_an_address():
    """idna leaves out exactly the characters that Unicode lets programs ignore."""
    ignored = []
    for code in range(0x80, sys.maxunicode + 1):
        try:
            if idna.uts46_remap(f"a{chr(code)}b") == "ab":
                ignored.append(chr(code))
        except idna.IDNAError:
            pass
    assert {"\u00ad", "\u034f", "\u200b", "\u3164", "\ufe0f"} < set(ignored)
    for letter in ignored:
        for address in (
            f"https://a{letter}b.example/a/b",
            f"https://example.org/a/b{letter}",
            f"https://example.org/a/b{quote(letter)}",
        ):
            with pytest.raises(argparse.ArgumentTypeError):
                cli.repository_url(address)
