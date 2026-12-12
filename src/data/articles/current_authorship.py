"""Retain exact-revision attribution and assessment cutoffs.

The bundle tracks current article heads, retained exact-revision
evidence and retry order. Exact talk identities bind saved assessment
dates and their article revision cutoffs.
"""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING
from uuid import uuid4

import polars as pl

from data.articles import rating_history as assessment_inference
from data.articles.authorship_store import (
    CONTRIBUTOR_SCHEMA,
    complete_contributor_evidence,
    restore_contributor_characters,
    retain_raw_binding,
)
from data.articles.storage import DEFAULT_ROOT
from data.reports import ReportResult, ReportStore
from data.revisions import RevisionStore
from shared.assessment_profiles import assessment_profile

if TYPE_CHECKING:
    from pathlib import Path

KEY = ["page_id", "revision_id"]
GRADES = ("B", "BL", "C", "CL", "Start", "List", "Stub", "SL", "Unassessed")
CONTRACT = "wikiwho-zh:current-revision-nonref-bytes-v1"
FALLBACK_CONTRACT = "wikiwho-zh:current-revision-token-bytes-v1"
LOCAL_CONTRACT = "wikiwho-zh:local-current-revision-nonref-bytes-v1"
CONTRACTS = (CONTRACT, FALLBACK_CONTRACT, LOCAL_CONTRACT)
LISTING_KEY = [
    "page_id",
    "talk_page_id",
    "talk_revision",
    "grade",
    "banner_contract",
]
LISTING_SCHEMA = {
    "article_timestamp": pl.Datetime("us", "UTC"),
    "banner_contract": pl.String,
    "talk_page_id": pl.Int64,
    "talk_revision": pl.Int64,
    "listing_talk_revision": pl.Int64,
    "listing_timestamp": pl.Datetime("us", "UTC"),
}
MEMBER_SCHEMA = {
    "page_id": pl.Int64,
    "revision_id": pl.Int64,
    "title": pl.String,
    "grade": pl.String,
    "observed_at": pl.Datetime("us", "UTC"),
    **LISTING_SCHEMA,
}
EVIDENCE_SCHEMA = {
    "page_id": pl.Int64,
    "revision_id": pl.Int64,
    "contract": pl.String,
    "eligible_bytes": pl.UInt32,
    "revision_timestamp": pl.Datetime("us", "UTC"),
    "creation_revision": pl.Int64,
    "creation_timestamp": pl.Datetime("us", "UTC"),
    "fetched_at": pl.Datetime("us", "UTC"),
    "contributors": pl.List(pl.Struct(CONTRIBUTOR_SCHEMA)),
}
ATTEMPT_SCHEMA = {
    "page_id": pl.Int64,
    "revision_id": pl.Int64,
    "attempted_at": pl.Datetime("us", "UTC"),
}
TARGET_SCHEMA = {
    key: MEMBER_SCHEMA[key]
    for key in ("page_id", "revision_id", "title", "grade", "observed_at")
}
EDITOR_SCHEMA = {
    "page_id": pl.Int64,
    "revision_id": pl.Int64,
    "public_editors": pl.List(pl.String),
}
EDITOR_ATTEMPT_SCHEMA = {**ATTEMPT_SCHEMA, "unavailable": pl.Boolean}
CREATOR_SCHEMA = {
    "page_id": pl.Int64,
    "revision_id": pl.Int64,
    "creator": pl.String,
    "observed_at": pl.Datetime("us", "UTC"),
}
_SCHEMAS = {
    "targets": TARGET_SCHEMA,
    "members": MEMBER_SCHEMA,
    "evidence": EVIDENCE_SCHEMA,
    "attempts": ATTEMPT_SCHEMA,
    "editors": EDITOR_SCHEMA,
}
_KEY = "articles/current-authorship/b-class"
_FLAT_NAME = "authorship"
_CREATOR_KEY = "articles/current-authorship/creators"
_CREATOR_FLAT_NAME = "article-creators"
_EDITOR_ATTEMPTS_KEY = "articles/current-authorship/editor-attempts"
_EDITOR_ATTEMPTS_FLAT_NAME = "article-editor-attempts"
_MAX_ROWS = 100_000
_MAX_BYTES = 128 * 1024 * 1024
_SHARE_TOLERANCE = 1e-9


