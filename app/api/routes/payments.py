"""Payment webhook and callback routes for Zarinpal, SEP (Saman), and IDPay."""
from decimal import Decimal, InvalidOperation
import html
import json
import logging
import uuid
from typing import Optional
from fastapi import APIRouter, Depends, Query, Request, Form
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import select, or_
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.config import settings
from app.database.session import get_db
from app.database.models.payment import Payment, PaymentGateway
from app.database.models.user import User
from app.modules.orders.service import OrderService
from app.modules.subscriptions.service import SubscriptionService
from app.integrations.payments.zarinpal import ZarinpalGateway
from app.integrations.payments.sep import SEPGateway
from app.integrations.payments.idpay import IDPayGateway
from app.integrations.payments.perfect_money import PerfectMoneyGateway
from app.core.constants import PaymentStatus, PaymentMethod
from app.bot.main import create_bot

logger = logging.getLogger(__name__)
router = APIRouter()


def _esc(val: object) -> str:
    """Safely escape any dynamic value for HTML interpolation."""
    return html.escape(str(val if val is not None else ""), quote=True)


async def _is_reference_used(db: AsyncSession, reference_id: str, exclude_payment_id: uuid.UUID) -> bool:
    """Return True if another PAID payment has already claimed this gateway reference ID."""
    ref = str(reference_id or "").strip()
    if not ref:
        return False
    res = await db.execute(
        select(Payment.id).where(
            Payment.status == PaymentStatus.PAID,
            Payment.reference_id == ref,
            Payment.id != exclude_payment_id,
        )
    )
    return res.scalar_one_or_none() is not None


def _get_bot_return_link() -> str:
    try:
        from app.services.settings_service import get_effective_bot_username_sync
        u = (get_effective_bot_username_sync() or "").strip().lstrip("@")
        if u:
            return f"https://t.me/{u}"
    except Exception:
        pass
    return "https://t.me/"


async def _handle_payment_success_notification(db: AsyncSession, payment: Payment, subscription, ref_id: str, provider_name: str):
    """Notify user via Telegram Bot about approved subscription or wallet credit."""
    if getattr(payment, "_already_approved", False) or getattr(subscription, "_already_approved", False):
        return
    bot = None
    try:
        user = await db.get(User, payment.user_id)
        if not user or not user.telegram_id:
            return

        bot = create_bot()
        if subscription:
            sub_service = SubscriptionService(db)
            conn = await sub_service.get_connection_details(subscription.id)
            msg = (
                f"🎉 <b>پرداخت آنلاین شما از طریق درگاه {provider_name} با موفقیت تایید شد!</b>\n\n"
                f"شماره پیگیری بانکی: <code>{ref_id}</code>\n"
                f"🏷 شناسه سرویس: <code>{subscription.client_email}</code>\n"
                f"🌍 لوکیشن: {conn['flag']} <b>{conn['location']}</b>\n\n"
                f"🔗 <b>لینک سابسکرایب هوشمند:</b>\n<code>{conn['subscription_url']}</code>\n\n"
                f"📱 <b>نرم‌افزار پیشنهادی جهت اتصال (Happ Proxy):</b>\n"
                f"🍏 <a href=\"https://apps.apple.com/app/happ-proxy-utility/id6504287215\">دانلود نسخه iOS (آیفون)</a>\n"
                f"🤖 <a href=\"https://play.google.com/store/apps/details?id=com.happproxy\">دانلود نسخه اندروید</a>\n\n"
                f"💡 <i>لینک سابسکرایب بالا را کپی کرده یا درون اپلیکیشن وارد نمایید.</i>"
            )
        else:
            msg = (
                f"🎉 <b>شارژ آنلاین کیف پول شما با موفقیت انجام شد!</b>\n\n"
                f"💰 مبلغ افزوده شده: <b>{payment.amount_toman:,} تومان</b>\n"
                f"🔖 شماره تراکنش بانکی: <code>{ref_id}</code>\n"
                f"🏦 درگاه: <b>{provider_name}</b>\n\n"
                f"اکنون می‌توانید از موجودی کیف پول خود جهت خرید و تمدید اشتراک استفاده فرمایید."
            )
        await bot.send_message(chat_id=user.telegram_id, text=msg, parse_mode="HTML")
    except Exception as e:
        logger.error(f"Failed to send confirmation telegram message: {e}")
    finally:
        if bot is not None:
            try:
                await bot.session.close()
            except Exception:
                pass


# =========================================================================
# 1. ZARINPAL CALLBACK
# =========================================================================
@router.get("/zarinpal/callback", response_class=HTMLResponse)
async def zarinpal_callback(
    Authority: str = Query(...),
    Status: str = Query(...),
    db: AsyncSession = Depends(get_db),
):
    """Handle Zarinpal payment redirection callback."""
    payment_res = await db.execute(
        select(Payment).where(Payment.tracking_code == Authority)
    )
    payment = payment_res.scalar_one_or_none()

    if not payment:
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:red;'>خطا: شناسه پرداخت یافت نشد.</h2>"
            "</body></html>",
            status_code=404,
        )

    if payment.status == PaymentStatus.PAID:
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:green;'>این پرداخت قبلاً با موفقیت تایید و سرویس فعال شده است.</h2>"
            "<p>لطفاً به ربات تلگرام بازگردید.</p>"
            "</body></html>"
        )

    if Status.upper() != "OK":
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:red;'>پرداخت توسط کاربر لغو شد یا ناموفق بود.</h2>"
            f"<p><a href='{_esc(_get_bot_return_link())}'>بازگشت به ربات</a></p>"
            "</body></html>"
        )

    # Resolve gateway config if available
    merchant_id = None
    sandbox = None
    if payment.gateway_id:
        gw = await db.get(PaymentGateway, payment.gateway_id)
        if gw:
            cfg = gw.config_dict
            merchant_id = cfg.get("merchant_id")
            sandbox = cfg.get("sandbox", False)

    gateway = ZarinpalGateway(merchant_id=merchant_id, sandbox=sandbox)
    verify_res = await gateway.verify_payment(
        authority=Authority,
        amount_irr=payment.amount_irr,
    )

    if not verify_res.success:
        payment.status = PaymentStatus.REJECTED
        await db.commit()
        return HTMLResponse(
            f"<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            f"<h2 style='color:red;'>تایید پرداخت زرین‌پال با خطا مواجه شد:</h2>"
            f"<p>{_esc(verify_res.error_message)}</p>"
            f"</body></html>"
        )

    z_ref = verify_res.reference_id or getattr(verify_res, "ref_id", None)
    if await _is_reference_used(db, z_ref, exclude_payment_id=payment.id):
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:red;'>خطا: این شماره تراکنش زرین‌پال قبلاً برای سفارش دیگری ثبت شده است.</h2>"
            "</body></html>",
            status_code=400,
        )

    order_service = OrderService(db)
    subscription = await order_service.approve_and_provision_order(
        payment_id=payment.id,
        reference_id=z_ref,
        final_reference_id=z_ref,
        admin_notes="Zarinpal Online Verification",
        gateway_verified=True,
    )
    await db.commit()

    if not getattr(subscription, "_already_approved", False) and not getattr(payment, "_already_approved", False):
        await _handle_payment_success_notification(
            db, payment, subscription, z_ref, "زرین‌پال"
        )

    return HTMLResponse(
        "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
        "<h2 style='color:green;'>✅ پرداخت با موفقیت انجام شد و سرویس شما فعال گردید!</h2>"
        f"<p>شماره تراکنش: <b>{_esc(z_ref)}</b></p>"
        "<p>اطلاعات کانفیگ به ربات تلگرام شما ارسال شد. لطفاً به تلگرام بازگردید.</p>"
        "</body></html>"
    )


