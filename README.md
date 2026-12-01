# RelayAI

RelayAI is a small AI integration and reliability gateway from **VisualOps AI**. It gives
applications one API for OpenAI, Anthropic, and a mock provider. It also handles provider
failures and records what happened to each request.

This is a portfolio project. It isn't enterprise-ready, and it doesn't claim complete security.
You can run everything in mock mode without an AI provider account.

## Business problem

When applications call AI providers directly, each one has to solve the same problems:

- Every provider has its own request format, response format, and errors.
- Poor retry logic can hide outages, overload a provider, or pay twice for one request.
- Automatic failover can send customer data to a company nobody approved.
- Provider keys spread across applications, and nobody has one view of failures.

RelayAI handles these problems in one small service.

## Architecture

```mermaid
flowchart LR
    App[Client app] -->|Gateway key| Checks
    Dash[Streamlit dashboard] -->|Admin key| Admin[Admin API]
    Dash -->|Gateway key, for test requests| Checks

    subgraph Gateway[FastAPI gateway]
        Checks["Authenticate, rate limit,<br/>check size, validate"] --> Router["Router: allowlist,<br/>timeout, retry, failover"]
        Router --> Mock[Mock adapters]
        Router --> OA[OpenAI adapter]
        Router --> AN[Anthropic adapter]
        Admin
    end

    OA -->|OpenAI key| OpenAI[(OpenAI API)]
    AN -->|Anthropic key| Anthropic[(Anthropic API)]
    Gateway -->|Metadata only| DB[(SQLite)]
```

| File | Purpose |
|---|---|
| [`relayai/main.py`](relayai/main.py) | API endpoints, order of checks, error responses |
| [`relayai/router.py`](relayai/router.py) | Allowlists, timeouts, retries, and failover |
| [`relayai/errors.py`](relayai/errors.py) | Error categories, and which ones allow a retry or failover |
| [`relayai/providers/`](relayai/providers) | Mock, OpenAI, and Anthropic adapters |
| [`relayai/config.py`](relayai/config.py) | Settings, including startup checks that reject unsafe combinations |
| [`relayai/security.py`](relayai/security.py) | Key comparison and rate limiting |
| [`relayai/logs.py`](relayai/logs.py) | Structured logs and redaction |
| [`relayai/store.py`](relayai/store.py) | SQLite storage and metric queries |
| [`relayai/scenarios.py`](relayai/scenarios.py) | Demo scenarios |
| [`dashboard/app.py`](dashboard/app.py) | Dashboard, which gets its data only from the API |

## What's included

- **One API:** one request and response format, with mock, OpenAI, and Anthropic adapters.
- **Reliability:** per-attempt timeouts, limited retries with backoff and jitter, support for
  `Retry-After`, and failover that must be authorized.
- **Security:** separate keys, rate limits, strict validation, allowlists, redacted logs, and safe
  error messages.
- **Monitoring:** request metadata in SQLite, with metrics calculated from the recorded rows.
- **Dashboard:** metrics, provider health, recent requests, request testing, and scenarios. Mock
  and real data are labelled and can be filtered.
- **Demo mode:** eight repeatable scenarios.

### How failures are handled

| Failure | Retry the same provider? | Use an authorized fallback? | Status if it isn't recovered |
|---|---|---|---|
| Couldn't connect | Yes | Yes | 503 |
| Provider 5xx, including 529 but not 504 | Yes | Yes | 503 |
| Provider 429 | Yes, unless `Retry-After` exceeds the maximum backoff | Yes | 503 |
| Timeout, or provider 408 or 504 | **Not by default** | Yes | 504 |
| Connection lost after it was opened | **Not by default** | Yes | 502 |
| Provider 401 or 403 | No | No | 502 |
| Other provider 4xx | No | No | 502 |
| Unreadable response | No | No | 502 |
| Model refusal | No: this is a completed response | No | 200, `content_filter` |

If the fallback is tried and also fails, the gateway returns 503 `all_providers_unavailable`.