def prepare_membership(
    membership: pl.DataFrame,
    observed_at: dt.datetime,
    inference: pl.DataFrame | None = None,
    *,
    banner_contract: str = "unavailable",
) -> pl.DataFrame:
    """Select mainspace articles and lists that use talk range proofs.

    Args:
        membership: Complete current replica rows with revision IDs.
        observed_at: Actual UTC time of the membership observation.
        inference: Saved literal talk-range proofs, when available.
        banner_contract: Literal parser version used to validate reuse.

    Returns:
        Canonical identities with proved assessment timestamps and
        pending article cutoffs. Unknown history remains nullable.
    """
    profile = assessment_profile("zhwiki", "电子游戏")
    proofs = (
        inference
        if inference is not None
        else pl.DataFrame(schema=assessment_inference.INFERENCE_SCHEMA)
    )
    complete = (pl.col("banner_transition_status") == "proven") | (
        pl.col("reason") == "earliest_visible"
    )
    proofs = proofs.select(
        pl.col("page_id").cast(pl.Int64),
        pl.col("talk_page_id").cast(pl.Int64),
        pl.col("scanned_talk_rev_id").cast(pl.Int64).alias("talk_revision"),
        profile.expression("class", "class", preserve_unknown=False).alias(
            "grade",
        ),
        "parser_version",
        "visibility_version",
        pl
        .when(complete)
        .then(pl.col("banner_entry_talk_rev_id"))
        .cast(pl.Int64)
        .alias("listing_talk_revision"),
        pl
        .when(complete)
        .then(pl.col("banner_entry_timestamp"))
        .alias("listing_timestamp"),
    )
    return (
        membership
        .with_columns(
            profile.expression(
                "pa_class",
                "class",
                preserve_unknown=False,
            ).alias("grade"),
        )
        .filter(
            (pl.col("page_namespace") == 0)
            & (pl.col("page_is_redirect") == 0)
            & pl.col("grade").is_in(GRADES),
        )
        .select(
            "page_id",
            pl.lit(None, dtype=pl.Int64).alias("revision_id"),
            *(
                (
                    pl.col(name)
                    if name in membership.columns
                    else pl.lit(None, dtype=pl.Int64)
                )
                .cast(pl.Int64)
                .alias(name)
                for name in ("talk_page_id", "talk_revision")
            ),
            pl.col("page_title").alias("title"),
            "grade",
            pl
            .lit(observed_at.isoformat())
            .str.to_datetime(time_zone="UTC")
            .alias("observed_at"),
        )
        .join(
            proofs,
            on=[key for key in LISTING_KEY if key != "banner_contract"],
            how="left",
            validate="1:1",
        )
        .with_columns(
            pl.lit(None, dtype=pl.Datetime("us", "UTC")).alias(
                "article_timestamp",
            ),
            pl
            .when(pl.col("parser_version").is_not_null())
            .then(
                pl.concat_str(
                    pl.lit(banner_contract),
                    "parser_version",
                    "visibility_version",
                    separator=":",
                    ignore_nulls=True,
                ),
            )
            .alias("banner_contract"),
        )
        .select(list(MEMBER_SCHEMA))
        .cast(MEMBER_SCHEMA)
        .sort("page_id")
    )