# =========================================================================
# 2. SEP (SAMAN ELECTRONIC PAYMENT - پرداخت سامان) ROUTES
# =========================================================================
@router.get("/sep/pay/{payment_id}", response_class=HTMLResponse)
async def sep_pay_redirect(payment_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    """Auto-submitting HTML form page posting Token to SEP Shaparak."""
    payment = await db.get(Payment, payment_id)
    if not payment or not payment.tracking_code:
        return HTMLResponse("<h2>خطا: اطلاعات پرداخت معتبر نیست.</h2>", status_code=404)
    if payment.status != PaymentStatus.PENDING:
        return HTMLResponse(
            "<h2>خطا: این پرداخت قبلاً پردازش شده یا دیگر در وضعیت انتظار نیست.</h2>",
            status_code=400,
        )

    token = ""
    notes = (payment.admin_notes or "").strip()
    if notes.startswith("TOKEN:"):
        token = notes.split(":", 1)[1]
    elif payment.reference_id:
        token = payment.reference_id

    if not token:
        token = payment.tracking_code

    html_content = f"""<!DOCTYPE html>
<html lang="fa" dir="rtl">
<head>
    <meta charset="UTF-8">
    <title>انتقال به درگاه پرداخت اینترنتی سامان (شاپرک)</title>
    <style>
        body {{ font-family: Tahoma, sans-serif; text-align: center; margin-top: 80px; background: #0f172a; color: #f8fafc; }}
        .card {{ background: #1e293b; max-width: 450px; margin: 0 auto; padding: 30px; border-radius: 16px; box-shadow: 0 10px 25px rgba(0,0,0,0.5); }}
        .spinner {{ width: 48px; height: 48px; border: 4px solid #3b82f6; border-bottom-color: transparent; border-radius: 50%; display: inline-block; animation: rotation 1s linear infinite; margin-bottom: 20px; }}
        @keyframes rotation {{ 0% {{ transform: rotate(0deg); }} 100% {{ transform: rotate(360deg); }} }}
        h3 {{ margin: 10px 0; font-size: 18px; }}
        p {{ color: #94a3b8; font-size: 13px; }}
    </style>
</head>
<body onload="document.getElementById('sepForm').submit();">
    <div class="card">
        <span class="spinner"></span>
        <h3>در حال اتصال امن به درگاه سامان شاپرک...</h3>
        <p>لطفاً چند لحظه شکیبا باشید.</p>
        <form id="sepForm" method="post" action="https://sep.shaparak.ir/OnlinePG/OnlinePG">
            <input type="hidden" name="Token" value="{_esc(token)}">
            <input type="hidden" name="GetMethod" value="true">
            <noscript><button type="submit" style="padding:10px 20px; background:#2563eb; color:white; border:none; border-radius:8px; cursor:pointer;">انتقال به درگاه سامان</button></noscript>
        </form>
    </div>
</body>
</html>"""
    return HTMLResponse(content=html_content)


@router.api_route("/sep/callback", methods=["GET", "POST"], response_class=HTMLResponse)
async def sep_callback(request: Request, db: AsyncSession = Depends(get_db)):
    """Handle SEP Shaparak return callback."""
    params = {}
    if request.method == "POST":
        try:
            form = await request.form()
            params = dict(form)
        except Exception:
            params = {}
    if not params:
        params = dict(request.query_params)

    res_num = str(params.get("ResNum") or "").strip()
    ref_num = str(params.get("RefNum") or "").strip()
    state = str(params.get("State") or "").upper()
    status = str(params.get("Status") or "")

    if not res_num:
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:red;'>خطا: شناسه پرداخت سامان یافت نشد.</h2>"
            "</body></html>",
            status_code=400,
        )

    payment_res = await db.execute(
        select(Payment).where(Payment.tracking_code == res_num)
    )
    payment = payment_res.scalar_one_or_none()

    if not payment:
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            f"<h2 style='color:red;'>پرداخت با شناسه {_esc(res_num)} یافت نشد.</h2>"
            "</body></html>",
            status_code=404,
        )

    if payment.status == PaymentStatus.PAID:
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:green;'>این پرداخت قبلاً با موفقیت تایید و سرویس فعال شده است.</h2>"
            "<p>لطفاً به ربات تلگرام بازگردید.</p>"
            "</body></html>"
        )

    is_customer_ok = state == "OK" or status in ("2", "0")
    if not is_customer_ok or not ref_num:
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:red;'>پرداخت در درگاه سامان لغو شد یا ناموفق بود.</h2>"
            f"<p><a href='{_esc(_get_bot_return_link())}'>بازگشت به ربات</a></p>"
            "</body></html>"
        )

    # Reject replay of an already-used SEP RefNum
    if await _is_reference_used(db, ref_num, exclude_payment_id=payment.id):
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:red;'>خطا: این شماره مرجع (RefNum) قبلاً برای تراکنش دیگری ثبت شده است.</h2>"
            "</body></html>",
            status_code=400,
        )

    # NEVER trust caller-supplied TerminalId; resolve strictly from DB gateway config or server settings
    term_id = ""
    merchant_id = ""
    if payment.gateway_id:
        gw = await db.get(PaymentGateway, payment.gateway_id)
        if gw:
            cfg = gw.config_dict
            term_id = str(cfg.get("terminal_id") or "").strip()
            merchant_id = str(cfg.get("merchant_id") or "").strip()
    if not term_id:
        term_id = str(getattr(settings, "SEP_TERMINAL_ID", "") or "").strip()

    if not term_id:
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:red;'>خطا: پیکربندی ترمینال درگاه سامان در سرور یافت نشد.</h2>"
            "</body></html>",
            status_code=500,
        )

    gateway = SEPGateway(terminal_id=term_id, merchant_id=merchant_id)
    verify_res = await gateway.verify_payment(
        ref_num=ref_num,
        amount_irr=payment.amount_irr,
        terminal_id=term_id,
        expected_res_num=payment.tracking_code,
    )

    if not verify_res.success:
        payment.status = PaymentStatus.REJECTED
        await db.commit()
        return HTMLResponse(
            f"<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            f"<h2 style='color:red;'>تایید پرداخت درگاه سامان با خطا مواجه شد:</h2>"
            f"<p>{_esc(verify_res.error_message)}</p>"
            f"</body></html>"
        )

    final_ref = verify_res.reference_id or ref_num
    if await _is_reference_used(db, final_ref, exclude_payment_id=payment.id):
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:red;'>خطا: این شماره مرجع قبلاً استفاده شده است.</h2>"
            "</body></html>",
            status_code=400,
        )

    order_service = OrderService(db)
    subscription = await order_service.approve_and_provision_order(
        payment_id=payment.id,
        reference_id=final_ref,
        final_reference_id=final_ref,
        admin_notes="SEP Saman Online Verification",
        gateway_verified=True,
    )
    await db.commit()

    if not getattr(subscription, "_already_approved", False) and not getattr(payment, "_already_approved", False):
        await _handle_payment_success_notification(
            db, payment, subscription, final_ref, "سامان (SEP)"
        )

    return HTMLResponse(
        "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
        "<h2 style='color:green;'>✅ پرداخت با موفقیت از طریق درگاه سامان انجام شد و سرویس شما فعال گردید!</h2>"
        f"<p>شماره مرجع بانکی (RefNum): <b>{_esc(final_ref)}</b></p>"
        "<p>اطلاعات اتصال به ربات تلگرام شما ارسال شد. لطفاً به تلگرام بازگردید.</p>"
        "</body></html>"
    )


