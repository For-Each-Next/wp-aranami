"""Verify compatibility with retained listing-time authorship."""

# Fixture identities and expected counts remain explicit.
# ruff: file-ignore[magic-value-comparison,pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl

from data.articles import authorship_store as store
from shared.sources import wikiwho
from shared.support.parquet import parquet_metadata

_CREATION = dt.datetime(2020, 1, 1, tzinfo=dt.UTC)
_DAY = dt.date(2025, 1, 1)
_CUTOFF = dt.datetime(2025, 1, 2, tzinfo=dt.UTC)
_OBSERVED = dt.datetime(2025, 1, 3, tzinfo=dt.UTC)


def _contributor(
    editor: str, name: str | None, size: int, share: float
) -> dict:
    """Build one retained contributor with exact and raw counts.

    Returns:
        A record in the current listing contributor schema.
    """
    return {
        "editor": editor,
        "name": name,
        "tokens": 2,
        "bytes": size,
        "characters": size,
        "prose_characters": size,
        "raw_bytes": size,
        "share": share,
    }


class SavedListingAuthorshipTests(TestCase):
    """Validate saved historical contracts."""

    def setUp(self) -> None:
        """Prepare an isolated store and a recorded listing."""
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "authors.parquet"
        self.evidence = pl.DataFrame(
            [
                {
                    "page_id": 1,
                    "date": _DAY,
                    "grade": "GA",
                    "action": "added",
                    "contract": store.CONTRACT,
                    "eligible_bytes": 15,
                    "listing_revision": 20,
                    "creation_revision": 10,
                    "cutoff": _CUTOFF,
                    "creation": _CREATION,
                    "fetched_at": _OBSERVED,
                    "authors": ["Alice", "Bob"],
                    "contributors": [
                        _contributor("1", "Alice", 6, 0.4),
                        _contributor("2", "Bob", 6, 0.4),
                    ],
                },
            ],
            schema=store.SCHEMA,
        )

    def test_retained_contracts_keep_ties_and_prefer_exact_evidence(
        self,
    ) -> None:
        """Read both contracts and prefer exact byte scores."""
        fallback = self.evidence.with_columns(
            pl.lit(store.FALLBACK_CONTRACT).alias("contract"),
            pl.lit(12, dtype=pl.UInt32).alias("eligible_bytes"),
            pl.lit(_OBSERVED + dt.timedelta(days=1)).alias("fetched_at"),
            pl
            .col("contributors")
            .list.eval(
                pl.element().struct.with_fields(
                    pl.lit(None, dtype=pl.UInt32).alias("characters"),
                    pl.lit(None, dtype=pl.UInt32).alias("prose_characters"),
                    pl.lit(0.5).alias("share"),
                ),
            )
            .alias("contributors"),
        )
        store.save(self.path, self.evidence)
        store.save(self.path, fallback)

        retained = store.load(self.path)
        assert retained["contract"].to_list() == [
            store.CONTRACT,
            store.FALLBACK_CONTRACT,
        ]
        assert retained["authors"].to_list() == [["Alice", "Bob"]] * 2
        preferred = store.preferred_observations(retained, store.KEY[:-1])
        assert preferred.equals(self.evidence)

    def test_legacy_token_counts_survive_a_store_merge(self) -> None:
        """Preserve original scores and unknown fields."""
        legacy = self.evidence.drop(
            "creation_revision", "eligible_bytes"
        ).with_columns(
            pl.lit("wikiwho-zh:editor-token-count").alias("contract"),
            pl.col("contributors").list.eval(
                pl.struct(
                    *(
                        pl.element().struct.field(name)
                        for name in ("editor", "name", "tokens")
                    ),
                    pl.lit(0.5).alias("share"),
                ),
            ),
        )
        legacy.write_parquet(
            self.path,
            metadata=parquet_metadata(legacy, contract="article-authorship"),
        )

        retained = store.load(self.path)
        assert retained["creation_revision"].to_list() == [None]
        assert retained["eligible_bytes"].to_list() == [None]
        assert retained["contributors"].to_list()[0][0]["bytes"] is None

        store.save(self.path, self.evidence)
        assert store.load(self.path).height == 2

    def test_v3_byte_scores_remain_readable(self) -> None:
        """Read zero-byte shares under their original contract."""
        contributors = [
            _contributor("1", "Alice", 6, 1.0),
            {**_contributor("2", "Bob", 0, 0.0), "raw_bytes": 17},
        ]
        legacy = (
            self.evidence
            .drop("eligible_bytes")
            .with_columns(
                pl.lit("wikiwho-zh:listing-range-nonref-bytes-v3").alias(
                    "contract",
                ),
                pl.lit(["Alice"]).alias("authors"),
                pl.lit(contributors, dtype=store.SCHEMA["contributors"]).alias(
                    "contributors",
                ),
            )
            .with_columns(
                pl.col("contributors").list.eval(
                    pl.struct(
                        *(
                            pl.element().struct.field(name)
                            for name in (
                                "editor",
                                "name",
                                "tokens",
                                "bytes",
                                "share",
                            )
                        ),
                    ),
                ),
            )
        )
        legacy.write_parquet(
            self.path,
            metadata=parquet_metadata(legacy, contract="article-authorship"),
        )

        retained = store.load(self.path)
        assert retained["eligible_bytes"].to_list() == [None]
        assert retained["contributors"].to_list()[0][1]["share"] == 0
        assert retained["contributors"].to_list()[0][0]["characters"] is None

        store.save(self.path, self.evidence)
        assert store.load(self.path).height == 2

    def test_eligible_total_cannot_be_smaller_than_attributed_bytes(
        self,
    ) -> None:
        """Preserve evidence when totals fail validation."""
        store.save(self.path, self.evidence)
        invalid = self.evidence.with_columns(
            pl.lit(1, dtype=pl.UInt32).alias("eligible_bytes"),
        )
        with self.assertRaises(ValueError):
            store.save(self.path, invalid)
        assert store.load(self.path).equals(self.evidence)

    def test_unknown_leader_preserves_known_contributors(self) -> None:
        """Keep known contributors when the leader is unknown."""
        proof = self.evidence.with_columns(
            pl.lit(10, dtype=pl.UInt32).alias("eligible_bytes"),
            pl.lit(None, dtype=pl.List(pl.String)).alias("authors"),
            pl.lit(
                [
                    _contributor("1", "Alice", 4, 0.4),
                    _contributor("9", None, 6, 0.6),
                ],
                dtype=store.SCHEMA["contributors"],
            ).alias("contributors"),
        )
        store.save(self.path, proof)
        assert store.load(self.path).equals(proof)

        with self.assertRaises(ValueError):
            store.save(
                self.path,
                proof.with_columns(pl.lit(["Alice"]).alias("authors")),
            )

    def test_known_leaders_cannot_be_replaced_by_unknown_authors(self) -> None:
        """Require known names from the leading retained byte scores."""
        with self.assertRaises(ValueError):
            store.save(
                self.path,
                self.evidence.with_columns(
                    pl.lit(None, dtype=pl.List(pl.String)).alias("authors"),
                ),
            )

    def test_missing_data_and_corruption_are_distinct(self) -> None:
        """Reject damaged legacy files and preserve their bytes."""
        assert store.load(self.path).is_empty()
        self.path.write_bytes(b"invalid")
        with self.assertRaises(ValueError):
            store.load(self.path)
        assert self.path.read_bytes() == b"invalid"

    def test_tampered_leaders_are_rejected(self) -> None:
        """Check principal authors against the saved scores."""
        altered = self.evidence.with_columns(
            pl.lit(["Someone else"]).alias("authors"),
        )
        altered.write_parquet(
            self.path,
            metadata=parquet_metadata(altered, contract="article-authorship"),
        )
        with self.assertRaises(ValueError):
            store.load(self.path)

    def test_storage_bound_keeps_existing_evidence(self) -> None:
        """Preserve evidence when a merge exceeds storage limits."""
        store.save(self.path, self.evidence)
        second = self.evidence.with_columns(pl.lit("FA").alias("grade"))
        with (
            patch.object(store, "_MAX_ROWS", 1),
            self.assertRaises(ValueError),
        ):
            store.save(self.path, second)
        assert store.load(self.path).equals(self.evidence)


class EditorNameLookupTests(TestCase):
    """Verify Wikimedia resolution of stored contributor identities."""

    @staticmethod
    def test_user_ids_and_anonymous_names() -> None:
        """Exclude hidden users and unsafe identities."""
        site = Mock()
        site.simple_request.return_value.submit.return_value = {
            "query": {
                "users": [
                    {"userid": 1, "name": "Renamed"},
                    {"userid": 2, "missing": True},
                    {"userid": 3, "name": "Bad|name"},
                ],
            },
        }
        assert wikiwho.usernames(site, ["1", "2", "3", "0|192.0.2.1"]) == {
            "1": "Renamed",
            "0|192.0.2.1": "192.0.2.1",
        }
