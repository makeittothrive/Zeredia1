from decimal import ROUND_HALF_UP, Decimal


def round_money(value):
    """
    Whole-number money, rounded half-up (0.5 -> 1). This is the same rule
    the frontend applies when it displays amounts (Math.round), so what the
    backend bills / treats as "settled" always matches what people see on
    screen.
    """
    if not isinstance(value, Decimal):
        value = Decimal(str(value or 0))
    rounded = value.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    # Avoid a "-0" (e.g. from rounding -0.33), which would print as "-0.00".
    return rounded if rounded != 0 else Decimal("0")
