# Learning with RelayAI

Use this guide with the code open. Each section explains one idea, shows where RelayAI uses it,
and ends with a question. Try to answer each question before reading the code.

**Suggested order:** run the demo scenarios, read sections 1 to 10, do the exercises, then
practice the interview questions aloud.

## Follow one request

1. [`main.py`](relayai/main.py): `create_chat_completion` creates a request ID and starts a timer.
2. `Gateway.complete_chat` authenticates the caller, checks the rate limit, reads the body, and
   validates it.
3. [`router.py`](relayai/router.py): `Router.route` chooses an allowed provider and model.
4. `_call_with_retries` calls the adapter and decides whether to retry. `route` decides whether to
   fail over.
5. The adapter returns a `ProviderResult` or raises a `ProviderError`.
6. `create_chat_completion` saves the metadata, then returns a response or a safe error.

`RouteTrace` is filled in as the router works. This means a failed request can still be recorded
with its provider, retries, and failover.

## 1. REST APIs

A REST-style API uses HTTP methods, paths, and status codes. `GET` reads data without changing it.
`POST` can create something or start work. RelayAI uses `POST` for chat because each call can cost
money.

The status code should tell the caller who needs to act:

| Status | Meaning in RelayAI | Who needs to act |
|---|---|---|
| 400 | Malformed JSON or a blocked `Host` header | Caller |
| 401 | Missing or incorrect RelayAI key | Caller |
| 403 | Provider, model, or scenario isn't allowed | Caller or operator |
| 413 | Request body is too large | Caller |
| 422 | Valid JSON that breaks the request rules | Caller |
| 429 | RelayAI's own limit was reached | Caller should wait |
| 500 | RelayAI had an unexpected error | Operator |
| 502, 503, 504 | A provider call failed | Operator, or the caller can try later |

If a *provider* rejects RelayAI's key, the caller gets a 502, not a 401. The caller's key is fine,
so a 401 would send them looking for the wrong problem.

**Think about it:** Why does RelayAI return 503, not 429, when the *provider* limits its requests?

## 2. Asynchronous HTTP requests

AI calls spend most of their time waiting. With `await`, the server can work on other requests
during that wait. This is concurrency. It doesn't make one request faster or speed up
CPU-intensive work.

Blocking code inside an `async` function holds up every other request on that event loop. Python's
`sqlite3` blocks, so RelayAI saves records with `asyncio.to_thread`. FastAPI automatically runs the
metrics endpoints in worker threads because they use plain `def`.

RelayAI shares one `httpx.AsyncClient` so it can reuse connections. It closes the client when the
app shuts down.

**Think about it:** What would happen to other requests if the mock provider called
`time.sleep(5)`?

## 3. Provider adapters

An adapter translates between RelayAI's format and a provider's format. The router knows only the
`Provider` protocol in [`base.py`](relayai/providers/base.py), so it has no OpenAI-specific or
Anthropic-specific code.

| | OpenAI | Anthropic |
|---|---|---|
| Authentication | `Authorization: Bearer` | `x-api-key` and `anthropic-version` |
| System message | Stays in `messages` | Separate `system` field |
| Output limit | `max_completion_tokens` | `max_tokens` |
| Reply text | `choices[0].message.content` | All `text` blocks, joined |
| Input tokens | `prompt_tokens` | `input_tokens` |
| Refusal | `refusal` field, or a `content_filter` finish reason | `stop_reason: "refusal"` |

Both providers can return a refusal with HTTP 200. **A successful HTTP response doesn't always mean
the model answered the question.**

Missing data also matters. `None` means "unknown", while `0` means "measured as zero". Replacing
missing usage with zero would make the metrics wrong.

**Think about it:** Why do the adapters read the JSON themselves instead of returning it to the
caller unchanged?

## 4. Timeouts and retries

Without a timeout, one stuck provider can hold requests open indefinitely. HTTPX applies its
timeout to each network operation, so a response that arrives slowly, piece by piece, can take
longer than the limit. RelayAI also wraps each attempt in `asyncio.timeout` to limit its total
time.

Before retrying, ask two questions:

