# SPDX-License-Identifier: Apache-2.0
"""Exercise the same posture implementation the existing viewer executes."""

from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def test_snapshot_posture_and_gaps():
    script = r"""
const assert = require('node:assert/strict');
const {assessPosture, presentationIndex} = require(process.argv[1]);
const c = {expectation:'upright', frame_id:'world', max_tilt_deg:60,
  max_age_ns:'20', provenance:'Provisional test criterion, not scenario grading'};
const sample = q => ({time_ns:'100',items:{base_pose:{frame_id:'world',orientation:q}}});
const up = sample({x:0,y:0,z:0,w:1});
assert.equal(assessPosture(up,100n,c).status,'PASS');
assert.equal(assessPosture(sample({x:0,y:0,z:1,w:0}),100n,c).status,'PASS');
assert.equal(assessPosture(sample({x:1,y:0,z:0,w:0}),100n,c).status,'FAIL');
const boundary = sample({x:Math.sin(Math.PI/6),y:0,z:0,w:Math.cos(Math.PI/6)});
assert.equal(assessPosture(boundary,100n,c).status,'PASS');
assert.equal(assessPosture(boundary,100n,{...c,max_tilt_deg:59.999}).status,'FAIL');
assert.equal(assessPosture(boundary,100n,{...c,max_tilt_deg:60.001}).status,'PASS');
// Rounded recorder quaternion at 90 degrees, and sign-equivalent rotations.
for (const sign of [1,-1]) {
 const rightAngle=sample({x:sign*0.707107,y:0,z:0,w:sign*0.707107});
 const limit={...c,max_tilt_deg:90};
 assert.equal(assessPosture(rightAngle,100n,limit).status,'PASS');
 assert.equal(assessPosture(rightAngle,100n,{...limit,max_tilt_deg:90-1e-9}).status,'FAIL');
 for (const [degrees,status] of [[89.999999,'PASS'],[90.000001,'FAIL']]) {
  const half=degrees*Math.PI/360;
  const rotated=sample({x:sign*Math.sin(half),y:0,z:0,w:sign*Math.cos(half)});
  assert.equal(assessPosture(rotated,100n,limit).status,status);
 }
}
assert.equal(assessPosture(up,120n,c).status,'PASS');
for (const [row,time,criterion] of [[up,121n,c],[up,99n,c],[null,100n,c],
 [up,100n,null],[{time_ns:'100'},100n,c],
 [sample({x:0,y:0,z:0,w:0}),100n,c],[sample({x:0,y:0,z:0,w:2}),100n,c],
 [sample({x:true,y:0,z:0,w:1}),100n,c],[up,100n,{...c,frame_id:'robot'}],
 [up,100n,{...c,max_tilt_deg:true}],[up,100n,{...c,provenance:''}]]) {
 assert.equal(assessPosture(row,time,criterion).status,'Not assessed');
}
const rows=[up,{...up,time_ns:'1000'}];
assert.equal(assessPosture(rows[presentationIndex(rows,500n)],500n,c).status,'Not assessed');
console.log('all snapshot checks passed');
"""
    result = subprocess.run(
        ["node", "-e", script, str(ROOT / "examples/recorded-replay/presentation.js")],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "all snapshot checks passed" in result.stdout


def test_details_entry_point_binds_local_criterion(tmp_path):
    import hashlib
    import json
    import sys

    from test_details_example import document

    raw = json.dumps(document([{"time_ns": "100"}])).encode()
    source = tmp_path / "health.json"
    source.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    criterion = {
        "expectation": "upright",
        "frame_id": "world",
        "max_tilt_deg": 15,
        "max_age_ns": "0",
        "provenance": "Provisional local hallway expectation",
        "binding": {
            "details_sha256": digest,
            "run_id": "recorded-run",
            "configuration": "stock",
            "trial_index": 1,
        },
    }
    declaration = tmp_path / "criterion.json"
    declaration.write_text(json.dumps(criterion))
    output = tmp_path / "viewer.html"
    command = [
        sys.executable,
        str(ROOT / "examples/recorded-replay/details.py"),
        str(source),
        "--sha256",
        digest,
        "--run-id",
        "recorded-run",
        "--configuration",
        "stock",
        "--trial-index",
        "1",
        "--output",
        str(output),
        "--posture-criterion",
        str(declaration),
    ]
    subprocess.run(command, check=True, capture_output=True, text=True)
    assert '"max_tilt_deg": 15' in output.read_text()
    assert 'id="posture-result"' in output.read_text()
    output.unlink()
    for invalid_index in (True, 1.0, "1"):
        criterion["binding"]["trial_index"] = invalid_index
        declaration.write_text(json.dumps(criterion))
        result = subprocess.run(command, capture_output=True, text=True)
        assert result.returncode == 2
        assert "must bind" in result.stderr
        assert not output.exists()
    criterion["binding"]["trial_index"] = 1
    criterion["binding"]["run_id"] = "another-run"
    declaration.write_text(json.dumps(criterion))
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 2
    assert "must bind" in result.stderr
    assert not output.exists()
    assert source.read_bytes() == raw
