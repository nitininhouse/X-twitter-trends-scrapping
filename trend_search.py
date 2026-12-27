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


def search_trends(documents, query=None, start_date=None, end_date=None,
                  case_sensitive=False, limit=DEFAULT_LIMIT):
    """Search trend snapshots for topics matching every query token.

    documents: iterable of snapshot dicts with 'trends' (list of str),
        'date_time' (datetime) and 'unique_id'. They are processed newest
        snapshot first; callers should pre-sort by date_time descending so
        the early stop below is effective.
    query: whitespace-separated tokens; a topic matches when it contains
        all tokens as substrings (AND semantics). None/blank matches all.
    start_date / end_date: inclusive datetime bounds on snapshot date_time.
    case_sensitive: match token case exactly when True.
    limit: maximum number of distinct topics returned.

    Returns a list of dicts {trend, unique_id, date_time, occurrences},
    deduplicated by topic text keeping the most recent snapshot, sorted
    by date_time descending then topic ascending.

    Once `limit` distinct topics are retained and the remaining documents
    are older than the worst retained topic's snapshot, processing stops so
    the result limit applies before all snapshots and matches are retained.
    `occurrences` counts only the scanned snapshots.
    """
    tokens = query.split() if query else []
    if not case_sensitive:
        tokens = [token.lower() for token in tokens]

    # Process newest snapshots first so the earliest possible stop is exact:
    # an unscanned document can only contain topics at or below the current
    # document's date_time.
    docs = sorted(documents, key=_snapshot_date, reverse=True)

    best = {}
    for doc in docs:
        date_time = doc.get("date_time")
        if start_date and (date_time is None or date_time < start_date):
            continue
        if end_date and (date_time is None or date_time > end_date):
            continue
        for trend in doc.get("trends") or []:
            if not isinstance(trend, str) or not trend.strip():
                continue
            haystack = trend if case_sensitive else trend.lower()
            if not all(token in haystack for token in tokens):
                continue
            existing = best.get(trend)
            if existing is None:
                best[trend] = {
                    "trend": trend,
                    "unique_id": doc.get("unique_id"),
                    "date_time": date_time,
                    "occurrences": 1,
                }
            else:
                existing["occurrences"] += 1
                if date_time and (existing["date_time"] is None
                                  or date_time > existing["date_time"]):
                    existing["unique_id"] = doc.get("unique_id")
                    existing["date_time"] = date_time

        # Remaining documents are no newer than this one. Once it is older
        # than the worst retained result, nothing left can enter the top
        # `limit` (a tie on date still needs scanning for topic ordering).
        if len(best) >= limit and date_time is not None:
            boundary = _worst_retained_date(best, limit)
            if boundary is not None and date_time < boundary:
                break

    # Stable two-pass sort: topic ascending within date_time descending.
    results = sorted(best.values(), key=lambda item: item["trend"])
    results.sort(key=lambda item: item["date_time"] or datetime.datetime.min,
                 reverse=True)
    for item in results:
        if item["date_time"] is not None:
            item["date_time"] = item["date_time"].strftime("%Y-%m-%d %H:%M:%S")
    return results[:limit]


def _worst_retained_date(best, limit):
    """Date of the worst topic currently inside the top `limit` results."""
    ordered = sorted(best.values(), key=lambda item: item["trend"])
    ordered.sort(key=lambda item: item["date_time"] or datetime.datetime.min,
                 reverse=True)
    return ordered[limit - 1]["date_time"]