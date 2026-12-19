import base64
import hashlib
import io
import re
import secrets
from datetime import UTC, datetime, timedelta

import pyotp
import qrcode
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.eligibility import login_eligibility
from app.auth.schemas import (
    LoginRequest,
    RegisterRequest,
    validate_password_policy,
)
from app.auth.security import (
    create_access_token,
    hash_password,
    verify_password,
)
from app.config.settings import settings
from app.mail.transport import Message, send, send_in_background
from app.models.email_verification_code import EmailVerificationCode
from app.models.phone_verification_code import PhoneVerificationCode
from app.models.organization import Organization
from app.models.password_reset_token import PasswordResetToken
from app.repositories.user_repository import UserRepository

# ===========================
# Constants
# ===========================

TOTP_ISSUER = "NekoSalesAI"
TOTP_DIGITS = 6
TOTP_INTERVAL = 30
EMAIL_CODE_LENGTH = 6
EMAIL_CODE_EXPIRY_MINUTES = 15
EMAIL_CODE_MAX_ATTEMPTS = 3
PHONE_CODE_MAX_ATTEMPTS = 3
PHONE_CODE_EXPIRY_MINUTES = 10
PHONE_CODE_RESEND_COOLDOWN_SECONDS = 60
EMAIL_CODE_RESEND_COOLDOWN_SECONDS = 60
PASSWORD_RESET_TOKEN_EXPIRY_MINUTES = 10
PASSWORD_RESET_TOKEN_EXPIRY_SECONDS = PASSWORD_RESET_TOKEN_EXPIRY_MINUTES * 60
RECOVERY_CODES_COUNT = 8
RECOVERY_CODE_LENGTH = 10


def _hash_secret(secret: str) -> str:
    """Hash a secret (TOTP seed, verification code, recovery code) for storage."""
    return hash_password(secret)


def _verify_secret(secret: str, hashed: str) -> bool:
    """Verify a secret against its hash."""
    return verify_password(secret, hashed)


def _generate_signed_token(data: str) -> str:
    """Generate a signed token using itsdangerous."""
    serializer = URLSafeTimedSerializer(settings.SECRET_KEY)
    return serializer.dumps(data)


def _verify_signed_token(token: str, max_age_seconds: int) -> str | None:
    """Verify a signed token. Returns the data or None if invalid/expired."""
    serializer = URLSafeTimedSerializer(settings.SECRET_KEY)
    try:
        return serializer.loads(token, max_age=max_age_seconds)
    except (BadSignature, SignatureExpired):
        return None


def _generate_numeric_code(length: int = EMAIL_CODE_LENGTH) -> str:
    """Generate a random numeric code of specified length."""
    return "".join(str(secrets.randbelow(10)) for _ in range(length))


