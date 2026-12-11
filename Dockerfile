FROM python:3.12-slim
# Tools the assistant calls: free (procps), lsblk (util-linux, already present), lspci (pciutils), dmidecode
RUN apt-get update \
 && apt-get install -y --no-install-recommends pciutils dmidecode procps util-linux \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY hwassist ./hwassist
# Hosted default: sample laptop data. A public site must not expose its own host's details as "your laptop".
ENV HWA_HOSTED=1 HWA_DEFAULT_SOURCE=demo PORT=8000 PYTHONUNBUFFERED=1
RUN useradd --create-home app
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request,os;urllib.request.urlopen('http://127.0.0.1:%s/health'%os.environ.get('PORT','8000'))"
CMD ["sh", "-c", "uvicorn hwassist.web:app --host 0.0.0.0 --port ${PORT}"]
