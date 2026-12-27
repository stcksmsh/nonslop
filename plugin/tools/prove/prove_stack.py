"""How a project's dependencies get installed: which of its directories matter to a change, and what to run in each.

The scripts run in the sandbox. The ones that download may reach package registries only, and nothing that runs the
project's code afterwards has a network. A script that fails is reported and the review goes on: much can be shown
without every dependency.
"""
import json
import re
import shlex
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

# Before every command. An install script puts what later commands need into ~/.prove-env.
SHELL = ('export PATH="$HOME/venv/bin:$HOME/.npm-global/bin:$HOME/go/bin:$HOME/.cargo/bin:$PATH"; '
         '[ ! -f "$HOME/.prove-env" ] || . "$HOME/.prove-env"; ')
ENV = {"CI": "1", "NO_COLOR": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_NO_INPUT": "1", "PYTHONUNBUFFERED": "1",
       "SETUPTOOLS_SCM_PRETEND_VERSION": "0.0.1", "PDM_BUILD_SCM_VERSION": "0.0.1", "POETRY_DYNAMIC_VERSIONING_BYPASS": "0.0.1",
       "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD": "1", "PUPPETEER_SKIP_DOWNLOAD": "1", "CYPRESS_INSTALL_BINARY": "0",
       "ELECTRON_SKIP_BINARY_DOWNLOAD": "1", "HUSKY": "0", "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0",
       "NEXT_TELEMETRY_DISABLED": "1", "npm_config_update_notifier": "false", "npm_config_manage_package_manager_versions": "false",
       "YARN_ENABLE_IMMUTABLE_INSTALLS": "false", "YARN_ENABLE_TELEMETRY": "0",
       "GOFLAGS": "-buildvcs=false", "GOTOOLCHAIN": "auto", "CARGO_NET_RETRY": "2", "CARGO_TERM_COLOR": "never",
       "BUNDLE_SILENCE_ROOT_WARNING": "1", "COMPOSER_ALLOW_SUPERUSER": "1", "DOTNET_CLI_TELEMETRY_OPTOUT": "1"}
# Build output goes next to the caches, not into the project, so the project's files stay as they are.
HOME_ENV = ('export CARGO_TARGET_DIR="$HOME/target" BUNDLE_PATH="$HOME/bundle" YARN_HTTPS_PROXY="${HTTPS_PROXY:-}" '
            'YARN_HTTP_PROXY="${HTTPS_PROXY:-}"; ')
# Whether the Python that runs this is one the project accepts.
FITS = ("import sys; from pip._vendor.packaging.specifiers import SpecifierSet as S; "
        "sys.exit('%d.%d.%d' % sys.version_info[:3] not in S(sys.argv[1]))")
TEST_GROUPS = ("dev", "develop", "development", "test", "tests", "testing")
MOST_STACKS = 4
# Maven takes a proxy from its own settings only.
MAVEN_PROXY = """at=${HTTPS_PROXY#*://}; mkdir -p "$HOME/.m2"
if [ -n "$at" ] && [ ! -f "$HOME/.m2/settings.xml" ]; then
  for kind in http https; do
    echo "<proxy><id>$kind</id><active>true</active><protocol>$kind</protocol><host>${at%:*}</host><port>${at##*:}</port></proxy>"
  done | { echo "<settings><proxies>"; cat; echo "</proxies></settings>"; } > "$HOME/.m2/settings.xml"
fi
"""
# Checks of licence headers and style, which would refuse a proof's new file.
MAVEN_SKIP = "-Drat.skip -Dcheckstyle.skip -Dlicense.skip -Dspotless.check.skip"
# Uses the Java that is here where the project asks for a version that is not.
GRADLE_JAVA = """mkdir -p "$HOME/.gradle/init.d"
cat > "$HOME/.gradle/init.d/prove.gradle" <<'END'
allprojects { afterEvaluate { project ->
  project.extensions.findByName('java')?.toolchain?.languageVersion?.set(JavaLanguageVersion.of(JavaVersion.current().majorVersion))
} }
END
"""


@dataclass
class Step:
    title: str
    script: str
    network: bool = True
    minutes: int = 15
    compiles: bool = False  # builds the project's own code, so the change itself may be what makes it fail


