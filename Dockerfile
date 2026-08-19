# Margin Mate cloud API (FastAPI). Runs from the repo root so cloud/ can import
# the shared root modules (tracking_providers, ebay_listing, kmart_stock, …).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

# System deps for curl_cffi (impersonation) and lxml.
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential libxml2-dev libxslt1-dev \
    && rm -rf /var/lib/apt/lists/*

COPY cloud/requirements.txt ./cloud/requirements.txt
RUN pip install -r cloud/requirements.txt

# Copy the app (see .dockerignore — no build/dist/web/node_modules/secrets).
COPY . .

EXPOSE 8080
# Fly sets PORT; default 8080 locally.
CMD ["sh", "-c", "uvicorn cloud.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
