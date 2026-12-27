"""Compares two versions of a command line program from the outside, in whatever language they are written."""
import shlex
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

import simplify_js
import simplify_rank
from simplify_compare import CannotRun, Options, Workspace, changed, side


def check(old: str, new: str, template: str, options: Options, note: Callable[[str], None],
          progress: Callable[[str], None]) -> dict:
    command = shlex.split(template)
    if not any("{program}" in part for part in command):
        raise CannotRun("--run needs {program} where the file goes, for example --run \"python3 {program}\"")
    with tempfile.TemporaryDirectory(prefix="simplify-old-") as a, tempfile.TemporaryDirectory(prefix="simplify-new-") as b:
        before, after = side(old, Path(a)), side(new, Path(b))
        if before.path is None or after.path is None:
            raise CannotRun("--run compares two files; give the program itself, for example HEAD~1:tool.py tool.py")
        whole = before.path == after.path and before.root != after.root
        with Workspace(before.root, options, note, new_root=after.root if whole else None) as space:
            if not whole:
                shutil.copytree(space.area / "old", space.area / "new")
                shutil.copyfile(after.root / after.path, space.area / "new" / before.path)
            shutil.copymode(before.root / before.path, space.area / "old" / before.path)
            shutil.copymode(after.root / after.path, space.area / "new" / before.path)
            job = {**space.settings(), "command": command, "old": {"root": "old", "path": before.path},
                   "new": {"root": "new", "path": before.path}, "path": before.path, "programs": True,
                   "sandboxed": options.sandbox}
            text = (before.root / before.path).read_text(encoding="utf-8", errors="replace")
            if Path(before.path).suffix in simplify_rank.SCRIPT:
                job["faults"] = simplify_js.faults(text, set(simplify_js.definitions(text)),
                                                   Path(before.path).suffix in (".ts", ".mts"), options.mutants, options.seed)
            progress(f"{before.path}: about {options.seconds:.0f} s")
            if not changed(before.path, text, (after.root / after.path).read_text(encoding="utf-8", errors="replace")):
                note("Both files hold the same code.")
            return space.answer(job, [space.python, "engine/oldnew_engine.py"])