# =========================================================================
# 3. IDPAY (درگاه آیدی پی) ROUTES
# =========================================================================
@router.api_route("/idpay/callback", methods=["GET", "POST"], response_class=HTMLResponse)
async def idpay_callback(request: Request, db: AsyncSession = Depends(get_db)):
    """Handle IDPay return callback."""
    params = {}
    if request.method == "POST":
        try:
            form = await request.form()
            params = dict(form)
        except Exception:
            params = {}
    if not params:
        params = dict(request.query_params)

    order_id = str(params.get("order_id") or "").strip()
    idpay_id = str(params.get("id") or "").strip()
    track_id = str(params.get("track_id") or "").strip()
    status = str(params.get("status") or "").strip()

    if not order_id and not idpay_id:
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:red;'>خطا: اطلاعات بازگشتی آیدی پی نامعتبر است.</h2>"
            "</body></html>",
            status_code=400,
        )

    lookup_clauses = []
    if order_id:
        lookup_clauses.append(Payment.tracking_code == order_id)
    if idpay_id:
        lookup_clauses.append(Payment.tracking_code == idpay_id)
        lookup_clauses.append(Payment.reference_id == idpay_id)

    query = select(Payment).where(or_(*lookup_clauses))
    payment_res = await db.execute(query)
    payment = payment_res.scalar_one_or_none()

    if not payment:
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            f"<h2 style='color:red;'>پرداخت سفارش {_esc(order_id)} یافت نشد.</h2>"
            "</body></html>",
            status_code=404,
        )

    if payment.status == PaymentStatus.PAID:
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:green;'>این پرداخت قبلاً با موفقیت تایید و سرویس فعال شده است.</h2>"
            "<p>لطفاً به ربات تلگرام بازگردید.</p>"
            "</body></html>"
        )

    if status not in ("10", "100", "101"):
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            f"<h2 style='color:red;'>پرداخت در درگاه آیدی پی لغو شد یا ناموفق بود (کد: {_esc(status)}).</h2>"
            f"<p><a href='{_esc(_get_bot_return_link())}'>بازگشت به ربات</a></p>"
            "</body></html>"
        )

    # Bind callback idpay_id strictly to stored payment.reference_id if stored
    if payment.reference_id and idpay_id and payment.reference_id != idpay_id:
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:red;'>خطا: شناسه تراکنش آیدی‌پی با سفارش مطابقت ندارد.</h2>"
            "</body></html>",
            status_code=400,
        )

    if track_id and await _is_reference_used(db, track_id, payment.id):
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:red;'>خطا: این شماره پیگیری (Track ID) قبلاً استفاده شده است.</h2>"
            "</body></html>",
            status_code=400,
        )

    api_key = None
    sandbox = None
    if payment.gateway_id:
        gw = await db.get(PaymentGateway, payment.gateway_id)
        if gw:
            cfg = gw.config_dict
            api_key = cfg.get("api_key")
            sandbox = cfg.get("sandbox", False)

    gateway = IDPayGateway(api_key=api_key, sandbox=sandbox)
    auth_id = payment.reference_id or idpay_id
    expected_order = payment.tracking_code or order_id
    verify_res = await gateway.verify_payment(
        authority=auth_id,
        amount_irr=payment.amount_irr,
        order_id=expected_order,
    )

    if not verify_res.success:
        payment.status = PaymentStatus.REJECTED
        await db.commit()
        return HTMLResponse(
            f"<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            f"<h2 style='color:red;'>تایید پرداخت آیدی‌پی با خطا مواجه شد:</h2>"
            f"<p>{_esc(verify_res.error_message)}</p>"
            f"</body></html>"
        )

    final_ref = verify_res.reference_id or track_id
    if not final_ref or await _is_reference_used(db, final_ref, payment.id):
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:red;'>خطا: این شماره پیگیری قبلاً برای تراکنش دیگری ثبت شده است.</h2>"
            "</body></html>",
            status_code=400,
        )

    order_service = OrderService(db)
    subscription = await order_service.approve_and_provision_order(
        payment_id=payment.id,
        reference_id=final_ref,
        final_reference_id=final_ref,
        admin_notes="IDPay Online Verification",
        gateway_verified=True,
    )
    await db.commit()

    if not getattr(subscription, "_already_approved", False) and not getattr(payment, "_already_approved", False):
        await _handle_payment_success_notification(
            db, payment, subscription, final_ref, "آیدی پی (IDPay)"
        )

    return HTMLResponse(
        "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
        "<h2 style='color:green;'>✅ پرداخت با موفقیت از طریق آیدی پی انجام شد و سرویس شما فعال گردید!</h2>"
        f"<p>شماره پیگیری (Track ID): <b>{_esc(final_ref)}</b></p>"
        "<p>اطلاعات اتصال به ربات تلگرام شما ارسال شد. لطفاً به تلگرام بازگردید.</p>"
        "</body></html>"
    )


# =========================================================================
# 4. PERFECT MONEY ROUTES (CALLBACK & IPN STATUS)
# =========================================================================
def _validate_perfect_money_amount_and_fields(
    params: dict,
    gateway: PerfectMoneyGateway,
    payment: Payment,
) -> Optional[str]:
    """Verify payee account, currency units, and USD amount with 0.01 rounding tolerance."""
    payee_account = str(params.get("PAYEE_ACCOUNT") or "").strip()
    payment_units = str(params.get("PAYMENT_UNITS") or "").strip().upper()
    raw_amount = str(params.get("PAYMENT_AMOUNT") or "").strip()

    if payee_account != gateway.account_id:
        return "PAYEE_ACCOUNT mismatch"
    if payment_units != "USD":
        return "PAYMENT_UNITS must be USD"
    try:
        paid_usd = Decimal(raw_amount)
    except (InvalidOperation, ValueError):
        return "Invalid PAYMENT_AMOUNT"

    expected_usd = Decimal(str(gateway.calculate_usd_amount(payment.amount_irr)))
    if paid_usd + Decimal("0.01") < expected_usd:
        return f"Insufficient PAYMENT_AMOUNT ({paid_usd} < {expected_usd})"
    return None