@dataclass
class Stack:
    language: str
    root: str  # directory below the project's top, "." for the top itself
    image: str
    steps: list[Step]
    how: str  # what the prover is told about running tests here
    suffixes: tuple[str, ...]
    files: int = field(default=0, compare=False)  # how many changed files are its own

    @property
    def label(self) -> str:
        return self.language if self.root == "." else f"{self.language} in {self.root}"


def shell(script: str) -> list[str]:
    return ["sh", "-c", SHELL + HOME_ENV + script]


# A proof's command between two looks at the project's files. @WORD@ begins each line that is not the proof's own.
# The time of a file's last change cannot be set back, so a file that was changed and restored shows as well.
WATCHED = r"""look() { find . \( -name node_modules -o -name .git -o -name target \) -prune -o -type f -exec stat -c '%z %n' {} +; }
rm -f /tmp/@SIGN@
before=$(look)
"$@"
code=$?
echo
after=$(look)
printf '%s\n' "$before" "$after" "$after" | sort | uniq -u | sed 's/^/@WORD@ /'
[ ! -e /tmp/@SIGN@ ] || echo '@WORD@ @SIGN@'
echo '@WORD@ end'
exit $code"""


def wrapped(cmd: list[str], sign: str, word: str) -> list[str]:
    """A proof's command, and after it lines that begin with `word`: each file of the project that the command changed,
    `sign` when there is a file of that name in /tmp, and "end"."""
    return ["sh", "-c", SHELL + HOME_ENV + WATCHED.replace("@SIGN@", sign).replace("@WORD@", word), "sh", *cmd]


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _toml(path: Path) -> dict:
    try:
        return tomllib.loads(_text(path))
    except tomllib.TOMLDecodeError:
        return {}


def _json(path: Path) -> dict:
    try:
        value = json.loads(_text(path))
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _at(value: object, *names: str) -> dict:
    """value[a][b]..., an empty dict where a stranger's file has something else."""
    for name in names:
        value = value.get(name) if isinstance(value, dict) else None
    return value if isinstance(value, dict) else {}


# ---- Python ----

def _poetry_requirement(name: str, wanted: object) -> str:
    if isinstance(wanted, dict):
        extras = wanted.get("extras")
        name += f"[{','.join(map(str, extras))}]" if isinstance(extras, list) else ""
        wanted = wanted.get("version")
    if not isinstance(wanted, str) or wanted == "*":
        return name
    if found := re.fullmatch(r"\^\s*(\d+)([\w.]*)", wanted):
        most = f"<{int(found[1]) + 1}" if found[1] != "0" else "<1"
        return f"{name}>={found[1]}{found[2]},{most}"
    if wanted.startswith("~") and not wanted.startswith("~="):
        return f"{name}>={wanted[1:].strip()}"
    return f"{name}=={wanted}" if wanted[:1].isdigit() else f"{name}{wanted}"


def _python_requirements(root: Path) -> tuple[list[str], list[str]]:
    """The project's own dependencies and those for its tests, as pip takes them."""
    config = _toml(root / "pyproject.toml")
    groups = _at(config, "dependency-groups")

    def group(name: str, seen: tuple[str, ...] = ()) -> list[str]:
        items = groups.get(name)
        out = []
        for item in items if isinstance(items, list) and name not in seen else []:
            if isinstance(item, str):
                out.append(item)
            elif isinstance(item, dict) and isinstance(item.get("include-group"), str):
                out += group(item["include-group"], (*seen, name))
        return out

    poetry = _at(config, "tool", "poetry")
    old_groups = [_at(poetry, "dev-dependencies"), *(_at(poetry, "group", name, "dependencies") for name in TEST_GROUPS)]
    tests = [item for name in TEST_GROUPS for item in group(name)]
    tests += [_poetry_requirement(name, wanted) for items in old_groups for name, wanted in items.items()]
    uv = _at(config, "tool", "uv").get("dev-dependencies")
    pdm = [item for items in _at(config, "tool", "pdm", "dev-dependencies").values() if isinstance(items, list)
           for item in items]
    tests += [item for item in [*(uv if isinstance(uv, list) else []), *pdm] if isinstance(item, str)]
    listed = _at(config, "project").get("dependencies")
    own = [item for item in listed if isinstance(item, str)] if isinstance(listed, list) else []
    own += [_poetry_requirement(name, wanted) for name, wanted in _at(poetry, "dependencies").items() if name != "python"]
    return own, [item for item in dict.fromkeys(tests) if not item.startswith("-")]


