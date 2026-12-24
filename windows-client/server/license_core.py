from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

DEFAULT_FEATURES = ["windows", "uk", "us", "fonts", "chrome"]
PBKDF2_ITERATIONS = 240_000


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def parse_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def generate_keypair(private_path: Path, public_path: Path) -> None:
    if private_path.exists() or public_path.exists():
        raise FileExistsError("密钥文件已存在，拒绝覆盖。")
    private_path.parent.mkdir(parents=True, exist_ok=True)
    public_path.parent.mkdir(parents=True, exist_ok=True)
    private = Ed25519PrivateKey.generate()
    public = private.public_key()
    private_path.write_bytes(private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    public_path.write_bytes(public.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    try:
        private_path.chmod(0o600)
        public_path.chmod(0o644)
    except OSError:
        pass


def load_private(path: Path) -> Ed25519PrivateKey:
    key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("私钥不是 Ed25519。")
    return key


def load_public(path: Path) -> Ed25519PublicKey:
    key = serialization.load_pem_public_key(path.read_bytes())
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("公钥不是 Ed25519。")
    return key


def sign_payload(payload: dict[str, Any], private: Ed25519PrivateKey) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return b64url(raw) + "." + b64url(private.sign(raw))


def verify_payload(token: str, public: Ed25519PublicKey) -> dict[str, Any]:
    encoded, signature = token.split(".", 1)
    raw = b64url_decode(encoded)
    public.verify(b64url_decode(signature), raw)
    return json.loads(raw.decode("utf-8"))


def new_activation_code() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    chars = "".join(secrets.choice(alphabet) for _ in range(20))
    return "CEC-" + "-".join(chars[i:i + 5] for i in range(0, 20, 5))


def new_refresh_token() -> str:
    return secrets.token_urlsafe(40)


def hash_secret(value: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", value.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${b64url(salt)}${b64url(digest)}"


def verify_secret(value: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt, expected = encoded.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        actual = hashlib.pbkdf2_hmac("sha256", value.encode("utf-8"), b64url_decode(salt), int(iterations))
        return hmac.compare_digest(actual, b64url_decode(expected))
    except (ValueError, TypeError):
        return False


@contextmanager
def open_db(path: Path, row_factory: Any = None) -> Iterator[sqlite3.Connection]:
    """Open a SQLite connection that is always committed/rolled back and closed."""
    db = sqlite3.connect(path, timeout=10)
    if row_factory is not None:
        db.row_factory = row_factory
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def init_db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open_db(path) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript("""
CREATE TABLE IF NOT EXISTS licenses (
  id TEXT PRIMARY KEY,
  customer_id TEXT NOT NULL,
  activation_hash TEXT NOT NULL,
  max_devices INTEGER NOT NULL,
  features TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  revoked INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS devices (
  id TEXT PRIMARY KEY,
  license_id TEXT NOT NULL,
  installation_id TEXT NOT NULL,
  device_name TEXT NOT NULL,
  refresh_hash TEXT NOT NULL,
  created_at TEXT NOT NULL,
  last_seen TEXT NOT NULL,
  UNIQUE(license_id, installation_id),
  FOREIGN KEY(license_id) REFERENCES licenses(id)
);
""")


def issue_license(db_path: Path, customer_id: str, days: int, max_devices: int, features: list[str] | None = None) -> dict[str, Any]:
    init_db(db_path)
    license_id = uuid.uuid4().hex
    code = new_activation_code()
    now = utc_now()
    expires = now + timedelta(days=days)
    with open_db(db_path) as db:
        db.execute(
            "INSERT INTO licenses VALUES (?,?,?,?,?,?,0,?)",
            (license_id, customer_id, hash_secret(code), max_devices, json.dumps(features or DEFAULT_FEATURES), iso(expires), iso(now)),
        )
    return {"licenseId": license_id, "activationCode": code, "customerId": customer_id, "expiresAt": iso(expires), "maxDevices": max_devices}


class ServiceError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class LicenseService:
    def __init__(self, db_path: Path, private_key_path: Path):
        init_db(db_path)
        self.db_path = db_path
        self.private = load_private(private_key_path)

    def _connect(self) -> Any:
        return open_db(self.db_path, sqlite3.Row)

    def _signed(self, license_row: sqlite3.Row, device_row: sqlite3.Row) -> dict[str, Any]:
        now = utc_now()
        payload = {
            "v": 1,
            "licenseId": license_row["id"],
            "customerId": license_row["customer_id"],
            "deviceId": device_row["id"],
            "installationId": device_row["installation_id"],
            "features": json.loads(license_row["features"]),
            "maxDevices": license_row["max_devices"],
            "iat": iso(now),
            "revalidateAfter": iso(now + timedelta(hours=24)),
            "exp": license_row["expires_at"],
        }
        refresh = new_refresh_token()
        with self._connect() as db:
            db.execute("UPDATE devices SET refresh_hash=?, last_seen=? WHERE id=?", (hash_secret(refresh), iso(now), device_row["id"]))
        return {"ok": True, "license": sign_payload(payload, self.private), "refreshToken": refresh, "serverTime": iso(now)}

    def activate(self, request: dict[str, Any]) -> dict[str, Any]:
        code = str(request.get("activationCode") or "").strip()
        installation_id = str(request.get("installationId") or "").strip()
        device_name = str(request.get("deviceName") or "Windows")[:200]
        if not code or not installation_id:
            raise ServiceError(400, "activationCode 和 installationId 必填。")
        with self._connect() as db:
            rows = db.execute("SELECT * FROM licenses WHERE revoked=0").fetchall()
        selected = next((row for row in rows if verify_secret(code, row["activation_hash"])), None)
        if not selected:
            raise ServiceError(401, "激活码无效或已吊销。")
        if parse_iso(selected["expires_at"]) <= utc_now():
            raise ServiceError(403, "许可证已过期。")
        with self._connect() as db:
            existing = db.execute("SELECT * FROM devices WHERE license_id=? AND installation_id=?", (selected["id"], installation_id)).fetchone()
            if existing:
                return self._signed(selected, existing)
            count = db.execute("SELECT COUNT(*) FROM devices WHERE license_id=?", (selected["id"],)).fetchone()[0]
            if count >= selected["max_devices"]:
                raise ServiceError(403, "许可证设备数量已达上限。")
            device_id = uuid.uuid4().hex
            now = iso(utc_now())
            db.execute(
                "INSERT INTO devices VALUES (?,?,?,?,?,?,?)",
                (device_id, selected["id"], installation_id, device_name, hash_secret(new_refresh_token()), now, now),
            )
            device = db.execute("SELECT * FROM devices WHERE id=?", (device_id,)).fetchone()
        return self._signed(selected, device)

    def _refresh_device(self, request: dict[str, Any]) -> tuple[sqlite3.Row, sqlite3.Row]:
        license_id = str(request.get("licenseId") or "")
        device_id = str(request.get("deviceId") or "")
        refresh = str(request.get("refreshToken") or "")
        with self._connect() as db:
            license_row = db.execute("SELECT * FROM licenses WHERE id=?", (license_id,)).fetchone()
            device_row = db.execute("SELECT * FROM devices WHERE id=? AND license_id=?", (device_id, license_id)).fetchone()
        if not license_row or not device_row or not refresh or not verify_secret(refresh, device_row["refresh_hash"]):
            raise ServiceError(401, "刷新凭据无效，请重新激活。")
        if license_row["revoked"]:
            raise ServiceError(403, "许可证已吊销。")
        if parse_iso(license_row["expires_at"]) <= utc_now():
            raise ServiceError(403, "许可证已过期。")
        return license_row, device_row

    def refresh(self, request: dict[str, Any]) -> dict[str, Any]:
        license_row, device_row = self._refresh_device(request)
        return self._signed(license_row, device_row)

    def deactivate(self, request: dict[str, Any]) -> dict[str, Any]:
        license_row, device_row = self._refresh_device(request)
        with self._connect() as db:
            db.execute("DELETE FROM devices WHERE id=?", (device_row["id"],))
        return {"ok": True, "licenseId": license_row["id"], "deviceId": device_row["id"]}
