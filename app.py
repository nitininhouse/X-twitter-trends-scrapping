import datetime
import subprocess
import time
from flask import Flask, render_template, jsonify, request
from pymongo import MongoClient

from trend_search import DEFAULT_LIMIT, MAX_LIMIT, parse_datetime, search_trends

app = Flask(__name__)
client = MongoClient("mongodb://localhost:27017/")
db = client.twitter_trends

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/fetch-trends', methods=['GET'])
def fetch_trends():
    try:
        subprocess.run(['python', 'selenium_script.py'], check=True)
    except (subprocess.CalledProcessError, OSError) as exc:
        return jsonify({"error": f"Trend scraping failed: {exc}"}), 502

    time.sleep(5)

    latest = db.trends.find_one(sort=[("date_time", -1)])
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

    # A date-only end_date includes the whole day, not just midnight.
    if end_date and len(end_raw.strip()) == 10:
        end_date += datetime.timedelta(days=1) - datetime.timedelta(seconds=1)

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

    documents = list(db.trends.find({}, {"_id": 0}))
    results = search_trends(
        documents,
        query=query,
        start_date=start_date,
        end_date=end_date,
        case_sensitive=case_sensitive,
        limit=limit,
    )
    return jsonify({"query": query, "count": len(results), "results": results})

if __name__ == '__main__':
    app.run(debug=True)