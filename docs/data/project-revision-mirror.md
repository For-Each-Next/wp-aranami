# Project revision mirror

The mirror retains public MediaWiki revisions for
[电子游戏 and Video games](../../src/shared/config.py). Its identity is **wiki plus
revision ID**. Page ownership, title, visibility and attribution can change
after the edit. The mirror keeps checking saved revisions even after their
pages leave the project.

## Check whether the mirror is active

[Database selection](../../src/data/project_revision_database.py) reads
`state/project-revision-database.json` under the runtime home. The only fields
are integer `schema` equal to 1 and `database` matching
`[su][0-9]+__aranami_project_revisions`. Absence leaves file storage available
and skips mirror collection. Invalid configuration raises an error. Selecting a
database creates a lazy engine, so the file alone cannot establish connectivity
or coverage.

Activation is a live change requiring explicit maintainer authorization. The
[service launcher](../../src/runtime/services/__main__.py) option
`--activate-project-revisions PRIVATE_DATABASE` expects an already provisioned
private database on `tools.db.svc.wikimedia.cloud` and the runtime's `.my.cnf`.
It initializes tables and writer rows for both wikis before atomically saving
the selection. It refuses to switch an existing selection to another name. Keep
credentials and source files private.

## What a sweep covers

[Project membership](../../src/data/project_revision_database.py) selects
nonredirect namespace 0 members and their talk pages with positive page and
head IDs. The [collector](../../src/runtime/fetch/project_revisions.py) takes a
per-wiki collection lease and rotates through eligible phases until its
deadline. The [replica queries](../../src/shared/sources/quarry/revisions.py)
return up to 50 revisions per batch.

| Phase | Selection and progress |
| --- | --- |
| Heads | Check up to 50 saved heads in page ID order. Only matching replica owners enter reconciliation. |
| History | Pin the sorted page IDs at the start of a pass. Drop departed members on resume. Visit up to 64 pages per query, continuing by page ID, UTC timestamp and revision ID so equal timestamps remain distinct. |
| Visibility | Walk all catalog IDs in increasing order. Verify frames, compare public metadata, apply tighter restrictions and request fresh records for changes or missing replica rows. |
| Retries | Revisit up to 50 due IDs. Drop a request if the page has left scope and the revision has no catalog record. |

Under `state/toolforge-jobs/`, `project-revisions-<wiki>.scope.json` stores
`page_ids`. The atomic `project-revisions-<wiki>.json` checkpoint stores
`heads`, `history`, `stamp`, `revision`, `visibility`, the next `phase` and
`pending`. Each pending revision ID maps to `[page_id, due_ns]`. An
unverifiable source can wait an hour while verified siblings commit. The queue
holds at most 20,000 entries. Overflow raises an error. Invalid checkpoints
stop collection and need investigation.

A failed phase keeps its unfinished range due. Independent phases can continue
before the worker reports grouped errors. A full sweep succeeds when all three
cursors are null and the queue is empty. Heads-only mode checks just the head
cursor. The [worker](../../src/runtime/services/workloads.py) records a full
sweep in `project-revisions-sweep-<wiki>.json` for the
[11:00 or 23:00 UTC boundary](../../src/shared/toolforge/state.py). This
records traversal of the selected scope. A new member can wait until the next
history pass, and an explicitly hidden revision can count as checked. See
[refresh scheduling](../refresh.md).

## From an ID to verified source

1.  The collector compares replica ownership, parent, timestamp, location and
   visibility with the catalog. It can reuse unchanged records.
   [Source readers](../../src/shared/sources/revisions.py) can also fill scoped
   misses during normal acquisition and reopen the committed result.
2.  The
   [anonymous Action API reader](../../src/shared/sources/project_revision_records.py)
   requests exact IDs with all slot roles, up to 50 per request. The collector
   splits batches around 4 MiB of estimated source without splitting a
   revision. A metadata-only request can validate retained single-slot wikitext
   against both revision and slot sizes and hashes. Other misses need full
   content.
3.  Check the expected page, revision, advertised roles and public fields. A
   continued response can leave IDs for another request. Explicit `badrevids`
   absence yields `missing`. Unexpected owners, duplicates or unexplained
   omissions fail validation. The
   [transport](../../src/shared/sources/revision_transport.py) limits Action
   API responses to 32 MiB decoded and allows three attempts for supported
   throttling, lag and gateway errors.
4.  Preserve exact UTF-8 bytes, including empty public text. A historical
   main-wikitext SHA-1 mismatch needs matching public REST source, revision,
   page and timestamp. Save the original as `reported_sha1`. Slot restrictions
   apply independently. Hidden editor or comment fields are cleared. Older
   observations cannot supersede newer ones, and a tie cannot lift
   restrictions.

## Locate and recover stored records

The [archive](../../src/data/project_revision_archive.py) uses three InnoDB
tables shared by both wikis.

