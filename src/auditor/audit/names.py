"""Work out what each name in a test file stands for at the place where it is used.

The same name can mean different things: an import can be set again two lines later, a function can
have a variable of its own, and a file can define a function twice. So this goes through the code in
the order in which Python runs it, and remembers what each name stands for. After an if, a loop or a
try, a name stands for everything that it can be. Reads code and never runs it.
"""

import ast
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from functools import cache

from auditor.audit.imports import Ref

HIDDEN = frozenset(
    {"getattr", "import_module", "__import__", "exec", "eval", "globals", "locals", "vars"}
)
"""Calls that can use code without naming it."""
MAX_BINDINGS = 64
"""How many things a name may stand for. After "x = x.a if y else x.b", it is twice as many each time."""
MAX_CHANGES = 16
"""How often a function may add something to a name of the file. After "x = x.next", there is always
one more, so a name that still grows then is not followed any further."""
MAX_DEPTH = 12
"""How many inner functions may call each other. They can also call themselves without an end."""
MAX_ENTERED = 1_000
"""How often the inner functions of one test or helper are read in all."""
MAX_ROUNDS = 4
"""How deep loops may stand in each other to be read twice. The ones further in are read again with
every round of the outer ones anyway."""
BY_NAME = frozenset({"usefixtures", "getfixturevalue"})
"""Calls of pytest that name a fixture in a string."""


@dataclass(frozen=True)
class Local:
    """Something that the file itself defines, at its top level or in a class."""

    owner: str
    """The class that holds it, such as Outer.Inner, or nothing."""
    name: str
    line: int
    rest: tuple[str, ...] = ()
    """The attributes that follow it: Outer.Inner gives ("Inner",) after Outer."""


@dataclass(frozen=True)
class Covered:
    """A name that "import *" may have replaced. Only the other file can tell."""

    star: Ref
    under: frozenset["Binding"]


@dataclass(frozen=True)
class Inner:
    """A function or class inside a function. Its code counts where its name is used."""

    number: int


@dataclass(frozen=True)
class Unset:
    """The name may not be set at all. Python then looks further out, or in the next class."""


UNSET = Unset()
Binding = Ref | Local | Covered | Inner | Unset
State = dict[str, frozenset[Binding]]
"""What each name can stand for. A plain variable stands for nothing that we follow. After
"self.make = print", there is an entry for "self.make" too."""
PLAIN: frozenset[Binding] = frozenset()

FUNCTION = ast.FunctionDef | ast.AsyncFunctionDef
OWN_SCOPE = FUNCTION | ast.ClassDef | ast.Lambda
OWN_NAME = FUNCTION | ast.ClassDef | ast.ExceptHandler | ast.MatchAs | ast.MatchStar
"""Code that sets a name without an ast.Name."""
COMPREHENSION = ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp


@dataclass(frozen=True)
class Value:
    """What the code sets a name to, as far as it says so. See choice()."""

    kind: str
    """none: a written None. there: a lambda or another written value. name: another name. unknown:
    only running the code can tell, as after a call. or, and, either: one of the parts."""
    names: frozenset[Binding] = PLAIN
    parts: tuple["Value", ...] = ()


UNKNOWN = Value("unknown")


@dataclass
class Found:
    """What a piece of code uses."""

    refs: set[Binding] = field(default_factory=set)
    attributes: set[str] = field(default_factory=set)
    """Names after a dot, such as make in self.make(). Not those of an imported module."""
    above: set[str] = field(default_factory=set)
    """The same after super()."""
    fixtures: set[str] = field(default_factory=set)
    """Fixtures that it names in a string."""
    aliases: set[Binding] = field(default_factory=set)
    """What it only gives another name."""
    unclear: set[str] = field(default_factory=set)
    """What this module cannot follow, such as "getattr() in line 3"."""
    given: set[str] = field(default_factory=set)
    """Arguments that parametrize fills. A fixture of that name is then not used."""

    def add(self, other: "Found") -> None:
        for name in ("refs", "attributes", "above", "fixtures", "given", "aliases", "unclear"):
            getattr(self, name).update(getattr(other, name))


