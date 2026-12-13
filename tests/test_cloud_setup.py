"""[profile.<side>] in .nonslop.toml, and tools/cloud/setup.sh: toolchains, targets and apt packages read from fake CI files, the planned steps
for any subset of repos, a stubbed real run (machine-local cargo config, idempotent, clean tree, skips
that exit 0), size limits, shellcheck, and no hard-coded version. Run: python3 tests/test_cloud_setup.py
"""
import importlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from harness import PLUGIN, ROOT, run

sys.path.insert(0, str(PLUGIN / "scripts"))
nonslop_config = importlib.import_module("nonslop_config")

SETUP = ROOT / "tools" / "cloud" / "setup.sh"
RUST_CI_A = """\
env:
  APT_DEPS: libfake-alsa-dev libfake-xkb-dev
jobs:
  lint:
    steps:
      - uses: dtolnay/rust-toolchain@1.123.4
        with:
          components: rustfmt, clippy
          targets: wasm32-unknown-unknown
      - run: sudo apt-get update && sudo apt-get install -y $APT_DEPS
"""
RUST_CI_B = """\
jobs:
  app:
    steps:
      - uses: dtolnay/rust-toolchain@stable
      - name: deps
        run: |
          sudo apt-get update
          sudo apt-get install -y \\
            libfake-webkit-dev \\
            patchelf
      - run: cargo test --workspace
"""
FETCHES = """\
[commands]
fetch_restic = "bash scripts/fetch-restic.sh x86_64-unknown-linux-gnu"
fetch_restore_kit = "bash scripts/fetch-restore-kit.sh"
test = "cargo test --workspace"
"""
STUB = "#!/bin/sh\necho \"$(basename \"$0\") $*\" >> \"$STUB_LOG\"\n"
passed = failed = 0


def check(name: str, condition: bool, detail: object = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"  ok    {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}\n        {str(detail)[:1500]}")


def git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def repo(root: Path, name: str, ci: str | None = None, files: dict[str, str] | None = None) -> Path:
    path = root / name
    (path / ".github" / "workflows").mkdir(parents=True)
    if ci is not None:
        (path / ".github" / "workflows" / "ci.yml").write_text(ci, encoding="utf-8")
    for relative, text in (files or {}).items():
        (path / relative).parent.mkdir(parents=True, exist_ok=True)
        (path / relative).write_text(text, encoding="utf-8")
    git(path, "init", "-q")
    git(path, "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A")
    git(path, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "init")
    return path


def setup(work: Path, *args: str) -> tuple[int, str, str]:
    stubs = work / "stubs"
    if not stubs.exists():
        stubs.mkdir()
        for name in ("rustup", "apt-get", "claude"):
            (stubs / name).write_text(STUB, encoding="utf-8")
            (stubs / name).chmod(0o755)
        (stubs / "sudo").write_text("#!/bin/sh\nexec \"$@\"\n", encoding="utf-8")
        (stubs / "sudo").chmod(0o755)
    log = work / "stub.log"
    log.unlink(missing_ok=True)
    env = {**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}", "STUB_LOG": str(log), "HOME": str(work / "home"),
           "NONSLOP_BIN_DIR": str(work / "bin")}
    env.pop("ANDROID_HOME", None)
    env.pop("ANDROID_SDK_ROOT", None)
    result = subprocess.run(["bash", str(SETUP), *args], env=env, capture_output=True, text=True, check=False)
    return result.returncode, result.stdout, log.read_text(encoding="utf-8") if log.exists() else ""


def static_cases() -> None:
    lines = SETUP.read_text(encoding="utf-8").splitlines()
    check("setup.sh is at most 100 lines", len(lines) <= 100, len(lines))
    long = [n for n, line in enumerate(lines, 1) if len(line.encode()) > 200]
    check("no line of setup.sh is over 200 bytes", not long, long)
    versions = [line for line in lines if re.search(r"\b\d+\.\d+(\.\d+)?\b", line)]
    check("setup.sh hard-codes no version", not versions, versions)
    if shutil.which("shellcheck"):
        result = subprocess.run(["shellcheck", str(SETUP)], capture_output=True, text=True, check=False)
        check("shellcheck passes", result.returncode == 0, result.stdout)
    else:
        print("  skip  shellcheck not installed (CI installs shellcheck-py)")


