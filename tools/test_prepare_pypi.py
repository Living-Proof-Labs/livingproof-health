# SPDX-License-Identifier: Apache-2.0
"""Exercise Health's pre-publication gates without calling PyPI or GitHub."""

import hashlib
import io
import json
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from tools.prepare_pypi import REPO, SUMS, VIEWER, stage_release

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

    def test_workflow_can_prepare_but_not_publish(self):
        workflow = (
            Path(__file__).resolve().parents[1] / ".github/workflows/publish-pypi.yml"
        ).read_text()
        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("github.ref == 'refs/heads/main' && github.ref_protected", workflow)
        self.assertNotIn("id-token: write", workflow)
        self.assertNotIn("pypa/gh-action-pypi-publish", workflow)
        self.assertIn("branch=main&status=success", workflow)
        self.assertIn("--index-url https://pypi.org/simple", workflow)


if __name__ == "__main__":
    unittest.main()
