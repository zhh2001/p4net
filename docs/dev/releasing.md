---
description: Choose a version, verify the candidate, and prepare tested wheel and source packages for release.
---

# Release process

Prepare a release from a Linux checkout with the [development](contributing.md#development-setup) and [documentation](contributing.md#build-the-documentation) dependencies installed. Run the commands below from the repository root in the active virtual environment. Replace `X.Y.Z` with the chosen version and keep the same shell for the build and installation steps.

## Choose a version

Fix the release scope before final verification. Record unresolved issues and decide which ones block this release.

| Release | Use for |
| --- | --- |
| Patch, `X.Y.Z` | Compatible bug fixes. |
| Minor, `X.Y.0` | Compatible additions to the public API. |
| Major, `X.0.0` | Incompatible changes to stable APIs under the [deprecation policy](../api-stability.md#deprecation-policy). |

Review names, signatures, documented behavior and the topology snapshot format against the previous release. Apply the [API stability rules](../api-stability.md) to each affected interface. For 2.0, review the [register migration](../api-stability.md#register-migration) and its exception to the warning period. Document migration steps for affected callers.

## Verify the candidate

Use a clean working tree and record the candidate commit. Check that the external tools are available, then run lint, format, type, documentation and full runtime checks:

```bash
git status --short
git rev-parse HEAD
p4c --version
simple_switch_grpc --version
python -m ruff check .
python -m ruff format --check .
python -m mypy src/p4net tools/benchmark.py
python -m mkdocs build --strict
sudo env "PATH=$PATH" "$(command -v python)" -m pytest \
  --run-integration --run-p4c --run-bmv2
```

All three pytest flags belong in the same run. Run Python environments sequentially because the tests share namespace and interface cleanup. Record the Python, p4c and BMv2 versions, test summary, warnings, skips and excluded tests. Check that test namespaces, interfaces and BMv2 processes have been cleaned up.

The [CI workflow](https://github.com/zhh2001/p4net/blob/main/.github/workflows/ci.yml) runs the default test set with Python 3.10–3.15 on Ubuntu 22.04 and 24.04. Separate jobs on Ubuntu 24.04 use Python 3.12 to check package installation and run root integration tests. The P4 toolchain job uses p4c and BMv2 to check automatic CLI port detection on two running switches, 160-bit register access from both clients without the CLI, rejection of writes by the former primary and by an async backup, connectivity in the async example and bidirectional TCP forwarding through two switches. Complete the full toolchain run above on a prepared Linux host. The documentation workflow builds strictly on Python 3.10 and 3.12. Confirm both workflows pass for the final candidate commit.

## Update version and changelog

Set the same version in `pyproject.toml` (`project.version`) and `src/p4net/__init__.py` (`__version__`).

Review commits since the previous release and complete [CHANGELOG.md](../changelog.md). Group user-visible additions, changes and fixes, including compatibility notes. Put them under `## [X.Y.Z] - YYYY-MM-DD` and leave an empty `## [Unreleased]` above it. Use the local system date:

```bash
release_version=X.Y.Z
date +%F
```

Commit the release metadata and record the final revision before building the delivery packages. If code or metadata changes after verification, rerun the affected checks and rebuild from that revision.

## Build wheel and sdist

Install the build tools and create a fresh output directory. `python -m build` produces both a wheel and a source distribution; [Twine check](https://twine.readthedocs.io/en/stable/#twine-check) checks the distribution description for PyPI rendering.

```bash
set -e
python -m pip install build twine
mkdir -p dist
release_dir="$(mktemp -d "$PWD/dist/p4net-release.XXXXXX")"
python -m build --outdir "$release_dir"
python -m twine check --strict "$release_dir"/*.whl "$release_dir"/*.tar.gz
```

Compare `*.dist-info/METADATA` in the wheel and `PKG-INFO` in the sdist's top-level directory with the `[project]` settings in `pyproject.toml`. Check the package name and version (`Name`, `Version`), summary and classifiers (`Summary`, `Classifier`), Python version requirement (`Requires-Python`), license (`License-Expression`), and project links (`Project-URL`). Check the dependencies and extras (`Requires-Dist`, `Provides-Extra`), including their version constraints and environment markers.

The wheel must contain the library, and the sdist must include the source, documentation, examples and tests selected in `pyproject.toml`. The CI package job compares the sdist file list and contents with Git-tracked files.

## Verify both installations

Install the wheel and sdist into separate fresh environments. Check dependencies, version agreement and the console entry point from outside the source tree:

```bash
smoke_dir="$(mktemp -d "${TMPDIR:-/tmp}/p4net-install.XXXXXX")"
for kind in wheel sdist; do
  env_path="$smoke_dir/$kind"
  python -m venv "$env_path"
  if [ "$kind" = wheel ]; then
    "$env_path/bin/python" -m pip install "$release_dir"/*.whl
  else
    "$env_path/bin/python" -m pip install "$release_dir"/*.tar.gz
  fi
  "$env_path/bin/python" -m pip check
  (
    cd "$smoke_dir"
    "$env_path/bin/python" -I - "$release_version" <<'PY'
import importlib.metadata
import sys

import p4net

assert importlib.metadata.version("p4net") == p4net.__version__ == sys.argv[1]
print(p4net.__version__, p4net.__file__)
PY
    "$env_path/bin/p4net" --help
  )
done
```

Repeat installation checks with the Python versions in the release validation matrix. Exercise the changed functionality through the installed package, including real p4c/BMv2 operations when those components changed. Keep the logs with the candidate revision and tool versions.

## Prepare the local handoff

Save the source revision, changelog and checksums beside the packages:

```bash
git rev-parse HEAD > "$release_dir/REVISION"
cp CHANGELOG.md "$release_dir/CHANGELOG.md"
(
  cd "$release_dir"
  sha256sum ./*.whl ./*.tar.gz > SHA256SUMS
  sha256sum --check SHA256SUMS
)
```

Deliver the wheel, sdist, `SHA256SUMS`, `REVISION`, changelog and validation summary together. Identify the tested operating system, Python/toolchain versions and any checks that were not run. Performance results should name the measured commit; a new measurement needs the same controlled setup described in the [performance guide](../performance.md).

## Public release

For a public release, use a `vX.Y.Z` tag pointing to the verified source revision. Create [GitHub release notes](https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository) from the changelog and attach the tested wheel, sdist and checksum file.

For the first upload through GitHub Actions, add a [Trusted Publisher](https://docs.pypi.org/trusted-publishers/adding-a-publisher/) in the `p4net` project settings on PyPI. Use `zhh2001` for the owner, `p4net` for the repository, `publish.yml` for the workflow, and `pypi` for the environment.

After publishing the GitHub Release, run [Publish to PyPI](https://github.com/zhh2001/p4net/actions/workflows/publish.yml) from `main` and enter the release tag. The workflow checks the wheel and sdist against `SHA256SUMS` and uploads those files with signed publish attestations. If only one file uploads, run the workflow again with the same tag. It checks the published file's checksum before uploading the remaining file.

On PyPI, confirm that both files show Trusted Publishing and offer provenance. Install the published version in a fresh environment and check the CLI from that installation.

After release, record follow-up bugs and publish fixes under a new version. Update the roadmap when a release completes a listed item.
