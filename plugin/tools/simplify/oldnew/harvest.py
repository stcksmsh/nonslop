"""Reads the project's tests and doctests, without running them, for calls of the code under test with plain inputs.

They become the first cases, and an asserted result tells which side of a later difference is right.
"""
import ast
import doctest
import itertools
from pathlib import Path

from .plan import Plan
from .recipes import from_value, uses

MOST_FILES, MOST_CASES, MOST_STEPS = 60, 400, 30
Expected = dict[tuple, str]  # case -> what its last step returns, as Python source of a plain value


def test_files(root: Path, module: str) -> list[Path]:
    """Test files that mention the module, those with its name in theirs first."""
    last = module.rsplit(".", 1)[-1]
    if last == "__init__":
        last = module.rsplit(".", 2)[-2]
    found = []
    for path in sorted(root.rglob("*.py")):
        parts = path.relative_to(root).parts
        if any(p.startswith(".") or p in ("node_modules", "site-packages", "venv") for p in parts):
            continue
        if not (path.stem.startswith("test") or path.stem.endswith("_test") or "tests" in parts or "test" in parts):
            continue
        if path.stat().st_size < 400_000 and last in path.read_text(encoding="utf-8", errors="replace"):
            found.append(path)
    return sorted(found, key=lambda p: (last not in p.stem, str(p)))[:MOST_FILES]


