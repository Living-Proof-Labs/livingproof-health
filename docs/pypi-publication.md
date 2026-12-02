<!-- SPDX-License-Identifier: Apache-2.0 -->

# Health publication to PyPI

The GitHub release remains the source of the wheel and source archive. Its
viewer and checksum manifest stay on GitHub. After a protected-main Verify
run has completed successfully, the separate dispatch workflow checks that
its GitHub publisher also succeeded. The GitHub Actions job token dispatches
this repository's `publish-pypi.yml` on protected `main` with the exact tag,
source SHA, and dispatch run ID. Successful Verify runs that did not create a
release do nothing. The dispatch and PyPI runs cannot block the release.

The receiver accepts only that same repository's GitHub Actions bot dispatch.
The dispatch run title records the exact Verify run, attempt and source SHA.
The receiver checks that attempt's terminal success and GitHub publishing job,
then verifies the tag and source. It validates the public immutable
release, GitHub asset digests, manifest, and embedded provenance; and tests
clean wheel and source installations using the public PyPI index. Any source
build during installation is for validation only. Only the original wheel
and source archive go into the same-run artifact. A repository-local job in
the main-only `pypi` environment rechecks those bytes with the shared guard
and then calls the pinned PyPA publisher directly through OpenID Connect.
Do not wrap the publisher in a composite action: it uses GitHub's action
repository and ref to select its container image. No PyPI token or manual
release dispatch is needed.

Health 1.5.0 is not eligible. Its wheel needs Common 1.0.0, which is unavailable
on PyPI, and its source has a GitHub-only build dependency. Complete the
Common and host migration in Health #56 before activating this workflow.
Do not replace any existing release files. The next ordinary verified GitHub
release automatically enters this flow.

## Retry an existing run

Open the receiver run linked by the dispatch job. If no file reached PyPI,
re-run the failed jobs of that **original receiver run** within 30 days of
the initial run, while its artifact is retained. Never create a new dispatch,
replace a release asset, or build replacement upload files. A publish-only
retry uses the original artifact ID and trusted checksums; a preparation retry
redownloads and checks the same immutable release files again. A later rerun
of Verify cannot replace or invalidate the original attempt's evidence.

First check PyPI's file list and SHA-256 hashes if an upload may have partially
succeeded. If both hashes match, no retry is needed. If only one file exists,
the digests differ, or the run or artifact is no longer available, stop and
investigate instead of blindly retrying. The [GitHub rerun limit](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs)
also applies to this protected-main run. Reruns use the original workflow
revision. If that revision has a workflow defect, do not retry it after
merging a fix: the next ordinary verified release uses the corrected workflow.
