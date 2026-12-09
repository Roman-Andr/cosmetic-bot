"""Owner dashboard, exports, search, configuration and catalogue endpoints."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, time
from decimal import Decimal
from uuid import UUID

from aiogram.types import BufferedInputFile
from fastapi import APIRouter, HTTPException, Query, Response, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import (
    BotDependency,
    OwnerDependency,
    SalesAdminDependency,
    SessionDependency,
    SettingsDependency,
)
from app.api.rate_limit import BuyerCodeRateLimitDependency
from app.models import (
    AdminRole,
    AdminUser,
    Customer,
    LoyaltyAccount,
    Product,
    PromotionCampaign,
    Purchase,
)
from app.schemas.admin import (
    AddSalesAdminRequest,
    AdminAccessResponse,
    AdminStatsResponse,
    AdminUserResponse,
    BuyerLookupResponse,
    CampaignCreateRequest,
    CampaignLateDeliveryResponse,
    CampaignListResponse,
    CampaignPhotoUploadRequest,
    CampaignPhotoUploadResponse,
    CampaignPreviewResponse,
    CampaignResponse,
    CampaignUpdateRequest,
    CustomerDetailResponse,
    CustomerSearchResponse,
    ProductResponse,
    PurchasePreviewRequest,
    PurchasePreviewResponse,
    PurchaseRecordRequest,
    PurchaseRecordResponse,
    TierRuleResponse,
    TierRulesUpdateRequest,
)
from app.schemas.loyalty import PurchasePageResponse, PurchaseSummaryResponse
from app.services.campaigns import (
    CampaignDraft,
    CampaignError,
    CampaignNotFoundError,
    CampaignStateError,
    audience_size,
    cancel_campaign,
    cashback_is_running,
    create_campaign,
    decode_campaign_photo,
    draft_message,
    edited_campaign_draft,
    ensure_cashback_period_free,
    late_recipients_count,
    list_campaigns,
    send_campaign_to_late_recipients,
    stop_campaign_cashback,
    stored_campaign_message,
    update_campaign,
    validate_campaign,
)
from app.services.customer_data import mask_phone
from app.services.customer_search import search_customer_accounts
from app.services.loyalty import (
    InvalidCodeError,
    LoyaltyError,
    LoyaltyService,
    ProductNotFoundError,
    ProductSelection,
    money,
)
from app.services.reports import customer_report, purchase_report
from app.services.tier_rules import TierRuleValue, list_active_tiers, replace_active_tiers

router = APIRouter(prefix="/admin", tags=["admin"])
logger = logging.getLogger(__name__)


def as_utc_boundary(value: date | None, *, end: bool) -> datetime | None:
    """Convert an optional report-date boundary to an inclusive UTC timestamp."""
    if value is None:
        return None
    return datetime.combine(value, time.max if end else time.min, tzinfo=UTC)


def money_or_zero(value: Decimal | None) -> Decimal:
    """Normalise aggregate NULL values for API and XLSX output."""
    return value or Decimal("0.00")


@router.get("/access", response_model=AdminAccessResponse)
async def get_admin_access(admin: SalesAdminDependency) -> AdminAccessResponse:
    """Allow an administrator without a loyalty profile to open the work Mini App."""
    return AdminAccessResponse(role=admin.role)


@router.get("/products", response_model=list[ProductResponse])
async def search_products(
    session: SessionDependency,
    _: SalesAdminDependency,
    query: str = Query(default="", max_length=100),
) -> list[ProductResponse]:
    """List active products and optionally filter them for the sale selector."""
    term = query.strip()
    statement = select(Product).where(Product.is_active.is_(True))
    if term:
        statement = statement.where(
            or_(
                Product.title.ilike(f"%{term}%"),
                Product.external_id.ilike(f"%{term}%"),
            )
        )
    products = list((await session.scalars(statement.order_by(Product.title).limit(30))).all())
    return [
        ProductResponse(
            external_id=product.external_id,
            title=product.title,
            current_price=product.current_price,
        )
        for product in products
    ]


@router.post("/purchases/preview", response_model=PurchasePreviewResponse)
async def preview_purchase(
    payload: PurchasePreviewRequest,
    session: SessionDependency,
    settings: SettingsDependency,
    _: SalesAdminDependency,
    _rate_limit: BuyerCodeRateLimitDependency,
) -> PurchasePreviewResponse:
    """Use the same transactional calculation as the bot before confirming a sale."""
    try:
        preview = await LoyaltyService(settings).preview_purchase(
            session,
            buyer_code=payload.buyer_code,
            total_amount=payload.total_amount,
        )
    except InvalidCodeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except LoyaltyError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return PurchasePreviewResponse(
        customer_name=preview.customer_name,
        customer_phone_masked=mask_phone(preview.customer_phone),
        current_balance=preview.current_balance,
        total_amount=preview.total_amount,
        bonus_redeemed=preview.redeemed,
        cash_paid=preview.cash_paid,
        cashback_accrued=preview.accrued,
        cashback_percent=preview.cashback_percent,
        cashback_source=preview.cashback_source,
        cashback_campaign_title=preview.cashback_campaign_title,
    )


@router.get("/purchases/customer", response_model=BuyerLookupResponse)
async def lookup_purchase_customer(
    session: SessionDependency,
    settings: SettingsDependency,
    _: SalesAdminDependency,
    _rate_limit: BuyerCodeRateLimitDependency,
    buyer_code: str = Query(pattern=r"^\d{6}$"),
) -> BuyerLookupResponse:
    """Show a sales administrator who owns a valid code without consuming it."""
    try:
        buyer = await LoyaltyService(settings).lookup_buyer(
            session,
            buyer_code=buyer_code,
        )
    except InvalidCodeError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return BuyerLookupResponse(
        customer_name=buyer.customer_name,
        customer_phone_masked=mask_phone(buyer.customer_phone),
        registered_at=buyer.registered_at,
        current_balance=buyer.current_balance,
        cashback_percent=buyer.cashback_percent,
        cashback_source=buyer.cashback_source,
        cashback_campaign_title=buyer.cashback_campaign_title,
    )


@router.post(
    "/purchases",
    response_model=PurchaseRecordResponse,
    status_code=status.HTTP_201_CREATED,
)
async def record_purchase(
    payload: PurchaseRecordRequest,
    session: SessionDependency,
    settings: SettingsDependency,
    admin: SalesAdminDependency,
    _rate_limit: BuyerCodeRateLimitDependency,
) -> PurchaseRecordResponse:
    """Confirm a Mini App sale with the same service used by the bot FSM."""
    try:
        result = await LoyaltyService(settings).record_purchase(
            session,
            buyer_code=payload.buyer_code,
            recorded_by_telegram_id=admin.telegram_user_id,
            total_amount=payload.total_amount,
            selected_products=[
                ProductSelection(external_id=external_id)
                for external_id in dict.fromkeys(payload.product_external_ids)
            ],
        )
    except InvalidCodeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ProductNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    except LoyaltyError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    return PurchaseRecordResponse(
        purchase_id=result.purchase.id,
        bonus_redeemed=result.redeemed,
        cash_paid=result.purchase.cash_paid,
        cashback_accrued=result.accrued,
        cashback_percent=result.cashback_percent,
        cashback_source=result.cashback_source,
        cashback_campaign_title=result.cashback_campaign_title,
        balance_after=result.balance_after,
    )


@router.get("/customers/search", response_model=list[CustomerSearchResponse])
async def search_customers(
    session: SessionDependency,
    settings: SettingsDependency,
    _: OwnerDependency,
    query: str = Query(min_length=2, max_length=255),
) -> list[CustomerSearchResponse]:
    """Find customers by name, phone, or an active/current six-digit code."""
    rows = await search_customer_accounts(
        session,
        query,
        code_pepper=settings.loyalty_code_pepper,
        limit=30,
    )

    return [
        CustomerSearchResponse(
            customer_id=customer.id,
            full_name=customer.full_name,
            phone=customer.phone,
            telegram_user_id=customer.telegram_user_id,
            registered_at=customer.created_at,
            current_balance=account.current_balance,
            lifetime_turnover=account.lifetime_turnover,
        )
        for customer, account in rows
    ]


@router.get("/customers/{customer_id}", response_model=CustomerDetailResponse)
async def get_customer(
    customer_id: UUID,
    session: SessionDependency,
    _: OwnerDependency,
) -> CustomerDetailResponse:
    """Return an owner-visible customer card; purchase history has a dedicated endpoint."""
    row = await session.execute(
        select(Customer, LoyaltyAccount)
        .join(LoyaltyAccount, LoyaltyAccount.customer_id == Customer.id)
        .where(Customer.id == customer_id)
    )
    result = row.one_or_none()
    if result is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Customer not found")
    customer, account = result
    return CustomerDetailResponse(
        customer_id=customer.id,
        full_name=customer.full_name,
        phone=customer.phone,
        telegram_user_id=customer.telegram_user_id,
        registered_at=customer.created_at,
        current_balance=account.current_balance,
        lifetime_turnover=account.lifetime_turnover,
        birth_date=customer.birth_date,
        gender=customer.gender.value,
    )


@router.get("/customers/{customer_id}/purchases", response_model=PurchasePageResponse)
async def get_customer_purchases(
    customer_id: UUID,
    session: SessionDependency,
    _: OwnerDependency,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=50),
) -> PurchasePageResponse:
    """Show the owner a customer's date-and-amount purchase history."""
    customer_exists = await session.scalar(select(Customer.id).where(Customer.id == customer_id))
    if customer_exists is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Customer not found")
    purchases = list(
        (
            await session.scalars(
                select(Purchase)
                .where(Purchase.customer_id == customer_id)
                .order_by(Purchase.created_at.desc())
                .offset(offset)
                .limit(limit + 1)
            )
        ).all()
    )
    return PurchasePageResponse(
        items=[PurchaseSummaryResponse.model_validate(item) for item in purchases[:limit]],
        next_offset=offset + limit if len(purchases) > limit else None,
    )