def _validate(tables: dict[str, pl.DataFrame]) -> None:
    """Validate bounded revision identities and contributor shares.

    Raises:
        ValueError: Retained current attribution is incomplete or
            corrupt.
    """
    if set(tables) != set(_SCHEMAS):
        message = "Current authorship requires its complete durable tables."
        raise ValueError(message)
    for name, schema in _SCHEMAS.items():
        frame = tables[name]
        if (
            frame.schema != pl.Schema(schema)
            or frame.height > _MAX_ROWS
            or frame.estimated_size() > _MAX_BYTES
            or frame.select(KEY).n_unique() != frame.height
            or frame.filter(
                pl.col("page_id").is_null()
                | (
                    pl.col("revision_id").is_null()
                    if name in {"evidence", "editors"}
                    else pl.lit(value=False)
                )
                | (pl.col("page_id") <= 0)
                | (pl.col("revision_id") <= 0),
            ).height
        ):
            message = "Invalid current authorship table schema or identity."
            raise ValueError(message)
    targets = tables["targets"]
    profile = assessment_profile("zhwiki", "电子游戏")
    if (
        targets["page_id"].n_unique() != targets.height
        or targets.filter(
            pl.any_horizontal(pl.all().is_null())
            | ~pl.col("grade").is_in([
                label.code for label in profile.classes if label.is_article
            ])
            | ~pl.col("title").str.len_bytes().is_between(1, 4096),
        ).height
    ):
        message = "Invalid current-revision attribution targets."
        raise ValueError(message)
    if (
        tables["editors"]
        .filter(
            pl.col("public_editors").is_null()
            | pl
            .col("public_editors")
            .list.eval(
                pl.element().is_null() | pl.element().str.len_bytes().eq(0),
            )
            .list.any(),
        )
        .height
    ):
        message = "Invalid public article editor names."
        raise ValueError(message)
    members, evidence, attempts = (
        tables[name] for name in ("members", "evidence", "attempts")
    )
    if (
        members["page_id"].n_unique() != members.height
        or members.filter(
            pl.any_horizontal(
                pl.col("page_id", "title", "grade", "observed_at").is_null(),
            )
            | (
                pl.col("listing_timestamp").is_null()
                != pl.col("listing_talk_revision").is_null()
            )
            | (
                pl.col("revision_id").is_not_null()
                & pl.col("listing_timestamp").is_null()
            )
            | (
                pl.col("listing_timestamp").is_not_null()
                & pl.any_horizontal(
                    pl.col(
                        "talk_page_id",
                        "talk_revision",
                        "banner_contract",
                    ).is_null(),
                )
            )
            | (pl.col("talk_page_id") <= 0)
            | (pl.col("talk_revision") <= 0)
            | (pl.col("listing_talk_revision") <= 0)
            | (pl.col("article_timestamp") > pl.col("listing_timestamp"))
            | (pl.col("listing_timestamp") > pl.col("observed_at"))
            | (pl.col("listing_talk_revision") > pl.col("talk_revision"))
            | ~pl.col("grade").is_in(GRADES)
            | ~pl.col("title").str.len_bytes().is_between(1, 4096),
        ).height
        or attempts["attempted_at"].null_count()
        or evidence.filter(
            pl.any_horizontal(
                pl.exclude(
                    "creation_revision",
                    "creation_timestamp",
                ).is_null(),
            )
            | (pl.col("creation_revision") <= 0)
            | (pl.col("creation_timestamp") > pl.col("revision_timestamp"))
            | (
                pl.col("creation_revision").is_null()
                != pl.col("creation_timestamp").is_null()
            )
            | ~pl.col("contract").is_in(CONTRACTS)
            | (pl.col("eligible_bytes") <= 0)
            | (pl.col("revision_timestamp") > pl.col("fetched_at"))
            | (pl.col("contributors").list.len() == 0),
        ).height
    ):
        message = "Incomplete current authorship evidence or membership."
        raise ValueError(message)
    if evidence.is_empty():
        return
    contributors = (
        evidence
        .select(*KEY, "eligible_bytes", "contributors")
        .explode("contributors")
        .unnest("contributors")
    )
    if contributors.filter(
        pl.any_horizontal(
            pl.col("editor", "tokens", "bytes", "share").is_null(),
        )
        | ~pl.col("editor").str.contains(r"^([1-9][0-9]*|0\|[^\x00-\x20]+)$")
        | (pl.col("tokens") == 0)
        | (pl.col("characters") > pl.col("bytes")).fill_null(value=False)
        | (pl.col("bytes") > pl.col("raw_bytes")).fill_null(value=False)
        | ~pl.col("share").is_finite()
        | ~pl.col("share").is_between(0, 1)
        | (
            pl.col("bytes").cast(pl.UInt64).sum().over(KEY)
            > pl.col("eligible_bytes")
        )
        | (pl.col("bytes").cast(pl.UInt64).sum().over(KEY) == 0)
        | (
            (
                pl.col("share") - pl.col("bytes") / pl.col("eligible_bytes")
            ).abs()
            > _SHARE_TOLERANCE
        )
        | (
            pl.col("name").is_not_null()
            & (
                ~pl.col("name").str.len_bytes().is_between(1, 1000)
                | pl.col("name").str.strip_chars().eq("")
                | pl.col("name").str.contains(r"[\[\]{}|<>\x00-\x1f\x7f]")
            )
        )
        | pl.struct(*KEY, "editor").is_duplicated(),
    ).height:
        message = "Invalid current authorship contributor shares."
        raise ValueError(message)


