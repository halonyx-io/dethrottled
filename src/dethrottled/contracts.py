"""Compact discovery of required HTTP fields from the actual OpenAPI contract."""

import hashlib
import json


def requests(schema):
    routes = []
    for path, operations in sorted(schema["paths"].items()):
        for method, operation in sorted(operations.items()):
            body = (
                operation.get("requestBody", {})
                .get("content", {})
                .get("application/json", {})
                .get("schema", {})
            )
            if "$ref" in body:
                body = schema["components"]["schemas"][body["$ref"].rsplit("/", 1)[-1]]
            routes.append(
                {
                    "method": method.upper(),
                    "path": path,
                    "required_body_fields": body.get("required", []),
                    "body_fields": list(body.get("properties", {})),
                    "query_parameters": [
                        {"name": p["name"], "required": p.get("required", False)}
                        for p in operation.get("parameters", [])
                        if p.get("in") == "query"
                    ],
                }
            )
    # A digest of the route list, so a client can tell in one comparison
    # whether the contract it was written against still holds (1.11).
    digest = hashlib.sha256(json.dumps(routes, sort_keys=True).encode()).hexdigest()
    return {"openapi": "/openapi.json", "sha256": digest, "routes": routes}


def diff(recorded: list, live: list) -> dict:
    """What a client's recorded routes lost or gained against the live ones.

    `breaking` lists what can fail a recorded call: a route gone, a body field
    or query parameter it may send gone, or a field the live route now
    requires. `added` lists new routes, which break nothing.
    """
    def index(routes):
        return {(r["method"], r["path"]): r for r in routes}

    old, new = index(recorded), index(live)
    breaking = []
    for key, route in sorted(old.items()):
        current = new.get(key)
        label = "%s %s" % key
        if current is None:
            breaking.append({"route": label, "change": "route_removed"})
            continue
        for name in sorted(set(route.get("body_fields", [])) - set(current["body_fields"])):
            breaking.append({"route": label, "change": "body_field_removed", "field": name})
        sent = {p["name"] for p in route.get("query_parameters", [])}
        for name in sorted(sent - {p["name"] for p in current["query_parameters"]}):
            breaking.append({"route": label, "change": "query_parameter_removed",
                             "field": name})
        for name in sorted(set(current["required_body_fields"])
                           - set(route.get("required_body_fields", []))):
            breaking.append({"route": label, "change": "body_field_now_required",
                             "field": name})
    added = ["%s %s" % key for key in sorted(set(new) - set(old))]
    return {"breaking": breaking, "added": added}
