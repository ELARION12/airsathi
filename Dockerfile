# syntax=docker/dockerfile:1
# Small, non-root production image. Configure with environment variables (see .env.example);
# never bake API keys into the image.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# eSpeak NG reads plans aloud for browsers with no voice for the plan's language.
RUN apt-get update \
    && apt-get install -y --no-install-recommends espeak-ng \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
RUN useradd --system --uid 10001 --no-create-home aircompass
USER aircompass

# PORT is honoured for platforms such as Cloud Run. FORWARDED_ALLOW_IPS lists the proxies whose
# X-Forwarded-For uvicorn trusts (set it to your load balancer, or "*" on a managed platform) so
# rate limits apply per visitor rather than per proxy.
ENV ENVIRONMENT=production \
    PORT=8000 \
    FORWARDED_ALLOW_IPS=127.0.0.1
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '8000') + '/api/health', timeout=2)"]

CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port \"$PORT\" --proxy-headers --no-server-header"]
