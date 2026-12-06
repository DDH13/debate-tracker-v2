"""A persisted copy of one of the public pages' expensive shared values (field means, category
figures, school aggregates, tournament snapshots, the overview), written by
`app/services/public_site/cache.py`. On a serverless host each instance's in-process cache is
short-lived, so without this every cold instance rebuilt them from full-table queries.

`data` is the value encoded by `cache.encode` (JSON, never pickle). Rows are disposable: any
data write deletes them all, and a row older than `PUBLIC_SNAPSHOT_TTL_SECONDS` is rebuilt."""

from datetime import datetime, timezone

from sqlalchemy import DateTime, Text
from sqlmodel import Field, SQLModel


class PublicSnapshot(SQLModel, table=True):
    __tablename__ = "public_snapshot"

    key: str = Field(primary_key=True)
    data: str = Field(sa_type=Text)
    computed_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc), sa_type=DateTime(timezone=True)
    )
