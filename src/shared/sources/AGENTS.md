# Source adapters

Translate external reads into validated typed observations. Keep wiki
writes in the publisher and storage ownership in data. Bind every read
to the correct project, page, exact revision, visibility and observed
time. Reuse pinned facts when their declared coverage applies. Handle
absent, hidden, throttled and incomplete responses explicitly.

Use read-only SQLAlchemy selections for Wiki Replicas and Polars
expressions for typed decoding. Keep project branches within the common
statement's schema and size limits. Preserve heartbeat and restriction
checks across both wikis. Identify custom HTTP requests through
[shared identity](../identity.py). Honor source-specific pacing, retry
delays, origin, response-size and timeout policies.

Mock all external boundaries. Include reordered and partial batches,
redirects, restricted fields, changed ownership and failed requests.
Check [Pageviews reference cases](../../../docs/development.md)
and [project reuse](../../../tests/integration/test_refresh_pipeline.py).
