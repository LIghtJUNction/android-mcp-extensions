#!/usr/bin/env python3
"""One daily automation tick via the authorized local Android MCP HTTP endpoint."""
import argparse
import http.client
import json
import os
import sys


def call(port, token, name, args):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=35)
    try:
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": name, "arguments": args}}, ensure_ascii=False)
        conn.request("POST", "/mcp/automation", body.encode("utf-8"),
                     {"Authorization": "Bearer " + token, "Content-Type": "application/json",
                      "Accept": "application/json"})
        res = conn.getresponse()
        if res.status != 200:
            raise RuntimeError("HTTP " + str(res.status))
        data = res.read(2_000_001)
        if len(data) > 2_000_000:
            raise RuntimeError("response_limit")
        reply = json.loads(data)
        result = reply.get("result", {})
        if "error" in reply or result.get("isError") or not isinstance(result.get("structuredContent"), dict):
            raise RuntimeError("MCP call rejected")
        return result["structuredContent"]
    finally:
        conn.close()


def tick(invoke, execute, allowed):
    failures = 0
    for rule in invoke("automation_due", {})["rules"]:
        rule_id = rule["id"]
        if rule_id not in allowed:
            print(json.dumps({"id": rule_id, "status": "not_allowed"}, ensure_ascii=False))
            continue
        if not execute:
            print(json.dumps({"id": rule_id, "key": rule["key"], "status": "due"}, ensure_ascii=False))
            continue
        # Allowlist entries explicitly opt in to that rule's current revision only.
        if allowed[rule_id] != rule["revision"]:
            print(json.dumps({"id": rule_id, "status": "revision_changed"}))
            continue
        try:
            result = invoke("automation_run", {"id": rule_id, "expectedRevision": rule["revision"],
                                                "key": rule["key"], "allowActions": rule["writes"]})
            entry = {"id": rule_id, "key": rule["key"], "status": result["status"]}
            if result["status"] == "deferred" and result.get("claimed") is False:
                entry["reason"] = result.get("result", {}).get("error", "unknown")
                entry["claimed"] = False
            print(json.dumps(entry))
            failures += result["status"] != "verified"
        except (OSError, RuntimeError, ValueError, KeyError, http.client.HTTPException):
            # A response may have been lost after a mutation. Never retry inside this invocation.
            print(json.dumps({"id": rule_id, "status": "unknown_or_rejected"}))
            failures += 1
    return int(bool(failures))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port", type=int, default=17843)
    p.add_argument("--execute", action="store_true", help="execute explicitly pinned rules; otherwise show due rules")
    p.add_argument("--allow", action="append", default=[], metavar="ID:REVISION",
                   help="reviewed rule ID and exact revision; repeat for multiple rules")
    a = p.parse_args()
    allowed = {}
    for spec in a.allow:
        try:
            name, raw = spec.rsplit(":", 1)
            rev = int(raw)
            if not name or rev < 1 or name in allowed:
                raise ValueError()
            allowed[name] = rev
        except ValueError:
            p.error("--allow requires unique ID:REVISION")
    token = os.environ.get("ANDROID_MCP_TOKEN", "")
    if not 24 <= len(token) <= 256 or not all(33 <= ord(c) <= 126 for c in token):
        p.error("set ANDROID_MCP_TOKEN to the existing authorized bearer token")
    if not 1 <= a.port <= 65535:
        p.error("invalid port")
    try:
        return tick(lambda n, args: call(a.port, token, n, args), a.execute, allowed)
    except (OSError, RuntimeError, ValueError, KeyError, http.client.HTTPException):
        print("MCP unavailable or rejected; no further calls", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