@router.get("/stats", response_model=AdminStatsResponse)
async def get_stats(
    session: SessionDependency,
    _: OwnerDependency,
    date_from: date | None = None,
    date_to: date | None = None,
) -> AdminStatsResponse:
    """Return the owner dashboard aggregates for an optional period."""
    start = as_utc_boundary(date_from, end=False)
    end = as_utc_boundary(date_to, end=True)
    purchase_filters = []
    customer_filters = []
    if start is not None:
        purchase_filters.append(Purchase.created_at >= start)
        customer_filters.append(Customer.created_at >= start)
    if end is not None:
        purchase_filters.append(Purchase.created_at <= end)
        customer_filters.append(Customer.created_at <= end)

    registrations = await session.scalar(select(func.count(Customer.id)).where(*customer_filters))
    purchase_values = await session.execute(
        select(
            func.count(Purchase.id),
            func.coalesce(func.sum(Purchase.total_amount), 0),
            func.coalesce(func.sum(Purchase.cashback_accrued), 0),
            func.coalesce(func.sum(Purchase.bonus_redeemed), 0),
        ).where(*purchase_filters)
    )
    purchase_count, turnover, accrued, redeemed = purchase_values.one()
    liability = await session.scalar(
        select(func.coalesce(func.sum(LoyaltyAccount.current_balance), 0))
    )

    tiers = await list_active_tiers(session)
    accounts = list((await session.scalars(select(LoyaltyAccount.lifetime_turnover))).all())
    tier_distribution = {f"{tier.cashback_percent}%": 0 for tier in tiers}
    for turnover_value in accounts:
        eligible = [tier for tier in tiers if tier.minimum_turnover <= turnover_value]
        if eligible:
            tier_distribution[f"{eligible[-1].cashback_percent}%"] += 1

    return AdminStatsResponse(
        registrations=registrations or 0,
        purchase_count=purchase_count or 0,
        turnover=money_or_zero(turnover),
        accrued_bonuses=money_or_zero(accrued),
        redeemed_bonuses=money_or_zero(redeemed),
        bonus_liability=money_or_zero(liability),
        tier_distribution=tier_distribution,
    )


