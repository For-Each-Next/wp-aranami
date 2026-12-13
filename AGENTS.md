# Aranami engineering instructions

Read [the product workflow](docs/workflows.md) and update the relevant
contract before changing its implementation and tests. Follow the
[package boundaries](docs/architecture.md) and local instructions in the
affected directories. Treat the published interface, source identity,
storage shape and failure behavior as part of the contract.

## Development

- Use Python 3.15.0, Google-style docstrings and native Polars expressions.
  Keep lazy imports side-effect free. Preserve aware UTC instants,
  exact wiki, page and revision identities, and source visibility.
- Keep shared WP dependencies pinned to reviewed revisions. Review
  [deployment manifests](scripts/toolforge/payload-contract.json) for
  source additions or moves. Edit browser inputs and rebuild generated
  outputs with `npm run build:web`. Preserve attribution and licenses.
- Install with `uv sync --locked` and `npm ci`, then run `npm run verify`.
  Use local fixtures for wiki, SQL and HTTP behavior. Run
  `npm run verify:interface` for visible changes. A distribution check
  uses committed files in a clean checkout. See [development](docs/development.md).

## Operations

Keep private configuration, credentials, logs, source archives and
runtime state out of version control. Never expose restricted revision
data. Require explicit maintainer authorization for live access,
publication, deployment, job changes, recovery or deletion. Report
previews can still contact external sources.

Protect midnight collection from **23:59 through 00:01:59 UTC**.
Keep deployments and job changes outside this window. Preserve active
source generations, their environments and two rollback predecessors.
Follow the [runbook](docs/administration.md) and distinguish verified
outcomes from partial coverage or deferred work.

## Task guides

Choose the procedure that matches the requested operation.

- [Recover retained data](.agents/skills/aranami-data-recovery/SKILL.md)
- [Verify browser behavior](.agents/skills/aranami-frontend-verification/SKILL.md)
- [Review newsletter output](.agents/skills/aranami-newsletter-editorial/SKILL.md)
- [Review proposed talk-page repairs](.agents/skills/aranami-review-wiki-repairs/SKILL.md)
- [Operate a Toolforge generation](.agents/skills/aranami-toolforge-deployment/SKILL.md)
- [Maintain wiki reports](.agents/skills/aranami-wiki-reports/SKILL.md)

<!-- wp:workflow configs/agent-workflow.md sha256=dd4415bf64b2bac69b3d986e57034d85a2fa5296d00fe3e0945ce0b361a431ae -->

## Shared engineering workflow

Describe workflow and contract changes in the product's Markdown before
implementing them. Validate incoming data at the adapter, entrypoint,
or configuration loader that owns its contract. Use the resulting
types downstream and test the boundary and user behavior.

Install with the product lockfiles and run `npm run verify`. WP owns
shared code and reusable CI. Update the immutable WP dependency in a
reviewable product change. Product builds and tests use local fixtures
for wiki interactions.
<!-- /wp:workflow -->
