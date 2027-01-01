"""Compare the tests that the tool links to a fake answer with the tests that really use it.

Every case is made up and also runs with the real pytest. A small plugin writes down which test
called fake(). So the right answer comes from Python and pytest, and not from our reading of them.
"""

import os
import random
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from auditor.audit.imports import Ref
from auditor.audit.names import MAX_BINDINGS, Reader
from auditor.audit.suggest import doubts, in_order, read_units
from auditor.audit.suggest import tests_using as find_tests
from auditor.discover.detector import Project, SourceFile

RECORDER = """
import builtins, os
def fake(answer):
    test = os.environ.get("PYTEST_CURRENT_TEST", "").rpartition(" ")[0].partition("[")[0]
    with open(os.environ["USED"], "a") as file:
        file.write(test + "\\n")
    return answer
builtins.fake = fake
"""
PULL = 'def pull():\n    return fake({"merge_commit_sha": 1})\n'
OTHER = "def pull():\n    return {}\ndef push(): pass\nclass Base:\n    def make(self): return {}\n"
FIXTURE = "import pytest\n@pytest.fixture\n" + PULL
AUTO = "import pytest\n@pytest.fixture(autouse=True)\n" + PULL
PLAIN = "@pytest.fixture\ndef pull():\n    return {}\n"
BASE = 'class Base:\n    def make(self):\n        return fake({"merge_commit_sha": 1})\n'
SETUP = "import unittest\nclass Base(unittest.TestCase):\n    def setUp(self):\n        "
SETUP += 'self.x = fake({"merge_commit_sha": 1})\n'
USE = "def test_it():\n    pull()\n"

HELPED = {
    "set again": "from helpers import pull\ndef test_it():\n    pull = print\n    pull()\n",
    "import, then set again": "def test_it():\n    from helpers import pull\n    pull = print\n"
    "    pull()\n",
    "used, then set again": "def test_it():\n    from helpers import pull\n    pull()\n"
    "    pull = print\n",
    "file sets it again": "from helpers import pull\npull = print\n" + USE,
    "file sets it again below": "from helpers import pull\n" + USE + "pull = print\n",
    "file defines it again": "from helpers import pull\ndef pull(): pass\n" + USE,
    "class with the name": "from helpers import pull\nclass pull: pass\n" + USE,
    "second import": "from helpers import pull\nfrom other import pull\n" + USE,
    "second import first": "from other import pull\nfrom helpers import pull\n" + USE,
    "star after": "from helpers import pull\nfrom other import *\n" + USE,
    "star before": "from other import *\nfrom helpers import pull\n" + USE,
    "two stars": "from helpers import *\nfrom other import *\n" + USE,
    "two stars, turned": "from other import *\nfrom helpers import *\n" + USE,
    "star keeps it": "from helpers import pull\nfrom empty import *\n" + USE,
    "wrapped": "from helpers import pull\nold = pull\ndef pull(): old()\n" + USE,
    "wrapped in place": "import functools\nfrom helpers import pull\n"
    "pull = functools.partial(pull)\n" + USE,
    "walrus": "from helpers import pull\ndef test_it():\n    (pull := print)\n    pull()\n",
    "for": "from helpers import pull\ndef test_it():\n    for pull in [print]:\n        pull()\n",
    "with": "import contextlib\ndef test_it():\n    from helpers import pull\n"
    "    with contextlib.nullcontext(print) as pull:\n        pull()\n",
    "tuple": "def test_it():\n    from helpers import pull\n    pull, x = print, 1\n    pull()\n",
    "star target": "def test_it():\n    from helpers import pull\n    x, *pull = 1, 2\n    str(pull)\n",
    "match": "def test_it():\n    from helpers import pull\n    match print:\n"
    "        case pull: pull()\n",
    "except": "def test_it():\n    from helpers import pull\n    try: int('x')\n"
    "    except ValueError as pull: str(pull)\n",
    "both branches": "import os\ndef test_it():\n    from helpers import pull\n"
    "    if os.sep: pull = print\n    else: pull = str\n    pull()\n",
    "after return": "def test_it():\n    from helpers import pull\n    return\n    pull()\n",
    "import error": "try:\n    from nothing import pull\nexcept ImportError:\n"
    "    from helpers import pull\n" + USE,
    "loop variable": "from helpers import pull\ndef test_it():\n    [pull for pull in (1, 2)]\n",
    "loop over it": "from helpers import pull\ndef test_it():\n    [x for x in pull()]\n",
    "lambda argument": "from helpers import pull\ndef test_it():\n    (lambda pull: pull())(print)\n",
    "lambda": "from helpers import pull\ndef test_it():\n    (lambda: pull())()\n",
    "inner function": "from helpers import pull\ndef test_it():\n    def go(): pull()\n    go()\n",
    "inner function, set later": "def test_it():\n    from helpers import pull\n"
    "    def go(): pull()\n    pull = print\n    go()\n",
    "inner function, set after": "def test_it():\n    from helpers import pull\n"
    "    def go(): pull()\n    go()\n    pull = print\n",
    "inner function with the name": "from helpers import pull\ndef test_it():\n"
    "    def pull(): pass\n    pull()\n",
    "inner lambda, set later": "def test_it():\n    from helpers import pull\n"
    "    go = lambda: pull()\n    pull = print\n    go()\n",
    "inner class": "from helpers import pull\ndef test_it():\n    class A:\n"
    "        def go(self): pull()\n    A().go()\n",
    "inner class hides nothing": "from helpers import pull\ndef test_it():\n    class A:\n"
    "        pull = print\n        def go(self): pull()\n    A().go()\n",
    "global": "from helpers import pull\ndef test_it():\n    global pull\n    pull = print\n"
    "    pull()\n",
    "nonlocal": "def test_it():\n    from helpers import pull\n    def go():\n"
    "        nonlocal pull\n        pull = print\n        pull()\n    go()\n",
    "class name in a method": "from helpers import pull\nclass TestA:\n    pull = print\n"
    "    def test_it(self): pull()\n",
    "import in a class": "class TestA:\n    from other import pull\n"
    "    def test_it(self): self.pull.__name__\n",
    "module set again": "import helpers\ndef test_it():\n    import other as helpers\n"
    "    helpers.pull()\n",
    "attribute of a variable": "import helpers\ndef test_it():\n    import types\n"
    "    helpers = types.SimpleNamespace(pull=print)\n    helpers.pull()\n",
    "two tests": "def test_no():\n    from other import pull\n    pull()\ndef test_it():\n"
    "    from helpers import pull\n    pull()\n",
    "default value": "from helpers import pull\ndef go(x=pull): x()\ndef test_it():\n    go()\n",
    "deleted": "def test_it():\n    from helpers import pull\n    del pull\n    try: pull()\n"
    "    except NameError: pass\n",
    "the test is defined twice": "from helpers import pull\ndef test_it():\n    pull()\n"
    "def test_it(): pass\n",
    "attribute set again": "import helpers\ndef test_it():\n    helpers.pull = print\n"
    "    helpers.pull()\n",
    "finally": "def test_it():\n    from helpers import pull\n    try: pass\n"
    "    finally: pull = print\n    pull()\n",
    "default hides it": "from helpers import pull\ndef go(pull=print): pull()\n"
    "def test_it():\n    go()\n",
    "kept in a class": "import helpers\nclass TestA:\n    make = staticmethod(helpers.pull)\n"
    "    def test_it(self): self.make()\n",
    "while": "def test_it():\n    from other import pull\n    for x in (1, 2):\n        pull()\n"
    "        from helpers import pull\n",
}
"""Tests in test_app.py. The fake is in helpers.py, and other.py has the same names without it."""

