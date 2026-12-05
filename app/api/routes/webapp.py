"""Telegram Mini App (WebApp) backend routes."""
import logging
from typing import Optional, List, Dict, Any
from datetime import datetime, timezone, timedelta
import uuid

from fastapi import APIRouter, Depends, Query, Header, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select, and_, or_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db
from app.database.models.user import User, Wallet
from app.database.models.order import Order
from app.database.models.payment import Payment
from app.database.models.subscription import Subscription
from app.database.models.product import Product
from app.database.models.panel import Panel, Server, Inbound
from app.database.models.bot import TelegramBot
from app.core.config import settings, get_live_env
from app.core.constants import SubscriptionStatus, OrderStatus, PaymentStatus, PaymentMethod, UserRole
from app.core.security import validate_telegram_init_data
from app.services.settings_service import get_effective_bot_username
from app.services.lucky_wheel_service import LuckyWheelService
from app.services import maintenance
from app.services.gift_card_service import GiftCardService
from app.modules.vouchers.service import VoucherService
from app.services.flash_sale_service import FlashSaleService
from app.services.emergency_grace_service import EmergencyGraceService
from app.modules.accounting.service import AccountingService
from app.modules.subscriptions.service import SubscriptionService
from app.integrations.xui.schemas import ClientSpec

logger = logging.getLogger(__name__)

router = APIRouter()


async def _get_active_bot_token(db: AsyncSession) -> str:
    res = await db.execute(select(TelegramBot).where(TelegramBot.is_active == True))
    active_bot = res.scalars().first()
    if active_bot and active_bot.token:
        return active_bot.token
    return settings.BOT_TOKEN or ""


async def resolve_webapp_caller(
    authorization: Optional[str],
    x_telegram_init_data: Optional[str],
    tg_id_param: Optional[int],
    db: AsyncSession,
) -> Optional[User]:
    """Validate Telegram initData cryptographic HMAC-SHA256 signature and return authenticated User."""
    raw_init_data = None
    if isinstance(authorization, str) and authorization.strip():
        raw_val = authorization.strip()
        if raw_val.lower().startswith("tma "):
            raw_init_data = raw_val[4:].strip()
        elif raw_val.lower().startswith("bearer "):
            raw_init_data = raw_val[7:].strip()
        else:
            raw_init_data = raw_val
    elif isinstance(x_telegram_init_data, str) and x_telegram_init_data.strip():
        raw_init_data = x_telegram_init_data.strip()

    if raw_init_data:
        token = await _get_active_bot_token(db)
        validated = validate_telegram_init_data(raw_init_data, token)
        if validated and "user" in validated and isinstance(validated["user"], dict):
            tg_user = validated["user"]
            auth_tg_id = tg_user.get("id")
            if auth_tg_id:
                user_res = await db.execute(select(User).where(User.telegram_id == auth_tg_id))
                user = user_res.scalars().first()
                if not user:
                    import secrets
                    user = User(
                        id=uuid.uuid4(),
                        telegram_id=auth_tg_id,
                        first_name=tg_user.get("first_name", "کاربر گرامی"),
                        last_name=tg_user.get("last_name"),
                        username=tg_user.get("username"),
                        referral_code=f"ref{secrets.token_hex(4)}",
                        role=UserRole.CUSTOMER,
                    )
                    db.add(user)
                    await db.flush()
                    wallet = Wallet(id=uuid.uuid4(), user_id=user.id, balance_irr=0)
                    db.add(wallet)
                    await db.flush()
                if user and (user.is_banned or not user.is_active):
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="حساب کاربری شما مسدود شده است و امکان استفاده از خدمات را ندارید.",
                    )
                return user
        else:
            logger.warning("MiniApp authentication: Invalid or forged Telegram initData signature received!")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="امضای هویت تلگرام معتبر نیست. لطفاً مجدداً از درون ربات وارد شوید.",
            )

    # Fallback to tg_id strictly in explicit test environment when no active bot token is configured
    if tg_id_param:
        app_env = str(getattr(settings, "ENVIRONMENT", "") or "").lower()
        active_token = await _get_active_bot_token(db)
        if app_env == "test" and not active_token:
            user_res = await db.execute(select(User).where(User.telegram_id == tg_id_param))
            user = user_res.scalars().first()
            if user and (user.is_banned or not user.is_active):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="حساب کاربری شما مسدود شده است و امکان استفاده از خدمات را ندارید.",
                )
            return user

    return None


