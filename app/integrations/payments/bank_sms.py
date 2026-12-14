"""Self-hosted Iranian Bank SMS parser and security helpers for auto card-to-card verification."""
from dataclasses import dataclass
import hashlib
import hmac
import re
from typing import Optional

from app.core.config import get_live_env


@dataclass(frozen=True)
class ParsedBankSMS:
    is_deposit: bool
    amount_irr: int = 0
    amount_toman: int = 0
    unit: str = "irr"
    bank_name: str = "بانک"
    reference_code: Optional[str] = None
    reject_reason: Optional[str] = None


_PERSIAN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩ييك٬،", "01234567890123456789ییک,,")
_CONTROL_CHARS_RE = re.compile(r"[\u200c\u200d\u200e\u200f\ufeff]")

_OTP_KEYWORDS = (
    "رمز پویا",
    "رمز دوم",
    "رمز",
    "پویا",
    "کد تایید",
    "کد تأیید",
    "کد ورود",
    "یکبار مصرف",
    "otp",
)

_NON_DEPOSIT_KEYWORDS = (
    "برداشت",
    "کسر از حساب",
    "کسر شد",
    "مبلغ کسر",
    "کسر",
    "خرید از",
    "خرید",
    "پرداخت قبض",
    "انتقال از حساب",
    "انتقال از",
    "بدهکار",
    "مانده ناکافی",
    "ناموفق",
    "لغو شد",
)

_BANK_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("بلوبانک", ("بلوبانک", "بلو", "blubank", "blu")),
    ("ویپاد", ("ویپاد", "wepod")),
    ("بانک ملت", ("ملت", "mellat")),
    ("بانک ملی", ("ملی", "melli", "bmi")),
    ("بانک سامان", ("سامان", "saman")),
    ("بانک پاسارگاد", ("پاسارگاد", "pasargad", "bpi")),
    ("بانک سپه", ("سپه", "sepah")),
    ("بانک تجارت", ("تجارت", "tejarat")),
    ("بانک صادرات", ("صادرات", "saderat", "bsi")),
    ("بانک کشاورزی", ("کشاورزی", "keshavarzi", "bki")),
    ("بانک مسکن", ("مسکن", "maskan")),
    ("بانک رفاه", ("رفاه", "refah")),
    ("بانک شهر", ("بانک شهر", "شهر", "shahr")),
    ("بانک آینده", ("آینده", "ayandeh")),
    ("بانک پارسیان", ("پارسیان", "parsian")),
    ("بانک رسالت", ("رسالت", "resalat")),
    ("بانک مهر ایران", ("مهر ایران", "مهرایران", "qmb", "mehr")),
    ("بانک اقتصاد نوین", ("اقتصاد نوین", "اقتصادنوین", "enbank")),
    ("بانک سینا", ("سینا", "sina")),
    ("بانک دی", ("بانک دی", "daybank", "day")),
    ("پست بانک", ("پست بانک", "پستبانک", "postbank")),
    ("بانک کارآفرین", ("کارآفرین", "karafarin")),
    ("بانک گردشگری", ("گردشگری", "tourism")),
    ("بانک سرمایه", ("سرمایه", "sarmayeh")),
    ("بانک ایران‌زمین", ("ایران زمین", "ایرانزمین", "ایران‌زمین", "izbank")),
    ("بانک خاورمیانه", ("خاورمیانه", "middleeast")),
)

# ReDoS-safe linear patterns (no nested quantifiers)
_NUM = r"(?P<num>[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{4,12})"
_UNIT = r"(?:\s*(?P<unit>ریال|تومان|تومن))?"

_DEPOSIT_PREFIX_RE = re.compile(
    rf"(?:واریز(?:\s+به\s+حساب)?|مبلغ\s+واریزی|بستانکار|دریافتی|نشست|اضافه\s+شد)\s*[:\-]?\s*{_NUM}{_UNIT}"
)
_AMOUNT_VERB_RE = re.compile(
    rf"{_NUM}{_UNIT}[^\n]{{0,45}}(?:واریز|نشست|اضافه\s+شد|دریافت\s+شد|بستانکار)"
)
_PLUS_PREFIX_RE = re.compile(rf"(?:^|\s)\+\s*{_NUM}{_UNIT}")
_PLUS_SUFFIX_RE = re.compile(rf"{_NUM}\s*\+{_UNIT}")
_MABLAGH_LINE_RE = re.compile(rf"مبلغ\s*[:\-]?\s*{_NUM}{_UNIT}")
_REF_CODE_RE = re.compile(r"(?:پیگیری|ارجاع|مرجع)\s*[:\-]?\s*([0-9]{4,20})")
_POSITIVE_DEPOSIT_RE = re.compile(r"(?:واریز|بستانکار|نشست|اضافه\s+شد|دریافت\s+شد|افزایش\s+موجودی)")


def normalize_sms_text(text: str) -> str:
    """Normalize Persian/Arabic digits, Arabic letters, separators, and zero-width chars."""
    if not text:
        return ""
    cleaned = _CONTROL_CHARS_RE.sub("", str(text))
    return cleaned.translate(_PERSIAN_DIGITS).strip()


def verify_bank_sms_secret(provided: str, expected: str) -> bool:
    """Constant-time comparison for Bank SMS webhook secret."""
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.strip(), expected.strip())


def is_sender_allowed(sender: str, allowed_senders_csv: str) -> bool:
    """Return True if whitelist is empty or normalized sender matches an entry."""
    raw_csv = normalize_sms_text(allowed_senders_csv or "")
    if not raw_csv:
        return True
    entries = [e.strip().lower() for e in re.split(r"[,;\n]+", raw_csv) if e.strip()]
    if not entries:
        return True
    norm_sender = normalize_sms_text(sender or "").lower()
    if not norm_sender:
        return False
    return any(norm_sender == entry or entry in norm_sender for entry in entries)


