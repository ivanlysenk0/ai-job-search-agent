#!/usr/bin/env python3
"""AI job search agent: scanners, dedup, statuses, close tracking.

Commands:
  jobs.py scan [--only SRC[,SRC]]       scan enabled sources, print NEW/CLOSED/SESSION_EXPIRED lines
  jobs.py job <key>                     full vacancy text for the agent to assess
  jobs.py assess <key> <verdict> [note] verdict: fit | maybe | no; status new -> notified
  jobs.py apply <key> <msg_file> [salary]  apply (Djinni only, ONLY after the human said "ok")
  jobs.py skip <key>...                 human is not interested
  jobs.py mark-applied <key>...         human applied manually
  jobs.py ack-closed <key>...           closure was reported
  jobs.py check-closed [--force]        check if notified/applied vacancies are still open
  jobs.py list [--json] [--status S]    storage dump (use --json for a dashboard)

Statuses: new -> notified -> applied | skipped; filtered, duplicate, closed.
Key: "<source>:<id>", e.g. djinni:863226, dou:383371, openai:<uuid>.
"""
import argparse
import html as H
import json
import os
import re
import subprocess
import sys
import urllib.error
import xml.etree.ElementTree as ET

DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, DIR)
import djinni  # noqa: E402
from common import Store, curl, get_json, load_config, norm, now, resolve, text  # noqa: E402

import datetime as dt  # noqa: E402

VERDICTS = ("fit", "maybe", "no")


class Ctx:
    def __init__(self, cfg):
        self.cfg = cfg
        f = cfg.get("filters") or {}
        rx = lambda k, d: re.compile(f.get(k) or d, re.I)  # noqa: E731
        self.role = rx("role_regex", r"\bqa\b|quality|test")
        self.ai_role = rx("ai_role_regex", r"\bai\b|llm|agent|prompt")
        self.skip = rx("skip_regex", r"\b(senior|lead|head|principal|director)\b")
        self.place_ok = rx("place_regex", r"remote|віддалено")
        self.global_loc = rx("global_location_regex", r"europe|emea|remote")
        self.off = rx("off_topic_regex", r"hardware|marketing|sales")
        self.src = cfg.get("sources") or {}

    def on(self, name):
        return bool((self.src.get(name) or {}).get("enabled"))

    def opt(self, name, key, default=None):
        return (self.src.get(name) or {}).get(key, default)


def base_rec(key, source, url, title, company="", salary="", place="", **kw):
    return {"key": key, "source": source, "url": url, "title": title, "company": company,
            "salary": salary, "place": place, "first_seen": now(), "status": "new", **kw}


def from_card(j):
    parts = [p.strip() for p in (j.get("card") or "").split("|")]
    return {"title": parts[0] if parts else "", "salary": parts[1] if len(parts) > 1 else "",
            "company": parts[2] if len(parts) > 2 else "",
            "place": " / ".join(p for p in parts[3:] if p and p not in ("🔥", "Швидко відповідає"))}


# ---------- sources ----------

def scan_djinni(c, s, events):
    """Djinni "For me" feed (personal recommendations) + optional full-text queries."""
    jobs = djinni.listing(c.cfg)
    if jobs is None:
        events.append("SESSION_EXPIRED djinni: re-export cookies (see README)")
        return
    found = {j["id"]: (j, "for-me") for j in jobs}
    for q in c.opt("djinni", "queries", []) or []:
        for j in djinni.search(c.cfg, q) or []:
            found.setdefault(j["id"], (j, "search"))
    for jid, (j, via) in found.items():
        key = f"djinni:{jid}"
        if key in s["jobs"]:
            continue
        rec = base_rec(key, "djinni", j["url"], via=via, **from_card(j))
        t = rec["title"]
        if via == "search" and (not (c.role.search(t) or c.ai_role.search(t)) or c.skip.search(t)):
            rec.update(status="filtered", note="title: role or level does not match filters")
        else:
            try:
                h, _ = djinni.get(c.cfg, j["url"])
                if djinni.already_applied(h):
                    rec.update(status="applied", applied_by="human-manual")
            except Exception:
                pass
        s["jobs"][key] = rec
    s["meta"]["djinni_ok"] = now()


