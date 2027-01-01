"""List the tests that may use a fake answer. Reads test files and never runs them.

A fake answer often sits in a shared helper, so the candidate cannot name the test. This follows
names from the helper to the tests that use it: imports to the file they come from, fixtures and
setups to the tests that pytest runs them for, and methods through base classes. The list may still
hold tests that do not use the fake, because a branch may never run, and it can miss tests that
reach it in a way the names do not show. A person picks one, and the replay counts whether the fake
was really used.
"""

import ast
import unittest.async_case
import warnings
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from functools import cache, lru_cache
from pathlib import PurePosixPath

from auditor.audit.imports import Modules, Ref
from auditor.audit.names import (
    PLAIN,
    UNSET,
    Binding,
    Covered,
    Local,
    Reader,
    TestFile,
    Unit,
    Unset,
    Value,
    starred,
    with_rest,
)
from auditor.discover.detector import Project

MAX_TESTS = 40
MAX_CHAIN = 50
"""How many names in a row may stand for each other, as after "b = a" and "c = b"."""
FOR_UNITTEST = ("setUp", "setUpClass", "asyncSetUp")
FOR_CLASS = ("setup_method", "setup_class")
FOR_MODULE = ("setUpModule", "setup_module")
"""Functions that run before the tests of their class or file, without being named by them. For a
module, pytest runs only the first one that is there."""

NAMED, METHOD, LOWER_METHOD, SUPER, LOWER_SUPER, FIXTURE, LOWER_FIXTURE = (
    *("named", "method", "lower method", "super", "lower super"),
    *("fixture", "lower fixture"),
)
"""How one unit uses another. A lower one replaces what the user would get by itself: a base class
calls self.make(), and a class that extends it has its own make. So it counts for some tests only."""
KINDS = ((FIXTURE, LOWER_FIXTURE), (METHOD, LOWER_METHOD, SUPER, LOWER_SUPER))

Place = tuple[str, str]
"""A file, and a class in it. A class from outside the project has no file."""


def outside_class(place: Place) -> type | None:
    """A class of unittest, the only classes from outside that we know. Loads no project code."""
    found: object = unittest
    first, *names = place[1].split(".")
    for name in names if first == "unittest" else [""]:
        found = getattr(found, name, None)
    return found if isinstance(found, type) else None


def outside_place(cls: type) -> Place:
    """Use the same name for a unittest class and its re-exports."""
    return "", f"{cls.__module__}.{cls.__qualname__}"


def in_order(bases: list[list[Place]]) -> list[Place] | None:
    """The order in which Python looks through base classes (its "C3" rule): each class stands
    before its own bases, and they keep their order. None if that is impossible.

    bases holds the order of each base class, and then the list of the bases."""
    found, left = [], [list(one) for one in bases if one]
    while left:
        heads = (one[0] for one in left)
        following = next((h for h in heads if not any(h in one[1:] for one in left)), None)
        if following is None:
            return None
        found.append(following)
        left = [rest for one in left if (rest := one[one[0] == following :])]
    return found