FAKE = 'fake({"merge_commit_sha": 1})'
HELPED |= {
    "a module with another name here": "import helpers\ndef test_it():\n    kit = helpers\n"
    "    kit.pull()\n",
    "a module with another name in the file": "import helpers\nkit = helpers\n"
    "def test_it():\n    kit.pull()\n",
    "a second name of a second name": "def test_it():\n    import helpers\n    a = helpers\n"
    "    b = a\n    b.pull()\n",
    "a walrus names a module": "import helpers\ndef test_it():\n    (kit := helpers).pull()\n"
    "def test_also():\n    if kit := helpers: kit.pull()\n",
    "two names at once": "import helpers, other\ndef test_it():\n"
    "    kit, more = helpers, other\n    kit.pull()\ndef test_no():\n"
    "    kit, more = helpers, other\n    more.pull()\n",
    "the name of a module set again": "import helpers, other\ndef test_no():\n    kit = helpers\n"
    "    kit = other\n    kit.pull()\n",
    "a class with another name": "import helpers\nMade = helpers\nclass TestA:\n"
    "    make = staticmethod(Made.pull)\n    def test_it(self): self.make()\n",
    "nonlocal import": "def test_it():\n    pull = print\n    def load():\n"
    "        nonlocal pull\n        from helpers import pull\n    load()\n    pull()\n",
    "nonlocal second name": "import helpers\ndef test_it():\n    kit = None\n    def load():\n"
    "        nonlocal kit\n        kit = helpers\n    load()\n    kit.pull()\n",
    "nonlocal two levels up": "def test_it():\n    pull = None\n    def load():\n"
    "        def more():\n            nonlocal pull\n            from helpers import pull\n"
    "        more()\n    load()\n    pull()\n",
    "nonlocal, set back, and again": "def test_it():\n    pull = None\n    def load():\n"
    "        nonlocal pull\n        from helpers import pull\n    load()\n    pull = None\n"
    "    load()\n    pull()\n",
    "nonlocal in the function itself": "def test_no():\n    pull = print\n    def load():\n"
    "        nonlocal pull\n        from other import pull\n        pull()\n    load()\n"
    "    pull()\n",
    "global import": "def load():\n    global pull\n    from helpers import pull\n"
    "def test_it():\n    load()\n    pull()\n",
    "global import in setup_module": "def setup_module():\n    global kit\n"
    "    import helpers as kit\ndef test_it():\n    kit.pull()\n",
    "global import from another file": "def load():\n    global pull\n    from other import pull\n"
    "def test_no():\n    load()\n    pull()\n",
    "a star, then set in one case": "import os\nfrom helpers import *\n"
    "if not os.sep: pull = print\n" + USE,
    "deleted, and imported again": "from other import pull\ndel pull\n"
    "from helpers import pull\n" + USE,
}
MADE = f"    def make(self): return {FAKE}\n"
NOT_MADE = "    def make(self): return {}\n"
CALLS = "    def test_{}(self): self.make()\n"


def family(*lines):
    """Classes without a body of their own, or with the one that is given."""
    return "".join(line if line.endswith("\n") else f"class {line}: pass\n" for line in lines)


