"""Loads one version of the project in this process: overlaid files, which errors the code raises itself, coverage,
and putting module-level state back after every case."""
import ast
import copy
import dataclasses
import importlib
import importlib.abc
import importlib.machinery
import inspect
import mmap
import os
import sys
import types
from pathlib import Path
from typing import Any

from .controls import guard
from .observe import CRASHES, LIMITS, WITH_TEXT, Encoder
from .sources import lines_of

MONITOR: Any = getattr(sys, "monitoring", None)
TOOL = 4
EASY = (int, float, str, bytes, bool, type(None), tuple, frozenset, type, types.FunctionType, types.ModuleType)
SETTINGS = (bool, int, float, str, type(None))
SMALL = 60
MANY_HITS = 400


def raise_ranges(tree: ast.AST) -> set[int]:
    """Lines that belong to a raise or assert statement: an error starting there is the code's own."""
    return {line for node in ast.walk(tree) if isinstance(node, (ast.Raise, ast.Assert))
            for line in lines_of(node)}


def nested_codes(code: types.CodeType) -> list[types.CodeType]:
    return [code, *(deep for const in code.co_consts if isinstance(const, types.CodeType)
                    for deep in nested_codes(const))]


@dataclasses.dataclass
class Compiled:
    """Changed code for a file, with the source its line numbers belong to."""
    code: types.CodeType
    source: str


class Loader(importlib.machinery.SourceFileLoader):
    def __init__(self, project: "Project", name: str, path: str) -> None:
        super().__init__(name, path)
        self.project = project

    def get_code(self, fullname: str) -> types.CodeType:
        return self.project.compile(self.path)


class Finder(importlib.abc.MetaPathFinder):
    def __init__(self, project: "Project") -> None:
        self.project = project

    def find_spec(self, fullname: str, path: Any, target: Any = None) -> Any:
        spec = importlib.machinery.PathFinder.find_spec(fullname, path, target)
        if spec and spec.origin and spec.origin.endswith(".py") and self.project.contains(spec.origin):
            spec.loader = Loader(self.project, fullname, spec.origin)
        return spec


