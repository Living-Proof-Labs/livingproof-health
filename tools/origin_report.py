# SPDX-License-Identifier: Apache-2.0
"""Helpers for the livingproof-health origin verify-action and report-action workflow."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

WHEEL_PREFIX = "livingproof_health-"
WHEEL_SUFFIX = "-py3-none-any.whl"
SUMS_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+[* ]?(.+)$")
VERSION_RE = re.compile(
    r"^[0-9]+(?:\.[0-9]+)*(?:(?:a|b|rc)[0-9]+)?(?:\.post[0-9]+)?(?:\.dev[0-9]+)?$"
)
REQUIRED_EVALUATORS = frozenset({"livingproof-health", "livingproof-run-integrity"})
ALLOWED_EVALUATORS = REQUIRED_EVALUATORS | frozenset({"livingproof-scenario"})
VALID_VERDICTS = frozenset({"PASS", "FAIL", "INCONCLUSIVE"})
SHIM_MARKER = "exec docker run --rm -i \\\n"
SHIM_EXACT_MARKER = "exec docker run --rm -i \\"
NETWORK_FLAG_RE = re.compile(r"(?:^|\s)--net(?:work)?(?:\s|=|$)")


def _require_regular_file(path: Path, label: str) -> None:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected regular non-symlink {label}: {path}")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parse_version_from_wheel_name(name: str) -> str:
    if not (name.startswith(WHEEL_PREFIX) and name.endswith(WHEEL_SUFFIX)):
        raise ValueError(
            f"Unexpected wheel filename {name!r}; expected {WHEEL_PREFIX}<version>{WHEEL_SUFFIX}."
        )
    version = name[len(WHEEL_PREFIX) : -len(WHEEL_SUFFIX)]
    if not VERSION_RE.fullmatch(version):
        raise ValueError(f"Invalid wheel version {version!r} in {name!r}.")
    return version


def parse_wheel_version(wheel_dir: Path) -> str:
    """Return the version from the single pure-Python livingproof-health wheel in wheel_dir."""
    if wheel_dir.is_symlink() or not wheel_dir.is_dir():
        raise ValueError(f"Expected regular non-symlink wheel directory: {wheel_dir}")
    wheels = sorted(wheel_dir.glob("*.whl"))
    if len(wheels) != 1:
        raise ValueError(f"Expected exactly 1 wheel in {wheel_dir}, found {len(wheels)}.")
    wheel = wheels[0]
    _require_regular_file(wheel, "wheel")
    return _parse_version_from_wheel_name(wheel.name)


def select_wheel_checksum(release_sums: Path, wheel_dir: Path, wheel_name: str) -> str:
    """Verify wheel_name against release_sums and write a wheel-only SHA256SUMS into wheel_dir."""
    _parse_version_from_wheel_name(wheel_name)
    _require_regular_file(release_sums, "release SHA256SUMS")
    if wheel_dir.is_symlink() or not wheel_dir.is_dir():
        raise ValueError(f"Expected regular non-symlink wheel directory: {wheel_dir}")

    wheel_path = wheel_dir / wheel_name
    _require_regular_file(wheel_path, "wheel")

    other_wheels = [p.name for p in wheel_dir.glob("*.whl") if p.name != wheel_name]
    if other_wheels:
        raise ValueError(f"Unexpected extra wheels in {wheel_dir}: {other_wheels}")

    matches: list[str] = []
    for raw_line in release_sums.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = SUMS_LINE_RE.fullmatch(line)
        if match is None:
            raise ValueError(f"Malformed SHA256SUMS line in {release_sums}: {raw_line!r}")
        digest, name = match.group(1).lower(), match.group(2).strip()
        if name == wheel_name:
            matches.append(digest)

    if len(matches) != 1:
        raise ValueError(
            f"Expected exactly 1 checksum entry for {wheel_name} in {release_sums}, "
            f"found {len(matches)}."
        )

    expected = matches[0]
    actual = _sha256_file(wheel_path)
    if actual != expected:
        raise ValueError(
            f"SHA-256 mismatch for {wheel_name}: expected {expected}, computed {actual}."
        )

    sums_path = wheel_dir / "SHA256SUMS"
    if sums_path.is_symlink():
        raise ValueError(f"Refusing to overwrite symlink {sums_path}")
    fd, tmp_name = tempfile.mkstemp(dir=wheel_dir, prefix=".SHA256SUMS.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(f"{expected}  {wheel_name}\n")
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, sums_path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise
    return expected


def disable_shim_network(shim: Path) -> None:
    """Inject '--network none' into the generated livingproof container shim."""
    if shim.parent.is_symlink() or not shim.parent.is_dir():
        raise ValueError(
            f"Expected regular non-symlink directory at {shim.parent}; "
            "refusing to run verify-action without --network none."
        )
    _require_regular_file(shim, "shim")
    text = shim.read_bytes().decode("utf-8")
    if "\r" in text:
        raise ValueError(f"Unexpected CR line ending in {shim}.")

    code_lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    docker_runs = [line for line in code_lines if re.search(r"\bdocker\s+run\b", line)]
    if len(docker_runs) != 1:
        raise ValueError(
            f"Expected exactly 1 'docker run' line in {shim}, found {len(docker_runs)}."
        )
    if text.count(SHIM_MARKER) != 1 or code_lines.count(SHIM_EXACT_MARKER) != 1:
        raise ValueError(f"Expected exactly 1 {SHIM_MARKER!r} line in {shim}.")

    net_flags = [line.strip() for line in code_lines if NETWORK_FLAG_RE.search(line)]
    if net_flags:
        if net_flags != ["--network none \\"] or f"{SHIM_MARKER}  --network none \\\n" not in text:
            raise ValueError(
                f"Expected only '--network none \\' immediately after docker run in {shim}, "
                f"found {net_flags!r}."
            )
        if stat.S_IMODE(shim.lstat().st_mode) != 0o755:
            shim.chmod(0o755)
        return

    updated = text.replace(SHIM_MARKER, f"{SHIM_MARKER}  --network none \\\n", 1)
    fd, tmp_name = tempfile.mkstemp(dir=shim.parent, prefix=".livingproof.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(updated)
        os.chmod(tmp_name, 0o755)
        os.replace(tmp_name, shim)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


def _load_json_object(path: Path, label: str) -> dict[str, object]:
    _require_regular_file(path, label)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TypeError(f"Expected JSON object in {label}: {path}")
    return data


def _reject_symlink_components(base: Path, relpath: Path) -> None:
    current = base
    for part in relpath.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"Refusing symlink path component: {current}")


def _find_health_details(run_dir: Path) -> Path:
    run_root = run_dir.resolve()
    candidates = (
        Path("evaluators/livingproof-health/output/health.json"),
        Path("evaluators/livingproof-health/health.json"),
    )
    for relpath in candidates:
        _reject_symlink_components(run_dir, relpath)
        candidate = run_dir / relpath
        if candidate.is_file():
            if not candidate.resolve().is_relative_to(run_root):
                raise ValueError(f"Health details path escapes run directory: {candidate}")
            return candidate
    raise ValueError(
        "Missing Health details file under evaluators/livingproof-health/ "
        f"(checked {', '.join(rel.as_posix() for rel in candidates)})."
    )


def verify_run(
    *,
    results_dir: Path,
    run_id: str,
    expected_commit: str,
    expected_ci_run_url: str,
    expected_health_version: str,
) -> dict[str, object]:
    """Validate provenance, evaluator scope, and Health version for an origin run."""
    if not run_id or "/" in run_id or "\\" in run_id or run_id in {".", ".."}:
        raise ValueError(f"Invalid run_id: {run_id!r}")
    if results_dir.is_symlink() or not results_dir.is_dir():
        raise ValueError(f"Expected regular non-symlink results directory: {results_dir}")
    runs_dir = results_dir / "runs"
    if runs_dir.is_symlink() or not runs_dir.is_dir():
        raise ValueError(f"Expected regular non-symlink runs directory: {runs_dir}")
    run_dir = runs_dir / run_id
    if run_dir.is_symlink() or not run_dir.is_dir():
        raise ValueError(f"Missing run directory: {run_dir}")

    run_doc = _load_json_object(run_dir / "run.json", "run.json")
    if run_doc.get("id") != run_id:
        raise ValueError(f"run.json id {run_doc.get('id')!r} does not match expected {run_id!r}.")

    verdict = run_doc.get("verdict")
    if not isinstance(verdict, str) or verdict not in VALID_VERDICTS:
        raise ValueError(
            f"run.json verdict {verdict!r} is missing or invalid; expected one of {sorted(VALID_VERDICTS)}."
        )

    provenance = run_doc.get("provenance")
    if not isinstance(provenance, dict):
        raise TypeError("run.json is missing provenance object.")
    if provenance.get("commit") != expected_commit:
        raise ValueError(
            f"run.json provenance.commit {provenance.get('commit')!r} does not match "
            f"expected {expected_commit!r}."
        )
    if provenance.get("ci_run_url") != expected_ci_run_url:
        raise ValueError(
            f"run.json provenance.ci_run_url {provenance.get('ci_run_url')!r} does not match "
            f"expected {expected_ci_run_url!r}."
        )

    packages = provenance.get("packages")
    if not isinstance(packages, list):
        raise TypeError("run.json provenance.packages must be a list.")
    health_entries = [
        entry
        for entry in packages
        if isinstance(entry, dict) and entry.get("distribution") == "livingproof-health"
    ]
    if len(health_entries) != 1:
        raise ValueError(
            f"Expected exactly 1 livingproof-health entry in run.json provenance.packages, "
            f"found {len(health_entries)}."
        )
    recorded_ver = health_entries[0].get("version")
    if recorded_ver != expected_health_version:
        raise ValueError(
            f"run.json provenance.packages livingproof-health version is {recorded_ver!r}, "
            f"expected {expected_health_version!r}."
        )

    evaluators = run_doc.get("evaluators")
    if not isinstance(evaluators, list) or not evaluators:
        raise ValueError("run.json must list at least one evaluator.")
    evaluator_ids: list[str] = []
    for entry in evaluators:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            raise TypeError(f"Malformed evaluator entry in run.json: {entry!r}")
        evaluator_ids.append(entry["id"])

    id_set = set(evaluator_ids)
    if len(id_set) != len(evaluator_ids):
        raise ValueError(f"Duplicate evaluator IDs in run.json: {evaluator_ids}")
    missing = sorted(REQUIRED_EVALUATORS - id_set)
    if missing:
        raise ValueError(f"run.json is missing required evaluators: {missing}")
    unexpected = sorted(id_set - ALLOWED_EVALUATORS)
    if unexpected:
        raise ValueError(
            f"run.json contains disallowed evaluators for origin Health report: {unexpected}"
        )

    health_path = _find_health_details(run_dir)
    health_doc = _load_json_object(health_path, "health.json")
    if health_doc.get("format") != "livingproof-evaluator-health/1":
        raise ValueError(f"Unexpected health.json format: {health_doc.get('format')!r}")
    trials = health_doc.get("trials")
    if not isinstance(trials, list) or not trials:
        raise ValueError("health.json must contain a non-empty trials list.")
    for index, trial in enumerate(trials):
        if not isinstance(trial, dict):
            raise TypeError(f"health.json trials[{index}] must be a JSON object.")
        if trial.get("health_version") != expected_health_version:
            raise ValueError(
                f"health.json trials[{index}].health_version is {trial.get('health_version')!r}, "
                f"expected {expected_health_version!r}."
            )

    return {
        "run_id": run_id,
        "verdict": verdict,
        "evaluators": sorted(id_set),
        "health_version": expected_health_version,
        "health_details": health_path.relative_to(run_dir).as_posix(),
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m tools.origin_report",
        description="Validate origin Health report wheels, container shims, and recorded runs.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    parse_cmd = sub.add_parser("parse-wheel-version", help="Read version from one wheel directory.")
    parse_cmd.add_argument("wheel_dir", type=Path)

    checksum_cmd = sub.add_parser(
        "select-wheel-checksum",
        help="Verify one wheel against a release SHA256SUMS and write a wheel-only SHA256SUMS.",
    )
    checksum_cmd.add_argument("release_sums", type=Path)
    checksum_cmd.add_argument("wheel_dir", type=Path)
    checksum_cmd.add_argument("wheel_name")

    shim_cmd = sub.add_parser(
        "disable-shim-network",
        help="Inject '--network none' into the generated livingproof container shim.",
    )
    shim_cmd.add_argument("shim_path", type=Path)

    verify_cmd = sub.add_parser(
        "verify-run",
        help="Check provenance, minimal evaluators, and recorded livingproof-health version.",
    )
    verify_cmd.add_argument("--results-dir", type=Path, required=True)
    verify_cmd.add_argument("--run-id", required=True)
    verify_cmd.add_argument("--expected-commit", required=True)
    verify_cmd.add_argument("--expected-ci-run-url", required=True)
    verify_cmd.add_argument("--expected-health-version", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "parse-wheel-version":
            print(parse_wheel_version(args.wheel_dir))
        elif args.command == "select-wheel-checksum":
            print(select_wheel_checksum(args.release_sums, args.wheel_dir, args.wheel_name))
        elif args.command == "disable-shim-network":
            disable_shim_network(args.shim_path)
        elif args.command == "verify-run":
            summary = verify_run(
                results_dir=args.results_dir,
                run_id=args.run_id,
                expected_commit=args.expected_commit,
                expected_ci_run_url=args.expected_ci_run_url,
                expected_health_version=args.expected_health_version,
            )
            print(json.dumps(summary, sort_keys=True))
    except (ValueError, TypeError, OSError, json.JSONDecodeError) as exc:
        print(f"origin-report: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