INHERITED = {
    "a common base comes last": family(
        f"class Base:\n{MADE}",
        "Left(Base)",
        f"class Right(Base):\n{NOT_MADE}",
        f"class TestA(Left, Right):\n{CALLS.format('no')}",
    ),
    "a common base comes last, turned": family(
        f"class Base:\n{NOT_MADE}",
        "Left(Base)",
        f"class Right(Base):\n{MADE}",
        f"class TestA(Left, Right):\n{CALLS.format('it')}",
    ),
    "the first base wins": family(
        f"class Left:\n{MADE}",
        f"class Right:\n{NOT_MADE}",
        f"class TestA(Left, Right):\n{CALLS.format('it')}",
        f"class TestB(Right, Left):\n{CALLS.format('no')}",
    ),
    "depth does not count": family(
        "Top",
        f"class Left(Top):\n{NOT_MADE}",
        "Mid(Left)",
        f"class Right(Top):\n{MADE}",
        f"class TestA(Mid, Right):\n{CALLS.format('no')}",
    ),
    "the example of Python's own rule": family(
        "O",
        "F(O)",
        f"class E(O):\n{MADE}",
        f"class D(O):\n{NOT_MADE}",
        "C(D, F)",
        "B(E, D)",
        f"class TestA(B, C):\n{CALLS.format('it')}",
        f"class TestB(C):\n{CALLS.format('no')}",
    ),
    "a sister of the common base": family(
        "D",
        f"class E:\n{MADE}",
        "F",
        "B(D, E)",
        f"class C(D, F):\n{NOT_MADE}",
        f"class TestA(B, C):\n{CALLS.format('no')}",
        f"class TestB(B):\n{CALLS.format('it')}",
    ),
    "a sister of the common base, turned": family(
        "D",
        f"class E:\n{NOT_MADE}",
        "F",
        "B(D, E)",
        f"class C(D, F):\n{MADE}",
        f"class TestA(B, C):\n{CALLS.format('it')}",
        f"class TestB(B):\n{CALLS.format('no')}",
    ),
    "super goes to the sister": family(
        f"class Base:\n{NOT_MADE}",
        "class Left(Base):\n    def make(self): return super().make()\n",
        f"class Right(Base):\n{MADE}",
        f"class TestA(Left, Right):\n{CALLS.format('it')}",
        f"class TestB(Left):\n{CALLS.format('no')}",
    ),
    "super does not reach the common base": family(
        f"class Base:\n{MADE}",
        "class Left(Base):\n    def make(self): return super().make()\n",
        f"class Right(Base):\n{NOT_MADE}",
        f"class TestA(Left, Right):\n{CALLS.format('no')}",
        f"class TestB(Left):\n{CALLS.format('it')}",
    ),
    "a base with another name": family(
        f"class Base:\n{MADE}",
        "Other = Base\n",
        f"class TestA(Other):\n{CALLS.format('it')}",
    ),
    "a base with brackets": family(
        "from typing import Generic, TypeVar\nT = TypeVar('T')\n",
        f"class Base(Generic[T]):\n{MADE}",
        f"class TestA(Base[int]):\n{CALLS.format('it')}",
    ),
    "a class deletes its own method": family(
        f"class Base:\n{MADE}",
        f"class TestA(Base):\n{NOT_MADE}    del make\n{CALLS.format('it')}",
    ),
    "a class has a method in one case only": family(
        f"import os\nclass Base:\n{MADE}",
        "class TestA(Base):\n    if not os.sep:\n        def make(self): pass\n"
        + CALLS.format("it"),
    ),
    "a common base with a fixture": family(
        f"import pytest\nclass Base:\n    @pytest.fixture\n    def pull(self): return {FAKE}\n",
        "Left(Base)",
        "class Right(Base):\n    @pytest.fixture\n    def pull(self): pass\n",
        "class TestA(Left, Right):\n    def test_no(self, pull): pass\n",
        "class TestB(Left):\n    def test_it(self, pull): pass\n",
    ),
    "unittest's own setUp comes first": family(
        f"import unittest\nclass Mixin:\n    def setUp(self): {FAKE}\n",
        "class TestA(unittest.TestCase, Mixin):\n    def test_no(self): pass\n",
        "class TestB(Mixin, unittest.TestCase):\n    def test_it(self): pass\n",
    ),
    "setUp of a plain class": f"class TestA:\n    def setUp(self): {FAKE}\n"
    "    def test_no(self): pass\n",
    "asyncSetUp": "from unittest import IsolatedAsyncioTestCase, TestCase\nclass Mixin:\n"
    f"    async def asyncSetUp(self): {FAKE}\n"
    "class TestA(Mixin, TestCase):\n    def test_no(self): pass\n"
    "class TestB(Mixin, IsolatedAsyncioTestCase):\n    def test_it(self): pass\n",
    "a mixin that is not of unittest stands after its setup": family(
        f"class Mixin:\n    def setUp(self): {FAKE}\n",
        "from unittest import IsolatedAsyncioTestCase, TestCase\n"
        "class TestA(IsolatedAsyncioTestCase, Mixin):\n    def test_no(self): pass\n"
        "class TestB(Mixin, IsolatedAsyncioTestCase):\n    def test_it(self): pass\n",
    ),
    "the async setup of the mixin stands after the one of Python": family(
        "from unittest import TestCase\n"
        f"class Mixin(TestCase):\n    def asyncSetUp(self): {FAKE}\n",
        "from unittest import IsolatedAsyncioTestCase\n"
        "class TestA(IsolatedAsyncioTestCase, Mixin):\n    def test_no(self): pass\n",
    ),
    "a class setup of the mixin below an async base": family(
        "from unittest.case import TestCase\nclass Mixin(TestCase):\n    @classmethod\n"
        f"    def setUpClass(cls): {FAKE}\n",
        "import unittest.async_case as cases\n"
        "class TestA(cases.IsolatedAsyncioTestCase, Mixin):\n    def test_it(self): pass\n",
    ),
    "super in an async base leads to the mixin": family(
        "from unittest import IsolatedAsyncioTestCase, TestCase\n"
        f"class Mixin(TestCase):\n    def setUp(self): {FAKE}\n"
        "class Middle(IsolatedAsyncioTestCase):\n    def setUp(self): super().setUp()\n",
        "class TestA(Middle, Mixin):\n    def test_it(self): pass\n"
        "class TestB(Middle):\n    def test_no(self): pass\n",
    ),
    "an async unittest base inherits its setup after the mixin": family(
        "from unittest import IsolatedAsyncioTestCase, TestCase\n"
        f"class Mixin(TestCase):\n    def setUp(self): {FAKE}\n",
        "class TestA(IsolatedAsyncioTestCase, Mixin):\n    def test_it(self): pass\n",
    ),
}
BOTH = "def setUpModule(): {}\ndef setup_module(): {}\ndef test_{}(): pass\n"
SPARE = "import pytest\n@pytest.fixture\ndef spare(): pass\n"
SETUPS = {
    "pytest skips the second setup": BOTH.format("pass", FAKE, "no"),
    "pytest runs the first setup": BOTH.format(FAKE, "pass", "it"),
    "the order in the file does not count": f"def setup_module(): {FAKE}\n"
    "def setUpModule(): pass\ndef test_no(): pass\nclass TestA:\n    def test_no(self): pass\n",
    "the first setup is None": f"setUpModule = None\ndef setup_module(): {FAKE}\n"
    "def test_it(): pass\n",
    "the first setup aliases None": f"missing = None\nsetUpModule = missing\n"
    f"def setup_module(): {FAKE}\ndef test_it(): pass\n",
    "the first setup aliases a fixture": "import pytest\n@pytest.fixture\ndef other(): pass\n"
    f"setUpModule = other\ndef setup_module(): {FAKE}\ndef test_it(): pass\n",
    "the first setup aliases a hook": "def other(): pass\nsetUpModule = other\n"
    f"def setup_module(): {FAKE}\ndef test_no(): pass\n",
    "the first setup is an alias of an alias of None": "nothing = None\nmissing = nothing\n"
    f"setUpModule = missing\ndef setup_module(): {FAKE}\ndef test_it(): pass\n",
    "the first setup is one of two hooks": "import os\ndef a(): pass\ndef b(): pass\n"
    f"setUpModule = a if os.sep else b\ndef setup_module(): {FAKE}\ndef test_no(): pass\n",
    "the first setup is None or a hook": "import os\ndef other(): pass\n"
    f"setUpModule = None if os.sep else other\ndef setup_module(): {FAKE}\n"
    "def test_it(): pass\n",
    "the first setup is None after an if": "import os\nif os.sep:\n    setUpModule = None\n"
    f"else:\n    def setUpModule(): pass\ndef setup_module(): {FAKE}\ndef test_it(): pass\n",
    "a call gives None as the first setup": "def choose(): return None\n"
    f"setUpModule = choose()\ndef setup_module(): {FAKE}\ndef test_it(): pass\n",
    "a call gives the first setup, or else a fixture": f"{SPARE}def choose():\n"
    f"    def hook(): {FAKE}\n    return hook\n"
    "setUpModule = choose() or spare\ndef setup_module(): pass\ndef test_it(): pass\n",
    "a call or a fixture, by an if": f"import os\n{SPARE}def choose():\n"
    f"    def hook(): {FAKE}\n    return hook\n"
    "setUpModule = choose() if os.sep else spare\ndef test_it(): pass\n",
    "a call gives None, and then there is a fixture": f"{SPARE}def choose(): return None\n"
    f"setUpModule = choose() or spare\ndef setup_module(): {FAKE}\ndef test_it(): pass\n",
    "a call or a fixture, behind a second name": f"{SPARE}def choose():\n"
    f"    def hook(): {FAKE}\n    return hook\n"
    "first = choose() or spare\nsetUpModule = first\ndef test_it(): pass\n",
    "a call or a fixture in a class": f"{SPARE}def choose():\n"
    f"    def hook(self): {FAKE}\n    return hook\n"
    "class TestA:\n    setup_method = choose() or spare\n    def test_it(self): pass\n",
    "None or a fixture is never a setup": f"import pytest\n@pytest.fixture\ndef spare(): {FAKE}\n"
    "setUpModule = None or spare\ndef test_no(): pass\n",
    "after None or a fixture comes the second setup": f"{SPARE}setUpModule = None or spare\n"
    f"def setup_module(): {FAKE}\ndef test_it(): pass\n",
    "a fixture hides the hook after it": f"{SPARE}def hook(): pass\n"
    f"setUpModule = spare or hook\ndef setup_module(): {FAKE}\ndef test_it(): pass\n",
    "a hook hides the fixture after it": f"{SPARE}def hook(): pass\nsetUpModule = hook or spare\n"
    f"def setup_module(): {FAKE}\ndef test_no(): pass\n",
    "a fixture, because there is a hook": f"{SPARE}def hook(): pass\nsetUpModule = hook and spare\n"
    f"def setup_module(): {FAKE}\ndef test_it(): pass\n",
    "None, because there is no hook": f"{SPARE}setUpModule = None and spare\n"
    f"def setup_module(): {FAKE}\ndef test_it(): pass\n",
    "the first setup is None in brackets": f"setUpModule = (none := None)\n"
    f"def setup_module(): {FAKE}\ndef test_it(): pass\n",
    "two setups from one call": "def choose(): return None, None\n"
    f"setUpModule, spare = choose()\ndef setup_module(): {FAKE}\ndef test_it(): pass\n",
    "two setups in one line": f"setUpModule, spare = None, 1\ndef setup_module(): {FAKE}\n"
    "def test_it(): pass\n",
    "the first setup is None in a class": "class Kit:\n    hook = None\nsetUpModule = Kit.hook\n"
    f"def setup_module(): {FAKE}\ndef test_it(): pass\n",
    "the first setup is a method": "class Kit:\n    def hook(): pass\nsetUpModule = Kit.hook\n"
    f"def setup_module(): {FAKE}\ndef test_no(): pass\n",
    "the first setup is a part of an object": "class Kit:\n    hook = None\nkit = Kit()\n"
    f"setUpModule = kit.hook\ndef setup_module(): {FAKE}\ndef test_it(): pass\n",
    "the first setup is None in another file": "import other\nother.hook = None\n"
    f"setUpModule = other.hook\ndef setup_module(): {FAKE}\ndef test_it(): pass\n",
    "setup_function is an alias of a fixture": "import pytest\n@pytest.fixture\n"
    f"def other(): {FAKE}\nsetup_function = other\ndef test_no(): pass\n",
    "setup_method is an alias of a function": f"def other(self): {FAKE}\n"
    "class TestA:\n    setup_method = other\n    def test_it(self): pass\n",
    "the first setup is a fixture": "import pytest\n@pytest.fixture\ndef setUpModule(): pass\n"
    f"def setup_module(): {FAKE}\ndef test_it(): pass\n",
    "the first setup is not there after all": f"import os\ndef setup_module(): {FAKE}\n"
    "if not os.sep:\n    def setUpModule(): pass\ndef test_it(): pass\n",
    "the first setup is deleted": f"def setUpModule(): pass\ndel setUpModule\n"
    f"def setup_module(): {FAKE}\ndef test_it(): pass\n",
    "the first setup comes from Python": "from tempfile import gettempdir as setUpModule\n"
    f"def setup_module(): {FAKE}\ndef test_no(): pass\n",
    "the first setup comes from another file": "from other import push as setUpModule\n"
    f"def setup_module(): {FAKE}\ndef test_no(): pass\n",
    "unittest classes get the first one too": "import unittest\n"
    + BOTH.format("pass", FAKE, "no")
    + "class TestA(unittest.TestCase):\n    def test_no(self): pass\n",
    "setup_method is a fixture": "import pytest\nclass TestA:\n    @pytest.fixture\n"
    f"    def setup_method(self): {FAKE}\n    def test_no(self): pass\n",
}

