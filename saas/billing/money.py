"""How a price per minute is written, everywhere it appears: /pricing, the home page and the app's billing page.

One credit is one minute of source video, so a pack's or a plan's price per minute is its price divided by its
credits. That is rarely a whole number of paise (₹99 for 250 minutes is 39.6), and three places used to round it
three ways (₹0.396 on /pricing, ₹0.40 in the app). The rule: round to the currency's minor unit, half up, and always
show both decimals. The site renders the string on the server and the app's catalog sends it ready-made
(public_catalog's packs[].per_minute), so a browser's locale never formats it differently.

No imports on purpose: the marketing site's export reads this without the database layer.
"""
from __future__ import annotations

SYMBOLS = {"USD": "$", "INR": "₹", "EUR": "€", "GBP": "£"}
ZERO_DECIMAL = {"JPY", "KRW", "VND"}
SUB_CENT = {"USD", "EUR", "GBP"}  # a minute is priced to a hundredth of a cent


def per_minute_minor(amount_minor: int, credits: int) -> int:
    """One credit's price in whole minor units, rounded half up: 9900 paise / 250 credits -> 40."""
    credits = max(1, int(credits))
    return (2 * int(amount_minor) + credits) // (2 * credits)


def format_per_minute(amount_minor: int, credits: int, currency: str) -> str:
    """'₹0.40', '$0.0072', 'SEK 1.20': a price per minute to two decimals (whole units for a zero-decimal currency),
    four for a dollar, euro or pound minute under one whole unit, which costs less than a cent ($1.79 / 250 is not
    '$0.01')."""
    cur = (currency or "").upper()
    symbol = SYMBOLS.get(cur, f"{cur} ")
    if cur in SUB_CENT and int(amount_minor) < 100 * max(1, int(credits)):  # under one dollar a minute
        hundredths = per_minute_minor(int(amount_minor) * 100, credits)
        major, frac = divmod(hundredths, 10000)
        return f"{symbol}{major:,}.{frac:04d}"
    minor = per_minute_minor(amount_minor, credits)
    if cur in ZERO_DECIMAL:
        return f"{symbol}{minor:,}"
    major, cents = divmod(minor, 100)
    return f"{symbol}{major:,}.{cents:02d}"