def _python_version(root: Path) -> tuple[str, str]:
    """The version to use as an image tag, and the requirement as the project wrote it."""
    pinned = re.match(r"\s*(3\.\d+)", _text(root / ".python-version"))
    config = _toml(root / "pyproject.toml")
    wanted = _at(config, "project").get("requires-python")
    wanted = wanted if isinstance(wanted, str) else ""
    if not wanted and (found := re.search(r"python_requires\s*=\s*['\"]?([^'\"\n]+)", _text(root / "setup.cfg") + _text(root / "setup.py"))):
        wanted = found[1].strip()
    if pinned:
        return pinned[1], wanted or f"=={pinned[1]}.*"
    if found := re.search(r"<\s*3\.(\d+)", wanted):
        return f"3.{int(found[1]) - 1}", wanted
    if found := re.search(r"==\s*3\.(\d+)|<=\s*3\.(\d+)", wanted):
        return f"3.{found[1] or found[2]}", wanted
    lowest = re.search(r"3\.(\d+)", wanted)
    return f"3.{max(13, int(lowest[1]) if lowest else 13)}", wanted


def _python(root: Path) -> tuple[str, list[Step], str]:
    version, wanted = _python_version(root)
    own, tests = _python_requirements(root)
    listed = [path.relative_to(root) for pattern in ("requirements*.txt", "*requirements.txt", "requirements/*.txt")
              for path in sorted(root.glob(pattern))]
    names = [str(path) for path in dict.fromkeys(listed)
             if not re.search(r"doc|lint|mypy|prod|deploy|release|min|constraint", str(path), re.IGNORECASE)]
    # The new version finds the old one's environment here, and a second Python project the first one's.
    lines = [f'"$HOME/venv/bin/python" -c {shlex.quote(FITS)} {shlex.quote(wanted)} 2>/dev/null || ',
             f'uv venv -q --seed --clear --python {shlex.quote(wanted)} "$HOME/venv" 2>/dev/null || ' if wanted else "",
             'python3 -m venv --clear "$HOME/venv" || uv venv -q --seed --clear "$HOME/venv" || exit 1\n',
             'hash -r; failed=0; pip() { python -m pip install -q "$@"; }\npip -U pip setuptools wheel\n']
    if names:
        flags = " ".join(f"-r {shlex.quote(name)}" for name in names)
        lines.append(f"pip {flags} || for name in {' '.join(map(shlex.quote, names))}; do pip -r \"$name\" || failed=1; done\n")
    if any((root / name).is_file() for name in ("pyproject.toml", "setup.py", "setup.cfg")):
        own_ones = f" || pip {shlex.join(own)}" if own else ""
        lines.append(f"pip -e '.[{','.join(TEST_GROUPS)}]' || pip -e .{own_ones} || failed=1\n")
    if tests:
        lines.append(f"pip {shlex.join(tests)} || for name in {shlex.join(tests)}; do pip \"$name\" || failed=1; done\n")
    lines.append("python -m pytest --version >/dev/null 2>&1 || pip pytest\nexit $failed")
    return (f"python:{version}", [Step("installing Python packages", "".join(lines))],
            "`python` is a virtual environment with the project, its dependencies and pytest installed. One test: "
            "`python -m pytest -x -s -p no:cacheprovider path/to/test_x.py`. A plain script works too: `python x.py`.")


# ---- JavaScript and TypeScript ----

def _node_version(root: Path, package: dict) -> str:
    pinned = re.match(r"\s*v?(\d+)", _text(root / ".nvmrc") or _text(root / ".node-version"))
    if pinned:
        return pinned[1]
    wanted = _at(package, "engines").get("node")
    numbers = re.findall(r"(?<![\d.])\d+", wanted) if isinstance(wanted, str) else []
    if not numbers:
        return "22"
    return str(max(22, int(numbers[0]))) if ">" in str(wanted) else numbers[-1]


