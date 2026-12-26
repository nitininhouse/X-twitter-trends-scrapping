import datetime
import subprocess

import mongomock
import pytest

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