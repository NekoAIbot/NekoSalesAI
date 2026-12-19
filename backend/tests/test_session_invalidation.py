"""Session invalidation: a token from an older generation is rejected.

The token version is stored on the user and embedded in the JWT. Bumping it
(password reset, temporary-password issuance) invalidates every previously
issued token for that user while leaving other accounts untouched.
"""

import hashlib
from datetime import UTC, datetime, timedelta

import pytest
from jose import jwt as jose_jwt

from app.auth.service import AuthService
from app.config.settings import settings
from app.core.security import hash_password
from app.core.security.tokens import create_access_token
from app.models.password_reset_token import PasswordResetToken
from app.models.user import User
from app.repositories.user_repository import UserRepository


def _user(db, email, password="SessionPass!2026", *, organization_id):
    user = UserRepository(db).create(
        full_name="Session User",
        email=email,
        password_hash=hash_password(password),
        is_admin=False,
        organization_id=organization_id,
    )
    user.email_verified = True
    user.password_is_temp = False
    db.commit()
    db.refresh(user)
    return user


def _auth(client, email, password="SessionPass!2026"):
    response = client.post(
        "/api/v1/auth/login", json={"email": email, "password": password}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_old_token_rejected_after_session_generation_bump(db, client, organization):
    user = _user(db, "session-bump@example.com", organization_id=organization.id)
    headers = _auth(client, "session-bump@example.com")

    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200

    user.token_version += 1
    db.commit()

    stale = client.get("/api/v1/auth/me", headers=headers)
    assert stale.status_code == 401
    assert "Session expired" in stale.json()["detail"]

    # A fresh login carries the current generation and works.
    fresh = _auth(client, "session-bump@example.com")
    assert client.get("/api/v1/auth/me", headers=fresh).status_code == 200


def test_token_without_session_generation_is_rejected(db, client, organization):
    user = _user(db, "session-oldfmt@example.com", organization_id=organization.id)
    stale = jose_jwt.encode(
        {
            "sub": str(user.id),
            "exp": datetime.now(UTC) + timedelta(minutes=30),
        },
        settings.SECRET_KEY,
        algorithm="HS256",
    )
    response = client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {stale}"}
    )
    assert response.status_code == 401


def test_password_reset_invalidates_existing_sessions(db, client, organization):
    user = _user(db, "session-reset@example.com", organization_id=organization.id)
    headers = _auth(client, "session-reset@example.com")
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 200

    raw_token = "reset-token-for-test"
    db.add(
        PasswordResetToken(
            token_hash=hashlib.sha256(raw_token.encode()).hexdigest(),
            user_id=user.id,
            expires_at=datetime.now(UTC) + timedelta(minutes=15),
        )
    )
    db.commit()

    AuthService(UserRepository(db), db).reset_password(raw_token, "NewSessionPass!2026")
    db.refresh(user)
    assert user.token_version > 0

    stale = client.get("/api/v1/auth/me", headers=headers)
    assert stale.status_code == 401

    login = client.post(
        "/api/v1/auth/login",
        json={"email": "session-reset@example.com", "password": "NewSessionPass!2026"},
    )
    assert login.status_code == 200, login.text
    fresh = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert client.get("/api/v1/auth/me", headers=fresh).status_code == 200


def test_optional_auth_rejects_token_from_old_generation(db, organization):
    """The public checkout's optional identity must not trust a stale token.

    Without this, a token minted before a password reset would still resolve
    to the user on a route that treats authentication as optional.
    """
    from fastapi.security import HTTPAuthorizationCredentials

    from app.auth.dependencies import get_current_user_optional
    from app.core.security.tokens import create_access_token

    user = UserRepository(db).create(
        full_name="Optional User",
        email="optional-session@example.com",
        password_hash=hash_password("OptionalPass!2026"),
        is_admin=False,
        organization_id=organization.id,
    )
    user.email_verified = True
    db.commit()

    token = create_access_token(str(user.id), token_version=user.token_version)
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

    assert get_current_user_optional(credentials, db) is user

    user.token_version += 1
    db.commit()

    assert get_current_user_optional(credentials, db) is None


def test_other_users_sessions_are_unaffected(db, client, organization):
    first = _user(db, "session-one@example.com", organization_id=organization.id)
    second = _user(db, "session-two@example.com", organization_id=organization.id)
    headers_one = _auth(client, "session-one@example.com")
    headers_two = _auth(client, "session-two@example.com")

    first.token_version += 1
    db.commit()

    assert client.get("/api/v1/auth/me", headers=headers_one).status_code == 401
    assert client.get("/api/v1/auth/me", headers=headers_two).status_code == 200