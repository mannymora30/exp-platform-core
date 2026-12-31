FROM python:3.12-alpine
# The base image is rebuilt less often than its packages are fixed.
RUN apk upgrade --no-cache
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock alembic.ini ./
COPY src src
COPY migrations migrations
COPY dashboard dashboard
RUN uv sync --locked --extra demo --no-editable
ENV PYTHONDONTWRITEBYTECODE=1 DASH_BIND=0.0.0.0
USER 10001:10001
CMD ["/app/.venv/bin/python","-m","dashboard.demo"]