PROFILED = """\
[commands]
fmt = "cargo +1.99.0 fmt --all"
test = "cargo +1.99.0 test --workspace"

[done]
min_free_gb = 30

[profile.cloud.commands]
test = "cargo +1.100.0 test --workspace"

[profile.cloud.done]
min_free_gb = 15

[profile.cloud]
note = "whole value"
"""


def doctor(project: Path, **env: str) -> str:
    """`nonslop doctor` in project with only the given side variables set."""
    base = {k: v for k, v in os.environ.items() if k not in ("NONSLOP_SIDE", "CLAUDE_CODE_REMOTE")}
    result = subprocess.run([sys.executable, str(PLUGIN / "cli" / "nonslop"), "doctor"], cwd=project,
                            env={**base, **env}, capture_output=True, text=True, check=False)
    return result.stdout + result.stderr


def cli_profile_cases(work: Path) -> None:
    project = work / "cli-profiled"
    project.mkdir()
    (project / ".nonslop.toml").write_text(PROFILED, encoding="utf-8")
    git(project, "init", "-q")
    cloud = doctor(project, CLAUDE_CODE_REMOTE="true")
    check("doctor in a cloud session: side, profile applied, cloud command, laptop fmt",
          "side      cloud (profile.cloud: applied)" in cloud and "command   test: cargo +1.100.0" in cloud
          and "command   fmt: cargo +1.99.0" in cloud, cloud)
    laptop = doctor(project)
    check("doctor on the laptop: no laptop profile, file commands",
          "side      laptop (profile.laptop: none in .nonslop.toml)" in laptop
          and "command   test: cargo +1.99.0" in laptop, laptop)
    (project / ".nonslop.toml").write_text('[commands]\ntest = "x"\n\n[profile]\ncloud = "not a table"\n', encoding="utf-8")
    scalar = doctor(project, CLAUDE_CODE_REMOTE="true")
    check("doctor: a profile that is not a table is not reported as applied",
          "side      cloud (profile.cloud: none in .nonslop.toml)" in scalar, scalar)


def profile_cases(work: Path) -> None:
    project = work / "profiled"
    (project / ".git").mkdir(parents=True)
    (project / ".nonslop.toml").write_text(PROFILED, encoding="utf-8")
    saved = {name: os.environ.pop(name, None) for name in ("NONSLOP_SIDE", "CLAUDE_CODE_REMOTE")}
    try:
        laptop, _ = nonslop_config.load_config(project)
        check("no side set: laptop, file values", nonslop_config.side() == "laptop"
              and laptop["commands"]["test"].startswith("cargo +1.99.0") and laptop["done"]["min_free_gb"] == 30, laptop)
        os.environ["CLAUDE_CODE_REMOTE"] = "true"
        cloud, _ = nonslop_config.load_config(project)
        check("cloud session: profile.cloud replaces only its keys", nonslop_config.side() == "cloud"
              and cloud["commands"]["test"].startswith("cargo +1.100.0") and cloud["commands"]["fmt"].startswith("cargo +1.99.0")
              and cloud["done"]["min_free_gb"] == 15, cloud)
        check("a profile value that is not a table replaces the key whole", cloud.get("note") == "whole value", cloud)
        os.environ["NONSLOP_SIDE"] = "laptop"
        forced, _ = nonslop_config.load_config(project)
        check("NONSLOP_SIDE wins over CLAUDE_CODE_REMOTE", forced["done"]["min_free_gb"] == 30, forced)
        os.environ["NONSLOP_SIDE"] = "moon"
        check("an unknown NONSLOP_SIDE is ignored", nonslop_config.side() == "cloud")
    finally:
        for name, value in saved.items():
            os.environ.pop(name, None)
            if value is not None:
                os.environ[name] = value


