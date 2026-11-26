FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY hoist ./hoist
COPY ui ./ui
COPY docs ./docs
COPY artifacts ./artifacts
RUN uv sync --frozen --no-dev
ENV HOIST_MODE=replay
EXPOSE 8000
CMD ["uv", "run", "--no-dev", "uvicorn", "hoist.api:app", "--host", "0.0.0.0", "--port", "8000"]