def _read(
    store: ReportStore,
    *,
    locked: bool = False,
) -> tuple[dict[str, pl.DataFrame], pl.DataFrame | None]:
    """Read validated state and preserve explicit corruption failures.

    Returns:
        Core tables and any embedded editor attempts.

    Raises:
        ValueError: A legacy revision identity is invalid.
    """
    bundle = store.read(_KEY, locked=locked)
    tables = dict(bundle.tables) if bundle is not None else empty_tables()
    editor_attempts = tables.pop("editor_attempts", None)
    if editor_attempts is not None:
        _validate_editor_attempts(editor_attempts)
    tables.setdefault("targets", pl.DataFrame(schema=TARGET_SCHEMA))
    tables.setdefault("editors", pl.DataFrame(schema=EDITOR_SCHEMA))
    tables["evidence"] = restore_contributor_characters(tables["evidence"])
    legacy_evidence = {
        name: dtype
        for name, dtype in EVIDENCE_SCHEMA.items()
        if name not in {"creation_revision", "creation_timestamp"}
    }
    if tables["evidence"].schema == pl.Schema(legacy_evidence):
        tables["evidence"] = (
            tables["evidence"]
            .with_columns(
                pl.lit(None, dtype=pl.Int64).alias("creation_revision"),
                pl.lit(None, dtype=pl.Datetime("us", "UTC")).alias(
                    "creation_timestamp",
                ),
            )
            .select(list(EVIDENCE_SCHEMA))
        )
    legacy = {
        name: dtype
        for name, dtype in MEMBER_SCHEMA.items()
        if name not in LISTING_SCHEMA
    }
    if tables["members"].schema == pl.Schema(legacy):
        if (
            tables["members"]
            .filter(
                pl.col("revision_id").is_null() | (pl.col("revision_id") <= 0),
            )
            .height
        ):
            message = "Invalid legacy authorship revision identity."
            raise ValueError(message)
        # Legacy membership predates assessment cutoff metadata.
        tables["members"] = (
            tables["members"]
            .with_columns(
                pl.lit(None, dtype=pl.Int64).alias("revision_id"),
                *(
                    pl.lit(None, dtype=dtype).alias(name)
                    for name, dtype in LISTING_SCHEMA.items()
                ),
            )
            .select(list(MEMBER_SCHEMA))
        )
    previous_schema = {
        name: dtype
        for name, dtype in MEMBER_SCHEMA.items()
        if name != "article_timestamp"
    }
    if tables["members"].schema == pl.Schema(previous_schema):
        tables["members"] = (
            tables["members"]
            .join(
                tables["evidence"].select(
                    *KEY,
                    pl.col("revision_timestamp").alias("article_timestamp"),
                ),
                on=KEY,
                how="left",
                validate="1:1",
            )
            .select(list(MEMBER_SCHEMA))
        )
    _validate(tables)
    return tables, editor_attempts


def empty_tables() -> dict[str, pl.DataFrame]:
    """Prepare empty observations for a missing current store.

    Returns:
        Every store table with its declared schema.
    """
    return {
        name: pl.DataFrame(schema=schema) for name, schema in _SCHEMAS.items()
    }


