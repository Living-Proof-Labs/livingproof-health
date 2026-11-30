// SPDX-License-Identifier: Apache-2.0
// Separate presentation lookup; Replay.seek remains first-at-or-after.
function presentationIndex(rows, time) {
  let lo = 0, hi = rows.length;
  while (lo < hi) {
    const mid = Math.floor((lo + hi) / 2);
    if (BigInt(rows[mid].time_ns) <= time) lo = mid + 1;
    else hi = mid;
  }
  return lo - 1; // Last duplicate in stable file order; -1 before first / empty.
}
if (typeof module !== 'undefined') module.exports = {presentationIndex};

// Local viewer expectation only: never a whole-recording or robot-health grade.
// Orientation rotates body +Z into world +Z; yaw does not change upright tilt.
function assessPosture(row, playhead, criterion) {
  const unavailable = reason => ({status: 'Not assessed', reason});
  if (!criterion) return unavailable('No explicit posture criterion');
  if (criterion.expectation !== 'upright' || criterion.frame_id !== 'world' ||
      !Number.isFinite(criterion.max_tilt_deg) || criterion.max_tilt_deg < 0 || criterion.max_tilt_deg > 180 ||
      typeof criterion.max_age_ns !== 'string' || !/^(0|[1-9][0-9]*)$/.test(criterion.max_age_ns) ||
      typeof criterion.provenance !== 'string' || !criterion.provenance.trim()) {
    return unavailable('Unsupported or incomplete criterion');
  }
  if (!row) return unavailable('No observation at this time');
  const age = playhead - BigInt(row.time_ns);
  if (age < 0n || age > BigInt(criterion.max_age_ns)) return unavailable('Observation outside declared freshness limit');
  const pose = row.items?.base_pose;
  if (pose?.frame_id !== criterion.frame_id) return unavailable('Missing or incompatible orientation frame');
  const q = pose.orientation;
  if (!q || !['x','y','z','w'].every(k => typeof q[k] === 'number' && Number.isFinite(q[k]))) {
    return unavailable('Orientation unavailable');
  }
  const norm = q.x*q.x + q.y*q.y + q.z*q.z + q.w*q.w;
  // Permit rounding of the recorder's six-decimal quaternion, not arbitrary scaling.
  if (Math.abs(norm - 1) > 0.0001) return unavailable('Invalid non-unit quaternion');
  const cosine = Math.max(-1, Math.min(1, 1 - 2*(q.x*q.x + q.y*q.y)/norm));
  const tilt = Math.acos(cosine) * 180 / Math.PI;
  // Compare in degrees, allowing only floating-point roundoff (at most 3.2e-13°).
  const roundoff = 8 * Number.EPSILON * Math.max(1, tilt, criterion.max_tilt_deg);
  return {status: tilt <= criterion.max_tilt_deg + roundoff ? 'PASS' : 'FAIL',
    tilt_deg: tilt, reason: 'Sample only; body +Z relative to world +Z'};
}
if (typeof module !== 'undefined') module.exports.assessPosture = assessPosture;
