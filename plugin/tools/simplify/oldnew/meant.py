"""Whether an input is one the code seems to be meant for.

A difference on an input nobody would pass, such as a list for a file name, is worth a line in the report and no more:
treating it like a real one would turn away nearly every correct rewrite and hide the differences that matter.
"""
from collections.abc import Callable

from .plan import Operation, Param, Plan
from .recipes import SEQUENCES, step_inputs, walk, with_inputs

# MAYBE: the code would take it, but another kind of value fits its use just as well, so an error for a wrong type or a
# used-up iterator says little.
UNUSUAL, MAYBE, LIKELY, SURE = 0, 1, 2, 3
TEXTUAL = ("str", "match", "chars", "json")
LISTS = {"list": ("list",), "vtuple": ("tuple",), "iter": ("iter",), "set": ("set", "fset"), "fset": ("set", "fset")}
VALUES = {"int": (int,), "float": (int, float, complex), "bytes": (bytes,), "bool": (bool,), "none": (type(None),)}
MADE_ITERATOR = ("made", "iterator")
PLAIN = ("or", (("str",), ("float",), ("bytes",), ("bool",), ("none",)))
Named = tuple[tuple[str, tuple], ...]


def fits(shape: tuple, recipe: tuple, exact: bool) -> bool:
    """`exact` for shapes from an annotation; otherwise a tuple passes for a list and any constant for a known one."""
    want, have = shape[0], recipe[0]
    value = recipe[1] if have == "v" else None
    if want in ("any", "same") or have == "var":
        return True
    if want == "or":
        return any(fits(part, recipe, exact) for part in shape[1])
    if have == "times":
        return fits(shape, recipe[1], exact)
    if want in ("tuple", "dict", "record", *LISTS):
        return fits_inside(shape, recipe, exact)
    if want == "pick":
        return any(recipe == option if exact or option[0] != "v" else have == "v" and type(value) is type(option[1])
                   for option in shape[1] if option)
    if want == "object":
        return have in ("new", "ref", "made") and recipe[1].removeprefix(":").split(".")[0] == shape[1] or \
            have == "ref" and recipe[1].startswith(":")
    if want == "std":
        return have in ("new", "ref") and not recipe[1].startswith(":")
    if want == "str" and have == "path":  # the name of a file is text
        return True
    if want == "path":
        return have in ("path", "new") or type(value) is str
    return have == want if want in ("file", "fn") else have == "v" and type(value) in (
        VALUES.get(want) or ((str,) if want in TEXTUAL else ()))


def fits_inside(shape: tuple, recipe: tuple, exact: bool) -> bool:
    """`fits` for shapes that hold others."""
    want, have = shape[0], recipe[0]
    if want in LISTS:
        good = LISTS[want] + (("tuple",) if want == "list" and not exact else ())
        return (have == "nest" and holds_lists(shape[1])) or (recipe == MADE_ITERATOR and want == "iter") or (
            have in good and all(fits(shape[1], item, exact) for item in recipe[1]))
    if want == "tuple":
        return have == "tuple" and len(recipe[1]) == len(shape[1]) and all(
            fits(part, item, exact) for part, item in zip(shape[1], recipe[1], strict=True))
    if have != "dict":
        return False
    if want == "dict":
        return all(fits(shape[1], key, exact) and fits(shape[2], item, exact) for key, item in recipe[1])
    known = dict(shape[1])
    return all(key[0] == "v" and fits(known.get(key[1], ("any",)), item, exact) for key, item in recipe[1])


def closed(shape: tuple) -> tuple:
    """The shape with plain values only for fields of a dict or record that nothing in the code asks more of."""
    if shape[0] == "record":
        return "record", tuple((key, field(inner)) for key, inner in shape[1])
    if shape[0] == "dict":
        return "dict", shape[1], field(shape[2])
    if shape[0] in ("or", "tuple"):
        return shape[0], tuple(map(closed, shape[1]))
    return (shape[0], closed(shape[1])) if shape[0] in LISTS else shape


def field(shape: tuple) -> tuple:
    return PLAIN if shape[0] in ("any", "same") else closed(shape)


def holds_lists(shape: tuple) -> bool:
    """Whether lists may go on inside each other, as far down as `nested(...)` takes them."""
    if shape[0] == "or":
        return any(holds_lists(part) for part in shape[1])
    return shape[0] in ("any", "same") or (shape[0] in LISTS and holds_lists(shape[1]))


def says_all(shape: tuple) -> bool:
    """Whether a shape leaves nothing open: not the type of the items in a list, nor what a callback returns."""
    if shape[0] in ("any", "same", "fn"):
        return False
    if shape[0] == "record":
        return all(says_all(inner) for _, inner in shape[1])
    if shape[0] in ("pick", "object", "std", "match", "chars"):
        return True
    return all(says_all(part) for parts in shape[1:] for part in (parts if isinstance(parts[0], tuple) else (parts,)))


def skeleton(recipe: tuple) -> object:
    """The types in a recipe without its values, to recognise what the project's own tests pass."""
    kind = recipe[0]
    if kind == "v":
        return type(recipe[1]).__name__
    if kind in SEQUENCES:
        return kind, frozenset(skeleton(item) for item in recipe[1])
    if kind == "dict":
        return kind, frozenset((skeleton(key), skeleton(value)) for key, value in recipe[1])
    return kind, recipe[1] if kind in ("new", "ref") else ""


