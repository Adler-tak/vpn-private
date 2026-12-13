"""Order processing and payment settlement workflow."""
from datetime import datetime, timezone
import logging
import uuid
import secrets
from typing import Optional, Tuple
from sqlalchemy import select, update, and_, exists
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from app.database.models.order import Order
from app.database.models.product import Product
from app.database.models.user import User
from app.database.models.payment import (
    Payment,
    PaymentReceipt,
    PaymentGateway,
    get_active_gateway_for_provider,
    get_active_gateways,
)
from app.database.models.reseller import Coupon, Referral
from app.services.reseller_service import ResellerService
from app.database.models.subscription import Subscription
from app.database.models.audit import AuditLog
from app.modules.accounting.service import AccountingService
from app.modules.subscriptions.service import SubscriptionService
from app.modules.wallets.service import WalletService
from app.integrations.payments.card_to_card import CardToCardGateway
from app.integrations.payments.zarinpal import ZarinpalGateway
from app.integrations.payments.sep import SEPGateway
from app.integrations.payments.idpay import IDPayGateway
from app.integrations.payments.base import PaymentInitResult
from app.core.constants import OrderStatus, PaymentMethod, PaymentStatus, UserRole
from app.core.config import settings
from app.core.exceptions import VPNPrivateError, OrderStateError

logger = logging.getLogger(__name__)