def _generate_recovery_code() -> str:
    """Generate a single recovery code."""
    return secrets.token_hex(RECOVERY_CODE_LENGTH // 2).upper()


def _generate_recovery_codes(count: int = RECOVERY_CODES_COUNT) -> list[str]:
    """Generate a list of recovery codes."""
    return [_generate_recovery_code() for _ in range(count)]


def _send_verification_email(email: str, code: str) -> None:
    """Send email verification code to user."""
    body = (
        f"Your NekoSalesAI verification code is:\n\n"
        f"  {code}\n\n"
        f"This code expires in {EMAIL_CODE_EXPIRY_MINUTES} minutes.\n"
        f"If you did not request this, you can safely ignore this email.\n\n"
        f"— {settings.MAIL_FROM_NAME}\n{settings.MAIL_FROM}\n"
    )
    message = Message(
        to=email,
        subject="Your Nera verification code",
        body=body,
    )
    send_in_background(message)


def _send_password_reset_email(email: str, reset_url: str) -> None:
    """Send password reset link to user."""
    body = (
        f"You requested a password reset for your NekoSalesAI account.\n\n"
        f"Click the link below to set a new password:\n\n"
        f"  {reset_url}\n\n"
        f"This link expires in {PASSWORD_RESET_TOKEN_EXPIRY_MINUTES} minutes and can only be used once.\n"
        f"If you did not request this, you can safely ignore this email.\n\n"
        f"— {settings.MAIL_FROM_NAME}\n{settings.MAIL_FROM}\n"
    )
    message = Message(
        to=email,
        subject="Reset your NekoSalesAI password",
        body=body,
    )
    send_in_background(message)


class AuthService:
    def __init__(self, repository: UserRepository, db: Session):
        self.repository = repository
        self.db = db

    def update_profile(self, user, full_name: str | None, company_name: str | None):
        """Update a user's displayed name and their organization name."""
        if full_name is not None:
            user.full_name = full_name.strip()
        if company_name is not None and company_name.strip() and user.organization:
            user.organization.name = company_name.strip()
        self.db.commit()
        self.db.refresh(user)
        return user

    def change_password(self, user, current_password: str, new_password: str) -> None:
        """Verify the current password and save a policy-compliant replacement.

        Replacing a temporary password also clears the temporary flag, so the
        normal change endpoint can complete the same mandatory replacement as
        the force-change endpoint.
        """
        if not verify_password(current_password, user.password_hash):
            raise ValueError("Current password is incorrect.")

        validate_password_policy(new_password)
        user.password_hash = hash_password(new_password)
        user.password_is_temp = False
        self.db.commit()

    def force_change_password(self, user, new_password: str) -> None:
        """Replace a temporary password. Only valid while the temp flag is set."""
        if not user.password_is_temp:
            raise ValueError("No temporary password is active for this account.")
        validate_password_policy(new_password)
        user.password_hash = hash_password(new_password)
        user.password_is_temp = False
        self.db.commit()

    def register(self, data: RegisterRequest):
        if self.repository.email_exists(data.email):
            raise ValueError("Email already exists.")

        # Validate password policy
        validate_password_policy(data.password)

        # Every user belongs to a workspace. Registering with a company name
        # creates that workspace here; without one, a personal workspace is
        # created under the user's own name so tenant scoping is never null.
        if data.company_name:
            org_name = data.company_name.strip()
        else:
            org_name = f"{data.full_name.strip()}'s Workspace"

        org = Organization(name=org_name, slug=self._unique_slug(org_name))
        self.db.add(org)
        self.db.flush()

        user = self.repository.create(
            full_name=data.full_name,
            email=data.email,
            password_hash=hash_password(data.password),
            is_admin=False,
            organization_id=org.id,
        )

        # Send email verification code on registration
        self._send_email_verification(user.id, user.email)

        return user

    def _unique_slug(self, name: str) -> str:
        """Slug from the name, suffixed until it does not collide.

        Organizations are created on every public signup, so a slug collision
        is an ordinary occurrence rather than an edge case.
        """
        base = _slugify(name) or "workspace"
        candidate = base
        counter = 1

        while self._slug_exists(candidate):
            counter += 1
            candidate = f"{base}-{counter}"

        return candidate

    def _slug_exists(self, slug: str) -> bool:
        return (
            self.db.query(Organization)
            .filter(Organization.slug == slug)
            .first()
            is not None
        )

    def login(self, data: LoginRequest):
        user = self.repository.get_by_email(data.email)

        if not user:
            raise ValueError("Invalid email or password.")

        if not verify_password(
            data.password,
            user.password_hash,
        ):
            raise ValueError("Invalid email or password.")

        reason = login_eligibility(user)
        if reason is not None:
            raise ValueError(reason)

        # If TOTP is enabled, require TOTP code
        if user.totp_enabled:
            raise ValueError("TOTP code required. Use /auth/login/totp")

        token = create_access_token(
            subject=str(user.id), token_version=user.token_version
        )

        return {
            "access_token": token,
            "token_type": "bearer",
            "user": user,
        }

    def login_with_totp(self, email: str, password: str, totp_code: str):
        """Login with TOTP code for users who have MFA enabled."""
        user = self.repository.get_by_email(email)

        if not user:
            raise ValueError("Invalid email or password.")

        if not verify_password(password, user.password_hash):
            raise ValueError("Invalid email or password.")

        reason = login_eligibility(user)
        if reason is not None:
            raise ValueError(reason)

        if not user.totp_enabled or not user.totp_secret:
            raise ValueError("TOTP not enabled for this account.")

        if not self._verify_totp(user.totp_secret, totp_code):
            raise ValueError("Invalid TOTP code.")

        token = create_access_token(subject=str(user.id), token_version=user.token_version)

        return {
            "access_token": token,
            "token_type": "bearer",
            "user": user,
        }

    def login_with_recovery_code(self, email: str, password: str, recovery_code: str):
        """Login using a recovery code (bypasses TOTP)."""
        user = self.repository.get_by_email(email)

        if not user:
            raise ValueError("Invalid email or password.")

        if not verify_password(password, user.password_hash):
            raise ValueError("Invalid email or password.")

        # Check eligibility before consuming a recovery code. An ineligible
        # account must not receive a token or burn a valid recovery code.
        reason = login_eligibility(user)
        if reason is not None:
            raise ValueError(reason)

        if not user.totp_enabled:
            raise ValueError("TOTP not enabled for this account.")

        if not self._verify_and_consume_recovery_code(user, recovery_code):
            raise ValueError("Invalid or already used recovery code.")

        token = create_access_token(subject=str(user.id), token_version=user.token_version)

        return {
            "access_token": token,
            "token_type": "bearer",
            "user": user,
        }

    # ===========================
    # Email Verification
    # ===========================

    def _issue_email_verification_code(self, user_id: int) -> str:
        """Create a single-use, hashed verification code for a user."""
        # Invalidate any existing codes for this user
        existing_codes = self.db.query(EmailVerificationCode).filter(
            EmailVerificationCode.user_id == user_id
        ).all()
        for ec in existing_codes:
            self.db.delete(ec)

        # Generate new code
        code = _generate_numeric_code()
        code_hash = _hash_secret(code)

        verification = EmailVerificationCode(
            code_hash=code_hash,
            user_id=user_id,
            expires_at=datetime.now(UTC) + timedelta(minutes=EMAIL_CODE_EXPIRY_MINUTES),
            attempts=0,
        )
        self.db.add(verification)
        self.db.commit()
        return code

    def _send_email_verification(self, user_id: int, email: str) -> None:
        """Generate and send email verification code."""
        code = self._issue_email_verification_code(user_id)
        _send_verification_email(email, code)

    def send_workspace_activation(
        self,
        user,
        temporary_password: str,
        *,
        company_name: str,
        agents: tuple = (),
        workspace_profile_id: int | None = None,
    ):
        """Send a one-time verification code with the temporary password.

        The code proves the buyer controls the email address before login. The
        temporary password is delivered in the same message so the buyer does
        not need a second email, but it remains unusable until
        ``email_verified`` is true. The existing verification endpoint consumes
        the code atomically, so replay and attempt limits are enforced there.
        """
        code = self._issue_email_verification_code(user.id)
        from app.mail.messages import credentials

        message = credentials(
            to=user.email,
            company_name=company_name,
            temporary_password=temporary_password,
            api_key=None,
            widget_token=None,
            agents=agents,
            workspace_profile_id=workspace_profile_id,
            verification_code=code,
            verification_expiry_minutes=EMAIL_CODE_EXPIRY_MINUTES,
        )
        return send(message)

    def send_email_verification(self, email: str) -> None:
        """Resend email verification code with cooldown."""
        user = self.repository.get_by_email(email)
        if not user:
            # Don't reveal whether email exists
            return

        if user.email_verified:
            raise ValueError("Email already verified.")

        # Check cooldown: find the most recent code
        latest_code = (
            self.db.query(EmailVerificationCode)
            .filter(EmailVerificationCode.user_id == user.id)
            .order_by(EmailVerificationCode.created_at.desc())
            .first()
        )

        if latest_code and latest_code.created_at:
            created_at = latest_code.created_at
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=UTC)
            cooldown_end = created_at + timedelta(seconds=EMAIL_CODE_RESEND_COOLDOWN_SECONDS)
            now = datetime.now(UTC)
            if now < cooldown_end:
                remaining = int((cooldown_end - now).total_seconds())
                raise ValueError(f"Please wait {remaining} seconds before requesting a new code.")

        self._send_email_verification(user.id, user.email)

    def verify_email(self, email: str, code: str) -> bool:
        """Verify email with the provided code."""
        user = self.repository.get_by_email(email)
        if not user:
            raise ValueError("Invalid email or code.")

        if user.email_verified:
            raise ValueError("Email already verified.")

        verification = (
            self.db.query(EmailVerificationCode)
            .filter(EmailVerificationCode.user_id == user.id)
            .order_by(EmailVerificationCode.created_at.desc())
            .first()
        )
        if not verification:
            raise ValueError("No valid verification code found. Please request a new one.")

        expires_at = verification.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if datetime.now(UTC) >= expires_at:
            raise ValueError("Verification code has expired. Please request a new one.")
        if verification.attempts >= EMAIL_CODE_MAX_ATTEMPTS:
            raise ValueError("Too many attempts. Please request a new code.")

        from sqlalchemy import delete, update

        # Atomically claim one attempt so concurrent requests cannot bypass the limit.
        attempt_stmt = (
            update(EmailVerificationCode)
            .where(
                EmailVerificationCode.id == verification.id,
                EmailVerificationCode.user_id == user.id,
                EmailVerificationCode.attempts < EMAIL_CODE_MAX_ATTEMPTS,
            )
            .values(attempts=EmailVerificationCode.attempts + 1)
            .execution_options(synchronize_session=False)
        )
        attempt_res = self.db.execute(attempt_stmt)
        self.db.commit()
        if attempt_res.rowcount == 0:
            raise ValueError("Too many attempts. Please request a new code.")

        if not _verify_secret(code, verification.code_hash):
            raise ValueError("Invalid code.")

        # Atomically consume the code so concurrent valid submissions cannot reuse it.
        consume_stmt = (
            delete(EmailVerificationCode)
            .where(
                EmailVerificationCode.id == verification.id,
                EmailVerificationCode.user_id == user.id,
            )
            .execution_options(synchronize_session=False)
        )
        consume_res = self.db.execute(consume_stmt)
        if consume_res.rowcount == 0:
            self.db.rollback()
            raise ValueError("No valid verification code found. Please request a new one.")

        user.email_verified = True
        self.db.commit()
        return True

    def send_phone_verification(self, user, phone_number: str) -> None:
        """Send a short-lived phone code through Brevo without logging its value."""
        import httpx

        phone = phone_number.strip()
        if not settings.BREVO_API_KEY:
            raise ValueError("Phone verification unavailable, contact support.")
        latest = (self.db.query(PhoneVerificationCode)
                  .filter(PhoneVerificationCode.user_id == user.id)
                  .order_by(PhoneVerificationCode.created_at.desc()).first())
        if latest and latest.created_at:
            created_at = latest.created_at
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=UTC)
            remaining = int((created_at + timedelta(seconds=60) - datetime.now(UTC)).total_seconds())
            if remaining > 0:
                raise ValueError(f"Please wait {remaining} seconds before requesting a new code.")
        code = _generate_numeric_code()
        verification = PhoneVerificationCode(
            code_hash=_hash_secret(code), user_id=user.id,
            expires_at=datetime.now(UTC) + timedelta(minutes=10), attempts=0,
        )
        try:
            response = httpx.post(
                "https://api.brevo.com/v3/transactionalSMS/send",
                headers={"api-key": settings.BREVO_API_KEY, "accept": "application/json",
                         "content-type": "application/json"},
                json={"sender": "Nera", "recipient": phone,
                      "content": f"Your Nera code: {code}"}, timeout=10.0,
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            self.db.rollback()
            from app.config.logging import get_logger
            get_logger(__name__).warning("Phone verification SMS provider request failed (%s)", type(exc).__name__)
            raise ValueError("phone verification unavailable, contact support") from exc
        self.db.add(verification)
        user.phone_number = phone
        user.phone_verified = False
        self.db.commit()

    def verify_phone(self, user, code: str) -> bool:
        verification = (self.db.query(PhoneVerificationCode)
                       .filter(PhoneVerificationCode.user_id == user.id)
                       .order_by(PhoneVerificationCode.created_at.desc()).first())
        if not verification:
            raise ValueError("No valid verification code found. Please request a new one.")
        expires_at = verification.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if datetime.now(UTC) >= expires_at:
            raise ValueError("Verification code has expired. Please request a new one.")
        if verification.attempts >= 3:
            raise ValueError("Too many attempts. Please request a new code.")
        verification.attempts += 1
        self.db.commit()
        if not _verify_secret(code, verification.code_hash):
            raise ValueError("Invalid code.")
        user.phone_verified = True
        self.db.delete(verification)
        self.db.commit()
        return True

    # ===========================
    # TOTP MFA
    # ===========================

    def setup_totp(self, user_id: int) -> dict:
        """Set up TOTP for a user. Returns secret, provisioning URI, and QR code."""
        user = self.repository.get_by_id(user_id)
        if not user:
            raise ValueError("User not found.")

        if user.totp_enabled:
            raise ValueError("TOTP is already enabled. Disable it first to reconfigure.")

        # Generate new TOTP secret
        secret = pyotp.random_base32()

        # Create provisioning URI
        totp = pyotp.TOTP(secret, digits=TOTP_DIGITS, interval=TOTP_INTERVAL)
        provisioning_uri = totp.provisioning_uri(
            name=user.email,
            issuer_name=TOTP_ISSUER,
        )

        # Generate QR code
        qr = qrcode.QRCode(version=1, box_size=10, border=5)
        qr.add_data(provisioning_uri)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")

        # Convert to base64
        buffer = io.BytesIO()
        img.save(buffer, format="PNG")
        qr_base64 = base64.b64encode(buffer.getvalue()).decode("utf-8")

        # Store the secret temporarily (not enabled until verified)
        user.totp_secret = secret
        self.db.commit()

        return {
            "secret": secret,
            "provisioning_uri": provisioning_uri,
            "qr_code": f"data:image/png;base64,{qr_base64}",
        }

    def enable_totp(self, user_id: int, code: str) -> list[str]:
        """Enable TOTP after verifying the initial code. Returns recovery codes."""
        user = self.repository.get_by_id(user_id)
        if not user:
            raise ValueError("User not found.")

        if not user.totp_secret:
            raise ValueError("TOTP not set up. Call /auth/totp/setup first.")

        if user.totp_enabled:
            raise ValueError("TOTP is already enabled.")

        # Verify the code
        if not self._verify_totp(user.totp_secret, code):
            raise ValueError("Invalid TOTP code. Please try again.")

        # Generate recovery codes
        recovery_codes = _generate_recovery_codes()
        hashed_codes = [_hash_secret(rc) for rc in recovery_codes]

        # Enable TOTP
        user.totp_enabled = True
        user.recovery_codes = ",".join(hashed_codes)
        self.db.commit()

        return recovery_codes

    def disable_totp(self, user_id: int, code: str) -> bool:
        """Disable TOTP after verifying a code."""
        user = self.repository.get_by_id(user_id)
        if not user:
            raise ValueError("User not found.")

        if not user.totp_enabled:
            raise ValueError("TOTP is not enabled.")

        if not self._verify_totp(user.totp_secret, code):
            raise ValueError("Invalid TOTP code.")

        user.totp_enabled = False
        user.totp_secret = None
        user.recovery_codes = None
        self.db.commit()

        return True

    def get_totp_status(self, user_id: int) -> dict:
        """Get TOTP status for a user."""
        user = self.repository.get_by_id(user_id)
        if not user:
            raise ValueError("User not found.")

        return {"enabled": user.totp_enabled}

    def _verify_totp(self, secret: str, code: str) -> bool:
        """Verify a TOTP code against a secret."""
        totp = pyotp.TOTP(secret, digits=TOTP_DIGITS, interval=TOTP_INTERVAL)
        return totp.verify(code, valid_window=1)

    # ===========================
    # Recovery Codes
    # ===========================

    def _verify_and_consume_recovery_code(self, user, recovery_code: str) -> bool:
        """Verify a recovery code and consume it if valid."""
        if not user.recovery_codes:
            return False

        stored_codes = user.recovery_codes.split(",")
        for i, hashed_code in enumerate(stored_codes):
            if _verify_secret(recovery_code.upper(), hashed_code):
                # Remove the used code
                stored_codes.pop(i)
                user.recovery_codes = ",".join(stored_codes) if stored_codes else None
                self.db.commit()
                return True

        return False

    def regenerate_recovery_codes(self, user_id: int, totp_code: str) -> list[str]:
        """Regenerate recovery codes (requires TOTP verification)."""
        user = self.repository.get_by_id(user_id)
        if not user:
            raise ValueError("User not found.")

        if not user.totp_enabled:
            raise ValueError("TOTP is not enabled.")

        if not self._verify_totp(user.totp_secret, totp_code):
            raise ValueError("Invalid TOTP code.")

        recovery_codes = _generate_recovery_codes()
        hashed_codes = [_hash_secret(rc) for rc in recovery_codes]
        user.recovery_codes = ",".join(hashed_codes)
        self.db.commit()

        return recovery_codes

    # ===========================
    # Forgot Password
    # ===========================

    def forgot_password(self, email: str) -> None:
        """Initiate forgot password flow."""
        user = self.repository.get_by_email(email)
        if not user:
            # Don't reveal whether email exists
            return

        # Invalidate any existing tokens for this user
        existing_tokens = self.db.query(PasswordResetToken).filter(
            PasswordResetToken.user_id == user.id
        ).all()
        for t in existing_tokens:
            self.db.delete(t)

        # Generate signed token
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode()).hexdigest()

        reset_token = PasswordResetToken(
            token_hash=token_hash,
            user_id=user.id,
            expires_at=datetime.now(UTC) + timedelta(minutes=PASSWORD_RESET_TOKEN_EXPIRY_MINUTES),
            used=False,
        )
        self.db.add(reset_token)
        self.db.commit()

        # Build reset URL
        reset_url = f"{settings.PUBLIC_BASE_URL}/reset-password?token={token}"
        _send_password_reset_email(email, reset_url)

    def reset_password(self, token: str, new_password: str) -> bool:
        """Reset password using a signed token."""
        # Verify the signed token
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        reset_token = (
            self.db.query(PasswordResetToken)
            .filter(
                PasswordResetToken.token_hash == token_hash,
                PasswordResetToken.used == False,
                PasswordResetToken.expires_at > datetime.now(UTC),
            )
            .first()
        )

        if not reset_token:
            raise ValueError("Invalid or expired reset token.")

        user_id = reset_token.user_id

        # Validate new password
        validate_password_policy(new_password)

        # Update password
        user = self.repository.get_by_id(user_id)
        if not user:
            raise ValueError("User not found.")

        user.password_hash = hash_password(new_password)
        user.password_is_temp = False
        reset_token.used = True
        # A credential reset invalidates every previously issued session.
        user.token_version += 1
        self.db.commit()

        return True



    # ===========================
    # Temporary Passwords (telegram /connect)
    # ===========================

    def issue_temp_password(self, email: str) -> str | None:
        """Set a random temporary password for the account and return it.

        Returns None when the email is unknown so the caller can stay neutral.
        The flag forces a password change on the next web sign-in.
        """
        user = self.repository.get_by_email(email)
        if not user:
            return None
        temp = _generate_recovery_code()  # long random string, policy-safe
        validate_password_policy(temp)
        user.password_hash = hash_password(temp)
        user.password_is_temp = True
        # A fresh temporary password invalidates older sessions.
        user.token_version += 1
        self.db.commit()
        return temp

def _slugify(name: str) -> str:
    """Lowercase, keep letters and digits, collapse runs into single dashes."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")

    return slug[:80]