class Reader:
    """Follows straight-line test code: names bound to plain values, objects made from the module, calls on them."""

    def __init__(self, plan: Plan) -> None:
        self.plan = plan
        self.cases: list[tuple] = []
        self.expected: Expected = {}
        self.steps: list[tuple] = []
        self.names: dict[str, tuple] = {}

    def file(self, source: str) -> None:
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError):
            return
        self.names = {}
        self.block([n for n in tree.body if not isinstance(n, (ast.FunctionDef, ast.ClassDef))])
        shared = dict(self.names)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for given in self.parametrized(node):
                    self.names = {**shared, **given}
                    self.block(node.body)

    def docs(self, source: str) -> None:
        """Doctests: each example is a statement, its shown output what the last call returns."""
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError):
            return
        parser = doctest.DocTestParser()
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            try:
                examples = parser.get_examples(ast.get_docstring(node) or "")
            except ValueError:
                continue
            self.names, self.steps = {}, []
            for example in examples:
                self.example(example)
            self.finish()

    def example(self, example: doctest.Example) -> None:
        try:
            body = ast.parse(example.source).body
        except SyntaxError:
            return
        for statement in body:
            if isinstance(statement, ast.Expr) and example.want and example.exc_msg is None:
                found = self.value(statement.value)
                if found and found[0] == "var" and self.steps:
                    self.expect(example.want.strip())
                continue
            self.statement(statement)

    def parametrized(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[dict[str, tuple]]:
        """The bindings of a pytest parametrize decorator, one per row; one empty binding without it."""
        tables = []
        for decorator in node.decorator_list:
            if not (isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute)
                    and decorator.func.attr == "parametrize" and len(decorator.args) >= 2):
                continue
            names, rows = decorator.args[0], decorator.args[1]
            if isinstance(names, ast.Constant) and isinstance(names.value, str):
                wanted = [n.strip() for n in names.value.split(",")]
            else:
                wanted = [n.value for n in getattr(names, "elts", []) if isinstance(n, ast.Constant)]
            table = []
            for row in getattr(rows, "elts", []):
                if isinstance(row, ast.Call) and getattr(row.func, "attr", "") == "param":
                    row = ast.Tuple(row.args, ast.Load())
                values = [row] if len(wanted) == 1 and not (isinstance(row, ast.Tuple) and len(row.elts) == 1) \
                    else getattr(row, "elts", [])
                recipes = [self.plain(value) for value in values]
                if len(recipes) == len(wanted):
                    table.append({n: r for n, r in zip(wanted, recipes, strict=True) if r})
            tables.append(table[:100])
        return [{k: v for part in parts for k, v in part.items()}
                for parts in itertools.islice(itertools.product(*tables), 200)]

    def block(self, body: list[ast.stmt]) -> None:
        self.steps = []
        for statement in body:
            self.statement(statement)
        self.finish()

    def finish(self) -> None:
        if self.steps and len(self.cases) < MOST_CASES:
            self.cases.append(tuple(self.steps))
        self.steps = []
        self.names = {name: recipe for name, recipe in self.names.items() if recipe[0] != "var"}

    def statement(self, node: ast.stmt) -> None:
        if len(self.steps) >= MOST_STEPS:
            return
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            found = self.value(node.value)
            self.names.pop(name, None)
            if found:
                self.names[name] = found
        elif isinstance(node, ast.Expr):
            self.value(node.value)
        elif isinstance(node, ast.Assert):
            self.assertion(node.test)
        elif isinstance(node, ast.With):
            for inner in node.body:
                self.statement(inner)
        elif isinstance(node, ast.For) and isinstance(node.iter, (ast.List, ast.Tuple)):
            self.loop(node, node.iter.elts[:60])
        elif isinstance(node, (ast.If, ast.Try)):
            for inner in node.body:
                self.statement(inner)

    def loop(self, node: ast.For, rows: list[ast.expr]) -> None:
        for row in rows:
            names = [node.target] if isinstance(node.target, ast.Name) else getattr(node.target, "elts", [])
            values = [row] if isinstance(node.target, ast.Name) else getattr(row, "elts", [])
            recipes = [self.plain(value) for value in values]
            if len(names) == len(recipes) and all(isinstance(n, ast.Name) for n in names):
                self.names |= {n.id: r for n, r in zip(names, recipes, strict=True) if r}
                for inner in node.body:
                    self.statement(inner)

    def assertion(self, test: ast.expr) -> None:
        if isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], (ast.Eq, ast.Is)):
            self.equal(test.left, test.comparators[0])
        elif isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            self.value(test.operand)
        else:
            self.value(test)

    def equal(self, left: ast.expr, right: ast.expr) -> None:
        for call, other in ((left, right), (right, left)):
            wanted = self.plain(other)
            if wanted is None:
                continue
            count = len(self.steps)
            found = self.value(call)
            if found and found[0] == "var" and len(self.steps) > count:
                try:
                    self.expect(repr(ast.literal_eval(other)))
                except ValueError:
                    return
            return
        self.value(left)
        self.value(right)

    def expect(self, text: str) -> None:
        case = tuple(self.steps)
        self.expected.setdefault(case, text)
        needed = uses(case[-1])
        if not needed:  # the call stands alone, so it is also a case of its own
            self.expected.setdefault((case[-1],), text)
            self.cases.append((case[-1],))

    def plain(self, node: ast.expr) -> tuple | None:
        """The recipe of an expression made of constants, names bound to them and simple arithmetic."""
        if isinstance(node, ast.Name):
            found = self.names.get(node.id)
            return found if found and found[0] != "var" else None
        try:
            return from_value(ast.literal_eval(node))
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            pass
        if isinstance(node, (ast.List, ast.Tuple)):
            parts = [self.plain(e) for e in node.elts]
            return None if None in parts else ("list" if isinstance(node, ast.List) else "tuple", tuple(parts))
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
            whole, count = self.plain(node.left), self.plain(node.right)
            if whole and count and count[0] == "v" and isinstance(count[1], int) and 0 <= count[1] <= 20_000:
                return ("times", whole, count[1])
        return None

    def value(self, node: ast.expr) -> tuple | None:
        """Adds the calls inside the expression to the steps; returns a recipe for its value where there is one."""
        if isinstance(node, ast.Name) and node.id in self.names:
            return self.names[node.id]
        plain = self.plain(node)
        if plain:
            return plain
        if isinstance(node, ast.Call):
            return self.call(node)
        if isinstance(node, ast.Subscript) and (owner := self.value(node.value)) and owner[0] == "var":
            key = self.plain(node.slice)
            return self.operation(owner, "__getitem__", (key,), ()) if key else None
        if isinstance(node, ast.Attribute) and (owner := self.value(node.value)) and owner[0] == "var":
            return self.operation(owner, f"get {node.attr}", (), ())
        for part in ast.iter_child_nodes(node):
            if isinstance(part, ast.expr):
                self.value(part)
        return None

    def inputs(self, node: ast.Call) -> tuple[tuple, tuple] | None:
        args = [self.value(a) for a in node.args]
        kwargs = [(k.arg, self.value(k.value)) for k in node.keywords]
        if None in args or any(name is None or value is None for name, value in kwargs):
            return None
        return tuple(args), tuple(kwargs)

    def call(self, node: ast.Call) -> tuple | None:
        name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        if name in ("assertEqual", "assertEquals", "assertIs", "assertListEqual") and len(node.args) >= 2:
            self.equal(node.args[0], node.args[1])
            return None
        if name in ("list", "tuple", "sorted", "str", "repr", "len", "set", "next") and len(node.args) == 1 \
                and isinstance(node.func, ast.Name):
            self.value(node.args[0])
            return None
        owner = None
        if isinstance(node.func, ast.Attribute):
            if isinstance(node.func.value, ast.Name) and node.func.value.id in self.plan.classes:
                name = f"{node.func.value.id}.{name}"
            else:
                owner = self.value(node.func.value) if not isinstance(node.func.value, ast.Name) \
                    or node.func.value.id in self.names else None
        inputs = self.inputs(node)
        if inputs is None:
            return None
        if owner and owner[0] == "var":
            return self.operation(owner, name, *inputs)
        if name in self.plan.functions or name in self.plan.classes or name.split(".")[0] in self.plan.classes:
            self.steps.append(("call", name, *inputs))
            return ("var", len(self.steps) - 1)
        return None

    def operation(self, owner: tuple, name: str, args: tuple, kwargs: tuple) -> tuple:
        self.steps.append(("op", owner[1], name, args, kwargs))
        return ("var", len(self.steps) - 1)


def harvest(plan: Plan, sources_: list[str], tests: list[str]) -> tuple[list[tuple], Expected]:
    reader = Reader(plan)
    for source in sources_:
        reader.docs(source)
    for test in tests:
        reader.file(test)
    singles = [(step,) for case in reader.cases for step in case if step[0] == "call" and not uses(step)]
    return list(dict.fromkeys([*singles, *reader.cases]))[:MOST_CASES * 2], reader.expected
