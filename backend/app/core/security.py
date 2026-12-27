"""Password hashing (Argon2id), password policy, and JWT token helpers."""

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import threading
import time
from uuid import UUID, uuid4

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
import jwt
from jwt.exceptions import InvalidTokenError as PyJWTInvalidTokenError

from app.core.config import Settings, get_settings

ALLOWED_JWT_ALGORITHM = "HS256"
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128

_password_hasher = PasswordHasher(type=Type.ID)
# Equalizes work when login email does not match an existing account.
_DUMMY_PASSWORD_HASH = _password_hasher.hash("krikbuzz-dummy-verification-sentinel-00")


class TokenVerificationError(ValueError):
    """Raised when a JWT is malformed, expired, unsigned, or has an invalid signature."""


@dataclass(frozen=True)
class TokenPayload:
    """Validated claims extracted from an access token."""

    user_id: UUID
    role: str
    issued_at: int
    expires_at: int
    jti: str | None = None


def normalize_email(email: str) -> str:
    """Normalize email addresses consistently for storage and lookup."""
    return email.strip().lower()


def validate_password_policy(password: str) -> str:
    """Enforce password length and basic complexity without logging values."""
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters long.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"Password must not exceed {MAX_PASSWORD_LENGTH} characters.")
    if not password.strip():
        raise ValueError("Password cannot be blank.")

    has_lower = any(ch.islower() for ch in password)
    has_upper = any(ch.isupper() for ch in password)
    has_digit = any(ch.isdigit() for ch in password)
    has_symbol = any(not ch.isalnum() and not ch.isspace() for ch in password)
    classes_present = sum((has_lower, has_upper, has_digit, has_symbol))

    if classes_present < 2:
        raise ValueError(
            "Password must include at least two of: lowercase letters, "
            "uppercase letters, numbers, or symbols."
        )
    return password


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str | None) -> bool:
    """Verify a password against an Argon2id hash using constant-time verification."""
    if not password_hash:
        try:
            _password_hasher.verify(_DUMMY_PASSWORD_HASH, plain_password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            pass
        return False

    try:
        return _password_hasher.verify(password_hash, plain_password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def create_access_token(
    user_id: UUID,
    role: str,
    settings: Settings | None = None,
    expires_delta: timedelta | None = None,
) -> str:
    """Issue a signed HS256 JWT access token containing sub, role, iat, exp, and jti."""
    cfg = settings or get_settings()
    secret = cfg.require_secret_key()
    now = datetime.now(timezone.utc)
    lifetime = (
        expires_delta
        if expires_delta is not None
        else timedelta(minutes=cfg.access_token_expire_minutes)
    )
    expires_at = now + lifetime

    claims = {
        "sub": str(user_id),
        "role": role,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
        "jti": str(uuid4()),
    }
    return jwt.encode(claims, secret, algorithm=ALLOWED_JWT_ALGORITHM)


def decode_access_token(token: str, settings: Settings | None = None) -> TokenPayload:
    """Verify signature, algorithm, and expiry of an HS256 JWT access token."""
    cfg = settings or get_settings()
    secret = cfg.require_secret_key()

    if not token or not token.strip():
        raise TokenVerificationError("Token is missing.")

    try:
        payload = jwt.decode(
            token,
            secret,
            algorithms=[ALLOWED_JWT_ALGORITHM],
            options={"require": ["sub", "exp", "iat", "role"]},
        )
    except PyJWTInvalidTokenError as exc:
        raise TokenVerificationError("Invalid or expired token.") from exc

    sub = payload.get("sub")
    role = payload.get("role")
    if not isinstance(sub, str) or not isinstance(role, str) or role not in {"fan", "admin"}:
        raise TokenVerificationError("Invalid or expired token.")

    try:
        user_id = UUID(sub)
    except ValueError as exc:
        raise TokenVerificationError("Invalid or expired token.") from exc

    jti_raw = payload.get("jti")
    return TokenPayload(
        user_id=user_id,
        role=role,
        issued_at=int(payload["iat"]),
        expires_at=int(payload["exp"]),
        jti=str(jti_raw) if jti_raw is not None else None,
    )


class TokenRevocationStore:
    """Bounded thread-safe server-side JWT jti revocation store for logout invalidation."""

    def __init__(self, max_entries: int = 10_000) -> None:
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._revoked: OrderedDict[str, float] = OrderedDict()

    def _prune(self, now_ts: float) -> None:
        expired = [jti for jti, exp_ts in self._revoked.items() if exp_ts <= now_ts]
        for jti in expired:
            self._revoked.pop(jti, None)
        while len(self._revoked) > self._max_entries:
            self._revoked.popitem(last=False)

    def revoke(self, jti: str, expires_at: int | float) -> None:
        now_ts = time.time()
        with self._lock:
            self._prune(now_ts)
            if expires_at > now_ts:
                self._revoked[jti] = float(expires_at)
                self._revoked.move_to_end(jti)

    def is_revoked(self, jti: str | None) -> bool:
        if not jti:
            return False
        now_ts = time.time()
        with self._lock:
            exp_ts = self._revoked.get(jti)
            if exp_ts is None:
                return False
            if exp_ts <= now_ts:
                self._revoked.pop(jti, None)
                return False
            return True

    def clear(self) -> None:
        with self._lock:
            self._revoked.clear()


token_revocation_store = TokenRevocationStore()
