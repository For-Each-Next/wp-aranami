# Video Games project revision mirror

The Toolforge mirror retains the public revision history of articles and
their talk pages in the Chinese and English Video Games WikiProjects. Aranami reads
saved source by exact revision ID. A refresh fetches the required revision,
commits it to the mirror, and reads it back through the same interface.

## Page scope and retained records

Build the inventory from complete PageAssessments observations for
`zhwiki` 电子游戏 and `enwiki` Video games. Select main-namespace articles
with `page_is_redirect` false and their existing Article talk counterparts.
De-duplicate by `(wiki, page_id)`. Keep known former article and talk identities
for visibility reconciliation of revisions already retained.

Each `(wiki, revid)` has the page identity, parent ID, UTC timestamp,
public editor and user ID, comment, flags, size, revision hash, tags, and
visibility state. Each slot retains its role, origin where available,
content model, format, byte length, hash, and exact public source. Retain
other models such as JSON, Lua and CSS alongside wikitext. Use distinct states
for an empty public body, hidden fields, confirmed source loss, and work
awaiting another acquisition attempt. Page titles, current revision IDs,
tags and visibility come from the latest accepted source observation. A
history merge can change the owning page while the revision ID stays the
same. [MediaWiki revisions][revisions] [Export schema][xsd]

## Index and source storage

Keep the queryable catalog in a private MariaDB database in Toolforge.
Key revisions by `(wiki, revid)` and index history by
`(wiki, page_id, timestamp, revid)`. Save per-slot metadata in the revision
record. Page heads come from the saved project observations or an explicit
source refresh. Toolforge recommends Trove for databases larger than 25 GB.
[ToolsDB][toolsdb]

Sort each backfill batch by page and source history order. Group adjacent
versions into independent Zstandard frames. Keep the compressed source
on the tool's shared filesystem under `data/project-revision-bodies/`.
The index maps a slot to a stored frame and byte range with a digest.
Exact reads fetch one frame. Metadata and history queries use the index
without reading source. Start with 256 KiB of raw text per frame, with a
separate bounded frame for a larger revision.
[Toolforge shared storage][storage] [Python Zstandard][zstd]

Install and sync compressed bytes before committing their references.
Save the collector checkpoint after that commit. A retry uses `(wiki, revid)`
and checked slot digests to reuse committed revisions. Changes to visibility
commit replacement references before retiring the old compressed bytes.

## Acquisition and local reads

1. Pin a project inventory and enumerate its histories from the Wiki Replicas
   in bounded page and revision ranges. Use the page history index and a
   stable `(page_id, timestamp, revid)` cursor. Start with recent heads and
   run the history fill in resumable maintenance slices. The Chinese and
   English scopes take turns starting first. Each scope advances consecutive
   batches until its share of the idle window ends or its sweep runs out of
   due work. The archive worker shares its supervisor's monotonic deadline
   and leaves time to save the last checkpoint. Accept the snapshot reader's
   `rev_id` and `talk_page_rev` aliases alongside live membership fields.
   Each slice reports progress through its checkpoint and diagnostic log.
2. Acquire missing complete records by exact revision ID with `rvslots=*`
   in bounded public API batches. Existing verified file bodies can satisfy
   source reads during the transition. Complete coverage requires slot
   metadata and every available body. The mounted `mediawiki_content_history`
   exports provide an option for a future bulk import with pinned dates,
   verified manifests and scoped joins.
   [File exports][exports] [Wiki Replicas][replicas] [API guidelines][api-use]
3. In recurring collection, prioritize changed heads and newly observed scope.
   Repeated bounded sweeps reconcile known histories and visibility even on
   pages whose heads did not change. Advance the cursor only for committed
   results. Unavailable source bytes and acquisition failures remain
   separately observable. [Revision visibility][revdel]
4. Switch exact, current and historical source consumers through the existing
   `RevisionStore` and `revision_text_cache` boundary. A current read selects
   the saved page head. A refresh verifies the desired revision upstream,
   commits its metadata and public source, and returns a local read of that
   exact revision. If refresh fails, the consumer receives an unavailable or
   stale result according to its contract. Publication still checks the
   authoritative base revision and records the wiki's confirmed new revision
   before subsequent local reads. Derived extracts and rendered discussion
   anchors keep their own saved-product contracts.

Visibility gates every read, including cached frames and copies migrated from
the old archive. On restriction, invalidate the affected body and retire its
bytes. Rebuild only the frames containing the affected revision. Redact editor and comment fields
independently, and recheck visibility before restoring data from an older
backup or replaying a baseline. A newer public observation is required for
restoration. [Revision visibility][revdel]

## Sizing and cutover

The 2026-12-12 UTC snapshots contained 13,189 Chinese and 44,928 English
articles, with 116,234 distinct article and talk pages in total. A sample
of 160 pages per wiki and namespace gave a preliminary estimate of about
20 million revisions and 675 GB of original text. Measure actual frame and
index sizes while backfill proceeds.

Measure revision count and raw length by wiki and namespace from scoped replica
queries. Sample complete page histories across namespaces and include busy
pages. Compare individually compressed text with grouped frames, measure
catalog size separately, and record compressed bytes read per oldid, history
throughput, and update latency on Toolforge. Size the archive for frames,
the index, incoming edits and frame rewrites.

Prove exact-byte and metadata parity on a bounded cohort first. Reconcile
known restrictions and compare complete page inventories before marking a
wiki's baseline ready. Track scope, known revisions, verified slots,
confirmed unavailable slots, pending work, and update lag for each wiki.
Keep the current reports on their accepted inputs during the backfill.

[api-use]: https://foundation.wikimedia.org/wiki/Policy:Wikimedia_Foundation_API_Usage_Guidelines
[exports]: https://wikitech.wikimedia.org/wiki/MediaWiki_Content_File_Exports
[replicas]: https://wikitech.wikimedia.org/wiki/Help:Wiki_Replicas#Unavailable_tables
[revdel]: https://www.mediawiki.org/wiki/Manual:RevisionDelete
[revisions]: https://www.mediawiki.org/wiki/API:Revisions
[storage]: https://wikitech.wikimedia.org/wiki/Help:Shared_storage
[toolsdb]: https://wikitech.wikimedia.org/wiki/Help:Toolforge/ToolsDB
[xsd]: https://www.mediawiki.org/xml/export-0.11.xsd
[zstd]: https://docs.python.org/3.15/library/compression.zstd.html
