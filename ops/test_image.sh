#!/usr/bin/env bash
# Run the whole test suite with the Python, libraries and package of the shipped image.
# Tests on the host prove nothing about another operating system and C library.
set -euo pipefail

docker build --quiet --pull --tag desk .
docker build --quiet --tag desk-tests - <<'EOF'
FROM desk
USER root
RUN apk add --no-cache postgresql16-client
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
inside -m pytest -q -p no:cacheprovider -m "not benchmark"
