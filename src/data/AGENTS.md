# Stored data

Own paths, validated schemas, bounded reads, writer ordering and atomic
selection. Use [storage](../../docs/data/storage.md) and
[caching](../../docs/data/caching.md) to define the data's owner, units,
keys, retention, recovery behavior and invalidation rules before editing.
Import product code only from data and shared infrastructure. Source
acquisition belongs outside this package.

- Use typed Polars frames and preserve nullable distinctions. Check
  sizes, identity, revision ownership and UTC metadata at the storage
  boundary. Keep selection safe under interruption and competing writes.
- Keep read paths free of collection side effects. Reject unsafe paths
  and ambiguous identities. Preserve the last valid selection when a
  writer cannot complete.
- Handle a restriction across stored evidence, projections and prepared
  views. Exercise missing, damaged, superseded and withdrawn data with
  isolated runtime fixtures. Include restart and retry tests for queues.
