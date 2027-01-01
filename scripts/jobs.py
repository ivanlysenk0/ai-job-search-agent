#!/usr/bin/env python3
"""AI-агент пошуку роботи: сканери, дедуплікація, статуси, закриття, відповіді.

Команди:
  jobs.py scan [--only SRC[,SRC]]        скан увімкнених джерел, рядки NEW / CLOSED / REPLY / SESSION_EXPIRED
  jobs.py import <source> <file.json>    імпорт вакансій, зібраних агентом (LinkedIn, пошта), рядки NEW
  jobs.py job <key>                      повний текст вакансії для оцінки
  jobs.py assess <key> <verdict> [note]  verdict: fit | maybe | no; статус new -> notified
  jobs.py apply <key> <msg_file> [salary]  відгук (тільки Djinni і ТІЛЬКИ після «ок» людини)
  jobs.py skip <key>...                  людині не цікаво
  jobs.py mark-applied <key>...          людина відгукнулась сама
  jobs.py ack-closed <key>...            про закриття вже повідомлено
  jobs.py check-closed [--force]         перевірити, чи відкриті notified/applied вакансії
  jobs.py replies                        перевірити відповіді на відгуки (Djinni inbox, IMAP)
  jobs.py reply <key> <status> [суть]    записати відповідь вручну; status: waiting | rejected | replied | closed
  jobs.py list [--json] [--status S]     вміст сховища (--json для дашборду)

Джерела для --only: djinni, dou, telegram, aggregators, companies або ключ окремої компанії з розділу companies.
Статуси: new -> notified -> applied | skipped; filtered, duplicate, closed.
Ключ: "<source>:<id>", наприклад djinni:863226, dou:383371, anthropic:4012345, linkedin:3876543210.

Формат файлу для import: JSON-масив [{"id", "url", "title", "company", "place", "text"?}].
"""
import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import urllib.error
import xml.etree.ElementTree as ET

DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, DIR)
import adapters  # noqa: E402
import aggregators  # noqa: E402
import djinni  # noqa: E402
import replies  # noqa: E402
from common import Store, curl, load_config, norm, now, resolve, text  # noqa: E402

VERDICTS = ("fit", "maybe", "no")
BASE_SOURCES = ("djinni", "dou", "telegram", "aggregators", "companies")


def _rx(v):
    return re.compile(v, re.I) if v else None


class Ctx:
    """Фільтри з config.yaml. Порожній регулярний вираз = фільтр вимкнено."""

    def __init__(self, cfg):
        self.cfg = cfg
        f = cfg.get("filters") or {}
        self.role = _rx(f.get("role_regex"))
        self.role2 = _rx(f.get("ai_role_regex"))
        self.skip = _rx(f.get("skip_regex"))
        self.off = _rx(f.get("off_topic_regex"))
        self.place = _rx(f.get("place_regex"))
        self.global_loc = _rx(f.get("global_location_regex"))
        self.src = cfg.get("sources") or {}
        self.companies = {adapters.company_key(co): co for co in (cfg.get("companies") or [])}

    def on(self, name):
        return bool((self.src.get(name) or {}).get("enabled"))

    def opt(self, name, key, default=None):
        return (self.src.get(name) or {}).get(key, default)

    def title_ok(self, t):
        """Роль збігається (або фільтр ролі не заданий), рівень і тематика не в чорному списку."""
        role = (self.role is None and self.role2 is None) or any(r and r.search(t) for r in (self.role, self.role2))
        return bool(role) and not (self.skip and self.skip.search(t)) and not (self.off and self.off.search(t))

    def place_ok(self, locs, remote=False):
        if self.place is None:
            return True
        return any(self.place.search(x or "") for x in locs) or \
            bool(remote and self.global_loc and any(self.global_loc.search(x or "") for x in locs))

    @staticmethod
    def from_card(j):
        parts = [p.strip() for p in (j.get("card") or "").split("|")]
        return {"title": parts[0] if parts else "", "salary": parts[1] if len(parts) > 1 else "",
                "company": parts[2] if len(parts) > 2 else "",
                "place": " / ".join(p for p in parts[3:] if p and p not in ("🔥", "Швидко відповідає"))}


