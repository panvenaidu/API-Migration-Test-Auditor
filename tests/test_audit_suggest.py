"""Which tests can reach a fake answer in the ways that real projects write it.

Before 27 December 2026 only "from helpers import pull" was followed. Any other way gave no choices,
and the tool refused the right test, so nobody could replay it. All code here is made up.
"""

import ast

import pytest

from auditor.audit.suggest import tests_using as find_tests
from auditor.audit.suggest import trail
from auditor.discover.detector import Project, SourceFile

HELPER = 'def pull():\n    return {"merge_commit_sha": "a"}\n'
FAKE = '{"merge_commit_sha": "a"}'


def project(files):
    for text in files.values():
        ast.parse(text)
    return Project([SourceFile(path, True, text) for path, text in files.items()], [])


def line_of_fake(text):
    return next(n for n, line in enumerate(text.split("\n"), 1) if "merge_commit_sha" in line)


def found(files, path):
    return find_tests(project(files), path, line_of_fake(files[path]))


@pytest.mark.parametrize(
    "imports, call",
    [
        ("from helpers import pull", "pull()"),
        ("from tests.helpers import pull as made", "made()"),
        ("import helpers", "helpers.pull()"),
        ("import helpers as h", "h.pull()"),
        ("import tests.helpers", "tests.helpers.pull()"),
        ("from tests import helpers", "helpers.pull()"),
        ("from . import helpers as h", "h.pull()"),
        ("from helpers import *", "pull()"),
        ("try:\n    from helpers import pull\nexcept ImportError:\n    pull = None", "pull()"),
    ],
)
def test_every_way_to_import_a_helper_is_followed(imports, call):
    files = {
        "tests/helpers.py": HELPER,
        "tests/test_app.py": f"{imports}\ndef test_it():\n    {call}\ndef test_other(): pass\n",
    }
    assert found(files, "tests/helpers.py") == ["tests/test_app.py::test_it"]


def test_an_import_inside_the_test_is_followed():
    files = {
        "tests/helpers/__init__.py": HELPER,
        "tests/test_app.py": "def test_it():\n    from tests import helpers\n    helpers.pull()\n",
    }
    assert found(files, "tests/helpers/__init__.py") == ["tests/test_app.py::test_it"]


@pytest.mark.parametrize(
    "text",
    [
        "import other\ndef test_it():\n    other.pull()\n",
        "from other import *\ndef test_it():\n    pull()\n",
        "from helpers import push as pull\ndef test_it():\n    pull()\n",
        "import helpers\ndef test_it():\n    helpers.push()\n",
        "def test_it():\n    pull()\n",
    ],
    ids=["other file", "all of another file", "other function", "not this one", "no import"],
)
def test_the_same_name_from_another_place_is_not_a_link(text):
    files = {"tests/helpers.py": HELPER, "tests/test_app.py": text}
    assert found(files, "tests/helpers.py") == []


BASE = f"import unittest\nclass Base(unittest.TestCase):\n    def setUp(self):\n        self.pull = {FAKE}\n"
METHOD = f"class Base:\n    def make(self):\n        return {FAKE}\n"
CHILD = "class TestIt(Base):\n    def test_it(self):\n        self.make()\n    def test_no(self): pass\n"


def test_a_setup_of_a_base_class_runs_before_every_test_of_the_child():
    text = BASE + "class Middle(Base): pass\nclass TestIt(Middle):\n    def test_it(self): pass\n"
    text += "class TestOther:\n    def test_other(self): pass\n"
    assert found({"tests/test_app.py": text}, "tests/test_app.py") == [
        "tests/test_app.py::TestIt::test_it"
    ]


@pytest.mark.parametrize(
    "imports, base",
    [
        ("from base import Base", "Base"),
        ("from base import Base as B", "B"),
        ("import base", "base.Base"),
    ],
)
def test_a_method_of_an_imported_base_class_is_found(imports, base):
    child = CHILD.replace("(Base)", f"({base})")
    files = {"tests/base.py": METHOD, "tests/test_app.py": f"{imports}\n{child}"}
    assert found(files, "tests/base.py") == ["tests/test_app.py::TestIt::test_it"]


def test_a_method_with_the_same_name_in_another_class_is_not_a_link():
    text = METHOD + CHILD.replace("(Base)", "")
    assert found({"tests/test_app.py": text}, "tests/test_app.py") == []


FIXTURE = f"import pytest\n@pytest.fixture\ndef pull():\n    return {FAKE}\n"