def load(
    runtime: Path, *, include_editor_attempts: bool = False
) -> dict[str, pl.DataFrame]:
    """Read saved assessment cutoffs and exact-revision evidence.

    Args:
        runtime: Toolforge runtime containing the separate current
            store.
        include_editor_attempts: Include active unresolved editor reads.

    Returns:
        Typed current members, retained revision evidence and retry
        times.
        Each table is empty before its first successful collection.
    """
    tables, embedded = _read(
        ReportStore(runtime / DEFAULT_ROOT, flat_name=_FLAT_NAME),
    )
    if include_editor_attempts:
        tables["editor_attempts"] = _current_editor_attempts(
            load_editor_attempts(runtime),
            embedded,
            targets=tables["targets"],
            editors=tables["editors"],
        )
    versions = RevisionStore.for_wiki(
        runtime,
        "zhwiki",
    ).talk_visibility_versions()
    if versions.is_empty():
        return tables
    outdated = pl.col("visibility_version").is_not_null() & ~pl.col(
        "banner_contract",
    ).str.ends_with(
        pl.concat_str(pl.lit(":"), "visibility_version"),
    ).fill_null(value=False)
    tables["members"] = (
        tables["members"]
        .join(
            versions,
            on="talk_page_id",
            how="left",
            validate="m:1",
        )
        .with_columns(
            *(
                pl
                .when(outdated)
                .then(None)
                .otherwise(pl.col(name))
                .alias(name)
                for name in (
                    "banner_contract",
                    "article_timestamp",
                    "listing_talk_revision",
                    "listing_timestamp",
                    "revision_id",
                )
            ),
        )
        .select(list(MEMBER_SCHEMA))
    )
    return tables


def compact_storage(runtime: Path, *, restore: bool = False) -> bool:
    """Copy selected attribution tables to short flat filenames.

    Args:
        runtime: Toolforge runtime with the current authorship bundle.
        restore: Populate the former paths for a rollback.

    Returns:
        Whether the corresponding selector was published.
    """
    store = ReportStore(runtime / DEFAULT_ROOT, flat_name=_FLAT_NAME)
    return store.copy_selection(_KEY, restore=restore)


def _validate_creators(frame: pl.DataFrame) -> None:
    """Check the saved observation for each exact article head.

    Raises:
        ValueError: An observation or identity is malformed.
    """
    if (
        frame.schema != pl.Schema(CREATOR_SCHEMA)
        or frame.height > _MAX_ROWS
        or frame.estimated_size() > _MAX_BYTES
        or frame["page_id"].n_unique() != frame.height
        or frame.filter(
            pl.any_horizontal(pl.col(*KEY, "observed_at").is_null())
            | (pl.col("page_id") <= 0)
            | (pl.col("revision_id") <= 0)
            | ~pl.col("creator").str.len_bytes().is_between(1, 1000)
            | pl.col("creator").str.strip_chars().eq("")
            | pl.col("creator").str.contains(r"[\x00-\x1f\x7f]"),
        ).height
    ):
        message = "Invalid article creator observations."
        raise ValueError(message)


def _read_creators(
    store: ReportStore, *, locked: bool = False
) -> pl.DataFrame:
    """Read the selected creator observations from the owning store.

    Returns:
        Checked creator observations or a typed empty first-use table.

    Raises:
        ValueError: A saved creator table violates its contract.
    """
    report = store.read(_CREATOR_KEY, locked=locked)
    if report is None:
        return pl.DataFrame(schema=CREATOR_SCHEMA)
    if set(report.tables) != {"creators"}:
        message = "The article creator report requires its creator table."
        raise ValueError(message)
    rows = report.tables["creators"]
    _validate_creators(rows)
    return rows


def load_creators(runtime: Path) -> pl.DataFrame:
    """Read retained creator observations independently of attribution.

    Returns:
        The last observation per page, including verified unknown names.
    """
    return _read_creators(
        ReportStore(runtime / DEFAULT_ROOT, flat_name=_CREATOR_FLAT_NAME),
    )


