"""Makes cases: inputs of the shapes the plan suggests, changed copies of cases that reached new code, and sequences of
calls that share a small set of values. Learns from the outcome which shapes a parameter really takes."""
import json
import random
import re
import string
from typing import Any

from .infer import ANY, STR
from .plan import ClassPlan, Operation, Param, Plan
from .recipes import (
    FN_KINDS,
    SCALARS,
    SEQUENCES,
    children,
    drop_step,
    renumber_step,
    step_inputs,
    uses,
    walk,
    with_children,
    with_inputs,
)

PARSER = vars(re)["_parser"]
INTS = (0, 1, -1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 15, 16, 17, 20, 24, 28, 29, 30, 31, 32, 33, 59, 60, 63, 64,
        65, 99, 100, 101, 127, 128, 255, 256, 365, 366, 999, 1000, 1024, -2, -3, -5, -10, -100)
HUGE = (2**31 - 1, 2**31, 2**32, 2**53, 2**53 + 1, 2**63, 10**18, 10**25, -2**31, -2**63)
FLOATS = (0.0, -0.0, 0.5, 1.0, -1.0, 1.5, 2.5, -2.5, 0.1, 0.2, 0.3, 0.7, 1 / 3, 1e-9, 99.995)
ODD_FLOATS = (1e16, 1e22, 1e308, 5e-324, float("inf"), float("-inf"), float("nan"))
STUCK = 0.35  # how much less likely a choice becomes each time it leads to a case that never ends
WORDS = ("a", "b", "ab", "abc", "foo", "bar", "Hello", "WORLD", "x1", "a_b", "a-b", "a.b", "0", "1", "42", "-1", "3.14",
         "007", "true", "None", "foo bar", "foo-bar", "one--two", "end.", "it's", '"', "'", "\\", "\\n", "a=b", "k: v", "/a/b", "../x", "a@b.c", "#x",
         "[x]", "{x}", "%s", "$x", "*", "?")
ODD = ("é", "ß", "ẞ", "İ", "ı", "ﬁ", "中", "😀", "e\u0301", "\xa0", "\u2028", "\u2003", "\x00", "\x0b", "\x0c", "\x1c",
       "\x85", "\r", "\ufeff", "²", "٣", "Ⅷ", "\ud800", "ǅ", "σς")
ALPHABETS = ("ab", "abc ", string.ascii_letters, string.digits, " \t\n", string.punctuation, "01", "aA ", "a\n ",
             string.ascii_lowercase + " ", "()[]{}", ",;: a", "\"'\\a ", "+-*/.0123456789")
STANDARD = {
    "Decimal": ("decimal:Decimal", (("0",), ("1.10",), ("-3.5",), ("1E+3",), ("0.005",), ("NaN",), ("123456.789",))),
    "Fraction": ("fractions:Fraction", ((1, 3), (0, 1), (-7, 2), (22, 7))),
    "UUID": ("uuid:UUID", (("12345678123456781234567812345678",), ("00000000000000000000000000000000",))),
    "Pattern": ("re:compile", (("a+",), ("",), (r"(\w)(\d)?",), (r"\s+",), ("[a-c]",))),
}

ODD_DIGITS = "\u0663\uff15\u00b2"  # digits to str.isdigit(), but not to [0-9], and not all of them to int()