@dataclass(eq=False)
class Unit:
    """One function, method, class or assignment at the top level of a file or class."""

    path: str
    owner: str
    """The class that holds it, such as Outer.Inner, or nothing."""
    name: str
    first: int
    last: int
    start: int
    """Its first line with its decorators. They can hold a fake answer too."""
    found: Found
    is_class: bool = False
    is_fixture: bool = False
    fixture: str = ""
    """The name in @pytest.fixture(name="pull")."""
    autouse: bool = False
    asks: frozenset[str] = frozenset()
    """The fixtures that it asks pytest for."""
    bases: tuple[tuple[str, frozenset[Binding]], ...] = ()
    """For a class: each of its base classes, as it is written and what it stands for."""
    alias: frozenset[Binding] = PLAIN
    """For "kit = helpers": what the other name stands for."""
    value: Value | None = None
    """For an assignment: what the name is set to."""

    @property
    def is_test(self) -> bool:
        return self.name.startswith("test")

    @property
    def scope(self) -> str:
        return self.owner.rpartition(".")[2]

    @property
    def label(self) -> str:
        return ".".join(filter(None, [self.owner, self.name]))

    @property
    def test_id(self) -> str:
        return "::".join([self.path, *self.label.split(".")])


@dataclass
class TestFile:
    __test__ = False  # Not a pytest class.

    units: list[Unit] = field(default_factory=list)
    names: dict[str, State] = field(default_factory=lambda: {"": {}})
    """What the names of the file ("") and of each class stand for once the file is loaded."""
    stars: list[Ref] = field(default_factory=list)
    """The modules from which it imports everything."""
    exports: frozenset[str] | None = None
    """What "import *" takes from this file, if it says so in __all__."""
    too_deep: bool = False
    """Whether its code is nested so deeply that we cannot read it. Then it has no units and no
    names, but it may define any."""


@dataclass
class Scope:
    names: State = field(default_factory=dict)
    parent: "Scope | None" = None
    own: frozenset[str] = frozenset()
    """For a function: every name that it sets somewhere. Before that, it stands for nothing."""
    owner: str | None = None
    """For a file or class whose parts are units: the name of the class, or nothing."""
    is_class: bool = False
    inner: list[Inner] = field(default_factory=list)
    far: dict[str, bool] = field(default_factory=dict)
    """For a function: the names that it sets further out. True for "global"."""

    @property
    def is_function(self) -> bool:
        return self.owner is None and not self.is_class


def scope_nodes(nodes: Iterable[ast.AST]) -> Iterator[ast.AST]:
    """Every node of one scope. An inner function or class is given, but not entered."""
    for node in nodes:
        yield node
        if not isinstance(node, OWN_SCOPE | COMPREHENSION):
            yield from scope_nodes(ast.iter_child_nodes(node))


def set_names(body: Iterable[ast.AST]) -> frozenset[str]:
    """The names that belong to a function because it sets them."""
    found, outside = set(), set()
    for node in scope_nodes(body):
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            found.add(node.id)
        elif isinstance(node, OWN_NAME):
            found.add(node.name)
        elif isinstance(node, ast.MatchMapping):
            found.add(node.rest)
        elif isinstance(node, ast.Import | ast.ImportFrom):
            found.update(alias.asname or alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.Global | ast.Nonlocal):
            outside.update(node.names)
    return frozenset(found - outside - {None})


def merge(*states: State) -> State:
    """What the names stand for if any of these can be the case."""
    names = dict.fromkeys(name for state in states for name in state)
    for name in [name for name in names if "." in name]:
        if not all(name in state for state in states):
            del names[name]  # In one case it is still what the class or module says.
    absent = frozenset({UNSET})
    return {name: frozenset().union(*(s.get(name, absent) for s in states)) for name in names}


def starred(stars: list[Ref], name: str) -> frozenset[Binding]:
    """What a name stands for that only "import *" can explain. The last one wins."""
    found = PLAIN
    for star in stars:
        found = frozenset({Covered(Ref(star.level, star.module, (name,)), found)})
    return found


