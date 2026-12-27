"""Settings: secrets and addresses come from the environment, prices and limits from one TOML file."""
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
DEFAULT_PLANS = HERE.parent / "config" / "plans.toml"
MICROS = 1_000_000
LOOPBACK = ("localhost", "127.0.0.1", "::1")


class ConfigProblem(Exception):
    """A setting the operator has to fix; the message says which one."""


def micros(dollars: float) -> int:
    return round(dollars * MICROS)


@dataclass(frozen=True)
class Plan:
    key: str
    name: str
    seat_price: float = 0
    stripe_price: str = ""
    private_org_repos: bool = False
    own_key_included: bool = False
    monthly_cap: float = 0
    seat_cap: float = 0
    reviews_per_day: int = 0
    concurrent: int = 1
    retention_days: int = 90


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_read: float
    cache_write: float
    cache_write_1h: float

    def cost(self, usage: Mapping[str, int]) -> int:
        """Micro-dollars: a dollar per million tokens is one micro-dollar per token."""
        return round(sum(getattr(self, name) * usage.get(name, 0) for name in
                         ("input", "output", "cache_read", "cache_write", "cache_write_1h")))


@dataclass(frozen=True)
class Config:
    url: str = "http://localhost:8080"
    data: Path = Path("/data")
    database_url: str = ""
    master_key: str = ""

    webhook_mode: str = "push"
    billing: str = "off"
    stripe_key: str = field(default="", repr=False)
    stripe_webhook_secret: str = field(default="", repr=False)
    anthropic_key: str = field(default="", repr=False)
    claude_oauth: str = field(default="", repr=False)
    own_key: str = ""  # `api` or `login`: which of the two the gateway has, for the programs that do not get it
    github_url: str = "https://github.com"
    github_api: str = "https://api.github.com"
    stripe_api: str = "https://api.stripe.com"
    anthropic_api: str = "https://api.anthropic.com"
    docker: str = "docker"
    runner_image: str = "nonslop-runner"
    runtime: str = ""
    relay: str = ""
    relay_address: str = "relay:8787"
    packages: str = ""
    packages_address: str = "packages:8788"
    fetch_network: str = "bridge"
    engine: str = "python3 /opt/nonslop/plugin/cli/nonslop prove --json"
    job_timeout: int = 2700
    job_memory: str = "6g"
    job_cpus: str = "2"
    job_disk: str = "4g"
    workers: int = 1
    push_delay: int = 45
    backup_keep: int = 14
    plans: Mapping[str, Plan] = field(default_factory=dict)
    prices: Mapping[str, Price] = field(default_factory=dict)
    models: tuple[str, ...] = ()
    default_model: str = ""
    review_cap: float = 0
    own_key_daily_cap: float = 0
    own_key_account_daily_cap: float = 0
    prices_final: bool = False
    allow_live: bool = False
    currency: str = "usd"
    operator: str = ""
    terms_url: str = ""
    privacy_url: str = ""
    support_email: str = ""

    @property
    def self_hosted(self) -> bool:
        return self.billing == "off"

    @property
    def lends_key(self) -> bool:
        """Whether the service has a model key of its own for its accounts."""
        return bool(self.anthropic_key or self.claude_oauth or self.own_key)

    @property
    def secure(self) -> bool:
        return self.url.startswith("https://")

    def plan(self, key: str) -> Plan:
        return self.plans["self"] if self.self_hosted else self.plans[key]


TEXT = {"url": "NONSLOP_URL", "database_url": "NONSLOP_DATABASE_URL", "master_key": "NONSLOP_MASTER_KEY",
        "own_key": "NONSLOP_OWN_KEY", "webhook_mode": "NONSLOP_WEBHOOKS", "billing": "NONSLOP_BILLING",
        "stripe_key": "STRIPE_SECRET_KEY", "stripe_webhook_secret": "STRIPE_WEBHOOK_SECRET",
        "anthropic_key": "NONSLOP_ANTHROPIC_API_KEY", "claude_oauth": "NONSLOP_CLAUDE_OAUTH_TOKEN",
        "github_url": "NONSLOP_GITHUB_URL", "github_api": "NONSLOP_GITHUB_API", "stripe_api": "NONSLOP_STRIPE_API",
        "anthropic_api": "NONSLOP_ANTHROPIC_API", "docker": "NONSLOP_DOCKER", "runner_image": "NONSLOP_RUNNER_IMAGE",
        "runtime": "NONSLOP_RUNTIME", "relay": "NONSLOP_RELAY",
        "relay_address": "NONSLOP_RELAY_ADDRESS", "packages": "NONSLOP_PACKAGES",
        "packages_address": "NONSLOP_PACKAGES_ADDRESS", "fetch_network": "NONSLOP_FETCH_NETWORK",
        "engine": "NONSLOP_ENGINE", "job_memory": "NONSLOP_JOB_MEMORY", "job_cpus": "NONSLOP_JOB_CPUS",
        "job_disk": "NONSLOP_JOB_DISK"}
