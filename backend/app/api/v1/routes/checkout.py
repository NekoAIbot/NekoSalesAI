"""Checkout and provisioning API.

Public, like the conversation routes — a buyer has no account until they have
paid, so requiring one to pay would be a circle.

The security boundary here is not authentication, it is that nothing a client
sends decides anything that matters. The amount comes from the catalog. Paid
status comes from Paystack, either through a signature-checked webhook or a
server-to-server verification. The order reference is a 24-hex-character random
string, so reading someone else's order status requires guessing it.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session
import urllib.parse

from app.config.logging import get_logger
from app.config.settings import settings
from app.auth.dependencies import get_current_user, get_current_user_optional
from app.dependencies.database import get_db
from app.models.user import User
from app.followups.service import FollowUpService
from app.models.order import Order
from app.models.quote import Quote
from app.payments import (
    PaymentsNotConfigured,
    PaystackClient,
    PaystackError,
    PaystackRejectedRequest,
)
from app.payments.checkout import CheckoutError, CheckoutService
from app.payments.delivery import DeliveryPusher, DeliveryService
from app.payments.provisioning import ProvisioningService
from app.repositories.organization_repository import OrganizationRepository
from app.schemas.checkout import (
    CheckoutRequest,
    CheckoutStatusOut,
    OrderOut,
    WorkspaceOut,
)

logger = get_logger(__name__)

router = APIRouter(
    prefix="/checkout",
    tags=["Checkout"],
)


def _storefront_org_id(db: Session) -> int:
    org = OrganizationRepository(db).get_by_slug(settings.STOREFRONT_ORG_SLUG)

    if org is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Checkout is not configured yet.",
        )

    return org.id


def _quote_organization_id(db: Session, reference: str) -> int | None:
    """Return the storefront org that issued a quote, if any."""
    quote = db.execute(
        select(Quote).where(Quote.reference == reference)
    ).scalars().first()
    return quote.organization_id if quote is not None else None


def _load_order(reference: str, db: Session) -> Order:
    order = CheckoutService(db).get_by_reference(reference)

    if order is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found.",
        )

    return order


def _provision_if_paid(order: Order, db: Session) -> WorkspaceOut | None:
    """Stand up the workspace for a paid order, or report the existing one.

    Called from both the status poll and the webhook. Provisioning is
    idempotent, so calling it twice is safe and calling it from whichever
    request arrives first is correct.
    """
    if not order.is_paid:
        return None

    service = ProvisioningService(db)

    try:
        result = service.provision(order)
    except Exception:
        # Already logged with a traceback inside the service. The buyer's
        # money is safe and recorded; surfacing a 500 here would only tell
        # them their payment failed, which is not what happened.
        # Rolling back cleans the session so get_for_order does not trigger
        # PendingRollbackError if a concurrent flush raised IntegrityError.
        db.rollback()
        profile = service.get_for_order(order)
        return WorkspaceOut.from_model(profile) if profile else None

    if result.profiles:
        _schedule_follow_ups(result.profiles[0].profile, order, db)
    _tell_the_buyer(order, db)

    if result.profiles:
        return WorkspaceOut.from_model(
            result.profiles[0].profile,
            api_key=result.profiles[0].api_key,
            temporary_password=result.profiles[0].temporary_password,
        )
    return None


def _tell_the_buyer(order: Order, db: Session) -> None:
    """Say so in the conversation the order came from, wherever that was.

    This used to be missing entirely, and the shape of the omission is worth
    keeping in mind: everything after payment ran inside a request the *browser*
    made, so a buyer who paid from a Telegram thread had nothing in the loop
    acting for them. They paid, their workspace went live, their credentials were
    emailed, and the thread they were watching stayed silent.

    Called from here as well as from the poller because this is the faster of the
    two paths when it is available — a buyer looking at the confirmation screen is
    told in the same second rather than on the next poll cycle. Both go through
    one service, and ``delivered_at`` means whichever arrives first is the only
    one that speaks.

    Cannot fail the request. The purchase succeeded; a notification problem is
    ours, and surfacing it here would tell a buyer whose money is safe that
    something went wrong with their payment.
    """
    try:
        pushes = DeliveryService(db).deliver(order)
    except Exception:
        logger.exception(
            "Could not tell the buyer of order %s", order.paystack_reference
        )
        return

    if pushes:
        DeliveryPusher().send_all(pushes)


def _schedule_follow_ups(profile, order: Order, db: Session) -> None:
    """Put the post-sale calendar on the books.

    Deliberately cannot fail the request. The workspace is already live and
    the customer is looking at the confirmation screen; a scheduling problem
    is the seller's to fix and must not surface as an error on a successful
    purchase. Idempotent, so the repeated polls from the status page do not
    produce repeated calendars.
    """
    try:
        FollowUpService(db).schedule_for(profile, order)
    except Exception:
        logger.exception(
            "Could not schedule follow-ups for order %s",
            order.paystack_reference,
        )


@router.get("/config")
def checkout_config():
    """Whether this deployment can take a payment, and in which mode.

    The front end asks before showing a buy button, so an unconfigured
    deployment says so plainly instead of offering a button that fails.
    """
    return {
        "enabled": settings.payments_enabled,
        "live_mode": settings.paystack_is_live,
        "public_key": settings.PAYSTACK_PUBLIC_KEY if settings.payments_enabled else "",
    }


def _is_trusted_callback_host(url_str: str) -> bool:
    if not url_str:
        return False
    try:
        parsed = urllib.parse.urlparse(url_str)
        host = (parsed.hostname or "").lower()
        if not host:
            return False
        # Local & test environments
        if host in ("127.0.0.1", "localhost", "testserver"):
            return True
        # Configured public base URL host
        base_host = (urllib.parse.urlparse(settings.PUBLIC_BASE_URL).hostname or "").lower()
        if host == base_host:
            return True
        # Authorized tunnel & staging domains
        if (
            host.endswith(".ngrok-free.app")
            or host.endswith(".ngrok-free.dev")
            or host.endswith(".ngrok.io")
            or host.endswith(".ngrok.app")
            or host.endswith(".ngrok.dev")
        ):
            return True
        if host.endswith(".nera.ai") or host.endswith(".nekosales.ai"):
            return True
        return False
    except Exception:
        return False


@router.post(
    "/orders",
    response_model=OrderOut,
    status_code=status.HTTP_201_CREATED,
)
def create_order(
    request: Request,
    payload: CheckoutRequest,
    db: Session = Depends(get_db),
    current_user: User | None = Depends(get_current_user_optional),
) -> OrderOut:
    service = CheckoutService(db)

    # Validate and determine trusted callback_url
    callback_url = payload.callback_url
    if callback_url and not _is_trusted_callback_host(callback_url):
        logger.warning(
            "Rejecting untrusted callback_url host: %s; falling back to authoritative base.",
            callback_url,
        )
        callback_url = None

    if not callback_url:
        forwarded_host = request.headers.get("x-forwarded-host") or request.headers.get("host")
        proto = request.headers.get("x-forwarded-proto") or request.url.scheme
        if (
            forwarded_host
            and ("127.0.0.1" in settings.PUBLIC_BASE_URL or "localhost" in settings.PUBLIC_BASE_URL)
            and _is_trusted_callback_host(f"{proto}://{forwarded_host}")
        ):
            callback_url = f"{proto}://{forwarded_host}/v2/checkout/return"
        else:
            callback_url = f"{settings.PUBLIC_BASE_URL}/v2/checkout/return"

    target_org_id = (
        current_user.organization_id
        if current_user and current_user.organization_id
        else _storefront_org_id(db)
    )

    # A quote carries the seller/storefront org that issued it. When a buyer
    # re-purchases through a quote, that org must be the order's seller org;
    # the buyer's own org is the workspace, not the seller. This keeps order
    # visibility, entitlements and follow-ups on the seller side.
    if payload.quote_reference:
        quote_org_id = _quote_organization_id(db, payload.quote_reference)
        if quote_org_id is not None:
            # Only the issuing storefront or the named buyer may use the
            # quote. A seller from another tenant must not be able to spend
            # another storefront's quote reference.
            if (
                current_user is not None
                and current_user.organization_id != quote_org_id
                and current_user.email != payload.email
            ):
                raise HTTPException(
                    status_code=403,
                    detail="This quote belongs to another storefront.",
                )
            target_org_id = quote_org_id

    try:
        order = service.create_order(
            organization_id=target_org_id,
            plan_code=payload.plan_code,
            quote_reference=payload.quote_reference,
            buyer_email=str(payload.email),
            buyer_name=payload.name,
            buyer_company=payload.company,
            product_type=payload.product_type,
            products=payload.products,
            channels=payload.channels,
            integrations=payload.integrations,
            languages=payload.languages,
            monthly_conversations=payload.monthly_conversations,
            callback_url=callback_url,
        )
    except PaymentsNotConfigured as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Payments are not switched on for this deployment yet. "
                "Nothing has been charged."
            ),
        ) from exc
    except CheckoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except PaystackRejectedRequest as exc:
        # Caught before PaystackError, which it subclasses. A refusal of this
        # request is not a provider outage: 502 and "try again" would blame the
        # provider and send the caller round a loop that cannot succeed.
        logger.warning("Paystack refused a checkout: %s", exc.reason)

        detail = (
            "Our payment provider will not accept that email address. "
            "Nothing has been charged — try a different address."
            if exc.is_about_the_email
            else (
                "Our payment provider turned this checkout down. Nothing has "
                "been charged."
            )
        )

        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=detail,
        ) from exc
    except PaystackError as exc:
        logger.warning("Paystack refused a checkout: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Our payment provider could not start this checkout. Try again.",
        ) from exc

    return OrderOut.from_model(order)



@router.get("/orders")
def list_orders(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """List orders for the current user's organization and customer email."""
    from sqlalchemy import desc, or_
    conditions = []
    if current_user.organization_id:
        conditions.append(Order.organization_id == current_user.organization_id)
    if current_user.email:
        conditions.append(Order.buyer_email.ilike(current_user.email))

    if not conditions:
        return []

    orders = (
        db.execute(
            select(Order).where(
                or_(*conditions)
            ).order_by(desc(Order.created_at))
        ).scalars().all()
    )
    return [
        {
            "id": o.id,
            "reference": o.paystack_reference,
            "plan_name": o.plan_name,
            "status": o.status,
            "amount_minor": o.amount_minor,
            "currency": o.currency,
            "display_amount": f"₦{o.amount_minor / 100:,.0f}" if o.amount_minor else None,
            "created_at": o.created_at.isoformat() if o.created_at else None,
            "paid_at": o.paid_at.isoformat() if o.paid_at else None,
            "checkout_url": o.checkout_url,
        }
        for o in orders
    ]