def base_rec(key, source, url, title, company="", salary="", place="", **kw):
    return {"key": key, "source": source, "url": url, "title": title, "company": company,
            "salary": salary, "place": place, "first_seen": now(), "status": "new", **kw}


def mark_duplicate(s, rec, skip=()):
    """Дубль = та сама пара «назва + компанія» вже є в сховищі з іншим ключем. skip: статуси, які не рахуються оригіналом."""
    if not rec.get("title"):
        return False
    for o in s["jobs"].values():
        if o["key"] != rec["key"] and o.get("status") not in skip and norm(o.get("company")) == norm(rec.get("company")) \
                and norm(o.get("title")) == norm(rec.get("title")):
            rec.update(status="duplicate", dup_of=o["key"])
            return True
    return False


# ---------- базові джерела ----------

def scan_djinni(c, s, events):
    """Стрічка Djinni «Для мене» + повнотекстові запити з config (sources.djinni.queries)."""
    jobs = djinni.listing(c.cfg)
    if jobs is None:
        events.append("SESSION_EXPIRED djinni: оновіть cookies (див. README)")
        return
    found = {j["id"]: (j, "for-me") for j in jobs}
    for q in c.opt("djinni", "queries", []) or []:
        for j in djinni.search(c.cfg, q) or []:
            found.setdefault(j["id"], (j, "search"))
    for jid, (j, via) in found.items():
        key = f"djinni:{jid}"
        if key in s["jobs"]:
            continue
        rec = base_rec(key, "djinni", j["url"], via=via, **c.from_card(j))
        if via == "search" and not c.title_ok(rec["title"]):
            rec.update(status="filtered", note="назва: роль або рівень не збігаються з фільтрами")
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
    """RSS DOU за категорією. DOU за Cloudflare: з IP дата-центрів часто 403, тоді proxy.mode=ssh."""
    cat = c.opt("dou", "category") or ""
    url = "https://jobs.dou.ua/vacancies/feeds/" + (f"?category={cat}" if cat else "")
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
        t, _, rest = title_full.partition(" в ")  # "Назва в Компанія, $x-y, Місто, віддалено"
        bits = [b.strip() for b in rest.split(",")]
        company = bits[0] if bits else ""
        salary = next((b for b in bits[1:] if "$" in b or "грн" in b), "")
        place = ", ".join(b for b in bits[1:] if b != salary)
        rec = base_rec(key, "dou", link, t.strip(), company, salary, place)
        if not c.place_ok([place]):
            rec.update(status="filtered", note="локація не збігається з фільтрами")
        elif not c.title_ok(t):
            rec.update(status="filtered", note="роль або рівень не збігаються з фільтрами")
        else:
            mark_duplicate(s, rec)
        s["jobs"][key] = rec
    s["meta"]["dou_ok"] = now()


def scan_telegram(c, s, events):
    """Запускає tg_scan.py у Python з telethon (config: sources.telegram.python)."""
    py = resolve(c.cfg, c.opt("telegram", "python")) if c.opt("telegram", "python") else sys.executable
    out = subprocess.run([py, os.path.join(DIR, "tg_scan.py")], capture_output=True, timeout=150, text=True)
    data = json.loads(out.stdout or "null")
    if isinstance(data, dict) and data.get("error"):
        if data["error"] == "SESSION_EXPIRED":
            events.append("SESSION_EXPIRED telegram: запустіть tg_scan.py --login")
            return
        raise RuntimeError("telegram: " + data["error"])
    if not isinstance(data, list):
        raise RuntimeError("telegram: " + (out.stderr or "")[-300:])
    for it in data:
        key = it["key"]
        if key in s["jobs"]:
            continue
        url = it.get("url") or it["link"]
        rec = base_rec(key, "telegram", url, it["title"], it.get("company", ""), place=it.get("place", ""),
                       tg_link=it["link"], channel=it["channel"], tg_text=it.get("text", ""))
        m = re.search(r"djinni\.co/jobs/(\d+)", url) or re.search(r"jobs\.dou\.ua/companies/[^/]+/vacancies/(\d+)", url)
        twin = ((("djinni:" if "djinni" in url else "dou:") + m.group(1)) if m else None)
        if twin and twin in s["jobs"]:
            rec.update(status="duplicate", dup_of=twin)
        else:
            mark_duplicate(s, rec)
        s["jobs"][key] = rec
    s["meta"]["telegram_ok"] = now()


