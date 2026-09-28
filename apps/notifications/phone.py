import re

MIN_DIGITS = 8
MAX_DIGITS = 15  # E.164 upper bound


def to_whatsapp_number(raw, default_country_code="971"):
    """
    Converts a free-text phone number into the format AiSensy expects:
    digits only, country code included, no '+' (e.g. "971501234567").

    Rules (tenant phones are typed by hand, so this is deliberately
    predictable rather than clever):
      * "+971 50 123 4567" / "00971501234567"  -> already international
      * "050 123 4567" (leading 0)              -> local; country code prepended
      * 11+ digits with no prefix               -> assumed to already include a country code
      * anything shorter with no prefix         -> local; country code prepended

    Returns None when the result isn't a plausible number, so the caller can
    skip (and log) instead of sending to a bad destination.
    """
    if not raw:
        return None
    raw = raw.strip()
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return None

    cc = re.sub(r"\D", "", default_country_code or "")

    if raw.startswith("+"):
        number = digits
    elif digits.startswith("00"):
        number = digits[2:]
    elif digits.startswith("0"):
        number = cc + digits.lstrip("0")
    elif len(digits) >= 11:
        number = digits
    else:
        number = cc + digits

    if not (MIN_DIGITS <= len(number) <= MAX_DIGITS):
        return None
    return number
