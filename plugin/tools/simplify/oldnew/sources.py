"""What the text of a module says: its definitions, which of them differ between two versions, who uses whom."""
import ast

DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
MODULE_LEVEL = "(module level)"


def without_docs(node: ast.AST) -> str:
    """The code of a definition as text, without docstrings, annotations' line numbers and formatting."""
    copy = ast.parse(ast.unparse(node))
    for part in ast.walk(copy):
        body = getattr(part, "body", None)
        if isinstance(part, (*DEFINITIONS, ast.Module)) and body and isinstance(body[0], ast.Expr) \
                and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
            part.body = body[1:] or [ast.Pass()]
    return ast.unparse(copy)


def lines_of(node: ast.stmt | ast.expr) -> range:
    return range(node.lineno, (node.end_lineno or node.lineno) + 1)


def definitions(tree: ast.Module) -> dict[str, ast.stmt]:
    """Functions and classes at the top level and methods, by dotted name; also module-level names given a value."""
    found: dict[str, ast.stmt] = {}

    def visit(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, DEFINITIONS):
                found[prefix + node.name] = node
                if isinstance(node, ast.ClassDef):
                    visit(node.body, f"{prefix}{node.name}.")
            elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for name in (n.id for target in targets for n in ast.walk(target) if isinstance(n, ast.Name)):
                    found.setdefault(prefix + name, node)
            elif isinstance(node, (ast.If, ast.Try, ast.With)):
                visit([n for n in ast.iter_child_nodes(node) if isinstance(n, ast.stmt)], prefix)
                for handler in getattr(node, "handlers", []):
                    visit(handler.body, prefix)
    visit(tree.body, "")
    return found


def class_shell(node: ast.ClassDef) -> str:
    """A class without its methods: bases, decorators, class-level values."""
    keep = [n for n in node.body if not isinstance(n, DEFINITIONS)]
    return without_docs(ast.ClassDef(node.name, node.bases, node.keywords, keep or [ast.Pass()], node.decorator_list,
                                     type_params=[]))


def codes(source: str) -> dict[str, str]:
    tree = ast.parse(source)
    found = {name: class_shell(node) if isinstance(node, ast.ClassDef) else without_docs(node)
             for name, node in definitions(tree).items()}
    found[MODULE_LEVEL] = "\n".join(ast.unparse(node) for node in tree.body if not isinstance(node, (
        *DEFINITIONS, ast.Import, ast.ImportFrom, ast.Assign, ast.AnnAssign, ast.AugAssign)) and not (
        isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)))
    return found


def changed(old: str, new: str) -> set[str]:
    """Names whose code differs, or that exist in only one version."""
    before, after = codes(old), codes(new)
    return {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}


def mentions(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} | \
        {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}


def mentioned_in(source: str, names: set[str]) -> set[str]:
    known = definitions(ast.parse(source))
    return set().union(*(mentions(known[name]) for name in names if name in known))


def reaching(source: str, names: set[str]) -> set[str]:
    """Every definition whose code can end up running one of `names`: a step too many costs time, a missing one a bug."""
    known = definitions(ast.parse(source))
    if MODULE_LEVEL in names:
        return set(known)
    uses = {name: mentions(node) for name, node in known.items()}
    found = {name for name in names if name in known}
    wanted = {name.rsplit(".", 1)[-1] for name in names}
    for name in names:
        owner = name.rpartition(".")[0]
        if name.rsplit(".", 1)[-1].startswith("__") and owner:
            wanted.add(owner)
    while True:
        more = {name for name, used in uses.items() if name not in found and used & wanted}
        if not more:
            break
        found |= more
        wanted |= {name.rsplit(".", 1)[-1] for name in more}
        wanted |= {name.split(".")[0] for name in more if name.rsplit(".", 1)[-1].startswith("__")}
    return found | {name.split(".")[0] for name in found}


def literals(sources: list[str]) -> dict[type, list]:
    """Constants written in the code, by type, without docstrings."""
    found: dict[type, dict] = {}
    for source in sources:
        tree = ast.parse(source)
        docs = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and id(node) not in docs and node.value is not None:
                if isinstance(node.value, (str, bytes)) and len(node.value) > 200:
                    continue
                found.setdefault(type(node.value), {})[node.value] = None
    return {kind: list(values)[:400] for kind, values in found.items()}
