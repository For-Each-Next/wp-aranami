# Engineering workflows

Start with the reader's action or the operator's decision. Describe the
input, observable result, failure behavior and verification in the guide
owned by that boundary. Update the contract before implementation and
tests. [Architecture](architecture.md) defines the permitted dependency
directions.

## Change a collection

1. Choose the membership and time basis in [refresh](refresh.md).
   Specify the source database, IDs, visibility, query bounds, completion
   clock and behavior when the source is incomplete. Use the existing
   project observation for facts it covers.
2. Define source fields and validate external responses in
   [shared](../src/shared/). Keep identities and UTC timestamps attached
   to typed rows. Share a read within its observation scope. Carry a
   continuation or defer excess work at the budget boundary.
3. Describe the [stored schema](data/storage.md), retention, migration
   requirements and [cache dependencies](data/caching.md). Have
   [data](../src/data/) enforce sizes, schema and identities before
   exposing a generation. Include tests for a truncated write, stale
   selection and changed visibility.
4. Implement interpretation in [tasks](../src/tasks/) with native Polars
   expressions. Arrange acquisition, leases, completion and status in
   [runtime](../src/runtime/). Test a duplicate cycle, restart, missed
   boundary and an unavailable source with local fixtures.

Changes to ratings, prose or credit also define eligibility, evidence
and uncertainty in [assessments](data/assessments.md). Update the
[reader guide](webservice/quality-analysis.md) when the meaning of a
count, filter, date or empty value changes.

## Change a report

Define the destination, editor-owned regions, source date, eligibility
and evidence of success in [project activity](tasks/project-activity.md).
Keep the target and clock in [configuration](../src/shared/config.py).
Match the report name across the service plan, fetch and run callbacks,
typed input bundle, renderer and status display. A configured target
alone does not schedule a new hub workload.

Use an exact baseline and retain the calculated proposal. Exercise
unchanged output, a concurrent edit, an unconfirmed save and a retry.
Test partial failure across multiple destinations. Keep PexBot delegation
within the configured roots. For newsletter work, define the issue
period, supporting facts, layout and human decisions in
[newsletter production](tasks/newsletter.md). For a suggested repair,
document the evidence and handoff in [checks](webservice/maintenance.md).

## Change a web view

Describe the route, controls, response, locale, empty and partial states,
bounds and cache key in the [web contract](webservice/frontend.md).
Register navigation and messages in the relevant page catalog, templates
and browser sources. Render from saved facts. Validate untrusted controls
at the entry point and keep private paths and operational data out of
public payloads. Exercise default and custom requests, prepared and
dynamic responses, and fallback behavior after an invalidation.

Update the [credits](webservice/branding.md) when introducing assets.
Rebuild checked-in outputs, run the [interface checks](development.md)
and inspect the changed paths at narrow and wide widths.

## Change a service or release

Document leases, budgets, restart behavior, observable checkpoints and
rollback in [refresh](refresh.md) and [administration](administration.md).
Keep the [manifest generator](../src/shared/toolforge/jobs.py), launcher,
operator scripts and observed schedule mapping aligned. Rehearse with
the [deployment fixtures](../tests/unit/deployment/). Review the source
allowlist whenever a runtime file changes name or location.

After a web rollout, check the command running in each active pod
against the selected source or Python environment. Allow one more
restart for stale code before advancing to the next service. If the
running generation remains unconfirmed, keep the selected source
and its rollback resources for investigation.

Complete [product verification](development.md) from this checkout.
Keep shared exports, reusable CI and workspace coordination in WP.
Consume shared changes through a reviewed immutable pin. Live operations
require explicit maintainer authorization.
