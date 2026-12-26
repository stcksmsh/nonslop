"""Checks docs/reference/compatibility.md lists the whole public surface the code has, and nothing it lacks:
CLI commands and subcommands, hooks.json registrations, skills, agents, .nonslop.toml tables and keys,
and the environment variables the code reads. Each listed entry is stable or marked experimental with
a reason. Reads the code with ast, json, tomllib and regex; runs none of it.
Run: python3 tests/test_surface.py"""
import ast
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugin"
DOC = (ROOT / "docs" / "reference" / "compatibility.md").read_text(encoding="utf-8")
failures: list[str] = []

# Tables whose keys a project names itself: any key goes, so only the table is checked.
FREE_FORM = {"commands", "done.expect", "profile.cloud", "profile.laptop"}


def section(heading: str) -> str:
    """The text under a markdown heading, up to the next heading of the same or a higher level."""
    level = heading.split(" ")[0]
    match = re.search(rf"^{re.escape(heading)}\n(.*?)(?=^#{{1,{len(level)}}} |\Z)", DOC, re.MULTILINE | re.DOTALL)
    if not match:
        failures.append(f"docs/reference/compatibility.md has no '{heading}' section")
        return ""
    return match.group(1)


def table_rows(text: str) -> list[list[str]]:
    """Cells of each markdown table row after the header, with backticks dropped and `\\|` unescaped."""
    rows = []
    for line in text.splitlines():
        if not line.startswith("|") or set(line) <= set("|-: "):
            continue
        cells = [c.strip().replace("\\|", "|").replace("`", "") for c in re.split(r"(?<!\\)\|", line)[1:-1]]
        rows.append(cells)
    return rows[1:]  # the header


def check_status(where: str, rows: list[list[str]]) -> None:
    for row in rows:
        status = row[-1]
        if status != "stable" and not re.fullmatch(r"\*\*experimental\*\*: \S.*", status):
            failures.append(f"{where}: {row[0]} {row[1] if len(row) > 2 else ''}: status {status!r} is neither "
                            "'stable' nor '**experimental**: <reason>'")


def compare(what: str, code: set, doc: set) -> None:
    for item in sorted(code - doc, key=str):
        failures.append(f"{what} {item} is in the code but not in docs/reference/compatibility.md")
    for item in sorted(doc - code, key=str):
        failures.append(f"{what} {item} is in docs/reference/compatibility.md but not in the code")


def parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def function(tree: ast.Module, name: str) -> ast.FunctionDef:
    return next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)


def dict_keys(node: ast.AST, name: str) -> set[str]:
    """String keys of the dict literal assigned to `name` inside `node`."""
    for n in ast.walk(node):
        if (isinstance(n, ast.Assign) and isinstance(n.value, ast.Dict)
                and any(isinstance(t, ast.Name) and t.id == name for t in n.targets)):
            return {k.value for k in n.value.keys if isinstance(k, ast.Constant)}
    return set()


# ---------------------------------------------------------------- commands
cli = parse(PLUGIN / "cli" / "nonslop")
code_commands = {(c,) for c in dict_keys(function(cli, "main"), "commands")}
code_commands |= {("slice", c) for c in dict_keys(function(parse(PLUGIN / "scripts" / "slice_cli.py"), "cmd_slice"), "commands")}
dispatch = function(parse(PLUGIN / "scripts" / "dispatch.py"), "cmd_dispatch")
code_commands |= {("dispatch", n.comparators[0].value) for n in ast.walk(dispatch)
                  if isinstance(n, ast.Compare) and isinstance(n.left, ast.Name) and n.left.id == "command"
                  and isinstance(n.comparators[0], ast.Constant)}
command_rows = table_rows(section("### Commands and exit codes"))
doc_commands = set()
for row in command_rows:
    words = row[0].split()
    if words[:1] != ["nonslop"] or len(words) < 2:
        failures.append(f"command table row {row[0]!r} does not start with 'nonslop <command>'")
        continue
    doc_commands.add((words[1],))
    if len(words) > 2 and re.fullmatch(r"[a-z]+", words[2]) and words[1] in ("slice", "dispatch"):
        doc_commands.add((words[1], words[2]))
compare("command", code_commands, doc_commands)
check_status("commands", command_rows)