@router.api_route("/perfectmoney/callback", methods=["GET", "POST"], response_class=HTMLResponse)
async def perfect_money_callback(request: Request, db: AsyncSession = Depends(get_db)):
    """Handle customer redirection back from Perfect Money SCI."""
    params = {}
    if request.method == "POST":
        try:
            form = await request.form()
            params = dict(form)
        except Exception:
            params = {}
    if not params:
        params = dict(request.query_params)

    payment_id_param = str(params.get("PAYMENT_ID") or params.get("ORDER_NUM") or "").strip()
    batch_num = str(params.get("PAYMENT_BATCH_NUM") or params.get("batch") or "").strip()

    if not payment_id_param:
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:green;'>با تشکر از پرداخت شما با پرفکت مانی.</h2>"
            "<p>به محض تایید شبکه، سرویس شما در ربات تلگرام تحویل داده خواهد شد.</p>"
            "</body></html>"
        )

    pm_clauses = [
        Payment.tracking_code == payment_id_param,
        Payment.tracking_code == f"PM-{payment_id_param}",
    ]
    try:
        pm_clauses.append(Payment.id == uuid.UUID(payment_id_param))
    except ValueError:
        pass

    payment_res = await db.execute(select(Payment).where(or_(*pm_clauses)))
    payment = payment_res.scalar_one_or_none()

    if not payment:
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:orange;'>تراکنش در حال پردازش است. لطفاً وضعیت را در ربات تلگرام بررسی فرمایید.</h2>"
            "</body></html>"
        )

    if payment.status == PaymentStatus.PAID:
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:green;'>✅ پرداخت با موفقیت تایید و سرویس شما فعال گردید!</h2>"
            f"<p>شماره تراکنش (Batch): <b>{_esc(payment.reference_id or batch_num)}</b></p>"
            "<p>اطلاعات اشتراک به تلگرام شما ارسال شد.</p>"
            "</body></html>"
        )

    # If status webhook hasn't processed yet, attempt strict verification
    account_id = None
    passphrase = None
    usd_rate = None
    if payment.gateway_id:
        gw = await db.get(PaymentGateway, payment.gateway_id)
        if gw:
            cfg = gw.config_dict
            account_id = cfg.get("account_id")
            passphrase = cfg.get("passphrase")
            if cfg.get("usd_rate"):
                try:
                    usd_rate = int(cfg.get("usd_rate"))
                except (TypeError, ValueError):
                    usd_rate = None

    gateway = PerfectMoneyGateway(account_id=account_id, passphrase=passphrase, usd_rate=usd_rate)
    field_err = _validate_perfect_money_amount_and_fields(params, gateway, payment)

    if not field_err and batch_num and not await _is_reference_used(db, batch_num, payment.id):
        verify_res = await gateway.verify_payment(
            authority=payment.tracking_code,
            amount_irr=payment.amount_irr,
            metadata=params,
        )

        if verify_res.success and verify_res.reference_id:
            ref_id = verify_res.reference_id
            if not await _is_reference_used(db, ref_id, payment.id):
                order_service = OrderService(db)
                subscription = await order_service.approve_and_provision_order(
                    payment_id=payment.id,
                    reference_id=ref_id,
                    final_reference_id=ref_id,
                    admin_notes="Perfect Money SCI Callback Verification",
                    gateway_verified=True,
                )
                await db.commit()
                if not getattr(subscription, "_already_approved", False) and not getattr(payment, "_already_approved", False):
                    await _handle_payment_success_notification(
                        db, payment, subscription, ref_id, "پرفکت مانی (Perfect Money)"
                    )
                return HTMLResponse(
                    "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
                    "<h2 style='color:green;'>✅ پرداخت با موفقیت تایید و سرویس شما فعال گردید!</h2>"
                    f"<p>شماره تراکنش (Batch): <b>{_esc(ref_id)}</b></p>"
                    "<p>اطلاعات اشتراک به ربات تلگرام ارسال شد.</p>"
                    "</body></html>"
                )

    return HTMLResponse(
        "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
        "<h2 style='color:orange;'>تراکنش پرفکت مانی دریافت شد و در انتظار تایید نهایی است.</h2>"
        "<p>لطفاً به ربات تلگرام بازگردید.</p>"
        "</body></html>"
    )


@router.post("/perfectmoney/status")
async def perfect_money_status_ipn(request: Request, db: AsyncSession = Depends(get_db)):
    """Server-to-server IPN status webhook from Perfect Money."""
    params = {}
    try:
        form = await request.form()
        params = dict(form)
    except Exception:
        params = {}
    if not params:
        params = dict(request.query_params)

    payment_id_param = str(params.get("PAYMENT_ID") or "").strip()
    batch_num = str(params.get("PAYMENT_BATCH_NUM") or "").strip()

    if not payment_id_param or not batch_num:
        return {"status": "error", "message": "Missing PAYMENT_ID or PAYMENT_BATCH_NUM"}

    pm_clauses = [
        Payment.tracking_code == payment_id_param,
        Payment.tracking_code == f"PM-{payment_id_param}",
    ]
    try:
        pm_clauses.append(Payment.id == uuid.UUID(payment_id_param))
    except ValueError:
        pass

    payment_res = await db.execute(select(Payment).where(or_(*pm_clauses)))
    payment = payment_res.scalar_one_or_none()
    if not payment:
        return {"status": "error", "message": "Payment not found"}

    if payment.status == PaymentStatus.PAID:
        return {"status": "ok", "message": "Already processed"}

    if await _is_reference_used(db, batch_num, payment.id):
        return {"status": "error", "message": "Duplicate PAYMENT_BATCH_NUM"}

    account_id = None
    passphrase = None
    usd_rate = None
    if payment.gateway_id:
        gw = await db.get(PaymentGateway, payment.gateway_id)
        if gw:
            cfg = gw.config_dict
            account_id = cfg.get("account_id")
            passphrase = cfg.get("passphrase")
            if cfg.get("usd_rate"):
                try:
                    usd_rate = int(cfg.get("usd_rate"))
                except (TypeError, ValueError):
                    usd_rate = None

    gateway = PerfectMoneyGateway(account_id=account_id, passphrase=passphrase, usd_rate=usd_rate)
    if not gateway.validate_callback(params):
        return {"status": "error", "message": "V2_HASH validation failed"}

    field_err = _validate_perfect_money_amount_and_fields(params, gateway, payment)
    if field_err:
        return {"status": "error", "message": field_err}

    order_service = OrderService(db)
    subscription = await order_service.approve_and_provision_order(
        payment_id=payment.id,
        reference_id=batch_num,
        final_reference_id=batch_num,
        admin_notes="Perfect Money IPN Webhook Verification",
        gateway_verified=True,
    )
    await db.commit()

    if not getattr(subscription, "_already_approved", False) and not getattr(payment, "_already_approved", False):
        await _handle_payment_success_notification(
            db, payment, subscription, batch_num, "پرفکت مانی (Perfect Money)"
        )
    return {"status": "ok", "batch": batch_num}


