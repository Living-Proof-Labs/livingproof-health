# SPDX-License-Identifier: Apache-2.0
"""Use uv.lock as the single source of truth for the checksum-pinned host wheel."""

import hashlib
import os
from pathlib import Path
import sys
import tomllib
from urllib.parse import urlsplit
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]


def locked_package(name: str) -> dict:
    packages = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]
    (package,) = (item for item in packages if item["name"] == name)
    return package


def obtain_host_wheel(destination: Path) -> Path:
    host = locked_package("livingproof")
    (wheel,) = host["wheels"]
    url = wheel["url"]
    filename = Path(urlsplit(url).path).name
    expected = f"livingproof-{host['version']}-py3-none-any.whl"
    source = host["source"]
    registry_wheel = (
        source == {"registry": "https://pypi.org/simple"}
        and urlsplit(url).scheme == "https"
        and urlsplit(url).netloc == "files.pythonhosted.org"
    )
    if filename != expected or not (url == source.get("url") or registry_wheel):
        raise SystemExit("uv.lock does not describe the supported Living Proof wheel")
    algorithm, digest = wheel["hash"].split(":", 1)
    if algorithm != "sha256":
        raise SystemExit("Expected a SHA-256 checksum for the locked Living Proof wheel")

    target = destination / filename
    wheel_dir = os.environ.get("LIVINGPROOF_WHEEL_DIR")
    if wheel_dir:
        content = (Path(wheel_dir) / filename).read_bytes()
    else:
        with urlopen(url, timeout=60) as response:
            content = response.read()
    if hashlib.sha256(content).hexdigest() != digest:
        raise SystemExit(f"{filename} does not match the checksum in uv.lock")
    target.write_bytes(content)
    return target


def locked_common() -> str:
    return f"livingproof-common=={locked_package('livingproof-common')['version']}"


if __name__ == "__main__":
    destination = Path(sys.argv[1])
    destination.mkdir(parents=True, exist_ok=True)
    print(obtain_host_wheel(destination))