def scan_dou(c, s, events):
    """DOU RSS by category. DOU is behind Cloudflare: datacenter IPs are often blocked, use proxy.mode=ssh."""
    url = "https://jobs.dou.ua/vacancies/feeds/?category=" + c.opt("dou", "category", "QA")
    code, body = curl(url, proxy=c.opt("dou", "proxy"))
    if code != 200 or "<rss" not in body:
        raise RuntimeError(f"dou feed http {code}")
    for it in ET.fromstring(body).iter("item"):
        title_full = it.findtext("title") or ""
        link = (it.findtext("link") or "").split("?")[0]
        m = re.search(r"/vacancies/(\d+)/", link)
        if not m or f"dou:{m.group(1)}" in s["jobs"]:
            continue
        key = f"dou:{m.group(1)}"
        t, _, rest = title_full.partition(" в ")  # "Title в Company, $x-y, City, віддалено"
        bits = [b.strip() for b in rest.split(",")]
        company = bits[0] if bits else ""
        salary = next((b for b in bits[1:] if "$" in b or "грн" in b), "")
        place = ", ".join(b for b in bits[1:] if b != salary)
        rec = base_rec(key, "dou", link, t.strip(), company, salary, place)
        if not c.place_ok.search(place):
            rec.update(status="filtered", note="location does not match filters")
        elif c.skip.search(t) or c.off.search(t):
            rec.update(status="filtered", note="level or role does not match filters")
        mark_duplicate(s, rec)
        s["jobs"][key] = rec
    s["meta"]["dou_ok"] = now()


def mark_duplicate(s, rec):
    for o in s["jobs"].values():
        if o["source"] != rec["source"] and norm(o.get("company")) == norm(rec.get("company")) \
                and norm(o.get("title")) == norm(rec.get("title")) and rec.get("title"):
            rec.update(status="duplicate", dup_of=o["key"])
            return True
    return False


def ats_filter(c, rec, title, locs, remote, name):
    """Big-company boards: QA or AI role, plus location/remote match. Hardware/off-topic out."""
    role = (c.role.search(title) or c.ai_role.search(title)) and not c.off.search(title) and not c.skip.search(title)
    loc_ok = any(c.place_ok.search(l) for l in locs) or (remote and any(c.global_loc.search(l) for l in locs))
    if not (role and loc_ok):
        rec.update(status="filtered", note=f"{name}: role or location does not match filters")


OPENAI_API = "https://api.ashbyhq.com/posting-api/job-board/openai"
ANTHROPIC_API = "https://boards-api.greenhouse.io/v1/boards/anthropic/jobs"


def scan_openai(c, s, events):
    J = get_json(OPENAI_API).get("jobs", [])
    if len(J) < 20:
        raise RuntimeError(f"openai: too few jobs ({len(J)})")
    baseline = not s["meta"].get("openai_ok") and c.opt("openai", "baseline_first_run", True)
    for j in J:
        key = "openai:" + j["jobUrl"].rstrip("/").split("/")[-1]
        if key in s["jobs"]:
            continue
        locs = [j.get("location") or ""] + [a.get("location") or "" for a in (j.get("secondaryLocations") or [])]
        remote = j.get("workplaceType") == "Remote" or any("Remote" in l for l in locs)
        rec = base_rec(key, "openai", j["jobUrl"], j["title"], "OpenAI",
                       place=", ".join(dict.fromkeys(l for l in locs if l)) + (" (remote)" if remote else ""))
        if baseline:
            rec.update(status="filtered", note="baseline: was online before monitoring started")
        else:
            ats_filter(c, rec, j["title"], locs, remote, "OpenAI")
        s["jobs"][key] = rec
    s["meta"]["openai_ok"] = now()


