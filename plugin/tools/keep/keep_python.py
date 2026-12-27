"""Runs the Python steps of one check in one process: python3 keep_python.py STEPS.json RESULTS.json

STEPS.json is a list of sources. Each runs in the same namespace, the way they would at a Python prompt: the value of
a last expression is printed. The result of each is what it printed and what it raised.
"""
import ast
import contextlib
import io
import json
import sys


class Caught:
    """Keeps what the project's own code raises, which is the step's result."""
    error: BaseException | None = None

    def __enter__(self) -> "Caught":
        return self

    def __exit__(self, kind: object, error: BaseException | None, trace: object) -> bool:
        self.error = error
        return isinstance(error, (Exception, SystemExit))


def run(source: str, names: dict) -> dict:
    out = io.StringIO()
    result = {"out": "", "raises": ""}
    with contextlib.redirect_stdout(out), Caught() as caught:
        tree = ast.parse(source)
        last = tree.body[-1] if tree.body else None
        if isinstance(last, ast.Expr):
            tree.body.pop()
        exec(compile(tree, "<step>", "exec"), names)
        if isinstance(last, ast.Expr):
            value = eval(compile(ast.Expression(last.value), "<step>", "eval"), names)
            if value is not None:
                print(repr(value))
    if caught.error is not None:
        text, kind = str(caught.error), type(caught.error)
        home = "" if kind.__module__ in ("builtins", "__main__") else kind.__module__ + "."
        result["raises"] = f"{home}{kind.__qualname__}" + (f": {text}" if text else "")
    result["out"] = out.getvalue()
    return result


def main() -> None:
    steps, results = sys.argv[1:3]
    sys.argv = [""]
    sys.path[0] = ""  # the project's folder, not this file's
    with open(steps, encoding="utf-8") as handle:
        sources = json.load(handle)
    names = {"__name__": "__main__", "__builtins__": __builtins__}
    done = []
    for source in sources:
        done.append(run(source, names))
        with open(results, "w", encoding="utf-8") as handle:  # after each step, so a later crash keeps the earlier ones
            json.dump(done, handle)


if __name__ == "__main__":
    main()