@cache
def with_rest(binding: Binding, rest: tuple[str, ...]) -> Binding:
    if isinstance(binding, Ref):
        return Ref(binding.level, binding.module, binding.names + rest)
    if isinstance(binding, Local):
        return Local(binding.owner, binding.name, binding.line, binding.rest + rest)
    if isinstance(binding, Covered):
        under = frozenset(with_rest(item, rest) for item in binding.under)
        return Covered(with_rest(binding.star, rest), under)
    return binding


def called(node: ast.AST) -> str:
    """The last part of what a call names: pytest.mark.usefixtures(...) gives usefixtures."""
    inner = node.func if isinstance(node, ast.Call) else node
    return getattr(inner, "attr", None) or getattr(inner, "id", "")


def constant(node: ast.AST | None) -> str:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""


def texts(node: ast.AST) -> set[str]:
    """The names in "a, b" or ["a", "b"]."""
    if isinstance(node, ast.List | ast.Tuple | ast.Set):
        return set().union(*map(texts, node.elts))
    return {part.strip() for part in constant(node).split(",")} - {""}


def keyword(call: ast.AST, name: str) -> ast.expr | None:
    words = call.keywords if isinstance(call, ast.Call) else []
    return next((word.value for word in words if word.arg == name), None)


def is_true(node: ast.expr | None) -> bool:
    """Whether an option is on. Anything that is not written out may be."""
    return node is not None and not (isinstance(node, ast.Constant) and not node.value)


def head(node: ast.expr) -> str:
    """The name that something hangs on: ROWS in ROWS[0].x."""
    while isinstance(node, ast.Attribute | ast.Subscript | ast.Starred):
        node = node.value
    return node.id if isinstance(node, ast.Name) else ""


def assigned(node: ast.AST) -> set[str]:
    """The names in the target of an assignment."""
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} | {
        n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)
    }


