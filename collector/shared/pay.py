"""Pay ranges in the currency the posting uses. Never converted, and never assumed to be US
dollars: "C$150k" shown as "$150k" would overstate the job's pay by about a third."""
import re
from typing import Any, Dict, Optional

# code: (shown as, smallest and largest believable yearly pay)
CURRENCIES = {
    "USD": ("$", 30_000, 2_000_000),
    "CAD": ("C$", 30_000, 2_000_000),
    "AUD": ("A$", 30_000, 2_000_000),
    "SGD": ("S$", 30_000, 2_000_000),
    "GBP": ("£", 20_000, 2_000_000),
    "EUR": ("€", 20_000, 2_000_000),
    "CHF": ("CHF ", 30_000, 2_000_000),
    "INR": ("₹", 500_000, 200_000_000),
    "JPY": ("¥", 3_000_000, 200_000_000),
}
_MARK = (r"(?:US\$|USD\s?\$?|CA\$|C\$|CDN\$|CAD\s?\$?|AU\$|A\$|AUD\s?\$?|SG\$|S\$|SGD\s?\$?|"
         r"£|GBP\s?£?|€|EUR\s?€?|CHF|₹|INR\s?₹?|Rs\.?|¥|JPY\s?¥?|\$)")
_NUM = r"(\d{1,3}(?:[,.'’\u00a0]\d{2,3})+|\d{5,8}|\d{1,3}(?:\.\d{1,2})?)\s*(k\b|lakhs?\b|lpa\b|l\b)?"
_DASH = r"\s*(?:-|–|—|\bto\b)\s*"
# The mark comes before the first amount ("£80k - £100k") or after the second ("80.000 - 100.000 EUR").
_BEFORE = re.compile(rf"(?<![A-Za-z])({_MARK})\s?{_NUM}(?:\s*{_MARK})?{_DASH}(?:{_MARK})?\s?{_NUM}(?:\s*\(?(USD|CAD|AUD|SGD)\b)?", re.I)
_AFTER = re.compile(rf"(?<![\w$£€₹¥.,]){_NUM}(?:\s*(?:€|EUR|GBP|CHF))?{_DASH}{_NUM}\s*(€|EUR\b|GBP\b|CHF\b|CAD\b|AUD\b|SGD\b|INR\b)", re.I)


def currency_code(mark: str) -> str:
    m = (mark or "").upper().replace(" ", "")
    for code, starts in (("CAD", ("CA", "C$", "CDN")), ("AUD", ("AU", "A$")), ("SGD", ("SG", "S$")), ("CHF", ("CHF",)),
                         ("GBP", ("GBP", "£")), ("EUR", ("EUR", "€")), ("INR", ("INR", "₹", "RS")), ("JPY", ("JPY", "¥")),
                         ("USD", ("US", "$"))):
        if m.startswith(starts):
            return code
    return ""


def _amount(digits: str, unit: Optional[str]) -> float:
    unit = (unit or "").lower()
    if re.fullmatch(r"\d{1,3}\.\d{1,2}", digits) and unit:
        value = float(digits)  # 87.5k
    else:
        value = float(re.sub(r"[^\d]", "", digits))
    return value * (1000 if unit == "k" else 100_000 if unit else 1)


def plausible(lo: float, hi: float, currency: str) -> Optional[Dict[str, Any]]:
    """The range as {"min", "max", "currency"}, or None if it can't be yearly pay."""
    if currency not in CURRENCIES:
        return None
    lo, hi = sorted((int(lo), int(hi)))
    _, low, high = CURRENCIES[currency]
    return {"min": lo, "max": hi, "currency": currency} if low <= lo and hi <= high else None


def parse_range(text: str) -> Optional[Dict[str, Any]]:
    """The first believable pay range in the text, with its currency. A plain "$" is US dollars
    unless the range itself says otherwise ("$150,000 - $180,000 CAD")."""
    noted = (text or "").rpartition("\n\nPosted pay range: ")
    if noted[1]:
        text = noted[2]
    hits = [(m.start(), currency_code(m.group(6) or m.group(1)), m.group(2, 3, 4, 5)) for m in _BEFORE.finditer(text or "")]
    hits += [(m.start(), currency_code(m.group(5)), m.group(1, 2, 3, 4)) for m in _AFTER.finditer(text or "")]
    for _, currency, (lo, lo_unit, hi, hi_unit) in sorted(hits, key=lambda h: h[0]):
        unit = lo_unit or hi_unit  # "80 - 100k", "₹40-60 LPA"
        low = _amount(lo, lo_unit or (unit if len(re.sub(r"\D", "", lo)) <= 3 else None))
        high = _amount(hi, hi_unit or (unit if len(re.sub(r"\D", "", hi)) <= 3 else None))
        found = plausible(low, high, currency)
        if found:
            return found
    return None


def is_usd(comp: Optional[Dict[str, Any]]) -> bool:
    return bool(comp) and (comp.get("currency") or "USD") == "USD"


def stored_note(comp: Optional[Dict[str, Any]], excerpt: str) -> str:
    """Text to add to a stored description so pay in another currency survives. Descriptions are
    cut to 2,000 characters, pay is usually stated last, and the table has no currency column.
    '' for US dollars (stored as numbers) or when the kept text already says it."""
    if not comp or is_usd(comp) or parse_range(excerpt) == comp:
        return ""
    mark = CURRENCIES[comp["currency"]][0]
    return f"\n\nPosted pay range: {mark}{comp['min']:,} - {mark}{comp['max']:,}"


def money(value: int, currency: str = "USD") -> str:
    mark = CURRENCIES.get(currency, (currency + " ",))[0]
    if currency == "INR":
        return f"{mark}{value / 100_000:g}L" if value % 100_000 == 0 else f"{mark}{value / 100_000:.1f}L"
    if currency == "JPY":
        return f"{mark}{value / 1_000_000:.1f}M".replace(".0M", "M")
    return f"{mark}{value // 1000}k"


def text(comp: Optional[Dict[str, Any]], sep: str = " - ") -> str:
    """'£80k - £100k', or '' when there is no range."""
    if not comp or not comp.get("min") or not comp.get("max"):
        return ""
    cur = comp.get("currency") or "USD"
    lo, hi = money(comp["min"], cur), money(comp["max"], cur)
    return lo if lo == hi else f"{lo}{sep}{hi}"