# ---------- агрегатори remote-вакансій ----------

def scan_aggregators(c, s, events, force=False):
    """Himalayas, Jobicy, Remotive, Remote OK, Arbeitnow. Кожне джерело має свій інтервал і свою помилку в meta."""
    conf = c.src.get("aggregators") or {}
    queries = [q for q in conf.get("queries") or [] if q]
    if c.role is None and c.role2 is None:
        raise RuntimeError("заповніть filters.role_regex: без фільтра ролі агрегатори віддадуть вакансії всіх професій")
    left = int(conf.get("max_new_per_scan", 15))  # решта прийде наступними сканами, а не лавиною карток
    for name in conf.get("sites") or list(aggregators.FETCH):
        if name not in aggregators.FETCH:
            s["meta"][f"{name}_err"] = f"{now()} невідомий агрегатор, доступні: {', '.join(aggregators.FETCH)}"
            continue
        hours = max(float(conf.get("every_hours", 3)), aggregators.MIN_HOURS.get(name, 0))
        last = s["meta"].get(f"{name}_ok")
        if not force and last and dt.datetime.fromisoformat(last) > dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours):
            continue
        if name in aggregators.BY_QUERY and not queries:
            s["meta"][f"{name}_err"] = f"{now()} порожній sources.aggregators.queries"
            continue
        try:
            for j in aggregators.FETCH[name](queries[:aggregators.MAX_QUERIES.get(name, 8)], conf.get("countries") or []):
                key = f"{name}:{j['id']}"
                if key in s["jobs"]:
                    continue
                title, locs = (j["title"] or "").strip(), j["locs"]
                place = (", ".join(locs[:6]) + (f" +{len(locs) - 6}" if len(locs) > 6 else "") if locs else "Worldwide") + " (remote)"
                rec = base_rec(key, name, j["url"], title, (j.get("company") or "").strip(), j.get("salary", ""), place, via="aggregator")
                if not c.title_ok(title):
                    rec.update(status="filtered", note="роль або рівень не збігаються з фільтрами")
                elif locs and not j.get("loc_ok") and not c.place_ok(locs, remote=True):
                    rec.update(status="filtered", note="remote, але не для вашої локації")
                elif aggregators.age_days(j.get("posted")) > int(conf.get("max_age_days", 14)):
                    rec.update(status="filtered", note="давня публікація")
                elif not mark_duplicate(s, rec, skip=("filtered", "duplicate")):
                    if left <= 0:
                        continue  # не зберігаємо: наступний скан побачить її знову
                    left -= 1
                    rec["imported_text"] = j.get("text", "")[:8000]
                s["jobs"][key] = rec
            s["meta"][f"{name}_ok"] = now()
            s["meta"].pop(f"{name}_err", None)
        except Exception as e:
            s["meta"][f"{name}_err"] = f"{now()} {type(e).__name__}: {e}"[:200]


# ---------- компанії (опційно) ----------

