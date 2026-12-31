#!/usr/bin/env bash
# Scan the image on its own base and on the Debian base it had before, with the same
# scanner and the same copy of its database. Both take every fix that is available.
#
# The counts are not enough. Trivy lists unfixed problems for Debian but not for Alpine:
# https://trivy.dev/docs/latest/coverage/os/alpine/ So this also prints what Alpine
# has installed, to look up the packages that Debian reports.
set -euo pipefail

trivy() {
  docker run --rm --volume /var/run/docker.sock:/var/run/docker.sock \
    --volume trivy-cache:/root/.cache/trivy ghcr.io/aquasecurity/trivy:latest "$@"
}
trivy image --quiet --download-db-only
trivy version

debian='s/^FROM .*alpine$/FROM python:3.12-slim/
s/^RUN apk upgrade.*$/RUN apt-get update -qq \&\& apt-get upgrade -qq -y/'

for base in alpine debian; do
  sed "$([ $base = debian ] && echo "$debian")" Dockerfile |
    docker build --quiet --pull --tag "scan-$base" --file - . >/dev/null
  trivy image --quiet --skip-db-update --format json "scan-$base" >/tmp/scan.json
  jq --raw-output --arg base "$base" '
    [.Results[].Vulnerabilities[]?] as $all
    | "\($base) (\(.Metadata.OS.Family) \(.Metadata.OS.Name)): \($all | length) findings, "
    + "\($all | map(.VulnerabilityID) | unique | length) distinct, "
    + "\($all | map(select((.FixedVersion // "") != "")) | length) with a fix",
    ($all | group_by(.Severity)[] | "  \(.[0].Severity): \(length)"),
    ($all | map(select(.Severity == "HIGH" or .Severity == "CRITICAL" or .Status == "fixed"))
      | group_by(.VulnerabilityID)[]
      | "  \(.[0].VulnerabilityID) \(.[0].Severity) \(.[0].Status) "
      + "\(map("\(.PkgName) \(.InstalledVersion)") | unique | join(", "))")
  ' /tmp/scan.json
done

echo "alpine packages:"
docker run --rm --entrypoint apk scan-alpine info --verbose | sort | paste -sd' '
