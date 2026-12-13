# Developing Aranami

Develop and verify offline. See [Architecture](architecture.md) for data
contracts and [Administration](administration.md) for Toolforge operations.

## Repository layout

```text
.github/workflows/       CI and distribution rehearsals
src/runtime/services/   Toolforge entry points, UTC handoff and service health
src/runtime/fetch/      Project, recognition and website source collection
src/runtime/reporting/  Report inputs, analysis and publication
src/runtime/backfills/  Bounded article statistics workers
src/runtime/observability/  Execution, dataset and schedule status
src/runtime/scheduling/ Manual commands and the recovery scheduler
src/tasks/              Source acquisition and reusable calculations
src/tasks/zhwiki/        Audited Chinese wiki rules and newsletter workflows
src/data/               Schemas, stores, saved contracts and runtime records
src/data/caching/        Disposable cache implementations (source code)
src/shared/             Read-only adapters, configuration and common primitives
src/updater/            Wiki projection and intentional publication
src/webservice/         FastAPI HTTP views, localization and saved-data readers
src/webservice/templates/ Native HTML fallback and fragment templates
src/webservice/public_html/ CSS, browser scripts, artwork and the Vue bundle
frontend/               Vue page layouts and components
scripts/toolforge/      Source validation, promotion and pinned launchers
scripts/toolforge/services/  Selective service activation and rollout
scripts/upload_toolforge.py  Source payload preparation and upload
tests/unit/              Isolated component contracts
tests/integration/       Cross-component offline workflows
tests/toolforge/         HTTP, presentation, browser and deployment fixtures
docs/                   Audience guides and owned component contracts
```

## Prepare the workspace

Install the locked Python and Node dependencies. The CI configuration records
the Python and uv versions used for verification.
[Repository setup](../README.md#build-and-verify)
[Verify workflow](../.github/workflows/ci.yml)

The project runs from `src` with the locked dependencies. In PyCharm, select
the project's `.venv`, mark `src` as Sources and
`tests` as Test Sources, and exclude `.venv`, `.cache`, `.ruff_cache`,
`node_modules`, `dist`, `build` and runtime data folders. Keep local `.idea`
settings untracked.

## Implement a change

Start from `trunk` on a task branch and merge after verification. Use
[Conventional Commits][commits].

Read the [affected workflow](workflows.md) and follow the
[repository source conventions](../AGENTS.md#source-conventions).

Use Python 3.15 syntax where it simplifies a contract. Keep optional workers
behind lazy imports, type shared data shapes, and use template strings when
a formatter needs to inspect or escape interpolated values. Toolforge bootstrap
scripts run before the managed interpreter is installed and target Python 3.13.

Put daily schema changes in `data.project_data`, acquisition in
`tasks.project_data`, and source selection in `runtime.fetch.project_observations`.
New jobs declare workload semantics in `shared.config` and Toolforge allocation
in `shared.toolforge.jobs`. Use `runtime.services` for leases and input
readiness. [Scheduling and source selection](architecture.md#scheduling-and-source-selection)

Test with temporary runtime directories, fake wiki objects, synthetic
credentials, prepared frames and mocked network boundaries. Verify that
imports and help stay inert. Cover first baseline, adjacent comparisons,
gaps and concurrent capture when changing saved observations. Exercise
restart recovery when changing scheduling. For scheduled wiki reports, use the
[report verification procedure](../.agents/skills/aranami-wiki-reports/SKILL.md#change-and-verify-a-report-offline).

Change the standard views in `src/webservice/templates/` and their read-only
view models in `src/webservice/`. Keep the compatibility views in `frontend/`
and shared fragment markup in sync when changing links, forms or dialogs.
Run `npm run build:web` after changing the Vue, Codex, or repair userscript
inputs and commit the refreshed assets. Run `npm run check:web` to compare
the generated files with the checked-in copies. Document non-obvious
JavaScript helpers with JSDoc. [Frontend rendering contract](webservice/frontend.md)

## Verification and releases

Local HTTP and interface tests use loopback. See
[Verify frontend changes](webservice/frontend.md#verify-changes) for browser
fixtures and screenshots. Add new runtime files to
`scripts/toolforge/source-files.json` to include them in deployment. See the
[workflow commands](workflows.md#build-and-verify-the-distributions) for
offline checks, Chromium fixtures, and exact source inputs for WP releases.

[commits]: https://www.conventionalcommits.org/en/v1.0.0/