# =========================================================================
# 5. STRIPE INTERNATIONAL ROUTES (CALLBACK & WEBHOOK)
# =========================================================================
@router.api_route("/stripe/callback", methods=["GET", "POST"], response_class=HTMLResponse)
async def stripe_callback(request: Request, db: AsyncSession = Depends(get_db)):
    """Handle customer redirection back from Stripe Checkout."""
    from app.integrations.payments.stripe_gw import StripeGateway

    params = dict(request.query_params)
    session_id = str(params.get("session_id") or "").strip()
    tracking_code = str(params.get("tracking_code") or "").strip()
    canceled = str(params.get("canceled") or "").strip()

    if canceled == "1":
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:red;'>پرداخت در درگاه استرایپ (Stripe) لغو شد.</h2>"
            f"<p><a href='{_esc(_get_bot_return_link())}'>بازگشت به ربات تلگرام</a></p>"
            "</body></html>"
        )

    if not session_id and not tracking_code:
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:red;'>خطا: شناسه تراکنش استرایپ یافت نشد.</h2>"
            "</body></html>",
            status_code=400,
        )

    stripe_clauses = []
    if tracking_code:
        stripe_clauses.append(Payment.tracking_code == tracking_code)
    if session_id:
        stripe_clauses.append(Payment.tracking_code == session_id)
        stripe_clauses.append(Payment.reference_id == session_id)

    payment_res = await db.execute(select(Payment).where(or_(*stripe_clauses)))
    payment = payment_res.scalar_one_or_none()
    if not payment:
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:red;'>پرداخت مورد نظر در سیستم یافت نشد.</h2>"
            "</body></html>",
            status_code=404,
        )

    if payment.status == PaymentStatus.PAID:
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:green;'>✅ پرداخت شما قبلاً تایید و سرویس فعال شده است.</h2>"
            "<p>لطفاً به ربات تلگرام بازگردید.</p>"
            "</body></html>"
        )

    # Never allow an arbitrary caller-supplied session_id to verify a different payment
    if payment.reference_id:
        if session_id and session_id != payment.reference_id:
            return HTMLResponse(
                "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
                "<h2 style='color:red;'>خطا: شناسه نشست استرایپ با سفارش ثبت‌شده مطابقت ندارد.</h2>"
                "</body></html>",
                status_code=400,
            )
        auth_to_verify = payment.reference_id
    else:
        auth_to_verify = session_id or payment.tracking_code

    secret_key = None
    currency = None
    rate = None
    if payment.gateway_id:
        gw = await db.get(PaymentGateway, payment.gateway_id)
        if gw:
            cfg = gw.config_dict
            secret_key = cfg.get("secret_key")
            currency = cfg.get("currency") or None
            rate = int(cfg.get("exchange_rate")) if cfg.get("exchange_rate") else None

    gateway = StripeGateway(secret_key=secret_key, currency=currency, exchange_rate_toman=rate)
    verify_res = await gateway.verify_payment(
        authority=auth_to_verify,
        amount_irr=payment.amount_irr,
        expected_payment_id=str(payment.id),
        expected_tracking_code=payment.tracking_code,
    )

    if not verify_res.success:
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:red;'>تایید پرداخت درگاه استرایپ ناموفق بود:</h2>"
            f"<p>{_esc(verify_res.error_message)}</p>"
            "</body></html>"
        )

    final_ref = verify_res.reference_id or auth_to_verify
    if await _is_reference_used(db, final_ref, payment.id) or await _is_reference_used(db, auth_to_verify, payment.id):
        return HTMLResponse(
            "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
            "<h2 style='color:red;'>خطا: این تراکنش استرایپ قبلاً برای سفارش دیگری ثبت شده است.</h2>"
            "</body></html>",
            status_code=400,
        )

    order_service = OrderService(db)
    subscription = await order_service.approve_and_provision_order(
        payment_id=payment.id,
        reference_id=final_ref,
        final_reference_id=final_ref,
        admin_notes="Stripe Checkout Online Verification",
        gateway_verified=True,
    )
    await db.commit()

    if not getattr(subscription, "_already_approved", False) and not getattr(payment, "_already_approved", False):
        await _handle_payment_success_notification(
            db, payment, subscription, final_ref, "درگاه بین‌المللی استرایپ (Stripe)"
        )

    return HTMLResponse(
        "<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
        "<h2 style='color:green;'>✅ پرداخت ارزی از طریق استرایپ (Stripe) با موفقیت انجام شد و سرویس شما فعال گردید!</h2>"
        f"<p>شناسه تراکنش: <b>{_esc(final_ref)}</b></p>"
        "<p>اطلاعات اتصال به ربات تلگرام شما ارسال شد. لطفاً به تلگرام بازگردید.</p>"
        "</body></html>"
    )


@router.post("/stripe/webhook")
async def stripe_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    """Server-to-server Stripe webhook verifying HMAC-SHA256 Stripe-Signature and fulfilling checkout.session.completed."""
    from app.integrations.payments.stripe_gw import StripeGateway

    sig_header = (
        request.headers.get("Stripe-Signature")
        or request.headers.get("stripe-signature")
        or ""
    ).strip()
    if not sig_header:
        return JSONResponse(
            {"status": "error", "message": "Missing Stripe-Signature header"},
            status_code=400,
        )

    raw_body = await request.body()
    if not raw_body:
        return JSONResponse(
            {"status": "error", "message": "Empty webhook payload"},
            status_code=400,
        )

    # Collect trusted server-side webhook secrets from active/configured Stripe gateways and settings
    candidate_secrets: list[str] = []
    env_wh_secret = str(getattr(settings, "STRIPE_WEBHOOK_SECRET", "") or "").strip()
    if env_wh_secret:
        candidate_secrets.append(env_wh_secret)

    gw_rows_res = await db.execute(
        select(PaymentGateway).where(PaymentGateway.provider == "stripe")
    )
    for gw_row in gw_rows_res.scalars().all():
        wh_sec = str(gw_row.config_dict.get("webhook_secret") or "").strip()
        if wh_sec and wh_sec not in candidate_secrets:
            candidate_secrets.append(wh_sec)

    if not candidate_secrets:
        logger.error("Stripe webhook rejected: STRIPE_WEBHOOK_SECRET is not configured.")
        return JSONResponse(
            {"status": "error", "message": "Stripe webhook secret not configured"},
            status_code=400,
        )

    verifier_gw = StripeGateway()
    verified_secret: Optional[str] = None
    for sec in candidate_secrets:
        if verifier_gw.verify_webhook_signature(
            payload=raw_body,
            sig_header=sig_header,
            webhook_secret=sec,
            tolerance=StripeGateway.WEBHOOK_TOLERANCE_SECONDS,
        ):
            verified_secret = sec
            break

    if not verified_secret:
        logger.warning("Stripe webhook rejected: invalid HMAC-SHA256 Stripe-Signature or expired timestamp.")
        return JSONResponse(
            {"status": "error", "message": "Invalid Stripe-Signature"},
            status_code=400,
        )

    try:
        event = json.loads(raw_body.decode("utf-8"))
        if not isinstance(event, dict):
            raise ValueError("Webhook payload must be a JSON object")
    except Exception:
        return JSONResponse(
            {"status": "error", "message": "Invalid JSON payload"},
            status_code=400,
        )

    event_type = str(event.get("type") or "").strip()
    if event_type != "checkout.session.completed":
        return {"status": "ignored", "type": event_type}

    data_wrapper = event.get("data") if isinstance(event.get("data"), dict) else {}
    session_obj = data_wrapper.get("object") if isinstance(data_wrapper.get("object"), dict) else {}
    session_id = str(session_obj.get("id") or "").strip()
    session_meta = session_obj.get("metadata") if isinstance(session_obj.get("metadata"), dict) else {}
    meta_payment_id = str(session_meta.get("payment_id") or "").strip()
    tracking_code = str(
        session_meta.get("tracking_code") or session_obj.get("client_reference_id") or ""
    ).strip()

    lookup_clauses = []
    if meta_payment_id:
        try:
            lookup_clauses.append(Payment.id == uuid.UUID(meta_payment_id))
        except ValueError:
            return JSONResponse(
                {"status": "error", "message": "Invalid metadata.payment_id"},
                status_code=400,
            )
    if tracking_code:
        lookup_clauses.append(Payment.tracking_code == tracking_code)
    if session_id:
        lookup_clauses.append(Payment.reference_id == session_id)
        lookup_clauses.append(Payment.tracking_code == session_id)

    if not lookup_clauses:
        return JSONResponse(
            {"status": "error", "message": "Missing session/payment identifiers"},
            status_code=400,
        )

    payment_res = await db.execute(select(Payment).where(or_(*lookup_clauses)))
    payment = payment_res.scalars().first()
    if not payment:
        return JSONResponse(
            {"status": "error", "message": "Payment not found"},
            status_code=404,
        )

    # Resolve payment-specific gateway config and enforce its dedicated webhook_secret if configured
    secret_key = None
    currency = None
    rate = None
    gw_wh_secret = None
    if payment.gateway_id:
        gw = await db.get(PaymentGateway, payment.gateway_id)
        if gw:
            cfg = gw.config_dict
            secret_key = cfg.get("secret_key")
            currency = cfg.get("currency") or None
            rate = int(cfg.get("exchange_rate")) if cfg.get("exchange_rate") else None
            gw_wh_secret = str(cfg.get("webhook_secret") or "").strip() or None

    gateway = StripeGateway(
        secret_key=secret_key,
        currency=currency,
        exchange_rate_toman=rate,
        webhook_secret=gw_wh_secret,
    )
    if gw_wh_secret and gw_wh_secret != verified_secret:
        if not gateway.verify_webhook_signature(
            payload=raw_body,
            sig_header=sig_header,
            webhook_secret=gw_wh_secret,
            tolerance=StripeGateway.WEBHOOK_TOLERANCE_SECONDS,
        ):
            return JSONResponse(
                {"status": "error", "message": "Webhook signature mismatch for payment gateway"},
                status_code=400,
            )

    if payment.status == PaymentStatus.PAID:
        return {"status": "ok", "message": "Already processed"}

    if payment.reference_id and session_id and payment.reference_id != session_id:
        return JSONResponse(
            {"status": "error", "message": "Session ID does not match payment record"},
            status_code=400,
        )

    auth_to_verify = payment.reference_id or session_id or payment.tracking_code

    # Verify server-to-server if API secret_key is configured and payload lacks full amount/currency,
    # otherwise validate the cryptographically signed session object (and server-to-server if mocked/configured).
    if gateway.secret_key and ("amount_total" not in session_obj or "currency" not in session_obj):
        verify_res = await gateway.verify_payment(
            authority=auth_to_verify,
            amount_irr=payment.amount_irr,
            expected_payment_id=str(payment.id),
            expected_tracking_code=payment.tracking_code,
        )
    else:
        verify_res = gateway.validate_session_data(
            data=session_obj,
            amount_irr=payment.amount_irr,
            expected_payment_id=str(payment.id) if meta_payment_id else None,
            expected_tracking_code=payment.tracking_code if tracking_code else None,
        )

    if not verify_res.success:
        return JSONResponse(
            {"status": "error", "message": verify_res.error_message or "Verification failed"},
            status_code=400,
        )

    final_ref = str(verify_res.reference_id or session_id or auth_to_verify).strip()
    if (
        await _is_reference_used(db, final_ref, exclude_payment_id=payment.id)
        or (session_id and await _is_reference_used(db, session_id, exclude_payment_id=payment.id))
    ):
        return JSONResponse(
            {"status": "error", "message": "Duplicate Stripe payment reference"},
            status_code=400,
        )

    order_service = OrderService(db)
    subscription = await order_service.approve_and_provision_order(
        payment_id=payment.id,
        reference_id=final_ref,
        final_reference_id=final_ref,
        admin_notes="Stripe Webhook Verification",
        gateway_verified=True,
    )
    await db.commit()

    if not getattr(subscription, "_already_approved", False) and not getattr(payment, "_already_approved", False):
        await _handle_payment_success_notification(
            db, payment, subscription, final_ref, "درگاه بین‌المللی استرایپ (Stripe)"
        )

    return {"status": "ok", "reference_id": final_ref}


