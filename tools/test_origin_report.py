# SPDX-License-Identifier: Apache-2.0
"""Tests for tools.origin_report without network or Docker access."""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
import unittest
from pathlib import Path

from tools.origin_report import (
    disable_shim_network,
    main,
    parse_wheel_version,
    select_wheel_checksum,
    verify_run,
)

SAMPLE_SHIM = """#!/usr/bin/env bash
set -euo pipefail
exec docker run --rm -i \\
  --user "$(id -u):$(id -g)" \\
  ghcr.io/living-proof-labs/livingproof:17.9.37 "$@"
"""


def _write_run(
    root: Path,
    *,
    run_id: str = "run-123",
    commit: str = "a" * 40,
    ci_run_url: str = "https://github.com/Living-Proof-Labs/livingproof-health/actions/runs/42",
    verdict: str = "PASS",
    evaluators: list[str] | None = None,
    health_version: str = "1.8.10",
    health_relpath: str = "evaluators/livingproof-health/output/health.json",
    packages: object = None,
) -> Path:
    run_dir = root / "runs" / run_id
    run_dir.mkdir(parents=True)
    provenance: dict[str, object] = {
        "commit": commit,
        "ci_run_url": ci_run_url,
        "packages": (
            packages
            if packages is not None
            else [
                {
                    "distribution": "livingproof-health",
                    "version": health_version,
                    "source": "installed",
                }
            ]
        ),
    }
    run_doc = {
        "id": run_id,
        "verdict": verdict,
        "provenance": provenance,
        "evaluators": [
            {"id": item}
            for item in (
                evaluators
                if evaluators is not None
                else ["livingproof-health", "livingproof-run-integrity", "livingproof-scenario"]
            )
        ],
    }
    (run_dir / "run.json").write_text(json.dumps(run_doc), encoding="utf-8")
    health_path = run_dir / health_relpath
    health_path.parent.mkdir(parents=True, exist_ok=True)
    health_doc = {
        "format": "livingproof-evaluator-health/1",
        "trials": [{"health_version": health_version}],
    }
    health_path.write_text(json.dumps(health_doc), encoding="utf-8")
    return root


