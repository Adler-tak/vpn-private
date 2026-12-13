"""Payment and Receipt models."""
from datetime import datetime, timezone
from typing import Optional
import uuid
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from app.database.session import Base
from app.core.constants import PaymentMethod, PaymentStatus


_PAID_STATUS_VAL = (
    PaymentStatus.PAID.value if hasattr(PaymentStatus.PAID, "value") else str(PaymentStatus.PAID)
)
_PAID_REF_WHERE_SQL = text(
    f"status = '{_PAID_STATUS_VAL}' AND reference_id IS NOT NULL AND reference_id != ''"
)


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        Index(
            "uq_payments_paid_reference_id",
            "reference_id",
            unique=True,
            postgresql_where=_PAID_REF_WHERE_SQL,
            sqlite_where=_PAID_REF_WHERE_SQL,
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, index=True)
    order_id = Column(UUID(as_uuid=True), ForeignKey("orders.id"), nullable=True, index=True) # None for wallet topup
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False, index=True)
    amount_irr = Column(BigInteger, nullable=False)
    provider = Column(String(32), default=PaymentMethod.CARD_TO_CARD, nullable=False)
    gateway_id = Column(UUID(as_uuid=True), ForeignKey("payment_gateways.id"), nullable=True, index=True)
    status = Column(String(32), default=PaymentStatus.PENDING, nullable=False, index=True)
    tracking_code = Column(String(128), unique=True, nullable=True, index=True)
    reference_id = Column(String(128), nullable=True, index=True) # Gateway RefID / Card-to-Card ref
    admin_id = Column(BigInteger, nullable=True) # Telegram ID of verifying admin
    admin_notes = Column(Text, nullable=True)
    paid_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    user = relationship("User", back_populates="payments")
    order = relationship("Order", back_populates="payments")
    receipt = relationship("PaymentReceipt", back_populates="payment", uselist=False, cascade="all, delete-orphan", passive_deletes=True)
    gateway = relationship("PaymentGateway", foreign_keys=[gateway_id])

    @property
    def amount_toman(self) -> int:
        return self.amount_irr // 10


class PaymentReceipt(Base):
    __tablename__ = "payment_receipts"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, index=True)
    payment_id = Column(UUID(as_uuid=True), ForeignKey("payments.id", ondelete="CASCADE"), unique=True, nullable=False)
    telegram_file_id = Column(String(255), nullable=True)
    local_file_path = Column(String(255), nullable=True)
    transaction_ref = Column(String(128), nullable=True) # Ref entered by customer
    card_last_4 = Column(String(8), nullable=True)
    submitted_amount_toman = Column(BigInteger, nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)

    payment = relationship("Payment", back_populates="receipt")


class BankCard(Base):
    __tablename__ = "bank_cards"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, index=True)
    card_number = Column(String(32), nullable=False)
    card_holder = Column(String(128), nullable=False)
    bank_name = Column(String(64), nullable=False)
    iban = Column(String(64), nullable=True)
    daily_limit_toman = Column(BigInteger, default=0, nullable=False)
    daily_used_toman = Column(BigInteger, default=0, nullable=False)
    daily_reset_date = Column(String(16), nullable=True)
    is_active = Column(Boolean, default=False, nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)


class PaymentGateway(Base):
    """Multi-account payment gateway model for SEP, IDPay, ZarinPal, Crypto, etc."""
    __tablename__ = "payment_gateways"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, index=True)
    provider = Column(String(32), nullable=False, index=True)  # "sep", "idpay", "zarinpal", "crypto"
    title = Column(String(128), nullable=False)
    is_active = Column(Boolean, default=False, nullable=False, index=True)
    config = Column(Text, default="{}", nullable=False)
    sort_order = Column(BigInteger, default=0, nullable=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    @property
    def config_dict(self) -> dict:
        import json
        try:
            return json.loads(self.config or "{}")
        except Exception:
            return {}

    def set_config_dict(self, data: dict):
        import json
        self.config = json.dumps(data, ensure_ascii=False)


async def get_active_gateways(db, provider: str = None) -> list:
    """Fetch all active payment gateways, optionally filtered by provider."""
    from sqlalchemy import select
    if db is None:
        return []
    try:
        query = select(PaymentGateway).where(PaymentGateway.is_active == True)
        if provider:
            query = query.where(PaymentGateway.provider == provider.lower())
        query = query.order_by(PaymentGateway.sort_order.asc(), PaymentGateway.created_at.desc())
        res = await db.execute(query)
        return list(res.scalars().all())
    except Exception:
        return []


async def get_active_gateway_for_provider(db, provider: str):
    """Get an active gateway instance for a provider using load-balancing (random selection)."""
    import random
    gateways = await get_active_gateways(db, provider=provider)
    if gateways:
        return random.choice(gateways)
    return None


async def get_active_bank_card_or_fallback(db, amount_toman: int = 0) -> dict:
    """Fetch active BankCard from database respecting daily limits; rotate by lowest daily usage."""
    from app.core.config import settings
    from sqlalchemy import select

    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if db is not None:
        try:
            cards_res = await db.execute(select(BankCard).where(BankCard.is_active == True))
            active_cards = list(cards_res.scalars().all())
            if active_cards:
                eligible = []
                for c in active_cards:
                    eff_used = int(c.daily_used_toman or 0) if c.daily_reset_date == today_str else 0
                    limit = int(c.daily_limit_toman or 0)
                    if limit > 0 and eff_used + max(0, int(amount_toman or 0)) > limit:
                        continue
                    eligible.append((eff_used, c))
                if eligible:
                    eligible.sort(key=lambda x: x[0])
                    chosen = eligible[0][1]
                    return {
                        "id": chosen.id,
                        "card_number": chosen.card_number,
                        "card_holder": chosen.card_holder,
                        "bank_name": chosen.bank_name,
                        "iban": chosen.iban,
                        "daily_limit_toman": int(chosen.daily_limit_toman or 0),
                        "daily_used_toman": int(chosen.daily_used_toman or 0) if chosen.daily_reset_date == today_str else 0,
                        "is_active": chosen.is_active,
                    }
        except Exception:
            pass

    return {
        "id": None,
        "card_number": settings.CARD_NUMBER,
        "card_holder": settings.CARD_HOLDER,
        "bank_name": settings.CARD_BANK_NAME,
        "iban": getattr(settings, "CARD_IBAN", ""),
        "daily_limit_toman": 0,
        "daily_used_toman": 0,
        "is_active": True,
    }


async def record_bank_card_usage(db, card_number: Optional[str], amount_toman: int) -> None:
    """Increment daily_used_toman for the matching active BankCard (resetting on UTC date rollover)."""
    from sqlalchemy import select
    if db is None or not amount_toman or amount_toman <= 0:
        return
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    try:
        clean_num = (card_number or "").replace("-", "").replace(" ", "").strip()
        cards_res = await db.execute(select(BankCard).where(BankCard.is_active == True))
        for c in cards_res.scalars().all():
            c_clean = (c.card_number or "").replace("-", "").replace(" ", "").strip()
            if not clean_num or c_clean == clean_num:
                if c.daily_reset_date != today_str:
                    c.daily_used_toman = int(amount_toman)
                    c.daily_reset_date = today_str
                else:
                    c.daily_used_toman = int(c.daily_used_toman or 0) + int(amount_toman)
                break
    except Exception:
        pass

