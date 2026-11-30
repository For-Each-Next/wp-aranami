# Aranami development

[Workflows](docs/workflows.md) defines entry points, data boundaries, and
verification. [Development](docs/development.md) covers local setup.
[Architecture](docs/architecture.md) covers data ownership, field
semantics, and source contracts.

## Repository and runtime

Develop and verify source offline. Toolforge hosts acquisition and
publication. Follow the [Toolforge operations guide](docs/administration.md)
for the midnight collection window and runtime boundaries. Use the
[Aranami deployment skill](.agents/skills/aranami-toolforge-deployment/SKILL.md)
for source packaging, promotion and recovery.

Use the scoped instructions for [runtime](src/runtime/AGENTS.md),
[data](src/data/AGENTS.md), [tasks](src/tasks/AGENTS.md), and
[wiki projection and publication](src/updater/AGENTS.md).

## Source conventions

Use Python 3.15 and Google-style docstrings. Document each Python module
and public callable, along with private contracts whose behavior or
side effects need explanation. Keep type information in annotations.
[Python style guide][docstrings]

Use explicit Polars schemas, native expressions, and ordinary column
keys. Preserve unknown observations and observed zeroes separately.
Use lazy scans for file-backed processing where they reduce work and
preserve eager source-adapter contracts. Keep durable data and
disposable cache ownership in their named packages. [Polars API][polars]

Keep the README focused on user results and UTC schedules. Write
maintained guides in English and use the owning contract for details.

## Changes and verification

Keep Toolforge source deployments on the locked virtual uv project
with `pywikibot[mwoauth]`. See the
[verification and release commands](docs/workflows.md#build-and-verify-the-distributions).

[docstrings]: https://google.github.io/styleguide/pyguide.html#38-comments-and-docstrings
[polars]: https://docs.pola.rs/api/python/stable/reference/index.html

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