class RenewWebRequest(BaseModel):
    subscription_id: str = Field(..., description="UUID of the subscription to renew or upgrade")
    product_id: str = Field(..., description="UUID of the product package selected")
    telegram_id: Optional[int] = Field(None, description="Telegram ID of the customer")


class PurchaseWebRequest(BaseModel):
    product_id: str = Field(..., description="UUID of the product package to buy")
    telegram_id: Optional[int] = Field(None, description="Telegram ID of the customer")


class EmergencyGraceRequest(BaseModel):
    subscription_id: str = Field(..., description="UUID of the subscription to receive 24h grace")
    telegram_id: Optional[int] = Field(None, description="Telegram ID of the customer")


@router.get("/user-data")
async def get_webapp_user_data(
    authorization: Optional[str] = Header(None),
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    tg_id: Optional[int] = Query(None, description="Telegram user ID"),
    token: Optional[str] = Query(None, description="Subscription token or direct token"),
    sub_id: Optional[str] = Query(None, description="Direct subscription UUID"),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Fetch profile, subscriptions (active and expired), and renewal packages for Telegram Mini App."""
    authorization = authorization if isinstance(authorization, str) else None
    x_telegram_init_data = x_telegram_init_data if isinstance(x_telegram_init_data, str) else None
    tg_id = tg_id if isinstance(tg_id, int) else None
    token = token if isinstance(token, str) else None
    sub_id = sub_id if isinstance(sub_id, str) else None

    auth_user = await resolve_webapp_caller(authorization, x_telegram_init_data, tg_id, db)
    if auth_user and (auth_user.is_banned or not auth_user.is_active):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="حساب کاربری شما مسدود شده است و امکان استفاده از خدمات را ندارید.",
        )

    target_sub = None
    token_matched = False

    # Resolve single subscription by sub_id or token when caller is not authenticated via Telegram initData
    if not auth_user and token:
        sub_res = await db.execute(select(Subscription).where(Subscription.subscription_token == token))
        target_sub = sub_res.scalars().first()
        if target_sub:
            token_matched = True

    # SECURITY: unauthenticated lookup by raw sub_id is disabled (metadata leak / IDOR).
    # Callers must present valid Telegram initData or a subscription token.
    if not auth_user and not target_sub and sub_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="احراز هویت تلگرام یا توکن اشتراک الزامی است.",
        )

    if not auth_user and target_sub:
        owner = await db.get(User, target_sub.user_id)
        if not owner or owner.is_banned or not owner.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="حساب کاربری مرتبط با این اشتراک غیرفعال یا مسدود است.",
            )

    # Fetch subscriptions (full list only for authenticated user; single target_sub for token/sub_id view)
    subs_data = []
    sub_service = SubscriptionService(db)
    allowed_statuses = {
        SubscriptionStatus.ACTIVE,
        SubscriptionStatus.EXPIRED,
        SubscriptionStatus.SUSPENDED,
        SubscriptionStatus.DISABLED,
    }

    all_subs: List[Subscription] = []
    if auth_user:
        subs_query = await db.execute(
            select(Subscription)
            .where(
                and_(
                    Subscription.user_id == auth_user.id,
                    Subscription.status.in_(list(allowed_statuses)),
                )
            )
            .order_by(Subscription.created_at.desc())
        )
        all_subs = list(subs_query.scalars().all())
    elif target_sub and target_sub.status in allowed_statuses:
        all_subs = [target_sub]

    if all_subs:
        now = datetime.now(timezone.utc)
        for s in all_subs:
            limit_b = s.traffic_limit_bytes or 0
            used_b = s.traffic_used_bytes or 0
            limit_gb = round(limit_b / (1024**3), 2) if limit_b > 0 else 0
            used_gb = round(used_b / (1024**3), 2)
            rem_gb = round(max(0, limit_b - used_b) / (1024**3), 2) if limit_b > 0 else 999.0

            usage_pct = 0
            if limit_b > 0:
                usage_pct = min(100, int((used_b / limit_b) * 100))

            rem_days = 0
            if s.expires_at:
                exp = s.expires_at if s.expires_at.tzinfo else s.expires_at.replace(tzinfo=timezone.utc)
                diff = exp - now
                rem_days = max(0, diff.days)

            # Expose connection links only to authenticated user or matching subscription token holder
            can_view_secrets = bool(auth_user or token_matched)
            sub_url = f"{settings.SERVER_HOST}/sub/{s.subscription_token}" if can_view_secrets else ""
            direct_link = ""
            flag_emoji = "🌐"
            loc_title = "سرور اختصاصی"
            try:
                conn_info = await sub_service.get_connection_details(s.id)
                if can_view_secrets:
                    sub_url = conn_info.get("subscription_url") or sub_url
                    direct_link = conn_info.get("direct_link") or ""
                flag_emoji = conn_info.get("flag") or flag_emoji
                loc_title = conn_info.get("location") or loc_title
            except Exception as e_conn:
                logger.debug(f"Connection details fallback for sub {s.id}: {e_conn}")

            subs_data.append({
                "id": str(s.id),
                "client_email": s.client_email,
                "protocol": (s.protocol or "vless").upper(),
                "status": s.status,
                "used_gb": used_gb,
                "limit_gb": limit_gb,
                "remaining_gb": rem_gb,
                "usage_percentage": usage_pct,
                "auto_renew": bool(getattr(s, "auto_renew", False)),
                "expires_at": s.expires_at.isoformat() if s.expires_at else None,
                "remaining_days": rem_days,
                "subscription_url": sub_url,
                "direct_link": direct_link,
                "server_flag": flag_emoji,
                "server_location": loc_title,
                "created_at": s.created_at.isoformat() if s.created_at else None,
            })

    # Fetch available products (packages) and flash sale status
    flash_sale_info = FlashSaleService.get_flash_sale_info()
    is_flash = flash_sale_info.get("is_active", False)
    flash_pct = flash_sale_info.get("discount_percent", 0)

    products_res = await db.execute(
        select(Product)
        .where(Product.is_active == True)
        .order_by(Product.sort_order.asc(), Product.price_irr.asc())
    )
    products = list(products_res.scalars().all())
    products_data = [
        {
            "id": str(p.id),
            "name": p.name,
            "description": p.description or "",
            "traffic_gb": p.traffic_gb,
            "duration_days": p.duration_days,
            "price_toman": p.price_toman,
            "final_price_toman": FlashSaleService.calculate_discounted_price(p.price_toman) if is_flash else p.price_toman,
            "discount_percent": flash_pct if is_flash else 0,
            "is_featured": getattr(p, "is_featured", False),
        }
        for p in products
    ]

    effective_bot = await get_effective_bot_username(db)

    wallet_balance = 0
    if auth_user:
        wallet = auth_user.wallet
        if not wallet:
            w_res = await db.execute(select(Wallet).where(Wallet.user_id == auth_user.id))
            wallet = w_res.scalars().first()
        if wallet:
            wallet_balance = wallet.balance_toman

    return {
        "success": True,
        "user": {
            "id": str(auth_user.id),
            "telegram_id": auth_user.telegram_id,
            "first_name": auth_user.first_name or "کاربر گرامی",
            "username": auth_user.username or "",
            "balance_toman": wallet_balance,
            "role": auth_user.role or "user",
        } if auth_user else None,
        "subscriptions": subs_data,
        "products": products_data,
        "flash_sale": flash_sale_info,
        "bot_username": effective_bot.lstrip("@"),
        "server_time": datetime.now(timezone.utc).isoformat(),
    }


async def _closed_for_maintenance() -> None:
    if await maintenance.is_on():
        raise HTTPException(status_code=503, detail=maintenance.MESSAGE)


@router.post("/renew", dependencies=[Depends(_closed_for_maintenance)])
async def webapp_renew_subscription(
    req: RenewWebRequest,
    authorization: Optional[str] = Header(None),
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Renew or upgrade a subscription via wallet balance directly inside the Mini App with full panel sync and payment logging."""
    try:
        sub_uuid = uuid.UUID(req.subscription_id)
        prod_uuid = uuid.UUID(req.product_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="شناسه اشتراک یا پکیج نامعتبر است.")

    # Lock the row so concurrent renewals cannot double-debit for a single extension
    sub = (
        await db.execute(select(Subscription).where(Subscription.id == sub_uuid).with_for_update())
    ).scalars().first()
    if not sub:
        raise HTTPException(status_code=404, detail="اشتراک مورد نظر یافت نشد.")

    # Authenticate caller
    auth_user = await resolve_webapp_caller(authorization, x_telegram_init_data, req.telegram_id, db)
    if not auth_user:
        raise HTTPException(status_code=401, detail="احراز هویت تلگرام الزامی است.")
    if auth_user.is_banned or not auth_user.is_active:
        raise HTTPException(status_code=403, detail="حساب کاربری شما مسدود شده است.")

    user = await db.get(User, sub.user_id)
    if not user:
        raise HTTPException(status_code=404, detail="کاربر مالک اشتراک یافت نشد.")

    if auth_user.id != user.id and auth_user.telegram_id != user.telegram_id:
        raise HTTPException(status_code=403, detail="شما دسترسی به تمدید این اشتراک را ندارید.")

    product = await db.get(Product, prod_uuid)
    if not product or not product.is_active:
        raise HTTPException(status_code=400, detail="بسته انتخابی فعال نیست.")

    # Calculate effective price with flash sale discount if active
    effective_price_toman = FlashSaleService.calculate_discounted_price(product.price_toman)
    effective_price_irr = effective_price_toman * 10

    # Check wallet existence and perform atomic conditional debit to prevent double-spend races
    wallet = user.wallet
    if not wallet:
        w_res = await db.execute(select(Wallet).where(Wallet.user_id == user.id))
        wallet = w_res.scalars().first()

    if not wallet:
        diff = effective_price_toman
        return {
            "success": False,
            "needs_topup": True,
            "message": f"موجودی کیف پول شما کافی نیست. کسری: {diff:,} تومان",
            "required_toman": effective_price_toman,
            "current_balance": 0,
            "shortage_toman": diff,
        }

    wallet_id = wallet.id
    user_id = user.id
    product_id = product.id
    product_name = product.name
    sub_server_id = sub.server_id
    sub_panel_id = sub.panel_id
    sub_inbound_id = sub.inbound_id
    sub_client_uuid = sub.client_uuid
    sub_client_email = sub.client_email
    sub_protocol = sub.protocol or "vless"
    sub_token = sub.subscription_token

    # Calculate new traffic & expiry before committing debit
    now = datetime.now(timezone.utc)
    add_traffic_bytes = product.traffic_bytes or int(product.traffic_gb * (1024**3))
    base_limit = max(sub.traffic_limit_bytes or 0, sub.traffic_used_bytes or 0)
    new_traffic_limit_bytes = base_limit + add_traffic_bytes

    current_expiry = sub.expires_at or now
    if current_expiry.tzinfo is None:
        current_expiry = current_expiry.replace(tzinfo=timezone.utc)
    base_date = max(now, current_expiry)
    new_expires_at = base_date + timedelta(days=product.duration_days)

    # 1. Atomic conditional SQL debit before calling remote 3X-UI panel
    debit_res = await db.execute(
        update(Wallet)
        .where(and_(Wallet.id == wallet_id, Wallet.balance_irr >= effective_price_irr))
        .values(balance_irr=Wallet.balance_irr - effective_price_irr)
    )
    if debit_res.rowcount != 1:
        await db.refresh(wallet)
        current_balance = wallet.balance_toman
        diff = max(0, effective_price_toman - current_balance)
        return {
            "success": False,
            "needs_topup": True,
            "message": f"موجودی کیف پول شما کافی نیست. کسری: {diff:,} تومان",
            "required_toman": effective_price_toman,
            "current_balance": current_balance,
            "shortage_toman": diff,
        }
    await db.commit()

    # 2. Sync client settings with remote 3X-UI / VPN-UI panel; atomically refund on failure
    try:
        panel = await db.get(Panel, sub_panel_id) if sub_panel_id else None
        inbound = await db.get(Inbound, sub_inbound_id) if sub_inbound_id else None
        if panel and inbound and panel.is_active:
            from app.integrations.xui.client import ThreeXUIClient
            from app.integrations.xui.adapter import ThreeXUIPanelAdapter
            client = ThreeXUIClient(
                base_url=panel.base_url,
                username=panel.username,
                password=panel.password,
                api_token=panel.api_token,
                login_secret=panel.login_secret,
            )
            adapter = ThreeXUIPanelAdapter(client)
            remote_inb = getattr(inbound, "remote_inbound_id", getattr(inbound, "panel_inbound_id", 1))
            expiry_ms = int(new_expires_at.timestamp() * 1000)
            spec = ClientSpec(
                id=sub_client_uuid,
                email=sub_client_email,
                flow="xtls-rprx-vision" if sub_protocol.lower() == "vless" else "",
                limitIp=2,
                totalGB=new_traffic_limit_bytes,
                expiryTime=expiry_ms,
                enable=True,
                subId=sub_token,
            )
            if not await adapter.update_client(remote_inb, sub_client_uuid, spec):
                raise RuntimeError("panel rejected client update")
            logger.info(f"MiniApp Renew: Successfully synced client {sub_client_email} to panel {panel.name}")
    except Exception as exc:
        logger.error(f"MiniApp Renew: Panel sync failed for sub {sub_uuid}: {exc}")
        await db.rollback()
        await db.execute(
            update(Wallet)
            .where(Wallet.id == wallet_id)
            .values(balance_irr=Wallet.balance_irr + effective_price_irr)
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="خطا در برقراری ارتباط با سرور VPN. هزینه از حساب شما کسر نگردید و تمدید انجام نشد.",
        )

    # 3. Apply subscription update, Order, Payment, and Accounting ledger
    sub = await db.get(Subscription, sub_uuid)
    sub.traffic_limit_bytes = new_traffic_limit_bytes
    sub.expires_at = new_expires_at
    sub.status = SubscriptionStatus.ACTIVE
    sub.alert_traffic_sent = False
    sub.alert_time_sent = False

    order = Order(
        id=uuid.uuid4(),
        user_id=user_id,
        product_id=product_id,
        server_id=sub_server_id,
        total_price_irr=effective_price_irr,
        status=OrderStatus.COMPLETED,
    )
    db.add(order)

    payment = Payment(
        id=uuid.uuid4(),
        order_id=order.id,
        user_id=user_id,
        amount_irr=effective_price_irr,
        provider=PaymentMethod.WALLET,
        status=PaymentStatus.PAID,
        tracking_code=f"WAL-{uuid.uuid4().hex[:8].upper()}",
        paid_at=now,
    )
    db.add(payment)

    accounting_svc = AccountingService(db)
    try:
        await accounting_svc.record_order_purchase_from_wallet(
            user_id=str(user_id),
            order_id=str(order.id),
            amount_irr=effective_price_irr,
        )
    except Exception as acct_err:
        logger.warning(f"Accounting ledger write skipped for web renew: {acct_err}")

    await db.commit()
    wallet = await db.get(Wallet, wallet_id)
    if wallet:
        await db.refresh(wallet)

    logger.info(
        f"MiniApp Renew SUCCESS: User {user_id} renewed sub {sub.id} with product {product_name} ({effective_price_toman} Toman)"
    )

    return {
        "success": True,
        "message": f"اشتراک شما با موفقیت با بسته «{product_name}» تمدید/ارتقا یافت.",
        "new_balance": wallet.balance_toman if wallet else 0,
        "remaining_gb": sub.remaining_gb,
        "expires_at": sub.expires_at.isoformat(),
    }


@router.post("/purchase", dependencies=[Depends(_closed_for_maintenance)])
async def webapp_purchase_subscription(
    req: PurchaseWebRequest,
    authorization: Optional[str] = Header(None),
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """First-time purchase or buying a new service directly inside Mini App via wallet balance."""
    try:
        prod_uuid = uuid.UUID(req.product_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="شناسه پکیج نامعتبر است.")

    user = await resolve_webapp_caller(authorization, x_telegram_init_data, req.telegram_id, db)
    if not user:
        raise HTTPException(status_code=401, detail="جهت خرید اشتراک ابتدا باید وارد حساب خود شوید.")

    product = await db.get(Product, prod_uuid)
    if not product or not product.is_active:
        raise HTTPException(status_code=400, detail="بسته انتخابی فعال نیست.")

    effective_price_toman = FlashSaleService.calculate_discounted_price(product.price_toman)
    effective_price_irr = effective_price_toman * 10

    wallet = user.wallet
    if not wallet:
        w_res = await db.execute(select(Wallet).where(Wallet.user_id == user.id))
        wallet = w_res.scalars().first()

    current_balance = wallet.balance_toman if wallet else 0
    if current_balance < effective_price_toman:
        diff = effective_price_toman - current_balance
        return {
            "success": False,
            "needs_topup": True,
            "message": f"موجودی کیف پول شما کافی نیست. کسری: {diff:,} تومان",
            "required_toman": effective_price_toman,
            "current_balance": current_balance,
            "shortage_toman": diff,
        }

    from app.modules.orders.service import OrderService
    order_svc = OrderService(db)
    order = await order_svc.create_order(
        user_id=user.id,
        product_id=product.id,
        idempotency_key=f"webapp_buy_{user.id}_{product.id}_{int(datetime.now(timezone.utc).timestamp())}",
    )
    payment, init_res = await order_svc.initiate_payment(
        order_id=order.id,
        method=PaymentMethod.WALLET,
    )
    await db.commit()

    return {
        "success": True,
        "message": f"سفارش شما با بسته «{product.name}» با موفقیت فعال شد! 🎉",
        "order_id": str(order.id),
        "new_balance": wallet.balance_toman if wallet else 0,
    }


# =========================================================================
# LUCKY WHEEL WEBAPP ENDPOINTS
# =========================================================================

class SpinWheelRequest(BaseModel):
    telegram_id: Optional[int] = None
    user_id: Optional[str] = None


async def _resolve_user_helper(
    tg_id: Optional[int],
    u_id_str: Optional[str],
    db: AsyncSession,
    authorization: Optional[str] = None,
    x_telegram_init_data: Optional[str] = None,
) -> Optional[User]:
    if authorization or x_telegram_init_data:
        try:
            auth_u = await resolve_webapp_caller(authorization, x_telegram_init_data, tg_id, db)
            if auth_u:
                if auth_u.is_banned or not auth_u.is_active:
                    raise HTTPException(status_code=403, detail="حساب کاربری شما مسدود شده است.")
                return auth_u
        except HTTPException:
            raise
        except Exception:
            pass

    app_env = str(getattr(settings, "ENVIRONMENT", "") or "").lower()
    active_token = await _get_active_bot_token(db)
    if app_env == "test" and not active_token:
        if tg_id:
            user_res = await db.execute(select(User).where(User.telegram_id == tg_id))
            user = user_res.scalars().first()
            if user:
                if user.is_banned or not user.is_active:
                    raise HTTPException(status_code=403, detail="حساب کاربری شما مسدود شده است.")
                return user
        if u_id_str:
            try:
                u_uuid = uuid.UUID(u_id_str)
                user = await db.get(User, u_uuid)
                if user:
                    if user.is_banned or not user.is_active:
                        raise HTTPException(status_code=403, detail="حساب کاربری شما مسدود شده است.")
                    return user
            except HTTPException:
                raise
            except Exception:
                pass
    return None


@router.get("/lucky-wheel")
async def webapp_get_lucky_wheel(
    authorization: Optional[str] = Header(None),
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    tg_id: Optional[int] = Query(None),
    user_id: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Get lucky wheel status, countdown timer, and prize segments for current user."""
    user = await _resolve_user_helper(tg_id, user_id, db, authorization, x_telegram_init_data)
    if not user:
        cfg = await LuckyWheelService.get_config(db)
        return {
            "success": True,
            "is_enabled": cfg.get("is_enabled", True),
            "can_spin": False,
            "remaining_seconds": 0,
            "message": "جهت چرخاندن گردونه لطفاً وارد حساب تلگرام خود شوید.",
            "prizes": cfg.get("prizes", []),
        }

    status_data = await LuckyWheelService.get_user_status(user.id, db)
    return {
        "success": True,
        **status_data,
    }


@router.post("/lucky-wheel/spin")
async def webapp_spin_lucky_wheel(
    req: SpinWheelRequest,
    authorization: Optional[str] = Header(None),
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Execute wheel spin, calculate prize, deliver reward, and update user balance."""
    user = await _resolve_user_helper(req.telegram_id, req.user_id, db, authorization, x_telegram_init_data)
    if not user:
        raise HTTPException(status_code=401, detail="کاربر احراز هویت نشد. لطفاً از طریق ربات تلگرام وارد شوید.")

    res = await LuckyWheelService.spin(user=user, db=db)
    return res


# =========================================================================
# TELEGRAM GIFT CARD WEBAPP ENDPOINTS
# =========================================================================

class CreateGiftCardWebRequest(BaseModel):
    product_id: str = Field(..., description="Package UUID to gift")
    sender_name: Optional[str] = Field("یک دوست عزیز", description="Name of the gift sender")
    gift_note: Optional[str] = Field("یک هدیه ویژه اینترنت پرسرعت 🎁", description="Personalized greeting note")
    telegram_id: Optional[int] = None
    user_id: Optional[str] = None


class RedeemGiftWebRequest(BaseModel):
    code: str = Field(..., description="Voucher or Gift Card code")
    telegram_id: Optional[int] = None
    user_id: Optional[str] = None


@router.post("/gift-card/create", dependencies=[Depends(_closed_for_maintenance)])
async def webapp_create_gift_card(
    req: CreateGiftCardWebRequest,
    authorization: Optional[str] = Header(None),
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Buy a Telegram gift subscription card using wallet balance."""
    user = await _resolve_user_helper(req.telegram_id, req.user_id, db, authorization, x_telegram_init_data)
    if not user:
        raise HTTPException(status_code=401, detail="کاربر احراز هویت نشد.")

    try:
        p_uuid = uuid.UUID(req.product_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="شناسه پکیج نامعتبر است.")

    try:
        res = await GiftCardService.create_gift_card(
            user=user,
            product_id=p_uuid,
            sender_name=req.sender_name or "یک دوست عزیز",
            gift_note=req.gift_note or "هدیه اینترنت پرسرعت",
            db=db,
        )
        return res
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as exc:
        logger.error(f"Error creating gift card in webapp: {exc}", exc_info=True)
        raise HTTPException(status_code=500, detail="خطا در ساخت کارت هدیه تلگرامی.")


@router.get("/gift-card/{code}")
async def webapp_get_gift_card_info(
    code: str,
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """View gift card greeting and unboxing status."""
    info = await GiftCardService.get_gift_info(code=code, db=db)
    return info


@router.post("/gift-card/redeem")
async def webapp_redeem_gift_card(
    req: RedeemGiftWebRequest,
    authorization: Optional[str] = Header(None),
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Redeem a gift card or voucher code directly within Mini App."""
    user = await _resolve_user_helper(req.telegram_id, req.user_id, db, authorization, x_telegram_init_data)
    if not user:
        raise HTTPException(status_code=401, detail="جهت فعال‌سازی باید وارد حساب شوید.")

    voucher_service = VoucherService(db)
    res = await voucher_service.redeem_voucher(raw_code=req.code, user=user)
    return res


@router.get("/flash-sale")
async def webapp_get_flash_sale() -> Dict[str, Any]:
    """Get active flash sale countdown and details."""
    return FlashSaleService.get_flash_sale_info()


@router.post("/emergency-grace")
async def webapp_activate_emergency_grace(
    req: EmergencyGraceRequest,
    authorization: Optional[str] = Header(None),
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Activate 24-hour, 1 GB emergency grace period for an expired or depleted subscription."""
    try:
        sub_uuid = uuid.UUID(req.subscription_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="شناسه اشتراک نامعتبر است.")

    sub = await db.get(Subscription, sub_uuid)
    if not sub:
        raise HTTPException(status_code=404, detail="اشتراک مورد نظر یافت نشد.")

    # Validate user ownership
    user = await db.get(User, sub.user_id)
    if not user:
        raise HTTPException(status_code=404, detail="کاربر مالک اشتراک یافت نشد.")

    auth_user = await resolve_webapp_caller(authorization, x_telegram_init_data, req.telegram_id, db)
    if not auth_user:
        raise HTTPException(status_code=401, detail="احراز هویت تلگرام الزامی است.")
    if auth_user.is_banned or not auth_user.is_active:
        raise HTTPException(status_code=403, detail="حساب کاربری شما مسدود شده است.")
    if auth_user.id != user.id and auth_user.telegram_id != user.telegram_id:
        raise HTTPException(status_code=403, detail="شما دسترسی به این اشتراک ندارید.")

    result = await EmergencyGraceService.activate_emergency_grace(
        subscription_id=sub.id,
        user_id=user.id,
        session=db,
    )
    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("message", "امکان فعال‌سازی اتصال اضطراری وجود ندارد."))

    return result


class ToggleAutoRenewRequest(BaseModel):
    subscription_id: str = Field(..., description="UUID of the subscription")
    telegram_id: Optional[int] = Field(None, description="Telegram ID of the customer")
    user_id: Optional[str] = Field(None, description="User UUID")


@router.post("/auto-renew/toggle")
async def webapp_toggle_auto_renew(
    req: ToggleAutoRenewRequest,
    authorization: Optional[str] = Header(None),
    x_telegram_init_data: Optional[str] = Header(None, alias="X-Telegram-Init-Data"),
    db: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    """Toggle auto-renew flag on user's subscription."""
    from app.services.auto_renew_service import AutoRenewService
    try:
        sub_uuid = uuid.UUID(req.subscription_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="شناسه اشتراک نامعتبر است.")

    sub = await db.get(Subscription, sub_uuid)
    if not sub:
        raise HTTPException(status_code=404, detail="اشتراک مورد نظر یافت نشد.")

    auth_user = await resolve_webapp_caller(authorization, x_telegram_init_data, req.telegram_id, db)
    if not auth_user:
        raise HTTPException(status_code=401, detail="احراز هویت تلگرام الزامی است.")
    if auth_user.is_banned or not auth_user.is_active:
        raise HTTPException(status_code=403, detail="حساب کاربری شما مسدود شده است.")
    if auth_user.id != sub.user_id:
        raise HTTPException(status_code=403, detail="شما دسترسی به این اشتراک ندارید.")

    result = await AutoRenewService.toggle_auto_renew(
        subscription_id=sub.id,
        user_id=auth_user.id,
        session=db,
    )
    return result