def save_creators(runtime: Path, updates: pl.DataFrame) -> None:
    """Retain the newest creator observation for each checked page."""
    _validate_creators(updates)
    if updates.is_empty():
        return
    store = ReportStore(runtime / DEFAULT_ROOT, flat_name=_CREATOR_FLAT_NAME)
    with store.locked(_CREATOR_KEY):
        previous = _read_creators(store, locked=True)
        current = (
            pl
            .concat([previous, updates])
            .sort("observed_at", maintain_order=True)
            .unique(subset="page_id", keep="last")
            .sort("page_id")
        )
        _validate_creators(current)
        store.write(
            _CREATOR_KEY,
            ReportResult(
                family="article-creators", tables={"creators": current}
            ),
            "",
            run_id=uuid4().hex,
            started_at=dt.datetime.now(dt.UTC),
            target={"site": "zhwiki"},
            locked=True,
        )


def _validate_editor_attempts(frame: pl.DataFrame) -> None:
    """Check bound, identity and explicit outcome for each attempt.

    Raises:
        ValueError: An attempt or its identity is malformed.
    """
    if (
        frame.schema != pl.Schema(EDITOR_ATTEMPT_SCHEMA)
        or frame.height > _MAX_ROWS
        or frame.estimated_size() > _MAX_BYTES
        or frame.select(KEY).n_unique() != frame.height
        or frame.filter(
            pl.any_horizontal(pl.all().is_null())
            | pl.any_horizontal(pl.col(KEY) <= 0),
        ).height
    ):
        message = "Invalid public editor history attempt."
        raise ValueError(message)


def _read_editor_attempts(
    store: ReportStore, *, locked: bool = False
) -> pl.DataFrame:
    """Read the optional retry ledger under its own selection.

    Returns:
        Validated attempts, or an empty frame before the first batch.

    Raises:
        ValueError: The selected retry report is malformed.
    """
    report = store.read(_EDITOR_ATTEMPTS_KEY, locked=locked)
    if report is None:
        return pl.DataFrame(schema=EDITOR_ATTEMPT_SCHEMA)
    if set(report.tables) != {"attempts"}:
        message = "Public editor retry report requires its attempts table."
        raise ValueError(message)
    frame = report.tables["attempts"]
    _validate_editor_attempts(frame)
    return frame


def load_editor_attempts(runtime: Path) -> pl.DataFrame:
    """Load unresolved public history retries without changing evidence.

    Returns:
        Attempts keyed to the exact requested page and revision.
    """
    return _read_editor_attempts(
        ReportStore(
            runtime / DEFAULT_ROOT, flat_name=_EDITOR_ATTEMPTS_FLAT_NAME
        ),
    )


def _current_editor_attempts(
    previous: pl.DataFrame,
    updates: pl.DataFrame | None,
    *,
    targets: pl.DataFrame,
    editors: pl.DataFrame,
) -> pl.DataFrame:
    """Select latest unresolved checks for the exact accepted heads.

    Returns:
        Pending retry rows with completed histories removed.
    """
    if updates is not None:
        previous = (
            pl
            .concat([previous, updates])
            .sort("attempted_at", maintain_order=True)
            .unique(subset=KEY, keep="last")
        )
    return (
        previous
        .join(targets.select(KEY), on=KEY, how="semi")
        .join(editors.select(KEY), on=KEY, how="anti")
        .sort("page_id")
    )


