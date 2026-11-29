#!/usr/bin/env bash
# Checks that files which can't read deploy/versions.env use the versions
# pinned there (plan PF7).
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../deploy/versions.env
source "$root/deploy/versions.env"

status=0
expect() {
  if ! grep -qF -- "$2" "$root/$1"; then
    echo "$1: expected \"$2\" to match deploy/versions.env"
    status=1
  fi
}

expect functions/Dockerfile "FROM python:$PYTHON_VERSION-slim"
expect .github/workflows/ci.yml "python-version: \"$PYTHON_VERSION\""
expect sidecar/go.mod "go $GO_VERSION"
expect sidecar/Dockerfile "FROM golang:$GO_VERSION-alpine"
expect deploy/platform/postgres/postgres.yaml "image: postgres:$POSTGRES_VERSION-alpine"
expect client/pyproject.toml "opentelemetry-sdk==$OTEL_PYTHON_VERSION"
expect client/pyproject.toml "opentelemetry-exporter-otlp-proto-http==$OTEL_PYTHON_VERSION"

[ "$status" -eq 0 ] && echo "Versions match deploy/versions.env"
exit "$status"
