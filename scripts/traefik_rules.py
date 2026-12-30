"""
Turns the Traefik labels in docker-compose.yml into a rules file for a test.

  docker compose config --format json | python3 scripts/traefik_rules.py <name of the test containers>
"""
import json
import sys

LISTS = {"entrypoints", "middlewares", "authresponseheaders", "accesscontrolalloworiginlist",
         "accesscontrolallowmethods", "accesscontrolallowheaders"}
name, services = sys.argv[1], json.load(sys.stdin)["services"]
containers = {"auth-api": f"{name}-auth", "admin-api": f"{name}-admin", "crew-api": f"{name}-crew-api",
              "shopfloor-bff-api": f"{name}-shopfloor"}
rules = {}
for service, container in containers.items():
    routers, target_service = [], None
    for label, value in services[service]["labels"].items():
        path = label.split(".")
        if path[:2] != ["traefik", "http"]:
            continue
        if path[-1] == "port":  # traefik.http.services.<service>.loadbalancer.server.port
            path, value = [*path[:-2], "servers"], [{"url": f"http://{container}:{value}"}]
            target_service = path[3]
        elif path[-1].lower() in LISTS:
            value = value.split(",")
        elif value in ("true", "false") or value.isdigit():
            value = json.loads(value)
        else:
            value = value.replace("uretos-auth-api:", f"{containers['auth-api']}:")
        if path[2] == "routers":
            routers.append(path[3])
        target = rules
        for part in path[1:-1]:
            target = target.setdefault(part, {})
        target[path[-1]] = value
    for router in routers:  # Traefik does this by itself for containers, but not for a file
        rules["http"]["routers"][router].setdefault("service", target_service)
json.dump(rules, sys.stdout, indent=1)
