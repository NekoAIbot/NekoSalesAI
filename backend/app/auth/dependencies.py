from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from sqlalchemy.orm import Session

from app.auth.eligibility import (
    ACCOUNT_INACTIVE,
    EMAIL_UNVERIFIED,
    PASSWORD_CHANGE_REQUIRED,
    session_eligibility,
)
from app.config.settings import settings
from app.database.session import get_db
from app.models.user import User
from app.repositories.user_repository import UserRepository

security = HTTPBearer()
security_optional = HTTPBearer(auto_error=False)


def _authenticated_user(
    credentials: HTTPAuthorizationCredentials,
    db: Session,
) -> User:
    token = credentials.credentials

    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
        )

        user_id = int(payload["sub"])
        token_version = payload.get("tv")

    except (JWTError, KeyError, ValueError, TypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token.",
        ) from exc

    user = UserRepository(db).get_by_id(user_id)

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found.",
        )

    # Session generation check: a token minted before a password reset or
    # invalidation is rejected even if it has not expired.
    if token_version is None or int(token_version) != user.token_version:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired. Please sign in again.",
        )

    return user


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
):
    """Strict authenticated user for every protected workspace operation."""
    user = _authenticated_user(credentials, db)
    reason = session_eligibility(user, allow_temporary=False)

    if reason == EMAIL_UNVERIFIED:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email verification required.",
        )
    if reason == ACCOUNT_INACTIVE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account disabled.",
        )
    if reason == PASSWORD_CHANGE_REQUIRED:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Password change required.",
        )

    return user


def get_current_user_minimal(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
) -> User:
    """Authenticated user for the minimum password-change/status endpoints.

    A temporary password is allowed here so the holder can replace it. Every
    other workspace route uses ``get_current_user`` and remains blocked until
    the replacement is complete.
    """
    user = _authenticated_user(credentials, db)
    reason = session_eligibility(user, allow_temporary=True)

    if reason == EMAIL_UNVERIFIED:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email verification required.",
        )
    if reason == ACCOUNT_INACTIVE:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account disabled.",
        )

    return user


def get_current_user_optional(
    credentials: HTTPAuthorizationCredentials | None = Depends(security_optional),
    db: Session = Depends(get_db),
) -> User | None:
    """Optional authenticated user without raising 401 when token is absent.

A token that is present but invalid or from an older session generation is
treated as anonymous rather than trusted: the session-generation check is the
same one every protected route uses, so a credential reset cannot leave a
live-looking identity on a public checkout endpoint.
"""
    if not credentials or not credentials.credentials:
        return None
    try:
        payload = jwt.decode(
            credentials.credentials,
            settings.SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
        )
        user_id = int(payload["sub"])
        token_version = payload.get("tv")
    except (JWTError, KeyError, ValueError, TypeError):
        return None

    user = UserRepository(db).get_by_id(user_id)
    if user is None:
        return None

    if token_version is None or int(token_version) != user.token_version:
        return None

    return user