INSIDE = {
    "defined twice": PULL + "def pull(): pass\n" + USE,
    "defined twice, turned": "def pull(): pass\n" + PULL + USE,
    "same name in another module": "import other\n" + PULL + "def test_it():\n    other.pull()\n",
    "attribute with the name": PULL + "class A: pull = 1\ndef test_it():\n    A().pull\n",
    "variable with the name": PULL + "def test_it():\n    pull = 1\n    str(pull)\n",
    "class replaces an automatic fixture": AUTO
    + "class TestA:\n    @pytest.fixture\n    def pull(self): pass\n    def test_no(self): pass\n"
    + "def test_it(): pass\n",
    "class replaces and asks for it": AUTO
    + "class TestA:\n    @pytest.fixture\n    def pull(self, pull): pass\n"
    + "    def test_it(self): pass\n",
    "base class replaces an automatic fixture": AUTO
    + "class Base:\n    @pytest.fixture\n    def pull(self): pass\n"
    + "class TestA(Base):\n    def test_no(self): pass\n",
    "outer class replaces an automatic fixture": AUTO
    + "class TestA:\n    @pytest.fixture\n    def pull(self): pass\n"
    + "    class TestB:\n        def test_no(self): pass\n",
    "class replaces a fixture by its other name": AUTO
    + "class TestA:\n    @pytest.fixture(name='pull')\n    def some(self): pass\n"
    + "    def test_no(self): pass\n",
    "same function name, other fixture name": AUTO
    + "class TestA:\n    @pytest.fixture(name='some')\n    def pull(self): pass\n"
    + "    def test_it(self): pass\n",
    "class replaces a fixture": FIXTURE
    + "class TestA:\n    @pytest.fixture\n    def pull(self): pass\n"
    + "    def test_no(self, pull): pass\ndef test_it(pull): pass\n",
    "fixture defined twice": FIXTURE + PLAIN + "def test_no(pull): pass\n",
    "automatic fixture defined twice": AUTO + PLAIN + "def test_no(): pass\n",
    "automatic fixture of one class": "import pytest\nclass TestA:\n"
    "    @pytest.fixture(autouse=True)\n    def pull(self): fake({'merge_commit_sha': 1})\n"
    "    def test_it(self): pass\nclass TestB:\n    def test_no(self): pass\n",
    "automatic fixture turned off": AUTO.replace("True", "False") + "def test_no(): pass\n",
    "parametrize replaces": FIXTURE
    + "@pytest.mark.parametrize('pull', [1])\ndef test_no(pull): pass\n",
    "parametrize replaces an automatic one": AUTO
    + "@pytest.mark.parametrize('x, pull', [(1, 2)])\ndef test_no(x, pull): pass\n",
    "parametrize on a class": FIXTURE
    + "@pytest.mark.parametrize(['pull'], [(1,)])\nclass TestA:\n    def test_no(self, pull): pass\n",
    "parametrize through": "import pytest\n@pytest.fixture\ndef pull(request):\n"
    "    fake({'merge_commit_sha': 1})\n"
    "@pytest.mark.parametrize('pull', [1], indirect=True)\ndef test_it(pull): pass\n",
    "argument with a default": FIXTURE + "def test_no(pull=1): pass\n",
    "argument of patch": "from unittest.mock import patch\n"
    + FIXTURE
    + "@patch('os.sep')\ndef test_no(pull): pass\n",
    "a fixture asks for a replaced one": FIXTURE
    + "@pytest.fixture\ndef more(pull): pass\n"
    + "class TestA:\n    @pytest.fixture\n    def pull(self): pass\n"
    + "    def test_no(self, more): pass\ndef test_it(more): pass\n",
    "a method is replaced": BASE
    + "class TestA(Base):\n    def make(self): pass\n    def test_no(self): self.make()\n"
    + "class TestB(Base):\n    def test_it(self): self.make()\n",
    "a replaced method is called with super": BASE
    + "class TestA(Base):\n    def make(self): super().make()\n    def test_it(self): self.make()\n",
    "a base method calls a replaced one": BASE
    + "    def go(self): self.make()\nclass TestA(Base):\n    def make(self): pass\n"
    + "    def test_no(self): self.go()\nclass TestB(Base):\n    def test_it(self): self.go()\n",
    "a base method calls the one with the fake": "class Base:\n    def make(self): pass\n"
    "    def go(self): self.make()\nclass TestA(Base):\n"
    "    def make(self): fake({'merge_commit_sha': 1})\n    def test_it(self): self.go()\n"
    "class TestB(Base):\n    def test_no(self): self.go()\n",
    "the nearest of two base classes": BASE
    + "class Near:\n    def make(self): pass\nclass TestA(Near, Base):\n"
    + "    def test_no(self): self.make()\nclass TestB(Base, Near):\n"
    + "    def test_it(self): self.make()\n",
    "a method is set again on self": BASE
    + "class TestA(Base):\n    def test_no(self):\n        self.make = print\n"
    + "        self.make()\n",
    "a class sets a method again": BASE
    + "class TestA(Base):\n    make = print\n    def test_no(self): self.make()\n",
    "a method with a second name": BASE
    + "    also = make\nclass TestA(Base):\n    def test_it(self): self.also()\n",
    "a class drops an automatic fixture": "import pytest\nclass Base:\n"
    "    @pytest.fixture(autouse=True)\n    def pull(self): fake({'merge_commit_sha': 1})\n"
    "class TestA(Base):\n    pull = None\n    def test_no(self): pass\n",
    "getfixturevalue finds the nearest": FIXTURE
    + "class TestA:\n    @pytest.fixture\n    def pull(self): pass\n"
    + "    def test_no(self, request): request.getfixturevalue('pull')\n",
    "a fixture is deleted": AUTO + "del pull\ndef test_no(): pass\n",
    "setUp is replaced": SETUP + "class TestA(Base):\n    def setUp(self): pass\n"
    "    def test_no(self): pass\nclass TestB(Base):\n    def test_it(self): pass\n",
    "setUp calls super": SETUP + "class TestA(Base):\n    def setUp(self): super().setUp()\n"
    "    def test_it(self): pass\n",
    "setup_module defined twice": "def setup_function(): fake({'merge_commit_sha': 1})\n"
    "def setup_function(): pass\ndef test_no(): pass\n",
    "setup_method outside a class": "def setup_method(): fake({'merge_commit_sha': 1})\n"
    "class TestA:\n    def test_no(self): pass\n",
    **INHERITED,
    **SETUPS,
}
"""Everything is in test_app.py."""

