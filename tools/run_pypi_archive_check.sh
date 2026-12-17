#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Use the same published development image for candidate and release archive proofs.
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
archives=$(realpath -- "$1")
version=$2
commit=$3

image=$(sed -nE 's|^[[:space:]]*image:[[:space:]]*(ghcr\.io/living-proof-labs/livingproof:[0-9]+\.[0-9]+\.[0-9]+-development@sha256:[a-f0-9]{64})[[:space:]]*$|\1|p' "$root/compose.yml")
if [[ ! "$image" =~ ^ghcr\.io/living-proof-labs/livingproof:[0-9]+\.[0-9]+\.[0-9]+-development@sha256:[a-f0-9]{64}$ ]]; then
  echo 'Expected one digest-pinned Living Proof development image in compose.yml.' >&2
  exit 1
fi

docker run --rm --user "$(id -u):$(id -g)" \
  -e HOME=/tmp -e UV_CACHE_DIR=/tmp/health-archive-cache -e UV_PYTHON_DOWNLOADS=never \
  -v "$root/tools/check_pypi_archives.sh:/health-check.sh:ro" \
  -v "$archives:/archives:ro" \
  "$image" bash /health-check.sh /archives "$version" "$commit"
