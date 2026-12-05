# SPDX-License-Identifier: Apache-2.0
"""Exercise Health's pre-publication gates without calling PyPI or GitHub."""

import hashlib
import io
import json
import re
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from tools.prepare_pypi import REPO, SUMS, VIEWER, stage_release
from tools.pypi_handoff import STABLE

VERSION = "1.5.0"
COMMIT = "a" * 40
BASE = f"livingproof_health-{VERSION}"
WHEEL = BASE + "-py3-none-any.whl"
SDIST = BASE + ".tar.gz"
METADATA = b"Name: livingproof-health\nVersion: 1.5.0\nRequires-Dist: livingproof-common>=1.0.51\n"


def _fixture(tmp_path, *, direct=False, wheel_commit=COMMIT, source_commit=COMMIT):
    source = tmp_path / "input"
    source.mkdir()

    def record(revision):
        return json.dumps(
            {"package_version": VERSION, "identity": {"commit": revision, "state": "clean"}}
        ).encode()

    with ZipFile(source / WHEEL, "w") as wheel:
        wheel.writestr(f"{BASE}.dist-info/METADATA", METADATA)
        wheel.writestr(
            "livingproof_health/_build_provenance.json",
            record(wheel_commit),
        )
    requirement = (
        "livingproof-common @ https://example.invalid/common.whl"
        if direct
        else ("livingproof-common>=1.0.51")
    )
    build = f'[build-system]\nrequires = ["{requirement}"]\n'.encode()
    with tarfile.open(source / SDIST, "w:gz") as archive:
        for name, data in (
            ("PKG-INFO", METADATA),
            ("pyproject.toml", build),
            ("src/livingproof_health/_build_provenance.json", record(source_commit)),
        ):
            entry = tarfile.TarInfo(f"{BASE}/{name}")
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))
    data = {
        WHEEL: (source / WHEEL).read_bytes(),
        SDIST: (source / SDIST).read_bytes(),
        VIEWER: b"viewer is not shipped to PyPI",
    }
    checksums = "".join(
        f"{hashlib.sha256(value).hexdigest()}  {name}\n" for name, value in data.items()
    )
    data[SUMS] = checksums.encode()
    (source / SUMS).write_bytes(data[SUMS])
    release = {
        "url": f"https://api.github.com/repos/{REPO}/releases/123",
        "tag_name": f"v{VERSION}",
        "immutable": True,
        "draft": False,
        "prerelease": False,
        "published_at": "2026-12-02T00:00:00Z",
        "assets": [
            {"name": name, "digest": f"sha256:{hashlib.sha256(value).hexdigest()}"}
            for name, value in data.items()
        ],
    }
    return source, release


class PreparePypiTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name)
        self.output = self.scratch / "pypi-dist"

    def test_stages_only_exact_wheel_and_source_bytes(self):
        source, release = _fixture(self.scratch)
        entries = stage_release(release, source, self.output, version=VERSION, commit=COMMIT)
        self.assertEqual({p.name for p in self.output.iterdir()}, {WHEEL, SDIST})
        for name in (WHEEL, SDIST):
            self.assertEqual((self.output / name).read_bytes(), (source / name).read_bytes())
            digest = hashlib.sha256((source / name).read_bytes()).hexdigest()
            self.assertIn(f"{digest}  {name}", entries)

    def test_refuses_wrong_release_metadata(self):
        source, release = _fixture(self.scratch)
        mutations = (
            ({"immutable": False}, "immutable"),
            ({"draft": True}, "immutable"),
            ({"prerelease": True}, "immutable"),
            ({"tag_name": "v1.5.1"}, "immutable"),
            ({"url": "https://api.github.com/repos/elsewhere/example/releases/123"}, "immutable"),
            ({"assets": []}, "missing"),
        )
        for mutation, error in mutations:
            with self.subTest(mutation=mutation), self.assertRaisesRegex(ValueError, error):
                stage_release(
                    {**release, **mutation}, source, self.output, version=VERSION, commit=COMMIT
                )
            self.assertFalse(self.output.exists())

    def test_refuses_changed_download(self):
        source, release = _fixture(self.scratch)
        (source / WHEEL).write_bytes(b"not part of the release")
        with self.assertRaisesRegex(ValueError, "asset digests"):
            stage_release(release, source, self.output, version=VERSION, commit=COMMIT)
        self.assertFalse(self.output.exists())

    def test_refuses_extra_download(self):
        source, release = _fixture(self.scratch)
        (source / "extra.whl").write_bytes(b"not part of the release")
        with self.assertRaisesRegex(ValueError, "Download exactly"):
            stage_release(release, source, self.output, version=VERSION, commit=COMMIT)
        self.assertFalse(self.output.exists())

    def test_refuses_wrong_wheel_embedded_commit(self):
        source, release = _fixture(self.scratch, wheel_commit="b" * 40)
        with self.assertRaisesRegex(SystemExit, "Expected revision"):
            stage_release(release, source, self.output, version=VERSION, commit=COMMIT)

    def test_refuses_source_provenance_that_differs_from_wheel(self):
        source, release = _fixture(self.scratch, source_commit="b" * 40)
        with self.assertRaisesRegex(ValueError, "Source archive provenance differs"):
            stage_release(release, source, self.output, version=VERSION, commit=COMMIT)

    def test_refuses_source_install_that_needs_direct_url(self):
        source, release = _fixture(self.scratch, direct=True)
        with self.assertRaisesRegex(ValueError, "without direct URLs"):
            stage_release(release, source, self.output, version=VERSION, commit=COMMIT)

    def test_handoff_and_publisher_are_separated(self):
        root = Path(__file__).resolve().parents[1]
        workflows = root / ".github/workflows"
        receiver = (workflows / "publish-pypi.yml").read_text()
        relay = (workflows / "dispatch-pypi.yml").read_text()
        staging, validation = receiver.split("\n  verify-archives:\n")
        validation, publisher = validation.split("\n  publish:\n")
        archive_check = (root / "tools/check_pypi_archives.sh").read_text()
        identify, dispatch = relay.split("\n  dispatch:\n")

        self.assertIn("workflow_run:", identify)
        self.assertIn("github.event.workflow_run.conclusion == 'success'", identify)
        self.assertNotIn("actions: write", identify)
        self.assertIn("actions: write", dispatch)
        self.assertNotIn("id-token:", relay)
        (preset,) = json.loads((root / "renovate.json").read_text())["extends"]
        source, _, tag = preset.partition("#")
        self.assertEqual(
            source, "github>Living-Proof-Labs/collaboration-guidelines:renovate-preset"
        )
        self.assertIsNotNone(STABLE.fullmatch(tag))
        dispatch_action = (
            "      - uses: Living-Proof-Labs/collaboration-guidelines/"
            f".github/actions/dispatch-pypi@{tag}"
        )
        self.assertRegex(dispatch, rf"(?m)^{re.escape(dispatch_action)}[ \t]*$")

        self.assertIn("workflow_dispatch:", staging)
        self.assertIn("python3 -m tools.pypi_handoff authenticate", staging)
        self.assertIn("--index-url https://pypi.org/simple", archive_check)
        self.assertIn("uv --no-config venv", archive_check)
        self.assertIn("uv --no-config pip check", archive_check)
        self.assertIn("is_relative_to(Path(sys.prefix).resolve())", archive_check)
        self.assertIn('saved["identity"]["commit"] == commit', archive_check)
        self.assertIn('"$environment/bin/livingproof-health" --help', archive_check)
        self.assertIn("needs: prepare", validation)
        for architecture in ("amd64", "arm64"):
            self.assertIn(f"architecture: {architecture}", validation)
        self.assertIn("artifact-ids: ${{ needs.prepare.outputs.artifact-id }}", validation)
        self.assertIn("checksums: ${{ needs.prepare.outputs.checksums }}", validation)
        self.assertIn("Dockerfile", validation)
        self.assertIn("docker run --rm", validation)
        self.assertIn("/archives:ro", validation)
        self.assertIn('bash /health-check.sh /archives "${TAG#v}" "$SOURCE_COMMIT"', validation)
        metadata = (
            r"(?m)^      - uses: Living-Proof-Labs/collaboration-guidelines/"
            r"\.github/actions/check-pypi-metadata@[0-9a-f]{40} # v[0-9]+\.[0-9]+\.[0-9]+$"
        )
        (metadata_step,) = re.findall(metadata, validation)
        self.assertLess(validation.index("/verify-pypi@"), validation.index(metadata_step))
        self.assertLess(
            validation.index("uses: astral-sh/setup-uv@"), validation.index(metadata_step)
        )
        self.assertLess(validation.index(metadata_step), validation.index("docker run --rm"))
        self.assertNotIn("twine check", staging + validation)
        self.assertNotIn("check-pypi-metadata", publisher)
        self.assertIn("retention-days: 30", staging)
        self.assertNotIn("id-token:", staging + validation)
        self.assertNotIn("GH_TOKEN:", validation)
        self.assertIn("needs: [prepare, verify-archives]", publisher)
        for job in (staging, publisher):
            self.assertIn("github.ref == 'refs/heads/main' && github.ref_protected", job)
            self.assertIn("github.actor == 'github-actions[bot]'", job)
        self.assertIn("id-token: write", publisher)
        self.assertIn("environment: pypi", publisher)
        self.assertIn("artifact-ids: ${{ needs.prepare.outputs.artifact-id }}", publisher)
        self.assertIn("checksums: ${{ needs.prepare.outputs.checksums }}", publisher)
        self.assertNotIn("/publish-pypi@", publisher)
        self.assertNotIn("actions/checkout", publisher)
        self.assertNotIn("run:", publisher)

        verify = (
            "        uses: Living-Proof-Labs/collaboration-guidelines/.github/actions/verify-pypi@"
        )
        upload = (
            "        uses: pypa/gh-action-pypi-publish@"
            "7245906fb61fa33a13554f9d5fb856fe61758086 # v1.14.3"
        )
        self.assertRegex(publisher, rf"(?m)^{verify}[0-9a-f]{{40}}(?: #[^\n]*)?$")
        self.assertEqual(publisher.count(upload), 1)
        download_step, guard_step, upload_step = publisher.split("\n      - ")[1:]
        self.assertIn("uses: actions/download-artifact@", download_step)
        self.assertIn(verify, guard_step)
        self.assertIn("checksums: ${{ needs.prepare.outputs.checksums }}", guard_step)
        self.assertIn(upload, upload_step)
        self.assertIn("packages-dir: pypi-dist/", upload_step)
        self.assertNotIn("if:", guard_step + upload_step)
        self.assertNotIn("continue-on-error:", guard_step + upload_step)


if __name__ == "__main__":
    unittest.main()
