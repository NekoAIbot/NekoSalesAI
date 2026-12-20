"""Model registry.

Importing this module registers every model on Base.metadata. Alembic's env.py
imports it so autogenerate can see the full schema — a model that is not listed
here is invisible to migrations.
"""

from app.models.organization import Organization
from app.models.user import User
from app.models.customer import Customer
from app.models.contact import Contact
from app.models.lead import Lead
from app.models.conversation import Conversation, Message
from app.models.approval_request import ApprovalRequest
from app.models.order import Order
from app.models.quote import Quote
from app.models.workspace_profile import WorkspaceProfile
from app.models.follow_up import FollowUp
from app.models.channel_identity import ChannelIdentity
from app.models.configuration import WorkspaceConfiguration
from app.models.password_reset_token import PasswordResetToken
from app.models.email_verification_code import EmailVerificationCode
from app.models.phone_verification_code import PhoneVerificationCode
from app.models.mira_memory import MiraMemory
from app.models.credential_claim import CredentialClaim
from app.models.system_lease import SystemLease
from app.models.inventory import InventoryItem, InventoryReservation, StockMovement

__all__ = [
    "Organization",
    "User",
    "Customer",
    "Contact",
    "Lead",
    "Conversation",
    "Message",
    "ApprovalRequest",
    "Order",
    "Quote",
    "WorkspaceProfile",
    "WorkspaceConfiguration",
    "FollowUp",
    "ChannelIdentity",
    "PasswordResetToken",
    "EmailVerificationCode",
    "PhoneVerificationCode",
    "MiraMemory",
    "CredentialClaim",
    "SystemLease",
    "InventoryItem",
    "InventoryReservation",
    "StockMovement",
]