ADDRESSES = ("url", "github_url", "github_api", "stripe_api", "anthropic_api")
NUMBERS = {"job_timeout": "NONSLOP_JOB_TIMEOUT", "workers": "NONSLOP_WORKERS", "push_delay": "NONSLOP_PUSH_DELAY",
           "backup_keep": "NONSLOP_BACKUP_KEEP"}


def read_setting(env: Mapping[str, str], name: str) -> str:
    """NAME, or the contents of the file NAME_FILE names (Docker secrets); an empty value counts as not set."""
    file = env.get(f"{name}_FILE", "").strip()
    if not file:
        return env.get(name, "").strip()
    try:
        return Path(file).read_text(encoding="utf-8").strip()
    except OSError as error:
        raise ConfigProblem(f"{name}_FILE: cannot read {file}: {error.strerror}") from error


def check_address(name: str, value: str) -> str:
    """An http address is accepted for this machine only: tokens would cross the network in the clear."""
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.query or parts.fragment:
        raise ConfigProblem(f"{name}={value!r} is not a web address such as https://review.example.com")
    if parts.scheme == "http" and parts.hostname not in LOOPBACK:
        raise ConfigProblem(f"{name}={value!r} must use https (http works for localhost only)")
    return value.rstrip("/")


def load_plans(path: Path) -> dict:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ConfigProblem(f"{path}: {error}") from error
    try:
        plans = {key: Plan(key=key, **values) for key, values in raw["plans"].items()}
        prices = {key: Price(**values) for key, values in raw["prices"].items()}
        model, service = raw["model"], raw["service"]
        settings = {"plans": plans, "prices": prices, "models": tuple(model["allowed"]),
                    "default_model": model["default"], "review_cap": float(model["review_cap"]),
                    "own_key_daily_cap": float(service["own_key_daily_cap"]),
                    "own_key_account_daily_cap": float(service["own_key_account_daily_cap"]),
                    "prices_final": raw["prices_final"] is True,
                    "allow_live": raw["allow_live_payments"] is True, "currency": raw["currency"],
                    **{key: service[key] for key in ("operator", "terms_url", "privacy_url", "support_email")}}
    except (KeyError, TypeError, ValueError) as error:
        raise ConfigProblem(f"{path}: missing or wrong entry: {error}") from error
    if missing := {"self", "free"} - plans.keys():
        raise ConfigProblem(f"{path}: no [plans.{sorted(missing)[0]}]")
    if unpriced := [name for name in settings["models"] if name not in prices]:
        raise ConfigProblem(f"{path}: no [prices.{unpriced[0]}], so its cost could not be capped")
    if settings["default_model"] not in settings["models"]:
        raise ConfigProblem(f"{path}: [model] default is not in allowed")
    for name in ("terms_url", "privacy_url"):
        if settings[name]:
            check_address(name, settings[name])
    return settings


def load(env: Mapping[str, str] | None = None) -> Config:
    env = os.environ if env is None else env
    values: dict = {key: text for key, name in TEXT.items() if (text := read_setting(env, name))}
    for key, name in NUMBERS.items():
        if text := read_setting(env, name):
            if not text.isdecimal():
                raise ConfigProblem(f"{name}={text!r} is not a whole number")
            values[key] = int(text)
    values["data"] = Path(env.get("NONSLOP_DATA") or "/data")
    local = urlsplit(values.get("url", Config.url)).hostname in LOOPBACK
    values.setdefault("webhook_mode", "poll" if local else "push")  # GitHub cannot reach a machine at home
    values.update(load_plans(Path(env.get("NONSLOP_PLANS") or DEFAULT_PLANS)))
    values |= {key: check_address(TEXT[key], values[key]) for key in ADDRESSES if key in values}
    config = Config(**values)
    check(config)
    return config


def check(config: Config) -> None:
    if config.webhook_mode not in ("push", "poll"):
        raise ConfigProblem(f"NONSLOP_WEBHOOKS={config.webhook_mode!r}: use push or poll")
    if config.billing not in ("off", "stripe"):
        raise ConfigProblem(f"NONSLOP_BILLING={config.billing!r}: use off or stripe")
    if config.workers < 1:
        raise ConfigProblem("NONSLOP_WORKERS must be at least 1")
    if config.anthropic_key and not config.anthropic_key.startswith("sk-ant-api"):
        raise ConfigProblem("NONSLOP_ANTHROPIC_API_KEY is not an API key from the Claude Console (sk-ant-api...)")
    if config.self_hosted:
        return
    if config.claude_oauth or "login" in config.own_key:
        raise ConfigProblem("NONSLOP_CLAUDE_OAUTH_TOKEN is your personal Claude login. It works for reviews of your "
                            "own projects (NONSLOP_BILLING=off), never for customers. Use an API key.")
    if "_live_" in config.stripe_key[:8] and not config.allow_live:
        raise ConfigProblem("STRIPE_SECRET_KEY is a live key, and allow_live_payments is false in the plans file")
    if config.allow_live and not config.prices_final:
        raise ConfigProblem("allow_live_payments is true, and prices_final is false in the plans file")
