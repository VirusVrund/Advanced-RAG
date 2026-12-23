FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HF_HOME=/home/devcontext/.cache/huggingface

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git libgomp1 libpq5 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/devcontext/backend

ARG TORCH_VERSION=2.15.0
RUN python -m pip install --no-cache-dir --no-deps --only-binary=:all: \
    --index-url https://download.pytorch.org/whl/cpu "torch==${TORCH_VERSION}+cpu"

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir "torch==${TORCH_VERSION}+cpu" -r requirements.txt

RUN groupadd --gid 10001 devcontext \
    && useradd --uid 10001 --gid devcontext --create-home --shell /usr/sbin/nologin devcontext \
    && install -d -o devcontext -g devcontext /opt/devcontext/storage "$HF_HOME"

COPY alembic.ini ./
COPY migrations/ ./migrations/
COPY app/ ./app/
COPY entrypoint.sh /usr/local/bin/devcontext-entrypoint
RUN sed -i 's/\r$//' /usr/local/bin/devcontext-entrypoint \
    && chmod 755 /usr/local/bin/devcontext-entrypoint

USER devcontext
EXPOSE 8000
ENTRYPOINT ["/usr/local/bin/devcontext-entrypoint"]
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
