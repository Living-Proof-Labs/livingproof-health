# SPDX-License-Identifier: Apache-2.0
"""Stage exactly the authenticated Health wheel and source archive for PyPI."""

import argparse
from email.parser import BytesParser
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import tarfile
import tomllib
from zipfile import ZipFile

from tools.release_check import COMMIT, SEMVER
from tools.smoke import require_recorded_release

REPO = "Living-Proof-Labs/livingproof-health"
SUMS = "SHA256SUMS"
VIEWER = "livingproof-health-viewer.html"


def _digest(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected regular file {path.name}")
    with path.open("rb") as stream:
        return sha256(stream.read()).hexdigest()


def _index_requirements(requirements: list[str]) -> None:
    if any("@" in requirement.split(";", 1)[0] for requirement in requirements):
        raise ValueError("Distribution requirements must resolve from PyPI without direct URLs")


def _check_package_metadata(wheel: Path, sdist: Path, version: str, commit: str) -> None:
    root = f"livingproof_health-{version}"
    with ZipFile(wheel) as archive:
        metadata = BytesParser().parsebytes(archive.read(f"{root}.dist-info/METADATA"))
        if metadata["Name"] != "livingproof-health" or metadata["Version"] != version:
            raise ValueError("Wheel metadata must match the project and release version")
        _index_requirements(metadata.get_all("Requires-Dist", []))
        wheel_provenance = json.loads(archive.read("livingproof_health/_build_provenance.json"))
        require_recorded_release(wheel_provenance, version, commit)
    with tarfile.open(sdist) as archive:
        for name in (
            "pyproject.toml",
            "PKG-INFO",
            "src/livingproof_health/_build_provenance.json",
        ):
            members = [m for m in archive if m.name == f"{root}/{name}"]
            if len(members) != 1 or not members[0].isfile():
                raise ValueError(f"Expected one regular {name} in source archive")
            stream = archive.extractfile(members[0])
            assert stream is not None
            data = stream.read()
            if name == "pyproject.toml":
                setup = tomllib.loads(data.decode("utf-8"))
                _index_requirements(setup["build-system"]["requires"])
            elif name == "PKG-INFO":
                meta = BytesParser().parsebytes(data)
                if meta["Name"] != "livingproof-health" or meta["Version"] != version:
                    raise ValueError("Source metadata must match the project and release version")
                _index_requirements(meta.get_all("Requires-Dist", []))
            elif json.loads(data) != wheel_provenance:
                raise ValueError("Source archive provenance differs from the authenticated wheel")


def stage_release(
    release: dict, directory: Path, output: Path, *, version: str, commit: str
) -> list[str]:
    if not SEMVER.fullmatch(version) or not COMMIT.fullmatch(commit):
        raise ValueError("Use a stable X.Y.Z version and a full source commit")
    tag = f"v{version}"
    if (
        release.get("url", "").split("/releases/")[0] != f"https://api.github.com/repos/{REPO}"
        or release.get("tag_name") != tag
        or release.get("immutable") is not True
        or release.get("draft") is not False
        or release.get("prerelease") is not False
        or not release.get("published_at")
    ):
        raise ValueError(f"Expected the immutable, published Health release {tag}")
    wheel = f"livingproof_health-{version}-py3-none-any.whl"
    sdist = f"livingproof_health-{version}.tar.gz"
    expected = {wheel, sdist, SUMS, VIEWER}
    assets = release["assets"]
    digests = {asset["name"]: asset["digest"] for asset in assets}
    if len(assets) != len(digests) or digests.keys() != expected:
        raise ValueError("Unexpected, duplicate or missing GitHub release assets")
    if {path.name for path in directory.iterdir()} != {wheel, sdist, SUMS}:
        raise ValueError("Download exactly the Health wheel, source archive and SHA256SUMS")
    actual = {name: _digest(directory / name) for name in (wheel, sdist, SUMS)}
    if any(f"sha256:{digest}" != digests[name] for name, digest in actual.items()):
        raise ValueError("Downloaded bytes do not match the GitHub asset digests")
    lines = (directory / SUMS).read_text(encoding="utf-8").splitlines()
    if (
        len(lines) != 3
        or set(lines)
        != {
            f"{actual[wheel]}  {wheel}",
            f"{actual[sdist]}  {sdist}",
            f"{digests[VIEWER].removeprefix('sha256:')}  {VIEWER}",
        }
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", digests[VIEWER])
    ):
        raise ValueError("SHA256SUMS does not match the exact GitHub release manifest")
    _check_package_metadata(directory / wheel, directory / sdist, version, commit)

    output.mkdir()
    for name in (wheel, sdist):
        shutil.copyfile(directory / name, output / name)
    return [f"{actual[name]}  {name}" for name in (wheel, sdist)]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        checksums = stage_release(
            json.loads(args.release.read_bytes()),
            args.input,
            args.output,
            version=os.environ["VERSION"],
            commit=os.environ["SOURCE_COMMIT"],
        )
    except (KeyError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as outputs:
        print("checksums<<HEALTH_CHECKSUMS", *checksums, "HEALTH_CHECKSUMS", sep="\n", file=outputs)


if __name__ == "__main__":
    main()
