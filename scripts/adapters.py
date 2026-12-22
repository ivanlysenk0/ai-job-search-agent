"""Адаптери кар'єрних платформ для розділу `companies` у config.yaml.

Кожна компанія описується типом платформи, а не окремим сканером:
  greenhouse     board: <board>               https://boards-api.greenhouse.io/v1/boards/<board>/jobs
  ashby          org: <org>                   https://api.ashbyhq.com/posting-api/job-board/<org>
  lever          org: <org>                   https://api.lever.co/v0/postings/<org>?mode=json
  workday        host, tenant, site, facets   https://<host>/wday/cxs/<tenant>/<site>/jobs (POST)
  dou            slug: <slug>                 https://jobs.dou.ua/companies/<slug>/vacancies/
  djinni_search  (тільки name)                повнотекстовий пошук Djinni за назвою компанії

Функція list_jobs(co, ctx) повертає список словників:
  {"id", "url", "title", "place", "locs": [...], "remote": bool, "extra": {...}}
job_text(co, rec, ctx) повертає повний текст вакансії, is_active(co, rec, ctx) - True/False/None.
"""
import html as H
import json
import re
import urllib.error

import djinni
from common import curl, get_json, text

PLATFORMS = ("greenhouse", "ashby", "lever", "workday", "dou", "djinni_search")


def company_key(co):
    """Префікс ключа вакансії: явний `key` або назва компанії в нижньому регістрі."""
    return co.get("key") or re.sub(r"[^a-z0-9]+", "-", co["name"].lower()).strip("-")


# ---------- greenhouse ----------

def _gh(co):
    return f"https://boards-api.greenhouse.io/v1/boards/{co['board']}/jobs"


def greenhouse_list(co, ctx):
    out = []
    for j in get_json(_gh(co)).get("jobs", []):
        loc = (j.get("location") or {}).get("name", "")
        out.append({"id": str(j["id"]), "url": j["absolute_url"], "title": j["title"], "place": loc,
                    "locs": [loc], "remote": "remote" in loc.lower(), "extra": {}})
    return out


def greenhouse_text(co, rec, ctx):
    return text(H.unescape(get_json(_gh(co) + "/" + rec["key"].split(":", 1)[1]).get("content", "")))


def greenhouse_active(co, rec, ctx):
    get_json(_gh(co) + "/" + rec["key"].split(":", 1)[1])
    return True


# ---------- ashby ----------

def _ashby(co):
    return get_json(f"https://api.ashbyhq.com/posting-api/job-board/{co['org']}").get("jobs", [])


def ashby_list(co, ctx):
    out = []
    for j in _ashby(co):
        locs = [j.get("location") or ""] + [a.get("location") or "" for a in (j.get("secondaryLocations") or [])]
        remote = j.get("workplaceType") == "Remote" or bool(j.get("isRemote")) or any("Remote" in x for x in locs)
        place = ", ".join(dict.fromkeys(x for x in locs if x)) + (" (remote)" if remote else "")
        out.append({"id": j["jobUrl"].rstrip("/").split("/")[-1], "url": j["jobUrl"], "title": j["title"],
                    "place": place, "locs": locs, "remote": remote, "extra": {}})
    return out


def _ashby_find(co, rec):
    jid = rec["key"].split(":", 1)[1]
    return next((x for x in _ashby(co) if x["jobUrl"].rstrip("/").endswith(jid)), None)


def ashby_text(co, rec, ctx):
    j = _ashby_find(co, rec)
    return re.sub(r"\s+", " ", j.get("descriptionPlain", "")) if j else "CLOSED: вакансії більше немає у списку"


def ashby_active(co, rec, ctx):
    return _ashby_find(co, rec) is not None


# ---------- lever ----------

def _lever(co, jid=""):
    return f"https://api.lever.co/v0/postings/{co['org']}" + (f"/{jid}" if jid else "") + "?mode=json"


def lever_list(co, ctx):
    J = get_json(_lever(co))
    if not isinstance(J, list):
        raise RuntimeError(f"lever {co['org']}: неочікувана відповідь")
    out = []
    for j in J:
        cat = j.get("categories") or {}
        locs = [cat.get("location") or ""] + list(cat.get("allLocations") or [])
        remote = (j.get("workplaceType") or "").lower() == "remote" or any("remote" in x.lower() for x in locs)
        place = ", ".join(dict.fromkeys(x for x in locs if x)) + (" (remote)" if remote else "")
        out.append({"id": j["id"], "url": j.get("hostedUrl") or "", "title": j.get("text") or "",
                    "place": place, "locs": locs, "remote": remote, "extra": {}})
    return out