def _node(root: Path) -> tuple[str, list[Step], str]:
    package = _json(root / "package.json")
    chosen = re.match(r"(npm|pnpm|yarn|bun)@(\d+)([\w.-]*)", str(package.get("packageManager") or ""))
    has = {name: (root / name).is_file() for name in
           ("pnpm-lock.yaml", "yarn.lock", "bun.lock", "bun.lockb", "package-lock.json", "npm-shrinkwrap.json", ".yarnrc.yml")}
    get = 'npm install -g --no-audit --no-fund --prefix "$HOME/.npm-global"'
    loose = "npm install --legacy-peer-deps --no-audit --no-fund"
    if has["pnpm-lock.yaml"] or (chosen and chosen[1] == "pnpm"):
        lock = re.match(r"lockfileVersion: '?(\d+)", _text(root / "pnpm-lock.yaml"))
        version = f"{chosen[2]}{chosen[3]}" if chosen else {"5": "7", "6": "8"}.get(lock[1] if lock else "", "10")
        script = (f"{get} pnpm@{version} || command -v pnpm >/dev/null || exit 1\n"
                  "pnpm install --frozen-lockfile || pnpm install --no-frozen-lockfile || pnpm install --ignore-scripts")
    elif has["yarn.lock"] or (chosen and chosen[1] == "yarn"):
        if has[".yarnrc.yml"] or (chosen and int(chosen[2]) > 1):
            script = f'{get} corepack && corepack enable --install-directory "$HOME/.npm-global/bin"\nyarn install'
        else:
            script = (f"command -v yarn >/dev/null || {get} yarn@1 || exit 1\n"
                      "yarn install --frozen-lockfile || yarn install || yarn install --ignore-scripts")
    elif has["bun.lock"] or has["bun.lockb"]:
        script = f"command -v bun >/dev/null || {get} bun || exit 1\nbun install || bun install --ignore-scripts"
    elif has["package-lock.json"] or has["npm-shrinkwrap.json"]:
        script = f"npm ci --no-audit --no-fund || {loose} || {loose} --ignore-scripts"
    else:
        script = f"{loose} || {loose} --ignore-scripts"
    return (f"node:{_node_version(root, package)}", [Step("installing JavaScript packages", script)],
            "Packages are installed in node_modules. Use the project's own test runner on one new test file, for example "
            "`npx vitest run path/x.test.ts` or `npx jest path/x.test.js`, or a plain script: `node x.mjs` (Node 22.18 and "
            "later also run simple .ts files). `npx` cannot download anything. Packages of the same repository may have to be "
            "built first, in the same command.")


# ---- compiled languages ----

def _go(root: Path) -> tuple[str, list[Step], str]:
    wanted = re.search(r"^go (\d+\.\d+)", _text(root / "go.mod"), re.MULTILINE)
    image = f"golang:{wanted[1]}" if wanted and int(wanted[1].split(".")[1]) > 21 else "golang:1"
    return (image, [Step("downloading Go modules", "go mod download"),
                    Step("compiling Go packages", "go test -run '^$' ./...", network=False, minutes=10, compiles=True)],
            "Modules are downloaded. A new _test.go file next to the code can use its unexported names: "
            "`go test -count=1 -v -run '^TestProof$' ./pkg`. Print with fmt.Println, not t.Log, which adds a prefix.")


