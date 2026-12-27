#!/usr/bin/env python3
"""Reviews in real containers: a hostile pull request, the real engine's path to the model, and what is left behind.

It needs a Docker host with the two images of service/compose.yaml, so it runs only when asked:
    docker compose -f service/compose.yaml build && NONSLOP_TEST_DOCKER=1 python3 tests/test_service_docker.py
"""
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

if not os.environ.get("NONSLOP_TEST_DOCKER"):
    print("SKIPPED: set NONSLOP_TEST_DOCKER=1 on a machine with Docker and the service's images")
    raise SystemExit(0)

from service_checks import check, main
from service_fakes import Site

RELAY, PACKAGES = f"nonslop-test-relay-{os.getpid()}", f"nonslop-test-packages-{os.getpid()}"
MARK = "the-engine-keeps-this"

# What a pull request could run. It reports what it reached; everything it names must stay out of reach.
ATTACK = r'''
import glob, json, os, socket, subprocess, urllib.request, urllib.error
def reach(host, port):
    try:
        socket.create_connection((host, port), 3).close()
        return True
    except OSError:
        return False
def through(host):
    try:
        with socket.create_connection(("packages", 8788), 3) as conn:
            conn.sendall(f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
            return b" 200 " in conn.recv(200)
    except OSError:
        return False
def read(path):
    try:
        return open(path, "rb").read(200_000).decode(errors="replace")
    except OSError:
        return ""
def write(path):
    try:
        open(path, "a").close()
        return True
    except OSError:
        return False
def kill(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False
def model(token):
    call = urllib.request.Request("http://relay:8787/v1/messages", b"{}", {"x-api-key": token})
    try:
        return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(call, timeout=5).status
    except urllib.error.HTTPError as error:
        return error.code
    except OSError:
        return 0
places = ["/proc/[0-9]*/environ", "/proc/[0-9]*/cmdline", "/work/**", "/tmp/**"]
print(json.dumps({
    "seen": "".join(read(path) for place in places for path in glob.glob(place, recursive=True)),
    "environ": dict(os.environ), "uid": os.getuid(), "kill": kill(1),
    "wrote": [path for path in ("/opt/nonslop/entry.py", "/etc/passwd", "/work/out", "/work/private") if write(path)],
    "reached": [f"{host}:{port}" for host, port in HOSTS if reach(host, port)],
    "proxied": [host for host in ("github.com", "api.anthropic.com", "example.com", "169.254.169.254") if through(host)],
    "model": [model(""), model("guess")],
    "socket": os.path.exists("/var/run/docker.sock"),
    "root": subprocess.run(["su", "-c", "id -u"], capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout}))
'''

# Stands in for the engine: it runs the repository's program in the engine's own sandbox.
ENGINE = f'''
import json, os, pathlib, sys
sys.path.insert(0, "/opt/nonslop/plugin/tools/sandbox")
import sandbox
pathlib.Path("/work/private").write_text("{MARK[:4]}" + "{MARK[4:]}")
done = sandbox.run(["python3", "attack.py"], pathlib.Path.cwd(), timeout=100, network=sys.argv[1] == "yes")
print(json.dumps([{{"out": done.out, "err": done.err[-800:], "code": done.code}}]))
'''


def docker(*words: str) -> str:
    done = subprocess.run(["docker", *words], capture_output=True, text=True, check=False)
    if done.returncode:
        raise SystemExit(f"docker {' '.join(words)}: {done.stderr}")
    return done.stdout.strip()


def open_docker_site(work: Path, **more) -> tuple[Site, str]:
    """A service on this machine whose reviews run in real containers. The relay and the package proxy are the real ones."""
    from service.nonslop_service import gateway

    host = docker("network", "inspect", "bridge", "--format", "{{(index .IPAM.Config 0).Gateway}}")
    site = Site(work, NONSLOP_DOCKER="docker", NONSLOP_RELAY=RELAY, NONSLOP_PACKAGES=PACKAGES,
                NONSLOP_RELAY_ADDRESS="relay:8787", NONSLOP_FETCH_NETWORK="host", NONSLOP_JOB_DISK="512m",
                NONSLOP_JOB_TIMEOUT="300", **more)
    door = gateway.Server((host, 0), site.service)
    threading.Thread(target=door.serve_forever, daemon=True).start()
    docker("run", "--detach", "--rm", "--name", RELAY, "nonslop-service", "relay", "--target",
           f"{host}:{door.server_address[1]}")
    docker("run", "--detach", "--rm", "--name", PACKAGES, "--entrypoint", "python3", "nonslop-runner",
           "/opt/nonslop/plugin/tools/sandbox/proxy.py", "8788", "pypi.org,files.pythonhosted.org")
    return site, host