# ---------------------------------------------------------------- hooks
hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
code_hooks = {(event, group.get("matcher", ""), hook["command"].replace('python3 "${CLAUDE_PLUGIN_ROOT}"/', ""))
              for event, groups in hooks.items() for group in groups for hook in group["hooks"]}
hook_rows = table_rows(section("### Hooks"))
doc_hooks = {(r[0], "" if r[1] == "(any)" else r[1], r[2]) for r in hook_rows if len(r) == 4}
compare("hook", code_hooks, doc_hooks)
check_status("hooks", hook_rows)


# ---------------------------------------------------------------- skills and agents
def frontmatter_name(path: Path) -> str:
    match = re.search(r"^name:\s*(\S+)", path.read_text(encoding="utf-8").split("\n---", 1)[0], re.MULTILINE)
    return match.group(1) if match else f"<no name in {path.name}>"


code_named = {("skill", f"nonslop:{frontmatter_name(p)}") for p in (PLUGIN / "skills").glob("*/SKILL.md")}
code_named |= {("agent", f"nonslop:{frontmatter_name(p)}") for p in (PLUGIN / "agents").glob("*.md")}
named_rows = table_rows(section("### Skills and agents"))
compare("skill or agent", code_named, {(r[0], r[1]) for r in named_rows if len(r) == 3})
check_status("skills and agents", named_rows)


# ---------------------------------------------------------------- .nonslop.toml
def is_config(node: ast.AST) -> bool:
    """`config`, `tree_config`, `self.config`, or `parse_config(...)`: the loaded .nonslop.toml."""
    if isinstance(node, ast.Name):
        return node.id.endswith("config")
    if isinstance(node, ast.Attribute):
        return node.attr == "config"
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "parse_config"


def get_call(node: ast.AST) -> tuple[ast.AST, str] | None:
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
            and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
        return node.func.value, node.args[0].value
    return None


def tables_of(node: ast.AST, aliases: dict[str, str]) -> list[str]:
    """Which config table an expression is: `config.get("done", {})`, a name bound to one, or either side
    of an `or` / `if` expression."""
    if isinstance(node, ast.Name) and node.id in aliases:
        return [aliases[node.id]]
    if isinstance(node, ast.BoolOp):
        return [t for value in node.values for t in tables_of(value, aliases)]
    if isinstance(node, ast.IfExp):
        return tables_of(node.body, aliases) + tables_of(node.orelse, aliases)
    call = get_call(node)
    return [call[1]] if call and is_config(call[0]) else []


def config_reads(path: Path) -> set[tuple[str, str]]:
    """(table, key) for every literal key read off a config table in one file; ("", table) for tables."""
    found = set()
    for scope in [n for n in ast.walk(parse(path)) if isinstance(n, (ast.FunctionDef, ast.Module))]:
        aliases: dict[str, str] = {}
        for n in ast.walk(scope):
            if isinstance(n, ast.Assign):
                pairs = [(t, n.value) for t in n.targets]
                if isinstance(n.targets[0], ast.Tuple) and isinstance(n.value, ast.Tuple):
                    pairs = list(zip(n.targets[0].elts, n.value.elts, strict=False))
                for target, value in pairs:
                    if isinstance(target, ast.Name) and (tables := tables_of(value, aliases)):
                        aliases[target.id] = tables[0]
            if call := get_call(n):
                receiver, key = call
                if is_config(receiver):
                    found.add(("", key))
                found |= {(table, key) for table in tables_of(receiver, aliases)}
    return found


code_keys: set[tuple[str, str]] = set()
for path in [PLUGIN / "cli" / "nonslop", *sorted((PLUGIN / "scripts").glob("*.py"))]:
    code_keys |= config_reads(path)
slop = parse(PLUGIN / "tools" / "slopstop" / "slop.py")
defaults = next(n.value for n in slop.body if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "DEFAULTS" for t in n.targets))
code_keys |= {("", "slop")} | {("slop", k.value) for k in defaults.keys}
template_text = (PLUGIN / "templates" / "nonslop.reference.toml").read_text(encoding="utf-8")
template = tomllib.loads(template_text)
code_keys |= {("", table) for table in template}
code_keys |= {(table, key) for table, keys in template.items() for key in keys}
current = ""
for line in template_text.splitlines():  # commented-out keys and tables are documented ones too
    if heading := re.fullmatch(r"#?\s*\[([a-z_.]+)\]", line.strip()):
        current = heading.group(1)
        code_keys.add(("", current) if "." not in current else tuple(current.split(".", 1)))
    elif commented := re.match(r"#\s*([a-z_]+)\s*=", line):
        code_keys.add((current, commented.group(1)))
