"""Select latest public edits for registered contributors."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Column, MetaData, Table, select

from shared.sources.quarry import tables

if TYPE_CHECKING:
    from sqlalchemy.sql import Select

MAX_ACTIVITY_NAMES = 200
_HIDDEN_USER = 4

# The public user index filters concealed identities while preserving
# the actor and timestamp index for the correlated lookup.
_REVISION_USER_INDEX = Table(
    "revision_userindex",
    MetaData(),
    *(
        Column(name, getattr(tables.Revision, name).type)
        for name in ("rev_id", "rev_actor", "rev_timestamp", "rev_deleted")
    ),
)


def activity_statement(names: tuple[str, ...]) -> Select:
    """Project one indexed public edit timestamp per registered account.

    Returns:
        A branch for the wiki's shared Replica statement.

    Raises:
        ValueError: The requested accounts exceed the source bound.
    """
    if not names or len(names) > MAX_ACTIVITY_NAMES:
        message = "Invalid contributor observation batch."
        raise ValueError(message)
    actor, revision = tables.Actor, _REVISION_USER_INDEX.c
    latest = (
        select(revision.rev_timestamp)
        .where(
            revision.rev_actor == actor.actor_id,
            revision.rev_deleted.bitwise_and(_HIDDEN_USER) == 0,
        )
        .order_by(revision.rev_timestamp.desc(), revision.rev_id.desc())
        .limit(1)
        .correlate(actor)
        .scalar_subquery()
    )
    return select(
        actor.actor_name.label("name"),
        latest.label("last_active"),
    ).where(actor.actor_name.in_(names), actor.actor_user.is_not(None))
