FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.9.21 /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY relayai ./relayai
COPY dashboard ./dashboard
COPY .streamlit ./.streamlit
RUN uv sync --frozen --no-dev \
    && useradd --create-home --uid 10001 relayai \
    && install -d -o relayai -g relayai /data

USER relayai

CMD ["python", "-m", "relayai"]
