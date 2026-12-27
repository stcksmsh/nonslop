"""Encryption at rest and request signatures. AES-GCM and RSA come from `cryptography`; the standard library has neither."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .config import Config, ConfigProblem

KEY_BYTES = 32


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def digest(text: str | bytes) -> str:
    return hashlib.sha256(text.encode() if isinstance(text, str) else text).hexdigest()


def key_id(key: bytes) -> str:
    return hashlib.sha256(b"nonslop key id" + key).hexdigest()[:8]


class Vault:
    """Seals secrets with AES-256-GCM. `place` names the row a secret belongs to, so it opens nowhere else."""

    def __init__(self, keys: list[bytes]) -> None:
        self.keys = {key_id(key): key for key in keys}
        self.current = key_id(keys[0])

    def seal(self, text: str, place: str) -> str:
        nonce = secrets.token_bytes(12)
        sealed = AESGCM(self.keys[self.current]).encrypt(nonce, text.encode(), place.encode())
        return f"v1.{self.current}.{b64(nonce + sealed)}"

    def open(self, sealed: str, place: str) -> str:
        _, name, body = f"{sealed}..".split(".")[:3]
        if name not in self.keys:
            raise ConfigProblem(f"the secret for {place} was sealed with master key {name!r}, which is not configured")
        try:
            raw = unb64(body)
            return AESGCM(self.keys[name]).decrypt(raw[:12], raw[12:], place.encode()).decode()
        except (InvalidTag, ValueError) as error:
            raise ConfigProblem(f"the stored secret for {place} was changed or belongs elsewhere") from error


def parse_key(text: str) -> bytes:
    try:
        key = unb64(text.strip())
    except ValueError as error:
        raise ConfigProblem("the master key is not base64") from error
    if len(key) != KEY_BYTES:
        raise ConfigProblem(f"the master key must be {KEY_BYTES} bytes in base64, not {len(key)}")
    return key


def keep(path: Path, text: str) -> str:
    """Writes a private file only if there is none, and returns what the file holds: two processes may race here."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    draft = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    with os.fdopen(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as file:
        file.write(text + "\n")
    try:
        os.link(draft, path)
    except FileExistsError:
        text = path.read_text(encoding="utf-8").strip()
    finally:
        draft.unlink()
    return text


def load_vault(config: Config) -> Vault:
    """NONSLOP_MASTER_KEY may list several keys, newest first: the first seals, all of them open."""
    text = config.master_key or keep(config.data / "secrets" / "master", b64(secrets.token_bytes(KEY_BYTES)))
    return Vault([parse_key(part) for part in text.replace(",", " ").split()])


def setup_token(config: Config) -> str:
    return config.setup_token or keep(config.data / "secrets" / "setup", secrets.token_urlsafe(24))


def app_jwt(app_id: str, private_key: str, now: float | None = None) -> str:
    """The ten minute token a GitHub App signs in with. Backdated a minute for clock drift, as GitHub advises."""
    issued = int(now or time.time()) - 60
    head = b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    body = b64(json.dumps({"iat": issued, "exp": issued + 600, "iss": app_id}).encode())
    key = serialization.load_pem_private_key(private_key.encode(), password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ConfigProblem("the GitHub App's private key is not an RSA key")
    signature = key.sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{body}.{b64(signature)}"


def github_signature_ok(secret: str, body: bytes, header: str) -> bool:
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return bool(secret) and hmac.compare_digest(expected.encode(), header.encode())


def stripe_signature_ok(secret: str, body: bytes, header: str, now: float, tolerance: int = 300) -> bool:
    """Stripe-Signature is `t=<time>,v1=<hex>[,v1=<hex>]`: two v1 entries while a secret is being rolled."""
    pairs = [part.split("=", 1) for part in header.split(",") if "=" in part]
    stamp = next((value for key, value in pairs if key.strip() == "t"), "")
    if not secret or not stamp.isdecimal() or abs(now - int(stamp)) > tolerance:
        return False
    expected = hmac.new(secret.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest().encode()
    return any(hmac.compare_digest(expected, value.encode()) for key, value in pairs if key.strip() == "v1")