class OrderService:
    """Manages order creation, discount calculation, payment dispatch, and provisioning."""

    def __init__(self, session: AsyncSession):
        self.session = session
        self.accounting = AccountingService(session)
        self.subscription_service = SubscriptionService(session)
        self.wallet_service = WalletService(session)
        self.c2c_gateway = CardToCardGateway()
        self.zarinpal_gateway = ZarinpalGateway()

    async def create_order(
        self,
        user_id: uuid.UUID,
        product_id: uuid.UUID,
        server_id: Optional[uuid.UUID] = None,
        coupon_code: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> Order:
        """Create order and apply discounts."""
        if idempotency_key:
            existing = (
                await self.session.execute(
                    select(Order).where(Order.idempotency_key == idempotency_key)
                )
            ).scalar_one_or_none()
            if existing:
                return existing

        product = await self.session.get(Product, product_id)
        if not product or not product.is_active:
            raise VPNPrivateError("محصول انتخاب شده فعال یا معتبر نیست.")

        from app.services.flash_sale_service import FlashSaleService
        discounted_toman = FlashSaleService.calculate_discounted_price(product.price_toman)
        price_irr = discounted_toman * 10
        coupon = None
        if coupon_code:
            now_utc = datetime.now(timezone.utc)
            coupon_res = await self.session.execute(
                select(Coupon)
                .where(
                    and_(
                        Coupon.code == coupon_code.strip().upper(),
                        Coupon.is_active.is_(True),
                        Coupon.current_uses < Coupon.max_uses,
                    )
                )
            )
            candidate = coupon_res.scalar_one_or_none()
            if candidate:
                is_valid = True
                if candidate.valid_until:
                    cand_valid = candidate.valid_until
                    if cand_valid.tzinfo is None:
                        cand_valid = cand_valid.replace(tzinfo=timezone.utc)
                    if cand_valid < now_utc:
                        is_valid = False

                # Prevent same user from reusing the same coupon across multiple paid orders
                if is_valid:
                    used_order = (
                        await self.session.execute(
                            select(Order.id).where(
                                Order.user_id == user_id,
                                Order.coupon_id == candidate.id,
                                Order.status.in_([
                                    OrderStatus.PAID,
                                    OrderStatus.ACTIVE,
                                    OrderStatus.COMPLETED,
                                    "PAID",
                                    "ACTIVE",
                                    "COMPLETED",
                                ]),
                            )
                        )
                    ).scalar_one_or_none()
                    if used_order:
                        is_valid = False

                if is_valid:
                    coupon = candidate
                    if coupon.discount_percent > 0:
                        discount = (price_irr * coupon.discount_percent) // 100
                        price_irr = max(0, price_irr - discount)
                    elif coupon.discount_amount_irr > 0:
                        price_irr = max(0, price_irr - coupon.discount_amount_irr)
                    # Note: coupon.current_uses is deferred until payment completion

        user = await self.session.get(User, user_id)
        if user and user.role == UserRole.RESELLER and not coupon:
            reseller_pct = await ResellerService.get_reseller_discount_percent(user.id, self.session)
            reseller_discount = (price_irr * reseller_pct) // 100
            price_irr = max(0, price_irr - reseller_discount)

        order = Order(
            id=uuid.uuid4(),
            user_id=user_id,
            product_id=product_id,
            server_id=server_id,
            total_price_irr=price_irr,
            status=OrderStatus.CREATED,
            coupon_id=coupon.id if coupon else None,
            idempotency_key=idempotency_key,
        )
        self.session.add(order)
        
        try:
            user = await self.session.get(User, user_id)
            actor_tg_id = user.telegram_id if user else None
            audit = AuditLog(
                actor_id=actor_tg_id,
                actor_role="CUSTOMER",
                action="ORDER_CREATED",
                target_type="Order",
                target_id=str(order.id),
                details=f"ثبت سفارش جدید برای محصول «{product.name}» (مبلغ: {order.total_price_irr // 10:,} تومان)",
            )
            self.session.add(audit)
        except Exception as e_audit_order:
            logger.warning(f"Failed to record audit for order {order.id}: {e_audit_order}")

        await self.session.flush()
        return order

    async def _claim_coupon_atomically(self, order: Order) -> None:
        """Re-validate and atomically increment coupon usage upon payment settlement."""
        if not order.coupon_id:
            return

        # Lock User row first to serialize concurrent coupon redemptions by the same user
        await self.session.execute(
            select(User.id).where(User.id == order.user_id).with_for_update()
        )

        coupon = (
            await self.session.execute(
                select(Coupon).where(Coupon.id == order.coupon_id).with_for_update()
            )
        ).scalar_one_or_none()
        if not coupon or not coupon.is_active:
            raise VPNPrivateError("کد تخفیف اعمال‌شده روی این سفارش دیگر معتبر یا فعال نیست.")
        if coupon.valid_until:
            cand_valid = coupon.valid_until
            if cand_valid.tzinfo is None:
                cand_valid = cand_valid.replace(tzinfo=timezone.utc)
            if cand_valid < datetime.now(timezone.utc):
                raise VPNPrivateError("مهلت استفاده از کد تخفیف به پایان رسیده است.")

        used_order = (
            await self.session.execute(
                select(Order.id).where(
                    Order.user_id == order.user_id,
                    Order.coupon_id == order.coupon_id,
                    Order.id != order.id,
                    Order.status.in_([
                        OrderStatus.PAID,
                        OrderStatus.ACTIVE,
                        OrderStatus.COMPLETED,
                        "PAID",
                        "ACTIVE",
                        "COMPLETED",
                    ]),
                )
            )
        ).scalar_one_or_none()
        if used_order:
            raise VPNPrivateError("شما قبلاً از این کد تخفیف در سفارش دیگری استفاده کرده‌اید.")

        c_res = await self.session.execute(
            update(Coupon)
            .where(
                Coupon.id == order.coupon_id,
                Coupon.is_active.is_(True),
                Coupon.current_uses < Coupon.max_uses,
            )
            .values(current_uses=Coupon.current_uses + 1)
        )
        if (c_res.rowcount or 0) != 1:
            raise VPNPrivateError("سقف مجاز استفاده از این کد تخفیف تکمیل شده است.")

    async def initiate_payment(
        self,
        order_id: uuid.UUID,
        method: str,
        callback_url: Optional[str] = None,
        user_id: Optional[uuid.UUID] = None,
    ) -> Tuple[Payment, PaymentInitResult]:
        """Generate payment record and dispatch to payment gateway."""
        order = await self.session.get(Order, order_id)
        if not order:
            raise VPNPrivateError("سفارش یافت نشد.")
        if user_id is not None and order.user_id != user_id:
            raise VPNPrivateError("دسترسی به این سفارش غیرمجاز است.")
        if order.status not in (OrderStatus.CREATED, OrderStatus.PAYMENT_PENDING):
            raise OrderStateError("این سفارش در وضعیت قابل پرداخت نیست.")

        payment_id = uuid.uuid4()
        payment = Payment(
            id=payment_id,
            order_id=order.id,
            user_id=order.user_id,
            amount_irr=order.total_price_irr,
            provider=method,
            status=PaymentStatus.PENDING,
        )
        self.session.add(payment)
        await self.session.flush()

        order.status = OrderStatus.PAYMENT_PENDING
        await self.session.flush()

        if method == PaymentMethod.CARD_TO_CARD:
            from app.integrations.payments.bank_sms import is_auto_c2c_enabled
            if is_auto_c2c_enabled() and payment.amount_irr >= 100_000:
                from app.integrations.payments.rikhtam import pick_unique_amount_irr
                payment.amount_irr = await pick_unique_amount_irr(self.session, payment.amount_irr)
                await self.session.flush()
            init_res = await self.c2c_gateway.request_payment(
                payment_id=str(payment.id),
                amount_irr=payment.amount_irr,
                callback_url="",
                description=f"سفارش شماره {order.id}",
            )
            payment.tracking_code = init_res.tracking_code

        elif method == PaymentMethod.ZARINPAL:
            gw = await get_active_gateway_for_provider(self.session, "zarinpal")
            if gw:
                payment.gateway_id = gw.id
                cfg = gw.config_dict
                z_gw = ZarinpalGateway(
                    merchant_id=cfg.get("merchant_id"),
                    sandbox=cfg.get("sandbox", False),
                )
            else:
                z_gw = self.zarinpal_gateway

            init_res = await z_gw.request_payment(
                payment_id=str(payment.id),
                amount_irr=payment.amount_irr,
                callback_url=callback_url,
                description=f"خرید اشتراک VPN Private - سفارش {order.id}",
            )
            payment.tracking_code = init_res.authority

        elif method == PaymentMethod.SEP:
            gw = await get_active_gateway_for_provider(self.session, "sep")
            tracking_code = f"SEP-{secrets.token_hex(4).upper()}"
            payment.tracking_code = tracking_code

            if gw:
                payment.gateway_id = gw.id
                cfg = gw.config_dict
                sep_gw = SEPGateway(
                    terminal_id=cfg.get("terminal_id"),
                    merchant_id=cfg.get("merchant_id"),
                )
            else:
                sep_gw = SEPGateway()

            user = await self.session.get(User, order.user_id)
            user_phone = getattr(user, "phone", "") if user else ""

            init_res = await sep_gw.request_payment(
                payment_id=str(payment.id),
                amount_irr=payment.amount_irr,
                callback_url=callback_url,
                description=f"خرید اشتراک VPN Private - سفارش {order.id}",
                metadata={"tracking_code": tracking_code, "phone": user_phone},
            )
            if init_res.authority:
                payment.admin_notes = f"TOKEN:{init_res.authority}"
                payment.reference_id = init_res.authority

        elif method == PaymentMethod.IDPAY:
            gw = await get_active_gateway_for_provider(self.session, "idpay")
            tracking_code = f"IDP-{secrets.token_hex(4).upper()}"
            payment.tracking_code = tracking_code

            if gw:
                payment.gateway_id = gw.id
                cfg = gw.config_dict
                idp_gw = IDPayGateway(
                    api_key=cfg.get("api_key"),
                    sandbox=cfg.get("sandbox", False),
                )
            else:
                idp_gw = IDPayGateway()

            user = await self.session.get(User, order.user_id)
            user_name = user.first_name if user else "کاربر"
            user_phone = getattr(user, "phone", "") if user else ""

            init_res = await idp_gw.request_payment(
                payment_id=str(payment.id),
                amount_irr=payment.amount_irr,
                callback_url=callback_url,
                description=f"خرید اشتراک VPN Private - سفارش {order.id}",
                metadata={"tracking_code": tracking_code, "name": user_name, "phone": user_phone},
            )
            if init_res.authority:
                payment.reference_id = init_res.authority

        elif method == PaymentMethod.CRYPTO:
            from app.core.config import settings
            amount_toman = payment.amount_toman
            rate = getattr(settings, "USDT_TOMAN_RATE", 70000)
            usdt_amount = round(amount_toman / rate, 2)
            if usdt_amount < 1.0:
                usdt_amount = 1.0
            tracking_code = f"CRYPTO-{payment.id.hex[:6].upper()}"
            payment.tracking_code = tracking_code

            # Check if active crypto gateway configured in database
            crypto_gw = await get_active_gateway_for_provider(self.session, "crypto")
            if crypto_gw:
                payment.gateway_id = crypto_gw.id
                cfg = crypto_gw.config_dict
                net_name = cfg.get("network", "TRC-20")
                net_wallet = cfg.get("wallet_address", settings.CRYPTO_WALLET_TRC20)
                if cfg.get("rate"):
                    try:
                        rate = int(cfg.get("rate"))
                        usdt_amount = round(amount_toman / rate, 2)
                    except Exception:
                        pass
                net_warn = f"⚠️ <b>توجه مهم:</b> لطفاً انتقال را بر روی شبکه <b>{net_name}</b> انجام دهید."
            else:
                if getattr(settings, "CRYPTO_BEP20_ENABLED", False) and not getattr(settings, "CRYPTO_TRC20_ENABLED", True):
                    net_name = "BEP-20"
                    net_wallet = settings.CRYPTO_WALLET_BEP20
                    net_warn = "⚠️ <b>توجه مهم:</b> لطفاً انتقال را دقیقاً بر روی شبکه <b>BEP-20 (BSC / Binance Smart Chain)</b> انجام دهید."
                else:
                    net_name = "TRC-20"
                    net_wallet = settings.CRYPTO_WALLET_TRC20
                    net_warn = "⚠️ <b>توجه مهم:</b> لطفاً انتقال را دقیقاً بر روی شبکه <b>TRC-20 (Tron)</b> انجام دهید."

            init_res = PaymentInitResult(
                payment_id=str(payment.id),
                tracking_code=tracking_code,
                authority=tracking_code,
                instructions=(
                    f"🪙 <b>اطلاعات پرداخت با ارز دیجیتال (تتر USDT - شبکه {net_name}):</b>\n\n"
                    f"💰 مبلغ دلاری: <b>{usdt_amount} USDT</b>\n"
                    f"💵 معادل تومانی: <b>{amount_toman:,} تومان</b> (نرخ هر تتر: {rate:,} تومان)\n\n"
                    f"📍 <b>آدرس کیف پول تتر ({net_name}):</b>\n<code>{net_wallet}</code>\n\n"
                    f"{net_warn}\n\n"
                    f"📸 پس از پرداخت، لطفاً <b>تصویر رسید یا کد هش (TXID)</b> تراکنش را در همین بخش ارسال نمایید:"
                ),
            )

        elif method in (
            PaymentMethod.ZIBAL,
            PaymentMethod.AQAYEPARDAKHT,
            PaymentMethod.VANDAR,
            PaymentMethod.PAYPING,
            PaymentMethod.NOWPAYMENTS,
        ):
            from app.integrations.payments.iran_gateways import (
                ZibalGateway,
                AqayePardakhtGateway,
                VandarGateway,
                PayPingGateway,
                NOWPaymentsGateway,
                is_amount_within_limits,
            )
            prov_key = method.lower()
            gw = await get_active_gateway_for_provider(self.session, prov_key)
            if not gw:
                raise VPNPrivateError(f"درگاه {prov_key} در حال حاضر فعال نیست.")
            cfg = gw.config_dict
            if not is_amount_within_limits(
                payment.amount_irr // 10,
                int(cfg.get("min_amount_toman") or 0),
                int(cfg.get("max_amount_toman") or 0),
            ):
                raise VPNPrivateError("مبلغ سفارش خارج از حداقل/حداکثر مجاز این درگاه است.")
            payment.gateway_id = gw.id
            if method == PaymentMethod.ZIBAL:
                gw_client = ZibalGateway(merchant=cfg.get("merchant"))
            elif method == PaymentMethod.AQAYEPARDAKHT:
                gw_client = AqayePardakhtGateway(pin=cfg.get("pin"))
            elif method == PaymentMethod.VANDAR:
                gw_client = VandarGateway(api_key=cfg.get("api_key"))
            elif method == PaymentMethod.PAYPING:
                gw_client = PayPingGateway(token=cfg.get("token"))
            else:
                gw_client = NOWPaymentsGateway(
                    api_key=cfg.get("api_key"),
                    ipn_secret=cfg.get("ipn_secret"),
                    usd_rate_toman=int(cfg.get("usd_rate") or getattr(settings, "USDT_TOMAN_RATE", 70000)),
                )
            init_res = await gw_client.request_payment(
                payment_id=str(payment.id),
                amount_irr=payment.amount_irr,
                callback_url=callback_url or "",
                description=f"خرید اشتراک - سفارش {order.id}",
            )
            payment.tracking_code = init_res.tracking_code or f"{prov_key.upper()}-{secrets.token_hex(4).upper()}"

        elif method == PaymentMethod.PERFECT_MONEY:
            from app.integrations.payments.perfect_money import PerfectMoneyGateway
            pm_gw = await get_active_gateway_for_provider(self.session, "perfect_money")
            if pm_gw:
                payment.gateway_id = pm_gw.id
                cfg = pm_gw.config_dict
                gateway = PerfectMoneyGateway(
                    account_id=cfg.get("account_id"),
                    passphrase=cfg.get("passphrase"),
                    usd_rate=int(cfg.get("usd_rate", 70000)),
                )
            else:
                gateway = PerfectMoneyGateway()

            init_res = await gateway.request_payment(
                payment_id=str(payment.id),
                amount_irr=payment.amount_irr,
                callback_url=callback_url,
                description=f"خرید اشتراک VPN Private - سفارش {order.id}",
            )
            payment.tracking_code = init_res.tracking_code

        elif method == PaymentMethod.STRIPE:
            from app.integrations.payments.stripe_gw import StripeGateway
            stripe_gw = await get_active_gateway_for_provider(self.session, "stripe")
            tracking_code = f"STRP-{secrets.token_hex(4).upper()}"
            payment.tracking_code = tracking_code

            if stripe_gw:
                payment.gateway_id = stripe_gw.id
                cfg = stripe_gw.config_dict
                gateway = StripeGateway(
                    secret_key=cfg.get("secret_key"),
                    publishable_key=cfg.get("publishable_key"),
                    currency=cfg.get("currency", "USD"),
                    exchange_rate_toman=int(cfg.get("exchange_rate", 70000) or 70000),
                )
            else:
                gateway = StripeGateway()

            init_res = await gateway.request_payment(
                payment_id=str(payment.id),
                amount_irr=payment.amount_irr,
                callback_url=callback_url,
                description=f"VPN Private Subscription - Order {str(order.id)[:8]}",
                metadata={"tracking_code": tracking_code},
            )
            if init_res.authority:
                payment.reference_id = init_res.authority

        elif method == PaymentMethod.WALLET or order.total_price_irr <= 0:
            # Atomically re-validate and claim coupon BEFORE deducting wallet / provisioning
            await self._claim_coupon_atomically(order)

            # Immediate deduction from internal wallet (skip if 0 cost due to 100% coupon)
            if order.total_price_irr > 0:
                await self.wallet_service.debit(
                    user_id=order.user_id,
                    amount_irr=order.total_price_irr,
                    order_id=str(order.id),
                )
            payment.status = PaymentStatus.PAID
            payment.paid_at = datetime.now(timezone.utc)
            payment.tracking_code = f"WAL-{payment.id.hex[:8].upper()}"

            await self.session.flush()

            # Provision VPN immediately
            sub = await self.subscription_service.provision_subscription_for_order(order.id)
            await self._process_referral_reward(order)

            init_res = PaymentInitResult(
                payment_id=str(payment.id),
                tracking_code=payment.tracking_code,
                status="PAID",
                instructions="پرداخت سفارش با موفقیت انجام شد.",
            )
            return payment, init_res
        else:
            raise VPNPrivateError(f"روش پرداخت ناشناخته: {method}")

        await self.session.flush()
        return payment, init_res

    async def approve_and_provision_order(
        self,
        payment_id: uuid.UUID,
        admin_id: Optional[int] = None,
        reference_id: Optional[str] = None,
        admin_notes: Optional[str] = None,
        gateway_verified: bool = False,
        final_reference_id: Optional[str] = None,
    ) -> Optional[Subscription]:
        """Called upon manual Card-to-Card verification or Gateway verification callback."""
        effective_ref_raw = final_reference_id if final_reference_id is not None else reference_id
        effective_ref = str(effective_ref_raw).strip() if effective_ref_raw else None

        # Row-level lock to prevent concurrent double-credit / double-provisioning
        payment_res = await self.session.execute(
            select(Payment).where(Payment.id == payment_id).with_for_update()
        )
        payment = payment_res.scalar_one_or_none()
        if not payment:
            raise VPNPrivateError("پرداخت یافت نشد.")

        if payment.status == PaymentStatus.PAID:
            logger.warning(f"Payment {payment_id} already marked PAID. Checking subscription status.")
            payment._already_approved = True
            notes = (payment.admin_notes or "").strip()
            if notes.startswith("RENEWAL:"):
                parts = notes.split("|", 1)[0].strip().split(":")
                if len(parts) >= 3:
                    try:
                        sub_uuid = uuid.UUID(parts[1].strip())
                        existing_renew_sub = await self.session.get(Subscription, sub_uuid)
                        if existing_renew_sub is not None:
                            existing_renew_sub._already_approved = True
                        return existing_renew_sub
                    except Exception:
                        pass
            if payment.order_id:
                sub_res = await self.session.execute(
                    select(Subscription).where(Subscription.order_id == payment.order_id)
                )
                existing_sub = sub_res.scalar_one_or_none()
                if existing_sub:
                    existing_sub._already_approved = True
                    return existing_sub
                logger.info(f"Payment {payment_id} is PAID but subscription missing. Retrying provisioning now...")
                payment._already_approved = False
                subscription = await self.subscription_service.provision_subscription_for_order(payment.order_id)
                await self.session.flush()
                return subscription
            return None

        allowed_claim_statuses = (
            (PaymentStatus.PENDING, PaymentStatus.REJECTED)
            if gateway_verified
            else (PaymentStatus.PENDING,)
        )
        if payment.status not in allowed_claim_statuses:
            raise VPNPrivateError(
                f"امکان تایید این پرداخت وجود ندارد (وضعیت فعلی: {payment.status})."
            )

        _MANUAL_REF_SENTINELS = frozenset({
            "APPROVED_BY_ADMIN",
            "APPROVED_VIA_WEB_ADMIN",
            "APPROVED_BY_WEB_ADMIN",
            "MANUAL_APPROVED",
        })
        is_unique_ref = bool(effective_ref and effective_ref.strip().upper() not in _MANUAL_REF_SENTINELS)
        # Re-check inside locked transaction that no OTHER PAID payment already claimed effective_ref
        if is_unique_ref:
            other_paid = (
                await self.session.execute(
                    select(Payment.id).where(
                        Payment.status == PaymentStatus.PAID,
                        Payment.reference_id == effective_ref,
                        Payment.id != payment.id,
                    ).limit(1)
                )
            ).scalars().first()
            if other_paid is not None:
                raise VPNPrivateError("این شماره مرجع یا پیگیری قبلاً برای تراکنش دیگری ثبت شده است.")

        existing_notes = (payment.admin_notes or "").strip()
        paid_now = datetime.now(timezone.utc)

        claim_conditions = [
            Payment.id == payment.id,
            Payment.status.in_(list(allowed_claim_statuses)),
        ]
        claim_values = {
            "status": PaymentStatus.PAID,
            "paid_at": paid_now,
            "admin_id": admin_id,
        }
        if effective_ref:
            if is_unique_ref:
                OtherPayment = Payment.__table__.alias("other_paid_payments")
                claim_conditions.append(
                    ~exists(
                        select(OtherPayment.c.id).where(
                            and_(
                                OtherPayment.c.status == PaymentStatus.PAID,
                                OtherPayment.c.reference_id == effective_ref,
                                OtherPayment.c.id != payment.id,
                            )
                        )
                    )
                )
            claim_values["reference_id"] = effective_ref

        # Atomic conditional claim: prevents concurrent double-approval and reference replay on SQLite & PostgreSQL
        try:
            async with self.session.begin_nested():
                claim_res = await self.session.execute(
                    update(Payment)
                    .where(and_(*claim_conditions))
                    .values(**claim_values)
                )
        except IntegrityError as exc:
            raise VPNPrivateError("این شماره مرجع یا پیگیری قبلاً برای تراکنش دیگری ثبت شده است.") from exc

        if (claim_res.rowcount or 0) != 1:
            if is_unique_ref:
                dup_check = (
                    await self.session.execute(
                        select(Payment.id).where(
                            Payment.status == PaymentStatus.PAID,
                            Payment.reference_id == effective_ref,
                            Payment.id != payment.id,
                        ).limit(1)
                    )
                ).scalars().first()
                if dup_check is not None:
                    raise VPNPrivateError("این شماره مرجع یا پیگیری قبلاً برای تراکنش دیگری ثبت شده است.")
            raise VPNPrivateError("این پرداخت قبلاً پردازش شده یا دیگر در وضعیت انتظار نیست.")
        await self.session.flush()
        await self.session.refresh(payment)

        if payment.provider == PaymentMethod.CARD_TO_CARD:
            from app.database.models.payment import record_bank_card_usage
            await record_bank_card_usage(self.session, None, payment.amount_irr // 10)

        # Case 0: Subscription Renewal (e.g. Card-to-Card renewal with admin_notes="RENEWAL:<sub_id>:<product_id>")
        notes = existing_notes or (admin_notes or "").strip()
        if notes.startswith("RENEWAL:"):
            renewal_head = notes.split("|", 1)[0].strip()
            parts = renewal_head.split(":")
            if len(parts) >= 3:
                sub_id = uuid.UUID(parts[1].strip())
                product_id = uuid.UUID(parts[2].strip())
                renewed_sub = await self.subscription_service.renew_subscription(sub_id, product_id)

                # Preserve RENEWAL:<sub_id>:<product_id> prefix in admin_notes
                if admin_notes:
                    if existing_notes.startswith("RENEWAL:") and not admin_notes.strip().startswith("RENEWAL:"):
                        payment.admin_notes = f"{existing_notes} | {admin_notes.strip()}"
                    else:
                        payment.admin_notes = admin_notes
                if effective_ref:
                    payment.reference_id = effective_ref

                await self.accounting.record_order_direct_gateway(
                    user_id=str(payment.user_id),
                    order_id=f"REN-{sub_id.hex[:8]}",
                    amount_irr=payment.amount_irr,
                    payment_id=str(payment.id),
                )

                await self.session.flush()
                try:
                    user_renew = await self.session.get(User, payment.user_id)
                    audit_renew = AuditLog(
                        actor_id=user_renew.telegram_id if user_renew else None,
                        actor_role="CUSTOMER",
                        action="SUBSCRIPTION_RENEWED",
                        target_type="Subscription",
                        target_id=str(sub_id),
                        details=f"تمدید موفق اشتراک با پرداخت {payment.amount_irr // 10:,} تومان",
                    )
                    self.session.add(audit_renew)
                except Exception as e_ar:
                    logger.warning(f"Failed to record audit for renewal: {e_ar}")

                logger.info(f"Renewal payment {payment.id} approved for subscription {sub_id} with product {product_id}")
                return renewed_sub

        # Case 1: Direct Wallet Top-up (no Order attached)
        if not payment.order_id:
            if admin_notes:
                payment.admin_notes = admin_notes
            if effective_ref:
                payment.reference_id = effective_ref

            await self.wallet_service.credit(
                user_id=payment.user_id,
                amount_irr=payment.amount_irr,
                payment_id=str(payment.id),
                reason="TOPUP",
            )
            try:
                user_top = await self.session.get(User, payment.user_id)
                audit_topup = AuditLog(
                    actor_id=user_top.telegram_id if user_top else None,
                    actor_role="CUSTOMER",
                    action="WALLET_TOPUP",
                    target_type="Wallet",
                    target_id=str(payment.id),
                    details=f"شارژ کیف پول حساب کاربری به مبلغ {payment.amount_irr // 10:,} تومان",
                )
                self.session.add(audit_topup)
            except Exception as e_wt:
                logger.warning(f"Failed to record audit for wallet topup: {e_wt}")

            await self.session.flush()
            logger.info(f"Direct wallet top-up payment {payment.id} approved for user {payment.user_id}")
            return None

        # Case 2: VPN Subscription Order
        order = await self.session.get(Order, payment.order_id)
        if not order:
            raise VPNPrivateError("سفارش مرتبط با این پرداخت وجود ندارد.")

        # Re-validate and atomically claim coupon usage before provisioning
        await self._claim_coupon_atomically(order)

        # Provision VPN Client (if it raises, caller rolls back atomic payment claim)
        subscription = await self.subscription_service.provision_subscription_for_order(order.id)

        if admin_notes:
            payment.admin_notes = admin_notes
        if effective_ref:
            payment.reference_id = effective_ref

        # Financial Ledger entry
        await self.accounting.record_order_direct_gateway(
            user_id=str(order.user_id),
            order_id=str(order.id),
            amount_irr=payment.amount_irr,
            payment_id=str(payment.id),
        )

        # Check and grant referral commission
        await self._process_referral_reward(order)

        try:
            user_ord = await self.session.get(User, order.user_id)
            prod_name = "اشتراک"
            if order and order.product_id:
                p_obj = await self.session.get(Product, order.product_id)
                if p_obj:
                    prod_name = p_obj.name
            audit_ord = AuditLog(
                actor_id=user_ord.telegram_id if user_ord else None,
                actor_role="CUSTOMER",
                action="ORDER_APPROVED",
                target_type="Subscription",
                target_id=str(subscription.id),
                details=f"خرید و فعال‌سازی موفق اشتراک «{prod_name}» به مبلغ {payment.amount_irr // 10:,} تومان",
            )
            self.session.add(audit_ord)
        except Exception as e_oa:
            logger.warning(f"Failed to record audit for order approval: {e_oa}")

        await self.session.flush()
        logger.info(f"Order {order.id} approved, paid, and provisioned with sub {subscription.id}")
        return subscription

    async def _process_referral_reward(self, order: Order):
        """Award referral commission if user was invited by another customer."""
        user = await self.session.get(User, order.user_id)
        if not user or not user.referred_by_id:
            return

        referrer = await self.session.get(User, user.referred_by_id)
        if not referrer:
            return

        commission_percent = settings.REFERRAL_COMMISSION_PERCENT
        commission_irr = (order.total_price_irr * commission_percent) // 100
        if commission_irr <= 0:
            return

        # Credit referrer wallet
        ref_payment_id = f"REF-{order.id.hex[:8]}"
        await self.wallet_service.credit(
            user_id=referrer.id,
            amount_irr=commission_irr,
            payment_id=ref_payment_id,
            reason="AFFILIATE_COMMISSION",
        )

        # Record referral tracking entity
        referral_record = (
            await self.session.execute(
                select(Referral).where(
                    and_(
                        Referral.referrer_user_id == referrer.id,
                        Referral.referred_user_id == user.id,
                    )
                )
            )
        ).scalar_one_or_none()

        if referral_record:
            referral_record.status = "QUALIFIED"
            referral_record.total_commission_irr += commission_irr
        else:
            referral_record = Referral(
                referrer_user_id=referrer.id,
                referred_user_id=user.id,
                status="QUALIFIED",
                total_commission_irr=commission_irr,
            )
            self.session.add(referral_record)

        logger.info(
            f"Referral reward granted: {commission_irr:,} IRR credited to referrer {referrer.telegram_id}"
        )