def save_editor_attempts(
    runtime: Path,
    updates: pl.DataFrame | None,
    *,
    targets: pl.DataFrame,
    editors: pl.DataFrame,
) -> None:
    """Advance retries after committing successful histories.

    Args:
        runtime: Owner of the separate editor attempt ledger.
        updates: Unresolved heads attempted in the last batch.
        targets: Last accepted current article targets.
        editors: Last accepted observed editor histories.
    """
    store = ReportStore(
        runtime / DEFAULT_ROOT, flat_name=_EDITOR_ATTEMPTS_FLAT_NAME
    )
    with store.locked(_EDITOR_ATTEMPTS_KEY):
        previous = _read_editor_attempts(store, locked=True)
        if updates is not None:
            _validate_editor_attempts(updates)
        current = _current_editor_attempts(
            previous, updates, targets=targets, editors=editors
        )
        if current.equals(previous):
            return
        _validate_editor_attempts(current)
        store.write(
            _EDITOR_ATTEMPTS_KEY,
            ReportResult(
                family="article-editor-attempts", tables={"attempts": current}
            ),
            "",
            run_id=uuid4().hex,
            started_at=dt.datetime.now(dt.UTC),
            target={"site": "zhwiki"},
            locked=True,
        )


def _migrate_editor_attempts(
    runtime: Path,
    embedded: pl.DataFrame | None,
    tables: dict[str, pl.DataFrame],
) -> None:
    """Save embedded retries before replacing their selected bundle."""
    if embedded is not None:
        save_editor_attempts(
            runtime,
            embedded,
            targets=tables["targets"],
            editors=tables["editors"],
        )


def _retain_editors(
    previous: pl.DataFrame,
    update: pl.DataFrame | None,
    targets: pl.DataFrame,
) -> pl.DataFrame:
    """Keep editor observations for the exact selected heads.

    Returns:
        The latest editor observations belonging to the current targets.
    """
    if update is not None:
        previous = pl.concat([previous, update]).unique(
            subset=KEY,
            keep="last",
            maintain_order=True,
        )
    return previous.join(
        targets.select(KEY),
        on=KEY,
        how="semi",
        maintain_order="left",
    )


