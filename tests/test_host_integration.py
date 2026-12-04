# SPDX-License-Identifier: Apache-2.0
"""Verify installed wheel discovery and invocation with the real livingproof host CLI.

Provide a pre-downloaded checksum-verified host wheel and a warmed uv cache via LIVINGPROOF_WHEEL_DIR, or opt in
to downloading the pinned host release with LIVINGPROOF_NETWORK=1 (run explicitly in CI).
"""

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

import pytest

from tools.host_wheel import locked_common, obtain_host_wheel

ROOT = Path(__file__).resolve().parents[1]


def _has_wheels_or_network() -> bool:
    return (
        bool(os.environ.get("LIVINGPROOF_WHEEL_DIR"))
        or os.environ.get("LIVINGPROOF_NETWORK") == "1"
    )


def _assert_review_prepare_uses_running_python_and_locked_common(tmp_path):
    """Exercise the warmer without downloads, independent of the image Python path."""
    path = tmp_path / "bin"
    path.mkdir()
    python = (
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  "-c from tools.review.zstd_probes import containment; print(containment(offline=False))") exit 0 ;;\n'
        '  "-m tools.host_wheel /tmp/health-wheels") echo /fixture/host.whl; exit 0 ;;\n'
        "esac\n"
        f'exec {shlex.quote(sys.executable)} "$@"\n'
    )
    uv = (
        "#!/bin/sh\n"
        'if [ "$1" = "venv" ]; then printf "%s\\n" "$@" > "$VENV_ARGUMENTS"; fi\n'
        'if [ "$1 $2" = "pip install" ]; then printf "%s\\n" "$@" > "$WARM_ARGUMENTS"; fi\n'
    )
    for name, script in {"python": python, "task": "#!/bin/sh\nexit 0\n", "uv": uv}.items():
        executable = path / name
        executable.write_text(script)
        executable.chmod(0o755)
    arguments = tmp_path / "warm-arguments"
    venv_arguments = tmp_path / "venv-arguments"
    subprocess.run(
        ["bash", ROOT / "tools/review/prepare.sh"],
        cwd=ROOT,
        env={
            **os.environ,
            "PATH": f"{path}{os.pathsep}{os.environ['PATH']}",
            "WARM_ARGUMENTS": str(arguments),
            "VENV_ARGUMENTS": str(venv_arguments),
        },
        check=True,
    )
    assert venv_arguments.read_text().splitlines() == [
        "venv",
        "--python",
        sys.executable,
        "--no-python-downloads",
        "/tmp/health-install",
    ]
    install = arguments.read_text().splitlines()
    assert install[:5] == [
        "pip",
        "install",
        "--python",
        "/tmp/health-install/bin/python",
        "/fixture/host.whl",
    ]
    assert install[-1] == locked_common()
    assert install[-2].startswith("/tmp/health-build/")


@pytest.mark.skipif(
    not _has_wheels_or_network(),
    reason="requires LIVINGPROOF_NETWORK=1 or LIVINGPROOF_WHEEL_DIR",
)
def test_installed_wheel_discovered_and_run_by_host_cli(tmp_path):
    _assert_review_prepare_uses_running_python_and_locked_common(tmp_path)
    uv = shutil.which("uv")
    assert uv, "uv is required for isolated wheel installation verification"

    def run(*args, cwd=tmp_path, env=None, expected_exit=0):
        result = subprocess.run(
            list(map(str, args)),
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        assert result.returncode == expected_exit, (
            f"command {args} exited {result.returncode} (expected {expected_exit})\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
        return result

    host_wheel = obtain_host_wheel(tmp_path)

    wheels_dir = tmp_path / "wheels"
    run(uv, "build", "--offline", "--wheel", "--out-dir", wheels_dir, cwd=ROOT)
    (health_wheel,) = wheels_dir.glob("livingproof_health-*.whl")

    env_dir = tmp_path / "environment"
    run(uv, "venv", "--python", sys.executable, "--no-python-downloads", env_dir)
    python = env_dir / "bin" / "python"
    host_bin = env_dir / "bin" / "livingproof"
    standalone_bin = env_dir / "bin" / "livingproof-health"

    # Install in one resolver transaction to verify compatible pinned dependencies.
    install_args = [uv, "pip", "install", "--python", python]
    if os.environ.get("LIVINGPROOF_WHEEL_DIR"):
        install_args.append("--offline")
    install_args.extend([host_wheel, health_wheel, locked_common()])
    run(*install_args)
    run(uv, "pip", "check", "--python", python)

    # Lightweight discovery: group help and bash completion must list `health` without importing it.
    discovery = run(host_bin, "capability", "--help")
    assert "health" in discovery.stdout
    assert "Installed plugin" in discovery.stdout

    probe = (
        "import sys, click; "
        "from livingproof.cli import capability, Plugins; "
        "ctx = click.Context(capability); "
        "names = Plugins().list_commands(ctx); "
        "assert 'health' in names, names; "
        "assert 'livingproof_health' not in sys.modules, 'discovery imported plugin module'"
    )
    run(python, "-c", probe)

    completion_env = {
        **os.environ,
        "_LIVINGPROOF_COMPLETE": "bash_complete",
        "COMP_WORDS": "livingproof capability h",
        "COMP_CWORD": "2",
    }
    completion = run(host_bin, env=completion_env)
    assert "plain,health" in completion.stdout

    # Help and version through both the host CLI and standalone entrypoint.
    host_help = run(host_bin, "capability", "health", "--help")
    standalone_help = run(standalone_bin, "--help")
    assert "Robot wellness" in host_help.stdout
    assert "issue #1" in host_help.stdout
    assert "Robot wellness" in standalone_help.stdout

    host_version = run(host_bin, "capability", "health", "--version")
    standalone_version = run(standalone_bin, "--version")
    assert host_version.stdout == standalone_version.stdout
    assert "livingproof-health, version " in host_version.stdout
    assert "identity source: recorded-build" in host_version.stdout

    # Invoking without a subcommand gives a clear, nonzero command-selection response.
    host_unimpl = run(host_bin, "capability", "health", expected_exit=1)
    assert "Choose a command" in host_unimpl.stderr
    assert "livingproof capability health --help" in host_unimpl.stderr
    assert "Traceback" not in host_unimpl.stderr

    standalone_unimpl = run(standalone_bin, expected_exit=1)
    assert "Choose a command" in standalone_unimpl.stderr
    assert "livingproof-health --help" in standalone_unimpl.stderr
    assert "Traceback" not in standalone_unimpl.stderr

    # Exercise conversion and scenario evaluation through the installed host plugin.
    converted = run(
        host_bin, "capability", "health", "replay", ROOT / "tests/fixtures/simulation-pose.mcap"
    )
    portable = tmp_path / "health.json"
    portable.write_text(converted.stdout)
    sought = run(standalone_bin, "seek", portable, "--time-ns", "4440000000")
    assert json.loads(sought.stdout)["items"]["base_pose"]["position"]["z"] == 0.7464
    verdict = run(
        host_bin,
        "capability",
        "health",
        "assess",
        portable,
        "--minimum-m",
        "0.75",
        "--frame-id",
        "world",
        expected_exit=1,
    )
    assert json.loads(verdict.stdout)["status"] == "FAIL"