> [!WARNING]
> **Timeouts can lead to duplicate charges.** A timeout means the gateway stopped waiting. The
> provider may still have finished the request and billed for it. Sending it again, to the same
> provider or a fallback, can mean paying twice.
>
> RelayAI doesn't retry timeouts or lost connections on the same provider unless you set
> `RELAY_RETRY_AMBIGUOUS_FAILURES=true`. **Authorized failover still happens after a timeout**, so
> it can also cause a second charge. To prevent that, set `RELAY_FAILOVER_AUTHORIZED=false`.
>
> Retrying other failures isn't guaranteed to be free either. RelayAI doesn't use idempotency
> keys, and it can't see tokens used by failed attempts. Use your provider's billing records to
> check costs.

### When prompts can go to a second provider

The gateway sends a prompt to a fallback only if all of these are true:

1. `RELAY_FALLBACK_PROVIDER` names a provider in the allowlist.
2. `RELAY_FAILOVER_AUTHORIZED=true`.
3. The caller didn't choose a specific `provider`.
4. The table above allows failover for that failure.

The fallback uses the first model in its allowlist. Mock and real providers can't back each other
up, so an outage never produces a fake answer. RelayAI doesn't turn on Anthropic's server-side
model fallback, because it could use a model outside the allowlist.

## Technology

