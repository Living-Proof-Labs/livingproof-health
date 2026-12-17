# SPDX-License-Identifier: Apache-2.0
"""Verify release workflow pin, main-push gating, and packaging contract."""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from tools.release_check import main as release_check_main
from tools.release_check import require_verified_release
from tools.smoke import require_recorded_release

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/verify.yml"


def _job_block(text: str, job: str) -> str:
    match = re.search(rf"^  {re.escape(job)}:\n", text, re.MULTILINE)
    assert match, f"job {job} not found"
    start = match.start()
    end = len(text)
    for later in re.finditer(r"^  [A-Za-z0-9_-]+:\s*$", text[match.end() :], re.MULTILINE):
        end = match.end() + later.start()
        break
    return text[start:end]


def test_release_and_publish_run_on_main_pushes_and_not_on_pull_requests():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "\npermissions:\n  contents: read\n" in text
    assert "RELEASES_ENABLED" not in text

    release = _job_block(text, "release")
    assert "needs: verify" in release
    assert "    if: github.event_name == 'push' && github.ref == 'refs/heads/main'\n" in release
    assert "pull_request" not in release
    assert "contents: write" in release
    assert "draft-release: true" in release

    publish = _job_block(text, "publish")
    assert "needs: release" in publish
    assert "    if: needs.release.outputs.draft-created == 'true'\n" in publish
    assert "pull_request" not in publish
    assert "github.event_name" not in publish
    assert "ref: ${{ needs.release.outputs.git-tag }}" in publish
    assert "workflow_dispatch" not in text
    assert "--clobber" not in text
    check = publish.index("python tools/release_check.py")
    package = publish.index("task package")
    smoke = publish.index("task smoke")
    publisher_path = "actions/publish-draft-release"
    publish_action = publish.index(publisher_path)
    assert check < package < smoke < publish_action
    assert text.count("/.github/actions/publish-draft-release@") == 1
    assert "          asset-policy: strict\n" in publish
    assert "VERIFIED_COMMIT: ${{ github.sha }}" in publish
    assert "SOURCE_COMMIT: ${{ github.sha }}" in publish
    assets = re.search(r"          assets: \|\n((?:            .+\n)+)", publish)
    assert assets
    assert assets.group(1).split() == [
        "dist/*.whl",
        "dist/*.tar.gz",
        "dist/livingproof-health-viewer.html",
        "dist/SHA256SUMS",
    ]
    smoke_source = (ROOT / "tools/smoke.py").read_text(encoding="utf-8")
    assert "SOURCE_COMMIT" in smoke_source
    assert "require_recorded_release" in smoke_source

    deploy = _job_block(text, "deploy-docs")
    input_dir = re.search(r"^          main-dir: (.+)$", deploy, re.MULTILINE)
    output_dir = re.search(r"^          output-dir: (.+)$", deploy, re.MULTILINE)
    assert input_dir and output_dir, "publisher needs explicit input and output directories"
    source = input_dir[1]
    assert source != output_dir[1], "publisher clears its output before copying"
    assert f'-C "{source}"' in deploy, "publisher must read the extracted manual"
    assert f'test -f "{source}/index.html"' in deploy
    assert "uses: actions/upload-pages-artifact@" not in deploy, "publisher already uploads Pages"

    branch = (ROOT / ".github/workflows/manual.yml").read_text(encoding="utf-8")
    assert f"main-dir: {source}\n" in branch
    assert f"output-dir: {output_dir[1]}\n" in branch
    assert not re.search(r"uses:\s+actions/deploy-pages@", branch)

    expected_name = "github-pages-${{ github.run_attempt }}"
    shared_deploy = "Living-Proof-Labs/living-proof-labs.github.io/.github/actions/deploy-pages@"
    assert shared_deploy in deploy
    assert f"artifact-name: {expected_name}" in deploy
    assert f"artifact_name: {expected_name}" in deploy
    assert not re.search(r"uses:\s+actions/deploy-pages@", deploy)

    previews = (ROOT / ".github/workflows/manual-previews.yml").read_text(encoding="utf-8")
    assert shared_deploy in previews
    assert f"artifact-name: {expected_name}" in previews
    assert f"artifact_name: {expected_name}" in previews
    assert not re.search(r"uses:\s+actions/deploy-pages@", previews)


def _git(root, *args):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        GIT_AUTHOR_NAME="Fixture",
        GIT_AUTHOR_EMAIL="fixture@example.invalid",
        GIT_COMMITTER_NAME="Fixture",
        GIT_COMMITTER_EMAIL="fixture@example.invalid",
    )
    return subprocess.check_output(
        [
            "git",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "tag.gpgsign=false",
            "-C",
            str(root),
            *args,
        ],
        text=True,
        env=env,
    ).strip()