@router.post("/rikhtam/webhook")
async def rikhtam_webhook(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Receive auto card-to-card deposit notifications from Rikhtam."""
    from fastapi.responses import JSONResponse
    from app.services.settings_service import SettingsService
    from app.core.config import get_live_env
    from app.integrations.payments.rikhtam import verify_rikhtam_key

    form = await request.form()
    provided_key = str(form.get("key") or "")
    secret = (await SettingsService.get_value_async("RIKHTAM_SECRET", "") or str(get_live_env("RIKHTAM_SECRET", "") or "")).strip()
    if not secret or not verify_rikhtam_key(provided_key, secret):
        return JSONResponse({"ok": False, "error": "bad_key"}, status_code=403)

    if str(form.get("test") or "").strip() == "1":
        return JSONResponse({"ok": True, "test": True, "message": "ok"}, status_code=200)

    uid = str(form.get("uid") or "").strip()
    raw_amt = str(form.get("amount") or form.get("amount_rial") or "0").strip()
    try:
        amount_val = int(float(raw_amt))
    except Exception:
        amount_val = 0

    if uid:
        existing_ref = f"RIKHTAM:{uid}"
        existing = (
            await db.execute(
                select(Payment).where(
                    Payment.status == PaymentStatus.PAID,
                    Payment.reference_id == existing_ref,
                ).limit(1)
            )
        ).scalars().first()
        if existing is not None:
            return JSONResponse({"ok": True, "invoice": str(existing.id)}, status_code=200)

    payment = None
    invoice_str = str(form.get("invoice") or "").strip()
    if invoice_str:
        try:
            inv_uuid = uuid.UUID(invoice_str)
            cand = await db.get(Payment, inv_uuid)
            if cand is not None and cand.status == PaymentStatus.PENDING:
                payment = cand
        except Exception:
            payment = None

    if payment is None and amount_val > 0:
        payment = (
            await db.execute(
                select(Payment)
                .where(
                    Payment.status == PaymentStatus.PENDING,
                    Payment.amount_irr == amount_val,
                )
                .order_by(Payment.created_at.desc())
                .limit(1)
            )
        ).scalars().first()

    if payment is None:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)

    ref_id = f"RIKHTAM:{uid}" if uid else f"RIKHTAM:{amount_val}"
    order_service = OrderService(db)
    subscription = await order_service.approve_and_provision_order(
        payment_id=payment.id,
        reference_id=ref_id,
        final_reference_id=ref_id,
        admin_notes="Rikhtam Auto Card-to-Card Verification",
        gateway_verified=True,
    )
    await db.commit()

    if not getattr(subscription, "_already_approved", False) and not getattr(payment, "_already_approved", False):
        await _handle_payment_success_notification(
            db, payment, subscription, ref_id, "ریختم (کارت‌به‌کارت خودکار)"
        )

    return JSONResponse({"ok": True, "invoice": str(payment.id)}, status_code=200)


@router.post("/bank-sms/webhook")
async def bank_sms_webhook(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Receive self-hosted Android SMS Forwarder / MacroDroid bank deposit notifications."""
    from datetime import datetime, timedelta, timezone
    from app.services.settings_service import SettingsService
    from app.core.config import get_live_env
    from app.database.models.audit import AuditLog
    from app.integrations.payments.bank_sms import (
        verify_bank_sms_secret,
        is_sender_allowed,
        normalize_sms_text,
        parse_bank_deposit_sms,
        build_bank_sms_reference_id,
    )

    payload: dict = {}
    content_type = (request.headers.get("content-type") or "").lower()
    if "application/json" in content_type:
        try:
            body_json = await request.json()
            if isinstance(body_json, dict):
                payload = body_json
        except Exception:
            payload = {}
    else:
        try:
            form = await request.form()
            payload = dict(form)
        except Exception:
            try:
                body_json = await request.json()
                if isinstance(body_json, dict):
                    payload = body_json
            except Exception:
                payload = {}

    qp = request.query_params
    auth_header = (request.headers.get("authorization") or "").strip()
    bearer_secret = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
    provided_secret = str(
        request.headers.get("x-bank-sms-secret")
        or request.headers.get("x-webhook-secret")
        or bearer_secret
        or qp.get("secret")
        or qp.get("key")
        or payload.get("secret")
        or payload.get("key")
        or payload.get("token")
        or ""
    ).strip()

    expected_secret = (
        await SettingsService.get_value_async("BANK_SMS_SECRET", "")
        or str(get_live_env("BANK_SMS_SECRET", "") or "")
    ).strip()
    if not expected_secret or not verify_bank_sms_secret(provided_secret, expected_secret):
        return JSONResponse({"ok": False, "error": "bad_secret"}, status_code=403)

    text_val = str(
        payload.get("text")
        or payload.get("message")
        or payload.get("msg")
        or payload.get("body")
        or payload.get("sms")
        or payload.get("content")
        or payload.get("sms_body")
        or ""
    )
    sender_val = str(
        payload.get("sender")
        or payload.get("from")
        or payload.get("phone")
        or payload.get("address")
        or payload.get("number")
        or payload.get("in_number")
        or ""
    )
    uid_val = str(payload.get("uid") or payload.get("id") or payload.get("msg_id") or "")
    ts_val = str(payload.get("timestamp") or payload.get("received_at") or payload.get("time") or "")
    test_flag = str(payload.get("test") or qp.get("test") or "").strip().lower()

    parsed = parse_bank_deposit_sms(text_val, sender=sender_val)
    if test_flag in ("1", "true", "yes"):
        return JSONResponse(
            {
                "ok": True,
                "test": True,
                "parsed": {
                    "is_deposit": parsed.is_deposit,
                    "amount_irr": parsed.amount_irr,
                    "amount_toman": parsed.amount_toman,
                    "unit": parsed.unit,
                    "bank_name": parsed.bank_name,
                    "reference_code": parsed.reference_code,
                    "reject_reason": parsed.reject_reason,
                },
            },
            status_code=200,
        )

    enabled_raw = (
        await SettingsService.get_value_async("BANK_SMS_ENABLED", "false")
        or str(get_live_env("BANK_SMS_ENABLED", "false") or "false")
    )
    if str(enabled_raw).strip().lower() != "true":
        return JSONResponse({"ok": False, "error": "disabled"}, status_code=403)

    allowed_senders = (
        await SettingsService.get_value_async("BANK_SMS_ALLOWED_SENDERS", "")
        or str(get_live_env("BANK_SMS_ALLOWED_SENDERS", "") or "")
    )
    if not is_sender_allowed(sender_val, str(allowed_senders)):
        return JSONResponse({"ok": False, "error": "sender_not_allowed"}, status_code=403)

    if not parsed.is_deposit:
        return JSONResponse(
            {"ok": True, "ignored": True, "reason": parsed.reject_reason},
            status_code=200,
        )

    norm_text = normalize_sms_text(text_val)
    ref_id = build_bank_sms_reference_id(
        uid=uid_val,
        sender=sender_val,
        amount_irr=parsed.amount_irr,
        normalized_text=norm_text,
        timestamp=ts_val,
    )

    existing = (
        await db.execute(
            select(Payment)
            .where(
                Payment.status == PaymentStatus.PAID,
                Payment.reference_id == ref_id,
            )
            .limit(1)
        )
    ).scalars().first()
    if existing is not None:
        return JSONResponse(
            {"ok": True, "duplicate": True, "invoice": str(existing.id)},
            status_code=200,
        )

    win_raw = (
        await SettingsService.get_value_async("BANK_SMS_MATCH_WINDOW_MINUTES", "180")
        or str(get_live_env("BANK_SMS_MATCH_WINDOW_MINUTES", "180") or "180")
    )
    try:
        window_minutes = max(5, min(1440, int(win_raw)))
    except Exception:
        window_minutes = 180
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=window_minutes)

    payment = (
        await db.execute(
            select(Payment)
            .where(
                Payment.status == PaymentStatus.PENDING,
                Payment.provider == PaymentMethod.CARD_TO_CARD,
                Payment.amount_irr == parsed.amount_irr,
                Payment.created_at >= cutoff,
            )
            .order_by(Payment.created_at.desc())
            .limit(1)
        )
    ).scalars().first()

    if payment is None:
        db.add(
            AuditLog(
                actor_role="SYSTEM",
                action="BANK_SMS_UNMATCHED",
                target_type="Payment",
                details=f"واریز {parsed.amount_toman:,} تومان ({parsed.bank_name}) از {sender_val or 'نامشخص'} بدون فاکتور منطبق",
            )
        )
        await db.commit()
        return JSONResponse(
            {
                "ok": True,
                "matched": False,
                "amount_irr": parsed.amount_irr,
                "amount_toman": parsed.amount_toman,
                "bank": parsed.bank_name,
            },
            status_code=200,
        )

    order_service = OrderService(db)
    subscription = await order_service.approve_and_provision_order(
        payment_id=payment.id,
        reference_id=ref_id,
        final_reference_id=ref_id,
        admin_notes=f"Bank SMS Auto Verification ({parsed.bank_name})",
        gateway_verified=True,
    )
    db.add(
        AuditLog(
            actor_role="SYSTEM",
            action="BANK_SMS_AUTO_APPROVED",
            target_type="Payment",
            target_id=str(payment.id),
            details=f"تایید خودکار {parsed.amount_toman:,} تومان از {parsed.bank_name} ({ref_id})",
        )
    )
    await db.commit()

    if not getattr(subscription, "_already_approved", False) and not getattr(payment, "_already_approved", False):
        await _handle_payment_success_notification(
            db, payment, subscription, ref_id, f"کارت‌به‌کارت خودکار ({parsed.bank_name})"
        )

    return JSONResponse(
        {
            "ok": True,
            "matched": True,
            "invoice": str(payment.id),
            "amount_irr": parsed.amount_irr,
            "bank": parsed.bank_name,
        },
        status_code=200,
    )