Python 3.12, FastAPI, Pydantic, HTTPX, SQLite, Streamlit (with Altair charts), Pytest, Ruff,
Docker, and GitHub Actions. Supporting packages are pydantic-settings for configuration and
Uvicorn as the server. [uv](https://docs.astral.sh/uv/) installs the versions pinned in
`uv.lock`.

## Getting started

### 1. Create your settings

```powershell
Copy-Item .env.example .env
```

On macOS or Linux, use `cp .env.example .env`.

Run this command twice. In `.env`, use one value for `RELAY_GATEWAY_API_KEY` and the other for
`RELAY_ADMIN_API_KEY`. Any two different random values of at least 32 characters will work.

```powershell
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

### 2a. Run locally

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then install the
dependencies:

```powershell
uv sync --frozen
```

Start the gateway:

```powershell
uv run python -m relayai
```

In a second terminal, start the dashboard:

```powershell
uv run streamlit run dashboard/app.py
```

### 2b. Or run with Docker

```powershell
docker compose up --build
```

If you're already running RelayAI locally, stop it first because Docker uses the same ports. The
first build can take a few minutes. Docker reports each image as about 1.4 GB.

The request database is kept in the `relayai-data` volume. To stop the containers and keep that
data, run:

```powershell
docker compose down
```

Adding `-v` **permanently deletes** the database.

### 3. Open it

- **Dashboard:** <http://localhost:8501>. Sign in with the **admin** key. Test requests and
  scenarios use the **gateway** key.
- **API docs:** <http://localhost:8000/docs>. This page loads its interface files from a public
  CDN.

Both services are available only on your computer by default.

## API

| Method and path | Key | Purpose |
|---|---|---|
| `GET /health` | None | Check that the gateway is running |
| `POST /v1/chat/completions` | Gateway | Send a chat request |
| `GET /v1/admin/config` | Admin | View routing settings, without keys |
| `GET /v1/admin/metrics?source=mock` | Admin | View metrics |
| `GET /v1/admin/requests?limit=50` | Admin | View recent requests |
| `GET /v1/admin/providers/health` | Admin | Check the allowed providers |

`source` is optional and can be `mock`, `real`, or `none`. `none` means the request never reached
a provider.

### Send a request

PowerShell:

```powershell
$headers = @{ Authorization = "Bearer YOUR_GATEWAY_KEY" }
$body = '{"messages":[{"role":"user","content":"Hello"}]}'
Invoke-RestMethod http://localhost:8000/v1/chat/completions -Method Post -Headers $headers -ContentType application/json -Body $body
```

Bash:

```bash
curl http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer YOUR_GATEWAY_KEY" \
  -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"user","content":"Hello"}]}'
```

| Field | Required | Rules |
|---|---|---|
| `messages` | Yes | 1 to 50 messages, each up to 20,000 characters. Only the first can be `system`, and the last must be `user`. |
| `max_tokens` | No | 1 to 16,000. The default is 4,096. Reasoning models may use some of this before writing an answer. |
| `provider` | No | Must be allowed. **Choosing one turns off failover.** |
| `model` | No | Must be allowed for the provider. The default is the first model in its list. |

Any other field is rejected, including `base_url`. `temperature` isn't supported because
Anthropic's current API version rejects it.

Example response (the ID, fingerprint, and latency are illustrative):

```json
{
  "content": "Simulated response from mock (mock-standard). Input fingerprint: 0123456789ab",
  "finish_reason": "stop",
  "usage": null,
  "request_id": "00000000-0000-4000-8000-000000000000",
  "provider": "mock",
  "model": "mock-standard",
  "simulated": true,
  "retry_count": 0,
  "failover": false,
  "latency_ms": 1.2
}
```

`usage` is `null` when the provider doesn't report it. The mock provider never does, because no
model runs.

Errors returned by the gateway's API logic use this format:

```json
{
  "error": {
    "code": "authentication_failed",
    "message": "A valid API key is required.",
    "request_id": "00000000-0000-4000-8000-000000000000"
  }
}
```

Validation errors also include `details`, which name the invalid fields without repeating their
values. Framework errors, such as an unknown path or a blocked `Host` header, use a different
format.

## Demo scenarios

Demo mode is on in `.env.example`. With the gateway running, run all eight scenarios:

```powershell
uv run python -m relayai.demo
```

You can also use the dashboard's **Demo scenarios** tab. This output is from a real local run:

```text
OK  success                    200 -                          retries=0 failover=False
OK  provider_timeout           504 upstream_timeout           retries=- failover=-
OK  temporary_outage           200 -                          retries=1 failover=False
OK  authorized_fallback        200 -                          retries=2 failover=True
OK  invalid_api_key            401 authentication_failed      retries=- failover=-
OK  rate_limit_exceeded        429 rate_limited               retries=- failover=-
OK  malformed_request          400 invalid_request            retries=- failover=-
OK  all_providers_unavailable  503 all_providers_unavailable  retries=- failover=-
```

`-` means error responses don't include that value. It's still recorded and shown on the
dashboard.

- Scenarios script the mock providers but use the normal request path and your routing settings.
  If you turn off failover authorization, `authorized_fallback` returns 503. That's the control
  working, although the demo command marks it `BAD`.
- `provider_timeout` uses a timeout of up to one second to keep the demo short.
- `rate_limit_exceeded` uses a separate limiter with no capacity, so it doesn't use up your quota.
- The other scenarios do count toward the normal rate limit, except `invalid_api_key`, which counts
  toward the failed sign-in limit. Running them many times within a minute can return 429.
- Outside demo mode, an authenticated request with the scenario header gets a 403. Demo mode won't
  start if a real provider is allowed. It doesn't check where a caller is, so keep the default
  localhost-only setup.

## Screenshots

These were captured from the running app in mock mode.

**Monitoring:** all the provider data shown is simulated. The nine requests are the eight demo
scenarios plus one request sent without a key.

![Monitoring tab with metrics and charts calculated from nine recorded requests](docs/screenshots/monitoring.jpg)

**Test a request:**

![Form for choosing a provider and model and sending a test request](docs/screenshots/test-request.jpg)

**Sign-in:**

![Dashboard sign-in page asking for the admin API key](docs/screenshots/sign-in.jpg)

## Use a real provider

> [!CAUTION]
> Real requests cost money and send prompts to the provider. The adapters are tested against
> simulated HTTP responses. **They haven't been tested with the live OpenAI or Anthropic APIs.**

1. In `.env`, set `RELAY_DEMO_MODE=false` and add the provider's key.
2. Replace the routing and allowlist settings. `.env.example` includes an example. Check that your
   account can use each model.
3. To use one provider, clear `RELAY_FALLBACK_PROVIDER` and set
   `RELAY_FAILOVER_AUTHORIZED=false`.
4. Restart the gateway, then select **Check providers** on the dashboard. This checks the
   connection and key by listing models. It doesn't confirm that your chosen model works.

RelayAI ignores the usual `OPENAI_API_KEY` and `ANTHROPIC_API_KEY` variables. It reads only the
`RELAY_` versions, so a key already set on your computer can't turn on a paid provider.

## Testing

```powershell
uv run pytest
```

```powershell
uv run ruff check --no-cache .
```

```powershell
uv run ruff format --no-cache --check .
```

**Last local result:** 141 tests passed on December 1, 2026, using Windows and Python 3.12. Both
Ruff checks passed.

| Test file | Tests | What it covers |
|---|---:|---|
| `test_api.py` | 31 | Validation, authentication, rate limits, error responses |
| `test_routing.py` | 21 | Routing, allowlists, timeouts, retries, failover |
| `test_providers.py` | 35 | Request formats, response normalization, upstream errors |
| `test_security.py` | 28 | Redaction, rate limiter, rejection of unsafe settings |
| `test_monitoring.py` | 17 | Saved records, metrics, health checks, all eight scenarios |
| `test_dashboard.py` | 9 | Sign-in, metrics, labels, chart settings, request testing, scenarios |

The tests don't call AI providers or need real keys. The dashboard tests don't run browser code, so
check chart changes in a browser too.
[GitHub Actions](.github/workflows/ci.yml) is set up to run these checks on pull requests and on
pushes to `main`. Ruff's cache can hide import-order errors, so the commands above turn it off.

## Security model

**What it's designed for:** one trusted operator running the gateway on their own computer. It
aims to prevent unauthorized use, leaked credentials or prompts, unapproved providers, and
accidental exposure to the network.

| Control | How it works |
|---|---|
| Separate keys | Gateway, admin, and provider keys must all be different. Callers' keys are never sent to providers. |
| Checks before parsing | Chat requests are authenticated and rate limited before the body is read. |
| Key checks | Gateway and admin keys need at least 32 characters and are compared in constant time. |
| Rate limits | Authenticated chat requests share one limit. Failed sign-ins are limited by IP address. Once that limit is reached, further failures aren't saved, so they can't keep filling the database. |
| Fixed destinations | Provider URLs are set in the code, and redirects aren't followed. |
| Allowlists | Only allowed providers are created, and models are checked before any provider call. |
| Private logs and storage | Prompts, responses, and keys aren't deliberately logged or stored. Logs leave out exception messages, because they can contain request data. |
| Redaction | As a backup, logs remove configured keys, common credential formats, and email addresses. |
| Safe errors | Responses don't include provider error text or the values a caller submitted. |
| Local access | Services are available only on localhost, and unexpected `Host` headers are rejected. |
| Dashboard | It has no keys of its own. Keys you enter stay in server memory for that session. Model replies are shown as plain text. |
| Containers | They run without root access or Linux capabilities. Compose gives no keys to the dashboard. |

Keep `.env` private. Git and the Docker build both ignore it, but its values are visible to anyone
who can inspect the running gateway container.

## Known limitations

- **Not tested:** live OpenAI and Anthropic calls. Docker was tested only in mock mode, using
  Docker Desktop on Windows, and CI doesn't build the images.
- **No HTTPS:** use an HTTPS reverse proxy before allowing access from other computers. Behind a
  proxy or Docker's network, different callers may appear to share one IP address, and so share
  one failed sign-in limit.
- **One caller identity:** there's one gateway key and one admin key, with no user accounts. To
  change a key, you need to restart the gateway.
- **One process:** rate limits are kept in memory, so they reset on restart and aren't shared
  between processes.
- **No total time limit:** the timeout applies to each attempt. With retries, backoff, and
  failover, a request can take much longer. Reading a slow request body isn't timed either.
- **No circuit breaker:** each new request tries the primary first, even during a long outage.
- **Some 429s aren't temporary:** an exhausted quota or spending limit can also return 429, and may
  be retried and then fail over. Only the seconds format of `Retry-After` is supported.
- **Limited records:** each request has one row, which shows only the final provider and its
  latency across all attempts. Failed attempts appear in the logs, not in provider totals.
- **Incomplete token counts:** only usage reported with the final response is recorded. Anthropic's
  cached input tokens aren't included. RelayAI doesn't use prompt caching.
- **No automatic cleanup:** request records are kept until you delete the database. If a record
  can't be saved, the caller still gets the response, but the metrics miss that request.
- **Pattern-based redaction:** it can't recognize every kind of sensitive data. Prompts are still
  sent to the chosen provider without redaction.
- **Text only:** streaming, tools, images, and structured output aren't supported.

## Learn more

[LEARNING.md](LEARNING.md) explains the main ideas and includes hands-on exercises and interview
questions.

## License

RelayAI is available under the [MIT License](LICENSE).