| Table | Physical record |
| --- | --- |
| `project_revision_writers` | One `wiki` primary key per writer lock. Transactions serialize mutations within the wiki. |
| `project_revisions` | Primary key `(wiki, revision_id)`, owner `page_id`, edit `timestamp`, request start `observed_ns`, `status`, JSON `attributes` and `slots`, nullable `frame_id`. The page history index orders by wiki, page, timestamp and revision. A second covering index orders by wiki, timestamp, revision, page and status. |
| `project_revision_frames` | Primary key `frame_id`, `wiki`, `raw_size`, unique `file_key`, `retired` and optional `payload`. Fixtures can store compressed bytes inline. |

Runtime frames live at
`data/project-revision-bodies/<wiki>/<first-two-key-characters>/<file_key>.zst`.
Each key combines a 32-digit hexadecimal batch ID and a six-digit hexadecimal
sequence with a hyphen. Whole revisions group by page, timestamp and ID into
independently checksummed Zstandard frames targeting 1 MiB of logical
UTF-8 text and at most 256 revisions. A larger revision gets its own
frame. Identical slot content, including exact reverts, shares a single
byte span inside that frame. Each slot retains its own origin, visibility
and digest. Decoding never requires a parent revision or another frame.
Writes accept up to 32 slots and 16 MiB per revision, 2,000 distinct
revisions and 64 MiB per batch. Reads check decompressed length, each available
slot's offset and size, and its private SHA-256 digest. Metadata-only reads
skip frame verification. Both reads and compaction reject catalog entries
with incomplete slot descriptors or values inconsistent with their visibility.
Hidden editors have no public identity, and withdrawn slots retain neither
hashes nor byte references. Hiding all text withdraws every slot. Hiding
only the main slot can leave independently public auxiliary content.

### Find revisions by day

`revisions_by_day(start, end)` selects inclusive UTC edit dates across
article and talk pages of one wiki. Use a single day for both arguments
to read one date. Seek with the last returned UTC timestamp and revision
ID in `after` to continue, including other edits at the same instant.
Each call returns up to 5,000 timestamp, revision ID, page ID and status
tuples. It reads the `project_revision_day` index directly using calendar
boundaries on the stored ISO timestamps. Undated records stay outside
the range. Hidden, missing and damaged statuses do not authorize access
to source content. Check the exact owner and current visibility when
reading bodies. A range covers saved observations and may be incomplete
while a sweep runs.

Fresh archives create both history indexes at initialization. For a
configured archive the explicit migration calls `ensure_day_index()`
once for the shared table. It verifies existing index columns and
rejects a conflicting definition. MariaDB must support in-place index
creation with concurrent writes and a five-second metadata lock wait.
Readers and routine collection never install or replace an index.
The migration reports the total and dated revision counts and the first
and last UTC edit times from `day_index_stats()` for each wiki.

### Compact previously written frames

Capture `frame_high_watermark()` once per wiki. Keep that upper bound
fixed while passing the last examined frame ID to `compact_frames`.
The first cursor is zero. Each call examines up to 64 active frames
under the wiki writer lock. Exclude frames at least half the target
size. Admit at most 2,000 revisions and 16 MiB of logical source per
transaction. Repack only when this reduces the number of frames by
at least half. Verify each retained byte span before publishing any
replacement. Keep the source metadata and observation clocks unchanged.
Replaced frames retire after SQL commit under normal recovery rules.
Record the returned cursor only on success. A retry with an older
cursor skips retired frames and output beyond the original upper bound.
An error reading or verifying source stops the batch with its original
selection intact. Existing frames remain readable throughout migration.

In MariaDB, compaction requests the writer row with `FOR UPDATE NOWAIT`
both before selecting sources and before cleaning up retired files.
If a foreground writer holds the row, the worker defers this wiki and
retries from its last checkpoint. A conflict during cleanup leaves the
committed replacements readable and the retired files for recovery under
the next writer lock. Foreground archive writers keep their usual waits.

### Recover a write or withdrawn revision

-  **Interrupted write.** Files sync before SQL commit. Recovery under the
  writer lock compares `.pending/` batches with committed keys and removes
  orphan files. Replaced frames retire before post-commit removal. Preserve the
  catalog, frame tree and pending directories together.
-  **Broken frame.** Exact reads retry a missing file once. Reconciliation
  rechecks under lock, repacks verified siblings and marks unrecoverable rows
  `damaged`. A matching verified loose copy can repair a sole main slot. Other
  damage needs exact reacquisition. Permission and transient I/O errors
  propagate.
-  **Restricted source.** `hidden` and `missing` block reuse of older copies.
  Text withdrawal retires affected bytes and preserves readable siblings.
  [RevisionStore](../../src/data/revisions.py) clears restricted file copies
  and removes verified duplicates while retaining conflicting metadata or
  separate analyses for review. See
  [dependency invalidation](storage.md#revision-invalidation).

Obtain explicit maintainer authorization before any live recovery. Preserve
checkpoints and receipts for replay. Never restore older public text over a
restriction or infer absence from an I/O error.

The [collection tests](../../tests/unit/test_project_revision_collection.py),
[source validation tests](../../tests/unit/test_project_revision_records.py)
and [archive recovery tests](../../tests/unit/test_project_revision_archive.py)
exercise these boundaries offline.
