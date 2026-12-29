# The CPU image: the mock of a vLLM server (ballast/replay/mock.py, never timed) and the
# replay client, which runs as a Job beside the server (templates/replay-job.yaml). The sealed
# windows, their arrivals and 06's filings come with it, so a replay downloads nothing.
FROM python:3.13-slim
# git: boundary and smallprint are installed from their tags on GitHub.
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir "uv>=0.12,<1"
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY ballast ./ballast
COPY seal ./seal
# The scaler's tuning hours (tune/, docs/data.md), outside the sealed windows.
COPY tune ./tune
# 17's exported scorer; 09's is fetched below (docs/data.md).
COPY scorers ./scorers
RUN uv sync --frozen --no-dev --no-editable --extra scorers
ENV PATH=/app/.venv/bin:$PATH
# 06's filings, verified against their pinned sha256 at build time, so a replay Job makes no
# download of its own before the clock starts (a transient TLS error on that download failed a
# k3d Job on 2026-11-20).
RUN ballast filings fetch --data-dir /app/data
# The tree scorers as Triton FIL models, copied into the Triton pod (deploy/eks/scorers.yaml).
RUN ballast scorers repository /app/triton-models
EXPOSE 8000
CMD ["ballast", "mock", "serve", "--host", "0.0.0.0", "--port", "8000"]