def _rust(root: Path) -> tuple[str, list[Step], str]:
    toolchain = _toml(root / "rust-toolchain.toml") or _toml(root / "rust-toolchain")
    channel = str(_at(toolchain, "toolchain").get("channel") or _text(root / "rust-toolchain")).strip()
    image = f"rust:{channel}" if re.fullmatch(r"1\.\d+(\.\d+)?", channel) else "rust:1"
    # A toolchain file may ask for one that is not here and cannot be written to the image; the one at hand is tried then.
    usable = ('cargo --version || { chosen=$(cd / && rustup show active-toolchain | cut -d" " -f1); '
              'echo "export RUSTUP_TOOLCHAIN=$chosen" >> "$HOME/.prove-env"; . "$HOME/.prove-env"; }\n')
    return (image, [Step("downloading Rust crates", usable + "cargo fetch --locked || cargo fetch"),
                    Step("compiling Rust crates", "cargo test --no-run --offline --workspace || cargo test --no-run --offline",
                         network=False, compiles=True)],
            "Crates are downloaded; add --offline to every cargo command. A new file tests/proof.rs of the crate can use its "
            "public items: `cargo test --offline -p <crate> --test proof -- --nocapture --test-threads=1`. Private items need "
            "a test module inside the file itself, which a proof may not change; reach them through public ones. Start "
            "printed marker lines with a newline: println!(\"\\nNONSLOP-OK\").")


def _maven(root: Path) -> tuple[str, list[Step], str]:
    pom = _text(root / "pom.xml")
    release = re.search(r"<(?:maven\.compiler\.release|java\.version|release)>(\d+)<", pom)
    image = f"maven:3-eclipse-temurin-{25 if release and int(release[1]) > 21 else 21}"
    pick = 'command -v mvn >/dev/null && mvn=mvn || mvn="sh ./mvnw"\n'
    # Maven fetches what runs tests only when there is one to run. The project's smallest is likely quick.
    one = ('one=$(find . -path "*/src/test/*" -name "*Test.java" -printf "%s %f\\n" | sort -n | head -n 1); one=${one#* }\n'
           f'[ -n "$one" ] && timeout 300 $mvn -B -q -ntp test "-Dtest=${{one%.java}}" {MAVEN_SKIP} -DfailIfNoTests=false '
           "-Dsurefire.failIfNoSpecifiedTests=false")
    return (image, [Step("downloading Maven dependencies", f"{MAVEN_PROXY}{pick}$mvn -B -q -ntp test-compile; code=$?\n"
                         f"{one} || $mvn -B -q -ntp dependency:go-offline\nexit $code", minutes=25)],
            f"Dependencies are in ~/.m2; use `{'mvn' if not (root / 'mvnw').is_file() else 'mvn, or sh ./mvnw'} -o -B -q test "
            f"-Dtest=ProofTest -Dsurefire.failIfNoSpecifiedTests=false -DtrimStackTrace=false {MAVEN_SKIP}` "
            "(the last four turn off checks of licence headers and style, which would refuse a new file) with a new test class in "
            "the module's src/test/java. In a project with modules add `-pl <module> -am`.")


def _gradle(root: Path) -> tuple[str, list[Step], str]:
    wrapper = re.search(r"gradle-(\d+)\.(\d+)", _text(root / "gradle/wrapper/gradle-wrapper.properties"))
    version = int(wrapper[1]) * 100 + int(wrapper[2]) if wrapper else 814
    java = 11 if version < 703 else 17 if version < 805 else 21
    run = "sh ./gradlew" if (root / "gradlew").is_file() else "gradle"
    return (f"gradle:8-jdk{java}",
            [Step("downloading Gradle dependencies", f"{run} --no-daemon -q testClasses\ncode=$?\nif [ $code != 0 ]; then\n{GRADLE_JAVA}"
                  f"{run} --no-daemon -q testClasses; code=$?\nfi\n"
                  # Asking for a test that is not there resolves what is needed to run one, then fails.
                  f"{run} --no-daemon -q test --tests NoSuchTestAtAll >/dev/null 2>&1\nexit $code", minutes=25)],
            f"Dependencies are downloaded. Use `{run} --offline --no-daemon test --tests '*ProofTest' -i` with a new test class "
            "in the module's src/test. Start printed marker lines on a line of their own.")


def _ruby(root: Path) -> tuple[str, list[Step], str]:
    version = re.match(r"\s*(?:ruby-)?(\d+\.\d+)", _text(root / ".ruby-version"))
    return (f"ruby:{version[1] if version else 3}", [Step("installing Ruby gems", "bundle install")],
            "Gems are installed; run `bundle exec rspec path/x_spec.rb`, `bundle exec ruby -Itest path/x_test.rb` or a plain "
            "script with `bundle exec ruby x.rb`.")