def body(work: Path) -> None:
    static_cases()
    profile_cases(work)
    cli_profile_cases(work)
    root = work / "projects"
    proj_a = repo(root, "project-a", RUST_CI_A, {".nonslop.toml": '[env]\nscratch = "scratch-x"\n'})
    proj_b = repo(root, "project-b", RUST_CI_B, {"scripts/fetch-restic.sh": "exit 1\n", "scripts/fetch-restore-kit.sh": "exit 0\n",
                                         ".nonslop.toml": FETCHES})
    repo(root, "project-c")
    (root / "nonslop" / ".git").mkdir(parents=True)

    code, out, stubbed = setup(work, "--dry-run", str(root))
    check("dry run exits 0", code == 0, out)
    check("dry run changes nothing (only reads the plugin list)",
          set(stubbed.splitlines()) <= {"claude plugin list"} and not (proj_a / ".cargo").exists(), stubbed)
    check("proj_a toolchain and target come from its CI file",
          "run rustup toolchain install 1.123.4 --profile minimal -c rustfmt -c clippy -t wasm32-unknown-unknown" in out, out)
    check("proj_b toolchain stable, no target", "run rustup toolchain install stable --profile minimal -c rustfmt -c clippy\n" in out, out)
    check("apt packages from APT_DEPS and a continued install line, once each",
          "install -y -qq libfake-alsa-dev libfake-webkit-dev libfake-xkb-dev patchelf\n" in out, out)
    check("cargo config planned for proj_a and proj_b", f"write {proj_a}/.cargo/config.toml" in out
          and f"write {proj_b}/.cargo/config.toml" in out, out)
    check("plugin install planned at user scope", "run claude plugin install nonslop@nonslop --scope user" in out, out)
    check("project-c: submodule tried, Android SDK skipped with the host named",
          "submodule update --init data-repo" in out and "skipped project-c Android SDK" in out
          and "dl.google.com" in out, out)
    check("existing nonslop checkout is not cloned again", "git clone" not in out, out)

    code, inside, _ = setup(work, "--dry-run", str(proj_a))
    check("run from inside one repo uses its parent", code == 0 and inside == out, inside)

    (root / "rust-only").mkdir()
    only = repo(root / "rust-only", "project-b", RUST_CI_B)
    (only / "rust-toolchain.toml").write_text('[toolchain]\nchannel = "1.88.8"\n', encoding="utf-8")
    code, out_only, _ = setup(work, "--dry-run", str(root / "rust-only"))
    check("subset: missing repos skipped by name", "skipped project-a: no checkout" in out_only
          and "skipped project-c: no checkout" in out_only and "1.123.4" not in out_only, out_only)
    check("rust-toolchain.toml wins over the CI pin", "rustup toolchain install 1.88.8 " in out_only, out_only)
    check("no nonslop beside the repos: cloned from the public repo",
          "run git clone -q https://github.com/stcksmsh/nonslop" in out_only, out_only)

    code, real, stubbed = setup(work, str(root))
    config = proj_a / ".cargo" / "config.toml"
    check("stubbed real run exits 0 despite failed optional steps", code == 0, real)
    check("cargo config: target dir under the repo's scratch", config.exists()
          and f'target-dir = "{proj_a}/scratch-x/target"' in config.read_text(encoding="utf-8"), real)
    check("fetch_* commands from .nonslop.toml run in the repo; a failing one is one skipped line",
          "setup: skipped project-b bash scripts/fetch-restic.sh x86_64-unknown-linux-gnu: failed" in real
          and "run bash scripts/fetch-restore-kit.sh\n" in real and "skipped project-b bash scripts/fetch-restore-kit.sh" not in real
          and "cargo test" not in real, real)
    check("a submodule that cannot be fetched is one skipped line", "setup: skipped data-repo:" in real, real)
    check("tools were called: rustup twice, apt-get, plugin", stubbed.count("rustup toolchain install") == 2
          and "apt-get install" in stubbed and "claude plugin install nonslop@nonslop --scope user" in stubbed, stubbed)
    link = work / "bin" / "nonslop"
    check("nonslop linked onto the bin dir, to the checkout's plugin/cli/nonslop",
          link.is_symlink() and Path(os.readlink(link)) == root / "nonslop" / "plugin" / "cli" / "nonslop",
          link.is_symlink() and os.readlink(link))
    status = subprocess.run(["git", "status", "--porcelain"], cwd=proj_a, capture_output=True, text=True, check=False).stdout
    check("generated cargo config leaves git status clean", status == "", status)

    code, again, _ = setup(work, str(root))
    exclude = (proj_a / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    check("second run keeps the config and adds no second exclude line",
          code == 0 and f"keep {config}" in again and exclude.count("/.cargo/config.toml") == 1, again)
    git(proj_a, "add", "-f", ".cargo/config.toml")
    config.write_text("# owner's own\n", encoding="utf-8")
    _, tracked, _ = setup(work, str(root))
    check("a tracked cargo config is left as it is", "tracked by git, left as it is" in tracked
          and config.read_text(encoding="utf-8") == "# owner's own\n", tracked)


def totals() -> tuple[int, int]:
    return passed, failed


raise SystemExit(run("cloud-setup-", body, totals))