1. **Could trying again help?** It might after a 503. It won't fix an invalid key.
2. **Could the first request have worked?** If so, trying again may repeat its cost or effects.

| Failure | What you know | Default |
|---|---|---|
| Couldn't connect | The provider didn't receive the request | Retry |
| Provider returned 503 | The provider reported a failure | Retry |
| No response before the timeout | **The result is unknown, and it may have been billed** | Don't retry |
| Provider returned 401 | The key or its permissions need fixing | Don't retry |

**Backoff** waits longer after each failure, which gives the provider time to recover. **Jitter**
randomizes the wait so clients don't all retry together. RelayAI doubles its base delay up to a
maximum, then waits between 50% and 100% of that time. `max_retries=2` means up to **three**
attempts per provider.

An **idempotency key** lets a service recognize a repeated request and avoid doing the work twice.
It works only if the service supports it. Adding a header the service ignores doesn't help.

**Think about it:** With the default settings and an authorized fallback, how many provider calls
can one request make if every call returns 503?

## 5. Failover strategies

A retry uses the same provider. Failover uses a different one.

- **Active-passive:** use the fallback only after the primary fails. RelayAI does this.
- **Active-active:** share traffic between providers all the time.
- **Hedging:** send a second request if the first is slow, then use the first answer. This can be
  faster but costs more.
- **Circuit breaker:** stop calling a failing provider for a while, then test whether it has
  recovered. RelayAI doesn't include one.

With AI, failover can also change the answer, the cost, and **which company receives the data**.
That makes it a privacy decision as well as a reliability one. RelayAI therefore needs both a
fallback provider and a separate authorization setting. It also prevents failover between mock and
real providers, because a fake answer is worse than a clear error.

**Think about it:** Why doesn't RelayAI fail over when the primary rejects its API key?

## 6. Authentication

**Authentication** checks who is calling. **Authorization** checks what they can do. RelayAI uses
separate keys for separate jobs:

| Key | Who uses it | What it allows |
|---|---|---|
| Gateway key | Client applications | Chat requests |
| Admin key | The operator | Metrics, settings, and health checks |
| Provider key | RelayAI only | Calls to that AI provider |

If a client application leaks its gateway key, the provider key is still safe. You can replace the
gateway key without changing your provider account.

Other details to find in the code:

- `hmac.compare_digest` avoids revealing, through response times, how much of a key is correct.
- Pydantic's `SecretStr` hides secrets when settings are printed. It **doesn't** encrypt them.
- `hide_input_in_errors` keeps rejected settings out of startup errors.
- FastAPI normally parses a declared JSON body before it runs authentication dependencies. RelayAI
  reads the body manually, so unauthenticated callers can't make it parse their input.

**Think about it:** Why is there a separate, IP-based limit for failed sign-ins?

## 7. Rate limiting

Rate limiting protects availability and spending. Common methods include:

- **Fixed window:** count requests in each period. It's simple, but allows bursts where two
  periods meet.
- **Sliding window log:** store recent timestamps and remove the old ones. It's accurate but uses
  more memory. RelayAI does this.
- **Token bucket:** refill capacity at a steady rate. It handles short bursts well.

RelayAI returns 429 with `Retry-After` when a limit is reached. Its limits are in memory, so four
gateway processes could together allow four times the configured limit. Fixing that requires
shared storage.

`RateLimiter` accepts a `clock`, so its tests can move time forward instead of waiting. Retry tests
replace `sleep` for the same reason. This is **dependency injection**.

**Think about it:** `check` contains no `await`. Why does that matter when many requests share one
event loop?

## 8. SQLite

SQLite is a database stored in a local file, with no separate server. It suits one small service.
It allows many readers but only one writer at a time.

Look for these details in [`store.py`](relayai/store.py):

- **Parameters** such as `:source` keep values separate from SQL, which prevents SQL injection.
- **WAL mode** lets people read data while a record is being saved.
- **Transactions** save all of a change or none of it. The metrics queries share one read
  transaction, so their totals describe the same data.
- **`with connection` doesn't close the connection.** It only commits or rolls back. `closing(...)`
  closes it.
