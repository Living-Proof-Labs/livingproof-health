<!-- SPDX-License-Identifier: Apache-2.0 -->

# Health PyPI preparation

Health uses the existing immutable GitHub release as the source for PyPI
distributions; the existing release and viewer do not change. The manual
`publish-pypi.yml` workflow accepts a stable version on protected `main`.
Preparation requires the release's exact tag commit to be on `main` and
have a successful main verification run. It checks GitHub asset digests,
the published checksum manifest, and matching embedded provenance in the
wheel and source archive.
Only the wheel and source archive can enter the resulting artifact.

Preparation separately installs both distributions into clean environments
using public PyPI for dependencies and runs the installed CLI. Neither
installation is allowed to obtain a dependency through a GitHub URL. The
source installation is a validation build only; its output is never
published. Health 1.5.0 is not eligible: its wheel needs Common 1.0.0, which
is unavailable on PyPI, and its source archive has a GitHub-only build
dependency. Do not replace either immutable artifact; produce a new reviewed
Health release after migrating Common.

This workflow currently prepares only. The subsequent separately reviewed
publication job must run in this repository's main-only `pypi` environment,
receive only the same-run artifact and verified checksum output, and call
the shared publisher from an immutable **released** Collaboration Guidelines
tag. It must have only `id-token: write`, never execute package code, and not
rebuild distributions. The pending publisher's workflow filename is
`publish-pypi.yml`. No PyPI token, registry changes, or new permissions are
needed in preparation.