def scan_company(c, s, events, ck, co):
    typ = co.get("type")
    if typ not in adapters.LIST:
        raise RuntimeError(f"невідомий type '{typ}', доступні: {', '.join(adapters.PLATFORMS)}")
    items = adapters.LIST[typ](co, c)
    shared = adapters.SHARED_SOURCE.get(typ)
    if not shared and len(items) < int(co.get("min_jobs", 1)):
        raise RuntimeError(f"{co['name']}: замало вакансій ({len(items)}), можливо, змінився API")
    baseline = not shared and not s["meta"].get(f"{ck}_ok") and co.get("baseline_first_run", True)
    for j in items:
        source = shared or ck
        key = f"{source}:{j['id']}"
        if key in s["jobs"]:
            continue
        ex = j.get("extra") or {}
        rec = base_rec(key, source, j["url"], j["title"], ex.get("company") or co["name"], ex.get("salary", ""),
                       j.get("place", ""), via=f"company:{ck}", platform=typ, company_key=ck,
                       **({"api_path": ex["api_path"]} if ex.get("api_path") else {}))
        if baseline:
            rec.update(status="filtered", note="базова лінія: вакансія була на сайті до старту моніторингу")
        elif not c.title_ok(j["title"]):
            rec.update(status="filtered", note=f"{co['name']}: роль або рівень не збігаються з фільтрами")
        elif j.get("locs") and any(j["locs"]) and not c.place_ok(j["locs"], j.get("remote")):
            rec.update(status="filtered", note=f"{co['name']}: локація не збігається з фільтрами")
        else:
            mark_duplicate(s, rec)
        s["jobs"][key] = rec
    s["meta"][f"{ck}_ok"] = now()


# ---------- закриття ----------

def is_active(c, rec):
    """True / False, None якщо перевірка не вдалася (мережа тощо) або джерело не перевіряється."""
    src = rec["source"]
    try:
        if src == "djinni":
            h, _ = djinni.get(c.cfg, rec["url"])
            return "job_apply" in h or djinni.already_applied(h)
        if src == "dou":
            code, h = curl(rec["url"], proxy=c.opt("dou", "proxy"))
            if code in (404, 410):
                return False
            return "Відгукнутися" in h if code == 200 else None
        if src in aggregators.FETCH:
            return aggregators.is_active(rec)
        co = c.companies.get(rec.get("company_key") or src)
        if co and co.get("type") in adapters.ACTIVE:
            return adapters.ACTIVE[co["type"]](co, rec, c)
    except urllib.error.HTTPError as e:
        return False if e.code in (404, 410) else None
    except Exception:
        return None
    return None  # telegram, linkedin та інші імпортовані джерела агент перевіряє сам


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
            if rec["miss"] >= 2:  # два промахи поспіль, щоб не було хибних закриттів
                rec["prev_status"] = rec["status"]
                rec.update(status="closed", closed_at=now(), closed_notified=False)
    s["meta"]["closed_check"] = now()


# ---------- команди ----------

def print_new(rows):
    for r in rows:
        if r["status"] == "new":
            print(f"NEW {r['key']} {r['url']} :: {r.get('title', '')} | {r.get('company', '')} | {r.get('salary', '')} | {r.get('place', '')}")


def cmd_scan(c, store, only=None):
    s = store.load()
    events = []
    for name, fn in (("djinni", scan_djinni), ("dou", scan_dou), ("telegram", scan_telegram),
                     ("aggregators", lambda *a: scan_aggregators(*a, force=bool(only)))):
        if (only and name not in only) or (not only and not c.on(name)):
            continue
        try:
            fn(c, s, events)
            s["meta"].pop(f"{name}_err", None)
        except djinni.SessionExpired as e:
            events.append(f"SESSION_EXPIRED {name}: {e}")
        except Exception as e:  # одне зламане джерело не зупиняє інші
            s["meta"][f"{name}_err"] = f"{now()} {type(e).__name__}: {e}"[:200]
    for ck, co in c.companies.items():
        if only and ck not in only and "companies" not in only:
            continue
        if co.get("enabled") is False:
            continue
        try:
            scan_company(c, s, events, ck, co)
            s["meta"].pop(f"{ck}_err", None)
        except djinni.SessionExpired as e:
            events.append(f"SESSION_EXPIRED djinni ({ck}): {e}")
        except Exception as e:
            s["meta"][f"{ck}_err"] = f"{now()} {type(e).__name__}: {e}"[:200]
    try:
        check_closed(c, s)
    except Exception as e:
        s["meta"]["closed_err"] = str(e)[:200]
    if not only:
        replies.run(c.cfg, s, events)
    store.save(s)
    for e in events:
        print(e)
    rows = sorted(s["jobs"].values(), key=lambda r: r["key"])
    print_new(rows)
    for r in rows:
        if r["status"] == "closed" and not r.get("closed_notified"):
            was = "applied" if r.get("prev_status") == "applied" else "not applied"
            print(f"CLOSED {r['key']} {r['url']} :: {r.get('title', '')} | {r.get('company', '')} | {was}")
    errs = {k: v for k, v in s["meta"].items() if k.endswith("_err")}
    if errs:
        print("ERRORS " + json.dumps(errs, ensure_ascii=False), file=sys.stderr)


