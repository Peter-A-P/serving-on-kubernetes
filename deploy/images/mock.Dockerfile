# The CPU mock of a vLLM server, for k3d only (ballast/replay/mock.py). Never timed.
FROM python:3.13-slim
# git: boundary and smallprint are installed from their tags on GitHub.
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir "uv>=0.12,<1"
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY ballast ./ballast
RUN uv sync --frozen --no-dev --no-editable
ENV PATH=/app/.venv/bin:$PATH
EXPOSE 8000
CMD ["ballast", "mock", "serve", "--host", "0.0.0.0", "--port", "8000"]
