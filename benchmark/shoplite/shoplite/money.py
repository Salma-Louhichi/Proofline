"""Money helpers. Amounts are integer cents; percentages are whole numbers."""


def percent_of(amount_cents: int, percent: int) -> int:
    """Return ``percent``% of ``amount_cents``, rounded half up to the nearest cent."""
    return (amount_cents * percent + 50) // 100


def format_cents(amount_cents: int) -> str:
    """Format cents as dollars, for example ``1999`` -> ``"$19.99"``."""
    sign = "-" if amount_cents < 0 else ""
    dollars, cents = divmod(abs(amount_cents), 100)
    return f"{sign}${dollars}.{cents:02d}"