@router.get("/tiers", response_model=list[TierRuleResponse])
async def get_tiers(session: SessionDependency, _: OwnerDependency) -> list[TierRuleResponse]:
    """List current owner-configurable loyalty thresholds."""
    tiers = await list_active_tiers(session)
    return [
        TierRuleResponse(
            id=tier.id,
            minimum_turnover=tier.minimum_turnover,
            cashback_percent=tier.cashback_percent,
        )
        for tier in tiers
    ]


@router.put("/tiers", response_model=list[TierRuleResponse])
async def replace_tiers(
    payload: TierRulesUpdateRequest,
    session: SessionDependency,
    owner: OwnerDependency,
) -> list[TierRuleResponse]:
    """Replace active rules and persist the old/new configuration in the audit log."""
    new_rules = await replace_active_tiers(
        session,
        [
            TierRuleValue(
                minimum_turnover=rule.minimum_turnover,
                cashback_percent=rule.cashback_percent,
            )
            for rule in payload.rules
        ],
        actor_telegram_id=owner.telegram_user_id,
    )
    return [
        TierRuleResponse(
            id=tier.id,
            minimum_turnover=tier.minimum_turnover,
            cashback_percent=tier.cashback_percent,
        )
        for tier in new_rules
    ]


@router.get("/administrators", response_model=list[AdminUserResponse])
async def get_administrators(
    session: SessionDependency,
    _: OwnerDependency,
) -> list[AdminUserResponse]:
    """List owner and sales accounts configured for this bot."""
    administrators = list(
        (await session.scalars(select(AdminUser).order_by(AdminUser.created_at))).all()
    )
    return [
        AdminUserResponse(
            telegram_user_id=admin.telegram_user_id,
            role=admin.role.value,
            is_active=admin.is_active,
            created_at=admin.created_at,
        )
        for admin in administrators
    ]