def has_nan(recipe: tuple) -> bool:
    return any(part[0] == "v" and part[1] != part[1] for part in walk(recipe))


def bound(params: list[Param], args: tuple, kwargs: Named) -> list[tuple[Param, tuple]] | None:
    """Which parameter gets which input; None when the call does not fit the signature."""
    places = [p for p in params if p.kind == "positional"]
    rest = next((p for p in params if p.kind == "rest"), None)
    options = next((p for p in params if p.kind == "options"), None)
    found: list[tuple[Param, tuple]] = []
    for n, value in enumerate(args):
        place = places[n] if n < len(places) else rest
        if place is None:
            return None
        found.append((place, value))
    named = {p.name: p for p in [*(options.inner if options else ()), *params]}
    for name, value in kwargs:
        place = named.get(name, options)
        if place is None:
            return None
        found.append((place, value))
    given = {p.name for p, _ in found}
    return found if all(p.name in given for p in params if p.required) else None


class Meant:
    def __init__(self, plan: Plan, seeds: list[tuple]) -> None:
        self.operations: dict[str, Operation] = dict(plan.functions)
        for kind in plan.classes.values():
            for maker in kind.constructors:
                self.operations[f"{kind.name}.{maker.name}".rstrip(".")] = maker
            for operation in kind.operations:
                self.operations[f"{kind.name}.{operation.name}"] = operation
        self.shown: set[tuple] = set()
        for case in seeds:
            for target, args, kwargs in self.calls(case):
                operation = self.operations.get(target)
                for param, value in operation and bound(operation.params, args, kwargs) or ():
                    self.shown.add((target, param.name, skeleton(value)))

    def calls(self, case: tuple) -> list[tuple[str, tuple, Named]]:
        found, owners = [], []
        for step in case:
            if step[0] == "call":
                owners.append(step[1].split(".")[0])
                if step[1][0] not in "!=":
                    found.append((step[1], step[2], step[3]))
            else:
                owners.append("")
                found.append((f"{owners[step[1]]}.{step[2]}", step[3], step[4]))
        return found

    def grade(self, case: tuple) -> int:
        """The least certain input decides. Results of earlier steps must have been put in for ("var", n) before."""
        return min((self.call(*call) for call in self.calls(case)), default=SURE)

    def call(self, target: str, args: tuple, kwargs: Named) -> int:
        operation = self.operations.get(target)
        if operation is None:
            return LIKELY
        pairs = bound(operation.params, args, kwargs)
        if pairs is None:
            return UNUSUAL
        return min((self.input(target, param, value) for param, value in pairs), default=SURE)

    def input(self, target: str, param: Param, recipe: tuple) -> int:
        inner = self.call(recipe[1][1:], recipe[2], recipe[3]) if recipe[0] == "new" and recipe[1][0] == ":" else SURE
        if (target, param.name, skeleton(recipe)) in self.shown and not has_nan(recipe):
            return inner
        if param.annotated is not None:
            return min(inner, SURE if says_all(param.annotated) else LIKELY) if fits(param.annotated, recipe, True) \
                else UNUSUAL
        if has_nan(recipe):  # nearly every comparison written the other way round differs here
            return UNUSUAL
        if not param.evidence and any(part[0] in ("new", "ref", "made", "var") for part in walk(recipe)):
            return UNUSUAL
        likely = not param.evidence or recipe == param.default or any(
            fits(shape, recipe, False) for shape in param.evidence)
        return min(inner, MAYBE if self.doubtful(param, recipe) else LIKELY) if likely else UNUSUAL

    def doubtful(self, param: Param, recipe: tuple) -> bool:
        """A one-shot iterator, a float where whole numbers fit too, or a collection where nothing asks for one."""
        if not param.evidence:
            return recipe[0] != "v"
        if recipe != param.default and not any(fits(closed(shape), recipe, False) for shape in param.evidence):
            return True
        kinds = {shape[0] for shape in param.evidence}
        return (recipe[0] == "iter" or recipe == MADE_ITERATOR) and len(kinds) > 1 or (
            recipe[0] == "v" and type(recipe[1]) is float and "int" in kinds)

    def mended(self, case: tuple, resolved: tuple, make: Callable[[Param, str], tuple]) -> tuple:
        """The case with fitting values from `make` for the inputs that do not fit, the same one for each repeat."""
        steps, owners, instead = [], [], {}
        for step, known in zip(case, resolved, strict=True):
            owners.append(step[1].split(".")[0] if step[0] == "call" else "")
            target = step[1] if step[0] == "call" else f"{owners[step[1]]}.{step[2]}"
            operation, inputs = self.operations.get(target), step_inputs(step)
            for place, (param, value) in enumerate(operation and bound(operation.params, *known[-2:]) or ()):
                if self.input(target, param, value) == UNUSUAL:
                    if value not in instead or self.input(target, param, instead[value]) == UNUSUAL:
                        instead[value] = make(param, target)
                    inputs[place] = instead[value]
            steps.append(with_inputs(step, inputs))
        return tuple(steps)

    def counts(self, case: tuple, what: str, texts: tuple[str, str]) -> bool:
        """Whether a difference with these two answers matters. An error the old code raises itself for a wrong type is
        something it promises, whatever the input."""
        if texts[0].startswith("raises TypeError"):
            return True
        grade = self.grade(case)
        if grade == MAYBE:
            return "raises crash" not in texts and not what.startswith("arguments")
        return grade == SURE or (grade == LIKELY and texts[0] != "raises crash")
