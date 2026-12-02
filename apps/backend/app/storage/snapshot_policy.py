"""Decides whether a freshly fetched PlatformData may replace the stored snapshot.

Order of rules:
  1. nothing stored                          -> replace
  2. new is complete                         -> replace
  3. stored is complete, new is partial      -> keep stored
  4. both partial, compared in this order (first difference decides):
       share of expected problems retrieved (only if both have an expected count),
       fewer failed sections, more solved problems
  5. still equal                             -> replace (newer data, keeps updated_at moving)

Pure functions, no I/O.
"""

from app.models.common import PlatformData


def _ratio(data: PlatformData) -> float | None:
    """Fraction of expected solved problems that were retrieved; None if not meaningful."""
    expected = data.metadata.solved_problems_expected
    if not expected or expected <= 0:
        return None
    return min(len(data.solved_problems) / expected, 1.0)


def should_replace(existing: PlatformData | None, new: PlatformData) -> tuple[bool, str]:
    """Return (replace?, reason)."""
    if existing is None:
        return True, "no existing snapshot"

    old_ok = existing.metadata.is_complete
    new_ok = new.metadata.is_complete

    if new_ok:
        return True, "new snapshot is complete"
    if old_ok:
        return False, "new snapshot is partial; kept the stored complete snapshot"

    # Both partial: compare quality.
    old_ratio, new_ratio = _ratio(existing), _ratio(new)
    if old_ratio is not None and new_ratio is not None and old_ratio != new_ratio:
        better = new_ratio > old_ratio
        return better, "retrieved a higher share of expected problems" if better else (
            "retrieved a lower share of expected problems"
        )

    old_failed = len(existing.metadata.failed_sections)
    new_failed = len(new.metadata.failed_sections)
    if old_failed != new_failed:
        better = new_failed < old_failed
        return better, "fewer failed sections" if better else "more failed sections"

    old_n, new_n = len(existing.solved_problems), len(new.solved_problems)
    if old_n != new_n:
        better = new_n > old_n
        return better, "more solved problems" if better else "fewer solved problems"

    # Equal on every measured dimension: take the newer snapshot. Otherwise a platform that
    # can never be complete (missing session, page budget, ...) would be frozen at its first
    # snapshot and re-scraped on every request without ever advancing `updated_at`.
    return True, "equal quality; accepted the newer snapshot"