def lever_text(co, rec, ctx):
    j = get_json(_lever(co, rec["key"].split(":", 1)[1]))
    parts = [j.get("descriptionPlain") or ""]
    for lst in j.get("lists") or []:
        parts.append(lst.get("text", "") + "\n" + text(lst.get("content", "")))
    parts.append(j.get("additionalPlain") or "")
    return "\n".join(p for p in parts if p)


def lever_active(co, rec, ctx):
    get_json(_lever(co, rec["key"].split(":", 1)[1]))
    return True


# ---------- workday ----------
# Python urllib на Workday часто отримує 429 (TLS-відбиток), системний curl проходить.

def _wd_api(co):
    return f"https://{co['host']}/wday/cxs/{co['tenant']}/{co['site']}"


def _wd(co, path, body=None):
    hdr = {"Accept": "application/json"}
    if body is not None:
        hdr["Content-Type"] = "application/json"
    url = _wd_api(co) + path
    code, out = curl(url, ua="curl/8.5.0", method="POST" if body is not None else "GET",
                     body=json.dumps(body) if body is not None else None, headers=hdr)
    if code != 200:
        raise urllib.error.HTTPError(url, code, "workday", {}, None)
    return json.loads(out)


def workday_list(co, ctx):
    post = lambda off: _wd(co, "/jobs", {"appliedFacets": co.get("facets") or {}, "limit": 20,  # noqa: E731
                                         "offset": off, "searchText": co.get("search_text", "")})
    d = post(0)
    posts, off = d.get("jobPostings", []), 20
    while off < (d.get("total") or 0) and off < int(co.get("max_jobs", 200)):
        posts += post(off).get("jobPostings", [])
        off += 20
    out = []
    for j in posts:
        m = re.search(r"_(JR\d+(?:-\d+)?|R\d+(?:-\d+)?)$", j["externalPath"])
        jid = m.group(1) if m else j["externalPath"].rsplit("/", 1)[-1]
        loc = j.get("locationsText") or ""
        out.append({"id": jid, "url": f"https://{co['host']}/{co['site']}{j['externalPath']}", "title": j["title"],
                    "place": loc, "locs": [loc], "remote": "remote" in loc.lower(),
                    "extra": {"api_path": j["externalPath"]}})
    return out


def workday_text(co, rec, ctx):
    j = _wd(co, rec["api_path"])["jobPostingInfo"]
    locs = [j.get("location", "")] + (j.get("additionalLocations") or [])
    return text(j.get("jobDescription", "")) + "\nЛокації: " + ", ".join(x for x in locs if x)


def workday_active(co, rec, ctx):
    _wd(co, rec["api_path"])
    return True


# ---------- dou (сторінка компанії) ----------

def dou_list(co, ctx):
    code, h = curl(f"https://jobs.dou.ua/companies/{co['slug']}/vacancies/", proxy=ctx.opt("dou", "proxy"))
    if code != 200:
        raise RuntimeError(f"{co['name']}: DOU HTTP {code}")
    out, seen = [], set()
    for url, vid, title in re.findall(
            r'href="(https://jobs\.dou\.ua/companies/[^/]+/vacancies/(\d+)/)[^"]*"[^>]*>([^<]{3,160})<', h):
        if vid in seen:
            continue
        seen.add(vid)
        out.append({"id": vid, "url": url, "title": H.unescape(title).strip(), "place": "", "locs": [],
                    "remote": False, "extra": {}})
    return out


# ---------- djinni_search ----------

def djinni_search_list(co, ctx):
    res = djinni.search(ctx.cfg, co.get("query") or co["name"])
    if res is None:
        raise djinni.SessionExpired("потрібні свіжі cookies Djinni")
    out = []
    for j in res:
        f = ctx.from_card(j)
        if co["name"].lower() not in f["company"].lower():
            continue  # компанію лише згадано в тексті, це не її вакансія
        out.append({"id": j["id"], "url": j["url"], "title": f["title"], "place": f["place"], "locs": [f["place"]],
                    "remote": False, "extra": {"salary": f["salary"], "company": f["company"]}})
    return out


LIST = {"greenhouse": greenhouse_list, "ashby": ashby_list, "lever": lever_list, "workday": workday_list,
        "dou": dou_list, "djinni_search": djinni_search_list}
TEXT = {"greenhouse": greenhouse_text, "ashby": ashby_text, "lever": lever_text, "workday": workday_text}
ACTIVE = {"greenhouse": greenhouse_active, "ashby": ashby_active, "lever": lever_active, "workday": workday_active}

# Вакансії з dou та djinni_search зберігаються з ключами dou:<id> і djinni:<id>,
# щоб не дублювати стрічки DOU/Djinni. Для них текст і закриття перевіряються як для DOU/Djinni.
SHARED_SOURCE = {"dou": "dou", "djinni_search": "djinni"}