@pytest.mark.parametrize(
    "text, expected",
    [
        (FIXTURE + "@pytest.mark.usefixtures('pull')\ndef test_it(): pass\n", "test_it"),
        (
            FIXTURE
            + "@pytest.mark.usefixtures('pull')\nclass TestIt:\n    def test_it(self): pass\n",
            "TestIt::test_it",
        ),
        (
            FIXTURE + "pytestmark = pytest.mark.usefixtures('pull')\ndef test_it(): pass\n",
            "test_it",
        ),
        (FIXTURE + "def test_it(request):\n    request.getfixturevalue('pull')\n", "test_it"),
        (FIXTURE.replace("fixture", "fixture(name='it')") + "def test_it(it): pass\n", "test_it"),
        (
            f"import pytest\n@pytest.mark.parametrize('p', [{FAKE}])\ndef test_it(p): pass\n",
            "test_it",
        ),
        (f"def setup_module():\n    print({FAKE})\ndef test_it(): pass\n", "test_it"),
        (f"if True:\n    PULL = {FAKE}\ndef test_it():\n    PULL\n", "test_it"),
        (
            HELPER
            + "class TestA:\n    class TestB:\n        def test_it(self):\n            pull()\n",
            "TestA::TestB::test_it",
        ),
    ],
    ids=[
        *("usefixtures", "usefixtures on a class", "pytestmark", "getfixturevalue"),
        *("fixture with a name", "parametrize", "setup_module", "inside an if", "nested classes"),
    ],
)
def test_common_ways_inside_one_file(text, expected):
    files = {"tests/test_app.py": text}
    assert found(files, "tests/test_app.py") == [f"tests/test_app.py::{expected}"]


def test_an_automatic_fixture_of_a_conftest_counts_only_below_its_folder():
    files = {
        "tests/unit/conftest.py": FIXTURE.replace("fixture", "fixture(autouse=True)"),
        "tests/unit/test_app.py": "def test_it(): pass\n",
        "tests/test_other.py": "def test_other(): pass\n",
    }
    assert found(files, "tests/unit/conftest.py") == ["tests/unit/test_app.py::test_it"]


def test_the_way_to_the_test_is_named_step_by_step():
    text = "import helpers as h\ndef made():\n    return h.pull()\ndef test_it():\n    made()\n"
    files = project({"tests/helpers.py": HELPER, "tests/test_app.py": text})
    steps = trail(files, "tests/helpers.py", 2, "tests/test_app.py::test_it")
    assert [(step.path, step.label, step.first) for step in steps] == [
        ("tests/helpers.py", "pull", 1),
        ("tests/test_app.py", "made", 2),
        ("tests/test_app.py", "test_it", 4),
    ]


OTHER = "def pull():\n    return {}\ndef push(): pass\n"
PULLED = "def test_it():\n    pull()\n"


@pytest.mark.parametrize(
    "text",
    [
        "from other import pull as p\ndef test_it():\n    p()\n",
        "from other import pull\n" + PULLED,
        "import helpers, other\ndef test_it():\n    helpers.push\n    other.pull()\n",
        "from helpers import pull\ndef test_it():\n    from other import pull\n    pull()\n",
        "def test_no():\n    from other import pull\n    pull()\n" + PULLED,
        "from helpers import pull\ndef test_it():\n    pull = print\n    pull()\n",
        "from helpers import pull\ndef test_it():\n    [pull for pull in range(3)]\n",
        "import helpers\ndef test_it(helpers):\n    helpers.pull()\n",
        "from other import *\nfrom helpers import push\n" + PULLED,
        "from .other import pull\n" + PULLED,
        "from .. import helpers\ndef test_it():\n    helpers.pull()\n",
    ],
    ids=[
        *("same name, renamed", "same name", "both modules", "import in the test wins"),
        *("import in another test", "variable", "loop variable", "argument", "star"),
        *("relative", "wrong folder"),
    ],
)
def test_a_name_leads_only_to_the_module_that_it_comes_from(text):
    files = {"tests/helpers.py": HELPER, "tests/other.py": OTHER, "tests/test_app.py": text}
    assert found(files, "tests/helpers.py") == []


def test_a_name_that_another_file_passes_on_is_followed():
    files = {
        "tests/kit/helpers.py": HELPER,
        "tests/kit/more.py": "from .helpers import *\n",
        "tests/kit/__init__.py": "from .more import pull as made\nfrom .loop import x\n",
        "tests/kit/loop.py": "from . import x\nfrom tests.kit import *\n",
        "tests/test_app.py": "from kit import made, x\ndef test_it():\n    made()\n"
        "def test_no():\n    x()\n",
    }
    assert found(files, "tests/kit/helpers.py") == ["tests/test_app.py::test_it"]


def test_the_nearest_of_two_modules_with_one_name_is_meant():
    files = {
        "tests/a/helpers.py": HELPER,
        "tests/b/helpers.py": OTHER,
        "tests/a/test_a.py": "from helpers import pull\n" + PULLED,
        "tests/b/test_b.py": "from helpers import pull\n" + PULLED,
    }
    assert found(files, "tests/a/helpers.py") == ["tests/a/test_a.py::test_it"]


