import datetime
import subprocess
from types import SimpleNamespace

import mongomock
import pytest
from pymongo.errors import PyMongoError

import app as app_module


@pytest.fixture
def db(monkeypatch):
    client = mongomock.MongoClient()
    database = client.twitter_trends
    monkeypatch.setattr(app_module, "db", database)
    return database


@pytest.fixture
def client(db):
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as test_client:
        yield test_client


def seed(db):
    db.trends.insert_many([
        {
            "unique_id": "old-id",
            "trends": ["#Python", "#Flask"],
            "date_time": datetime.datetime(2026, 12, 20, 10, 0, 0),
            "ip_address": "1.2.3.4",
        },
        {
            "unique_id": "new-id",
            "trends": ["#Python", "#RustLang"],
            "date_time": datetime.datetime(2026, 12, 25, 18, 30, 0),
            "ip_address": "5.6.7.8",
        },
    ])


class TestIndex:
    def test_index_renders(self, client):
        response = client.get("/")
        assert response.status_code == 200
        assert b"Search &amp; Filter Trends" in response.data


class TestSearchEndpoint:
    def test_search_by_query(self, client, db):
        seed(db)
        response = client.get("/api/trends/search?q=python")
        assert response.status_code == 200
        data = response.get_json()
        assert data["query"] == "python"
        assert data["count"] == 1
        assert data["results"][0]["trend"] == "#Python"
        assert data["results"][0]["unique_id"] == "new-id"
        assert data["results"][0]["occurrences"] == 2

    def test_search_without_query_returns_all(self, client, db):
        seed(db)
        data = client.get("/api/trends/search").get_json()
        assert data["count"] == 3

    def test_search_empty_database(self, client, db):
        data = client.get("/api/trends/search?q=python").get_json()
        assert data == {"query": "python", "count": 0, "results": []}

    def test_date_range_filter(self, client, db):
        seed(db)
        data = client.get("/api/trends/search?start_date=2026-12-25").get_json()
        assert {r["trend"] for r in data["results"]} == {"#Python", "#RustLang"}

    def test_date_only_end_date_includes_whole_day(self, client, db):
        seed(db)
        data = client.get("/api/trends/search?end_date=2026-12-20").get_json()
        assert {r["trend"] for r in data["results"]} == {"#Python", "#Flask"}

    def test_date_only_end_date_includes_final_second(self, client, db):
        db.trends.insert_many([
            {
                "unique_id": "final-second",
                "trends": ["#FinalSecond"],
                "date_time": datetime.datetime(2026, 12, 20, 23, 59, 59, 999999),
                "ip_address": "1.2.3.4",
            },
            {
                "unique_id": "next-day",
                "trends": ["#NextDay"],
                "date_time": datetime.datetime(2026, 12, 21, 0, 0, 0),
                "ip_address": "1.2.3.4",
            },
        ])
        data = client.get("/api/trends/search?end_date=2026-12-20").get_json()
        assert {r["trend"] for r in data["results"]} == {"#FinalSecond"}

    def test_search_database_error_returns_500(self, client, db, monkeypatch):
        # Regression: database failures must return JSON errors, not raw 500s.
        def boom(*args, **kwargs):
            raise PyMongoError("database is down")

        monkeypatch.setattr(db.trends, "find", boom)
        response = client.get("/api/trends/search?q=python")
        assert response.status_code == 500
        assert "error" in response.get_json()

    def test_full_datetime_bounds(self, client, db):
        seed(db)
        data = client.get(
            "/api/trends/search?start_date=2026-12-20 10:00:00&end_date=2026-12-20 10:00:00"
        ).get_json()
        assert {r["trend"] for r in data["results"]} == {"#Python", "#Flask"}

    def test_case_sensitive_param(self, client, db):
        seed(db)
        data = client.get("/api/trends/search?q=PYTHON&case_sensitive=true").get_json()
        assert data["count"] == 0
        data = client.get("/api/trends/search?q=PYTHON").get_json()
        assert data["count"] == 1

    def test_limit_param(self, client, db):
        seed(db)
        data = client.get("/api/trends/search?limit=2").get_json()
        assert data["count"] == 2

    def test_limit_clamped_to_max(self, client, db):
        seed(db)
        response = client.get("/api/trends/search?limit=10000")
        assert response.status_code == 200

    def test_search_pushes_escaped_query_filter_and_streams_cursor(
        self, client, db, monkeypatch
    ):
        captured = {}
        closed = {"called": False}
        yielded = {"count": 0}

        class FakeCursor:
            def sort(self, spec):
                captured["sort"] = spec
                return self

            def batch_size(self, size):
                captured["batch_size"] = size
                return self

            def close(self):
                closed["called"] = True

            def __iter__(self):
                for idx in range(500):
                    yielded["count"] += 1
                    when = datetime.datetime(2026, 12, 25, 18, 0, 0) - datetime.timedelta(minutes=idx)
                    yield {
                        "unique_id": f"id-{idx}",
                        "trends": [f"#C++Topic{idx:03d}"],
                        "date_time": when,
                    }

        def fake_find(flt, proj):
            captured["filter"] = flt
            captured["projection"] = proj
            return FakeCursor()

        monkeypatch.setattr(db.trends, "find", fake_find)
        response = client.get("/api/trends/search?q=C%2B%2B&limit=2")
        assert response.status_code == 200
        data = response.get_json()
        assert [r["trend"] for r in data["results"]] == ["#C++Topic000", "#C++Topic001"]
        assert captured["filter"] == {"trends": {"$regex": r"C\+\+", "$options": "i"}}
        assert yielded["count"] == 3
        assert closed["called"] is True

    @pytest.mark.parametrize("args", [
        "start_date=bad",
        "end_date=2026/12/25",
        "start_date=2026-12-26&end_date=2026-12-20",
        "limit=abc",
        "limit=0",
        "limit=-5",
    ])
    def test_invalid_params_return_400(self, client, db, args):
        response = client.get(f"/api/trends/search?{args}")
        assert response.status_code == 400
        assert "error" in response.get_json()