def asked(node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """The arguments that pytest fills with fixtures: those without a default value, and without
    the first ones, which @patch fills with its fakes."""
    args = [arg.arg for arg in (*node.args.posonlyargs, *node.args.args)]
    args = args[: len(args) - len(node.args.defaults)]
    limits = {"patch": 2, "object": 3}
    fakes = sum(
        len(mark.args) < limits.get(called(mark), 0) and keyword(mark, "new") is None
        for mark in getattr(node, "decorator_list", [])
        if isinstance(mark, ast.Call)
    )
    if fakes:
        args = args[(args[:1] == ["self"]) + fakes :]
    only = zip(node.args.kwonlyargs, node.args.kw_defaults, strict=True)
    return {*args, *(arg.arg for arg, default in only if default is None)}


class Reader(ast.NodeVisitor):
    """Goes through one file in the order in which Python runs it."""

    def __init__(self, path: str, tree: ast.Module) -> None:
        self.path = path
        self.file = TestFile()
        self.scope = Scope(owner="")
        self.found = Found()
        self.inner: list[tuple[ast.AST, Scope]] = []
        self.entered: dict[tuple, list[tuple[Scope, str, frozenset[Binding]]]] = {}
        """The inner functions that were read, and what they set further out."""
        self.effects: list[list[tuple[Scope, str, frozenset[Binding]]]] = []
        """The same for those that are being read now."""
        self.marks: dict[str, Found] = {"": Found()}
        """What the marks on a file or class use. They count for every test in it."""
        self.grown: set[str] = set()
        """Names of the file or of a class in it that can stand for more than we follow."""
        self.loops = self.left = 0
        """How many loops stand around this statement, and how often inner functions may be read."""
        later: list[tuple[Unit, ast.AST, Scope]] = []
        self.later = later
        self.run(tree.body)
        self.file.names[""] = self.scope.names
        # A function runs only after its whole file is loaded, so the names are the last ones. If a
        # function sets a name of the file, all functions are read again with what that adds. This
        # comes to an end, because each name can change only so often.
        known, changes = None, Counter()
        while known != self.scope.names:
            known = dict(self.scope.names)
            self.read_functions(later)
            now = self.scope.names
            changes.update(name for name in now if now[name] != known.get(name))
            self.grown.update(name for name in changes if changes[name] >= MAX_CHANGES)
        if self.grown:
            names = ", ".join(sorted(self.grown))
            for unit in self.file.units:
                unit.found.unclear.add(f"all the possible values of the global names {names}")

    def read_functions(self, later: list[tuple[Unit, ast.AST, Scope]]) -> None:
        top = self.scope
        for unit, node, scope in later:
            self.found, self.scope, self.left = unit.found, scope, MAX_ENTERED
            self.function(node)
            parts = unit.owner.split(".") if unit.owner else []
            for end in range(len(parts) + 1 if unit.is_test else 0):
                unit.found.add(self.marks[".".join(parts[:end])])
            asks = asked(node) if unit.is_test or unit.is_fixture else set()
            unit.asks = frozenset((asks | unit.found.fixtures) - unit.found.given)
        self.scope = top

    # Names.

    def lookup(self, name: str) -> frozenset[Binding] | None:
        scope, nearest, found = self.scope, True, None
        while scope is not None:
            # A method does not see the names of its class.
            if nearest or not scope.is_class:
                if name in scope.names:
                    found = scope.names[name] | (found or PLAIN)
                    if scope.is_function or UNSET not in scope.names[name]:
                        return found - {UNSET}
                elif name in scope.own:
                    return found or PLAIN
            scope, nearest = scope.parent, False
        return found

    def bind(self, name: str | None, *what: Binding) -> None:
        if name:
            for old in [old for old in self.scope.names if old.startswith(f"{name}.")]:
                del self.scope.names[old]
            kept = self.scope.names[name] = self.limited(name, frozenset(what))
            if name in self.scope.far:
                if len(what) > len(kept) and self.scope.far[name]:
                    self.grown.add(name)  # The other functions of the file miss them, too.
                self.widen(self.scope, name, kept)

    def limited(self, name: str, what: frozenset[Binding]) -> frozenset[Binding]:
        """What a name can stand for, or nothing and a reason if that is more than we follow. Every
        way to give a name more meanings goes through here, or through add_to()."""
        if len(what) <= MAX_BINDINGS:
            return what
        if self.scope.owner is None:
            self.found.unclear.add(f"all the possible values of {name}")
        else:
            # A statement of a file or class belongs to no test, but any test may use the name.
            self.grown.add(".".join(filter(None, [self.scope.owner, name])))
        return PLAIN

    def merged(self, *states: State) -> State:
        """What the names stand for where several ways through the code meet again."""
        return {name: self.limited(name, what) for name, what in merge(*states).items()}

    def choice(self, node: ast.expr) -> Value:
        """What an expression can give, without running it."""
        if isinstance(node, ast.NamedExpr):
            return self.choice(node.value)
        if isinstance(node, ast.IfExp):
            return Value("either", parts=(self.choice(node.body), self.choice(node.orelse)))
        if isinstance(node, ast.BoolOp):
            kind = "or" if isinstance(node.op, ast.Or) else "and"
            return Value(kind, parts=tuple(map(self.choice, node.values)))
        if isinstance(node, ast.Constant):
            return Value("none" if node.value is None else "there")
        if isinstance(node, ast.Name | ast.Attribute):
            return Value("name", self.stands_for(node))
        return Value("there") if isinstance(node, ast.Lambda) else UNKNOWN

    def widen(self, scope: Scope, name: str, what: frozenset[Binding]) -> None:
        """Let a name further out stand for this too. Nobody knows here if and when the function
        runs that sets it, so the name also keeps what it was."""
        is_global, scope = scope.far[name], scope.parent
        while scope.parent and (
            is_global or not scope.is_function or not (name in scope.names or name in scope.own)
        ):
            scope = scope.parent
        self.add_to(scope, name, what)

    def add_to(self, scope: Scope, name: str, what: frozenset[Binding]) -> None:
        if what:
            of_file = scope.owner == ""
            if of_file and name in self.grown:
                return
            combined = scope.names.get(name, frozenset({UNSET})) | what
            if len(combined) > MAX_BINDINGS:
                if of_file:
                    self.grown.add(name)
                self.found.unclear.add(f"all the possible values of {name}")
                return
            scope.names[name] = combined
            for effects in self.effects:
                effects.append((scope, name, what))

    def stands_for(self, node: ast.expr | None) -> frozenset[Binding]:
        """What a name stands for after "name = node". Nothing if node is more than another name."""
        if isinstance(node, ast.IfExp):
            return self.stands_for(node.body) | self.stands_for(node.orelse)
        if isinstance(node, ast.BoolOp):
            return PLAIN.union(*map(self.stands_for, node.values))
        if isinstance(node, ast.NamedExpr):
            return self.stands_for(node.value)
        rest: list[str] = []
        while isinstance(node, ast.Attribute):
            rest.insert(0, node.attr)
            node = node.value
        if not isinstance(node, ast.Name):
            return PLAIN
        bindings, left = self.meaning(node.id, tuple(rest))
        return frozenset(with_rest(binding, left) for binding in bindings)

    def meaning(
        self, name: str, rest: tuple[str, ...]
    ) -> tuple[frozenset[Binding], tuple[str, ...]]:
        """What a dotted name stands for, and the attributes that are left."""
        bindings = self.lookup(name)
        for end in range(1, len(rest) + 1):
            if (found := self.lookup(".".join((name, *rest[:end])))) is not None:
                bindings, rest = found, rest[end:]
                break
        if bindings is None or UNSET in bindings:
            bindings = starred(self.file.stars, name) | (bindings or PLAIN) - {UNSET}
        return bindings, rest

    def refer(self, name: str, rest: tuple[str, ...] = ()) -> None:
        self.use(*self.meaning(name, rest))

    def use(self, bindings: frozenset[Binding], rest: tuple[str, ...]) -> None:
        for binding in bindings:
            if isinstance(binding, Inner):
                self.enter(binding)
            else:
                self.found.refs.add(with_rest(binding, rest))
        if not any(isinstance(binding, Ref | Covered) for binding in bindings):
            self.found.attributes.update(rest)

    # Expressions.

    def visit_Name(self, node: ast.Name) -> None:
        self.refer(node.id)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        rest: list[str] = []
        inner: ast.AST = node
        while isinstance(inner, ast.Attribute):
            rest.insert(0, inner.attr)
            inner = inner.value
        if isinstance(inner, ast.Name):
            self.refer(inner.id, tuple(rest))
        elif isinstance(inner, ast.Call) and called(inner) == "super":
            self.found.above.update(rest)
        else:
            self.use(self.stands_for(inner), tuple(rest))
            self.visit(inner)

    def visit_Call(self, node: ast.Call) -> None:
        if called(node) in HIDDEN:
            self.found.unclear.add(f"{called(node)}() in line {node.lineno}")
        if called(node) in BY_NAME:
            self.found.fixtures.update(*map(texts, node.args))
        if called(node) == "parametrize" and not is_true(keyword(node, "indirect")):
            named = node.args[0] if node.args else keyword(node, "argnames")
            self.found.given.update(texts(named) if named else ())
        self.generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp) -> None:
        """A long sum is as deep as it is long, too deep for a call in a call for each part."""
        parts: list[ast.expr] = []
        inner: ast.expr = node
        while isinstance(inner, ast.BinOp):
            parts.append(inner.right)
            inner = inner.left
        for part in (inner, *reversed(parts)):
            self.visit(part)

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self.visit(node.value)
        self.bind(node.target.id, *self.stands_for(node.value))

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self.outside(node)
        self.function(node)

    def comprehension(self, node: ast.AST) -> None:
        self.visit(node.generators[0].iter)
        names = set_names(part.target for part in node.generators)
        before = self.scope
        self.scope = Scope(dict.fromkeys(names, PLAIN), before)
        self.generic_visit(node)
        self.scope = before

    visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = comprehension

    # Functions and classes.

    def outside(self, node: ast.AST) -> None:
        """Decorators, default values and base classes belong to the scope around."""
        parts = [*getattr(node, "decorator_list", []), *getattr(node, "bases", [])]
        if not isinstance(node, ast.ClassDef):
            parts += [*node.args.defaults, *filter(None, node.args.kw_defaults)]
        for part in parts:
            self.visit(part)

    def function(self, node: ast.AST) -> None:
        """Go through the body of a function, as if it runs now."""
        before = self.scope
        body = [node.body] if isinstance(node, ast.Lambda) else node.body
        args = node.args
        named = [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]
        names = dict.fromkeys([arg.arg for arg in named if arg], PLAIN)
        far = {
            name: isinstance(part, ast.Global)
            for part in scope_nodes(body)
            if isinstance(part, ast.Global | ast.Nonlocal)
            for name in part.names
        }
        self.scope = Scope(names, before, set_names(body), far=far)
        self.run(body)
        self.leave()
        self.scope = before

    def leave(self) -> None:
        """At the end of a function: count inner functions that a decorator may have handed on, or
        that no name led to."""
        seen = {number for number, *_ in self.entered}
        for inner in self.scope.inner:
            node, _ = self.inner[inner.number]
            if inner.number not in seen or getattr(node, "decorator_list", []):
                self.enter(inner)

    def enter(self, inner: Inner) -> None:
        """Go through an inner function where it is used, with the names as they are there."""
        node, scope = self.inner[inner.number]
        around, names = scope, []
        while around is not None and around.owner is None:
            names.append(frozenset(around.names.items()))
            around = around.parent
        key = (inner.number, id(self.found), *names)
        if key in self.entered:
            for scope, name, what in list(self.entered[key]):
                self.add_to(scope, name, what)
            return
        if len(self.effects) >= MAX_DEPTH or not self.left:
            called = getattr(node, "name", "a lambda")
            self.found.unclear.add(f"how often {called} in line {node.lineno} runs")
            return
        self.left -= 1
        self.entered[key] = []
        self.effects.append(self.entered[key])
        before, self.scope = self.scope, scope
        if isinstance(node, ast.ClassDef):
            for method in scope.inner:
                self.enter(method)
        else:
            self.function(node)
        self.scope = before
        self.effects.pop()

    def define_inner(self, node: ast.AST, *names: str) -> None:
        self.outside(node)
        inner, scope = Inner(len(self.inner)), self.scope
        self.scope.inner.append(inner)
        self.inner.append((node, scope))
        if isinstance(node, ast.ClassDef):
            self.scope = Scope(parent=scope, is_class=True)
            self.inner[inner.number] = (node, self.scope)
            self.run(node.body)
            self.scope = scope
        for name in names:
            self.bind(name, inner)

    def unit(self, node: ast.stmt, name: str, last: int, found: Found) -> Unit:
        # A decorator stands above the line that names the function.
        start = min([node.lineno, *(mark.lineno for mark in getattr(node, "decorator_list", []))])
        made = Unit(self.path, self.scope.owner or "", name, node.lineno, last, start, found)
        self.file.units.append(made)
        return made

    def define(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.outside(node)
        made = self.unit(node, node.name, node.end_lineno or node.lineno, self.found)
        for mark in node.decorator_list:
            before, self.found = self.found, Found()
            self.visit(mark.func if isinstance(mark, ast.Call) else mark)
            real = {ref.names[-1] for ref in self.found.refs if isinstance(ref, Ref) and ref.names}
            self.found = before
            if any(word.endswith("fixture") for word in (called(mark), *real)):
                made.is_fixture = True
                made.fixture = constant(keyword(mark, "name"))
                made.autouse = is_true(keyword(mark, "autouse"))
        self.later.append((made, node, self.scope))
        self.bind(node.name, Local(self.scope.owner or "", node.name, node.lineno))

    def define_class(self, node: ast.ClassDef) -> None:
        for mark in node.decorator_list:
            self.visit(mark)
        marks, scope = self.found, self.scope
        bases = []
        self.found = Found()
        for base in node.bases:
            one = Found()
            around, self.found = self.found, one
            self.visit(base)
            self.found = around
            self.found.add(one)
            name = base.value if isinstance(base, ast.Subscript) else base
            bases.append((ast.unparse(name), self.stands_for(name)))
        # It stands before its methods, so the way to a test names the class first.
        made = self.unit(node, node.name, node.lineno, self.found)
        made.is_class, made.bases = True, tuple(bases)
        owner = made.label
        self.marks[owner] = marks
        self.scope = Scope(parent=scope, owner=owner, is_class=True)
        self.run(node.body)
        self.file.names[owner] = self.scope.names
        self.scope = scope
        self.bind(node.name, Local(scope.owner or "", node.name, node.lineno))

    # Statements.

    def run(self, block: Iterable[ast.AST]) -> bool:
        """Go through statements in their order. Says whether the code after them can run."""
        return all(self.statement(node) is not False for node in block)

    def statement(self, node: ast.AST) -> bool | None:
        if self.scope.owner is not None:
            self.found = Found()  # Each statement of a file or class is on its own.
        by_kind = {
            ast.Import: self.bring_in,
            ast.ImportFrom: self.bring_in,
            ast.Assign: self.assign,
            ast.AnnAssign: self.assign,
            ast.Delete: self.delete,
            ast.If: self.either,
            ast.For: self.loop,
            ast.AsyncFor: self.loop,
            ast.While: self.loop,
            ast.Try: self.attempt,
            ast.TryStar: self.attempt,
            ast.With: self.with_block,
            ast.AsyncWith: self.with_block,
            ast.Match: self.match,
            ast.Return: self.give_back,
        }
        if isinstance(node, OWN_SCOPE) and not isinstance(node, ast.Lambda):
            if self.scope.owner is None:
                return self.define_inner(node, node.name)
            return self.define_class(node) if isinstance(node, ast.ClassDef) else self.define(node)
        return by_kind.get(type(node), self.visit)(node)

    def bring_in(self, node: ast.Import | ast.ImportFrom) -> None:
        for alias in node.names:
            if isinstance(node, ast.Import):
                # Without "as", only the first part of a dotted module becomes a name.
                name = alias.asname or alias.name.split(".")[0]
                self.bind(name, Ref(0, alias.name if alias.asname else name))
            elif alias.name == "*":
                star = Ref(node.level, node.module or "")
                for name, under in list(self.scope.names.items()):
                    if "." not in name and not name.startswith("_"):
                        if UNSET in under:
                            under |= starred(self.file.stars, name)
                        self.bind(name, Covered(with_rest(star, (name,)), under))
                self.file.stars.append(star)
            else:
                ref = Ref(node.level, node.module or "", (alias.name,))
                self.bind(alias.asname or alias.name, ref)

    def assign(self, node: ast.Assign | ast.AnnAssign) -> None:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if node.value is None:
            return
        if self.scope.owner is None:
            if isinstance(node.value, ast.Lambda) and all(isinstance(t, ast.Name) for t in targets):
                self.define_inner(node.value, *(target.id for target in targets))
                return
            self.visit(node.value)
            for target, value in self.pairs(targets, node.value):
                self.target(target, what=self.stands_for(value))
            return
        is_function = isinstance(node.value, ast.Lambda)
        if is_function:
            self.outside(node.value)
        else:
            self.visit(node.value)
        for target, value in self.pairs(targets, node.value):
            for name in sorted(assigned(target)):
                made = self.unit(node, name, node.end_lineno or node.lineno, self.found)
                made.value = UNKNOWN
                if isinstance(target, ast.Name):
                    made.alias = self.stands_for(value)
                    made.value = self.choice(value)
                if is_function:
                    self.later.append((made, node.value, self.scope))
            self.target(target, node.lineno)
            if isinstance(target, ast.Name) and target.id == "pytestmark":
                self.marks[self.scope.owner].add(self.found)
            if isinstance(target, ast.Name) and target.id == "__all__" and not self.scope.owner:
                self.file.exports = frozenset(texts(node.value)) or None

    def pairs(
        self, targets: Iterable[ast.expr], value: ast.expr
    ) -> list[tuple[ast.expr, ast.expr]]:
        """Each target of an assignment with its value. "a, b = c, d" gives two."""
        found = []
        for target in targets:
            left, right = getattr(target, "elts", None), getattr(value, "elts", None)
            starred = any(isinstance(part, ast.Starred) for part in (*(left or ()), *(right or ())))
            if left and right and len(left) == len(right) and not starred:
                for one, other in zip(left, right, strict=True):
                    found += self.pairs([one], other)
            else:
                found.append((target, value))
        return found

    def target(self, node: ast.expr, line: int = 0, what: frozenset[Binding] = PLAIN) -> None:
        """Set what stands left of the equals sign. A line says that it makes a unit. Otherwise it
        stands for the same as what is right of it."""
        made = [Local(self.scope.owner or "", head(node), line)] if line else what
        if isinstance(node, ast.Name):
            self.found.aliases.update(what)
            self.bind(node.id, *made)
        elif isinstance(node, ast.Tuple | ast.List):
            for part in node.elts:
                self.target(part, line)
        elif isinstance(node, ast.Starred):
            self.target(node.value, line)
        else:
            # ROWS["a"] = ... changes ROWS, and keeps what it was.
            self.visit(node.value)
            if isinstance(node, ast.Subscript):
                self.visit(node.slice)
            name, dotted = head(node), []
            if made and name:
                more = frozenset([*(self.lookup(name) or ()), *made])
                self.scope.names[name] = self.limited(name, more)
            while isinstance(node, ast.Attribute):
                dotted.insert(0, node.attr)
                node = node.value
            if dotted and isinstance(node, ast.Name):
                self.bind(".".join((name, *dotted)), *made)

    def delete(self, node: ast.Delete) -> None:
        for target in node.targets:
            if isinstance(target, ast.Name):
                self.bind(target.id, UNSET)
            else:
                self.visit(target)

    def join(self, ends: list[State], otherwise: State) -> bool:
        self.scope.names = self.merged(*ends) if ends else otherwise
        return bool(ends)

    def branch(self, start: State, block: Iterable[ast.AST], ends: list[State]) -> None:
        """Run a block from one state. Its last state counts if the code after it can run."""
        self.scope.names = dict(start)
        if self.run(block):
            ends.append(self.scope.names)

    def either(self, node: ast.If) -> bool:
        self.visit(node.test)
        start, ends = self.scope.names, []
        for block in (node.body, node.orelse):
            self.branch(start, block, ends)
        return self.join(ends, start)

    def loop(self, node: ast.For | ast.AsyncFor | ast.While) -> bool:
        self.visit(node.test if isinstance(node, ast.While) else node.iter)
        ends = [dict(self.scope.names)]
        # The second round starts with what the first one left. A unit is made only once.
        self.loops += 1
        for _ in range(1 if self.scope.owner is not None or self.loops > MAX_ROUNDS else 2):
            self.scope.names = self.merged(*ends)
            if not isinstance(node, ast.While):
                self.target(node.target)
            self.branch(self.scope.names, node.body, ends)
        self.loops -= 1
        self.scope.names = self.merged(*ends)
        return self.run(node.orelse)

    def attempt(self, node: ast.Try | ast.TryStar) -> bool:
        during, ends, alive = dict(self.scope.names), [], True
        for part in node.body:
            alive = self.statement(part) is not False
            during = self.merged(during, self.scope.names)
            if not alive:
                break
        if alive:
            self.branch(self.scope.names, node.orelse, ends)
        for handler in node.handlers:
            self.scope.names = dict(during)
            if handler.type:
                self.visit(handler.type)
            self.bind(handler.name)
            self.branch(self.scope.names, handler.body, ends)
            self.bind(handler.name, UNSET)
        on = self.join(ends, during)
        return self.run(node.finalbody) and on

    def with_block(self, node: ast.With | ast.AsyncWith) -> bool:
        for item in node.items:
            self.visit(item.context_expr)
            if item.optional_vars:
                self.target(item.optional_vars)
        return self.run(node.body)

    def match(self, node: ast.Match) -> bool:
        self.visit(node.subject)
        start = self.scope.names
        ends = [start]
        for case in node.cases:
            self.scope.names = dict(start)
            for name in set_names([case.pattern]):
                self.bind(name)
            self.visit(case.pattern)
            if case.guard:
                self.visit(case.guard)
            self.branch(self.scope.names, case.body, ends)
        return self.join(ends, start)

    def give_back(self, node: ast.Return) -> bool:
        if node.value:
            self.visit(node.value)
        return False
