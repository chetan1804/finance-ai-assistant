import os
from dataclasses import dataclass

from dotenv import load_dotenv
from langchain_groq import ChatGroq


load_dotenv()


@dataclass(frozen=True)
class LLMSettings:
    model: str
    timeout_seconds: float
    max_retries: int
    max_tokens: int
    reasoning_effort: str | None = None


def _number(name, default, cast, minimum, maximum):
    value = os.getenv(name)
    try:
        parsed = cast(value) if value is not None else default
    except (TypeError, ValueError) as error:
        raise RuntimeError(f"{name} must be a number.") from error
    if parsed < minimum or parsed > maximum:
        raise RuntimeError(f"{name} must be between {minimum} and {maximum}.")
    return parsed


DEFAULT_MODEL = "openai/gpt-oss-120b"
REASONING_EFFORTS = {"low", "medium", "high", "none"}


def _reasoning_effort(model):
    """gpt-oss models reason before answering; a 5-line parse needs very little."""
    configured = os.getenv("FINANCE_LLM_REASONING_EFFORT", "").strip().lower()
    if configured:
        if configured not in REASONING_EFFORTS:
            raise RuntimeError(
                "FINANCE_LLM_REASONING_EFFORT must be low, medium, high or none."
            )
        return None if configured == "none" else configured
    return "low" if model.startswith("openai/gpt-oss") else None


def get_llm_settings():
    model = os.getenv("FINANCE_LLM_MODEL", DEFAULT_MODEL).strip()
    if not model or len(model) > 100:
        raise RuntimeError("FINANCE_LLM_MODEL must contain 1 to 100 characters.")
    return LLMSettings(
        model=model,
        timeout_seconds=_number("FINANCE_LLM_TIMEOUT_SECONDS", 20.0, float, 1, 120),
        max_retries=_number("FINANCE_LLM_MAX_RETRIES", 2, int, 0, 5),
        max_tokens=_number("FINANCE_LLM_MAX_TOKENS", 600, int, 50, 4000),
        reasoning_effort=_reasoning_effort(model),
    )


def get_llm():
    api_key = os.getenv("GROQ_API_KEY")

    if not api_key:
        raise ValueError(
            "GROQ_API_KEY is not configured."
        )

    settings = get_llm_settings()
    options = {}
    if settings.reasoning_effort:
        options["reasoning_effort"] = settings.reasoning_effort
    return ChatGroq(
        api_key=api_key,
        model=settings.model,
        temperature=0,
        timeout=settings.timeout_seconds,
        max_retries=settings.max_retries,
        max_tokens=settings.max_tokens,
        **options,
    )
