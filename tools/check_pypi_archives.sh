#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Install each already authenticated distribution separately, without the bundled Health.
set -euo pipefail

packages=$(realpath "$1")
version=$2
commit=$3
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
interpreter=$(python -c 'import sys; print(sys.executable)')
cd "$work"

for archive in "livingproof_health-${version}-py3-none-any.whl" "livingproof_health-${version}.tar.gz"; do
  environment="$work/$archive.venv"
  uv --no-config venv --python "$interpreter" --no-python-downloads "$environment"
  uv --no-config --no-cache pip install --python "$environment/bin/python" \
    --index-url https://pypi.org/simple "$packages/$archive"
  uv --no-config pip check --python "$environment/bin/python"
  "$environment/bin/python" -I - "$version" "$commit" <<'PYTHON'
import importlib.metadata as metadata
import importlib.resources as resources
import json
from pathlib import Path
import sys

import livingproof_health

path = Path(livingproof_health.__file__).resolve()
assert path.is_relative_to(Path(sys.prefix).resolve()), path
version, commit = sys.argv[1:]
assert metadata.version("livingproof-health") == version
provenance = resources.files("livingproof_health").joinpath("_build_provenance.json")
saved = json.loads(provenance.read_text(encoding="utf-8"))
assert saved["package_version"] == version
assert saved["identity"]["commit"] == commit
assert saved["identity"]["state"] == "clean"
print(f"Verified installed Health {version} at {commit}")
PYTHON
  "$environment/bin/livingproof-health" --help
done