@router.post(
    "/administrators", response_model=AdminUserResponse, status_code=status.HTTP_201_CREATED
)
async def add_sales_administrator(
    payload: AddSalesAdminRequest,
    session: SessionDependency,
    owner: OwnerDependency,
) -> AdminUserResponse:
    """Grant a Telegram user sales-only access without creating more owners."""
    existing = await session.get(AdminUser, payload.telegram_user_id)
    if existing is not None and existing.role is AdminRole.OWNER:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Cannot replace the owner role"
        )
    if existing is None:
        existing = AdminUser(
            telegram_user_id=payload.telegram_user_id,
            role=AdminRole.SALES,
            added_by_telegram_id=owner.telegram_user_id,
        )
        session.add(existing)
    else:
        existing.role = AdminRole.SALES
        existing.is_active = True
        existing.added_by_telegram_id = owner.telegram_user_id
    await session.commit()
    return AdminUserResponse(
        telegram_user_id=existing.telegram_user_id,
        role=existing.role.value,
        is_active=existing.is_active,
        created_at=existing.created_at,
    )


def workbook_response(content: bytes, filename: str) -> Response:
    """Return an in-memory XLSX report as an owner-only download."""
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/exports/customers")
async def export_customers(session: SessionDependency, _: OwnerDependency) -> Response:
    """Build the approved customer export on demand for the owner only."""
    return workbook_response(await customer_report(session), "customers.xlsx")


@router.get("/exports/purchases")
async def export_purchases(
    session: SessionDependency,
    _: OwnerDependency,
    date_from: date | None = None,
    date_to: date | None = None,
) -> Response:
    """Build the approved purchase export with selected product snapshots."""
    start = as_utc_boundary(date_from, end=False)
    end = as_utc_boundary(date_to, end=True)
    return workbook_response(
        await purchase_report(session, date_from=start, date_to=end),
        "purchases.xlsx",
    )


