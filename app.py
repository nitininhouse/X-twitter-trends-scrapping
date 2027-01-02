import datetime
import logging
import os
import re
import subprocess
import time
from flask import Flask, render_template, jsonify, request
from pymongo import MongoClient
from pymongo.errors import PyMongoError

from trend_search import DEFAULT_LIMIT, MAX_LIMIT, parse_datetime, search_trends

app = Flask(__name__)

# Same MongoDB URI and database the scraper (selenium_script.py) writes to.
MONGO_URI = os.environ.get("MONGO_URI", "mongodb://localhost:27017/")
client = MongoClient(MONGO_URI)
db = client.twitter_trends

FETCH_TRENDS_TIMEOUT = 30

logger = logging.getLogger(__name__)

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/fetch-trends', methods=['GET'])
def fetch_trends():
    try:
        result = subprocess.run(
            ['python', 'selenium_script.py'],
            check=True,
            capture_output=True,
            text=True,
            timeout=FETCH_TRENDS_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        child = getattr(exc, "child", None)
        if child is not None:
            child.kill()
            child.wait()
        logger.exception(
            "Trend scraping timed out after %s seconds", FETCH_TRENDS_TIMEOUT
        )
        return jsonify({"error": "Trend scraping timed out"}), 504
    except (subprocess.CalledProcessError, OSError) as exc:
        logger.exception("Trend scraping failed")
        return jsonify({"error": f"Trend scraping failed: {exc}"}), 502

    time.sleep(5)

    # The scraper prints the id of the snapshot it just inserted; fetch that
    # exact snapshot so concurrent scrapes cannot return each other's trends.
    inserted_id = None
    stdout = getattr(result, "stdout", "") or ""
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if line:
            inserted_id = line
            break

    try:
        if inserted_id:
            latest = db.trends.find_one({"unique_id": inserted_id})
        else:
            latest = db.trends.find_one(sort=[("date_time", -1)])
    except PyMongoError as exc:
        logger.exception("Failed to read trend snapshot from MongoDB")
        return jsonify({"error": "Failed to read trends: database error"}), 500

    if latest is None:
        return jsonify({"error": "No trends found. Run the scraper first."}), 404

    return jsonify({
        "trends": latest["trends"],
        "date_time": latest["date_time"].strftime('%Y-%m-%d %H:%M:%S'),
        "ip_address": latest["ip_address"]
    })

@app.route('/api/trends/search', methods=['GET'])
def search():
    query = request.args.get('q', '')

    try:
        start_date = parse_datetime(request.args['start_date']) if request.args.get('start_date') else None
        end_raw = request.args.get('end_date')
        end_date = parse_datetime(end_raw) if end_raw else None
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    # A date-only end_date covers the whole day. Use the start of the
    # following day as an exclusive upper bound so snapshots from the final
    # second of the end date are still included.
    end_is_date_only = bool(end_raw) and len(end_raw.strip()) == 10
    if end_is_date_only:
        end_date = end_date + datetime.timedelta(days=1)

    if start_date and end_date and start_date > end_date:
        return jsonify({"error": "start_date must not be after end_date"}), 400

    try:
        limit = int(request.args.get('limit', DEFAULT_LIMIT))
    except ValueError:
        return jsonify({"error": "limit must be an integer"}), 400
    if limit < 1:
        return jsonify({"error": "limit must be at least 1"}), 400
    limit = min(limit, MAX_LIMIT)

    case_sensitive = request.args.get('case_sensitive', 'false').lower() in ('true', '1', 'yes')

    # Push date and query-token filters into MongoDB and stream the sorted
    # cursor lazily so large histories never materialize in worker memory.
    mongo_filter = {}
    if start_date:
        mongo_filter["date_time"] = {"$gte": start_date}
    if end_date:
        operator = "$lt" if end_is_date_only else "$lte"
        mongo_filter.setdefault("date_time", {})[operator] = end_date

    raw_tokens = query.split() if query else []
    if raw_tokens:
        regex_opts = {} if case_sensitive else {"$options": "i"}
        token_clauses = [
            {"trends": {"$regex": re.escape(tok), **regex_opts}}
            for tok in raw_tokens
        ]
        if len(token_clauses) == 1:
            mongo_filter.update(token_clauses[0])
        else:
            mongo_filter["$and"] = token_clauses

    cursor = None
    try:
        cursor = db.trends.find(
            mongo_filter,
            {"_id": 0, "trends": 1, "date_time": 1, "unique_id": 1},
        ).sort([("date_time", -1)])
        if hasattr(cursor, "batch_size"):
            cursor = cursor.batch_size(max(limit, DEFAULT_LIMIT))
        results = search_trends(
            cursor,
            query=query,
            start_date=start_date,
            end_date=end_date,
            end_exclusive=end_is_date_only,
            case_sensitive=case_sensitive,
            limit=limit,
            presorted=True,
        )
    except PyMongoError:
        logger.exception("Trend search query failed")
        return jsonify({"error": "Search failed: database error"}), 500
    finally:
        if cursor is not None and hasattr(cursor, "close"):
            cursor.close()

    return jsonify({"query": query, "count": len(results), "results": results})

if __name__ == '__main__':
    app.run(debug=True)