def cmd_import(c, store, source, path):
    """Імпорт вакансій, які агент зібрав сам (LinkedIn у браузері клієнта, листи-алерти, інше)."""
    if not re.fullmatch(r"[a-z0-9_-]+", source):
        sys.exit("source: лише латиниця в нижньому регістрі, цифри, - і _ (наприклад linkedin)")
    items = json.load(open(path, encoding="utf-8"))
    if not isinstance(items, list):
        sys.exit("файл має містити JSON-масив об'єктів {id, url, title, company, place, text?}")
    s = store.load()
    added = []
    for it in items:
        if not it.get("id") or not it.get("title"):
            continue
        key = f"{source}:{it['id']}"
        if key in s["jobs"]:
            continue
        rec = base_rec(key, source, it.get("url", ""), it["title"].strip(), (it.get("company") or "").strip(),
                       it.get("salary", ""), (it.get("place") or "").strip(), via="import", imported_text=it.get("text", ""))
        if not c.title_ok(rec["title"]):
            rec.update(status="filtered", note="роль або рівень не збігаються з фільтрами")
        else:
            mark_duplicate(s, rec)
        s["jobs"][key] = rec
        added.append(rec)
    s["meta"][f"{source}_ok"] = now()
    store.save(s)
    print_new(added)
    print(f"імпортовано {len(added)} з {len(items)}; нових {sum(r['status'] == 'new' for r in added)}", file=sys.stderr)


def cmd_job(c, store, key):
    rec = store.load()["jobs"][key]
    src = rec["source"]
    head = f"{rec.get('title')} | {rec.get('company')} | {rec.get('salary')} | {rec.get('place')}"
    if src == "djinni":
        url, applied, body = djinni.job_text(c.cfg, rec["url"])
        print(url); print("ALREADY_APPLIED" if applied else "NOT_APPLIED"); print(body)
        return
    print(rec["url"]); print("APPLY_MANUALLY"); print(head)
    co = c.companies.get(rec.get("company_key") or src)
    body = ""
    if src == "dou":
        code, h = curl(rec["url"], proxy=c.opt("dou", "proxy"))
        m = re.search(r'<div class="b-typo vacancy-section">(.*?)</div>\s*</div>', h, re.S)
        body = text(m.group(1) if m else h)
    elif co and co.get("type") in adapters.TEXT:
        body = adapters.TEXT[co["type"]](co, rec, c)
    elif src == "telegram":
        body = f"канал {rec.get('channel')}: {rec.get('tg_link')}\n" + rec.get("tg_text", "")
    else:
        body = rec.get("imported_text", "")
    if src != "dou" and len(body) < 800 and rec.get("url") and "linkedin.com" not in rec["url"]:
        try:  # короткий текст: спроба дочитати сторінку вакансії (крім LinkedIn, його з сервера не відкриваємо)
            code, h = curl(rec["url"])
            t = text(h)
            if code == 200 and len(t) > 800:
                body += "\n\n" + t[:8000]
        except Exception:
            pass
    print(body[:8000] or "NO_TEXT: текст недоступний, агент читає вакансію за посиланням сам")


