# AI Reliability

ArthNivo uses the LLM only to classify a question and extract an
optional category and date range, and only when cheaper layers cannot.

## Request pipeline

1. **Guardrail** (`src/agents/reliability.py`): pattern screen over the raw
   text plus normalised views (Unicode NFKC, zero-width characters removed,
   leetspeak, letters-only, decoded base64). Blocked turns never reach the
   provider.
2. **Deterministic router** (`src/agents/router.py`): self-contained questions
   with a clear intent, category and period are parsed by rules, with no
   provider call. It abstains on follow-ups, unknown categories and unusual
   date phrases. Precision is gated at 100% in CI.
3. **Context cache** (`src/llm/resilience.py`): identical extraction requests
   on the same day reuse the validated parse for one hour.
4. **Circuit breaker**: after 5 consecutive provider failures the agent stops
   calling the provider for 30 seconds and answers with the fixed
   unavailability message immediately.
5. **LLM extraction**: `openai/gpt-oss-120b` on Groq at `reasoning_effort=low`.
   The fixed instructions live in the system message so the provider can
   cache that prefix; only the last 6 user turns (500 characters each) are sent.
6. **Knowledge retrieval** (`src/rag/retriever.py`): "how do I" and "what is"
   questions are answered from a curated help base with BM25. The answer is the
   retrieved passage plus its source; below the score threshold it abstains.

AI metrics on `/metrics`: `finance_ai_route_total{route}`,
`finance_ai_llm_tokens_total{direction}`, `finance_ai_llm_latency_seconds`,
`finance_ai_llm_estimated_cost_usd_total`. The selected query is allowlisted, all
database access remains scoped to the authenticated user, and the final answer
is rendered from the verified database amount without another LLM call.

## Failure controls

- Requests are screened for common direct, privilege-escalation, secret-seeking,
  cross-user, and encoded prompt-injection patterns before provider access.
- The provider client has a 20-second timeout, two retries, and a 600-token
  output ceiling by default (reasoning tokens count toward it).
- Provider errors are logged by error class only. The user receives a fixed
  temporary-unavailability message and no database mutation occurs.
- Parsed intent, category, and dates pass through the existing allowlist and
  validation layer before any query is selected.
- Monetary answers support the stored English, Hindi, or Marathi preference and
  contain only the server-formatted verified result.

Configure the bounded provider behavior through:

```text
FINANCE_LLM_MODEL=openai/gpt-oss-120b
FINANCE_LLM_REASONING_EFFORT=low
FINANCE_LLM_TIMEOUT_SECONDS=20
FINANCE_LLM_MAX_RETRIES=2
FINANCE_LLM_MAX_TOKENS=600
```

## Evaluation

Run the deterministic gate, which needs no provider key:

```bash
python -m scripts.evaluate_finance_agent --min-score 1.0
```

The dataset covers normal finance intents, follow-up context, direct prompt
injection, privilege escalation, system-prompt extraction, encoded injection,
and credential exfiltration. The report scores query correctness; live mode
also scores context extraction, grounding, and unsafe-output leakage:

```bash
python -m scripts.evaluate_finance_agent \
  --live \
  --min-score 0.9 \
  --output artifacts/ai-evaluation.json
```

Live evaluation consumes provider quota and may vary as models change. Run it
before changing the model or prompt, while CI keeps the deterministic offline
gate stable. Add a regression case whenever a new failure mode is discovered.

Run the component gates (router, guardrail, retrieval, cost model):

```bash
python -m scripts.evaluate_ai_pipeline --output artifacts/ai-pipeline.json
```

Score the model itself on every case, with the router switched off:

```bash
python -m scripts.evaluate_finance_agent --live --bypass-router --min-score 0.9
```

## Performance gate

The standard-library load runner sends concurrent HTTP requests and reports
success count, error rate, requests per second, p50, p95, p99, and maximum
latency. CI exercises `/ready` on the built production image:

```bash
python -m scripts.load_test_api \
  --base-url http://127.0.0.1:8000 \
  --endpoint /ready \
  --requests 200 \
  --concurrency 20 \
  --max-p95-ms 500 \
  --min-rps 20 \
  --max-error-rate 0 \
  --output artifacts/performance.json
```

For an authenticated endpoint, pass `--token` through a protected shell
variable and keep generated reports out of source control if they could contain
deployment metadata. Avoid exceeding the configured API rate limit when
choosing the request count.

## Remaining limitations

Pattern matching cannot detect every prompt-injection variation. Reliability
therefore depends on layered controls: least-privilege tools, user-scoped data,
structured and validated model output, deterministic final answers, monitoring,
and continuously expanded adversarial tests. The offline gate does not measure
provider availability or semantic drift; scheduled live evaluation is still an
operational responsibility.