code_tables = {key for table, key in code_keys if not table} | {f"{t}.{k}" for t, k in code_keys
                                                                  if f"{t}.{k}" in FREE_FORM}
code_tables |= {"profile.cloud", "profile.laptop"} if "profile" in code_tables else set()
code_tables.discard("profile")
code_pairs = {(t, k) for t, k in code_keys if t and t not in FREE_FORM and f"{t}.{k}" not in FREE_FORM}

key_rows = table_rows(section("### `.nonslop.toml`"))
doc_tables, doc_pairs = set(), set()
for row in key_rows:
    if len(row) != 5:
        failures.append(f".nonslop.toml table row {row!r} does not have 5 cells")
        continue
    table, key = row[0].strip("[]"), row[1]
    doc_tables.add(table)
    if not key.startswith("<"):
        doc_pairs.add((table.split(".")[0] if table.startswith("profile.") else table, key))
compare(".nonslop.toml table", code_tables, doc_tables)
compare(".nonslop.toml key", code_pairs, {(t, k) for t, k in doc_pairs if t not in FREE_FORM})
check_status(".nonslop.toml", key_rows)

# ---------------------------------------------------------------- environment variables
sources = [PLUGIN / "cli" / "nonslop", *sorted((PLUGIN / "scripts").glob("*.py")),
           *sorted(p for p in (PLUGIN / "tools" / "slopstop").glob("*.py") if p.name != "selftest.py")]
env_pattern = re.compile(r'os\.environ(?:\.get\(|\[)\s*"([A-Z][A-Z0-9_]*)"|getenv\(\s*"([A-Z][A-Z0-9_]*)"'
                         r'|"([A-Z][A-Z0-9_]*)"\s+in\s+os\.environ')
# `k in os.environ ... for k in ("A", "B")` and the `.get(k)` form: names given as a literal tuple
env_loop_pattern = re.compile(r'(?:\bk in os\.environ|os\.environ\.get\(k\))[^\n]*?\bfor k in \(([^)]*)\)')
code_env = set()
for path in sources:
    text = path.read_text(encoding="utf-8")
    code_env |= {name for groups in env_pattern.findall(text) for name in groups if name}
    for names in env_loop_pattern.findall(text):
        code_env |= set(re.findall(r'"([A-Z][A-Z0-9_]*)"', names))
env_rows = table_rows(section("### Environment variables"))
not_covered = section("## Not covered")
doc_env = {r[0] for r in env_rows}
for name in sorted(code_env - doc_env):
    if f"`{name}`" not in not_covered:
        failures.append(f"environment variable {name} is read by the code but neither in the "
                        "'Environment variables' table nor under 'Not covered'")
for name in sorted(doc_env - code_env):
    failures.append(f"environment variable {name} is in docs/reference/compatibility.md but the code does not read it")
check_status("environment variables", env_rows)

# ---------------------------------------------------------------- template covers [slop] DEFAULTS
# The scan above finds a key read through a function parameter only when the template or DEFAULTS has it, so
# for [slop] they must agree. Other tables have no DEFAULTS dict: a key read there through a parameter and
# missing from both the template and the doc table is not found.
INTERNAL_DEFAULTS: dict[str, str] = {}  # DEFAULTS key -> why it is left out of the template
template_slop = set(template.get("slop", {}))
current = ""
for line in template_text.splitlines():
    if heading := re.fullmatch(r"#?\s*\[([a-z_.]+)\]", line.strip()):
        current = heading.group(1)
    elif (commented := re.match(r"#\s*([a-z_]+)\s*=", line)) and current == "slop":
        template_slop.add(commented.group(1))
for key in sorted({k.value for k in defaults.keys} - set(INTERNAL_DEFAULTS) - template_slop):
    failures.append(f"slopstop DEFAULTS key {key} is not in templates/nonslop.reference.toml (a commented line counts)")

for line in failures:
    print(f"FAIL  {line}")
if not failures:
    print(f"pass  docs/reference/compatibility.md lists {len(code_commands)} commands, {len(code_hooks)} hooks, "
          f"{len(code_named)} skills and agents, {len(code_pairs)} config keys, {len(code_env)} environment variables")
sys.exit(1 if failures else 0)
