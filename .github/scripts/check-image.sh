#!/usr/bin/env bash
# The checks an image passes before it may be published (ADR-0060), run by
# .github/workflows/images.yml on a pull request's build and again in `publish`
# on main, on the very image that is then pushed.
#
#   IMAGE  the local image to check
#   SMOKE  optional: the command its smoke test runs instead of `--help`
#
# 1. Smoke test: the image runs as UID 10001 and starts on a read-only root
#    filesystem with only /tmp writable, the way the cluster runs it. It does
#    not prove a load or a build: that needs a database.
# 2. Known vulnerabilities, by Trivy, pinned by digest (the same digest on
#    ghcr.io and Docker Hub, 2026-12-13) and run as a container, not through a
#    third-party action. Every HIGH and CRITICAL finding is listed in the job
#    summary; the check fails on a CRITICAL one that has a fixed version, the
#    kind a dependency bump resolves. Findings without a fix are reported, not
#    failed on: nothing in this repository could resolve them. The database
#    comes from Google's mirror first, then ghcr.io, to avoid ghcr.io's rate
#    limit.
set -euo pipefail
: "${IMAGE:?IMAGE is not set}"
TRIVY=ghcr.io/aquasecurity/trivy:0.76.2@sha256:8f6bb947dbc528902e11f2f5be52f7b519f6a39d5d148f41166f2040499768fb

test "$(docker run --rm --entrypoint id "$IMAGE" -u)" = "10001"
if [ -n "${SMOKE:-}" ]; then
  docker run --rm --read-only --tmpfs /tmp --entrypoint sh "$IMAGE" -c "$SMOKE"
else
  docker run --rm --read-only --tmpfs /tmp "$IMAGE" --help
fi
size="$(docker image inspect --format '{{.Size}}' "$IMAGE")"
echo "$IMAGE: $((size / 1024 / 1024)) MiB" | tee -a "$GITHUB_STEP_SUMMARY"

trivy() {
  docker run --rm \
    -v /var/run/docker.sock:/var/run/docker.sock \
    -v "$RUNNER_TEMP/trivy:/root/.cache/trivy" \
    -e TRIVY_DB_REPOSITORY=mirror.gcr.io/aquasec/trivy-db,ghcr.io/aquasecurity/trivy-db \
    "$TRIVY" image --scanners vuln --no-progress "$@" "$IMAGE"
}
{
  echo "### Trivy: HIGH and CRITICAL in $IMAGE"
  echo '```'
  trivy --severity HIGH,CRITICAL --format table
  echo '```'
} >> "$GITHUB_STEP_SUMMARY"
trivy --severity CRITICAL --ignore-unfixed --exit-code 1