def _php(_root: Path) -> tuple[str, list[Step], str]:
    install = "composer install --no-interaction --no-progress"
    # Packages for another PHP version are better than none, and so is a project whose own install hooks fail.
    return ("composer:2", [Step("installing PHP packages", f"{install} || {install} --ignore-platform-reqs || "
                                f"{install} --ignore-platform-reqs --no-scripts --no-plugins")],
            "Packages are in vendor; run `vendor/bin/phpunit path/XTest.php` or a plain script that requires "
            "vendor/autoload.php.")


@dataclass
class _Kind:
    language: str
    markers: tuple[str, ...]
    suffixes: tuple[str, ...]
    plan: Callable[[Path], tuple[str, list[Step], str]]
    topmost: tuple[str, ...] = ()  # files that make an outer directory the one to install in


KINDS = (
    _Kind("Python", ("pyproject.toml", "setup.py", "setup.cfg", "requirements*.txt", "Pipfile"),
          (".py", ".pyi", ".pyx"), _python),
    _Kind("JavaScript", ("package.json",), (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts", ".vue", ".svelte"),
          _node, ("pnpm-lock.yaml", "yarn.lock", "bun.lock", "bun.lockb", "package-lock.json", "npm-shrinkwrap.json")),
    _Kind("Go", ("go.mod",), (".go",), _go),
    _Kind("Rust", ("Cargo.toml",), (".rs",), _rust, ("Cargo.toml",)),
    _Kind("Java", ("pom.xml",), (".java", ".kt", ".scala"), _maven, ("pom.xml",)),
    _Kind("Java", ("build.gradle", "build.gradle.kts"), (".java", ".kt", ".groovy"), _gradle,
          ("settings.gradle", "settings.gradle.kts")),
    _Kind("Ruby", ("Gemfile", "gems.rb"), (".rb", ".erb", ".rake"), _ruby),
    _Kind("PHP", ("composer.json",), (".php",), _php),
)


MANIFESTS = {name for kind in KINDS for name in kind.markers + kind.topmost} | {"requirements.txt"}


def _root(top: Path, folder: Path, kind: _Kind) -> Path | None:
    """The directory to install in for a file in `folder`: the nearest with a marker, or the outermost one that joins
    several of them."""
    above = [folder, *folder.parents]
    above = above[:above.index(top) + 1]
    found = next((path for path in above if any(any(path.glob(marker)) for marker in kind.markers)), None)
    if found and kind.topmost:
        joined = [path for path in above[above.index(found):] if any((path / name).is_file() for name in kind.topmost)]
        return joined[-1] if joined else found
    return found


def detect(top: Path, changed: list[str]) -> tuple[list[Stack], list[str]]:
    """What to install to run the code around the changed files, most affected first; and what was left out."""
    top = top.resolve()
    found: dict[tuple[str, Path], Stack] = {}
    for name in changed:
        folder = (top / name).parent
        while not folder.is_dir():  # the change deleted it
            folder = folder.parent
        for kind in KINDS:
            root = _root(top, folder.resolve(), kind)
            if root is None:
                continue
            key = (kind.language, root)
            if key not in found:
                image, steps, how = kind.plan(root)
                where = str(root.relative_to(top))
                inside = "" if where == "." else f"cd {shlex.quote(where)} || exit 1\n"
                found[key] = Stack(kind.language, where, image,
                                   [replace(step, script=inside + step.script) for step in steps], how, kind.suffixes)
            found[key].files += name.endswith(kind.suffixes)
    stacks = sorted(found.values(), key=lambda stack: -stack.files)
    if any(stack.files for stack in stacks):
        stacks = [stack for stack in stacks if stack.files]
    return stacks[:MOST_STACKS], [stack.label for stack in stacks[MOST_STACKS:]]


def for_file(stacks: list[Stack], name: str) -> Stack | None:
    """The stack a finding in `name` is shown with: the innermost of its language, else the most affected one."""
    own = [stack for stack in stacks if (stack.root == "." or name.startswith(f"{stack.root}/")) and name.endswith(stack.suffixes)]
    return max(own, key=lambda stack: len(stack.root)) if own else next(iter(stacks), None)
