"""Customer-facing Mini App loyalty endpoints."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import case, select

from app.api.dependencies import (
    CustomerDependency,
    IdentityDependency,
    SessionDependency,
    SettingsDependency,
)
from app.models import (
    AdminRole,
    AdminUser,
    BonusOperationType,
    BonusTransaction,
    ContactShare,
    Customer,
    LoyaltyAccount,
    PromotionCampaign,
    Purchase,
)
from app.schemas.loyalty import (
    BonusExpirationResponse,
    BonusTransactionPageResponse,
    BonusTransactionResponse,
    CashbackPromotionResponse,
    CodeResponse,
    ContactStatusResponse,
    FullNameUpdateRequest,
    ProfileResponse,
    PurchasePageResponse,
    PurchaseSummaryResponse,
    RegistrationRequest,
    TierProgressResponse,
    TierResponse,
)
from app.services.customer_data import InvalidPhoneError, normalize_phone
from app.services.loyalty import (
    MINSK_TIMEZONE,
    LoyaltyService,
    active_cashback_promotion,
    is_birthday_cashback_active,
    next_expiration,
    open_bonus_lots,
    usable_balance,
)
from app.services.tier_rules import list_active_tiers

router = APIRouter(prefix="/loyalty", tags=["loyalty"])
CONTACT_SHARE_TTL = timedelta(minutes=15)


async def tier_progress(
    session: SessionDependency,
    turnover: object,
) -> TierProgressResponse:
    """Return all active tiers and progress within the current tier's next threshold."""
    tiers = await list_active_tiers(session)
    turnover_value = Decimal(str(turnover))
    eligible_indexes = [
        index for index, tier in enumerate(tiers) if tier.minimum_turnover <= turnover_value
    ]
    if not eligible_indexes:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Loyalty programme has no active tiers",
        )
    current_index = eligible_indexes[-1]
    current = tiers[current_index]
    next_tier = tiers[current_index + 1] if current_index + 1 < len(tiers) else None
    if next_tier is None:
        amount_to_next_tier = Decimal("0.00")
        progress_percent = Decimal("100.00")
    else:
        span = next_tier.minimum_turnover - current.minimum_turnover
        completed = max(Decimal("0.00"), turnover_value - current.minimum_turnover)
        amount_to_next_tier = max(Decimal("0.00"), next_tier.minimum_turnover - turnover_value)
        progress_percent = (completed * Decimal("100") / span).quantize(Decimal("0.01"))
        progress_percent = min(Decimal("100.00"), progress_percent)
    return TierProgressResponse(
        current_tier=TierResponse(
            minimum_turnover=current.minimum_turnover,
            cashback_percent=current.cashback_percent,
        ),
        next_tier=(
            TierResponse(
                minimum_turnover=next_tier.minimum_turnover,
                cashback_percent=next_tier.cashback_percent,
            )
            if next_tier is not None
            else None
        ),
        amount_to_next_tier=amount_to_next_tier,
        progress_percent=progress_percent,
        tiers=[
            TierResponse(
                minimum_turnover=tier.minimum_turnover,
                cashback_percent=tier.cashback_percent,
            )
            for tier in tiers
        ],
    )


async def profile_response(
    session: SessionDependency,
    customer: Customer,
    settings: SettingsDependency,
) -> ProfileResponse:
    """Build the customer profile with the dynamically selected loyalty tier."""
    account = await session.scalar(
        select(LoyaltyAccount).where(LoyaltyAccount.customer_id == customer.id)
    )
    if account is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Account missing"
        )
    progress = await tier_progress(session, account.lifetime_turnover)
    tier = progress.current_tier
    admin = await session.get(AdminUser, customer.telegram_user_id)
    admin_role = admin.role if admin is not None and admin.is_active else None
    now = datetime.now(UTC)
    lots = await open_bonus_lots(session, account.id)
    expiration = next_expiration(lots, now)
    return ProfileResponse(
        full_name=customer.full_name,
        phone=customer.phone,
        birth_date=customer.birth_date,
        gender=customer.gender,
        registered_at=customer.created_at,
        current_balance=usable_balance(account.current_balance, lots, now),
        lifetime_turnover=account.lifetime_turnover,
        tier=TierResponse(
            minimum_turnover=tier.minimum_turnover,
            cashback_percent=tier.cashback_percent,
        ),
        birthday_cashback_active=is_birthday_cashback_active(
            customer.birth_date,
            datetime.now(MINSK_TIMEZONE).date(),
            window_days=settings.birthday_cashback_window_days,
        ),
        birthday_cashback_percent=settings.birthday_cashback_percent,
        birthday_cashback_window_days=settings.birthday_cashback_window_days,
        cashback_promotion=(
            CashbackPromotionResponse(
                title=promotion.title,
                percent=promotion.percent,
                valid_until=promotion.valid_until,
            )
            if (promotion := await active_cashback_promotion(session, now)) is not None
            else None
        ),
        bonus_lifetime_months=settings.bonus_lifetime_months,
        next_expiration=(
            BonusExpirationResponse(
                amount=expiration.amount,
                valid_until=expiration.valid_until,
            )
            if expiration is not None
            else None
        ),
        is_owner=admin_role is AdminRole.OWNER,
        admin_role=admin_role,
        tier_progress=progress,
    )


