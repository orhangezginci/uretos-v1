"""
Seed the 24 mockup crew members into schwarzwald-metallwaren via crew-api.

Uses the REST endpoint (crew-api -> RabbitMQ -> crew-command-service -> tenant DB). It runs inside crew-api,
behind the login that Traefik checks, and names the customer the way Traefik does:

    docker compose exec -T crew-api python - < scripts/seed_crew.py

Idempotent-ish: re-running creates duplicates with new member_ids.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

CREW_API_URL = "http://localhost:8080/api/v1/crew"
TENANT_ID = "schwarzwald-metallwaren"

MEMBERS = [
    # name, role_id, clearance_level, zone, skills, focus, progress
    ("Anna Weber", 102, 2, "station", ["Milling", "Turning"], "CNC-01", 75),
    ("Ben Schmitt", 106, 3, "station", ["CNC Programming", "5-Axis"], "CNC-03", 90),
    ("Clara Fischer", 104, 2, "available", ["CMM", "Gauging"], None, 0),
    ("David Becker", 110, 1, "training", ["Assembly"], "Cell-A", 40),
    ("Elena Ross", 109, 4, "available", ["Process Planning", "Lean"], None, 0),
    ("Finn Wagner", 112, 2, "station", ["Preventive Maintenance"], "M-07", 60),
    ("Greta Hofmann", 118, 3, "available", ["Multi-Cell"], None, 0),
    ("Hugo Klein", 101, 1, "available", ["Forklift", "Receiving"], None, 0),
    ("Iris Vogel", 105, 3, "station", ["SPC", "Audit"], "QC-Bench", 80),
    ("Jonas Meier", 114, 1, "training", ["OPC UA Basics"], "Dev-Lab", 20),
    ("Lea Schwarz", 116, 1, "training", ["Robotics Fundamentals"], "Robot-Cell", 15),
    ("Mika Neumann", 113, 4, "available", ["OPC UA Architecture", "Security"], None, 0),
    ("Nina Brandt", 107, 3, "station", ["CNC Specialist"], "CNC-02", 70),
    ("Olaf Schneider", 111, 2, "station", ["PLC Programming"], "Line-2", 55),
    ("Paula Lange", 120, 1, "available", [], None, 0),
    ("Quentin Rey", 121, 2, "available", ["QA Float"], None, 0),
    ("Rebecca Stein", 119, 2, "station", ["Shift Coverage"], "Line-1", 50),
    ("Samuel Vogel", 117, 1, "training", ["Toolmaking"], "Tool-Crib", 30),
    ("Tara Mueller", 108, 4, "available", ["5-Axis Lead"], None, 0),
    ("Uwe Zimmermann", 103, 3, "station", ["Setup", "Fixture Design"], "Setup-Bay", 65),
    ("Vera Koch", 122, 1, "training", [], None, 0),
    ("Werner Haas", 115, 4, "available", ["LOTO", "Safety"], None, 0),
    ("Xenia Durr", 104, 2, "available", ["Inspection"], None, 0),
("Yasmin Al-Farsi", 110, 2, "station", ["Assembly"], "Cell-B", 85),
]


def post(path: str, payload: dict) -> tuple[int, dict | None]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        path,
        data=data,
        headers={"Content-Type": "application/json", "X-Uretos-Tenant": TENANT_ID},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(body)
        except ValueError:
            return e.code, {"raw": body}
    except Exception as exc:  # pragma: no cover - network failure
        return 0, {"error": str(exc)}


def main() -> None:
    ok = 0
    failed = 0
    for name, role_id, clearance, zone, skills, focus, progress in MEMBERS:
        payload = {
            "name": name,
            "role_id": role_id,
            "clearance_level": clearance,
            "skills": skills,
            "zone": zone,
            "focus": focus,
            "progress": progress,
        }
        status, body = post(CREW_API_URL, payload)
        if 200 <= status < 300:
            member = (body or {}).get("member", {})
            print(f"[OK] {name} -> {member.get('member_id')} (role {role_id}, clearance {clearance})")
            ok += 1
        else:
            print(f"[FAIL] {name}: HTTP {status} - {body}")
            failed += 1

    print(f"\n{ok} created, {failed} failed.")


if __name__ == "__main__":
    main()
