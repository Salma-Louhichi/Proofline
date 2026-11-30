FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

COPY requirements.txt /tmp/requirements.txt
RUN pip install --only-binary :all: --require-hashes -r /tmp/requirements.txt && rm /tmp/requirements.txt \
    && useradd --uid 10002 --no-create-home --shell /usr/sbin/nologin shoplite

WORKDIR /app
COPY shoplite ./shoplite
USER 10002:10002
EXPOSE 8000
HEALTHCHECK --interval=5s --timeout=3s --retries=10 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=2)"]
CMD ["uvicorn", "shoplite.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
