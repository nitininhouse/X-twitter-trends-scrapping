import datetime

import pytest

from trend_search import DEFAULT_LIMIT, parse_datetime, search_trends


def make_doc(topics, when, unique_id="id-1"):
    return {"trends": topics, "date_time": when, "unique_id": unique_id}


OLDER = datetime.datetime(2026, 12, 20, 10, 0, 0)
NEWER = datetime.datetime(2026, 12, 25, 18, 30, 0)


class TestParseDatetime:
    def test_date_only(self):
        assert parse_datetime("2026-12-25") == datetime.datetime(2026, 12, 25)

    def test_full_datetime(self):
        assert parse_datetime("2026-12-25 18:30:00") == NEWER

    def test_strips_whitespace(self):
        assert parse_datetime("  2026-12-25  ") == datetime.datetime(2026, 12, 25)

    @pytest.mark.parametrize("bad", ["", "25-12-2026", "2026/12/25", "not-a-date", "2026-13-01"])
    def test_invalid_raises(self, bad):
        with pytest.raises(ValueError, match="Invalid date"):
            parse_datetime(bad)


class TestSearchTrends:
    def test_no_query_returns_all_topics(self):
        docs = [make_doc(["#Python", "Flask"], NEWER)]
        results = search_trends(docs)
        assert [r["trend"] for r in results] == ["#Python", "Flask"]

    def test_blank_query_returns_all_topics(self):
        docs = [make_doc(["#Python"], NEWER)]
        assert len(search_trends(docs, query="   ")) == 1

    def test_substring_match_case_insensitive(self):
        docs = [make_doc(["#PythonTrends", "JavaScript"], NEWER)]
        results = search_trends(docs, query="python")
        assert [r["trend"] for r in results] == ["#PythonTrends"]

    def test_case_sensitive(self):
        docs = [make_doc(["#Python", "#python"], NEWER)]
        results = search_trends(docs, query="Python", case_sensitive=True)
        assert [r["trend"] for r in results] == ["#Python"]

    def test_multi_token_and_semantics(self):
        docs = [make_doc(["Python Flask tutorial", "Python only", "Flask only"], NEWER)]
        results = search_trends(docs, query="python flask")
        assert [r["trend"] for r in results] == ["Python Flask tutorial"]

    def test_no_match_returns_empty(self):
        docs = [make_doc(["#Python"], NEWER)]
        assert search_trends(docs, query="rust") == []

    def test_empty_documents(self):
        assert search_trends([], query="python") == []

    def test_dedup_keeps_most_recent_and_counts_occurrences(self):
        docs = [
            make_doc(["#Python"], NEWER, "new-id"),
            make_doc(["#Python"], OLDER, "old-id"),
        ]
        results = search_trends(docs, query="python")
        assert len(results) == 1
        assert results[0]["unique_id"] == "new-id"
        assert results[0]["occurrences"] == 2
        assert results[0]["date_time"] == "2026-12-25 18:30:00"

    def test_start_date_filter_inclusive(self):
        docs = [make_doc(["old"], OLDER), make_doc(["new"], NEWER)]
        results = search_trends(docs, start_date=NEWER)
        assert [r["trend"] for r in results] == ["new"]

    def test_end_date_filter_inclusive(self):
        docs = [make_doc(["old"], OLDER), make_doc(["new"], NEWER)]
        results = search_trends(docs, end_date=NEWER)
        assert [r["trend"] for r in results] == ["new", "old"]

    def test_date_range_combined_with_query(self):
        docs = [
            make_doc(["#Python"], OLDER, "old-id"),
            make_doc(["#Python", "#Rust"], NEWER, "new-id"),
        ]
        results = search_trends(docs, query="python", start_date=NEWER)
        assert len(results) == 1
        assert results[0]["unique_id"] == "new-id"
        assert results[0]["occurrences"] == 1

    def test_sorted_by_date_desc_then_topic_asc(self):
        middle = datetime.datetime(2026, 12, 22)
        docs = [
            make_doc(["zeta", "alpha"], NEWER),
            make_doc(["beta"], middle),
        ]
        results = search_trends(docs)
        assert [r["trend"] for r in results] == ["alpha", "zeta", "beta"]

    def test_limit(self):
        docs = [make_doc([f"topic{i}" for i in range(10)], NEWER)]
        assert len(search_trends(docs, limit=3)) == 3

    def test_default_limit(self):
        docs = [make_doc([f"topic{i:03d}" for i in range(DEFAULT_LIMIT + 10)], NEWER)]
        assert len(search_trends(docs)) == DEFAULT_LIMIT

    def test_limit_stops_processing_before_older_snapshots(self):
        # With a small limit, snapshots older than the worst retained result
        # must not be scanned or retained at all.
        docs = [
            make_doc(["#Late"], datetime.datetime(2026, 12, 25, 12, 0, 0), "late"),
            make_doc(["#EarlyOnly"], datetime.datetime(2026, 12, 20, 10, 0, 0), "early"),
            make_doc(["#Zed"], datetime.datetime(2026, 12, 25, 12, 0, 0), "zed"),
            make_doc(["#Older"], datetime.datetime(2026, 12, 19), "older"),
            make_doc(["#Alpha"], datetime.datetime(2026, 12, 25, 12, 0, 0), "alpha"),
            make_doc(["#Mid"], datetime.datetime(2026, 12, 20, 10, 0, 0), "mid"),
        ]
        results = search_trends(docs, limit=3)
        assert [r["trend"] for r in results] == ["#Alpha", "#Late", "#Zed"]
        assert all(r["occurrences"] == 1 for r in results)
        assert {r["unique_id"] for r in results} == {"late", "zed", "alpha"}

    def test_keeps_scanning_when_next_snapshot_ties_boundary_date(self):
        # A snapshot at the same date as the boundary can still contain a
        # topic that ranks above it, so equal dates must keep being scanned.
        docs = [
            make_doc(["#B"], NEWER, "b"),
            make_doc(["#A"], NEWER, "a"),
            make_doc(["#AA"], NEWER, "aa"),
            make_doc(["#C"], OLDER, "c"),
        ]
        results = search_trends(docs, limit=2)
        assert [r["trend"] for r in results] == ["#A", "#AA"]

    def test_unsorted_input_is_still_exact(self):
        # Documents are ordered newest-first internally, so caller order
        # cannot change the result.
        docs = [
            make_doc(["#Beta"], OLDER, "older"),
            make_doc(["#Alpha"], NEWER, "newer"),
            make_doc(["#Gamma"], datetime.datetime(2026, 12, 22), "middle"),
        ]
        results = search_trends(docs, limit=2)
        assert [r["trend"] for r in results] == ["#Alpha", "#Gamma"]

    def test_skips_non_string_and_blank_topics(self):
        docs = [make_doc([None, 42, "", "   ", "#Valid"], NEWER)]
        results = search_trends(docs)
        assert [r["trend"] for r in results] == ["#Valid"]

    def test_missing_trends_key(self):
        docs = [{"date_time": NEWER, "unique_id": "x"}]
        assert search_trends(docs) == []

    def test_missing_date_excluded_by_date_filter(self):
        docs = [{"trends": ["#NoDate"], "unique_id": "x"}]
        assert search_trends(docs, start_date=OLDER) == []
        assert search_trends(docs, end_date=NEWER) == []

    def test_missing_date_included_without_filter(self):
        docs = [{"trends": ["#NoDate"], "unique_id": "x"}]
        results = search_trends(docs)
        assert results[0]["date_time"] is None

    def test_presorted_stream_stops_before_exhausting_older_snapshots(self):
        consumed = 0

        def stream():
            nonlocal consumed
            for idx in range(1000):
                consumed += 1
                when = datetime.datetime(2026, 12, 25, 12, 0, 0) - datetime.timedelta(minutes=idx)
                yield make_doc([f"#Topic{idx:04d}"], when, f"id-{idx}")

        results = search_trends(stream(), limit=3, presorted=True)
        assert [r["trend"] for r in results] == ["#Topic0000", "#Topic0001", "#Topic0002"]
        # Consumes the 3 top snapshots plus 1 older snapshot header to detect
        # the date boundary, never the remaining 996 snapshots.
        assert consumed == 4

    def test_single_large_snapshot_retains_at_most_limit_topics(self):
        topics = [f"#Topic{i:04d}" for i in range(500, -1, -1)]
        docs = [make_doc(topics, NEWER, "big")]
        results = search_trends(docs, limit=4, presorted=True)
        assert [r["trend"] for r in results] == [
            "#Topic0000",
            "#Topic0001",
            "#Topic0002",
            "#Topic0003",
        ]