def scan_anthropic(c, s, events):
    J = get_json(ANTHROPIC_API).get("jobs", [])
    if len(J) < 20:
        raise RuntimeError(f"anthropic: too few jobs ({len(J)})")
    baseline = not s["meta"].get("anthropic_ok") and c.opt("anthropic", "baseline_first_run", True)
    for j in J:
        key = f"anthropic:{j['id']}"
        if key in s["jobs"]:
            continue
        loc = (j.get("location") or {}).get("name", "")
        rec = base_rec(key, "anthropic", j["absolute_url"], j["title"], "Anthropic", place=loc)
        if baseline:
            rec.update(status="filtered", note="baseline: was online before monitoring started")
        else:
            ats_filter(c, rec, j["title"], [loc], "remote" in loc.lower(), "Anthropic")
        s["jobs"][key] = rec
    s["meta"]["anthropic_ok"] = now()


# NVIDIA Workday: Python urllib gets 429 (TLS fingerprint), system curl passes
NV_BASE = "https://nvidia.wd5.myworkdayjobs.com"
NV_API = NV_BASE + "/wday/cxs/nvidia/NVIDIAExternalCareerSite"


def nv_curl(path, body=None):
    hdr = {"Accept": "application/json"}
    if body is not None:
        hdr["Content-Type"] = "application/json"
    code, out = curl(NV_API + path, ua="curl/8.5.0", method="POST" if body is not None else "GET",
                     body=json.dumps(body) if body is not None else None, headers=hdr)
    if code != 200:
        raise urllib.error.HTTPError(NV_API + path, code, "nvidia", {}, None)
    return json.loads(out)


def scan_nvidia(c, s, events):
    facets = c.opt("nvidia", "facets") or {}
    search_text = c.opt("nvidia", "search_text", "")
    post = lambda off: nv_curl("/jobs", {"appliedFacets": facets, "limit": 20, "offset": off, "searchText": search_text})  # noqa: E731
    d = post(0)
    posts, off = d.get("jobPostings", []), 20
    while off < (d.get("total") or 0) and off < 200:
        posts += post(off).get("jobPostings", [])
        off += 20
    for j in posts:
        m = re.search(r"_(JR\d+(?:-\d+)?)$", j["externalPath"])
        key = "nvidia:" + (m.group(1) if m else j["externalPath"].rsplit("/", 1)[-1])
        if key in s["jobs"]:
            continue
        rec = base_rec(key, "nvidia", NV_BASE + "/NVIDIAExternalCareerSite" + j["externalPath"], j["title"], "NVIDIA",
                       place=j.get("locationsText") or "", api_path=j["externalPath"])
        if c.off.search(j["title"]) or not (c.role.search(j["title"]) or c.ai_role.search(j["title"])):
            rec.update(status="filtered", note="NVIDIA: role does not match filters")
        s["jobs"][key] = rec
    s["meta"]["nvidia_ok"] = now()


MONO_BASE = "https://talents.fintech-it.group"  # monobank and partner products, open JSON API


def scan_mono(c, s, events):
    J = get_json(MONO_BASE + "/api/vacancies")
    if not isinstance(J, list):
        raise RuntimeError("mono: unexpected response")
    for v in J:
        key = f"mono:{v['id']}"
        if key in s["jobs"]:
            continue
        title = v.get("title") or v.get("title_en") or ""
        company = "mono"
        m = re.match(r"(.*?)\s*\|\s*(.+)$", title)
        if m:
            title, company = m.group(1).strip(), m.group(2).strip()
        fmt = ", ".join(v.get("work_format") or [])
        locs = ", ".join(str(x.get("name") if isinstance(x, dict) else x) for x in (v.get("work_locations") or []) if x)
        rec = base_rec(key, "mono", f"{MONO_BASE}/jobs/{v['id']}", title, company, place=", ".join(x for x in (fmt, locs) if x))
        if not (c.role.search(title) or c.ai_role.search(title)) or c.skip.search(title):
            rec.update(status="filtered", note="mono: role or level does not match filters")
        s["jobs"][key] = rec
    s["meta"]["mono_ok"] = now()


