#!/usr/bin/env python3
"""Мінімальний фід для дашборду: читає `jobs.py list --json` і друкує компактний JSON для веб-віджета.

  python3 scripts/jobs.py list --json | python3 examples/dashboard_summary.py

Показує тільки те, що важливо людині: оцінені fit/maybe, відгуки з відповідями, закриті.
"""
import collections
import json
import sys

s = json.load(sys.stdin)
jobs = list(s["jobs"].values())
show = [j for j in jobs if j.get("verdict") in ("fit", "maybe") or j["status"] in ("applied", "closed")]
show.sort(key=lambda j: j.get("assessed_at") or j.get("first_seen", ""), reverse=True)
out = {
    "counts": dict(collections.Counter(j["status"] for j in jobs)),
    "sources_ok": {k[:-3]: v for k, v in s["meta"].items() if k.endswith("_ok")},
    "errors": {k[:-4]: v for k, v in s["meta"].items() if k.endswith("_err")},
    "items": [{k: j.get(k) for k in ("key", "source", "title", "company", "salary", "place", "url",
                                     "status", "verdict", "note", "lang", "applied_at", "closed_at",
                                     "reply_status", "reply_gist", "reply_at")} for j in show[:100]],
}
print(json.dumps(out, ensure_ascii=False, indent=1))