class OriginReportTests(unittest.TestCase):
    def test_parse_wheel_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wheel_dir = Path(tmp)
            (wheel_dir / "livingproof_health-1.8.11.dev1-py3-none-any.whl").write_bytes(b"wheel")
            self.assertEqual(parse_wheel_version(wheel_dir), "1.8.11.dev1")

        with tempfile.TemporaryDirectory() as tmp:
            wheel_dir = Path(tmp)
            (wheel_dir / "other-1.0.0-py3-none-any.whl").write_bytes(b"wheel")
            with self.assertRaisesRegex(ValueError, "Unexpected wheel filename"):
                parse_wheel_version(wheel_dir)

        with tempfile.TemporaryDirectory() as tmp:
            wheel_dir = Path(tmp)
            (wheel_dir / "livingproof_health-1.8.10-py3-none-any.whl").write_bytes(b"a")
            (wheel_dir / "livingproof_health-1.8.11-py3-none-any.whl").write_bytes(b"b")
            with self.assertRaisesRegex(ValueError, "exactly 1 wheel"):
                parse_wheel_version(wheel_dir)

    def test_select_wheel_checksum_verifies_and_filters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            wheel_dir = base / "wheel"
            wheel_dir.mkdir()
            wheel_name = "livingproof_health-1.9.0-py3-none-any.whl"
            payload = b"verified-wheel-bytes"
            (wheel_dir / wheel_name).write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            release_sums = base / "SHA256SUMS"
            release_sums.write_text(
                f"{'0' * 64}  livingproof_health-1.9.0.tar.gz\n"
                f"{digest}  {wheel_name}\n"
                f"{'1' * 64}  livingproof-health-viewer.html\n",
                encoding="utf-8",
            )
            self.assertEqual(select_wheel_checksum(release_sums, wheel_dir, wheel_name), digest)
            self.assertEqual(
                (wheel_dir / "SHA256SUMS").read_text(encoding="utf-8"),
                f"{digest}  {wheel_name}\n",
            )

            release_sums.write_text(f"{'f' * 64}  {wheel_name}\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                select_wheel_checksum(release_sums, wheel_dir, wheel_name)

            release_sums.write_text(
                f"{digest}  {wheel_name}\n{digest}  {wheel_name}\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "exactly 1 checksum entry"):
                select_wheel_checksum(release_sums, wheel_dir, wheel_name)

    def test_disable_shim_network_idempotent_and_strict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            shim = Path(tmp) / "livingproof"
            shim.write_text(SAMPLE_SHIM, encoding="utf-8")
            disable_shim_network(shim)
            updated = shim.read_text(encoding="utf-8")
            self.assertIn("exec docker run --rm -i \\\n  --network none \\\n", updated)
            self.assertEqual(shim.stat().st_mode & 0o777, 0o755)
            disable_shim_network(shim)
            self.assertEqual(shim.read_text(encoding="utf-8"), updated)

            shim.write_text(
                SAMPLE_SHIM.replace("  --user ", "  --network host \\\n  --user "),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "Expected only '--network none"):
                disable_shim_network(shim)

            link = Path(tmp) / "shim-link"
            link.symlink_to(shim)
            with self.assertRaisesRegex(ValueError, "regular non-symlink"):
                disable_shim_network(link)

    def test_verify_run_accepts_minimal_evaluators_and_fail_verdict(self) -> None:
        commit = "a" * 40
        url = "https://github.com/Living-Proof-Labs/livingproof-health/actions/runs/42"
        with tempfile.TemporaryDirectory() as tmp:
            results = _write_run(
                Path(tmp),
                verdict="FAIL",
                evaluators=["livingproof-health", "livingproof-run-integrity"],
                health_relpath="evaluators/livingproof-health/health.json",
                packages=[
                    {
                        "distribution": "livingproof-health",
                        "version": "1.8.10",
                        "source": "installed",
                    },
                    {
                        "distribution": "livingproof-evaluator-health",
                        "version": "2.3.28",
                        "source": "image",
                    },
                ],
            )
            summary = verify_run(
                results_dir=results,
                run_id="run-123",
                expected_commit=commit,
                expected_ci_run_url=url,
                expected_health_version="1.8.10",
            )
            self.assertEqual(summary["verdict"], "FAIL")
            self.assertEqual(summary["health_details"], "evaluators/livingproof-health/health.json")

        with tempfile.TemporaryDirectory() as tmp:
            results = _write_run(Path(tmp))
            self.assertEqual(
                main(
                    [
                        "verify-run",
                        "--results-dir",
                        str(results),
                        "--run-id",
                        "run-123",
                        "--expected-commit",
                        commit,
                        "--expected-ci-run-url",
                        url,
                        "--expected-health-version",
                        "1.8.10",
                    ]
                ),
                0,
            )

    def test_verify_run_rejects_disallowed_evaluator_and_mismatched_version(self) -> None:
        commit = "a" * 40
        url = "https://github.com/Living-Proof-Labs/livingproof-health/actions/runs/42"
        with tempfile.TemporaryDirectory() as tmp:
            results = _write_run(
                Path(tmp),
                evaluators=["livingproof-health", "livingproof-run-integrity", "ai-agent"],
            )
            with self.assertRaisesRegex(ValueError, "disallowed evaluators"):
                verify_run(
                    results_dir=results,
                    run_id="run-123",
                    expected_commit=commit,
                    expected_ci_run_url=url,
                    expected_health_version="1.8.10",
                )

        with tempfile.TemporaryDirectory() as tmp:
            results = _write_run(Path(tmp), evaluators=["livingproof-health"])
            with self.assertRaisesRegex(ValueError, "missing required evaluators"):
                verify_run(
                    results_dir=results,
                    run_id="run-123",
                    expected_commit=commit,
                    expected_ci_run_url=url,
                    expected_health_version="1.8.10",
                )

        with tempfile.TemporaryDirectory() as tmp:
            results = _write_run(Path(tmp), health_version="1.8.7")
            with self.assertRaisesRegex(ValueError, "provenance.packages livingproof-health"):
                verify_run(
                    results_dir=results,
                    run_id="run-123",
                    expected_commit=commit,
                    expected_ci_run_url=url,
                    expected_health_version="1.8.10",
                )

        with tempfile.TemporaryDirectory() as tmp:
            results = _write_run(
                Path(tmp),
                health_version="1.8.7",
                packages=[
                    {
                        "distribution": "livingproof-health",
                        "version": "1.8.10",
                        "source": "installed",
                    }
                ],
            )
            with self.assertRaisesRegex(ValueError, "health_version"):
                verify_run(
                    results_dir=results,
                    run_id="run-123",
                    expected_commit=commit,
                    expected_ci_run_url=url,
                    expected_health_version="1.8.10",
                )

        with tempfile.TemporaryDirectory() as tmp:
            results = _write_run(
                Path(tmp),
                packages=[
                    {
                        "distribution": "livingproof-health",
                        "version": "1.8.7",
                        "source": "image",
                    }
                ],
            )
            with self.assertRaisesRegex(ValueError, "provenance.packages livingproof-health"):
                verify_run(
                    results_dir=results,
                    run_id="run-123",
                    expected_commit=commit,
                    expected_ci_run_url=url,
                    expected_health_version="1.8.10",
                )

        with tempfile.TemporaryDirectory() as tmp:
            results = _write_run(Path(tmp), packages=[])
            with self.assertRaisesRegex(ValueError, "Expected exactly 1 livingproof-health"):
                verify_run(
                    results_dir=results,
                    run_id="run-123",
                    expected_commit=commit,
                    expected_ci_run_url=url,
                    expected_health_version="1.8.10",
                )

        with tempfile.TemporaryDirectory() as tmp:
            results = _write_run(
                Path(tmp),
                packages=[
                    {
                        "distribution": "livingproof-health",
                        "version": "1.8.10",
                        "source": "installed",
                    },
                    {
                        "distribution": "livingproof-health",
                        "version": "1.8.10",
                        "source": "image",
                    },
                ],
            )
            with self.assertRaisesRegex(ValueError, "Expected exactly 1 livingproof-health"):
                verify_run(
                    results_dir=results,
                    run_id="run-123",
                    expected_commit=commit,
                    expected_ci_run_url=url,
                    expected_health_version="1.8.10",
                )

        with tempfile.TemporaryDirectory() as tmp:
            results = _write_run(Path(tmp), packages={"livingproof-health": "1.8.10"})
            with self.assertRaisesRegex(TypeError, "must be a list"):
                verify_run(
                    results_dir=results,
                    run_id="run-123",
                    expected_commit=commit,
                    expected_ci_run_url=url,
                    expected_health_version="1.8.10",
                )

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            results = _write_run(base / "results")
            outside = base / "outside"
            outside.mkdir()
            (outside / "health.json").write_text(
                json.dumps(
                    {
                        "format": "livingproof-evaluator-health/1",
                        "trials": [{"health_version": "1.8.10"}],
                    }
                ),
                encoding="utf-8",
            )
            output_dir = results / "runs" / "run-123" / "evaluators/livingproof-health/output"
            (output_dir / "health.json").unlink()
            output_dir.rmdir()
            output_dir.symlink_to(outside)
            with self.assertRaisesRegex(ValueError, "symlink path component"):
                verify_run(
                    results_dir=results,
                    run_id="run-123",
                    expected_commit=commit,
                    expected_ci_run_url=url,
                    expected_health_version="1.8.10",
                )

        with tempfile.TemporaryDirectory() as tmp:
            results = _write_run(Path(tmp), commit="b" * 40)
            with self.assertRaisesRegex(ValueError, "provenance.commit"):
                verify_run(
                    results_dir=results,
                    run_id="run-123",
                    expected_commit=commit,
                    expected_ci_run_url=url,
                    expected_health_version="1.8.10",
                )

        with tempfile.TemporaryDirectory() as tmp:
            results = _write_run(Path(tmp), ci_run_url="https://example.invalid/run")
            with self.assertRaisesRegex(ValueError, "provenance.ci_run_url"):
                verify_run(
                    results_dir=results,
                    run_id="run-123",
                    expected_commit=commit,
                    expected_ci_run_url=url,
                    expected_health_version="1.8.10",
                )


class WorkflowPinsTests(unittest.TestCase):
    def test_renovate_tracks_runtime_image_and_workflows_drop_version_overrides(self) -> None:
        root = Path(__file__).resolve().parents[1]
        renovate = json.loads((root / "renovate.json").read_text(encoding="utf-8"))

        rules = [
            rule
            for rule in renovate["packageRules"]
            if rule.get("matchPackageNames") == ["ghcr.io/living-proof-labs/livingproof"]
            and rule.get("matchManagers") == ["custom.regex"]
        ]
        self.assertEqual(len(rules), 1)
        allowed = rules[0]["allowedVersions"]
        self.assertTrue(allowed.startswith("/") and allowed.endswith("/"))
        allowed_re = re.compile(allowed[1:-1])
        self.assertRegex("18.0.3", allowed_re)
        self.assertNotRegex("17.1.1-development", allowed_re)
        self.assertNotRegex("18.0", allowed_re)
        self.assertNotRegex("latest", allowed_re)

        managers = renovate["customManagers"]
        self.assertEqual(len(managers), 1)
        manager = managers[0]
        self.assertEqual(manager["depNameTemplate"], "ghcr.io/living-proof-labs/livingproof")
        expected_files = [
            ".github/workflows/origin-report.yml",
            ".github/workflows/verify.yml",
            ".github/workflows/manual-previews.yml",
        ]
        for rel in expected_files:
            self.assertTrue(
                any(
                    re.search(pattern[1:-1], rel)
                    for pattern in manager["managerFilePatterns"]
                    if pattern.startswith("/") and pattern.endswith("/")
                ),
                f"{rel} is not covered by customManagers.managerFilePatterns",
            )

        raw_pattern = manager["matchStrings"][0]
        for unsupported in ("(?=", "(?!", "(?<=", "(?<!"):
            self.assertNotIn(unsupported, raw_pattern, "Renovate RE2 rejects lookarounds")
        match_re = re.compile(re.sub(r"\(\?<(?![=!])", "(?P<", raw_pattern))
        image_pins: set[tuple[str, str]] = set()
        report_action_pins: set[str] = set()
        strict_action_re = re.compile(
            r"^[ \t]*uses:[ \t]+Living-Proof-Labs/report-action@([0-9a-f]{40}[ \t]+#[ \t]+v[0-9]+\.[0-9]+\.[0-9]+)[ \t]*$"
        )
        for rel in expected_files:
            text = (root / rel).read_text(encoding="utf-8")
            matches = list(match_re.finditer(text))
            self.assertEqual(len(matches), 1, f"expected 1 runtime image pin in {rel}")
            image_pins.add((matches[0].group("currentValue"), matches[0].group("currentDigest")))
            self.assertNotIn("reporter-version:", text, rel)
            self.assertNotIn("results-version:", text, rel)
            self.assertNotIn("REPORTER_VERSION:", text, rel)
            self.assertNotIn("RESULTS_VERSION:", text, rel)
            action_lines = [
                line for line in text.splitlines() if "Living-Proof-Labs/report-action@" in line
            ]
            self.assertTrue(action_lines, f"no report-action uses found in {rel}")
            for line in action_lines:
                action_match = strict_action_re.match(line)
                self.assertIsNotNone(action_match, f"malformed report-action pin in {rel}: {line}")
                assert action_match is not None
                report_action_pins.add(re.sub(r"[ \t]+", " ", action_match.group(1)))

        self.assertEqual(len(image_pins), 1, f"inconsistent image pins: {image_pins}")
        self.assertEqual(
            len(report_action_pins), 1, f"inconsistent report-action pins: {report_action_pins}"
        )


if __name__ == "__main__":
    unittest.main()
