#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Run only in the constrained preparation container; never generate fixtures here.
set -euo pipefail
python -c 'from tools.review.zstd_probes import containment; print(containment(offline=False))'
task setup
host_wheel="$(python -m tools.host_wheel /tmp/health-wheels)"
# Prime build and installation caches without invoking the installed application.
uv build --offline --wheel --out-dir /tmp/health-build
# Reuse the shared image interpreter already running the preparation checks.
uv venv --python "$(python -c 'import sys; print(sys.executable)')" --no-python-downloads /tmp/health-install
# Warm precisely what the offline installed-host test will ask uv to resolve.
common="$(python -c 'from tools.host_wheel import locked_common; print(locked_common())')"
uv pip install --python /tmp/health-install/bin/python "$host_wheel" /tmp/health-build/*.whl "$common"
