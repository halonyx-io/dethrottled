"""`dethrottled routes`: record the HTTP routes a client uses, and check them at start-up.

    dethrottled routes record --api http://127.0.0.1:8787 --file routes.json
    dethrottled routes check  --api http://127.0.0.1:8787 --file routes.json

`check` exits 1, printing each change, when a recorded route is gone, loses a
field the client may send, or now requires a field: fail loudly at start-up
rather than at 3 a.m. (Nyx's 1.10.1 review). New routes are listed but pass.
`record --only "POST /fetch" --only "POST /research"` keeps just those routes.
The data is `request_contracts` from GET /v2/capabilities.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request

from .contracts import diff


def _live(api: str, token: str = "") -> dict:
    request = urllib.request.Request(api.rstrip("/") + "/v2/capabilities",
                                     headers={"Authorization": "Bearer " + token} if token else {})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)["request_contracts"]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="dethrottled routes", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["record", "check"])
    parser.add_argument("--api", default="http://127.0.0.1:8787")
    parser.add_argument("--file", required=True)
    parser.add_argument("--token", default="", help="bearer token for a gateway")
    parser.add_argument("--only", action="append", default=[],
                        help='keep one route, as "METHOD /path" (repeatable)')
    args = parser.parse_args(argv)
    contracts = _live(args.api, args.token)
    if args.action == "record":
        routes = contracts["routes"]
        if args.only:
            wanted = {item.strip() for item in args.only}
            routes = [r for r in routes if "%s %s" % (r["method"], r["path"]) in wanted]
            missing = wanted - {"%s %s" % (r["method"], r["path"]) for r in routes}
            if missing:
                print("not served: " + ", ".join(sorted(missing)), file=sys.stderr)
                return 1
        with open(args.file, "w", encoding="utf-8") as handle:
            json.dump({"sha256": contracts.get("sha256"), "routes": routes}, handle, indent=1)
        print("recorded %d routes" % len(routes))
        return 0
    with open(args.file, encoding="utf-8") as handle:
        recorded = json.load(handle)
    result = diff(recorded["routes"], contracts["routes"])
    for change in result["breaking"]:
        print("BREAKING %s: %s%s" % (change["route"], change["change"],
                                     " " + change["field"] if change.get("field") else ""))
    if result["added"]:
        print("%d routes served that the file does not record" % len(result["added"]))
    if result["breaking"]:
        return 1
    print("routes match (%d recorded)" % len(recorded["routes"]))
    return 0