class Coverage:
    """Which lines and branches of the watched code have run. Each place reports once, so it costs next to nothing."""

    def __init__(self) -> None:
        self.lines: set[int] = set()
        self.branches: set[tuple] = set()
        self.fresh = False
        self.recording: set[int] | None = None
        self.codes: list[types.CodeType] = []
        self.cases = 0
        self.hits: dict[tuple, int] = {}
        self.board: mmap.mmap | None = None  # shared with the caller, so that the record survives this process

    def ran(self, line: int) -> None:
        self.lines.add(line)
        self.fresh = True
        if self.board is not None and 64 + line // 8 < len(self.board):
            self.board[64 + line // 8] |= 1 << line % 8

    def watch(self, code: types.CodeType) -> None:
        self.codes = nested_codes(code)
        if not MONITOR:
            self.names = set(self.codes)
            return
        events = MONITOR.events
        left_right = hasattr(events, "BRANCH_LEFT")
        kinds = [events.BRANCH_LEFT, events.BRANCH_RIGHT] if left_right else [events.BRANCH]
        MONITOR.use_tool_id(TOOL, "oldnew")
        MONITOR.register_callback(TOOL, events.LINE, self.on_line)
        for kind in kinds:
            MONITOR.register_callback(TOOL, kind, self.on_side if left_right else self.on_branch)
        for each in self.codes:
            MONITOR.set_local_events(TOOL, each, events.LINE | sum(kinds))

    def on_line(self, code: types.CodeType, line: int) -> Any:
        if line not in self.lines:
            self.ran(line)
        if self.recording is None:
            return MONITOR.DISABLE
        self.recording.add(line)
        return None

    def on_side(self, code: types.CodeType, offset: int, to: int) -> Any:
        self.branches.add((code, offset, to))
        self.fresh = True
        return MONITOR.DISABLE

    def on_branch(self, code: types.CodeType, offset: int, to: int) -> Any:
        """Before Python 3.14 both ways of a branch are switched off together. One that has gone the same way many
        times is switched off too, and begin() switches everything on again now and then."""
        key = (code, offset)
        if (code, offset, to) not in self.branches:
            self.branches.add((code, offset, to))
            self.fresh = True
            self.hits[key] = self.hits.get(key, 0) + MANY_HITS // 2
        self.hits[key] = hits = self.hits[key] + 1
        return MONITOR.DISABLE if hits > MANY_HITS else None

    def trace(self, frame: types.FrameType, event: str, arg: Any) -> Any:
        """Python 3.11 has no monitoring; a trace function sees the same lines and jumps, slowly."""
        if frame.f_code not in self.names:
            return None
        previous = [0]

        def local(frame: types.FrameType, event: str, arg: Any) -> Any:
            if event == "line":
                self.on_line_traced(frame.f_code, previous[0], frame.f_lineno)
                previous[0] = frame.f_lineno
            return local
        return local

    def on_line_traced(self, code: types.CodeType, before: int, line: int) -> None:
        if line not in self.lines:
            self.ran(line)
        if (code, before, line) not in self.branches:
            self.branches.add((code, before, line))
            self.fresh = True
        if self.recording is not None:
            self.recording.add(line)

    def begin(self) -> None:
        self.fresh = False
        self.cases += 1
        if MONITOR and self.cases % 2000 == 0:
            self.hits = {key: MANY_HITS // 2 for key in self.hits}
            MONITOR.restart_events()
        if not MONITOR and self.codes and (self.cases < 4000 or self.cases % 10 == 0 or self.recording is not None):
            sys.settrace(self.trace)

    def end(self) -> bool:
        if not MONITOR:
            sys.settrace(None)
        return self.fresh

    def record(self) -> None:
        """From now on collect every line that runs, also those seen before."""
        self.recording = set()
        if MONITOR:
            MONITOR.restart_events()

    def recorded(self) -> set[int]:
        found, self.recording = self.recording, None
        return found or set()

    def possible(self) -> set[int]:
        """Every line inside a function that could run."""
        return {line for code in self.codes if code.co_flags & inspect.CO_OPTIMIZED
                for _, _, line in code.co_lines() if line and line != code.co_firstlineno}


class Project:
    def __init__(self, root: str, module: str, overlay: dict[str, Any], *, watch: bool = False,
                 every_word: bool = False, error_text: bool = True) -> None:
        self.root = os.path.realpath(root)
        self.name, self.watched, self.every_word, self.with_text = module, watch, every_word, error_text
        self.overlay = {os.path.join(self.root, path): text for path, text in overlay.items()}
        self.raises: dict[str, set[int]] = {}
        self.compiled: dict[str, types.CodeType] = {}
        self.coverage = Coverage()
        self.owned: dict[type, bool] = {}
        self.limit = False
        self.module: types.ModuleType  # there after load()
        self.state: list[tuple] = []

    def contains(self, path: str) -> bool:
        return path.startswith(self.root + os.sep) and "site-packages" not in path

    def compile(self, path: str) -> types.CodeType:
        source = self.overlay.get(path)
        if source is None:
            source = Path(path).read_bytes()
        ready = isinstance(source, Compiled)
        code = source.code if ready else compile(source, path, "exec", dont_inherit=True)
        self.raises[path] = raise_ranges(ast.parse(source.source if ready else source))
        guard.project_files.add(path)
        self.compiled[path] = code
        return code

    def load(self) -> types.ModuleType:
        """Imports the module under test the way the project itself would."""
        sys.dont_write_bytecode = True
        sys.path[:] = [self.root, *(p for p in sys.path if p not in ("", self.root))]
        top = {entry.name.removesuffix(".py") for entry in Path(self.root).iterdir()
               if entry.suffix == ".py" or (entry / "__init__.py").is_file()}
        for name in [n for n in sys.modules if n.split(".")[0] in top and n.split(".")[0] != "oldnew"]:
            del sys.modules[name]
        sys.meta_path.insert(0, Finder(self))
        importlib.invalidate_caches()
        self.module = importlib.import_module(self.name)
        if self.watched:
            self.coverage.watch(self.compiled[str(self.module.__file__)])
        self.remember_state()
        return self.module

    def owns(self, kind: type) -> bool:
        known = self.owned.get(kind)
        if known is None:
            module = sys.modules.get(kind.__module__)
            path = getattr(module, "__file__", None) or ""
            known = self.owned[kind] = bool(path) and self.contains(os.path.realpath(path))
        return known

    def error_text(self, error: BaseException, encoder: Encoder) -> str:
        if isinstance(error, LIMITS):
            self.limit = True
            return f"limit {type(error).__name__}"
        name = type(error).__qualname__
        if not self.with_text:
            return "crash" if isinstance(error, CRASHES) else name
        if self.every_word or isinstance(error, WITH_TEXT) or self.raised_here(error):
            return f"{name}{encoder.text(error.args)}" + (encoder.text(error) if self.owns(type(error)) else "")
        return "crash" if isinstance(error, CRASHES) else name

    def raised_here(self, error: BaseException) -> bool:
        trace = error.__traceback__
        if trace is None:
            return False
        while trace.tb_next:
            trace = trace.tb_next
        return trace.tb_lineno in self.raises.get(trace.tb_frame.f_code.co_filename, ())

    def remember_state(self) -> None:
        """Notes what module-level state could change, so that every case starts from the same place."""
        self.caches = []
        for module in [m for m in list(sys.modules.values()) if self.contains(getattr(m, "__file__", None) or "")]:
            space = vars(module)
            changed_names = self.global_names(module)
            for name, value in list(space.items()):
                if name in changed_names or (module is self.module and type(value) in SETTINGS and name[:1] != "_"):
                    self.state.append((name, space, value, None))
                self.remember(name, value)
                if isinstance(value, type) and value.__module__ == module.__name__:
                    for inner_name, inner in list(vars(value).items()):
                        self.remember(inner_name, inner)

    def global_names(self, module: types.ModuleType) -> set[str]:
        path = str(module.__file__)
        source = self.overlay.get(path)
        if isinstance(source, Compiled):
            source = source.source
        tree = ast.parse(source if source is not None else Path(path).read_bytes())
        return {name for node in ast.walk(tree) if isinstance(node, ast.Global) for name in node.names}

    def remember(self, name: str, value: Any) -> None:
        if name.startswith("__") or isinstance(value, EASY):
            return
        clear = getattr(value, "cache_clear", None)
        if callable(clear):
            self.caches.append(clear)
        elif isinstance(value, (list, dict, set, bytearray)) or hasattr(value, "popleft"):
            self.state.append((name, None, value, copy.copy(value)))
        elif self.owns(type(value)) and isinstance(getattr(value, "__dict__", None), dict):
            self.state.append((name, None, value.__dict__, dict(value.__dict__)))
            for inner in value.__dict__.values():
                if isinstance(inner, (list, dict, set)):
                    self.state.append((name, None, inner, copy.copy(inner)))

    def restore_state(self) -> None:
        for clear in self.caches:
            clear()
        for name, space, value, saved in self.state:
            if space is not None:
                space[name] = value
            elif len(value) != len(saved) or (len(value) <= SMALL and not same(value, saved)):
                if isinstance(value, (dict, set)):
                    value.clear()
                    value.update(saved)
                elif isinstance(value, (list, bytearray)):
                    value[:] = saved
                else:
                    value.clear()
                    value.extend(saved)


def same(value: Any, saved: Any) -> bool:
    try:
        return bool(value == saved)
    except (TypeError, ValueError):
        return False
