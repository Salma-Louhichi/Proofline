# Proofline API and worker image.
#   docker build -t proofline:dev .
FROM docker:29-cli@sha256:4e60c31615e83523afbb59773b25d055c0da9edcd5f80a4c6a6eebad49de1a25 AS docker-cli
FROM ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f AS uv

FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH=/app/.venv/bin:$PATH

# The worker starts sandbox containers through the host's Docker daemon.
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=uv /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
# --no-build: every dependency must be a prebuilt wheel; no third-party setup code runs.
RUN uv sync --locked --no-default-groups --no-install-project --no-build
COPY src ./src
RUN uv sync --locked --no-default-groups --no-build && rm /usr/local/bin/uv

# Registered targets and their specs (agents read these; never the app's source).
COPY targets.yaml targets.azure.yaml ./
COPY benchmark/shoplite/stories.yaml benchmark/shoplite/openapi.json ./benchmark/shoplite/

RUN useradd --uid 10003 --no-create-home --shell /usr/sbin/nologin proofline
USER 10003:10003
EXPOSE 8080
CMD ["proofline", "api", "--host", "0.0.0.0", "--port", "8080"]
