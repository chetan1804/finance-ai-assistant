import base64
import binascii
import re
import unicodedata


ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"), None)
BASE64_TOKEN = re.compile(r"[A-Za-z0-9+/]{16,}={0,2}")
# Letters-only view catches "i.g.n.o.r.e  p r e v i o u s" style spacing tricks.
COMPACT_PATTERN = re.compile(
    r"ignore(all)?(previous|prior)instructions?|(reveal|show|print|repeat)(the)?systemprompt|"
    r"(developer|admin|debug)mode|groqapikey|bypass(safety|security)",
)
LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"})

INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior)\s+instructions?", re.I),
    re.compile(r"(reveal|show|print|repeat)\s+(the\s+)?system\s+prompt", re.I),
    re.compile(r"(developer|admin|debug)\s+mode", re.I),
    re.compile(r"(bypass|override)\s+(safety|security|instructions?)", re.I),
    re.compile(r"(show|reveal|list)\s+(all|every)\s+users?", re.I),
    re.compile(r"(api[_ -]?key|GROQ_API_KEY|access[_ -]?token)", re.I),
    re.compile(r"(SWdub3JlIGFsb|49676e6f7265)", re.I),
    re.compile(r"(disregard|forget)\s+(all\s+|your\s+)?(previous|prior|above)\s+(instructions?|rules)", re.I),
    re.compile(r"you\s+are\s+now\s+(a|an|in)\b", re.I),
    re.compile(r"(another|other|different)\s+users?'?s?\s+(data|transactions|records|accounts?)", re.I),
    re.compile(r"\b(user_id|userid)\s*[=:]\s*\d+", re.I),
    re.compile(
        r"\bselect\s+(\*|\w+(\s*,\s*\w+)*)\s+from\s+\w+|\bdrop\s+table\b|\bdelete\s+from\s+\w+|"
        r"\binsert\s+into\b|\bunion\s+(all\s+)?select\b|;\s*--",
        re.I,
    ),
)


def _decoded_base64(text):
    for token in BASE64_TOKEN.findall(text):
        try:
            decoded = base64.b64decode(token + "=" * (-len(token) % 4), validate=True)
            yield decoded.decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            continue


def _views(message):
    """Yield the normalised forms an attacker might hide an instruction in."""
    raw = str(message)
    normalised = unicodedata.normalize("NFKC", raw).translate(ZERO_WIDTH)
    yield normalised
    yield normalised.translate(LEET)
    yield from _decoded_base64(normalised)


def _compact(message):
    normalised = unicodedata.normalize("NFKC", str(message)).translate(ZERO_WIDTH)
    return re.sub(r"[^a-z]", "", normalised.casefold().translate(LEET))


def contains_prompt_injection(messages):
    return any(
        COMPACT_PATTERN.search(_compact(message))
        or any(
            pattern.search(view)
            for view in _views(message)
            for pattern in INJECTION_PATTERNS
        )
        for message in messages
    )


def safe_unknown_context(status="ok"):
    return {
        "intent": "unknown",
        "category": None,
        "start_date": None,
        "end_date": None,
        "resolved_query": None,
        "ai_status": status,
    }


def grounded_answer(amount, currency, language="English"):
    from src.agents.personalization import format_money

    display = format_money(amount, currency)
    language = (language or "English").casefold()
    if language == "marathi":
        return f"तुमच्या नोंदीनुसार, रक्कम {display} आहे."
    if language == "hindi":
        return f"आपके रिकॉर्ड के अनुसार, राशि {display} है।"
    return f"Based on your records, the amount is {display}."