class TestFetchTrends:
    @pytest.fixture(autouse=True)
    def no_scrape(self, monkeypatch):
        monkeypatch.setattr(app_module.subprocess, "run", lambda *a, **k: None)
        monkeypatch.setattr(app_module.time, "sleep", lambda *_: None)

    def test_returns_latest_snapshot(self, client, db):
        seed(db)
        response = client.get("/fetch-trends")
        assert response.status_code == 200
        data = response.get_json()
        assert data["trends"] == ["#Python", "#RustLang"]
        assert data["date_time"] == "2026-12-25 18:30:00"
        assert data["ip_address"] == "5.6.7.8"

    def test_empty_database_returns_404(self, client, db):
        # Regression: previously crashed with TypeError on latest["trends"].
        response = client.get("/fetch-trends")
        assert response.status_code == 404
        assert "error" in response.get_json()

    def test_scraper_failure_returns_502(self, client, db, monkeypatch):
        # Regression: previously an unhandled CalledProcessError became a raw 500.
        def fail(*args, **kwargs):
            raise subprocess.CalledProcessError(1, "selenium_script.py")
        monkeypatch.setattr(app_module.subprocess, "run", fail)
        response = client.get("/fetch-trends")
        assert response.status_code == 502
        assert "error" in response.get_json()

    def test_scraper_missing_interpreter_returns_502(self, client, db, monkeypatch):
        def fail(*args, **kwargs):
            raise FileNotFoundError("python not found")
        monkeypatch.setattr(app_module.subprocess, "run", fail)
        response = client.get("/fetch-trends")
        assert response.status_code == 502

    def test_fetch_trends_timeout_returns_504_and_kills_child(
        self, client, db, monkeypatch
    ):
        child = SimpleNamespace(killed=False)

        def kill():
            child.killed = True

        def wait():
            pass

        child.kill = kill
        child.wait = wait

        def explode(*args, **kwargs):
            exc = subprocess.TimeoutExpired(
                "python selenium_script.py", app_module.FETCH_TRENDS_TIMEOUT
            )
            exc.child = child
            raise exc

        monkeypatch.setattr(app_module.subprocess, "run", explode)
        monkeypatch.setattr(app_module.time, "sleep", lambda *_: None)
        response = client.get("/fetch-trends")
        assert response.status_code == 504
        assert "error" in response.get_json()
        assert child.killed

    def test_fetch_trends_returns_scrapers_own_snapshot(self, client, db, monkeypatch):
        # Regression: concurrent scrapes must not return each other's trends.
        db.trends.insert_many([
            {
                "unique_id": "other-id",
                "trends": ["#Latest"],
                "date_time": datetime.datetime(2026, 12, 25, 18, 30, 0),
                "ip_address": "5.6.7.8",
            },
            {
                "unique_id": "scraper-id",
                "trends": ["#FromScraper"],
                "date_time": datetime.datetime(2026, 12, 20, 10, 0, 0),
                "ip_address": "1.2.3.4",
            },
        ])

        def fake_run(*args, **kwargs):
            return subprocess.CompletedProcess(
                ["python", "selenium_script.py"],
                0,
                stdout="scraper-id\n",
                stderr="",
            )

        monkeypatch.setattr(app_module.subprocess, "run", fake_run)
        monkeypatch.setattr(app_module.time, "sleep", lambda *_: None)
        response = client.get("/fetch-trends")
        assert response.status_code == 200
        data = response.get_json()
        assert data["trends"] == ["#FromScraper"]
        assert data["date_time"] == "2026-12-20 10:00:00"
        assert data["ip_address"] == "1.2.3.4"

    def test_scraper_failure_is_logged(self, client, db, monkeypatch, caplog):
        def fail(*args, **kwargs):
            raise subprocess.CalledProcessError(1, "selenium_script.py")

        monkeypatch.setattr(app_module.subprocess, "run", fail)
        with caplog.at_level("ERROR", logger="app"):
            response = client.get("/fetch-trends")
        assert response.status_code == 502
        assert "error" in response.get_json()
        assert "Trend scraping failed" in caplog.text