SEVERAL = {
    "a file replaces a shared automatic fixture": {
        "conftest.py": AUTO,
        "test_app.py": "import pytest\n" + PLAIN + "def test_no(): pass\n",
        "test_b.py": "def test_it(): pass\n",
    },
    "a nearer conftest replaces it": {
        "conftest.py": AUTO,
        "unit/conftest.py": "import pytest\n" + PLAIN,
        "unit/test_app.py": "def test_no(): pass\n",
        "test_b.py": "def test_it(): pass\n",
    },
    "a shared fixture asks for a replaced one": {
        "conftest.py": FIXTURE + "@pytest.fixture\ndef more(pull): pass\n",
        "test_app.py": "import pytest\n" + PLAIN + "def test_no(more): pass\n",
        "test_b.py": "def test_it(more): pass\n",
    },
    "a shared fixture asks for the one with the fake": {
        "conftest.py": "import pytest\n" + PLAIN + "@pytest.fixture\ndef more(pull): pass\n",
        "test_app.py": FIXTURE + "def test_it(more): pass\n",
        "test_b.py": "def test_no(more): pass\n",
    },
    "an imported fixture replaces a shared one": {
        "conftest.py": FIXTURE,
        "plain.py": "import pytest\n" + PLAIN,
        "test_app.py": "from plain import pull\ndef test_no(pull): pass\n",
        "test_b.py": "def test_it(pull): pass\n",
    },
    "an imported fixture with another name here": {
        "conftest.py": "import pytest\n" + PLAIN,
        "kit.py": FIXTURE,
        "test_app.py": "from kit import pull as made\ndef test_no(pull): pass\n"
        "def test_it(made): pass\n",
    },
    "all fixtures of a file": {
        "kit.py": AUTO,
        "test_app.py": "from kit import *\ndef test_it(): pass\n",
    },
    "a class of another file replaces a method": {
        "kit.py": BASE,
        "test_app.py": "import kit\nclass TestA(kit.Base):\n    def make(self): pass\n"
        "    def test_no(self): self.make()\nclass TestB(kit.Base):\n"
        "    def test_it(self): self.make()\n",
    },
    "a module sets its import again": {
        "kit.py": "from helpers import pull\npull = print\n",
        "helpers.py": PULL,
        "test_app.py": "from kit import pull\ndef test_no():\n    pull()\n",
    },
    "a star does not bring a private name": {
        "helpers.py": PULL.replace("pull", "_pull"),
        "test_app.py": "def _pull(): pass\nfrom helpers import *\ndef test_no():\n    _pull()\n",
    },
    "a star brings only what the file names": {
        "helpers.py": "__all__ = ['push']\ndef push(): pass\n" + PULL,
        "test_app.py": "def pull(): pass\nfrom helpers import *\ndef test_no():\n    pull()\n",
    },
}