- **SQL skips `NULL` in totals.** `SUM` returns `NULL` when there are no known values, so the
  dashboard can show "Not reported" instead of zero.

Average latency excludes requests that never reached a provider. Including fast 401 errors would
make the providers look faster than they are.

**Think about it:** What would you measure before replacing SQLite with PostgreSQL?

## 9. Structured logging

Structured logs use named fields, so you can search them without parsing sentences. A shortened
example:

```json
{"level": "WARNING", "message": "provider attempt failed", "provider": "mock", "attempt": 1, "category": "upstream_unavailable"}
```

Logs are often copied to other systems, so protect them in this order:

1. **Don't log sensitive data.** RelayAI logs only selected metadata.
2. **Watch for indirect leaks.** Exception messages can contain user input, so RelayAI logs only
   the exception type and code locations.
3. **Redact what's left.** Patterns catch some mistakes but can't recognize everything.

The final log entry for each request includes its `request_id`. The "provider attempt failed"
entries don't. You'll fix that in exercise 5.

**Think about it:** Why would logging "just the first 100 characters" of a prompt still be unsafe?

## 10. API troubleshooting

Work from the caller toward the provider:

1. **Is the gateway running?** Try `GET /health`.
2. **Who returned the error?** Check `error.code`. Codes that start with `upstream_` come from a
   provider call. `all_providers_unavailable` means both providers failed.
3. **Find the request.** Match its `request_id` in the logs or the dashboard's recent requests.
4. **Check the routing.** Look at the provider, retries, failover, and latency.
5. **Change one thing,** send the request again, and compare the results.

| What you see | Likely cause | What to check |
|---|---|---|
| RelayAI won't start | A missing or unsafe setting | The startup error names the problem |
| 400 "Invalid host header" | The hostname isn't allowed | `RELAY_ALLOWED_HOSTS` |
| 401 | Wrong key, or missing `Bearer ` | Use the gateway key for chat and the admin key for admin endpoints |
| 403 `model_not_allowed` | The model isn't allowed for that provider | `RELAY_MODEL_ALLOWLIST` |
| 502 `upstream_auth_failed` | The provider rejected its key or access | Provider key and account permissions |
| 502 `upstream_rejected_request` | The provider didn't accept the model or request | Model access and the provider's current API docs |
| 504 `upstream_timeout` | The provider took too long | Timeout, output limit, and provider status. Check billing before resending. |
| No text, and `finish_reason` is `length` | The output limit was reached, possibly by reasoning | Increase `max_tokens` |

## Practical exercises

Before you start, save a working version in Git so you can compare or undo your changes. For each
exercise:

1. Write down what you expect to happen.
2. Write a test that fails.
3. Make the smallest change that passes it.
4. Run `uv run pytest` and `uv run ruff check .`.

There are no solutions here on purpose. Try each exercise on your own before asking for help.

### Modify

**1. Add a scenario (easy).** Add one where the primary fails twice, then works. Predict the retry
count first.
*Done when:* the demo command and dashboard both run it, and the tests pass. One dashboard test
checks totals for all the scenarios. Work out its new values before you change it.

**2. Add a filter (easy).** Let `GET /v1/admin/requests` filter by `error_category`.
*Done when:* it works alongside `source`, uses a SQL parameter, and has tests for a match and for
no matches.

**3. Add p95 latency (medium).** Averages hide slow requests. Add the 95th percentile to the
metrics and dashboard.
*Done when:* tests cover zero, one, and 20 requests, and you can explain which calculation method
you chose. Leave out requests that never reached a provider.

**4. Add a total time limit (medium).** Currently, only individual attempts are timed. Add a limit
for the whole request, including backoff and failover.
*Done when:* a test shows that RelayAI won't start a retry it doesn't have time for. Decide which
error to return, and explain why.

**5. Trace every attempt (medium).** Add `request_id` to each "provider attempt failed" log entry.
*Done when:* a test links a failed attempt to its final log entry. Compare passing the ID as an
argument with using `contextvars`, then explain your choice.