def scan_telegram(c, s, events):
    """Runs tg_scan.py in a Python that has telethon (config: sources.telegram.python)."""
    py = resolve(c.cfg, c.opt("telegram", "python") or sys.executable)
    out = subprocess.run([py, os.path.join(DIR, "tg_scan.py")], capture_output=True, timeout=150, text=True)
    data = json.loads(out.stdout or "null")
    if isinstance(data, dict) and data.get("error"):
        if data["error"] == "SESSION_EXPIRED":
            events.append("SESSION_EXPIRED telegram: run tg_scan.py --login")
            return
        raise RuntimeError("telegram: " + data["error"])
    if not isinstance(data, list):
        raise RuntimeError("telegram: " + (out.stderr or "")[-300:])
    seen = {(norm(v.get("title")), norm(v.get("company"))) for v in s["jobs"].values()}
    for it in data:
        key = it["key"]
        if key in s["jobs"]:
            continue
        url = it.get("url") or it["link"]
        rec = base_rec(key, "telegram", url, it["title"], it.get("company", ""), place=it.get("place", ""),
                       tg_link=it["link"], channel=it["channel"], tg_text=it.get("text", ""))
        m = re.search(r"djinni\.co/jobs/(\d+)", url) or re.search(r"jobs\.dou\.ua/companies/[^/]+/vacancies/(\d+)", url)
        twin = (("djinni:" if "djinni" in url else "dou:") + m.group(1)) if m else None
        if twin and twin not in s["jobs"]:
            twin = None
        if not twin and (norm(it["title"]), norm(it.get("company"))) in seen:
            twin = "same title+company"
        if twin:
            rec.update(status="duplicate", note=f"duplicate of {twin}")
        else:
            seen.add((norm(it["title"]), norm(it.get("company"))))
        s["jobs"][key] = rec
    s["meta"]["telegram_ok"] = now()


def scan_companies(c, s, events):
    """Target companies: their DOU company page + Djinni search by company name."""
    for co in c.cfg.get("companies") or []:
        name, slug = co["name"], co.get("dou_slug")
        if slug:
            code, h = curl(f"https://jobs.dou.ua/companies/{slug}/vacancies/", proxy=c.opt("dou", "proxy"))
            if code != 200:
                raise RuntimeError(f"{name}: DOU HTTP {code}")
            for url, vid, title in re.findall(r'href="(https://jobs\.dou\.ua/companies/[^/]+/vacancies/(\d+)/)[^"]*"[^>]*>([^<]{3,160})<', h):
                key = f"dou:{vid}"
                if key in s["jobs"]:
                    continue
                title = H.unescape(title).strip()
                rec = base_rec(key, "dou", url, title, name, via=f"company:{slug}")
                if not (c.role.search(title) or c.ai_role.search(title)) or c.skip.search(title):
                    rec.update(status="filtered", note=f"{name}: role or level does not match filters")
                s["jobs"][key] = rec
        if co.get("djinni_search", True) and c.on("djinni"):
            for j in djinni.search(c.cfg, name) or []:
                key = f"djinni:{j['id']}"
                if key in s["jobs"]:
                    continue
                f = from_card(j)
                if name.lower() not in f["company"].lower():
                    continue  # mentioned in text, not the company's own vacancy
                rec = base_rec(key, "djinni", j["url"], via=f"company:{name}", **f)
                if not (c.role.search(f["title"]) or c.ai_role.search(f["title"])) or c.skip.search(f["title"]):
                    rec.update(status="filtered", note=f"{name}: role or level does not match filters")
                s["jobs"][key] = rec
    s["meta"]["companies_ok"] = now()


SOURCES = {"djinni": scan_djinni, "dou": scan_dou, "openai": scan_openai, "anthropic": scan_anthropic,
           "nvidia": scan_nvidia, "mono": scan_mono, "telegram": scan_telegram, "companies": scan_companies}


# ---------- closure ----------