CAN_BE = {
    "after for": "def test_it():\n    from helpers import pull\n    for pull in [print]: pass\n"
    "    pull()\n",
    "a call gives the first setup": "from helpers import pull\ndef same(it): return it\n"
    "def push(): pass\nsetUpModule = same(push)\ndef setup_module(): pull()\n"
    "def test_it(): pass\n",
    "one branch": "import os\ndef test_it():\n    from helpers import pull\n"
    "    if os.sep: pull = print\n    pull()\n",
    "never true": "from helpers import pull\ndef test_it():\n    if False: pull()\n",
    "nonlocal, but set again after it": "def test_it():\n    pull = None\n    def load():\n"
    "        nonlocal pull\n        from helpers import pull\n    def drop():\n"
    "        nonlocal pull\n        pull = print\n    load()\n    drop()\n    pull()\n",
    "a decorator drops it": "from helpers import pull\ndef test_it():\n"
    "    def drop(_): return print\n    @drop\n    def go(): pull()\n    go()\n",
}
"""The code can use the fake, but when it runs, it does not. The test stays in the list, because
leaving out a right test is worse: nobody could then replay it. The replay counts what was used."""

NOT_FOLLOWED = {
    "a module is an argument": (
        "import helpers\ndef go(kit): kit.pull()\ndef test_it():\n    go(helpers)\n",
        "the module helpers, which tests/test_app.py hands on as a value in test_it",
    ),
    "a module in a list": (
        "import helpers\ndef test_it():\n    for kit in [helpers]: kit.pull()\n",
        "the module helpers, which tests/test_app.py hands on as a value in test_it",
    ),
    "a module kept in self": (
        family(
            "import helpers\n",
            "class TestA:\n    def setup_method(self): self.kit = helpers\n"
            "    def test_it(self): self.kit.pull()\n",
        ),
        "the module helpers, which tests/test_app.py hands on as a value in TestA.setup_method",
    ),
    "getattr": (
        "import other, helpers\ndef test_it():\n    getattr(helpers, 'pu' + 'll')()\n",
        "getattr() in line 3 of tests/test_app.py",
    ),
    "a module by its name": (
        "import importlib\ndef test_it():\n    importlib.import_module('helpers').pull()\n",
        "import_module() in line 3 of tests/test_app.py",
    ),
    "a base that can be two classes": (
        "import os\nfrom helpers import Base\nif not os.sep:\n    from other import Base\n"
        "class TestA(Base):\n" + CALLS.format("it"),
        "Base, a base of TestA, can be several classes",
    ),
    "below a base that can be two classes": (
        "import os\nfrom helpers import Base\nif not os.sep:\n    from other import Base\n"
        "class Middle(Base): pass\nclass TestA(Middle):\n" + CALLS.format("it"),
        "Base, a base of Middle, can be several classes",
    ),
    "a class that is defined twice": (
        "import os, other\nfrom helpers import Base\nif os.sep:\n    class Mid(Base): pass\n"
        "else:\n    class Mid(other.Base): pass\nclass TestA(Mid):\n" + CALLS.format("it"),
        "Mid in tests/test_app.py is defined more than once",
    ),
}
"""These tests use the fake, but the tool does not find the way. It refuses them, says what it
cannot follow, and never says that there is no way."""

CASES = {
    **{
        name: {"helpers.py": PULL + BASE, "other.py": OTHER, "test_app.py": text}
        for name, (text, _) in NOT_FOLLOWED.items()
    },
    **{
        name: {"helpers.py": PULL, "other.py": OTHER, "empty.py": "", "test_app.py": text}
        for name, text in (HELPED | CAN_BE).items()
    },
    **{name: {"other.py": OTHER, "test_app.py": text} for name, text in INSIDE.items()},
    **SEVERAL,
}


def really_used(place):
    """Run the tests of one case and say which of them called the fake."""
    folder, files = place
    for name, text in files.items():
        file = folder / "tests" / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
    (folder / "plugin").mkdir()
    (folder / "plugin" / "recorder.py").write_text(RECORDER)
    used = folder / "used.txt"
    used.touch()
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "recorder", "-p", "no:cacheprovider"],
        cwd=folder,
        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(folder / "plugin"), "USED": str(used)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout
    return set(used.read_text().split("\n")) - {""}


@pytest.fixture(scope="module")
def used(tmp_path_factory):
    places = [(tmp_path_factory.mktemp("case"), files) for files in CASES.values()]
    with ThreadPoolExecutor(4) as pool:
        return dict(zip(CASES, pool.map(really_used, places), strict=True))


@pytest.mark.parametrize("name", CASES)
def test_the_linked_tests_are_the_ones_that_use_the_fake(used, name):
    files = {f"tests/{file}": text for file, text in CASES[name].items()}
    path, line = next(
        (file, number)
        for file, text in files.items()
        for number, part in enumerate(text.split("\n"), 1)
        if "merge_commit_sha" in part
    )
    project = Project([SourceFile(file, True, text) for file, text in files.items()], [])
    found = set(find_tests(project, path, line))
    if name in NOT_FOLLOWED:
        (test,) = used[name]
        assert found == set()
        assert NOT_FOLLOWED[name][1] in doubts(project, test)
    elif name in CAN_BE:
        assert (found, used[name]) == ({"tests/test_app.py::test_it"}, set())
    else:
        assert found == used[name]


def test_classes_are_searched_in_the_same_order_as_in_python():
    """3,000 made-up families of up to 7 classes. Python itself refuses some of them."""
    chance, refused = random.Random(61), 0
    for _ in range(3000):
        made: dict[str, type] = {}
        for name in "ABCDEFG"[: chance.randint(2, 7)]:
            bases = chance.sample(sorted(made), chance.randint(0, min(3, len(made))))
            known = [[one.__name__ for one in made[base].__mro__[:-1]] for base in bases]
            order = in_order([[name], *known, bases])
            try:
                made[name] = type(name, tuple(made[base] for base in bases), {})
            except TypeError:
                refused += 1
                assert order is None
            else:
                assert order == [one.__name__ for one in made[name].__mro__[:-1]]
    assert refused > 100


