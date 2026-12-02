# SPDX-License-Identifier: Apache-2.0
import hashlib

import pytest

from tools import host_wheel


@pytest.mark.parametrize("registry", [False, True])
def test_locked_host_source_and_bytes(tmp_path, monkeypatch, registry):
    filename = "livingproof-2.2.8-py3-none-any.whl"
    url = f"https://files.pythonhosted.org/packages/{filename}"
    source = {"registry": "https://pypi.org/simple"} if registry else {"url": url}
    data = b"controlled wheel fixture"
    package = {
        "version": "2.2.8",
        "source": source,
        "wheels": [{"url": url, "hash": "sha256:" + hashlib.sha256(data).hexdigest()}],
    }
    monkeypatch.setattr(host_wheel, "locked_package", lambda name: package)
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    (wheels / filename).write_bytes(data)
    monkeypatch.setenv("LIVINGPROOF_WHEEL_DIR", str(wheels))
    assert host_wheel.obtain_host_wheel(tmp_path).read_bytes() == data
    (wheels / filename).write_bytes(b"tampered")
    with pytest.raises(SystemExit, match="checksum"):
        host_wheel.obtain_host_wheel(tmp_path)
    package["source"] = {"registry": "https://unapproved.invalid/simple"}
    with pytest.raises(SystemExit, match="supported"):
        host_wheel.obtain_host_wheel(tmp_path)