def is_active(c, rec):
    """True / False, None if the check failed (network etc.)."""
    src, jid = rec["source"], rec["key"].split(":", 1)[1]
    try:
        if src == "djinni":
            h, _ = djinni.get(c.cfg, rec["url"])
            return "job_apply" in h or djinni.already_applied(h)
        if src == "mono":
            get_json(MONO_BASE + "/api/vacancies/" + jid)
            return True
        if src == "anthropic":
            get_json(ANTHROPIC_API + "/" + jid)
            return True
        if src == "nvidia":
            nv_curl(rec["api_path"])
            return True
        if src == "openai":
            return any(x["jobUrl"].rstrip("/").endswith(jid) for x in get_json(OPENAI_API)["jobs"])
        if src == "dou":
            code, h = curl(rec["url"], proxy=c.opt("dou", "proxy"))
            if code in (404, 410):
                return False
            return "Відгукнутися" in h if code == 200 else None
    except urllib.error.HTTPError as e:
        return False if e.code in (404, 410) else None
    except Exception:
        return None
    return None


def check_closed(c, s, force=False):
    hours = c.cfg.get("close_check_hours", 12)
    last = s["meta"].get("closed_check")
    if not force and last and dt.datetime.fromisoformat(last) > dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours):
        return
    for rec in s["jobs"].values():
        if rec["status"] not in ("notified", "applied"):
            continue
        a = is_active(c, rec)
        if a is None:
            continue
        if a:
            rec.pop("miss", None)
        else:
            rec["miss"] = rec.get("miss", 0) + 1
            if rec["miss"] >= 2:  # two misses in a row, to avoid false closures
                rec["prev_status"] = rec["status"]
                rec.update(status="closed", closed_at=now(), closed_notified=False)
    s["meta"]["closed_check"] = now()


# ---------- commands ----------

def cmd_scan(c, store, only=None):
    s = store.load()
    events = []
    for name, fn in SOURCES.items():
        if only and name not in only:
            continue
        if not only and not (c.on(name) or (name == "companies" and c.cfg.get("companies"))):
            continue
        try:
            fn(c, s, events)
            s["meta"].pop(f"{name}_err", None)
        except djinni.SessionExpired as e:
            events.append(f"SESSION_EXPIRED {name}: {e}")
        except Exception as e:  # a failing source must not wake the agent
            s["meta"][f"{name}_err"] = f"{now()} {type(e).__name__}: {e}"[:200]
    try:
        check_closed(c, s)
    except Exception as e:
        s["meta"]["closed_err"] = str(e)[:200]
    store.save(s)
    for e in events:
        print(e)
    rows = sorted(s["jobs"].values(), key=lambda r: r["key"])
    for r in rows:
        if r["status"] == "new":
            print(f"NEW {r['key']} {r['url']} :: {r.get('title','')} | {r.get('company','')} | {r.get('salary','')} | {r.get('place','')}")
    for r in rows:
        if r["status"] == "closed" and not r.get("closed_notified"):
            was = "applied" if r.get("prev_status") == "applied" else "not applied"
            print(f"CLOSED {r['key']} {r['url']} :: {r.get('title','')} | {r.get('company','')} | {was}")
    errs = {k: v for k, v in s["meta"].items() if k.endswith("_err")}
    if errs:
        print("ERRORS " + json.dumps(errs, ensure_ascii=False), file=sys.stderr)


def cmd_job(c, store, key):
    rec = store.load()["jobs"][key]
    src, jid = rec["source"], key.split(":", 1)[1]
    head = f"{rec.get('title')} | {rec.get('company')} | {rec.get('salary')} | {rec.get('place')}"
    if src == "djinni":
        url, applied, body = djinni.job_text(c.cfg, rec["url"])
        print(url); print("ALREADY_APPLIED" if applied else "NOT_APPLIED"); print(body)
        return
    print(rec["url"]); print("APPLY_MANUALLY"); print(head)
    if src == "telegram":
        body = f"channel {rec.get('channel')}: {rec.get('tg_link')}\n" + rec.get("tg_text", "")
        try:
            code, h = curl(rec["url"])
            t = text(h)
            if code == 200 and len(t) > 800:
                body += "\n\n" + t[:8000]
        except Exception:
            pass
    elif src == "mono":
        body = text(get_json(MONO_BASE + "/api/vacancies/" + jid).get("description", ""))
    elif src == "anthropic":
        body = text(H.unescape(get_json(ANTHROPIC_API + "/" + jid).get("content", "")))
    elif src == "nvidia":
        j = nv_curl(rec["api_path"])["jobPostingInfo"]
        body = text(j.get("jobDescription", "")) + "\nLocations: " + ", ".join([j.get("location", "")] + (j.get("additionalLocations") or []))
    elif src == "openai":
        j = next((x for x in get_json(OPENAI_API)["jobs"] if x["jobUrl"].rstrip("/").endswith(jid)), None)
        body = re.sub(r"\s+", " ", j.get("descriptionPlain", "")) if j else "CLOSED: no longer listed"
    else:  # dou
        code, h = curl(rec["url"], proxy=c.opt("dou", "proxy"))
        m = re.search(r'<div class="b-typo vacancy-section">(.*?)</div>\s*</div>', h, re.S)
        body = text(m.group(1) if m else h)
    print(body[:8000])