def test_an_impossible_order_is_a_reason():
    """Python cannot load such a file, so no test runs."""
    text = f"class A:\n{MADE}class B(A): pass\nclass TestA(A, B):\n{CALLS.format('it')}"
    project = Project([SourceFile("tests/test_app.py", True, text)], [])
    assert find_tests(project, "tests/test_app.py", 2) == []
    assert doubts(project, "tests/test_app.py::TestA::test_it") == [
        "the base classes of TestA have no possible order"
    ]


GROW = "import helpers as x\ndef grow():\n    global x\n    {}\n" + "def test_it():\n    x.pull()\n"
FAR = "import helpers\ndef test_it():\n    x = helpers\n"
NEVER_DONE = {
    "a longer path each time": (GROW.format("x = x.next"), "the global names x"),
    "two ways each time": (GROW.format("x = x.a if y else x.b"), "the global names x"),
    "two names that feed each other": (
        GROW.replace("as x\n", "as x\ny = x\n").format("global y; x = y.a; y = x.b"),
        "the global names x, y",
    ),
    "an inner function that calls itself": (
        (
            f"{FAR}    def grow():\n        nonlocal x\n        x = x.next\n        grow()\n"
            "    grow()\n    x.pull()\n"
        ),
        "how often grow in line 4 runs",
    ),
    "two inner functions that call each other": (
        (
            f"{FAR}    def one():\n        nonlocal x\n        x = x.a\n        two()\n"
            "    def two():\n        nonlocal x\n        x = x.b\n        one()\n"
            "    one()\n    x.pull()\n"
        ),
        "all the possible values of x",
    ),
    "eight inner functions that call each other": (
        FAR
        + "".join(
            f"    def f{i}():\n        nonlocal x\n        x = x.a{i}\n"
            + "".join(f"        f{other}()\n" for other in range(8))
            for i in range(8)
        )
        + "    f0()\n    x.pull()\n",
        "how often f0 in line 4 runs",
    ),
    "forty choices in a row": (
        FAR + "".join(f"    x = x.a{i} if y else x.b{i}\n" for i in range(40)) + "    x.pull()\n",
        "all the possible values of x",
    ),
    "twelve loops in each other": (
        FAR
        + "".join(f"{'    ' * i}for _ in y:\n{'    ' * i}    x = x.a{i}\n" for i in range(1, 13))
        + "    x.pull()\n",
        "all the possible values of x",
    ),
}


@pytest.mark.parametrize("name", NEVER_DONE)
def test_reading_names_always_comes_to_an_end(name):
    """Each round finds one more thing that a name can stand for. The tool once went on for ever, or
    until Python gave up. Now it stops and says what it did not follow."""
    text, said = NEVER_DONE[name]
    code = (
        "import sys; from auditor.audit.suggest import doubts\n"
        "from auditor.discover.detector import Project, SourceFile\n"
        f"files = [SourceFile('tests/helpers.py', True, {PULL!r}),"
        " SourceFile('tests/test_app.py', True, sys.argv[1])]\n"
        "print(*doubts(Project(files, []), 'tests/test_app.py::test_it'), sep='\\n')"
    )
    done = subprocess.run(
        [sys.executable, "-c", code, text], capture_output=True, text=True, timeout=20, check=True
    )
    assert said in done.stdout


def linked(text):
    files = [
        SourceFile("tests/helpers.py", True, PULL),
        SourceFile("tests/test_app.py", True, text),
    ]
    project = Project(files, [])
    return find_tests(project, "tests/helpers.py", 2), doubts(project, "tests/test_app.py::test_it")


CHAIN = "".join(f"def f{i}():\n    global x{i}\n    x{i} = x{i + 1}\n" for i in range(40))
FOLLOWED = {
    "a value goes through forty names of the file": f"import helpers\n{CHAIN}"
    "def last():\n    global x40\n    x40 = helpers\ndef test_it():\n    x0.pull()\n",
    "forty functions set one name": "import helpers as x, other\n"
    + "".join(f"def f{i}():\n    global x\n    x = other.a{i}\n" for i in range(40))
    + "def test_it():\n    x.pull()\n",
    "eight inner functions in a row": "import helpers\ndef test_it():\n    x = None\n"
    "    def f8():\n        nonlocal x\n        x = helpers\n"
    + "".join(f"    def f{i}(): f{i + 1}()\n" for i in range(7, -1, -1))
    + "    f0()\n    x.pull()\n",
    "a sum of two thousand parts": "import helpers\nROWS = " + " + ".join(["[1]"] * 2000) + "\n"
    "def test_it():\n    helpers.pull(ROWS)\n",
}


@pytest.mark.parametrize("name", FOLLOWED)
def test_the_limits_leave_ordinary_code_alone(name):
    assert linked(FOLLOWED[name]) == (["tests/test_app.py::test_it"], [])


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("from b import Base as Y\nBase = Y\n", "from a import Base\n"),
        ("from b import *\nBase = Base\n", "from a import *\nBase = Base\n"),
        ("from b import Base\nclass Base(Base): pass\n", "from a import Base\n"),
    ],
    ids=["a second name", "a star", "a class"],
)
def test_two_files_that_give_each_other_a_name_come_to_an_end(one, other):
    app = "from a import Base\nclass TestA(Base):\n    def test_it(self): self.pull({'x': 1})\n"
    files = {"tests/a.py": one, "tests/b.py": other, "tests/test_app.py": app}
    project = Project([SourceFile(path, True, text) for path, text in files.items()], [])
    test = "tests/test_app.py::TestA::test_it"
    assert find_tests(project, "tests/test_app.py", 3) == [test]
    assert doubts(project, test) == []


def test_code_that_is_nested_too_deeply_is_named():
    """One such file must not stop the audit of all the others."""
    text = "import helpers\nx = y" + ".a()" * 3000 + "\ndef test_it():\n    helpers.pull()\n"
    assert linked(text) == ([], ["the code of tests/test_app.py, nested too deeply"])


DEEP = "x = y" + ".a()" * 3000 + "\n"
WITH_DEEP = {
    "a helper": ({"conftest": DEEP}, "import helpers\ndef test_it(): helpers.pull()\n", True),
    "its own fixture": (
        {"conftest": DEEP},
        (
            "import helpers, pytest\n@pytest.fixture\ndef made(): return helpers.pull()\n"
            "def test_it(made): pass\n"
        ),
        True,
    ),
    "a method and a setup": (
        {"conftest": DEEP},
        (
            "import helpers\nclass TestA:\n    def setup_method(self): self.make()\n"
            "    def make(self): helpers.pull()\n    def test_it(self): pass\n"
        ),
        True,
    ),
    "another name from there": (
        {"deep": DEEP},
        "import helpers\nfrom deep import make\ndef test_it():\n    make()\n    helpers.pull()\n",
        True,
    ),
    "a base class from there": (
        {"deep": DEEP},
        (
            "import helpers\nfrom deep import Base\nclass TestA(Base):\n"
            "    def test_it(self): helpers.pull()\n"
        ),
        True,
    ),
    "a star before the import": (
        {"deep": DEEP},
        "from deep import *\nfrom helpers import pull\ndef test_it(): pull()\n",
        True,
    ),
    "a star after the import": (
        {"deep": DEEP},
        "from helpers import pull\nfrom deep import *\ndef test_it(): pull()\n",
        False,
    ),
    "a star that passes it on": (
        {"deep": DEEP, "middle": "from deep import *\nfrom helpers import pull\n"},
        "from middle import pull\ndef test_it(): pull()\n",
        True,
    ),
    "a file beside it in a folder": (
        {"kit/__init__": DEEP, "kit/more": "from helpers import pull\n"},
        "from kit import more\ndef test_it(): more.pull()\n",
        True,
    ),
    "a setup from there": (
        {"deep": DEEP},
        (
            "import helpers\nfrom deep import setUpModule\ndef setup_module(): helpers.pull()\n"
            "def test_it(): pass\n"
        ),
        False,
    ),
}


