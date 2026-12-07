"""Deterministic intent router: answers common questions without an LLM call.

The router is deliberately conservative. It only returns a context when the
latest message is a self-contained question whose intent, category and period
can all be read without ambiguity. Anything else (follow-ups, unusual phrasing,
unknown categories) returns ``None`` so the LLM extractor handles it. Precision
matters more than coverage: a wrong deterministic route produces a confident
wrong number, while an abstention only costs one provider call.
"""

import calendar
import re
from datetime import date, timedelta


MONTHS = {
    name.casefold(): index
    for index, name in enumerate(calendar.month_name)
    if name
}
MONTHS.update(
    {
        name.casefold(): index
        for index, name in enumerate(calendar.month_abbr)
        if name
    }
)
MONTHS["sept"] = 9

KNOWN_CATEGORIES = (
    "food",
    "groceries",
    "rent",
    "transport",
    "travel",
    "shopping",
    "entertainment",
    "utilities",
    "health",
    "healthcare",
    "education",
    "insurance",
    "fuel",
    "bills",
    "dining",
    "subscriptions",
)
LOAN_TYPES = ("home", "car", "personal", "education")

# Messages that refer back to earlier turns need conversation memory.
FOLLOW_UP = re.compile(
    r"\b(that|those|it|same|previous|before that|what about|and (for|on|in))\b",
    re.I,
)
HELP_QUESTION = re.compile(
    r"^\s*(what\s+(is|are|does)|how\s+(do|can|should)\s+i|how\s+to|explain|"
    r"tell\s+me\s+about|why\s+should)\b",
    re.I,
)
PERSONAL_AMOUNT = re.compile(r"\bhow\s+much\b|\bmy\s+(total|balance)\b", re.I)

_MONTH_NAMES = "|".join(sorted(MONTHS, key=len, reverse=True))
DAY_MONTH_YEAR = re.compile(
    rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_NAMES})\.?,?\s+(\d{{4}})\b", re.I
)
MONTH_YEAR = re.compile(rf"\b({_MONTH_NAMES})\.?,?\s+(\d{{4}})\b", re.I)
ISO_DATE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
YEAR_ONLY = re.compile(r"\b(?:in|during|for)\s+(\d{4})\b", re.I)


def _month_bounds(year, month):
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1).isoformat(), date(year, month, last_day).isoformat()


def _explicit_dates(text):
    found = []
    for day, month, year in DAY_MONTH_YEAR.findall(text):
        try:
            found.append(date(int(year), MONTHS[month.casefold()], int(day)))
        except ValueError:
            return None
    for value in ISO_DATE.findall(text):
        try:
            found.append(date.fromisoformat(value))
        except ValueError:
            return None
    return found


def resolve_period(text, today):
    """Return (start, end, recognised). ``recognised`` is False on ambiguity."""
    lowered = text.casefold()
    explicit = _explicit_dates(text)
    if explicit is None:
        return None, None, False
    if len(explicit) == 2:
        start, end = sorted(explicit)
        return start.isoformat(), end.isoformat(), True
    if len(explicit) == 1:
        return None, None, False

    months = MONTH_YEAR.findall(text)
    if len(months) == 1:
        month, year = months[0]
        return (*_month_bounds(int(year), MONTHS[month.casefold()]), True)
    if len(months) > 1:
        return None, None, False

    if "this month" in lowered:
        return (*_month_bounds(today.year, today.month), True)
    if "last month" in lowered or "previous month" in lowered:
        previous = today.replace(day=1) - timedelta(days=1)
        return (*_month_bounds(previous.year, previous.month), True)
    if "this year" in lowered:
        return date(today.year, 1, 1).isoformat(), date(today.year, 12, 31).isoformat(), True
    if "last year" in lowered:
        year = today.year - 1
        return date(year, 1, 1).isoformat(), date(year, 12, 31).isoformat(), True
    if "today" in lowered:
        return today.isoformat(), today.isoformat(), True

    years = YEAR_ONLY.findall(text)
    if len(years) == 1:
        year = int(years[0])
        return date(year, 1, 1).isoformat(), date(year, 12, 31).isoformat(), True

    # Relative phrases the router does not understand go to the LLM.
    if re.search(r"\b(week|quarter|yesterday|since|ago|past|last \d+)\b", lowered):
        return None, None, False
    return None, None, True


def _category(text):
    lowered = text.casefold()
    matches = [
        category
        for category in KNOWN_CATEGORIES
        if re.search(rf"\b(on|for)\s+{category}\b", lowered)
    ]
    return matches[0] if len(matches) == 1 else None


def _context(intent, category, start, end, query):
    return {
        "intent": intent,
        "category": category,
        "start_date": start,
        "end_date": end,
        "resolved_query": query,
    }


def route(messages, today=None):
    """Return a validated context for the latest message, or None to defer."""
    if not messages:
        return None
    today = today or date.today()
    text = str(messages[-1]).strip()
    if not text or len(text) > 300:
        return None
    lowered = text.casefold()

    if len(messages) > 1 and FOLLOW_UP.search(text):
        return None

    if HELP_QUESTION.search(text) and not PERSONAL_AMOUNT.search(text):
        return _context("help", None, None, None, text)

    if not PERSONAL_AMOUNT.search(text) and not re.search(
        r"\b(what|show)\b.*\bmy\b", lowered
    ):
        return None

    start, end, recognised = resolve_period(text, today)
    if not recognised:
        return None

    if re.search(r"\b(emi|loan)s?\b", lowered):
        loan_types = [kind for kind in LOAN_TYPES if re.search(rf"\b{kind}\s+loan", lowered)]
        if len(loan_types) > 1:
            return None
        return _context("loan_emi", loan_types[0] if loan_types else None, start, end, text)

    if re.search(r"\b(invest(ed|ment|ments)?|contributed|sip)\b", lowered):
        return _context("investment", None, None, None, text)

    if re.search(r"\b(save|saved|savings|balance|left over)\b", lowered):
        return _context("balance", None, start, end, text)

    if re.search(r"\b(earn|earned|income|salary|receive|received)\b", lowered):
        return _context("income", None, start, end, text)

    if re.search(r"\b(spend|spent|expense|expenses|spending)\b", lowered):
        category = _category(text)
        if category:
            return _context("category_expense", category, start, end, text)
        if re.search(r"\b(on|for)\s+\w+", lowered) and not re.search(
            r"\b(on|for)\s+(the|this|last|previous|in|from|between|\d)", lowered
        ):
            # An unrecognised category: let the LLM decide what was meant.
            return None
        return _context("expense", None, start, end, text)

    return None