def test_a_module_of_the_app_is_not_a_helper_with_the_same_name():
    text = "from helpers import pull\n" + PULLED
    files = project({"tests/a/helpers.py": HELPER, "test_app.py": text})
    assert find_tests(files, "tests/a/helpers.py", 2) == ["test_app.py::test_it"]
    files.files.append(SourceFile("helpers.py", False, OTHER))
    assert find_tests(files, "tests/a/helpers.py", 2) == []


@pytest.mark.parametrize("setup", ["def setup_module():", "def setUpModule():"])
def test_a_setup_of_a_file_does_not_follow_a_helper_to_another_file(setup):
    files = {
        "tests/test_app.py": f"{setup}\n    print({FAKE})\ndef tool(): pass\ndef test_it(): pass\n",
        "tests/test_other.py": "from test_app import tool\ndef test_other():\n    tool()\n",
    }
    assert found(files, "tests/test_app.py") == ["tests/test_app.py::test_it"]


def test_an_automatic_fixture_does_not_follow_a_helper_to_another_file():
    text = FIXTURE.replace("fixture", "fixture(autouse=True)") + "def tool(): pass\n"
    files = {
        "tests/test_app.py": text + "def test_it(): pass\n",
        "tests/test_other.py": "from test_app import tool\ndef test_other():\n    tool()\n",
        "tests/test_same.py": "from test_app import pull\ndef test_same(): pass\n",
    }
    # Importing the fixture itself does make it run there.
    assert found(files, "tests/test_app.py") == [
        "tests/test_app.py::test_it",
        "tests/test_same.py::test_same",
    ]


def test_a_setup_runs_only_where_pytest_runs_it():
    text = f"def setup_function():\n    print({FAKE})\ndef test_it(): pass\n"
    text += "class TestA:\n    def test_no(self): pass\n"
    assert found({"tests/test_app.py": text}, "tests/test_app.py") == ["tests/test_app.py::test_it"]
    files = {"tests/conftest.py": f"def setup_module():\n    print({FAKE})\n"}
    files["tests/test_app.py"] = "def test_it(): pass\n"
    assert found(files, "tests/conftest.py") == []
    text = FIXTURE.replace("fixture", "fixture(autouse=False)") + "def test_no(): pass\n"
    assert found({"tests/test_app.py": text}, "tests/test_app.py") == []


def test_a_fixture_of_a_conftest_is_known_only_below_and_a_nearer_one_wins():
    asks = "def test_it(pull): pass\n"
    files = {
        "tests/unit/conftest.py": FIXTURE,
        "tests/unit/test_app.py": asks,
        "tests/test_outside.py": asks,
        "tests/unit/test_own.py": FIXTURE.replace("merge_commit_sha", "id") + asks,
        "tests/unit/deep/conftest.py": FIXTURE.replace("merge_commit_sha", "id"),
        "tests/unit/deep/test_deep.py": asks,
    }
    assert found(files, "tests/unit/conftest.py") == ["tests/unit/test_app.py::test_it"]


def test_a_fixture_that_builds_on_the_one_it_replaces_is_followed():
    wrapped = "import pytest\n@pytest.fixture\ndef pull(pull):\n    return pull\n"
    files = {
        "tests/conftest.py": FIXTURE,
        "tests/test_app.py": wrapped + "def test_it(pull): pass\n",
    }
    assert found(files, "tests/conftest.py") == ["tests/test_app.py::test_it"]


@pytest.mark.parametrize("name, asked", [("", "pull"), ("(name='it')", "it")])
def test_an_imported_fixture_is_followed(name, asked):
    files = {
        "tests/fixtures.py": FIXTURE.replace("fixture", f"fixture{name}"),
        "tests/test_app.py": f"from fixtures import pull\ndef test_it({asked}): pass\n",
    }
    assert found(files, "tests/fixtures.py") == ["tests/test_app.py::test_it"]


def test_a_class_of_another_module_with_the_same_name_is_not_the_base():
    text = f"import other\n{METHOD}{CHILD.replace('(Base)', '(other.Base)')}"
    files = {"tests/test_app.py": text, "tests/other.py": "class Base: pass\n"}
    assert found(files, "tests/test_app.py") == []


def test_a_star_after_a_changed_attribute_does_not_stop_the_reading():
    """This once raised an error, found by reading the standard library."""
    text = (
        "import helpers\nhelpers.x = 1\nfrom other import *\ndef test_it():\n    helpers.pull()\n"
    )
    files = {"tests/helpers.py": HELPER, "tests/other.py": OTHER, "tests/test_app.py": text}
    assert found(files, "tests/helpers.py") == ["tests/test_app.py::test_it"]


def test_two_classes_that_extend_each_other_do_not_stop_the_reading():
    text = f"{METHOD.replace('Base', 'Base(TestIt)')}{CHILD}"
    assert found({"tests/test_app.py": text}, "tests/test_app.py")