class Generator:
    def __init__(self, plan: Plan, literals: dict[type, list], seeds: list[tuple], seed: int,
                 wanted: set[str]) -> None:
        self.plan, self.literals, self.random = plan, literals, random.Random(seed)
        self.corpus: list[tuple] = list(seeds)
        self.favour = {name: 1.0 for name in plan.functions if name in wanted}
        self.class_favour = {name: 1.0 for name in plan.classes if name in wanted}
        self.helpers = [name for name in plan.functions if name not in wanted]
        self.wanted = wanted
        self.weights: dict[str, list[float]] = {}
        self.huge: dict[str, float] = {}
        self.pool: dict[tuple, list[tuple]] = {}
        self.chosen: list[tuple[str, int]] = []
        self.makers: dict[str, list[tuple]] = {name: [] for name in plan.classes}
        strings = [s for s in literals.get(str, []) if isinstance(s, str)]
        self.words = strings or list(WORDS[:4])
        self.letters = "".join(sorted({c for s in strings if len(s) < 8 for c in s})) or "ab"
        self.marks = [s for s in strings if 0 < len(s) < 4 and not s.isalnum() and s.strip()]
        self.pairs = [pair for pair in ("[]", "()", "{}", "<>") if all(c in self.letters for c in pair)]
        self.scale = 1
        self.named: dict[str, list[tuple]] = {}  # what each parameter name got in this case, for calls that must agree
        self.meeting = 0.5 if plan.stateful else 0.25
        self.crowd = 0  # when set, each parameter gets only this many different values in a case
        self.raising = [f"raise {name}" for name in plan.errors]

    # ---- choosing

    def weighted(self, key: str, weights: list[float]) -> int:
        known = self.weights.setdefault(key, list(weights))
        index = self.random.choices(range(len(known)), known)[0]
        self.chosen.append((key, index))
        return index

    def learn(self, chosen: list[tuple[str, int]], outcome: str) -> None:
        """Crashes with a wrong-type error make the shapes used less likely, everything else a little more."""
        crashed, stuck = "c" in outcome, "l" in outcome
        for key, index in chosen:
            if key.startswith("huge "):
                self.huge[key] = max(self.huge[key] * (STUCK if stuck else 1.0), 0.0005)
                continue
            weights = self.weights[key]
            if stuck:
                weights[index] = max(weights[index] * 0.8, 0.02)
            else:
                weights[index] = max(weights[index] * 0.93, 0.02) if crashed else min(weights[index] * 1.03, 12.0)

    # ---- values

    def value(self, shape: tuple, depth: int = 0, key: str = "") -> tuple:
        """A recipe of this shape, often one already used in this case, so that values meet each other again."""
        known = self.pool.get(shape)
        if known and self.random.random() < 0.35:
            return self.random.choice(known)
        found = getattr(self, "make_" + shape[0])(shape, depth, key)
        if len(self.pool.setdefault(shape, [])) < 6:
            self.pool[shape].append(found)
        return found

    def make_int(self, shape: tuple, depth: int, key: str) -> tuple:
        roll, rng = self.random.random(), self.random
        chance = self.huge.setdefault(f"huge {key}", 0.04)
        if roll < chance:
            self.chosen.append((f"huge {key}", 0))
            return ("v", rng.choice(HUGE) + rng.choice((0, 0, 1, -1)))
        if roll < 0.25 and self.literals.get(int):
            near = [r[1] for r in self.pool.get(("int",), []) if r[0] == "v"] if rng.random() < 0.3 else []
            return ("v", rng.choice(self.literals[int]) + rng.choice((0, 0, 0, 1, -1)) + (rng.choice(near) if near else 0))
        if roll < 0.4:
            sized = [r for recipes in self.pool.values() for r in recipes if r[0] in SEQUENCES or
                     (r[0] == "v" and isinstance(r[1], (str, bytes)))]
            if sized:
                return ("v", len(rng.choice(sized)[1]) + rng.choice((0, 0, 1, -1, 2)))
        if roll < 0.7:
            return ("v", rng.randint(-1, 8))
        if roll < 0.9:
            return ("v", rng.choice(INTS))
        return ("v", rng.randint(-10, 10) if roll < 0.95 else rng.randint(-5000, 5000))

    def make_float(self, shape: tuple, depth: int, key: str) -> tuple:
        roll, rng = self.random.random(), self.random
        if rng.random() < self.huge.setdefault(f"huge float {key}", 0.1):
            self.chosen.append((f"huge float {key}", 0))
            return ("v", rng.choice(ODD_FLOATS))
        if roll < 0.3:
            return ("v", rng.choice(FLOATS))
        if roll < 0.45 and self.literals.get(float):
            return ("v", rng.choice(self.literals[float]) * rng.choice((1.0, 1.0, 0.5, -1.0, 2.0)))
        if roll < 0.6:
            return ("v", float(rng.randint(-5, 20)))
        if roll < 0.8:
            return ("v", rng.random())
        return ("v", round(rng.uniform(-100, 100), rng.randint(0, 3)) if roll < 0.95 else rng.uniform(-1e6, 1e6))

    def make_bool(self, shape: tuple, depth: int, key: str) -> tuple:
        return ("v", self.random.random() < 0.5)

    def make_none(self, shape: tuple, depth: int, key: str) -> tuple:
        return ("v", None)

    def text(self) -> str:
        roll, rng = self.random.random(), self.random
        if self.marks and rng.random() < 0.3:
            return self.lines()
        if roll < 0.06:
            return ""
        if roll < 0.2:
            return rng.choice(self.words)
        if roll < 0.45:
            glue = rng.choice(("", "", " ", "\n", rng.choice(self.words)))
            return glue.join(rng.choice(self.words if rng.random() < 0.6 else WORDS) for _ in range(rng.randint(1, 6)))
        if roll < 0.5 and self.plan.patterns:
            return rng.choice(("", " ", "\n")).join(self.fitting(rng.choice(self.plan.patterns))
                                                    for _ in range(rng.randint(1, 5)))
        if roll < 0.55:
            return "".join(rng.choices(self.letters + "ab ", k=rng.randint(1, 12)))
        return self.laid_out(roll) if roll < 0.9 else \
            "".join(rng.choices(rng.choice(ALPHABETS), k=rng.choice((1, 1, 2, 2, 3, 3, 4, 5, 6, 8, 12, 25, 70))))

    def laid_out(self, roll: float) -> str:
        """Lines, sentences and ranges: text with an order that code which reads it depends on."""
        rng = self.random
        if roll < 0.62:
            return "".join(rng.choice((rng.choice(ODD), "a", " ", "B")) for _ in range(rng.randint(1, 5)))
        if roll < 0.7:
            return self.lines()
        if roll < 0.77:
            lines = [" " * rng.choice((0, 0, 1, 2, 4)) + rng.choice(WORDS) for _ in range(rng.randint(1, 6))]
            return rng.choice(("\n", "\n", "\n\n", "\r\n")).join(lines) + rng.choice(("", "\n"))
        if roll < 0.85:
            return " ".join(rng.choice(WORDS) for _ in range(rng.randint(2, 14)))
        marks = [c for c in self.letters if not c.isalnum()] or list("-,. ")
        numbers = [n for n in self.literals.get(int, []) if n >= 0] or [10]
        if rng.random() < 0.35:  # two numbers that are as far apart as a number in the code
            low = rng.randint(0, 9)
            return f"{low}{rng.choice(marks)}{low + rng.choice(numbers) + rng.choice((-1, 0, 0, 1))}"
        return "".join(str(rng.randint(0, 12) if rng.random() < 0.85 else rng.choice(numbers) + rng.randint(0, 2))
                       + rng.choice(marks) for _ in range(rng.randint(1, 5)))[:None if rng.random() < 0.2 else -1]

    def lines(self) -> str:
        """Lines made of the marks the code looks for: [a], a = b, # a."""
        rng = self.random
        marks = self.marks or list(self.letters)
        if rng.random() < 0.5:
            marks = rng.sample(marks, min(len(marks), 3))
        return "\n".join(self.marked(marks) for _ in range(rng.randint(1, 5))) + rng.choice(("", "", "\n"))

    def marked(self, marks: list[str]) -> str:
        rng = self.random
        before, word = rng.choice(("", "", "", "", " ", "  ")), rng.choice(WORDS[:12])
        if self.pairs and rng.random() < 0.3:
            return word.join(rng.choice(self.pairs)).join((before, rng.choice(("", "", "", " "))))
        parts = [before, rng.choice(marks) if rng.random() < 0.25 else ""]
        for _ in range(rng.choice((0, 1, 1, 2, 2))):
            space = rng.choice(("", "", " "))
            parts += [space, rng.choice(self.words if rng.random() < 0.3 else WORDS[:12]), space,
                      rng.choice(marks) if rng.random() < 0.7 else ""]
        return "".join(parts)

    def make_str(self, shape: tuple, depth: int, key: str) -> tuple:
        known = [r[1] for r in self.pool.get(STR, []) if r[0] == "v" and isinstance(r[1], str)]
        if known and self.random.random() < 0.2:
            whole = self.random.choice(known)
            start = self.random.randint(0, len(whole))
            part = whole[start:self.random.randint(start, len(whole))]
            return ("v", self.random.choice((part, part + self.random.choice(known), whole + part, whole.swapcase())))
        return ("v", self.text())

    def make_chars(self, shape: tuple, depth: int, key: str) -> tuple:
        rng = self.random
        if rng.random() < 0.15:
            return self.make_str(shape, depth, key)
        others = rng.choice(("a", "ab", "aB ", "a.-", self.letters))
        return ("v", "".join(rng.choice(shape[1]) if rng.random() < 0.5 else rng.choice(others)
                             for _ in range(rng.choice((1, 2, 3, 4, 5, 6, 8, 12)))))

    def make_bytes(self, shape: tuple, depth: int, key: str) -> tuple:
        rng = self.random
        if rng.random() < 0.3 and self.literals.get(bytes):
            return ("v", rng.choice(self.literals[bytes]))
        if rng.random() < 0.3:
            return ("v", rng.randbytes(rng.randint(0, 9)))
        return ("v", self.text().encode("utf-8", "surrogatepass"))

    def make_match(self, shape: tuple, depth: int, key: str) -> tuple:
        if self.random.random() < 0.15:
            return self.make_str(shape, depth, key)
        found = ("v", self.fitting((shape[1], 0)))
        return self.tweak(found) if self.random.random() < 0.2 else found

    def fitting(self, pattern: tuple[str, int]) -> str:
        try:
            return self.matching(PARSER.parse(*pattern))
        except (re.error, ValueError, OverflowError):
            return self.random.choice(WORDS)

    def matching(self, parts: Any) -> str:
        """Text that the regular expression probably accepts."""
        rng, out = self.random, []
        for kind, what in parts:
            name = str(kind)
            if name == "LITERAL":
                out.append(chr(what))
            elif name == "NOT_LITERAL":
                out.append(rng.choice([c for c in "ab 1.\n" if ord(c) != what]))
            elif name == "ANY":
                out.append(rng.choice("ab 1.-"))
            elif name == "IN":
                out.append(self.from_set(what))
            elif name in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"):
                low, high, inner = what
                most = min(int(high), low + rng.choice((0, 1, 1, 2, 5)))
                out += [self.matching(inner) for _ in range(rng.randint(low, max(low, most)))]
            elif name == "SUBPATTERN":
                out.append(self.matching(what[-1]))
            elif name == "ATOMIC_GROUP":
                out.append(self.matching(what))
            elif name == "ASSERT" and rng.random() < 0.8:
                out.append(self.matching(what[1]))
            elif name == "BRANCH":
                out.append(self.matching(rng.choice(what[1])))
            elif name == "GROUPREF" and out:
                out.append(out[-1])
        return "".join(out)

    def from_set(self, parts: list) -> str:
        rng = self.random
        options = []
        for kind, what in parts:
            if str(kind) == "LITERAL":
                options.append(chr(what))
            elif str(kind) == "RANGE":
                odd = what == (48, 57) and rng.random() < 0.05
                options.append(rng.choice(ODD_DIGITS) if odd else chr(rng.randint(what[0], min(what[1], what[0] + 5000))))
            elif str(kind) == "CATEGORY":
                options.append(rng.choice({"CATEGORY_DIGIT": "0123456789" if rng.random() < 0.95 else ODD_DIGITS, "CATEGORY_SPACE": " \t\n",
                                           "CATEGORY_WORD": "abcXYZ019_", "CATEGORY_NOT_DIGIT": "ab -",
                                           "CATEGORY_NOT_SPACE": "ab1-", "CATEGORY_NOT_WORD": " -.!"}[str(what)]))
        if parts and str(parts[0][0]) == "NEGATE":
            return rng.choice([c for c in "ab1 .-_/\n" if c not in options] or ["~"])
        return rng.choice(options or ["a"])

    def length(self, depth: int) -> int:
        roll = self.random.random()
        if self.scale > 1 and depth == 0:
            return self.scale
        if depth > 2:
            return self.random.choice((0, 1, 1, 2))
        if roll > 0.95 and depth == 0:
            return self.random.randint(9, 40)
        return self.random.choice((0, 1, 1, 2, 2, 2, 3, 3, 3, 4, 5, 6, 8))

    def many(self, shape: tuple, depth: int, key: str) -> tuple:
        if shape == ANY:  # most callers fill a list with one kind of thing
            shape = self.random.choice((("int",), ("int",), STR, STR, ("float",), ANY, ("tuple", (STR, ("int",)))))
        elif shape[0] == "or" and self.random.random() < 0.7:
            shape = self.random.choice(shape[1])
        found = [self.value(shape, depth + 1, key) for _ in range(self.length(depth))]
        order = self.random.random()
        if order < 0.15 and all(r[0] == "v" and type(r[1]) in (int, str) for r in found):
            found = [("v", v) for v in sorted((r[1] for r in found), key=lambda v: (isinstance(v, str), v))]
        elif order < 0.25 and found:
            found += self.random.choices(found, k=2)
        return tuple(found)

    def make_list(self, shape: tuple, depth: int, key: str) -> tuple:
        if depth == 0 and shape[1] == ANY and self.random.random() < 0.004:
            return ("nest", self.random.choice((3, 30, 150)))
        return ("list", self.many(shape[1], depth, key))

    def make_vtuple(self, shape: tuple, depth: int, key: str) -> tuple:
        return ("tuple", self.many(shape[1], depth, key))

    def make_set(self, shape: tuple, depth: int, key: str) -> tuple:
        return (shape[0], self.many(shape[1], depth, key))

    make_fset = make_set

    def make_iter(self, shape: tuple, depth: int, key: str) -> tuple:
        return ("iter", self.many(shape[1], depth, key))

    def make_tuple(self, shape: tuple, depth: int, key: str) -> tuple:
        return ("tuple", tuple(self.value(part, depth + 1, key) for part in shape[1]))

    def make_dict(self, shape: tuple, depth: int, key: str) -> tuple:
        keys = shape[1] if shape[1] != ANY else self.random.choice((STR, STR, ("int",), ("tuple", (STR, ("int",)))))
        values = shape[2] if shape[2] != ANY else self.random.choice((("int",), STR, ANY, ("list", ANY)))
        return ("dict", tuple((self.value(keys, depth + 1, key), self.value(values, depth + 1, key))
                              for _ in range(self.length(depth))))

    def make_record(self, shape: tuple, depth: int, key: str) -> tuple:
        pairs = [(("v", name), self.value(inner, depth + 1, key)) for name, inner in shape[1]
                 if self.random.random() < 0.8]
        if self.random.random() < 0.15:
            pairs.append((self.make_str(STR, 0, key), self.make_any(ANY, depth + 1, key)))
        self.random.shuffle(pairs)
        return ("dict", tuple(pairs))

    def make_any(self, shape: tuple, depth: int, key: str) -> tuple:
        kinds = ["int", "str", "str", "float", "bool", "none"]
        if depth < 3:
            kinds += ["list", "vtuple", "dict", "list"]
        if depth == 0:
            kinds += ["set", "iter", "fn", "bytes"]
        kind = self.random.choice(kinds)
        inner = {"dict": (kind, STR, ANY), "bool": (kind,), "none": (kind,)}.get(
            kind, (kind, ANY) if kind in ("list", "vtuple", "set", "iter") else (kind,))
        return self.value(inner, depth, key)

    def make_same(self, shape: tuple, depth: int, key: str) -> tuple:
        """A type variable: one kind of value for the whole case."""
        kinds = self.pool.setdefault(("kind", *shape), [self.random.choice((("int",), ("int",), STR, STR, ("float",),
                                                                            ("tuple", (("int",), STR))))])
        return self.value(kinds[0], depth, key)

    def make_or(self, shape: tuple, depth: int, key: str) -> tuple:
        return self.value(self.random.choice(shape[1]), depth, key)

    def make_pick(self, shape: tuple, depth: int, key: str) -> tuple:
        options = [option for option in shape[1] if option]
        chosen = self.random.choice(options) if options else ("v", None)
        return self.tweak(chosen) if self.random.random() < 0.15 else chosen

    def make_fn(self, shape: tuple, depth: int, key: str) -> tuple:
        if self.raising and self.random.random() < 0.12:
            return ("fn", self.random.choice(self.raising))
        return ("fn", self.random.choice(FN_KINDS))

    def make_path(self, shape: tuple, depth: int, key: str) -> tuple:
        roll = self.random.random()
        if roll < 0.85:
            return ("path", "text", self.content(shape, depth, key))
        return ("path", "missing" if roll < 0.95 else "dir", "")

    def make_file(self, shape: tuple, depth: int, key: str) -> tuple:
        return ("file", self.content(shape, depth, key))

    def content(self, shape: tuple, depth: int, key: str) -> str:
        if len(shape) == 1 or self.random.random() < 0.15:
            return self.text()
        found = self.value(shape[1], depth + 1, key)
        return found[1] if found[0] == "v" and isinstance(found[1], str) else self.text()

    def make_json(self, shape: tuple, depth: int, key: str) -> tuple:
        def plain(recipe: tuple) -> Any:
            if recipe[0] == "dict":
                return {str(plain(k)): plain(v) for k, v in recipe[1]}
            if recipe[0] in SEQUENCES:
                return [plain(item) for item in recipe[1]]
            return recipe[1] if recipe[0] == "v" and isinstance(recipe[1], (int, float, str, type(None))) else None
        inner = shape[1] if len(shape) > 1 and self.random.random() < 0.85 else \
            self.random.choice((("dict", STR, ANY), ("list", ANY)))
        text = json.dumps(plain(self.value(inner, depth + 1, key)))
        return self.tweak(("v", text)) if self.random.random() < 0.15 else ("v", text)

    def make_std(self, shape: tuple, depth: int, key: str) -> tuple:
        rng, name = self.random, shape[1]
        if name in STANDARD:
            ref, options = STANDARD[name]
            return ("new", ref, tuple(("v", part) for part in rng.choice(options)), ())
        if name.endswith("Path"):
            return ("new", "pathlib:Path", (self.make_path(("path", *shape[2:]), depth, key),), ())
        if name == "timedelta":
            unit = rng.choice(("days", "seconds", "minutes", "hours", "microseconds"))
            return ("new", "datetime:timedelta", (), ((unit, ("v", rng.choice(INTS))),))
        day = (rng.choice((1970, 1999, 2000, 2020, 2023, 2024, 1900, 9999, 1)), rng.randint(1, 12),
               rng.choice((1, 2, 15, 28, 28, 27)))
        if rng.random() < 0.25:
            day = rng.choice(((2024, 2, 29), (2023, 12, 31), (2024, 1, 31), (2000, 2, 29), (2024, 3, 31)))
        if name == "date":
            return ("new", "datetime:date", tuple(("v", part) for part in day), ())
        time = (rng.choice((0, 12, 23, 7)), rng.choice((0, 30, 59)), rng.choice((0, 1, 59)), rng.choice((0, 0, 999999)))
        zone = (("tzinfo", ("ref", "datetime:UTC")),) if rng.random() < 0.3 else ()
        return ("new", "datetime:datetime", tuple(("v", part) for part in (*day, *time)), zone)

    def make_object(self, shape: tuple, depth: int, key: str) -> tuple:
        plan = self.plan.classes.get(shape[1])
        if plan is None or depth > 3 or not plan.constructors:
            return ("v", None)
        known = self.makers[plan.name]
        if known and self.random.random() < 0.4:
            return self.random.choice(known)
        maker = self.random.choice(plan.constructors)
        if maker.name.startswith("="):
            return ("ref", f":{maker.name[1:]}")
        args, kwargs = self.arguments(maker.params, f"{plan.name}.{maker.name}", depth + 1)
        return ("new", f":{plan.name}{'.' if maker.name else ''}{maker.name}", args, kwargs)

    # ---- calls

    def argument(self, param: Param, key: str, depth: int = 0) -> tuple:
        path = f"{key}({param.name})"
        named = self.named.setdefault(param.name, [])
        roll = self.random.random()
        if self.crowd and len(named) >= self.crowd and roll < 0.95:
            return self.random.choice(named)
        if roll < 0.03:
            return self.make_any(ANY, 0, path)
        if named and not self.crowd and roll < self.meeting:
            return self.random.choice(named)
        index = self.weighted(path, [weight for weight, _ in param.shapes])
        found = self.value(param.shapes[index][1], depth, path)
        named.append(found)
        return found

    def arguments(self, params: list[Param], key: str, depth: int = 0) -> tuple[tuple, tuple]:
        args, kwargs, by_place = [], [], True
        for param in params:
            if param.kind == "positional":
                if not param.required and self.random.random() < 0.5:
                    by_place = False
                    continue
                value = self.argument(param, key, depth)
                args.append(value) if by_place else kwargs.append((param.name, value))
            elif param.kind == "rest" and by_place:
                args += [self.argument(param, key, depth) for _ in range(self.random.choice((0, 1, 1, 2, 3)))]
            elif param.kind == "keyword" and (param.required or self.random.random() < 0.5):
                kwargs.append((param.name, self.argument(param, key, depth)))
            elif param.kind == "options":
                taken = {name for name, _ in kwargs}
                for inner in param.inner:
                    if inner.name not in taken and self.random.random() < 0.3:
                        kwargs.append((inner.name, self.argument(inner, key, depth)))
                if not param.inner and self.random.random() < 0.5:
                    kwargs += [(name, self.argument(param, key, 1)) for name in
                               self.random.sample(("a", "b", "name", "value"), self.random.randint(1, 2))
                               if name not in taken]
        if len(args) > 1 and depth == 0 and self.random.random() < 0.5:
            self.look_up(args)
        return tuple(args), tuple(kwargs)

    def look_up(self, args: list[tuple]) -> None:
        """Lets the plain values after a mapping be keys that are in it, one level deeper for each."""
        inner = next((arg for arg in args if arg[0] == "dict" and arg[1]), None)
        for place in range(args.index(inner) + 1 if inner else 0, len(args)):
            if inner is None or inner[0] != "dict" or not inner[1]:
                return
            if args[place][0] == "v":
                args[place], inner = self.random.choice(inner[1])

    def feed(self, step: tuple, results: int) -> tuple:
        """Sometimes hands the result of an earlier step to this one."""
        inputs = step_inputs(step)
        if not results or not inputs or self.random.random() > 0.2:
            return step
        inputs[self.random.randrange(len(inputs))] = ("var", self.random.randrange(results))
        return with_inputs(step, inputs)

    def call(self, name: str) -> tuple:
        args, kwargs = self.arguments(self.plan.functions[name].params, name)
        return ("call", name, args, kwargs)

    def constructed(self, plan: ClassPlan) -> tuple:
        recipe = self.make_object(("object", plan.name), 0, "")
        if recipe[0] == "ref":
            return ("call", f"={recipe[1][1:]}", (), ())
        return ("call", recipe[1][1:], recipe[2], recipe[3])

    def operation(self, plan: ClassPlan, owner: int) -> tuple:
        picked: Operation = plan.operations[self.weighted(f"ops {plan.name}", [
            3.0 if f"{plan.name}.{op.name}" in self.wanted else 1.0 if not op.name.startswith("set ")
            else 1.0 if f"{plan.name}.{op.name[4:]}" in self.wanted else 0.3 for op in plan.operations])]
        return self.applied(plan, picked, owner)

    def applied(self, plan: ClassPlan, picked: Operation, owner: int) -> tuple:
        args, kwargs = self.arguments(picked.params, f"{plan.name}.{picked.name}")
        return ("op", owner, picked.name, args, kwargs)

    def class_case(self, plan: ClassPlan) -> tuple:
        rng = self.random
        steps = [self.constructed(plan)]
        if rng.random() < 0.2:
            room = [recipe[1] for recipe in step_inputs(steps[0]) if recipe[0] == "v" and recipe[1] in range(1, 7)]
            return (*steps, *self.filled(plan, room), *self.questions(plan))
        owners = [0]
        if rng.random() < 0.15:
            steps.append(self.constructed(plan))
            owners.append(1)
        count = rng.choice((1, 2, 2, 3, 3, 4, 4, 5, 6, 8, 10)) if rng.random() < 0.93 else rng.randint(10, 40)
        for _ in range((count + 3 * bool(self.crowd)) if plan.operations else 0):
            if rng.random() < (0.1 if self.crowd else 0.03):
                steps.append(self.world_step())
            steps.append(self.feed(self.operation(plan, rng.choice(owners)), len(steps)))
        if rng.random() < 0.5:
            steps += self.questions(plan)
        return tuple(steps)

    def filled(self, plan: ClassPlan, room: list[int]) -> list[tuple]:
        """Fills the object with a few different things, touches some of them, then adds more: what a full cache drops
        or what stands first in a queue depends on all three. `room` has the numbers the object was made with."""
        rng = self.random
        taking = [op for op in plan.operations if any(param.required for param in op.params)]
        if not taking:
            return [self.operation(plan, 0) for _ in range(4)] if plan.operations else []
        step = self.applied(plan, rng.choice(taking), 0)  # what fills is seldom the operation that was rewritten
        inputs = step_inputs(step)
        count = int(rng.choice(room)) if room and rng.random() < 0.7 else rng.randint(1, 5)
        fill = [with_inputs(step, [numbered(recipe, n) for recipe in inputs]) for n in range(count + 2)]
        between = []
        for _ in range(rng.choice((1, 1, 2, 3))):
            other = self.operation(plan, 0)
            given = step_inputs(other)
            if given and rng.random() < 0.8:
                given[0] = step_inputs(rng.choice(fill[:count]))[0]
                other = with_inputs(other, given)
            between.append(other)
        return [*fill[:count], *between, *fill[count:count + rng.randint(1, 2)], *self.asked(plan, fill[:count])]

    def asked(self, plan: ClassPlan, fill: list[tuple]) -> list[tuple]:
        """The same question about each thing that was put in."""
        able = [op for op in plan.operations if sum(param.required for param in op.params) == 1
                and not op.name.startswith("set ")]
        if not able or self.random.random() < 0.3:
            return []
        question = self.applied(plan, self.random.choice(able), 0)
        rest = step_inputs(question)[1:]
        return [with_inputs(question, [step_inputs(step)[0], *rest]) for step in fill]

    def questions(self, plan: ClassPlan) -> list[tuple]:
        """Operations that need no input, such as keys() or len(): they show what the steps before have left behind."""
        free = [op for op in plan.operations if not any(param.required for param in op.params)]
        return [("op", 0, op.name, (), ()) for op in self.random.sample(free, min(3, len(free)))]

    def world_step(self) -> tuple:
        if self.plan.settings and self.random.random() < 0.7:
            name = self.random.choice(list(self.plan.settings))
            value = self.plan.settings[name]
            return ("call", f"!set {name}", (("v", not value[1]) if type(value[1]) is bool else self.tweak(value),), ())
        if self.random.random() < 0.7:
            return ("call", "!sleep", (("v", self.random.choice((0.5, 1, 5, 10, 59, 60, 61, 3600, 86400))),), ())
        return self.asked_for(self.random.choice(self.plan.asks or ("!stdin",)))

    def asked_for(self, step: str) -> tuple:
        """Text on standard input, or command line arguments: options the code names, and values for them."""
        if step == "!stdin":
            return ("call", step, (("v", self.text()),), ())
        rng, options = self.random, [word for word in self.words if re.fullmatch("--?[A-Za-z][\\w-]*", word)]
        return ("call", step, tuple(
            ("v", rng.choice(options) if options and rng.random() < 0.5 else str(rng.choice(INTS)) if rng.random() < 0.4
             else rng.choice(self.words + list(WORDS))) for _ in range(rng.choice((0, 1, 1, 2, 2, 3, 4)))), ())

    def function_case(self, name: str) -> tuple:
        rng = self.random
        steps = [self.call(name)]
        if rng.random() < (0.15 if self.plan.settings else 0.02):
            steps.insert(0, self.world_step())
        steps[:0] = [self.asked_for(step) for step in self.plan.asks if rng.random() < 0.9]
        if rng.random() < (0.8 if self.plan.stateful else 0.2):
            names = [*self.favour, *self.helpers]
            for _ in range(rng.choice((1, 2, 3, 4, 5, 7) if self.plan.stateful else (1, 1, 2, 3, 4))):
                other = name if rng.random() < 0.3 else rng.choice(names)
                steps.append(self.feed(self.call(other), len(steps)))
        return tuple(steps)

    def fresh(self) -> tuple:
        """Half of the sequences are crowded: many operations on the same few values, as a cache or a registry sees
        them. Which entry is oldest, expired or there twice shows only then."""
        self.pool, self.named, self.crowd = {}, {}, 0
        names = [*self.favour, *self.class_favour]
        weights = [*self.favour.values(), *(2 * w for w in self.class_favour.values())]
        name = self.random.choices(names, weights)[0]
        if (self.plan.stateful or name in self.class_favour) and self.random.random() < 0.5:
            self.crowd = self.random.choice((1, 2, 2, 3, 3, 4))
        return self.class_case(self.plan.classes[name]) if name in self.class_favour else self.function_case(name)

    def case(self) -> tuple[tuple, list[tuple[str, int]]]:
        self.chosen = []
        if self.corpus and self.random.random() < 0.5:
            recent = self.corpus[-200:] if self.random.random() < 0.5 else self.corpus
            return self.changed(self.random.choice(recent)), []
        return self.fresh(), self.chosen

    def keep(self, case: tuple) -> None:
        """Remembers a case that reached something new, and how its objects were made."""
        self.corpus.append(case)
        for step in case:
            owner = step[1].split(".")[0] if step[0] == "call" else ""
            if owner in self.makers and len(self.makers[owner]) < 60 and not uses(step):
                self.makers[owner].append(("new", f":{step[1]}", step[2], step[3]))

    # ---- changing cases

    def changed(self, case: tuple) -> tuple:
        self.pool, self.named, self.crowd = {}, {}, 0
        for step in case:
            for recipe in step_inputs(step):
                self.remember(recipe)
        for _ in range(self.random.choice((1, 1, 1, 2, 3, 5))):
            case = self.change_once(case)
        return case

    def remember(self, recipe: tuple) -> None:
        for part in walk(recipe)[:40]:
            if part[0] == "v" and type(part[1]) in (int, str, float):
                self.pool.setdefault((type(part[1]).__name__,), []).append(part)

    def change_once(self, case: tuple) -> tuple:
        rng, roll = self.random, self.random.random()
        if roll < 0.12 and len(case) > 1:
            shorter = drop_step(case, rng.randrange(1, len(case)))
            return shorter or case
        if roll < 0.3:
            return self.longer(case)
        spots = [index for index, step in enumerate(case) if step_inputs(step)]
        if not spots:
            return self.longer(case)
        index = rng.choice(spots)
        inputs = step_inputs(case[index])
        place = rng.randrange(len(inputs))
        inputs[place] = self.change_value(inputs[place])
        return (*case[:index], with_inputs(case[index], inputs), *case[index + 1:])

    def longer(self, case: tuple) -> tuple:
        rng = self.random
        name = case[0][1].split(".")[0].removeprefix("=") if case[0][0] == "call" else ""
        plan = self.plan.classes.get(name)
        if plan and plan.operations and len(case) < 60:
            other = rng.choice(self.corpus)
            if rng.random() < 0.3 and other[0][0] == "call" and other[0][1] == case[0][1]:
                shift = {0: 0} | {n: n + len(case) - 1 for n in range(1, len(other))}
                return (*case, *(renumber_step(step, shift) for step in other[1:]))
            if rng.random() < 0.3 and len(case) > 2:
                again = [step for step in case[1:] if uses(step) == {0}]
                return (*case, *rng.choices(again, k=rng.randint(1, 3))) if again else case
            return (*case, *(self.operation(plan, 0) for _ in range(rng.randint(1, 3))))
        if name in self.plan.functions and len(case) < 8:
            return (*case, self.feed(self.call(rng.choice([*self.favour, name])), len(case)))
        return case

    def change_value(self, recipe: tuple) -> tuple:
        rng = self.random
        parts = children(recipe)
        if parts and rng.random() < 0.6 and recipe[0] != "times":
            place = rng.randrange(len(parts))
            parts[place] = self.change_value(parts[place])
            return with_children(recipe, parts)
        if recipe[0] in SEQUENCES:
            items = list(recipe[1])
            roll = rng.random()
            if items and roll < 0.25:
                del items[rng.randrange(len(items))]
            elif items and roll < 0.45:
                items.insert(rng.randint(0, len(items)), rng.choice(items))
            elif items and roll < 0.6:
                rng.shuffle(items)
            elif items and roll < 0.7:
                items = items * rng.choice((2, 3))
            elif roll < 0.75:
                return (rng.choice(("list", "tuple", "iter")), tuple(items))
            else:
                items.insert(rng.randint(0, len(items)), self.tweak(rng.choice(items)) if items else
                             self.make_any(ANY, 2, ""))
            return (recipe[0], tuple(items[:200]))
        if recipe[0] == "dict":
            pairs = list(recipe[1])
            if pairs and rng.random() < 0.4:
                del pairs[rng.randrange(len(pairs))]
            elif pairs and rng.random() < 0.4:
                rng.shuffle(pairs)
            else:
                pairs.append((self.tweak(pairs[0][0]), pairs[-1][1]) if pairs else
                             (self.make_str(STR, 0, ""), self.make_any(ANY, 2, "")))
            return ("dict", tuple(pairs))
        return self.tweak(recipe)

    def tweak(self, recipe: tuple) -> tuple:
        rng = self.random
        if recipe[0] in ("path", "file"):
            return (*recipe[:-1], self.tweak_text(recipe[-1]))
        if recipe[0] == "fn":
            return ("fn", rng.choice(FN_KINDS))
        if recipe[0] != "v" or type(recipe[1]) not in SCALARS:
            return recipe
        value = recipe[1]
        if isinstance(value, bool) or value is None or value is Ellipsis:
            return ("v", rng.choice((True, False, None, 0, 1)))
        if isinstance(value, int):
            options = [value + 1, value - 1, -value, value * 2, value // 2, 0, float(value) if abs(value) < 2**60 else 0]
            return ("v", rng.choice(options)) if rng.random() < 0.7 else self.make_int(("int",), 0, "")
        if isinstance(value, float):
            return ("v", rng.choice((-value, value + 1, value / 2, round(value, 1) if abs(value) < 1e300 else 0.0,
                                     rng.choice(FLOATS))))
        if isinstance(value, bytes):
            return ("v", rng.choice((value[1:], value + b"\x00", value[:-1], value * 2, value.swapcase())))
        return ("v", self.tweak_text(value)) if isinstance(value, str) else recipe

    def tweak_text(self, text: str) -> str:
        rng, roll = self.random, self.random.random()
        place = rng.randint(0, len(text))
        end = min(len(text), place + rng.choice((1, 1, 1, 2, 3, 5)))
        if roll < 0.3:
            return text[:place] + text[end:]
        if roll < 0.55:
            there = "".join(c for c in text if not c.isalnum())  # a second = or ] shows which one the code goes by
            return text[:place] + rng.choice(there if there and rng.random() < 0.4 else self.letters + "ab \n") + text[place:]
        if roll < 0.7:
            return text[:place] + rng.choice(self.words if rng.random() < 0.7 else ODD) + text[place:]
        if roll < 0.8:
            return text[:place] + text[place:end] * rng.choice((2, 3)) + text[end:]
        if roll < 0.9:
            return text[:place] + text[place:end].swapcase() + text[end:]
        return rng.choice((text + " ", " " + text, text + "\n", text[::-1], text + text, text.upper(), text.lower()))[:500]

    # ---- large inputs, for comparing speed

    def larger(self, recipe: Any, size: int) -> list[tuple]:
        """The same input about `size` items long, `size` levels deep, or as the number `size`."""
        whole: Any = recipe[1] if len(recipe) > 1 else None
        if recipe[0] == "v":
            if type(whole) is int:
                return [("v", size)]
            if not whole or not isinstance(whole, (str, bytes)):
                return []
            half: Any = (whole * (size // len(whole) + 1))[:size // 2]
            return [("v", (half + half)[:size]), ("v", half + half[::-1]), ("v", whole[:1] * size)]
        if recipe[0] == "nest":
            return [("nest", size)]
        if recipe[0] not in (*SEQUENCES, "dict") or not whole:
            return []
        grown = [(whole[n % len(whole)], n // len(whole)) for n in range(size)]
        if recipe[0] == "dict":
            return [("dict", tuple((numbered(key, n), value) for n, ((key, value), _) in enumerate(grown)))]
        kind: str = recipe[0]
        same = dict.fromkeys((whole[0], whole[len(whole) // 2]))  # one bad item among many could end the call early
        return [(kind, tuple(numbered(part, n) for part, n in grown)), (kind, tuple(part for part, _ in grown)),
                *([("nest", size)] if kind == "list" else []),
                *((kind, tuple(numbered(part, n) for n in range(size))) for part in same if len(whole) > 1)]

    def repeated(self, case: tuple, size: int) -> tuple:
        """The operations of a sequence again and again, with other values each time."""
        again = [step for step in case[1:] if uses(step) <= {0}]
        steps = (again[n % len(again)] for n in range(size)) if again else ()
        return (*case, *(with_inputs(step, [numbered(recipe, n // len(again)) for recipe in step_inputs(step)])
                         for n, step in enumerate(steps)))


def numbered(part: tuple, number: int) -> tuple:
    if part[0] == "v" and type(part[1]) in (int, float):
        return ("v", part[1] + number)
    if part[0] == "v" and isinstance(part[1], str):
        return ("v", f"{part[1]}{number}" if number else part[1])
    if part[0] == "dict":  # its keys and texts are likely to mean something
        return ("dict", tuple((key, numbered(value, number) if type(value[1]) in (int, float) else value)
                              for key, value in part[1]))
    inner = children(part)
    return with_children(part, [numbered(inner[0], number), *inner[1:]]) if inner else part
