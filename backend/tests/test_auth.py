"""Tests for Argon2id password security, JWT auth, RBAC dependencies, and admin bootstrap."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import jwt
from pydantic import SecretStr, ValidationError
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.dependencies import get_current_user, require_admin, require_authenticated_user
from app.core.config import BACKEND_ENV_FILE, Settings, get_settings
from app.core.security import (
    ALLOWED_JWT_ALGORITHM,
    TokenVerificationError,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from app.db.base import Base
from app.db.bootstrap_admin import bootstrap_admin_user
from app.db.session import get_db
from app.main import app
from app.models import User

TEST_SECRET = "krikbuzz-test-jwt-secret-key-at-least-32-chars!"
OTHER_SECRET = "different-secret-key-for-invalid-signature-tests!"
SAMPLE_PASSWORD = "secure-password"


def _create_test_session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fks(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _configure_auth_env(monkeypatch: pytest.MonkeyPatch, secret: str = TEST_SECRET) -> None:
    monkeypatch.setenv("SECRET_KEY", secret)
    monkeypatch.setenv("ACCESS_TOKEN_EXPIRE_MINUTES", "60")
    get_settings.cache_clear()


def _override_db(session_factory: sessionmaker[Session]):
    def _dep():
        with session_factory() as db:
            yield db

    return _dep


def test_config_resolves_backend_env_relative_to_config_file() -> None:
    assert BACKEND_ENV_FILE.name == ".env"
    assert BACKEND_ENV_FILE.parent.name == "backend"
    assert Settings.model_config["env_file"] == BACKEND_ENV_FILE


def test_secret_key_validation_masks_value_and_rejects_short_keys() -> None:
    short_key = "too-short-secret"
    with pytest.raises(ValidationError) as exc_info:
        Settings(_env_file=None, secret_key=short_key)
    assert short_key not in str(exc_info.value)

    settings = Settings(_env_file=None, secret_key=TEST_SECRET)
    assert settings.is_auth_configured is True
    assert TEST_SECRET not in repr(settings)
    assert TEST_SECRET not in str(settings.model_dump())


def test_argon2id_hashing_and_constant_time_verification() -> None:
    hashed = hash_password(SAMPLE_PASSWORD)

    assert hashed.startswith("$argon2id$")
    assert SAMPLE_PASSWORD not in hashed
    assert verify_password(SAMPLE_PASSWORD, hashed) is True
    assert verify_password("wrong-password", hashed) is False
    assert verify_password(SAMPLE_PASSWORD, None) is False
    assert verify_password(SAMPLE_PASSWORD, "not-a-valid-hash") is False


def test_signup_creates_hashed_fan_account_and_normalizes_email(monkeypatch) -> None:
    _configure_auth_env(monkeypatch)
    engine, session_factory = _create_test_session_factory()
    app.dependency_overrides[get_db] = _override_db(session_factory)
    try:
        client = TestClient(app)
        response = client.post(
            "/api/auth/signup",
            json={
                "email": "  Fan@Example.COM ",
                "password": SAMPLE_PASSWORD,
                "name": "  Cricket Fan  ",
            },
        )
        assert response.status_code == 201
        data = response.json()
        assert data["token"]
        assert data["user"]["email"] == "fan@example.com"
        assert data["user"]["name"] == "Cricket Fan"
        assert data["user"]["role"] == "fan"
        assert "password_hash" not in data["user"]
        assert "password" not in response.text

        with session_factory() as db:
            persisted = db.scalar(select(User))
            assert persisted is not None
            assert persisted.email == "fan@example.com"
            assert persisted.role == "fan"
            assert persisted.is_active is True
            assert persisted.password_hash is not None
            assert persisted.password_hash.startswith("$argon2id$")
            assert persisted.password_hash != SAMPLE_PASSWORD

        # Duplicate normalized email rejected.
        dup = client.post(
            "/api/auth/signup",
            json={
                "email": "fan@example.com",
                "password": SAMPLE_PASSWORD,
                "name": "Duplicate Fan",
            },
        )
        assert dup.status_code == 409
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()
        engine.dispose()


def test_signup_rejects_invalid_input_and_admin_role_escalation(monkeypatch) -> None:
    _configure_auth_env(monkeypatch)
    engine, session_factory = _create_test_session_factory()
    app.dependency_overrides[get_db] = _override_db(session_factory)
    try:
        client = TestClient(app)

        # Public signup must reject client-supplied role='admin'.
        escalation = client.post(
            "/api/auth/signup",
            json={
                "email": "hacker@example.com",
                "password": SAMPLE_PASSWORD,
                "name": "Not Admin",
                "role": "admin",
            },
        )
        assert escalation.status_code == 422

        # Weak password (single character class) and invalid email rejected.
        weak = client.post(
            "/api/auth/signup",
            json={
                "email": "fan@example.com",
                "password": "onlylowercaseletters",
                "name": "Fan",
            },
        )
        assert weak.status_code == 422

        bad_email = client.post(
            "/api/auth/signup",
            json={"email": "not-an-email", "password": SAMPLE_PASSWORD, "name": "Fan"},
        )
        assert bad_email.status_code == 422

        # Confirm zero rows were inserted.
        with session_factory() as db:
            assert db.scalars(select(User)).all() == []
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()
        engine.dispose()


def test_signup_handles_unique_email_race_and_rolls_back(monkeypatch) -> None:
    _configure_auth_env(monkeypatch)
    engine, session_factory = _create_test_session_factory()

    with session_factory() as db:
        db.add(User(name="Existing", email="race@example.com", password_hash=hash_password(SAMPLE_PASSWORD)))
        db.commit()

    app.dependency_overrides[get_db] = _override_db(session_factory)
    try:
        # Simulate pre-check missing the row so DB unique constraint triggers rollback.
        with patch("app.services.auth.Session.scalar", return_value=None):
            client = TestClient(app)
            response = client.post(
                "/api/auth/signup",
                json={
                    "email": "race@example.com",
                    "password": SAMPLE_PASSWORD,
                    "name": "Racer",
                },
            )
        assert response.status_code == 409
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()
        engine.dispose()


def test_signup_and_login_fail_closed_when_secret_key_missing(monkeypatch) -> None:
    monkeypatch.delenv("SECRET_KEY", raising=False)
    isolated_settings = Settings(_env_file=None)
    get_settings.cache_clear()
    engine, session_factory = _create_test_session_factory()
    app.dependency_overrides[get_db] = _override_db(session_factory)
    try:
        with patch("app.services.auth.get_settings", return_value=isolated_settings):
            client = TestClient(app)
            resp = client.post(
                "/api/auth/signup",
                json={"email": "fan@example.com", "password": SAMPLE_PASSWORD, "name": "Fan"},
            )
            assert resp.status_code == 503
            login_resp = client.post(
                "/api/auth/login",
                json={"email": "fan@example.com", "password": SAMPLE_PASSWORD},
            )
            assert login_resp.status_code == 503
        with session_factory() as db:
            assert db.scalars(select(User)).all() == []
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()
        engine.dispose()


def test_login_valid_invalid_unknown_and_inactive_accounts(monkeypatch) -> None:
    _configure_auth_env(monkeypatch)
    engine, session_factory = _create_test_session_factory()
    app.dependency_overrides[get_db] = _override_db(session_factory)
    try:
        client = TestClient(app)
        created = client.post(
            "/api/auth/signup",
            json={"email": "fan@example.com", "password": SAMPLE_PASSWORD, "name": "Cricket Fan"},
        )
        assert created.status_code == 201

        # Valid login (case-insensitive email)
        ok = client.post(
            "/api/auth/login",
            json={"email": "FAN@example.com", "password": SAMPLE_PASSWORD},
        )
        assert ok.status_code == 200
        payload = ok.json()
        assert payload["user"]["email"] == "fan@example.com"
        assert payload["user"]["role"] == "fan"
        assert "password_hash" not in payload["user"]

        # Wrong password & unknown email return identical generic 401
        wrong_pw = client.post(
            "/api/auth/login",
            json={"email": "fan@example.com", "password": "wrong-password-1"},
        )
        unknown = client.post(
            "/api/auth/login",
            json={"email": "nobody@example.com", "password": SAMPLE_PASSWORD},
        )
        assert wrong_pw.status_code == 401
        assert unknown.status_code == 401
        assert wrong_pw.json() == unknown.json()

        # Inactive account rejected with generic 401
        with session_factory() as db:
            user = db.scalar(select(User).where(User.email == "fan@example.com"))
            assert user is not None
            user.is_active = False
            db.commit()

        inactive = client.post(
            "/api/auth/login",
            json={"email": "fan@example.com", "password": SAMPLE_PASSWORD},
        )
        assert inactive.status_code == 401
        assert inactive.json() == wrong_pw.json()
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()
        engine.dispose()


def test_jwt_validation_rejects_expired_wrong_signature_wrong_alg_and_malformed() -> None:
    settings = Settings(_env_file=None, secret_key=SecretStr(TEST_SECRET))
    other_settings = Settings(_env_file=None, secret_key=SecretStr(OTHER_SECRET))

    engine, session_factory = _create_test_session_factory()
    with session_factory() as db:
        user = User(name="Fan", email="jwt@example.com", role="fan", is_active=True)
        db.add(user)
        db.commit()
        user_id = user.id
    engine.dispose()

    valid = create_access_token(user_id=user_id, role="fan", settings=settings)
    decoded = decode_access_token(valid, settings=settings)
    assert decoded.user_id == user_id
    assert decoded.role == "fan"

    # Expired token
    expired = create_access_token(
        user_id=user_id,
        role="fan",
        settings=settings,
        expires_delta=timedelta(seconds=-10),
    )
    with pytest.raises(TokenVerificationError):
        decode_access_token(expired, settings=settings)

    # Wrong signature
    with pytest.raises(TokenVerificationError):
        decode_access_token(valid, settings=other_settings)

    # Disallowed algorithm ('none')
    now = datetime.now(timezone.utc)
    unsigned = jwt.encode(
        {
            "sub": str(user_id),
            "role": "admin",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=30)).timestamp()),
        },
        "",
        algorithm="none",
    )
    with pytest.raises(TokenVerificationError):
        decode_access_token(unsigned, settings=settings)

    # Wrong HS algorithm (HS512 instead of pinned HS256)
    hs512_secret = TEST_SECRET + "-extended-to-64-plus-bytes-for-sha512-key-length"
    hs512 = jwt.encode(
        {
            "sub": str(user_id),
            "role": "fan",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=30)).timestamp()),
        },
        hs512_secret,
        algorithm="HS512",
    )
    with pytest.raises(TokenVerificationError):
        decode_access_token(hs512, settings=settings)
    assert ALLOWED_JWT_ALGORITHM == "HS256"

    # Malformed token
    with pytest.raises(TokenVerificationError):
        decode_access_token("not.a.jwt", settings=settings)


def test_authorization_dependencies_use_live_db_role_and_active_state(monkeypatch) -> None:
    _configure_auth_env(monkeypatch)
    engine, session_factory = _create_test_session_factory()

    test_app = FastAPI()
    test_app.dependency_overrides[get_db] = _override_db(session_factory)

    @test_app.get("/fan-area")
    def fan_area(user: User = Depends(require_authenticated_user)):
        return {"id": str(user.id), "role": user.role}

    @test_app.get("/admin-area")
    def admin_area(user: User = Depends(require_admin)):
        return {"id": str(user.id), "role": user.role}

    @test_app.get("/me-check")
    def me_check(user: User = Depends(get_current_user)):
        return {"email": user.email}

    app.dependency_overrides[get_db] = _override_db(session_factory)
    try:
        main_client = TestClient(app)
        rbac_client = TestClient(test_app)

        # Missing & malformed bearer token rejected
        assert main_client.get("/api/auth/me").status_code == 401
        assert main_client.get("/api/auth/me", headers={"Authorization": "Bearer bad"}).status_code == 401

        # First registered user must remain 'fan' (never auto-promoted to admin)
        signup = main_client.post(
            "/api/auth/signup",
            json={"email": "first@example.com", "password": SAMPLE_PASSWORD, "name": "First Fan"},
        )
        token = signup.json()["token"]
        headers = {"Authorization": f"Bearer {token}"}

        assert main_client.get("/api/auth/me", headers=headers).status_code == 200
        assert rbac_client.get("/fan-area", headers=headers).status_code == 200
        assert rbac_client.get("/admin-area", headers=headers).status_code == 403

        # Promote in DB — old JWT (still carrying role='fan') immediately gains admin access
        with session_factory() as db:
            user = db.scalar(select(User).where(User.email == "first@example.com"))
            assert user is not None
            user.role = "admin"
            db.commit()
        assert rbac_client.get("/admin-area", headers=headers).status_code == 200

        # Demote in DB — old admin-issued JWT immediately loses admin access
        admin_login = main_client.post(
            "/api/auth/login",
            json={"email": "first@example.com", "password": SAMPLE_PASSWORD},
        )
        admin_headers = {"Authorization": f"Bearer {admin_login.json()['token']}"}
        with session_factory() as db:
            user = db.scalar(select(User).where(User.email == "first@example.com"))
            assert user is not None
            user.role = "fan"
            db.commit()
        assert rbac_client.get("/admin-area", headers=admin_headers).status_code == 403

        # Deactivate in DB — previously issued valid JWT immediately rejected
        with session_factory() as db:
            user = db.scalar(select(User).where(User.email == "first@example.com"))
            assert user is not None
            user.is_active = False
            db.commit()
        assert rbac_client.get("/me-check", headers=admin_headers).status_code == 401
        assert main_client.get("/api/auth/me", headers=admin_headers).status_code == 401
    finally:
        app.dependency_overrides.clear()
        test_app.dependency_overrides.clear()
        get_settings.cache_clear()
        engine.dispose()


def test_bootstrap_admin_creates_and_promotes_safely_without_plaintext_storage() -> None:
    engine, session_factory = _create_test_session_factory()
    try:
        with session_factory() as db:
            admin, created = bootstrap_admin_user(
                db,
                email="  Admin@Example.COM ",
                name="Match Admin",
                password=SAMPLE_PASSWORD,
            )
            assert created is True
            assert admin.role == "admin"
            assert admin.email == "admin@example.com"
            assert admin.password_hash is not None
            assert admin.password_hash.startswith("$argon2id$")

            # Re-running updates/promotes idempotently without duplicating.
            updated, created_again = bootstrap_admin_user(
                db,
                email="admin@example.com",
                name="Match Admin Updated",
                password="updated-password!",
            )
            assert created_again is False
            assert updated.id == admin.id
            assert updated.role == "admin"
            assert verify_password("updated-password!", updated.password_hash) is True

            # Verify DB unique email constraint still holds directly.
            db.add(User(name="Dup", email="ADMIN@example.com", role="fan"))
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()
    finally:
        engine.dispose()
