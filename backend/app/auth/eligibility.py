"""Shared account eligibility checks.

Authentication entry points and protected-route dependencies must make the
same decisions. Keeping those decisions here prevents a new login route or
dependency from accidentally skipping email verification, account status, or
the temporary-password replacement gate.
"""

from __future__ import annotations

from app.models.user import User

ACCOUNT_INACTIVE = "ACCOUNT_INACTIVE"
EMAIL_UNVERIFIED = "EMAIL_UNVERIFIED"
PASSWORD_CHANGE_REQUIRED = "PASSWORD_CHANGE_REQUIRED"


def login_eligibility(user: User) -> str | None:
    """Return why a password/TOTP/recovery login is refused, if any.

    A temporary password is allowed to authenticate: the buyer must be able to
    sign in long enough to replace it. The temporary-password gate belongs to
    protected-route dependencies, not to the login endpoint.
    """
    if not user.is_active:
        return ACCOUNT_INACTIVE
    if not user.email_verified:
        return EMAIL_UNVERIFIED
    return None


def session_eligibility(user: User, *, allow_temporary: bool) -> str | None:
    """Return why a bearer token is refused for a protected operation.

    ``allow_temporary=True`` is used only by the minimum password-change and
    account-status endpoints. Normal workspace routes use the strict default
    and must not accept a temporary password until it has been replaced.
    """
    reason = login_eligibility(user)
    if reason is not None:
        return reason
    if user.password_is_temp and not allow_temporary:
        return PASSWORD_CHANGE_REQUIRED
    return None