**6. Record every attempt (hard).** Add a table with one row for each provider attempt.
*Done when:* the dashboard shows failures for the primary even when the fallback succeeds. Existing
databases must keep working, and no prompt text can be stored.

**7. Add a circuit breaker (hard).** After a set number of failures in a row, skip that provider
for a while. Then allow one test request.
*Done when:* tests with a fake clock cover the closed, open, and half-open states. Skipping the
primary must not bypass failover authorization.

### Debug

Make each change below yourself. First, predict which tests will fail. Then run the tests, use the
results to explain the problem, and undo the change. If nothing fails, you've found a gap in the
tests, so write a test that catches the problem.

**8. Retry mistake.** In `errors.py`, add `UPSTREAM_AUTH_FAILED` to `RETRYABLE_CATEGORIES`. Why
does this also affect failover? What would it mean for users and for the provider?

**9. Unauthorized failover.** In `config.py`, make `authorized_fallback` always return
`self.fallback_provider`. Which tests fail? Describe the privacy incident this could cause.

**10. Made-up data.** In `openai.py`, use `usage.get("prompt_tokens", 0)`. Do any tests fail? Think
about a response where `usage` exists but `prompt_tokens` is missing.

**11. Privacy leak.** In `parse_chat_request`, set `include_input=True`. Do any tests fail? Trace
where the input goes, and decide whether a caller could see it. Then find the change to
`describe_issues` that would expose it.

**12. Blocked server.** Add `time.sleep(2)` to the start of `MockProvider.complete`. Send five
requests at once and time them. Replace it with `await asyncio.sleep(2)` and compare. Explain the
difference, including what happens to `/health` in each case.

**13. Wrong average.** In `SUMMARY_SQL`, remove the `FILTER` from `avg_latency_ms`. Run the invalid
key scenario several times, then explain how the dashboard becomes misleading.

### Investigate

**14. Trace a failure.** Run `authorized_fallback`. Use only the logs and database to write a
timeline with each attempt, wait, provider, and the final result. What information was missing?

**15. Write an incident report.** Imagine a provider was slow for 20 minutes, and its bill was
higher than expected. Explain what could have happened, what evidence you'd need, which RelayAI
settings matter, and what you'd change.

## Technical interview questions

Use an example from RelayAI in each answer, and explain the tradeoff.

### Fundamentals

1. What happens between a client sending a chat request and RelayAI responding?
2. What's the difference between authentication and authorization?
3. When would you use 400, 401, 403, 422, 429, 502, 503, and 504?
4. What does `async` improve, and what doesn't it improve?
5. What problem does the adapter pattern solve here?

### Reliability

6. Which failures should be retried, and why?
7. Why is a timeout harder to handle than a 503?
8. How could RelayAI cause a duplicate charge? How does it reduce the risk, and what risk remains?
9. Why use exponential backoff and jitter?
10. When could automatic failover cause harm?
11. How would a circuit breaker change what happens during a long outage?
12. How would you choose timeouts for a fast model and a slow reasoning model?

### Security

13. Why use different gateway, admin, and provider keys?
14. How does RelayAI stop callers from choosing where requests are sent? What is SSRF?
15. Why check authentication before parsing the request body?
16. Why isn't redaction enough to keep logs safe?
17. Why might an IP-based limit behave differently behind a proxy?
18. What would you change before making RelayAI available on the internet?

### Data and operations

19. Why store missing token usage as `NULL` instead of zero?
20. Why might average latency be misleading? What would you measure instead?
21. What breaks if you run four gateway processes? What would you change first?
22. If saving a record fails after a provider responds, why does RelayAI still return the response?
    When would that be the wrong choice?
23. How can you test timeouts and retries without slow or unreliable tests?
24. What do tests with simulated provider responses prove, and what can't they prove?

### Practice explaining the project

- **In 30 seconds:** explain the problem, what you built, and one important decision.
- **In two minutes:** explain how RelayAI handles a timeout, including the duplicate-charge risk.
- **Be honest about limits:** name three limitations and say which you'd fix first. Explain that
  the real adapters haven't been tested with live APIs, unless you've since tested them yourself.
