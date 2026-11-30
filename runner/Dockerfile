# Sandboxed test runner. Built from the repository root:
#   docker build -f runner/Dockerfile -t proofline-runner:dev .
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/tmp \
    PYTHONPATH=/opt/proofline \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

COPY runner/requirements.txt /tmp/requirements.txt
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && pip install --root-user-action=ignore --only-binary :all: --require-hashes -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt \
    && python -m playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/*

# The sandbox plugin is standalone; only this file is copied, not Proofline itself.
COPY src/proofline/runner/sandbox_plugin.py /opt/proofline/proofline_sandbox.py
# Entry point when the image runs as an Azure Container Apps Job (remote sandbox).
COPY runner/remote_runner.py /opt/proofline/remote_runner.py

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin runner \
    && mkdir -p /work/tests /artifacts && chown runner:runner /artifacts
USER 10001:10001
WORKDIR /work

# Test paths (the folder, or selected node ids) are appended by Proofline.
ENTRYPOINT ["python", "-m", "pytest", \
    "-p", "proofline_sandbox", "-p", "no:cacheprovider", \
    "--import-mode=importlib", "--rootdir=/work/tests", \
    "--junitxml=/artifacts/junit.xml", "-o", "junit_family=xunit2", \
    "--output=/artifacts/playwright", "--screenshot=only-on-failure", \
    "--tracing=retain-on-failure", \
    "-q", "-rA", "--color=no"]
CMD []
