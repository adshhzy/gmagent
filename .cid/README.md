# CI contract

`.cid/build.yaml` is the repository-owned build contract. It declares the UT and DT entry points, report formats, image build command, timeout, and artifact delivery mode. Build-machine dependencies, machine selection, and the non-blocking test policy are owned by robot-ci and must not be duplicated in this file.

Repository layout:

- Business source and existing product directories remain in their original locations.
- `scripts/ci/ut.sh` and `scripts/ci/dt.sh` are the stable test entry points.
- `scripts/runtime/` contains runtime start/stop helpers.
- Remaining utility scripts stay at `scripts/` rather than `scripts/tools/`.
- `build/package/` contains packaging and dependency-cache tools.
- `build/deploy/` contains deployment templates and image assembly assets.
- `.cid/output/` is generated output and is ignored except for its placeholder.

To add a dependency-free UT or DT, place the test in the repository's existing test tree, update the matching `scripts/ci/*.sh` entry point, enable the stage in `build.yaml`, and declare its report. Tests requiring PostgreSQL, Redis, Temporal Test Server, or other external processes remain excluded during phase one.

Service repositories build local images only. SWR login, tagging, push retries, push verification, and server-side archive publication are robot-ci responsibilities.