def cmd_apply(c, store, key, msg_file, salary=None):
    s = store.load()
    r = s["jobs"][key]
    if r["source"] != "djinni":
        print(f"NOT_SUPPORTED: на {r['source']} відгук робить людина за посиланням: {r['url']}")
        return
    cv = r.get("cv_pdf") if r.get("cv_pdf") and os.path.exists(r["cv_pdf"]) else None  # адаптоване резюме, якщо є
    res = djinni.apply(c.cfg, r["url"], open(msg_file, encoding="utf-8").read().strip(), salary, cv_pdf=cv)
    if res["already"]:
        print("ALREADY_APPLIED")
    else:
        print(f"HTTP {res['code']}; CV: {res['cv'] or 'none'}; salary_sent={salary or 'profile'}; verified_applied={res['verified']}")
    if res["verified"]:
        s = store.load()
        s["jobs"][key].update(status="applied", applied_at=now(), applied_by="agent", reply_status="waiting")
        store.save(s)


def main():
    p = argparse.ArgumentParser(description="AI-агент пошуку роботи: сканери і сховище вакансій",
                                epilog=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("cmd", choices=["scan", "import", "job", "assess", "apply", "skip", "mark-applied", "ack-closed",
                                   "check-closed", "replies", "reply", "list"], help="команда")
    p.add_argument("args", nargs="*", help="аргументи команди")
    p.add_argument("--only", help="джерела для scan через кому: " + ",".join(BASE_SOURCES) + " або ключі компаній")
    p.add_argument("--json", action="store_true", help="для list: усе сховище у JSON")
    p.add_argument("--status", help="для list: тільки записи з цим статусом")
    p.add_argument("--force", action="store_true", help="для check-closed: не чекати інтервалу")
    a = p.parse_args()
    cfg = load_config()
    c, store = Ctx(cfg), Store(cfg)
    if a.cmd == "scan":
        cmd_scan(c, store, set(a.only.split(",")) if a.only else None)
    elif a.cmd == "import":
        if len(a.args) != 2:
            sys.exit("використання: jobs.py import <source> <file.json>")
        cmd_import(c, store, a.args[0], a.args[1])
    elif a.cmd == "job":
        cmd_job(c, store, a.args[0])
    elif a.cmd == "assess":
        key, verdict = a.args[0], a.args[1]
        if verdict not in VERDICTS:
            sys.exit(f"verdict має бути одним із {VERDICTS}")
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
                s["jobs"][k].update(status="applied", applied_at=now(), applied_by="human-manual", reply_status="waiting")
            else:
                s["jobs"][k]["closed_notified"] = True
        store.save(s)
        print(a.cmd, a.args)
    elif a.cmd == "check-closed":
        s = store.load()
        check_closed(c, s, force=a.force)
        store.save(s)
        print("checked")
    elif a.cmd == "replies":
        s = store.load()
        ev = []
        replies.run(cfg, s, ev, force=True)
        store.save(s)
        for e in ev:
            print(e)
        errs = {k: v for k, v in s["meta"].items() if k.startswith("replies_") and k.endswith("_err")}
        if errs:
            print("ERRORS " + json.dumps(errs, ensure_ascii=False), file=sys.stderr)
    elif a.cmd == "reply":
        if len(a.args) < 2 or a.args[1] not in replies.STATUSES:
            sys.exit(f"використання: jobs.py reply <key> <{'|'.join(replies.STATUSES)}> [суть]")
        s = store.load()
        ev = []
        r = s["jobs"][a.args[0]]
        if r["status"] not in ("applied", "closed"):
            r.update(status="applied", applied_at=r.get("applied_at") or now(), applied_by=r.get("applied_by") or "human-manual")
        replies.set_reply(r, a.args[1], "manual", " ".join(a.args[2:]), ev)
        store.save(s)
        print("\n".join(ev) or f"reply {a.args[0]} {a.args[1]}")
    elif a.cmd == "list":
        s = store.load()
        if a.status:
            s["jobs"] = {k: v for k, v in s["jobs"].items() if v["status"] == a.status}
        if a.json:
            print(json.dumps(s, ensure_ascii=False))
            return
        for r in sorted(s["jobs"].values(), key=lambda r: r.get("first_seen", "")):
            print(f"{r['status']:10} {r['key']:28} {r.get('verdict', '-'):6} {r.get('reply_status', '-'):8} "
                  f"{r.get('title', '')} | {r.get('company', '')}")


if __name__ == "__main__":
    main()