def _repo(path, *, annotated):
    path.mkdir()
    _git(path, "init", "-b", "main")
    _git(path, "commit", "--allow-empty", "-m", "verified")
    if annotated:
        _git(path, "tag", "-a", "v1.2.3", "-m", "release")
    else:
        _git(path, "tag", "v1.2.3")
    return path, _git(path, "rev-parse", "HEAD")


def test_peeled_tag_and_checkout_must_equal_verified_commit(tmp_path):
    root, commit = _repo(tmp_path / "annotated", annotated=True)
    assert require_verified_release(root, "1.2.3", "v1.2.3", commit) == commit
    tag_object = _git(root, "rev-parse", "refs/tags/v1.2.3")
    assert tag_object != commit
    with pytest.raises(SystemExit, match="must both equal"):
        require_verified_release(root, "1.2.3", "v1.2.3", tag_object)

    light, light_commit = _repo(tmp_path / "lightweight", annotated=False)
    assert require_verified_release(light, "1.2.3", "v1.2.3", light_commit) == light_commit

    untagged = tmp_path / "untagged"
    untagged.mkdir()
    _git(untagged, "init", "-b", "main")
    _git(untagged, "commit", "--allow-empty", "-m", "verified")
    untagged_commit = _git(untagged, "rev-parse", "HEAD")
    with pytest.raises(SystemExit, match="Missing refs/tags/v1.2.3"):
        require_verified_release(untagged, "1.2.3", "v1.2.3", untagged_commit)
    with pytest.raises(SystemExit, match="is not v1.2.3"):
        require_verified_release(root, "1.2.3", "v1.2.4", commit)
    with pytest.raises(SystemExit, match="full verified commit"):
        require_verified_release(root, "1.2.3", "v1.2.3", commit[:12])

    (root / "later.txt").write_text("later\n", encoding="utf-8")
    _git(root, "add", "later.txt")
    _git(root, "commit", "-m", "later")
    with pytest.raises(SystemExit, match="must both equal"):
        require_verified_release(root, "1.2.3", "v1.2.3", commit)
    child = _git(root, "rev-parse", "HEAD")
    with pytest.raises(SystemExit, match="must both equal"):
        require_verified_release(root, "1.2.3", "v1.2.3", child)


def test_release_check_cli_accepts_only_the_verified_tag(tmp_path, monkeypatch):
    root, commit = _repo(tmp_path / "cli", annotated=True)
    monkeypatch.setenv("VERSION", "1.2.3")
    monkeypatch.setenv("RELEASE_TAG", "v1.2.3")
    monkeypatch.setenv("VERIFIED_COMMIT", commit)
    tags_before = _git(root, "tag", "--list")
    release_check_main(root)
    monkeypatch.setenv("VERIFIED_COMMIT", "b" * 40)
    with pytest.raises(SystemExit, match="must both equal"):
        release_check_main(root)
    assert _git(root, "tag", "--list") == tags_before


def test_recorded_release_requires_matching_version_and_revision():
    commit = "a" * 40
    good = {"package_version": "1.2.3", "identity": {"commit": commit, "state": "clean"}}
    require_recorded_release(good, "1.2.3", commit)
    with pytest.raises(SystemExit, match="package_version"):
        require_recorded_release(good, "1.2.4", commit)
    with pytest.raises(SystemExit, match="revision"):
        require_recorded_release(good, "1.2.3", "b" * 40)
    dirty = {"package_version": "1.2.3", "identity": {"commit": commit, "state": "dirty"}}
    with pytest.raises(SystemExit, match="clean"):
        require_recorded_release(dirty, "1.2.3", commit)
    with pytest.raises(SystemExit, match="revision"):
        require_recorded_release({"package_version": "1.2.3"}, "1.2.3", commit)


def test_evidence_gate_keeps_strict_checks_and_exact_count():
    probes = (ROOT / "tools/review/zstd_probes.py").read_text(encoding="utf-8")
    readme = (ROOT / "tools/review/README.md").read_text(encoding="utf-8")
    match = re.search(r"len\(cases\) == (\d+)", probes)
    assert match, "evidence gate must require an exact testcase count"
    count = int(match.group(1))
    assert '"failure", "error", "skipped"' in probes
    assert 'identity["checkout_tree"] == identity["head_tree"]' in probes
    assert "len(resources) == 41" in probes
    assert '["outcome"] == "PASS"' in probes
    assert f"the existing {count} tests" in readme
    assert f"JUnit has {count} passing cases" in readme
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
    collected = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-p",
            "no:cacheprovider",
        ],
        cwd=ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )
    found = re.findall(r"(\d+) tests collected", collected.stdout)
    assert found, collected.stdout
    assert count == int(found[-1])
