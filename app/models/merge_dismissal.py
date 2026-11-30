"""A pair of records the board marked "not the same" on the merge screen, so it isn't offered
again. `kind` is debater / judge / institution; the pair is stored `low_id < high_id`. There is
no foreign key (the ids point at different tables by kind), so merges and deletes clean up their
own rows (`merge.forget_dismissals`)."""

from datetime import datetime, timezone

from sqlalchemy import DateTime, UniqueConstraint
from sqlmodel import Field, SQLModel


class MergeDismissal(SQLModel, table=True):
    __table_args__ = (UniqueConstraint("kind", "low_id", "high_id"),)

    id: int | None = Field(default=None, primary_key=True)
    kind: str = Field(index=True)
    low_id: int
    high_id: int
    dismissed_by: int | None = Field(default=None, foreign_key="user.id", ondelete="SET NULL")
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc), sa_type=DateTime(timezone=True))