def cmd_apply(c, store, key, msg_file, salary=None):
    s = store.load()
    r = s["jobs"][key]
    if r["source"] != "djinni":
        print(f"NOT_SUPPORTED: apply on {r['source']} manually: {r['url']}")
        return
    res = djinni.apply(c.cfg, r["url"], open(msg_file, encoding="utf-8").read().strip(), salary)
    if res["already"]:
        print("ALREADY_APPLIED")
    else:
        print(f"HTTP {res['code']}; CV: {res['cv'] or 'none'}; salary_sent={salary or 'profile'}; verified_applied={res['verified']}")
    if res["verified"]:
        s = store.load()
        s["jobs"][key].update(status="applied", applied_at=now(), applied_by="agent")
        store.save(s)


def main():
    p = argparse.ArgumentParser(description="AI job search agent: scanners and storage",
                                epilog=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("cmd", choices=["scan", "job", "assess", "apply", "skip", "mark-applied", "ack-closed", "check-closed", "list"])
    p.add_argument("args", nargs="*")
    p.add_argument("--only", help="comma-separated sources for scan: " + ",".join(SOURCES))
    p.add_argument("--json", action="store_true")
    p.add_argument("--status")
    p.add_argument("--force", action="store_true")
    a = p.parse_args()
    cfg = load_config()
    c, store = Ctx(cfg), Store(cfg)
    if a.cmd == "scan":
        cmd_scan(c, store, set(a.only.split(",")) if a.only else None)
    elif a.cmd == "job":
        cmd_job(c, store, a.args[0])
    elif a.cmd == "assess":
        key, verdict = a.args[0], a.args[1]
        if verdict not in VERDICTS:
            sys.exit(f"verdict must be one of {VERDICTS}")
        s = store.load()
        r = s["jobs"][key]
        r.update(verdict=verdict, note=" ".join(a.args[2:]), assessed_at=now())
        if r["status"] == "new":
            r["status"] = "notified"
        store.save(s)
        print("assessed", key, verdict)
    elif a.cmd == "apply":
        cmd_apply(c, store, a.args[0], a.args[1], a.args[2] if len(a.args) > 2 else None)
    elif a.cmd in ("skip", "mark-applied", "ack-closed"):
        s = store.load()
        for k in a.args:
            if a.cmd == "skip":
                s["jobs"][k].update(status="skipped", skipped_at=now())
            elif a.cmd == "mark-applied":
                s["jobs"][k].update(status="applied", applied_at=now(), applied_by="human-manual")
            else:
                s["jobs"][k]["closed_notified"] = True
        store.save(s)
        print(a.cmd, a.args)
    elif a.cmd == "check-closed":
        s = store.load()
        check_closed(c, s, force=a.force)
        store.save(s)
        print("checked")
    elif a.cmd == "list":
        s = store.load()
        if a.status:
            s["jobs"] = {k: v for k, v in s["jobs"].items() if v["status"] == a.status}
        if a.json:
            print(json.dumps(s, ensure_ascii=False))
            return
        for r in sorted(s["jobs"].values(), key=lambda r: r.get("first_seen", "")):
            print(f"{r['status']:10} {r['key']:24} {r.get('verdict','-'):6} {r.get('title','')} | {r.get('company','')}")


if __name__ == "__main__":
    main()
