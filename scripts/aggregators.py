"""Агрегатори remote-вакансій: публічні API без логіна, вакансії будь-яких компаній.

  himalayas   himalayas.app       пошук за запитами, список країн, з яких можна працювати
  jobicy      jobicy.com          пошук за запитами
  remotive    remotive.com        пошук за запитами; просять не більше 4 звернень на день
  remoteok    remoteok.com        стрічка останніх ~100 вакансій
  arbeitnow   arbeitnow.com       Європа (переважно Німеччина), беремо тільки remote

Кожен fetch повертає список словників:
  {"id", "url", "title", "company", "locs": [...], "salary", "posted", "text", "loc_ok"?: джерело саме перевірило країну}
Порожній locs = працювати можна звідки завгодно. Фільтри, дублі та сховище - у jobs.py.
Умови Remotive і Remote OK: посилання веде на їхню сторінку, джерело названо. Не підміняйте url на сайт компанії.
"""
import datetime as dt
import html as H
import re
import urllib.error
import urllib.parse

from common import curl, get_json, text

ANYWHERE = re.compile(r"^(worldwide|anywhere( in the world)?|global(ly)?|all countries)?$", re.I)


def _locs(*vals):
    """Список локацій без слова remote: воно є в усіх і зробило б фільтр локації марним."""
    out = []
    for v in vals:
        for p in re.split(r"\s*[,;/]\s*", v or ""):
            p = re.sub(r"\(?\b(fully )?remote\b\)?|^[\s-]+|[\s-]+$", "", p, flags=re.I).strip(" -()")
            if p:
                out.append(p)
    return [] if any(ANYWHERE.match(p) for p in out) else list(dict.fromkeys(out))


def _sal(lo, hi, cur="", per=""):
    nums = [str(int(float(x))) for x in (lo, hi) if x]
    return " ".join(x for x in ("-".join(dict.fromkeys(nums)), cur or "", f"/ {per}" if per else "") if x) if nums else ""


def _utf(t):
    """Remote OK інколи віддає UTF-8, прочитаний як Latin-1 («â\x80\x99» замість апострофа)."""
    try:
        return t.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError, AttributeError):
        return t or ""


def himalayas(queries, countries=()):
    """З країною кандидата API сам лишає вакансії, відкриті для неї (разом із worldwide), без країни віддає весь світ."""
    for q, country in [(q, c) for q in queries for c in (countries or [""])]:
        p = {"q": q, "sort": "recent", "page": 1, **({"country": country} if country else {})}
        for j in get_json("https://himalayas.app/jobs/api/search?" + urllib.parse.urlencode(p)).get("jobs", []):
            url = j.get("applicationLink") or j["guid"]
            m = re.search(r"/companies/([^/?]+)/jobs/([^/?]+)", j.get("guid") or url)  # назва в адресі унікальна лише в межах компанії
            jid = f"{m.group(1)}-{m.group(2)}" if m else (j.get("guid") or url).rstrip("/").split("/")[-1]
            yield {"id": re.sub(r"\W+", "-", jid)[:110], "url": url,
                   "title": j["title"], "company": j.get("companyName"), "locs": _locs(*(j.get("locationRestrictions") or [])),
                   "salary": _sal(j.get("minSalary"), j.get("maxSalary"), j.get("currency"), j.get("salaryPeriod")),
                   "posted": j.get("pubDate"), "text": text(j.get("description")), "loc_ok": bool(country)}


def jobicy(queries, countries=()):
    for q, country in [(q, c) for q in queries for c in (countries or [""])]:
        p = {"count": 50, "tag": q, **({"geo": country.lower().replace(" ", "-")} if country else {})}
        try:
            jobs = get_json("https://jobicy.com/api/v2/remote-jobs?" + urllib.parse.urlencode(p)).get("jobs", [])
        except urllib.error.HTTPError as e:
            if not country or e.code not in (400, 404):
                raise
            p.pop("geo")  # такої країни Jobicy не знає: беремо все, локацію перевірить фільтр
            jobs = get_json("https://jobicy.com/api/v2/remote-jobs?" + urllib.parse.urlencode(p)).get("jobs", [])
        for j in jobs:
            yield {"id": j["id"], "url": j["url"], "title": H.unescape(j["jobTitle"]), "company": H.unescape(j.get("companyName") or ""),
                   "locs": _locs(j.get("jobGeo")), "salary": _sal(j.get("salaryMin"), j.get("salaryMax"), j.get("salaryCurrency")),
                   "posted": j.get("pubDate"), "text": text(j.get("jobDescription"))}


def remotive(queries, countries=()):
    for q in queries:
        for j in get_json("https://remotive.com/api/remote-jobs?search=" + urllib.parse.quote(q)).get("jobs", []):
            yield {"id": j["id"], "url": j["url"], "title": j["title"], "company": j.get("company_name"),
                   "locs": _locs(j.get("candidate_required_location")), "salary": j.get("salary") or "",
                   "posted": j.get("publication_date"), "text": text(j.get("description"))}


def remoteok(queries, countries=()):
    for j in get_json("https://remoteok.com/api"):
        if not j.get("id") or not j.get("position"):
            continue  # перший елемент - умови використання API
        yield {"id": j["id"], "url": j["url"], "title": _utf(j["position"]), "company": _utf(j.get("company")),
               "locs": _locs(j.get("location")), "salary": _sal(j.get("salary_min"), j.get("salary_max"), "USD", "year"),
               "posted": j.get("date"), "text": text(_utf(j.get("description")))}


def arbeitnow(queries, countries=()):
    for j in get_json("https://www.arbeitnow.com/api/job-board-api").get("data", []):
        if j.get("remote"):
            yield {"id": j["slug"][:80], "url": j["url"], "title": j["title"], "company": j.get("company_name"),
                   "locs": _locs(j.get("location")), "salary": "", "posted": j.get("created_at"), "text": text(j.get("description"))}


FETCH = {"himalayas": himalayas, "jobicy": jobicy, "remotive": remotive, "remoteok": remoteok, "arbeitnow": arbeitnow}
BY_QUERY = {"himalayas", "jobicy", "remotive"}   # без запитів ці джерела пропускаються
MIN_HOURS = {"remotive": 6}                       # не частіше, навіть якщо в конфігу менше
MAX_QUERIES = {"remotive": 3}                     # Remotive блокує часті звернення


def is_active(rec):
    """False - закрита, True - відкрита, None - джерело цього не каже."""
    url = rec["url"]
    if rec["source"] == "himalayas" and "himalayas.app/companies/" in url:
        code = curl(url.split("?")[0].replace("himalayas.app/", "himalayas.app/jobs/api/", 1))[0]  # 200 відкрита, 410 закрита
        return True if code == 200 else False if code in (404, 410) else None
    return False if curl(url)[0] in (404, 410) else None


def age_days(when):
    try:
        if isinstance(when, (int, float)):
            d = dt.datetime.fromtimestamp(when, dt.timezone.utc)
        else:
            d = dt.datetime.fromisoformat(str(when).replace("Z", "+00:00").replace(" ", "T"))
            d = d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
        return (dt.datetime.now(dt.timezone.utc) - d).days
    except (ValueError, OverflowError, OSError):
        return 0
