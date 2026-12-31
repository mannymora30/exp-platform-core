#!/usr/bin/env bash
# Scan the shipped image, and check which findings are in libraries it really loads.
# Compare with other base images, which must also be able to start the service.
set -euo pipefail

load='import exp_platform.main, dashboard.demo
for line in sorted({l.split()[-1] for l in open("/proc/self/maps") if ".so" in l}):
    print(line)'

for base in python:3.12-slim python:3.12-slim-bookworm python:3.12-alpine; do
  sed "s/^FROM python:3.12-slim$/FROM $base/" Dockerfile |
    docker build --quiet --pull --tag scanned --file - . >/dev/null
  docker run --rm --volume /var/run/docker.sock:/var/run/docker.sock \
    ghcr.io/aquasecurity/trivy:latest image --quiet --severity HIGH,CRITICAL \
    --format json scanned >/tmp/scan.json
  jq --raw-output --arg base "$base" '[.Results[].Vulnerabilities[]?] |
    "\($base): \(length) findings, \([.[].VulnerabilityID] | unique | length) distinct, "
    + "\([.[] | select(.Severity == "CRITICAL")] | length) critical, "
    + "\([.[] | select((.FixedVersion // "") != "")] | length) with a fix"' /tmp/scan.json
  jq --raw-output '[.Results[].Vulnerabilities[]?] | group_by(.VulnerabilityID)[] |
    "  \(.[0].VulnerabilityID) \(.[0].Status) \([.[].PkgName] | unique | join(",")): "
    + (.[0].Title // "")[:90]' /tmp/scan.json
  echo "  system libraries loaded by the service:"
  docker run --rm --entrypoint /app/.venv/bin/python scanned -c "$load" |
    { grep -v '^/app/' || true; } | sed 's/^/    /'
done