# =========================================================================
# 7. ZIBAL, AQAYEPARDAKHT, VANDAR, PAYPING & NOWPAYMENTS ROUTES
# =========================================================================
def _html_msg(title: str, color: str = "red", body: str = "") -> HTMLResponse:
    return HTMLResponse(
        f"<html><body style='text-align:center;font-family:tahoma;direction:rtl;margin-top:50px;'>"
        f"<h2 style='color:{color};'>{title}</h2>{body}"
        f"<p><a href='{_esc(_get_bot_return_link())}'>بازگشت به ربات تلگرام</a></p>"
        f"</body></html>"
    )


async def _finalize_verified_gateway_payment(
    db: AsyncSession,
    payment: Payment,
    ref_id: str,
    provider_label: str,
    admin_note: str,
):
    order_service = OrderService(db)
    subscription = await order_service.approve_and_provision_order(
        payment_id=payment.id,
        reference_id=ref_id,
        final_reference_id=ref_id,
        admin_notes=admin_note,
        gateway_verified=True,
    )
    await db.commit()
    if not getattr(subscription, "_already_approved", False) and not getattr(payment, "_already_approved", False):
        await _handle_payment_success_notification(db, payment, subscription, ref_id, provider_label)
    return subscription


@router.api_route("/zibal/callback", methods=["GET", "POST"], response_class=HTMLResponse)
async def zibal_callback(request: Request, db: AsyncSession = Depends(get_db)):
    from app.integrations.payments.iran_gateways import ZibalGateway
    params = dict(request.query_params)
    track_id = str(params.get("trackId") or "").strip()
    success_flag = str(params.get("success") or "").strip()
    if not track_id:
        return _html_msg("خطا: شناسه تراکنش زیبال یافت نشد.")
    payment = (await db.execute(select(Payment).where(Payment.tracking_code == track_id))).scalars().first()
    if not payment:
        return _html_msg("خطا: پرداخت یافت نشد.")
    if payment.status == PaymentStatus.PAID:
        return _html_msg("این پرداخت قبلاً تایید و سرویس فعال شده است.", "green")
    if success_flag != "1":
        return _html_msg("پرداخت در درگاه زیبال لغو شد یا ناموفق بود.")
    gw = await db.get(PaymentGateway, payment.gateway_id) if payment.gateway_id else None
    merchant = gw.config_dict.get("merchant") if gw else ""
    vres = await ZibalGateway(merchant=merchant).verify_payment(track_id, payment.amount_irr)
    if not vres.success:
        payment.status = PaymentStatus.REJECTED
        await db.commit()
        return _html_msg(f"تایید زیبال ناموفق بود: {_esc(vres.error_message)}")
    ref_id = vres.reference_id or track_id
    if await _is_reference_used(db, ref_id, payment.id):
        return _html_msg("خطا: شماره پیگیری تکراری است.")
    await _finalize_verified_gateway_payment(db, payment, ref_id, "زیبال (Zibal)", "Zibal Online Verification")
    return _html_msg("✅ پرداخت با موفقیت تایید و سرویس شما فعال گردید!", "green", f"<p>شماره پیگیری: <b>{_esc(ref_id)}</b></p>")


