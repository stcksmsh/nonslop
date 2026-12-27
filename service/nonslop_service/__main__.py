"""The programs of the service: python3 -m nonslop_service <command>."""
import argparse
import asyncio
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path

from . import VERSION, auth, maintenance, relay
from .billing import load_billing
from .config import Config, ConfigProblem, load
from .core import Service
from .crypto import load_vault
from .dashboard import open_site
from .db import Database
from .gateway import Server
from .pages import WORKER_SILENT
from .runner import Runner
from .web import Web
from .worker import Worker

log = logging.getLogger("service")


def open_service(config: Config) -> Service:
    config.data.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = Database(config.data / "service.db", config.database_url)
    db.migrate()
    return Service(config, db, load_vault(config))


def address(text: str) -> tuple[str, int]:
    host, _, port = text.rpartition(":")
    return host or "0.0.0.0", int(port)


def drop_root(data: Path) -> None:
    """The worker's container starts as root, because only then can it join the group of the Docker socket, whatever its
    number is on this machine. It goes on as the user who owns the data."""
    owner = data.stat()
    if os.geteuid() == 0 and owner.st_uid:
        socket = Path("/var/run/docker.sock")
        os.setgroups([socket.stat().st_gid] if socket.exists() else [])
        os.setgid(owner.st_gid)
        os.setuid(owner.st_uid)


def until_stopped(server: Web | Server) -> None:
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: threading.Thread(target=server.shutdown).start())
    server.serve_forever()
    server.server_close()


def serve(service: Service, listen: str) -> None:
    config = service.config
    if not (config.self_hosted or config.stripe_webhook_secret):
        raise ConfigProblem("NONSLOP_BILLING=stripe needs STRIPE_WEBHOOK_SECRET (whsec_...)")
    server = Web(address(listen), open_site(service))
    log.info("the pages are at %s", config.url)
    if service.github.app() is None:
        log.info("first step: create the GitHub App. Its address comes from: %s", auth.SETUP_COMMAND)
    until_stopped(server)


def doctor(service: Service) -> list[str]:
    """Everything that would keep a review from happening. It runs where the worker runs."""
    config = service.config
    found = [f"Docker: {one}" for one in Runner(config).problems()]
    found += [f"Stripe: {one}" for one in load_billing(service).problems()]
    if service.github.app() is None:
        found.append(f"GitHub: no app yet, its address comes from: {auth.SETUP_COMMAND}")
    if time.time() - float(service.db.get("chore:heartbeat") or 0) > WORKER_SILENT:
        found.append("the worker has not been heard from in the last ten minutes")
    if config.self_hosted and not config.lends_key:
        found.append("no model key for everybody: each account has to save its own in its settings")
    if not config.self_hosted:
        found += [f"plans file: {name} is empty" for name in ("operator", "terms_url", "privacy_url", "support_email")
                  if not getattr(config, name)]
    return found


def delete(service: Service, login: str) -> str:
    account = service.db.one("SELECT * FROM accounts WHERE lower(login) = lower(?)", login)
    if account is None:
        raise ConfigProblem(f"there is no account {login}")
    service.schedule_deletion(account["id"], "operator", 0)
    return f"{login} is deleted by the worker within minutes"


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="nonslop_service", description=__doc__)
    top.add_argument("--version", action="version", version=VERSION)
    commands = top.add_subparsers(dest="command", required=True)
    for name, text, listen in (("serve", "the pages and the webhooks", ":8080"), ("gateway", "the way to the model", ":8788"),
                               ("relay", "the door from the reviews to the gateway", ":8787")):
        one = commands.add_parser(name, help=text)
        one.add_argument("--listen", default=listen)
        if name == "relay":
            one.add_argument("--target", default="gateway:8788")
    commands.add_parser("worker", help="runs the reviews")
    commands.add_parser("doctor", help="says what is missing")
    commands.add_parser("setup-link", help="prints the address that creates the GitHub App; it works once, for an hour")
    commands.add_parser("forget-app", help="drops a GitHub App that was deleted at GitHub, so that a new one can be made")
    commands.add_parser("backup", help="writes a backup next to the database")
    commands.add_parser("restore", help="puts a backup in place; stop the service first").add_argument("file", type=Path)
    commands.add_parser("delete", help="deletes an account and all it has").add_argument("login")
    return top


def run(asked: argparse.Namespace) -> int:
    if asked.command == "relay":  # it stands next to untrusted code, so it is started without any setting
        asyncio.run(relay.serve(asked.listen, asked.target))
        return 0
    config = load()
    if config.data.is_dir():
        drop_root(config.data)
    if asked.command == "restore":
        print("\n".join([*maintenance.restore(config, load_vault(config), asked.file), "restored"]))
        return 0
    if asked.command == "backup":
        print(maintenance.backup(config))
        return 0
    service = open_service(config)
    match asked.command:
        case "serve":
            serve(service, asked.listen)
        case "gateway":
            until_stopped(Server(address(asked.listen), service))
        case "worker":
            Worker(service).run()
        case "setup-link":
            print(auth.setup_link(service))
        case "forget-app":
            auth.forget_app(service)
            print("forgotten. setup-link prints the address for a new one")
        case "delete":
            print(delete(service, asked.login))
        case "doctor":
            found = doctor(service)
            print("\n".join(found or ["all good"]))
            return 1 if found else 0
    return 0


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        return run(parser().parse_args())
    except ConfigProblem as problem:
        print(f"nonslop_service: {problem}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
