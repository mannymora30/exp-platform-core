#!/usr/bin/env bash
# Run the whole test suite with the Python, libraries and package of the shipped image.
# Tests on the host prove nothing about another operating system and C library.
set -euo pipefail

docker build --quiet --pull --tag desk .
# apk could not install a PostgreSQL 16 client here, and the restore test needs that
# version. The test image takes the tools from the official PostgreSQL image.
docker build --progress plain --tag desk-tests - <<'EOF'
FROM desk
USER root
RUN apk add --no-cache krb5-libs libldap lz4-libs zstd-libs
COPY --from=postgres:16-alpine /usr/local/lib/libpq.so.5 /usr/local/lib/
COPY --from=postgres:16-alpine /usr/local/bin/pg_dump /usr/local/bin/pg_restore \
  /usr/local/bin/createdb /usr/local/bin/vacuumdb /usr/local/bin/
# Without version 16 the restore test would be skipped, so stop here instead.
RUN for tool in pg_dump pg_restore; do $tool --version | grep " 16\."; done
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /usr/local/bin/uv
RUN uv sync --locked --extra demo --extra dev --no-editable
USER 10001:10001
EOF

inside() {
  docker run --rm --network host --volume "$PWD:/repo:ro" --workdir /repo \
    --env EXP_DATABASE_URL --env CI --env HYPOTHESIS_STORAGE_DIRECTORY=/tmp/hypothesis \
    --entrypoint /app/.venv/bin/python desk-tests "$@"
}
inside -c '
import platform, exp_platform.main as main
print(open("/etc/os-release").read().split("PRETTY_NAME=")[1].split("\n")[0])
print("Python", platform.python_version(), "tests the package in", main.__file__)'
inside -m pytest -q -rs -p no:cacheprovider -m "not benchmark"