@router.api_route("/aqayepardakht/callback", methods=["GET", "POST"], response_class=HTMLResponse)
async def aqayepardakht_callback(request: Request, db: AsyncSession = Depends(get_db)):
    from app.integrations.payments.iran_gateways import AqayePardakhtGateway
    params = dict(await request.form()) if request.method == "POST" else dict(request.query_params)
    transid = str(params.get("transid") or "").strip()
    status_flag = str(params.get("status") or "").strip()
    if not transid:
        return _html_msg("خطا: شناسه تراکنش آقای پرداخت یافت نشد.")
    payment = (await db.execute(select(Payment).where(Payment.tracking_code == transid))).scalars().first()
    if not payment:
        return _html_msg("خطا: پرداخت یافت نشد.")
    if payment.status == PaymentStatus.PAID:
        return _html_msg("این پرداخت قبلاً تایید و سرویس فعال شده است.", "green")
    if status_flag != "1":
        return _html_msg("پرداخت در درگاه آقای پرداخت لغو شد یا ناموفق بود.")
    gw = await db.get(PaymentGateway, payment.gateway_id) if payment.gateway_id else None
    pin = gw.config_dict.get("pin") if gw else ""
    vres = await AqayePardakhtGateway(pin=pin).verify_payment(transid, payment.amount_irr)
    if not vres.success:
        payment.status = PaymentStatus.REJECTED
        await db.commit()
        return _html_msg(f"تایید آقای پرداخت ناموفق بود: {_esc(vres.error_message)}")
    ref_id = vres.reference_id or transid
    if await _is_reference_used(db, ref_id, payment.id):
        return _html_msg("خطا: شماره پیگیری تکراری است.")
    await _finalize_verified_gateway_payment(db, payment, ref_id, "آقای پرداخت", "AqayePardakht Online Verification")
    return _html_msg("✅ پرداخت با موفقیت تایید و سرویس شما فعال گردید!", "green", f"<p>شماره پیگیری: <b>{_esc(ref_id)}</b></p>")


@router.api_route("/vandar/callback", methods=["GET", "POST"], response_class=HTMLResponse)
async def vandar_callback(request: Request, db: AsyncSession = Depends(get_db)):
    from app.integrations.payments.iran_gateways import VandarGateway
    params = dict(request.query_params)
    token = str(params.get("token") or "").strip()
    p_status = str(params.get("payment_status") or "").upper()
    if not token:
        return _html_msg("خطا: توکن تراکنش وندار یافت نشد.")
    payment = (await db.execute(select(Payment).where(Payment.tracking_code == token))).scalars().first()
    if not payment:
        return _html_msg("خطا: پرداخت یافت نشد.")
    if payment.status == PaymentStatus.PAID:
        return _html_msg("این پرداخت قبلاً تایید و سرویس فعال شده است.", "green")
    if p_status != "OK":
        return _html_msg("پرداخت در درگاه وندار لغو شد یا ناموفق بود.")
    gw = await db.get(PaymentGateway, payment.gateway_id) if payment.gateway_id else None
    api_key = gw.config_dict.get("api_key") if gw else ""
    vres = await VandarGateway(api_key=api_key).verify_payment(token, payment.amount_irr)
    if not vres.success:
        payment.status = PaymentStatus.REJECTED
        await db.commit()
        return _html_msg(f"تایید وندار ناموفق بود: {_esc(vres.error_message)}")
    ref_id = vres.reference_id or token
    if await _is_reference_used(db, ref_id, payment.id):
        return _html_msg("خطا: شماره پیگیری تکراری است.")
    await _finalize_verified_gateway_payment(db, payment, ref_id, "وندار (Vandar)", "Vandar Online Verification")
    return _html_msg("✅ پرداخت با موفقیت تایید و سرویس شما فعال گردید!", "green", f"<p>شماره پیگیری: <b>{_esc(ref_id)}</b></p>")


@router.api_route("/payping/callback", methods=["GET", "POST"], response_class=HTMLResponse)
async def payping_callback(request: Request, db: AsyncSession = Depends(get_db)):
    from app.integrations.payments.iran_gateways import PayPingGateway
    params = dict(await request.form()) if request.method == "POST" else dict(request.query_params)
    code = str(params.get("code") or "").strip()
    refid = str(params.get("refid") or params.get("refId") or "").strip()
    if not refid:
        return _html_msg("پرداخت در پی‌پینگ لغو شد یا ناموفق بود.")
    clauses = [Payment.tracking_code == code] if code else []
    if params.get("clientrefid"):
        try:
            clauses.append(Payment.id == uuid.UUID(str(params.get("clientrefid"))))
        except ValueError:
            pass
    if not clauses:
        return _html_msg("خطا: شناسه پرداخت پی‌پینگ یافت نشد.")
    payment = (await db.execute(select(Payment).where(or_(*clauses)))).scalars().first()
    if not payment:
        return _html_msg("خطا: پرداخت یافت نشد.")
    if payment.status == PaymentStatus.PAID:
        return _html_msg("این پرداخت قبلاً تایید و سرویس فعال شده است.", "green")
    gw = await db.get(PaymentGateway, payment.gateway_id) if payment.gateway_id else None
    token = gw.config_dict.get("token") if gw else ""
    vres = await PayPingGateway(token=token).verify_payment(refid, payment.amount_irr)
    if not vres.success:
        payment.status = PaymentStatus.REJECTED
        await db.commit()
        return _html_msg(f"تایید پی‌پینگ ناموفق بود: {_esc(vres.error_message)}")
    if await _is_reference_used(db, refid, payment.id):
        return _html_msg("خطا: شماره پیگیری تکراری است.")
    await _finalize_verified_gateway_payment(db, payment, refid, "پی‌پینگ (PayPing)", "PayPing Online Verification")
    return _html_msg("✅ پرداخت با موفقیت تایید و سرویس شما فعال گردید!", "green", f"<p>شماره پیگیری: <b>{_esc(refid)}</b></p>")


@router.post("/nowpayments/ipn")
async def nowpayments_ipn(request: Request, db: AsyncSession = Depends(get_db)):
    from app.integrations.payments.iran_gateways import NOWPaymentsGateway
    sig = (request.headers.get("x-nowpayments-sig") or "").strip()
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "invalid_json"}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"ok": False, "error": "invalid_payload"}, status_code=400)

    order_id = str(payload.get("order_id") or "").strip()
    payment = None
    if order_id:
        try:
            payment = await db.get(Payment, uuid.UUID(order_id))
        except ValueError:
            payment = None
    if not payment:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)

    gw = await db.get(PaymentGateway, payment.gateway_id) if payment.gateway_id else None
    ipn_secret = (gw.config_dict.get("ipn_secret") if gw else "") or ""
    if not ipn_secret or not NOWPaymentsGateway.verify_ipn_signature(payload, sig, ipn_secret):
        return JSONResponse({"ok": False, "error": "bad_sig"}, status_code=403)

    if payment.status == PaymentStatus.PAID:
        return {"ok": True, "duplicate": True}

    if str(payload.get("payment_status") or "").lower() not in ("finished", "confirmed"):
        return {"ok": True, "ignored": True, "status": payload.get("payment_status")}

    ref_id = f"NOWPAY:{payload.get('payment_id') or order_id}"
    if await _is_reference_used(db, ref_id, payment.id):
        return {"ok": True, "duplicate": True}

    await _finalize_verified_gateway_payment(db, payment, ref_id, "NOWPayments", "NOWPayments IPN Verification")
    return {"ok": True, "invoice": str(payment.id)}


