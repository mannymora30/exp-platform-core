FROM python:3.12-alpine AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock alembic.ini ./
COPY src src
COPY migrations migrations
COPY dashboard dashboard
RUN uv sync --locked --extra demo --no-editable

FROM python:3.12-alpine
# Packages are fixed more often than the base image is rebuilt. The build tools stay
# behind, because the service does not use them and they have findings of their own.
RUN apk upgrade --no-cache && pip uninstall --yes --quiet pip
WORKDIR /app
COPY --from=build /app /app
ENV PYTHONDONTWRITEBYTECODE=1 DASH_BIND=0.0.0.0
USER 10001:10001
CMD ["/app/.venv/bin/python","-m","dashboard.demo"]
