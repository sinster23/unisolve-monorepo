"""Decides whether a freshly fetched PlatformData may replace the stored snapshot.

Rules (allow_partial=False, the default):
  1. new is incomplete                        -> keep stored / do not update
  2. new is complete                          -> replace / persist

With allow_partial=True (ALLOW_PARTIAL_SNAPSHOTS in the environment), incomplete
scrapes may also be stored -- but a complete snapshot is never regressed to partial:
  1. new is complete                          -> replace / persist
  2. stored is complete, new is incomplete    -> keep stored
  3. nothing stored, or stored is partial     -> replace (advance updated_at)

Pure functions, no I/O.
"""

from app.models.common import PlatformData


def should_replace(
    existing: PlatformData | None, new: PlatformData, *, allow_partial: bool = False
) -> tuple[bool, str]:
    """Return (replace?, reason).

    By default a snapshot is ONLY persisted to the Gist if the new scrape completed
    successfully (`is_complete == True`); incomplete scrapes never update or create a
    stored snapshot. With `allow_partial`, incomplete scrapes may be stored too, but
    never in place of a complete one.
    """
    if new.metadata.is_complete:
        return True, "new snapshot is complete"

    if not allow_partial:
        return False, "new snapshot is incomplete; Gist was not updated"

    if existing is not None and existing.metadata.is_complete:
        return False, "new snapshot is incomplete; kept the stored complete snapshot"

    return True, "new snapshot is incomplete; allowed by ALLOW_PARTIAL_SNAPSHOTS"
