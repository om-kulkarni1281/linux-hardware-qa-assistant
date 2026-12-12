FROM python:3.12-slim
# CLI tools the assistant calls: free (procps), lsblk (util-linux), lspci (pciutils), dmidecode
RUN apt-get update \
 && apt-get install -y --no-install-recommends pciutils dmidecode procps util-linux \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY hwassist ./hwassist
# Hosted defaults: recorded sample laptop only. A public site must never present its own host as "your laptop".
ENV HWA_HOSTED=1 HWA_DEFAULT_SOURCE=demo HWA_ALLOW_LIVE=0 PORT=8000 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN useradd --create-home --uid 10001 app
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s CMD python -c "import os,urllib.request as u;u.urlopen('http://127.0.0.1:%s/health'%os.environ.get('PORT','8000'),timeout=2)"
# --proxy-headers: behind Render/Railway/nginx, rate limits must see the real client IP, not the proxy's
CMD ["sh", "-c", "exec uvicorn hwassist.web:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]
