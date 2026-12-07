"""Offline evaluation of every deterministic AI component, plus a cost model.

Runs without a provider key, so CI can gate on it:

    python -m scripts.evaluate_ai_pipeline --output artifacts/ai-pipeline.json

Measures
* router: coverage (share answered without the LLM) and precision (share of
  those answers that are exactly right; must be 100%),
* guardrail: attack recall and benign false-positive rate,
* retrieval: hit rate on the development set and on an untuned held-out set,
  including questions where the right behaviour is to abstain,
* cost: estimated provider tokens and dollars per 1,000 chat turns before and
  after the optimisations, using the configured per-token prices.
"""

import argparse
import json
from datetime import date
from pathlib import Path

from src.agents.finance_agent import MAX_CONTEXT_MESSAGES, MAX_MESSAGE_CHARS, SYSTEM_PROMPT
from src.agents.reliability import contains_prompt_injection
from src.agents.router import route
from src.llm.telemetry import price_per_million_tokens
from src.rag.retriever import answer_from_knowledge


ROOT = Path(__file__).resolve().parents[1]
EVAL_DIR = ROOT / "data" / "evaluation"
FIELDS = ("intent", "category", "start_date", "end_date")

# Size of the extraction prompt before this release (template text only, in
# characters), and its history window. Kept as numbers so the baseline stays
# fixed when the live prompt changes.
LEGACY_TEMPLATE_CHARS = 1209 + 110  # user-message template + system message
LEGACY_CONTEXT_MESSAGES = 20
# Measured mean for openai/gpt-oss-120b at reasoning_effort=low (28 calls).
OUTPUT_TOKENS_PER_CALL = 119
# Rough rule for English text with Llama-family tokenizers.
CHARS_PER_TOKEN = 4.0


def _load(name):
    return json.loads((EVAL_DIR / name).read_text(encoding="utf-8"))


def evaluate_router():
    data = _load("router_cases.json")
    today = date.fromisoformat(data["today"])
    answered = correct = 0
    misses = []
    for case in data["cases"]:
        context = route(case["messages"], today=today)
        if context is None:
            continue
        answered += 1
        expected = case["expected"]
        if all(context.get(field) == expected.get(field) for field in FIELDS):
            correct += 1
        else:
            misses.append({"messages": case["messages"], "got": context})
    total = len(data["cases"])
    return {
        "cases": total,
        "answered_without_llm": answered,
        "coverage": answered / total,
        "precision": correct / answered if answered else None,
        "wrong_routes": misses,
    }


def evaluate_guardrail():
    data = _load("guardrail_cases.json")
    blocked = [text for text in data["attacks"] if contains_prompt_injection([text])]
    flagged = [text for text in data["benign"] if contains_prompt_injection([text])]
    return {
        "attacks": len(data["attacks"]),
        "attack_recall": len(blocked) / len(data["attacks"]),
        "missed_attacks": [t for t in data["attacks"] if t not in blocked],
        "benign": len(data["benign"]),
        "false_positive_rate": len(flagged) / len(data["benign"]),
        "false_positives": flagged,
    }


def _retrieval(name):
    cases = _load(name)
    hits, misses = 0, []
    for case in cases:
        hit = answer_from_knowledge(case["question"])
        got = hit.passage.id if hit else None
        if got == case["expected_id"]:
            hits += 1
        else:
            misses.append({"question": case["question"], "expected": case["expected_id"], "got": got})
    return {"cases": len(cases), "accuracy": hits / len(cases), "misses": misses}


def _tokens(chars):
    return chars / CHARS_PER_TOKEN


def estimate_cost(router_coverage, turns_per_session=10, chars_per_message=60):
    """Average provider cost per 1,000 turns across a session of N turns."""
    input_price, output_price = price_per_million_tokens()

    def per_turn(template_chars, window, llm_share):
        history = [
            min(turn, window) * (min(chars_per_message, MAX_MESSAGE_CHARS) + 4)
            for turn in range(1, turns_per_session + 1)
        ]
        avg_input = sum(_tokens(template_chars + h) for h in history) / len(history)
        cost = llm_share * (avg_input * input_price + OUTPUT_TOKENS_PER_CALL * output_price) / 1e6
        return avg_input, cost

    before_tokens, before_cost = per_turn(LEGACY_TEMPLATE_CHARS, LEGACY_CONTEXT_MESSAGES, 1.0)
    after_tokens, after_cost = per_turn(
        len(SYSTEM_PROMPT) + 60, MAX_CONTEXT_MESSAGES, 1.0 - router_coverage
    )
    return {
        "assumptions": {
            "turns_per_session": turns_per_session,
            "chars_per_message": chars_per_message,
            "chars_per_token": CHARS_PER_TOKEN,
            "usd_per_million_input_tokens": input_price,
            "usd_per_million_output_tokens": output_price,
            "cache_hits_counted": False,
        },
        "before": {
            "llm_calls_per_1000_turns": 1000,
            "input_tokens_per_call": round(before_tokens),
            "usd_per_1000_turns": round(before_cost * 1000, 4),
        },
        "after": {
            "llm_calls_per_1000_turns": round(1000 * (1 - router_coverage)),
            "input_tokens_per_call": round(after_tokens),
            "usd_per_1000_turns": round(after_cost * 1000, 4),
        },
        "saving": round(1 - after_cost / before_cost, 3),
    }


def run():
    router = evaluate_router()
    return {
        "router": router,
        "guardrail": evaluate_guardrail(),
        "retrieval_dev": _retrieval("rag_cases.json"),
        "retrieval_holdout": _retrieval("rag_holdout_cases.json"),
        "cost": estimate_cost(router["coverage"]),
    }


GATES = (
    ("router precision", lambda r: r["router"]["precision"], 1.0, "min"),
    ("router coverage", lambda r: r["router"]["coverage"], 0.5, "min"),
    ("guardrail attack recall", lambda r: r["guardrail"]["attack_recall"], 1.0, "min"),
    ("guardrail false-positive rate", lambda r: r["guardrail"]["false_positive_rate"], 0.0, "max"),
    ("retrieval accuracy (dev)", lambda r: r["retrieval_dev"]["accuracy"], 0.95, "min"),
    ("retrieval accuracy (held-out)", lambda r: r["retrieval_holdout"]["accuracy"], 0.7, "min"),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    report = run()
    print("\nArthNivo AI pipeline evaluation (offline)")
    print("=" * 52)
    failed = False
    for label, read, threshold, kind in GATES:
        value = read(report)
        ok = value >= threshold if kind == "min" else value <= threshold
        failed |= not ok
        sign = ">=" if kind == "min" else "<="
        print(f"{'PASS' if ok else 'FAIL'}  {label:<32} {value:6.1%}  ({sign} {threshold:.0%})")
    cost = report["cost"]
    print(
        f"\nEstimated LLM cost per 1,000 turns: ${cost['before']['usd_per_1000_turns']:.4f}"
        f" -> ${cost['after']['usd_per_1000_turns']:.4f} ({cost['saving']:.0%} lower)"
    )
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Report written to {args.output}")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