def is_auto_c2c_enabled() -> bool:
    """Return True if either self-hosted Bank SMS or Rikhtam auto C2C is enabled."""
    bank_sms = str(get_live_env("BANK_SMS_ENABLED", "false") or "").strip().lower() == "true"
    rikhtam = str(get_live_env("RIKHTAM_ENABLED", "false") or "").strip().lower() == "true"
    return bank_sms or rikhtam


def build_bank_sms_reference_id(
    uid: str,
    sender: str,
    amount_irr: int,
    normalized_text: str,
    timestamp: str = "",
) -> str:
    """Build deterministic idempotency reference ID (`BANKSMS:<20-hex>`)."""
    clean_uid = re.sub(r"[^a-zA-Z0-9_\-:.]", "", (uid or "").strip())
    if clean_uid:
        digest = hashlib.sha256(clean_uid.encode("utf-8")).hexdigest()[:20]
        return f"BANKSMS:{digest}"
    payload = f"{normalize_sms_text(sender).lower()}|{amount_irr}|{timestamp.strip() or normalized_text}"
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]
    return f"BANKSMS:{digest}"


def detect_bank_name(sender: str, normalized_text: str) -> str:
    """Detect Iranian bank name from SMS sender or body."""
    combined = f"{normalize_sms_text(sender)} {normalized_text}".lower()
    for label, keywords in _BANK_PATTERNS:
        if any(kw in combined for kw in keywords):
            return label
    return "بانک"


def _parse_int_amount(raw_num: str) -> int:
    try:
        return int(raw_num.replace(",", "").strip())
    except Exception:
        return 0


def _convert_to_irr(amount_val: int, unit_raw: Optional[str], bank_name: str, full_text: str) -> tuple[int, str]:
    unit = (unit_raw or "").strip()
    if unit in ("تومان", "تومن"):
        return amount_val * 10, "toman"
    if unit == "ریال":
        return amount_val, "irr"
    # Unitless fallback: BluBank/WePod default to Toman if تومان appears without ریال
    if bank_name in ("بلوبانک", "ویپاد") and "تومان" in full_text and "ریال" not in full_text:
        return amount_val * 10, "toman"
    return amount_val, "irr"


def parse_bank_deposit_sms(text: str, sender: str = "") -> ParsedBankSMS:
    """Parse an Iranian bank SMS and return structured deposit info or rejection reason."""
    norm = normalize_sms_text(text)
    if not norm:
        return ParsedBankSMS(is_deposit=False, reject_reason="empty_text")

    lowered = norm.lower()
    if any(kw in lowered for kw in _OTP_KEYWORDS):
        return ParsedBankSMS(is_deposit=False, reject_reason="otp_or_security_sms")

    if any(kw in lowered for kw in _NON_DEPOSIT_KEYWORDS):
        return ParsedBankSMS(is_deposit=False, reject_reason="withdrawal_or_non_deposit")

    bank_name = detect_bank_name(sender, norm)

    # Strip balance segments (even inline) and filter out balance-only lines
    _balance_seg_re = re.compile(
        r"(?:مانده|موجودی)\s*(?:حساب|فعلی|جدید|کل)?\s*[:\-]?\s*[0-9,]+\s*(?:ریال|تومان|تومن)?"
    )
    non_balance_lines = []
    for line in norm.splitlines():
        if re.search(r"^\s*(?:مانده|موجودی)\b", line):
            continue
        cleaned_line = _balance_seg_re.sub("", line).strip()
        if cleaned_line:
            non_balance_lines.append(cleaned_line)
    scan_text = "\n".join(non_balance_lines).strip()
    if not scan_text:
        return ParsedBankSMS(is_deposit=False, bank_name=bank_name, reject_reason="no_deposit_pattern")

    raw_num = ""
    raw_unit: Optional[str] = None

    m = _DEPOSIT_PREFIX_RE.search(scan_text)
    if m:
        raw_num = m.group("num")
        raw_unit = m.group("unit")
    else:
        m = _AMOUNT_VERB_RE.search(scan_text)
        if m:
            raw_num = m.group("num")
            raw_unit = m.group("unit")
        else:
            for line in non_balance_lines:
                if re.search(r"(?:حساب|کارت|شبا)", line) and "+" not in line:
                    continue
                mp = _PLUS_PREFIX_RE.search(line) or _PLUS_SUFFIX_RE.search(line)
                if mp:
                    raw_num = mp.group("num")
                    raw_unit = mp.group("unit")
                    break
            if not raw_num and _POSITIVE_DEPOSIT_RE.search(scan_text):
                mm = _MABLAGH_LINE_RE.search(scan_text)
                if mm:
                    raw_num = mm.group("num")
                    raw_unit = mm.group("unit")

    if not raw_num:
        return ParsedBankSMS(is_deposit=False, bank_name=bank_name, reject_reason="no_deposit_pattern")

    amount_val = _parse_int_amount(raw_num)
    amount_irr, unit = _convert_to_irr(amount_val, raw_unit, bank_name, norm)

    if amount_irr < 10_000:
        return ParsedBankSMS(
            is_deposit=False,
            amount_irr=amount_irr,
            amount_toman=amount_irr // 10,
            unit=unit,
            bank_name=bank_name,
            reject_reason="amount_too_small",
        )

    ref_match = _REF_CODE_RE.search(norm)
    ref_code = ref_match.group(1) if ref_match else None

    return ParsedBankSMS(
        is_deposit=True,
        amount_irr=amount_irr,
        amount_toman=amount_irr // 10,
        unit=unit,
        bank_name=bank_name,
        reference_code=ref_code,
    )