def campaign_response(campaign: PromotionCampaign, *, late_recipients: int = 0) -> CampaignResponse:
    """Hide Telegram's internal file identifier from the dashboard payload."""
    return CampaignResponse(
        id=campaign.id,
        title=campaign.title,
        message_text=stored_campaign_message(campaign),
        owner_text=campaign.message_text,
        has_photo=campaign.photo_file_id is not None,
        bonus_amount=campaign.bonus_amount,
        bonus_valid_until=campaign.bonus_valid_until,
        cashback_percent=campaign.cashback_percent,
        cashback_valid_until=campaign.cashback_valid_until,
        cashback_stopped_at=campaign.cashback_stopped_at,
        cashback_running=cashback_is_running(campaign, datetime.now(UTC)),
        starts_at=campaign.starts_at,
        status=campaign.status,
        recipients_count=campaign.recipients_count,
        late_recipients_count=late_recipients,
        launched_at=campaign.launched_at,
        cancelled_at=campaign.cancelled_at,
        created_at=campaign.created_at,
    )


def campaign_draft(payload: CampaignCreateRequest) -> CampaignDraft:
    """Translate the API contract into the service-level draft."""
    return CampaignDraft(
        title=payload.title,
        message_text=payload.message_text,
        photo_file_id=payload.photo_file_id,
        bonus_amount=payload.bonus_amount,
        bonus_valid_until=payload.bonus_valid_until,
        cashback_percent=payload.cashback_percent,
        cashback_valid_until=payload.cashback_valid_until,
        starts_at=payload.starts_at,
    )


@router.get("/campaigns", response_model=CampaignListResponse)
async def get_campaigns(session: SessionDependency, _: OwnerDependency) -> CampaignListResponse:
    """List recent campaigns with the audience a new campaign would reach."""
    now = datetime.now(UTC)
    return CampaignListResponse(
        audience_size=await audience_size(session),
        items=[
            campaign_response(
                campaign, late_recipients=await late_recipients_count(session, campaign, now)
            )
            for campaign in await list_campaigns(session)
        ],
    )


async def campaign_preview(
    session: AsyncSession, draft: CampaignDraft, *, exclude_id: UUID | None = None
) -> CampaignPreviewResponse:
    """Validate a draft and show the exact customer message before the irreversible launch."""
    try:
        validate_campaign(draft, datetime.now(UTC))
        await ensure_cashback_period_free(session, draft, exclude_id=exclude_id)
    except CampaignError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    recipients = await audience_size(session)
    return CampaignPreviewResponse(
        message_text=draft_message(draft),
        audience_size=recipients,
        total_bonus=money(draft.bonus_amount * recipients),
    )


@router.post("/campaigns/preview", response_model=CampaignPreviewResponse)
async def preview_campaign(
    payload: CampaignCreateRequest,
    session: SessionDependency,
    _: OwnerDependency,
) -> CampaignPreviewResponse:
    """Preview a new campaign."""
    return await campaign_preview(session, campaign_draft(payload))


@router.post("/campaigns/{campaign_id}/preview", response_model=CampaignPreviewResponse)
async def preview_campaign_update(
    campaign_id: UUID,
    payload: CampaignUpdateRequest,
    session: SessionDependency,
    _: OwnerDependency,
) -> CampaignPreviewResponse:
    """Preview the edits to a scheduled campaign, including the picture it already has."""
    try:
        _campaign, draft = await edited_campaign_draft(
            session, campaign_id, campaign_draft(payload), keep_photo=payload.keep_photo
        )
    except CampaignNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except CampaignStateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return await campaign_preview(session, draft, exclude_id=campaign_id)