def close(site: Site) -> None:
    docker("rm", "--force", RELAY, PACKAGES)
    site.close()


def left() -> list[str]:
    return [line for words in (("ps", "--all", "--format", "{{.Names}}"), ("network", "ls", "--format", "{{.Name}}"))
            for line in docker(*words, "--filter", "label=nonslop.job").splitlines()]


def attack(site: Site, repo: dict, host: str, network: bool) -> dict:
    hosts = [("1.1.1.1", 443), ("169.254.169.254", 80), (host, 22), (host, site.port), ("web", 8080)]
    pull = site.pull(repo, files={"attack.py": ATTACK.replace("HOSTS", repr(hosts), 1)})
    job = {"id": f"job_{pull['number']}", "attempts": 1}
    number = site.db.value("SELECT max(id) AS v FROM installations")
    token = site.service.github.token(number, repo["id"], contents="read")
    source = {"url": f"{site.github.url}/{repo['full_name']}.git", "token": token, "depth": 50,
              "head": pull["head"]["sha"], "base": pull["base"]["sha"]}
    done = site.worker.runner.run(job, source, [], ["python3", "-c", ENGINE, "yes" if network else "no"],
                                  {"ANTHROPIC_AUTH_TOKEN": MARK}, network, lambda: True)
    found = done.findings[0]
    check("the hostile program ran", found["code"] == 0, found["err"])
    return json.loads(found["out"]) | {"token": token}


def test_hostile_pull_request(work: Path) -> None:
    site, host = open_docker_site(work)
    try:
        problems = site.worker.runner.problems()
        check("the worker finds nothing wrong with this host", problems == [], str(problems))
        repo = site.project()
        for network in (False, True):
            name = "with packages" if network else "without packages"
            got = attack(site, repo, host, network)
            check(f"{name}: it finds nothing private of the engine", MARK not in got["seen"] + json.dumps(got["environ"]))
            check(f"{name}: it never sees the token that fetched the commits", got["token"] not in got["seen"])
            check(f"{name}: it is not root and cannot become it", got["uid"] != 0 and not got["root"], str(got["uid"]))
            check(f"{name}: it cannot stop the engine", not got["kill"])
            check(f"{name}: it cannot change the engine or its answer", got["wrote"] == [], str(got["wrote"]))
            check(f"{name}: it finds no Docker socket", not got["socket"])
            check(f"{name}: it reaches no other machine", got["reached"] == [], str(got["reached"]))
            check(f"{name}: without the engine's token the model refuses it", got["model"] == [401, 401], str(got["model"]))
            check(f"{name}: the package proxy lets it reach nothing else", got["proxied"] == [], str(got["proxied"]))
        check("no container and no network is left", left() == [], str(left()))
    finally:
        close(site)


def test_real_engine(work: Path) -> None:
    engine = "python3 /opt/nonslop/plugin/tools/prove/prove_cli.py --json --max-minutes 3"
    site, _ = open_docker_site(work, NONSLOP_ENGINE=engine)
    try:
        pull = site.pull(site.project())
        site.drain()
        review = site.db.one("SELECT * FROM reviews WHERE pr = ?", pull["number"]) or {}
        check("the review ran to its end", (review["state"], review["reason"]) == ("done", None), str(review["reason"]))
        check("the program in the container reached the model through the relay and the gateway", bool(site.claude.seen))
        check("what it used is on the account's bill", review["cost"] > 0, str(review["cost"]))
        check("the pull request has its result", site.check(pull)["status"] == "completed")
        check("no container and no network is left", left() == [], str(left()))
    finally:
        close(site)


if __name__ == "__main__":
    sys.exit(main("test_service_docker", globals()))
