# The harness

![harness](assets/harness.svg)

The harness is everything around the model that makes its output safe to use. Here it is two
things:

1. `app/harness/`: the pieces shared by every model call.
2. The chat agent's middleware stack (`app/chat/agent.py`), which applies those pieces inside
   a LangChain `create_agent` loop.

## `complete()` — `app/harness/llm.py`

`complete()` is the one entry point for model calls outside the agent. It does seven things on
every call, so no caller can forget one:

1. **Budget.** `check_and_charge(user, 0)` raises `BudgetExceeded` before any work happens.
2. **Prompt.** The versioned system prompt is inserted, and its `name@version` goes on the
   span.
3. **Providers.** `providers.chain(tier)` returns the chain primary → local:
   - A transient error (429/5xx) backs off and retries the same provider.
   - A provider-level error (401–404, connection failure, timeout) trips that provider's
     breaker and moves on to the next.
4. **Timeout.** A hard per-attempt deadline (`asyncio.wait_for`).
5. **Schema.** With `response_model`, the reply must validate. On failure there is one repair
   turn that quotes the validation error, then `StructuredOutputError`.
6. **Record.** An OTel span `llm.{kind}` with `gen_ai.*` attributes, a Langfuse generation,
   Prometheus token and cost counters, an `llm_call_log` row per attempt, and the budget
   charge.
7. **Degrade.** `NoProviderAvailable` tells the caller to use its deterministic template
   path.

## Prompts — `prompts.py`, `templates/*.md`

Each template is Markdown with front matter (`name`, `version`, `description`), rendered with
`string.Template`. The templates are `chat_system`, `recommend_explain`, `rerank_score`,
`guardrail_refusal`, `json_repair` and `golden_judge`. Changing a prompt means bumping its
version, and the version shows up on every trace that used it.

## Tools — `tools.py`

```python
@typed_tool("search_catalog", SearchArgs, ToolResult)
async def search_catalog(args: SearchArgs, ctx: ToolContext) -> ToolResult: ...
```

- **Arguments.** `args_model` is a Pydantic model. A validation error is returned to the model
  as an observation, so it can correct itself, and is never raised into the loop.
- **Results.** `result_model` types the result (`ToolResult(text, course_ids)`).
- **Roles.** `allowed_roles` is checked against the caller's role.
- **Identity.** The caller comes from a `ContextVar` (`ToolContext`) set around
  `agent.ainvoke`, never from arguments the model chose.

## Budget — `budget.py`

The budget is kept in Redis under `budget:{user}:{YYYYMMDD}`, with `DAILY_TOKEN_BUDGET =
50_000`. The check happens before the call and the charge after. Cost is derived from
`MODEL_PRICES` (approximate, labelled in config). Over budget, the chat answers with
`BUDGET_REPLY` and increments `budget_rejections_total`. The budget fails open if Redis is down.

## Guardrails — `guardrails.py`

- **Input.** The length cap is 4000 characters. `INJECTION_PATTERNS` catches "ignore previous
  instructions", "reveal the system prompt", role tags, jailbreak phrases and similar. A match
  gets a refusal from the `guardrail_refusal` template.
- **PII.** Four redaction middlewares mask email, credit-card numbers, phone numbers and street addresses before the model
  sees them.
- **Output grounding.** A course title the model cites that is not in this turn's tool results
  is removed, and a grounding note is appended.

## Human approval

| Where | Mechanism |
|---|---|
| Agent writes to the learner's profile | `HumanInTheLoopMiddleware` → LangGraph `interrupt()`. The UI asks the learner to confirm, then `resume()` continues the thread from the Postgres checkpoint. |
| Outbound re-engagement email | The scheduler `enqueue`s it into `pending_approvals` (deduplicated). An admin decides at `/admin/approvals`. `decide()` takes `SELECT … FOR UPDATE`, is idempotent, and re-checks eligibility before the executor sends. |

## The chat middleware order

```
InputGuardrail → PII redaction ×4 → Budget → model call limit → tool call limit
→ ToolRetry → HumanInTheLoop → offline reply → provider fallback
→ chat_system prompt (versioned) → OutputGrounding
```

The cheap checks run first, and the expensive and external steps run last. `answer()` also
screens input and checks the budget *before* retrieval, so a refused message costs nothing.
