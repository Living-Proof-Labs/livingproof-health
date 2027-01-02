# Origin verification reports

`livingproof-health` runs its own fresh verification trial at origin using
`Living-Proof-Labs/verify-action` and publishes the rendered report using
`Living-Proof-Labs/report-action` in
[`.github/workflows/origin-report.yml`](../.github/workflows/origin-report.yml).
No runs are copied from `release-qualification` or other downstream
repositories.

This fresh origin report supersedes the local
[recorded-replay demonstration](../examples/recorded-replay/README.md) as
origin proof for released `livingproof-health` versions. The local replay
remains available as an offline fixture and learning walkthrough.

## What runs

- **Configuration:**
  [`reports/verify/walk-hallway-doorway-90cm.json`](../reports/verify/walk-hallway-doorway-90cm.json)
  (Unitree G1 in MuJoCo, `playground` configuration,
  `walk-hallway-doorway-90cm@0.2.0`, world `hallway-open@0.13.0`).
- **Package under test:** On pull requests, the workflow builds the candidate
  `livingproof-health` wheel inside the pinned development image from
  `compose.yml`. After a release is published on `main` (or when triggered via
  `workflow_dispatch`), it downloads the immutable published release wheel and
  verifies its digest against the release `SHA256SUMS`.
- **Runtime:** The verified wheel is overlaid offline onto the digest-pinned
  `livingproof` runtime image (`--network none` is enforced on the container
  shim before `verify-action` runs).
- **Minimal evaluators:** Descriptors are read directly from the packages
  already installed in the pinned runtime image — no supporting evaluator
  descriptors are copied and no supporting evaluator versions are pinned here:
  - `livingproof-health` (records the exact overlaid `livingproof-health`
    version in `health.json`)
  - `livingproof-run-integrity` (proves the run and evidence integrity)
  - `livingproof-scenario` (complementary scenario view)
  - No AI Agent and no human-review evaluators are included.

`tools/origin_report.py` validates provenance (`commit`, `ci_run_url`), the
minimal evaluator set, and the recorded `livingproof-health` version before
the static viewer is assembled. A valid recorded `FAIL` or `INCONCLUSIVE`
verdict is preserved as recorded evidence rather than masked as a tooling
error.

## Published locations

- Versioned reports catalog:
  <https://docs.livingprooflabs.com/livingproof-health/reports/>
- Versioned reports (preserved across manual and preview deploys via
  `report-action` `preserve-previous`):
  `https://docs.livingprooflabs.com/livingproof-health/reports/<version>/index.html#run=<run_id>`
- `report-action` uses the `livingproof-reporter` and `livingproof-results`
  versions bundled inside the digest-pinned `livingproof` runtime image
  (tracked by Renovate `customManagers` in `renovate.json`, with no hardcoded
  version overrides).
- First versioned origin report:
  [v1.9.0](https://docs.livingprooflabs.com/livingproof-health/reports/1.9.0/index.html)
  ([Origin Health report run 53008007038](https://github.com/Living-Proof-Labs/livingproof-health/actions/runs/53008007038)),
  followed by
  [v1.9.1](https://docs.livingprooflabs.com/livingproof-health/reports/1.9.1/index.html)
  ([run 53171096581](https://github.com/Living-Proof-Labs/livingproof-health/actions/runs/53171096581))
  and
  [v1.9.2](https://docs.livingprooflabs.com/livingproof-health/reports/1.9.2/index.html)
  ([run 53244374967](https://github.com/Living-Proof-Labs/livingproof-health/actions/runs/53244374967)).
- Pull request runs do not modify the main site; they attach the raw results
  and assembled HTML report as workflow artifacts
  (`health-origin-results-<run_id>-<run_attempt>` and
  `health-origin-report-<run_id>-<run_attempt>`).

All simulation observations remain simulation evidence only, not physical
robot health measurements or safety certification.

## Manual replay for a published release

To rerun origin verification and republish the report for the current release
on `main`, dispatch **Origin Health report** (`.github/workflows/origin-report.yml`)
from `main` with `release_tag` set to `vX.Y.Z` (or blank for the latest
published release). If `release_tag` points at an older commit than current
`main` (or if `main` advances during a `workflow_run` release verification),
the workflow still verifies and retains the results and report artifacts, but
the deployment lock skips updating GitHub Pages so the published manual never
reverts to an older release.