@router.get("/contact-status", response_model=ContactStatusResponse)
async def get_contact_status(
    session: SessionDependency,
    identity: IdentityDependency,
) -> ContactStatusResponse:
    """Tell the Mini App whether Telegram has supplied a fresh contact number."""
    shared_at = await session.scalar(
        select(ContactShare.shared_at).where(
            ContactShare.telegram_user_id == identity.telegram_user_id
        )
    )
    is_available = shared_at is not None and shared_at >= datetime.now(UTC) - CONTACT_SHARE_TTL
    return ContactStatusResponse(is_available=is_available)


@router.post("/register", response_model=ProfileResponse, status_code=status.HTTP_201_CREATED)
async def register(
    payload: RegistrationRequest,
    session: SessionDependency,
    identity: IdentityDependency,
    settings: SettingsDependency,
) -> ProfileResponse:
    """Create a loyalty profile after a verified Telegram contact share."""
    contact_share = await session.get(ContactShare, identity.telegram_user_id)
    if contact_share is None or contact_share.shared_at < datetime.now(UTC) - CONTACT_SHARE_TTL:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Share your phone number in Telegram before registering",
        )

    existing_customer = await session.scalar(
        select(Customer).where(Customer.telegram_user_id == identity.telegram_user_id)
    )
    if existing_customer is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Loyalty profile already exists"
        )

    try:
        phone = normalize_phone(contact_share.phone)
    except InvalidPhoneError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid phone",
        ) from exc
    duplicate_phone = await session.scalar(select(Customer.id).where(Customer.phone == phone))
    if duplicate_phone is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This phone number is already registered in the loyalty programme",
        )

    customer = Customer(
        telegram_user_id=identity.telegram_user_id,
        telegram_username=identity.username,
        phone=phone,
        full_name=payload.full_name.strip(),
        birth_date=payload.birth_date,
        gender=payload.gender,
    )
    session.add(customer)
    await session.flush()
    session.add(LoyaltyAccount(customer_id=customer.id))
    await session.delete(contact_share)
    await session.commit()

    return await profile_response(session, customer, settings)


@router.get("/me", response_model=ProfileResponse)
async def get_profile(
    session: SessionDependency,
    settings: SettingsDependency,
    customer: CustomerDependency,
) -> ProfileResponse:
    """Return the authenticated customer's loyalty profile."""
    return await profile_response(session, customer, settings)


@router.patch("/me", response_model=ProfileResponse)
async def update_profile(
    payload: FullNameUpdateRequest,
    session: SessionDependency,
    settings: SettingsDependency,
    customer: CustomerDependency,
) -> ProfileResponse:
    """Allow only the agreed post-registration full-name change."""
    customer.full_name = payload.full_name.strip()
    await session.commit()
    return await profile_response(session, customer, settings)


@router.post("/code", response_model=CodeResponse)
async def generate_code(
    session: SessionDependency,
    settings: SettingsDependency,
    customer: CustomerDependency,
) -> CodeResponse:
    """Issue a new one-hour buyer code, invalidating the previous active code."""
    account_id = await session.scalar(
        select(LoyaltyAccount.id).where(LoyaltyAccount.customer_id == customer.id)
    )
    if account_id is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Account missing"
        )
    code, expires_at = await LoyaltyService(settings).generate_code(session, account_id)
    return CodeResponse(code=code, expires_at=expires_at)


@router.get("/purchases", response_model=PurchasePageResponse)
async def get_purchases(
    session: SessionDependency,
    customer: CustomerDependency,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=50),
) -> PurchasePageResponse:
    """List a customer's purchases newest first without exposing admin-only fields."""
    purchases = list(
        (
            await session.scalars(
                select(Purchase)
                .where(Purchase.customer_id == customer.id)
                .order_by(Purchase.created_at.desc())
                .offset(offset)
                .limit(limit + 1)
            )
        ).all()
    )
    next_offset = offset + limit if len(purchases) > limit else None
    return PurchasePageResponse(
        items=[PurchaseSummaryResponse.model_validate(item) for item in purchases[:limit]],
        next_offset=next_offset,
    )


@router.get("/transactions", response_model=BonusTransactionPageResponse)
async def get_bonus_transactions(
    session: SessionDependency,
    customer: CustomerDependency,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=50),
) -> BonusTransactionPageResponse:
    """Show the customer every immutable accrual and redemption behind the balance."""
    account_id = await session.scalar(
        select(LoyaltyAccount.id).where(LoyaltyAccount.customer_id == customer.id)
    )
    if account_id is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Account missing",
        )
    rows = (
        await session.execute(
            select(BonusTransaction, PromotionCampaign.title)
            .outerjoin(PromotionCampaign, PromotionCampaign.id == BonusTransaction.campaign_id)
            .where(BonusTransaction.account_id == account_id)
            # One purchase writes expiration, redemption and accrual with a shared timestamp;
            # list them newest-first in the order they happened, then by id for stable pages.
            .order_by(
                BonusTransaction.created_at.desc(),
                case(
                    (BonusTransaction.operation_type == BonusOperationType.EXPIRATION, 2),
                    (BonusTransaction.operation_type == BonusOperationType.REDEMPTION, 1),
                    else_=0,
                ),
                BonusTransaction.id,
            )
            .offset(offset)
            .limit(limit + 1)
        )
    ).all()
    return BonusTransactionPageResponse(
        items=[
            BonusTransactionResponse.model_validate(transaction).model_copy(
                update={"campaign_title": campaign_title}
            )
            for transaction, campaign_title in rows[:limit]
        ],
        next_offset=offset + limit if len(rows) > limit else None,
    )
