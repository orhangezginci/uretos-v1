"""
crew-api

REST interface of the crew management module. Skeleton: health endpoint only.
"""
from __future__ import annotations

from flask import Flask, jsonify

app = Flask(__name__)


@app.route("/api/v1/crew/healthz", methods=["GET"])
def healthz():
    return jsonify({"status": "ok", "service": "crew-api"})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080)