@router.post("/orders/{reference}/verify")
def verify_order_payment(
    reference: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Authoritative payment recovery action for customers and administrators.

    Performs authoritative server-to-server verification with Paystack, verifies
    amount, currency, status, and idempotently provisions the workspace.
    """
    order = _load_order(reference, db)

    # Ownership check: must belong to user's org or match buyer email (or admin)
    is_owner = (
        (current_user.organization_id and order.organization_id == current_user.organization_id)
        or (order.buyer_email.lower() == current_user.email.lower())
        or current_user.is_admin
    )
    if not is_owner:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not authorized to verify this order.",
        )

    # If already paid, return immediately (idempotent, does not re-provision)
    if order.is_paid:
        profiles = ProvisioningService(db)._existing_profiles(order)
        return {
            "status": "paid",
            "paid": True,
            "message": "Payment verified and workspace provisioned.",
            "order": OrderOut.from_model(order),
            "workspace_ready": len(profiles) > 0,
        }

    if not settings.payments_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Payments are not configured on this environment.",
        )

    # Authoritative server-to-server check with Paystack
    service = CheckoutService(db)
    try:
        charge = service.client.verify(reference)
    except Exception as exc:
        logger.warning("Recovery verification API error for %s: %s", reference, exc)
        return {
            "status": "unverified",
            "paid": False,
            "message": "Could not contact Paystack verification API. Please retry shortly or contact support.",
            "order": OrderOut.from_model(order),
        }

    if not charge.paid:
        logger.info("Order %s verification status: %s", reference, charge.status)
        return {
            "status": charge.status or "pending",
            "paid": False,
            "message": f"Payment is unconfirmed (status: {charge.status or 'pending'}). If your account was debited, please allow a moment for settlement or contact support with reference {reference}.",
            "order": OrderOut.from_model(order),
        }

    # Verify amount & currency
    if not service._amount_matches(order, charge):
        logger.error(
            "Recovery amount mismatch on %s: charged %s %s, expected %s %s",
            reference,
            charge.amount_minor,
            charge.currency,
            order.amount_minor,
            order.currency,
        )
        return {
            "status": "amount_mismatch",
            "paid": False,
            "message": f"Payment amount mismatch. Please contact support with reference {reference}.",
            "order": OrderOut.from_model(order),
        }

    # Valid payment: Confirm & Provision
    confirmed = service.confirm(charge)
    prov_result = None
    if confirmed and confirmed.is_paid:
        prov_result = ProvisioningService(db).provision(confirmed)
        _tell_the_buyer(confirmed, db)

    return {
        "status": "paid",
        "paid": True,
        "message": "Payment verified successfully! Your business automation engine is provisioned.",
        "order": OrderOut.from_model(order),
        "workspace_ready": prov_result is not None,
    }


@router.get("/orders/{reference}", response_model=CheckoutStatusOut)
def order_status(reference: str, db: Session = Depends(get_db)):
    """Poll for payment and provisioning progress.

    Verifies with Paystack while the order is still pending, so a buyer who
    paid and came straight back is not left waiting on a webhook.
    """
    order = _load_order(reference, db)

    if not order.is_paid and settings.payments_enabled:
        order = _verified(order, reference, db)

    return CheckoutStatusOut(
        order=OrderOut.from_model(order),
        workspace=_provision_if_paid(order, db),
    )


def _verified(order: Order, reference: str, db: Session) -> Order:
    """Ask Paystack about this order, and never fail the poll for asking.

    The buyer is on the confirmation page, refreshing it. A DNS blip, a timeout
    or a 502 from Paystack says nothing whatsoever about whether their money
    moved — so letting one out of here would turn a transient network fault into
    an error on the screen of someone who has just paid, which is both
    frightening and false. Reporting the order exactly as it stands is the honest
    answer: still pending, ask again in a moment.

    Safe to be this forgiving because polling is not the only path. The
    reconciler runs on a timer and asks the same question, so a payment that did
    land is not lost by declining to panic here.
    """
    try:
        confirmed = CheckoutService(db).confirm_by_reference(reference)
    except PaymentsNotConfigured:
        return order
    except Exception:
        # Rolled back before returning: the failure may have come partway
        # through a write, and a poisoned session would take down the
        # provisioning read below — which is the shape of the bug that left a
        # real buyer watching a spinner after paying ₦148,000.
        db.rollback()
        logger.exception("Could not verify order %s while the buyer polls", reference)
        return _load_order(reference, db)

    return confirmed if confirmed is not None else order


@router.post("/webhook", include_in_schema=False)
async def paystack_webhook(request: Request, db: Session = Depends(get_db)):
    """Paystack's server-to-server notification.

    The signature is checked against the raw request body before the payload
    is trusted for anything. Without that check this endpoint would let anyone
    on the internet mark any order paid by POSTing JSON at it.

    Always answers 200 once the signature is valid. Paystack retries on any
    other status, and retrying will not fix an event we have no order for.
    """
    raw = await request.body()
    try:
        client = PaystackClient()
    except PaymentsNotConfigured as exc:
        logger.warning("Paystack webhook received but payments not configured or invalid environment: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Payments not configured.",
        ) from exc

    if not client.verify_signature(raw, request.headers.get("x-paystack-signature")):
        logger.warning("Rejected a webhook with an invalid signature.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid signature.",
        )

    try:
        event = await request.json()
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Body was not JSON.",
        )

    charge = client.charge_from_webhook(event)

    if charge is None:
        # Some other event type. Acknowledged so Paystack stops resending it.
        return Response(status_code=status.HTTP_200_OK)

    order = CheckoutService(db, client=client).confirm(charge)

    if order is not None:
        _provision_if_paid(order, db)

    return Response(status_code=status.HTTP_200_OK)