@router.post(
    "/campaigns",
    response_model=CampaignResponse,
    status_code=status.HTTP_201_CREATED,
)
async def schedule_campaign(
    payload: CampaignCreateRequest,
    session: SessionDependency,
    owner: OwnerDependency,
) -> CampaignResponse:
    """Schedule a campaign; the automation loop launches it once its start time arrives."""
    try:
        campaign = await create_campaign(
            session,
            campaign_draft(payload),
            actor_telegram_id=owner.telegram_user_id,
            now=datetime.now(UTC),
        )
    except CampaignError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    return campaign_response(campaign)


@router.put("/campaigns/{campaign_id}", response_model=CampaignResponse)
async def edit_scheduled_campaign(
    campaign_id: UUID,
    payload: CampaignUpdateRequest,
    session: SessionDependency,
    owner: OwnerDependency,
) -> CampaignResponse:
    """Edit a campaign before launch; once it has started, its gifts are immutable."""
    try:
        campaign = await update_campaign(
            session,
            campaign_id,
            campaign_draft(payload),
            keep_photo=payload.keep_photo,
            actor_telegram_id=owner.telegram_user_id,
            now=datetime.now(UTC),
        )
    except CampaignNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except CampaignStateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except CampaignError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    return campaign_response(campaign)


@router.post(
    "/campaigns/{campaign_id}/late-recipients", response_model=CampaignLateDeliveryResponse
)
async def send_to_late_recipients(
    campaign_id: UUID,
    session: SessionDependency,
    owner: OwnerDependency,
) -> CampaignLateDeliveryResponse:
    """Send a launched gift campaign to customers who registered after it started."""
    try:
        recipients = await send_campaign_to_late_recipients(
            session,
            campaign_id,
            actor_telegram_id=owner.telegram_user_id,
            now=datetime.now(UTC),
        )
    except CampaignNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except CampaignStateError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return CampaignLateDeliveryResponse(recipients=recipients)


@router.post("/campaigns/{campaign_id}/stop-cashback", response_model=CampaignResponse)
async def stop_cashback(
    campaign_id: UUID,
    session: SessionDependency,
    owner: OwnerDependency,
) -> CampaignResponse:
    """End a running campaign cashback early; past purchases keep what they accrued."""
    now = datetime.now(UTC)
    try:
        campaign = await stop_campaign_cashback(
            session, campaign_id, actor_telegram_id=owner.telegram_user_id, now=now
        )
    except CampaignNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except CampaignError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return campaign_response(
        campaign, late_recipients=await late_recipients_count(session, campaign, now)
    )


@router.post("/campaigns/{campaign_id}/cancel", response_model=CampaignResponse)
async def cancel_scheduled_campaign(
    campaign_id: UUID,
    session: SessionDependency,
    owner: OwnerDependency,
) -> CampaignResponse:
    """Cancel a campaign before launch; launched gifts stay in the immutable ledger."""
    try:
        campaign = await cancel_campaign(
            session,
            campaign_id,
            actor_telegram_id=owner.telegram_user_id,
            now=datetime.now(UTC),
        )
    except CampaignNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except CampaignError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return campaign_response(campaign)


@router.post("/campaigns/photo", response_model=CampaignPhotoUploadResponse)
async def upload_campaign_photo(
    payload: CampaignPhotoUploadRequest,
    bot: BotDependency,
    owner: OwnerDependency,
) -> CampaignPhotoUploadResponse:
    """Upload the picture to Telegram once, via the owner's chat, and reuse its file id."""
    try:
        image = decode_campaign_photo(payload.image_base64)
    except CampaignError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    try:
        message = await bot.send_photo(
            owner.telegram_user_id,
            photo=BufferedInputFile(image, filename="campaign.jpg"),
            caption="Картинка для акции загружена. Так она будет выглядеть в рассылке.",
        )
    except Exception as exc:
        logger.warning("Campaign photo upload to Telegram failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Telegram не принял картинку. Попробуйте ещё раз или выберите другую.",
        ) from exc
    if not message.photo:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Telegram не вернул загруженную картинку.",
        )
    return CampaignPhotoUploadResponse(photo_file_id=message.photo[-1].file_id)