@cache
def read_units(path: str, text: str) -> TestFile:
    """Read once, because every candidate of a project asks for the same files."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(text)
        return Reader(path, tree).file
    except RecursionError:
        return TestFile(too_deep=True)


class Links:
    """Which unit of a project uses which other one."""

    def __init__(self, files: dict[str, TestFile], paths: Iterable[str]) -> None:
        self.files = files
        self.modules = Modules(paths)
        self.units = [unit for file in files.values() for unit in file.units]
        self.index = defaultdict(list)
        self.classes: dict[Place, list[Unit]] = defaultdict(list)
        """Every class with its parts."""
        for unit in self.units:
            self.index[unit.path, unit.owner, unit.name, unit.first].append(unit)
            self.classes[unit.path, unit.owner].append(unit)
        self.found: dict[tuple[str, Binding], tuple[Unit, ...] | None] = {}
        self.chain = 0
        """How many names in a row are being followed now."""
        self.cut: set[str] = set()
        """The files with a name that goes through more than MAX_CHAIN others."""
        self.known_kinds: dict[tuple[str, Binding], frozenset[str]] = {}
        self.orders: dict[Place, list[Place]] = {}
        self.no_order: dict[Place, str] = {}
        """Classes for which we cannot tell where Python looks for a method, and why."""
        self.known_levels: dict[Place, list[dict[str, set[Unit]]]] = {}
        self.known_runs: dict[Unit, set[Unit]] = {}
        self.users: dict[Unit, dict[Unit, str]] = defaultdict(dict)
        """For each unit, who uses it and how."""
        for unit in self.units:
            for source, how in self.uses(unit):
                if not source.is_test:
                    self.users[source].setdefault(unit, how)

    # What a name stands for.

    def find(self, path: str, binding: Binding) -> tuple[Unit, ...] | None:
        """The units that a name of this file stands for. None if nobody knows the name."""
        key = path, binding
        if key not in self.found:
            self.found[key] = None  # Two files can import each other.
            self.found[key] = self.next_in_chain(self.look_up, path, binding, ())
        return self.found[key]

    def next_in_chain[T](
        self, follow: Callable[[str, Binding], T], path: str, binding: Binding, otherwise: T
    ) -> T:
        """Follow one more name. Python gives up on a very long chain, so we stop before it."""
        if self.chain >= MAX_CHAIN:
            self.cut.add(path)
            return otherwise
        self.chain += 1
        try:
            return follow(path, binding)
        finally:
            self.chain -= 1

    def look_up(self, path: str, binding: Binding) -> tuple[Unit, ...] | None:
        if isinstance(binding, Local):
            units = self.index[path, binding.owner, binding.name, binding.line]
            # After "kit = helpers", kit.pull is helpers.pull.
            alias = [
                with_rest(one, binding.rest) for unit in units if binding.rest for one in unit.alias
            ]
            named = tuple(self.part(unit, binding.rest) for unit in units)
            return tuple(dict.fromkeys((*named, *self.all_of(path, alias))))
        if isinstance(binding, Covered):
            found = self.from_module(path, binding.star, by_star=True)
            return self.all_of(path, binding.under) if found is None else found
        if isinstance(binding, Ref):
            return self.from_module(path, binding)
        return ()

    def all_of(self, path: str, bindings: Iterable[Binding]) -> tuple[Unit, ...]:
        return tuple(dict.fromkeys(u for one in bindings for u in self.find(path, one) or ()))

    def part(self, unit: Unit, rest: tuple[str, ...]) -> Unit:
        """Outer.Inner is the inner class. For any other part of a class, the class stands."""
        for name in rest if unit.is_class else ():
            inner = self.all_of(unit.path, self.files[unit.path].names[unit.label].get(name, PLAIN))
            if not (inner and inner[0].is_class):
                break
            unit = inner[0]
        return unit

    def top(self, path: str, name: str) -> frozenset[Binding]:
        """What a name stands for at the top level of a file."""
        file = self.files[path]
        found = file.names[""].get(name, frozenset({UNSET}))
        return found | starred(file.stars, name) if UNSET in found else found

    def from_module(self, path: str, ref: Ref, by_star: bool = False) -> tuple[Unit, ...] | None:
        found = self.named_in(path, ref, by_star)
        if found is None:
            return None
        return tuple(unit for file, one in found for unit in self.find(file, one) or ())

    def named_in(self, path: str, ref: Ref, by_star: bool) -> list[tuple[str, Binding]] | None:
        """What a name of another module stands for there, each with its file. None if we know no
        such module or name."""
        found = [
            those
            for place in self.modules.places(path, ref)
            if (those := self.inside(place, ref.names, by_star)) is not None
        ]
        return [one for those in found for one in those] if found else None

    def inside(
        self, place: str, wanted: tuple[str, ...], by_star: bool = False
    ) -> list[tuple[str, Binding]] | None:
        """What a module calls by this name. A name of a folder can also be a file in it."""
        if not wanted:
            return []
        name, *rest = wanted
        path = self.modules.file(place)
        if path in self.files:
            exports = self.files[path].exports
            if by_star and (name.startswith("_") if exports is None else name not in exports):
                return None
            bindings = self.top(path, name)
            found = [with_rest(one, tuple(rest)) for one in bindings - {UNSET}]
            if self.all_of(path, found) or bindings - starred(self.files[path].stars, name) - {
                UNSET
            }:
                return [(path, one) for one in found]
            if self.files[path].too_deep and (
                by_star or not self.modules.exists(f"{place}/{name}")
            ):
                return []  # It may define this name. Then nothing else that has it counts.
        if not by_star and self.modules.exists(f"{place}/{name}"):
            return self.inside(f"{place}/{name}", tuple(rest))
        return None

    def is_module(self, path: str, ref: Ref) -> bool:
        return any(
            self.modules.exists("/".join([place, *ref.names]))
            for place in self.modules.places(path, ref)
        )

    def stands(self, unit: Unit) -> bool:
        """Whether a test is still there when its file is loaded. A second one with the same name
        replaces the first."""
        waiting = list(self.files[unit.path].names.get(unit.owner, {}).get(unit.name, ()))
        while waiting:
            binding = waiting.pop()
            if isinstance(binding, Covered):
                waiting += binding.under
            elif binding == Local(unit.owner, unit.name, unit.first):
                return True
        return False

    # Classes.

    def order(self, place: Place) -> list[Place]:
        """A class and the ones that it extends, in the order in which Python looks for a method.

        If we cannot tell that order, only the class itself is given. Another order could lead to
        a method that Python never runs, so the test is refused with the reason."""
        if place not in self.orders:
            self.orders[place] = [place]  # A class cannot extend itself, but broken code may.
            path, label = place
            if not path:
                if cls := outside_class(place):
                    self.orders[place] = [outside_place(base) for base in cls.__mro__[:-1]]
                return self.orders[place]
            owner, _, name = label.rpartition(".")
            made = [u for u in self.classes[path, owner] if u.name == name and u.is_class]
            if len(made) > 1 and len({unit.bases for unit in made}) > 1:
                self.no_order[place] = f"{label} in {path} is defined more than once"
            elif made:
                self.orders[place] = self.with_bases(place, made[0])
        return self.orders[place]

    def with_bases(self, place: Place, unit: Unit) -> list[Place]:
        bases: list[Place] = []
        for text, bindings in unit.bases:
            can_be = {one for binding in bindings for one in self.class_of(unit.path, binding)}
            if len(can_be) > 1:
                self.no_order[place] = f"{text}, a base of {unit.label}, can be several classes"
                return [place]
            if can_be or text != "object":
                base = can_be.pop() if can_be else ("", text)
                cls = outside_class(base) if not base[0] else None
                bases.append(outside_place(cls) if cls else base)
        orders = [self.order(base) for base in bases]
        if unclear := next((base for base in bases if base in self.no_order), None):
            self.no_order[place] = self.no_order[unclear]
            return [place]
        if (found := in_order([[place], *orders, bases])) is None:
            self.no_order[place] = f"the base classes of {unit.label} have no possible order"
            return [place]
        return found

    def class_of(
        self, path: str, binding: Binding, seen: frozenset[tuple[str, Binding]] = frozenset()
    ) -> list[Place]:
        """The class that a name stands for. One from outside the project has no file."""
        if isinstance(binding, Unset) or (path, binding) in seen:
            return []  # Two files can give each other the same name.
        seen |= {(path, binding)}
        found = self.find(path, binding)
        if not found and isinstance(binding, Covered) and binding.under:
            return [place for one in binding.under for place in self.class_of(path, one, seen)]
        if not found:
            ref = binding.star if isinstance(binding, Covered) else binding
            if isinstance(ref, Ref):
                return [("", ".".join(["." * ref.level + ref.module, *ref.names]))]
            return []
        places = []
        for unit in found:
            if unit.is_class:
                places.append((unit.path, unit.label))
            elif unit.alias:
                places += [
                    place for one in unit.alias for place in self.class_of(unit.path, one, seen)
                ]
            else:
                places.append(("", unit.label))  # Made by a call, so nobody can look inside.
        return places

    def member(self, places: list[Place], name: str) -> tuple[Unit, ...]:
        """The method that self.name means: the one of the first class that has it."""
        found: list[Unit] = []
        for path, label in places:
            if not path:
                cls = outside_class((path, label))
                if cls is not None and name in vars(cls):
                    break
                continue  # Nobody knows its methods. The replay counts what was really used.
            bindings = self.files[path].names.get(label, {}).get(name)
            if bindings is not None:
                found += self.all_of(path, bindings)
                if UNSET not in bindings:
                    break
        return tuple(dict.fromkeys(found))

    def setups(self, test: Unit) -> Iterator[tuple[Unit, str]]:
        """What runs before a test without being named."""
        if test.owner:
            places = self.order((test.path, test.owner))
            outside = [place for place in places if not place[0]]
            for name in (*FOR_UNITTEST, *FOR_CLASS):
                # Only unittest runs these. A class from outside that we do not know may be one.
                if name in FOR_UNITTEST and not any(
                    known is None or hasattr(known, name) for known in map(outside_class, outside)
                ):
                    continue
                for unit in self.member(places, name):
                    if name in FOR_UNITTEST or self.is_setup(unit) is not False:
                        yield unit, METHOD
        else:
            for unit in self.all_of(test.path, self.top(test.path, "setup_function")):
                if self.is_setup(unit) is not False:
                    yield unit, NAMED
        for name in FOR_MODULE:
            bindings = self.top(test.path, name) - {UNSET}
            units = self.all_of(test.path, bindings)
            kinds = [self.is_setup(unit) for unit in units]
            yield from (
                (unit, NAMED) for unit, kind in zip(units, kinds, strict=True) if kind is not False
            )
            # An imported one that we cannot see is there too, but not what "import *" may bring.
            hidden = not units and any(isinstance(one, Ref) for one in bindings)
            surely = hidden or (kinds and all(kinds))
            if surely and UNSET not in self.top(test.path, name):
                break

    def is_setup(self, unit: Unit) -> bool | None:
        """Whether pytest runs what stands under the name of a setup. It skips None and a fixture,
        also behind a second name. None means that it can be both."""
        kinds = self.kinds_of(unit)
        if kinds <= {"none", "fixture"}:
            return False
        return True if kinds == {"there"} else None

    def kinds_of(self, unit: Unit, rest: tuple[str, ...] = ()) -> frozenset[str]:
        """What a unit can be, or the part of it that rest names: none, a fixture, there (such as a
        function), or unknown."""
        if unit.value:
            return self.kinds_in(unit.path, unit.value, rest)
        if unit.is_class and rest:
            bindings = self.files[unit.path].names[unit.label].get(rest[0], frozenset({UNSET}))
            return self.kinds(unit.path, (with_rest(one, rest[1:]) for one in bindings))
        if rest:
            return frozenset({"unknown"})
        return frozenset({"fixture" if unit.is_fixture else "there"})

    def kinds_in(self, path: str, value: Value, rest: tuple[str, ...]) -> frozenset[str]:
        if value.kind == "name":
            found = self.kinds(path, (with_rest(one, rest) for one in value.names))
            return found or frozenset({"unknown"})
        if not value.parts:
            return frozenset({"unknown" if rest else value.kind})
        first, *others = (self.kinds_in(path, part, rest) for part in value.parts)
        for other in others:
            # "a or b" gives b only if a counts as false. Here, that is None. "a and b" gives a then.
            if value.kind == "either":
                first |= other
            elif value.kind == "or" and first & {"none", "unknown"}:
                first = first - {"none"} | other
            elif value.kind == "and" and first != {"none"}:
                first = first & {"none", "unknown"} | other
        return first

    def kinds(self, path: str, bindings: Iterable[Binding]) -> frozenset[str]:
        return frozenset().union(*(self.kinds_behind(path, one) for one in bindings))

    def kinds_behind(self, path: str, binding: Binding) -> frozenset[str]:
        key = path, binding
        if key not in self.known_kinds:
            self.known_kinds[key] = frozenset({"unknown"})  # Two files can import each other.
            unknown = self.known_kinds[key]
            self.known_kinds[key] = self.next_in_chain(self.look_behind, path, binding, unknown)
        return self.known_kinds[key]

    def look_behind(self, path: str, binding: Binding) -> frozenset[str]:
        if isinstance(binding, Local):
            units = self.index[path, binding.owner, binding.name, binding.line]
            return frozenset().union(*(self.kinds_of(unit, binding.rest) for unit in units))
        if isinstance(binding, Ref | Covered):
            by_star = isinstance(binding, Covered)
            found = self.named_in(path, binding.star if by_star else binding, by_star)
            if found is None and by_star and binding.under:
                return self.kinds(path, binding.under)
            if found is None:
                return frozenset({"there"})  # From outside the project, so somebody set it.
            behind = (self.kinds_behind(file, one) for file, one in found)
            return frozenset().union(*behind) or frozenset({"unknown"})
        return frozenset({"unknown"})

    # Fixtures.

    def names_in(self, path: str, seen: frozenset[str] = frozenset()) -> set[str]:
        """Every name at the top level of a file, with those from "import *"."""
        file = self.files[path]
        found = set(file.names[""])
        for star in file.stars:
            for place in self.modules.places(path, star):
                other = self.modules.file(place)
                if other in self.files and other not in seen:
                    found |= self.names_in(other, seen | {path})
        return found

    def levels(self, path: str, label: str) -> list[dict[str, set[Unit]]]:
        """The fixtures that code in this class or file can ask for, by name, nearest first: those
        of the class, of the classes around it, of the file and of each conftest.py above it."""
        if (path, label) in self.known_levels:
            return self.known_levels[path, label]

        def by_name(units: Iterable[tuple[str, tuple[Unit, ...]]]) -> dict[str, set[Unit]]:
            found = defaultdict(set)
            for name, these in units:
                for unit in these:
                    if unit.is_fixture:
                        found[unit.fixture or name].add(unit)
            return dict(found)

        if label:
            places = self.order((path, label))
            names = {
                name for file, one in places if file for name in self.files[file].names.get(one, {})
            }
            here = by_name((name, self.member(places, name)) for name in sorted(names))
            found = [here, *self.levels(path, label.rpartition(".")[0])]
        else:
            above = [str(folder / "conftest.py") for folder in PurePosixPath(path).parents]
            files = [path, *(file for file in above if file in self.files and file != path)]
            # A file that we cannot read may have the fixture, and then it hides those further up.
            deep = (number for number, file in enumerate(files) if self.files[file].too_deep)
            files = files[: next(deep, len(files))]
            found = [
                by_name(
                    (name, self.all_of(file, self.top(file, name)))
                    for name in sorted(self.names_in(file))
                )
                for file in files
            ]
        self.known_levels[path, label] = found
        return found

    def provided(self, unit: Unit, name: str, for_unit: Unit) -> set[Unit]:
        """The fixture that a unit gets when pytest runs it for for_unit. A fixture that asks for
        its own name gets the one that it replaces."""
        if name in for_unit.found.given and for_unit.is_test:
            return set()
        levels = self.levels(for_unit.path, for_unit.owner)
        if unit.is_fixture:
            own = [n for n, level in enumerate(levels) if unit in level.get(name, ())]
            if own:
                levels = levels[own[0] + 1 :]
        return next((level[name] for level in levels if name in level), set())

    def fixtures_of(self, test: Unit) -> set[Unit]:
        """The fixtures that a test names, and the automatic ones."""
        levels = self.levels(test.path, test.owner)
        names = {
            name
            for level in levels
            for name, units in level.items()
            if any(unit.autouse for unit in units)
        }
        return {unit for name in names | test.asks for unit in self.provided(test, name, test)}

    def runs(self, test: Unit) -> set[Unit]:
        """Every fixture that pytest runs for a test, also those that other fixtures ask for."""
        if test not in self.known_runs:
            found, waiting = set(), list(self.fixtures_of(test))
            while waiting:
                unit = waiting.pop()
                if unit not in found:
                    found.add(unit)
                    waiting += [one for n in unit.asks for one in self.provided(unit, n, test)]
            self.known_runs[test] = found
        return self.known_runs[test]

    # Links.

    def uses(self, unit: Unit) -> Iterator[tuple[Unit, str]]:
        """Everything that a unit uses."""
        for found in self.all_of(unit.path, unit.found.refs):
            yield found, NAMED
            if found.is_class:
                # Code reaches the methods of a class through the class.
                for (path, label), parts in list(self.classes.items()):
                    if path == found.path and f"{label}.".startswith(f"{found.label}."):
                        yield from ((part, NAMED) for part in parts)
        if unit.is_class:
            yield from ((part, NAMED) for part in self.classes[unit.path, unit.label])
        if unit.owner:
            yield from self.methods(unit)
        if unit.is_test:
            yield from ((fixture, FIXTURE) for fixture in self.fixtures_of(unit))
            yield from self.setups(unit)
        else:
            yield from self.asked(unit)

    def methods(self, unit: Unit) -> Iterator[tuple[Unit, str]]:
        """What self.name and super().name mean in a method."""
        places = self.order((unit.path, unit.owner))
        for name in sorted(unit.found.attributes):
            yield from ((found, METHOD) for found in self.member(places, name))
        for name in sorted(unit.found.above):
            yield from ((found, SUPER) for found in self.member(places[1:], name))
        here = unit.path, unit.owner
        for place in self.classes_below(here):
            below = self.order(place)
            for name in sorted(unit.found.attributes):
                yield from ((found, LOWER_METHOD) for found in self.member(below, name))
            # super() means the next class in the order of the object, not of the class around it.
            for name in sorted(unit.found.above):
                following = below[below.index(here) + 1 :]
                yield from ((found, LOWER_SUPER) for found in self.member(following, name))

    def classes_below(self, place: Place) -> list[Place]:
        """The classes that extend this one."""
        if not hasattr(self, "below"):
            self.below: dict[Place, list[Place]] = defaultdict(list)
            for unit in self.units:
                if unit.is_class:
                    for above in self.order((unit.path, unit.label))[1:]:
                        if (unit.path, unit.label) not in self.below[above]:
                            self.below[above].append((unit.path, unit.label))
        return self.below[place]

    def asked(self, unit: Unit) -> Iterator[tuple[Unit, str]]:
        """The fixtures that a fixture or a helper asks for."""
        for name in sorted(unit.asks):
            yield from ((found, FIXTURE) for found in self.provided(unit, name, unit))
            if unit.is_fixture:
                for other in self.units:
                    if other.is_fixture and name in (other.fixture, other.name):
                        yield other, LOWER_FIXTURE

    def holds(self, test: Unit, how: str, way: list[tuple[Unit, str]]) -> bool:
        """Whether a way to a test is right for this test. way goes from the test to the fake, and
        holds each unit with how it uses the next one.

        A base class or a shared fixture can lead to different code in different tests. So each
        step has to be the one that this test gets."""
        places = self.order((test.path, test.owner)) if test.owner else []
        for number, (unit, onward) in enumerate(way):
            if how in (FIXTURE, LOWER_FIXTURE) and unit not in self.runs(test):
                return False
            if how in (METHOD, LOWER_METHOD, SUPER, LOWER_SUPER):
                known = places
                if how in (SUPER, LOWER_SUPER):
                    user = way[number - 1][0] if number else test
                    here = user.path, user.owner
                    known = places[places.index(here) + 1 :] if here in places else []
                if unit not in self.member(known, unit.name):
                    return False
            if not any(how in kind and onward in kind for kind in KINDS):
                # From here on it does not depend on the test, so nothing lower can take part.
                rest = {later for _, later in way[number:]}
                return not rest & {LOWER_METHOD, LOWER_SUPER, LOWER_FIXTURE}
            how = onward
        return True


@lru_cache(maxsize=2)
def read_links(tests: tuple[tuple[str, str], ...], paths: tuple[str, ...]) -> Links:
    """Read once, because every candidate of a project asks for the same files."""
    return Links({path: read_units(path, text) for path, text in tests}, paths)


def links_of(project: Project) -> Links:
    python = [file for file in project.files if file.path.endswith(".py")]
    return read_links(
        tuple((file.path, file.text) for file in python if file.is_test),
        tuple(file.path for file in python),
    )


def reach(project: Project, path: str, line: int) -> dict[Unit, tuple[Unit | None, str]]:
    """Everything that uses the code at this line, what it was reached from, and how.

    The search goes one step at a time, so the way back to the line is a shortest one.
    """
    links = links_of(project)
    if path not in links.files:
        return {}
    units = links.files[path].units
    reached = {
        unit: (None, "")
        for unit in units
        if unit.start <= line <= unit.last and (links.stands(unit) or not unit.is_test)
    }
    waiting = list(reached)
    while waiting:
        source = waiting.pop(0)
        for unit, how in links.users[source].items():
            if unit in reached:
                continue
            if unit.is_test and not (
                links.stands(unit) and links.holds(unit, how, way_back(reached, source))
            ):
                continue
            reached[unit] = (source, how)
            waiting.append(unit)
    return reached


def way_back(
    reached: dict[Unit, tuple[Unit | None, str]], unit: Unit | None
) -> list[tuple[Unit, str]]:
    way = []
    while unit is not None:
        before, how = reached[unit]
        way.append((unit, how))
        unit = before
    return way


def tests_using(project: Project, path: str, line: int) -> list[str]:
    """Test ids that reach the code at this line of a test file, nearest file first."""
    tests = [unit for unit in reach(project, path, line) if unit.is_test]
    tests.sort(key=lambda unit: (unit.path != path, unit.path, unit.first))
    return list(dict.fromkeys(unit.test_id for unit in tests))[:MAX_TESTS]


def doubts(project: Project, test_id: str) -> list[str]:
    """What the tool cannot follow in the code that a test uses. It may hide a link."""
    links = links_of(project)
    waiting = [unit for unit in links.units if unit.is_test and unit.test_id == test_id]
    seen = set(waiting)
    found = [
        f"the code of {path}, nested too deeply" for path, f in links.files.items() if f.too_deep
    ]
    found += [
        f"a name in {path} that goes through more than {MAX_CHAIN} others"
        for path in sorted(links.cut)
    ]
    while waiting:
        unit = waiting.pop(0)
        found += [f"{what} of {unit.path}" for what in sorted(unit.found.unclear)]
        found += [
            f"the module {'.'.join([ref.module, *ref.names])}, which {unit.path} hands on as a "
            f"value in {unit.label}"
            for ref in unit.found.refs - unit.found.aliases
            if isinstance(ref, Ref) and links.is_module(unit.path, ref) and not unit.alias
        ]
        label = unit.label if unit.is_class else unit.owner
        links.order((unit.path, label))
        found.append(links.no_order.get((unit.path, label), ""))
        following = {one for one, _ in links.uses(unit)} - seen
        seen |= following
        waiting += sorted(following, key=lambda one: (one.path, one.first, one.name))
    return list(dict.fromkeys(filter(None, found)))


def trail(project: Project, path: str, line: int, test_id: str) -> list[Unit] | None:
    """The steps from a fake answer to one test, or None when no step connects them."""
    reached = reach(project, path, line)
    unit = next((unit for unit in reached if unit.test_id == test_id), None)
    return [step for step, _ in way_back(reached, unit)][::-1] or None
