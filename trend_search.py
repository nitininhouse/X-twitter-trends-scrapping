"""Full-text search and filtering over stored trend snapshots.

Pure functions with no Flask or MongoDB dependencies so the search
behaviour can be unit-tested in isolation.
"""

import datetime

MAX_LIMIT = 200
DEFAULT_LIMIT = 50


def parse_datetime(value):
    """Parse 'YYYY-MM-DD' or 'YYYY-MM-DD HH:MM:SS' into a datetime.

    Raises ValueError for anything else.
    """
    value = value.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(value, fmt)
        except ValueError:
            continue
    raise ValueError(
        f"Invalid date '{value}': expected YYYY-MM-DD or YYYY-MM-DD HH:MM:SS"
    )


def _snapshot_date(doc):
    return doc.get("date_time") or datetime.datetime.min


def _is_worse(candidate, reference):
    """Return True when candidate ranks strictly after reference.

    Results sort by date_time descending (None treated as datetime.min),
    then trend text ascending.
    """
    cand_dt = candidate["date_time"] or datetime.datetime.min
    ref_dt = reference["date_time"] or datetime.datetime.min
    if cand_dt != ref_dt:
        return cand_dt < ref_dt
    return candidate["trend"] > reference["trend"]


def _find_worst_item(best):
    it = iter(best.values())
    worst = next(it)
    for item in it:
        if _is_worse(item, worst):
            worst = item
    return worst


def search_trends(documents, query=None, start_date=None, end_date=None,
                  case_sensitive=False, limit=DEFAULT_LIMIT,
                  *, presorted=False, end_exclusive=False):
    """Search trend snapshots for topics matching every query token.

    documents: iterable of snapshot dicts with 'trends' (list of str),
        'date_time' (datetime) and 'unique_id'. Pass presorted=True when
        documents already arrive ordered by date_time descending (e.g. a
        sorted MongoDB cursor) so snapshots stream lazily without loading
        the full history into memory.
    query: whitespace-separated tokens; a topic matches when it contains
        all tokens as substrings (AND semantics). None/blank matches all.
    start_date / end_date: datetime bounds on snapshot date_time (end_date
        is inclusive unless end_exclusive=True).
    case_sensitive: match token case exactly when True.
    limit: maximum number of distinct topics returned.

    Returns a list of dicts {trend, unique_id, date_time, occurrences},
    deduplicated by topic text keeping the most recent snapshot, sorted
    by date_time descending then topic ascending.

    Retains at most `limit` distinct topics in memory and stops consuming
    `documents` as soon as a snapshot is older than the worst retained
    topic's snapshot. `occurrences` counts only the scanned snapshots.
    """
    if limit < 1:
        return []

    tokens = query.split() if query else []
    if not case_sensitive:
        tokens = [token.lower() for token in tokens]

    docs = (
        documents
        if presorted
        else sorted(documents, key=_snapshot_date, reverse=True)
    )

    best = {}
    worst = None

    for doc in docs:
        date_time = doc.get("date_time")
        if start_date and (date_time is None or date_time < start_date):
            continue
        if end_date:
            if date_time is None:
                continue
            if end_exclusive and date_time >= end_date:
                continue
            if not end_exclusive and date_time > end_date:
                continue

        doc_dt = date_time or datetime.datetime.min
        # Remaining documents are no newer than this one. Once this snapshot
        # is strictly older than the worst retained topic, nothing left can
        # enter the top `limit` — stop before scanning its trends or fetching
        # further cursor batches.
        if worst is not None and len(best) >= limit:
            worst_dt = worst["date_time"] or datetime.datetime.min
            if doc_dt < worst_dt:
                break

        for trend in doc.get("trends") or []:
            if not isinstance(trend, str) or not trend.strip():
                continue
            existing = best.get(trend)
            if existing is not None:
                existing["occurrences"] += 1
                if date_time and (existing["date_time"] is None
                                  or date_time > existing["date_time"]):
                    existing["unique_id"] = doc.get("unique_id")
                    existing["date_time"] = date_time
                    if worst is existing:
                        worst = _find_worst_item(best)
                continue

            # When `best` is already full at the boundary timestamp, skip any
            # topic that sorts after the worst retained topic before running
            # token checks or allocating an entry.
            if worst is not None and len(best) >= limit:
                worst_dt = worst["date_time"] or datetime.datetime.min
                if doc_dt < worst_dt or (
                    doc_dt == worst_dt and trend >= worst["trend"]
                ):
                    continue

            haystack = trend if case_sensitive else trend.lower()
            if not all(token in haystack for token in tokens):
                continue

            entry = {
                "trend": trend,
                "unique_id": doc.get("unique_id"),
                "date_time": date_time,
                "occurrences": 1,
            }
            if len(best) >= limit and worst is not None:
                del best[worst["trend"]]
                best[trend] = entry
                worst = _find_worst_item(best)
            else:
                best[trend] = entry
                if len(best) == limit:
                    worst = _find_worst_item(best)

    # Stable two-pass sort: topic ascending within date_time descending.
    results = sorted(best.values(), key=lambda item: item["trend"])
    results.sort(key=lambda item: item["date_time"] or datetime.datetime.min,
                 reverse=True)
    for item in results:
        if item["date_time"] is not None:
            item["date_time"] = item["date_time"].strftime("%Y-%m-%d %H:%M:%S")
    return results[:limit]