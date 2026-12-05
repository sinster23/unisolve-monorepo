"""Models for what is stored in the Gist."""

from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

from app.models.common import PlatformData

SCHEMA_VERSION = 1

EntryStatus = Literal[
    "success",  # accepted, complete
    "partial",  # accepted, incomplete (only when ALLOW_PARTIAL_SNAPSHOTS=true)
    "rejected",  # fetched, but incomplete -> not stored (previous snapshot kept)
    "failed",  # adapter raised -> old one kept
]


class StoredSnapshot(PlatformData):
    """PlatformData plus the time this snapshot was accepted and persisted."""

    updated_at: AwareDatetime


class PlatformEntry(BaseModel):
    """Manifest row for one platform."""

    status: EntryStatus
    is_complete: bool = False
    last_attempted_at: AwareDatetime | None = None
    # Only moves when a new snapshot is accepted (equals the snapshot's updated_at).
    last_successful_at: AwareDatetime | None = None
    failed_sections: list[str] = Field(default_factory=list)
    stored_records: int = 0  # len(solved_problems) of the stored snapshot
    last_error: str | None = None


class Manifest(BaseModel):
    schema_version: int = SCHEMA_VERSION
    last_sync_attempt: AwareDatetime | None = None
    platforms: dict[str, PlatformEntry] = Field(default_factory=dict)


class SaveResult(BaseModel):
    accepted: bool
    reason: str
    snapshot: StoredSnapshot | None = None  # what is stored now (None if nothing stored)
    entry: PlatformEntry


def entry_for(
    snapshot: StoredSnapshot | None,
    *,
    status: EntryStatus,
    attempted_at: datetime,
    error: str | None = None,
) -> PlatformEntry:
    if snapshot is None:
        return PlatformEntry(
            status=status,
            is_complete=False,
            last_attempted_at=attempted_at,
            last_successful_at=None,
            failed_sections=[],
            stored_records=0,
            last_error=error,
        )
    return PlatformEntry(
        status=status,
        is_complete=snapshot.metadata.is_complete,
        last_attempted_at=attempted_at,
        last_successful_at=snapshot.updated_at,
        failed_sections=list(snapshot.metadata.failed_sections),
        stored_records=len(snapshot.solved_problems),
        last_error=error,
    )