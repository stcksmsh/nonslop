"""Writes a case as a small program of its own, so that a difference can be seen without this tool."""
from .recipes import show_steps, step_inputs, uses, walk

NESTED = '''def nested(count):
    found = []
    for _ in range(count - 1):
        found = [found]
    return found'''
FILE_WITH = '''def file_with(text):
    handle, name = tempfile.mkstemp()
    with open(handle, "w", encoding="utf-8", errors="surrogatepass", newline="") as opened:
        opened.write(text)
    return name'''
RAISING = '''def raising(kind):
    def callback(*args):
        raise kind("callback")
    return callback'''


def imports(case: tuple, parts: list[tuple]) -> list[str]:
    names = {part[1].partition(":")[0] for part in parts if part[0] in ("new", "ref")} - {"", "builtins"}
    if any(part[0] == "path" and part[1] != "missing" for part in parts):
        names.add("tempfile")
    if any(part[0] == "file" for part in parts):
        names.add("io")
    for step in case:
        names |= {"!stdin": {"io", "sys"}, "!sleep": {"time"}, "!argv": {"sys"}}.get(step[1], set())
        if step[0] == "op" and step[2] in ("__copy__", "__deepcopy__"):
            names.add("copy")
    return sorted(names)


def reproducer(case: tuple, module: str) -> str:
    """Prints what every call gives, or how it fails; run it once with each version of the module on the path."""
    parts = [part for step in case for recipe in step_inputs(step) for part in walk(recipe)]
    needed = imports(case, parts)
    blocks = ["\n".join([*(f"import {name}" for name in needed), *([""] if needed else []), f"import {module} as m"])]
    helpers = {NESTED: ("nest", ""), FILE_WITH: ("path", "text"), RAISING: ("fn", "raise")}
    blocks += [text for text, (kind, which) in helpers.items()
               if any(part[0] == kind and str(part[1]).startswith(which) for part in parts)]
    used = set().union(*(uses(step) for step in case))
    lines, texts = show_steps(case)
    lines += [line for index, step in enumerate(case) for line in shown(index, step, texts[index], index in used)]
    return "\n\n\n".join(blocks) + "\n\n" + "\n".join(lines) + "\n"


def shown(index: int, step: tuple, text: str, used: bool) -> list[str]:
    if step[0] == "call" and step[1].startswith("!"):
        return [text]
    text, name = text.replace("new_directory()", "tempfile.mkdtemp()"), f"r{index + 1}"
    if step[0] == "op" and step[2].startswith(("set ", "__set", "__del")):
        body = [f"    {text}"]
    elif step[0] == "op" and step[2] in ("__iadd__", "__isub__", "__ior__", "__iand__"):
        body = [f"    {text}", f"    print(repr(r{step[1] + 1}))"]
    else:
        body = [f"    {name} = {text}", f'    print(repr(list({name}) if hasattr({name}, "__next__") else {name}))']
    return ["try:", *body, "except Exception as error:", *([f"    {name} = None"] if used else []),
            '    print("raises", type(error).__name__, error)']