@pytest.mark.parametrize("name", WITH_DEEP)
def test_a_file_that_cannot_be_read_does_not_stop_the_others(name):
    """The tool once ended with a KeyError, as soon as it looked for any name in such a file."""
    more, text, found = WITH_DEEP[name]
    files = {"helpers": PULL, "test_app": text, **more}
    project = Project([SourceFile(f"tests/{f}.py", True, t) for f, t in files.items()], [])
    linked = find_tests(project, "tests/helpers.py", 2)
    test = "tests/test_app.py::TestA::test_it" if "TestA" in text else "tests/test_app.py::test_it"
    assert linked == ([test] if found else [])
    deep = next(f for f, t in files.items() if t == DEEP)
    assert doubts(project, test) == [f"the code of tests/{deep}.py, nested too deeply"]
    assert find_tests(project, f"tests/{deep}.py", 1) == []


@pytest.mark.parametrize(
    ("deep", "good", "found"),
    [
        ("tests/conftest.py", "tests/sub/conftest.py", True),
        ("tests/sub/conftest.py", "tests/conftest.py", False),
    ],
    ids=["the nearer file is good", "the nearer file cannot be read"],
)
def test_a_fixture_is_not_taken_from_behind_a_file_that_cannot_be_read(deep, good, found):
    """pytest takes the nearest fixture, and nobody knows if that file has one."""
    files = {deep: DEEP, good: FIXTURE, "tests/sub/test_app.py": "def test_it(pull): pass\n"}
    project = Project([SourceFile(file, True, text) for file, text in files.items()], [])
    test = "tests/sub/test_app.py::test_it"
    assert find_tests(project, good, 4) == ([test] if found else [])
    assert doubts(project, test) == [f"the code of {deep}, nested too deeply"]


def ways(number, before, each):
    """Code with this many ways to set the name x. The first one leads to the fake."""
    names = ["pull", *(f"a{i}" for i in range(1, number))]
    return before + "".join(each.format(i, f"helpers.{name}") for i, name in enumerate(names))


MANY_WAYS = {
    "match": lambda number: ways(number, "match y:\n", "    case {}:\n        x = {}\n"),
    "if": lambda number: ways(number, "", "if y == {}:\n    x = {}\n"),
    "except": lambda number: ways(number, "try:\n    y()\n", "except E{}:\n    x = {}\n"),
    "for": lambda number: ways(number, "", "for _ in y:\n    x = {1}\n"),
    # Each statement of a try can be the last one before an error.
    "try": lambda number: ways(number, "try:\n", "    x = {1}\n") + "    z()\nexcept E: pass\n",
    # This adds to what x can be.
    "a part of it": lambda number: ways(number, "x = y\n", "x.part = {1}\n"),
}


PLACES = {
    "in a function": ("def test_it():\n{}    x.pull()\n", "    ", "all the possible values of x"),
    "in a file": ("{}def test_it():\n    x()\n", "", "the global names x"),
    "in a class": (
        "class TestA:\n{}    def test_it(self): self.x()\n",
        "    ",
        "the global names TestA.x",
    ),
}


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("kind", MANY_WAYS)
def test_a_name_stands_for_at_most_64_things_after_every_kind_of_choice(kind, place):
    """Only a single assignment was limited, and not the place where the ways meet again. Up to the
    limit, nothing changes."""
    frame, indent, said = PLACES[place]
    test = "tests/test_app.py::" + ("TestA::" if "TestA" in frame else "") + "test_it"

    def read(number):
        block = "".join(f"{indent}{line}\n" for line in MANY_WAYS[kind](number).splitlines())
        if place == "in a function":  # There, helpers.pull itself would already be a link.
            block = block.replace("helpers.pull", "helpers")
        text = "import helpers\n" + frame.format(block)
        files = {"tests/helpers.py": PULL, "tests/test_app.py": text}
        project = Project([SourceFile(file, True, part) for file, part in files.items()], [])
        names = read_units("tests/test_app.py", text).names.values()
        assert max(len(what) for state in names for what in state.values()) <= MAX_BINDINGS
        return find_tests(project, "tests/helpers.py", 2), doubts(project, test)

    found, why = read(MAX_BINDINGS - 2)
    assert found == [test]
    assert not any("possible values" in reason for reason in why)
    found, why = read(MAX_BINDINGS + 1)
    assert found == []
    assert any(said in reason for reason in why)


@pytest.mark.parametrize("number", [40, 400])
def test_a_long_row_of_names_comes_to_an_end(number):
    """Python gave up on 400 names in a row, and the audit stopped with it."""
    row = "".join(f"x{i + 1} = x{i}\n" for i in range(number))
    text = f"import helpers\nx0 = helpers\n{row}def test_it():\n    x{number}.pull()\n"
    test, said = "tests/test_app.py::test_it", "that goes through more than 50 others"
    found, why = linked(text)
    assert found == ([test] if number == 40 else [])
    assert why == ([] if number == 40 else [f"a name in tests/test_app.py {said}"])


def test_name_analysis_finishes_when_global_propagation_keeps_growing(monkeypatch):
    """Model a global binding that gains an alternative on every analysis pass."""
    original = Reader.read_functions
    passes = 0

    def keeps_growing(self, later):
        nonlocal passes
        passes += 1
        assert passes <= 24, "global name analysis did not stop"
        original(self, later)
        binding = Ref(0, "helpers", (str(passes),))
        self.add_to(self.scope, "choice", frozenset({binding}))

    monkeypatch.setattr(Reader, "read_functions", keeps_growing)
    source = SourceFile("tests/test_budget.py", True, "def test_it(): pass\n")
    assert any(
        "global names choice" in reason
        for reason in doubts(Project([source], []), "tests/test_budget.py::test_it")
    )