def checkpoint(  # ruff: ignore[too-many-arguments] - Single atomic checkpoint for the cohort and attempts.
    runtime: Path,
    *,
    members: pl.DataFrame | None = None,
    targets: pl.DataFrame | None = None,
    evidence: pl.DataFrame | None = None,
    attempted: dict[str, int | None] | None = None,
    attempts: pl.DataFrame | None = None,
    unavailable_revisions: pl.DataFrame | None = None,
    editors: pl.DataFrame | None = None,
) -> dict[str, pl.DataFrame]:
    """Atomically retain a cohort or batch of attribution results.

    Args:
        runtime: Toolforge runtime containing the separate current
            store.
        members: Complete rating-cutoff cohort, or none to retain it.
            Cached article cutoffs survive identical nonnull talk,
            class and listing boundaries.
        targets: Current-revision cohort for hourly attribution.
        evidence: Successful exact-revision evidence, when available.
        attempted: Page and revision identity attempted in this pass.
        attempts: Batched attempt times from a collection pass.
        unavailable_revisions: Exact owner and revision IDs confirmed
            deleted or text-hidden.
        editors: Public editor names through exact target heads.

    Returns:
        The selected tables, including earlier exact revisions. A failed
        attempt changes retry order and preserves existing evidence.
    """
    store = ReportStore(runtime / DEFAULT_ROOT, flat_name=_FLAT_NAME)
    with store.locked(_KEY):
        tables, embedded = _read(store, locked=True)
        previous_tables = tables.copy()
        if members is not None:
            previous = tables["members"]["observed_at"].max()
            latest = members["observed_at"].max()
            if previous is None or latest is None or latest >= previous:
                cutoff_key = [
                    "page_id",
                    "talk_page_id",
                    "grade",
                    "listing_talk_revision",
                    "listing_timestamp",
                ]
                cached = (
                    tables["members"]
                    .filter(
                        pl.all_horizontal(pl.col(cutoff_key).is_not_null()),
                    )
                    .select(
                        *cutoff_key,
                        *(
                            pl.col(name).alias(f"{name}_cached")
                            for name in ("revision_id", "article_timestamp")
                        ),
                    )
                )
                members = (
                    members
                    .join(cached, on=cutoff_key, how="left", validate="1:1")
                    .with_columns(
                        *(
                            pl.coalesce(name, f"{name}_cached").alias(name)
                            for name in ("revision_id", "article_timestamp")
                        ),
                    )
                    .select(list(MEMBER_SCHEMA))
                )
                tables["members"] = members
        if targets is not None:
            previous = tables["targets"]["observed_at"].max()
            latest = targets["observed_at"].max()
            if previous is None or latest is None or latest >= previous:
                tables["targets"] = targets
        if evidence is not None:
            evidence = retain_raw_binding(
                tables["evidence"],
                evidence,
                [*KEY, "contract", "eligible_bytes"],
            )
            tables["evidence"] = (
                pl
                .concat([tables["evidence"], evidence])
                .with_columns(
                    pl
                    .col("creation_revision", "creation_timestamp")
                    .max()
                    .over(KEY),
                )
                .sort(
                    pl.col("contract") == CONTRACT,
                    pl.col("contract") == LOCAL_CONTRACT,
                    "fetched_at",
                    maintain_order=True,
                )
                .unique(subset=KEY, keep="last", maintain_order=True)
            )
        tables["editors"] = _retain_editors(
            tables["editors"],
            editors,
            tables["targets"],
        )
        if attempted is not None:
            update = pl.DataFrame(
                [{**attempted, "attempted_at": dt.datetime.now(dt.UTC)}],
                schema=ATTEMPT_SCHEMA,
            )
            attempts = (
                update if attempts is None else pl.concat([attempts, update])
            )
        if attempts is not None:
            tables["attempts"] = (
                pl
                .concat([tables["attempts"], attempts])
                .sort("attempted_at")
                .unique(subset=KEY, keep="last", maintain_order=True)
            )
        if (
            unavailable_revisions is not None
            and not unavailable_revisions.is_empty()
        ):
            tables["evidence"] = tables["evidence"].join(
                unavailable_revisions.select(KEY),
                on=KEY,
                how="anti",
                maintain_order="left",
            )
            tables["attempts"] = tables["attempts"].join(
                unavailable_revisions.select(KEY),
                on=KEY,
                how="anti",
                maintain_order="left",
            )
            tables["editors"] = tables["editors"].join(
                unavailable_revisions.select(KEY),
                on=KEY,
                how="anti",
                maintain_order="left",
            )
        tables["attempts"] = (
            tables["attempts"]
            .join(
                pl.concat([
                    tables["members"]
                    .filter(
                        pl.col("listing_timestamp").is_not_null(),
                        pl.col("revision_id").is_null(),
                    )
                    .select(KEY),
                    tables["targets"].select(KEY),
                ]).unique(),
                on=KEY,
                how="semi",
                nulls_equal=True,
            )
            .join(
                complete_contributor_evidence(tables["evidence"]).select(KEY),
                on=KEY,
                how="anti",
                nulls_equal=True,
            )
        )
        if embedded is None and all(
            table.equals(previous_tables[name])
            for name, table in tables.items()
        ):
            return tables
        _validate(tables)
        _migrate_editor_attempts(runtime, embedded, tables)
        store.write(
            _KEY,
            ReportResult(family="current-authorship", tables=tables),
            "",
            run_id=uuid4().hex,
            started_at=dt.datetime.now(dt.UTC),
            target={"site": "zhwiki", "title": "Current article attribution"},
            locked=True,
        )
        return tables


def pending_cutoffs(tables: dict[str, pl.DataFrame]) -> pl.DataFrame:
    """Order unresolved assessment cutoffs across replica passes.

    Args:
        tables: Validated state from the durable current store.

    Returns:
        Unattempted rating cutoffs first, followed by the least recently
        attempted missing replica results.
    """
    return (
        tables["members"]
        .filter(
            pl.col("listing_timestamp").is_not_null(),
            pl.col("revision_id").is_null(),
        )
        .join(
            tables["attempts"]
            .filter(pl.col("revision_id").is_null())
            .select("page_id", "attempted_at"),
            on="page_id",
            how="left",
            validate="1:1",
        )
        .sort(
            "attempted_at",
            "listing_timestamp",
            "page_id",
            descending=[False, True, False],
            nulls_last=False,
        )
        .drop("attempted_at")
    )
