#!/usr/bin/env python3
"""Клієнт Djinni: сесія за експортованими cookies.

Використовується з jobs.py. Окремо:
  djinni.py check            - чи жива сесія (друкує OK / SESSION_EXPIRED)
  djinni.py job <url>        - текст вакансії
"""
import json
import os
import re
import sys
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import UA, load_config, resolve, text  # noqa: E402

BASE = "https://djinni.co"
APPLIED_MARKERS = ("Ви вже відгукнулись", "You have already applied", "Вы уже откликнулись")


class SessionExpired(Exception):
    pass


def _cookies(cfg):
    path = resolve(cfg, (cfg.get("sources", {}).get("djinni") or {}).get("cookies_file", "secrets/djinni_cookies.json"))
    if not os.path.exists(path):
        raise SessionExpired(f"файл cookies не знайдено: {path}")
    return json.load(open(path, encoding="utf-8"))


def get(cfg, path):
    ck = _cookies(cfg)
    cookie = "; ".join(f"{c['name']}={c['value']}" for c in ck)
    url = BASE + path if path.startswith("/") else path
    req = urllib.request.Request(url, headers={"Cookie": cookie, "User-Agent": UA, "Accept-Language": "uk"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace"), r.geturl()


def already_applied(html):
    return any(m in html for m in APPLIED_MARKERS)


def listing(cfg, path="/my/dashboard/"):
    """Картки вакансій зі сторінки під логіном. Список {id, url, card} або None, якщо сесії немає."""
    html, url = get(cfg, path)
    if "/login" in url or 'href="/logout' not in html and "/my/profile" not in html:
        return None
    jobs, order = {}, []
    for m in re.finditer(r'href="/jobs/(\d+)-([^"/?]+)/', html):
        jid = m.group(1)
        if jid not in jobs:
            order.append(jid)
            jobs[jid] = {"id": jid, "url": f"{BASE}/jobs/{jid}-{m.group(2)}/"}
    for c in re.split(r'(?=<div id="job-item-\d+")', html):
        m = re.search(r'id="job-item-(\d+)"', c)
        if not m or m.group(1) not in jobs:
            continue
        t = [x.strip() for x in text(c).split("\n") if x.strip()]
        jobs[m.group(1)]["card"] = " | ".join(t[:7])[:300]
    return [jobs[j] for j in order]


def search(cfg, query):
    return listing(cfg, "/jobs/?" + urllib.parse.urlencode({"all_keywords": query, "search_type": "full-text"}))


def job_text(cfg, url):
    html, url = get(cfg, url)
    t = text(html)
    i = t.find("Скопійовано")
    t = t[i + len("Скопійовано"):] if i > 0 else t
    j = t.find("Схожі вакансії")
    return url, already_applied(html), t[: j if j > 0 else 8000][:8000]


def apply(cfg, url, message, salary=None, cv_pdf=None):
    """Надсилає форму відгуку. Викликати ТІЛЬКИ після явного «ок» людини. Повертає dict з прапорцем verified.
    cv_pdf: адаптоване резюме йде тільки з цим відгуком (поле cv_file без галочки «Зберегти це резюме в моєму
    профілі»), тому в профілі кандидата і в інших рекрутерів його немає."""
    import os
    html, url = get(cfg, url)
    if already_applied(html):
        return {"already": True, "verified": True, "cv": "", "code": 200}
    m = (re.search(r'<option value="(\d+)" selected data-cv-name="([^"]+)"', html)
         or re.search(r'<option\s+value="(\d+)"\s+data-cv-name="([^"]+)"', html))
    cv_id, cv_name = (m.group(1), m.group(2)) if m else ("", "")
    ck = _cookies(cfg)
    csrf = next(c["value"] for c in ck if c["name"] == "csrftoken")
    cookie = "; ".join(f"{c['name']}={c['value']}" for c in ck)
    form = {"csrfmiddlewaretoken": csrf, "apply": "true", "message": message, "job_apply": ""}
    if salary:
        form["salary_changed"] = str(int(salary))
    hdr = {"Cookie": cookie, "User-Agent": UA, "X-CSRFToken": csrf, "Referer": url, "Origin": BASE}
    if cv_pdf and os.path.exists(cv_pdf) and os.path.getsize(cv_pdf) <= 10_000_000:
        fname = (cfg.get("cv", {}) or {}).get("file_name") or os.path.basename(cv_pdf)
        cv_name = f"{fname} (адаптоване, тільки для цього відгуку)"
        bnd = "----djinni" + os.urandom(8).hex()
        body = b"".join(f'--{bnd}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in form.items())
        body += (f'--{bnd}\r\nContent-Disposition: form-data; name="cv_file"; filename="{fname}"\r\n'
                 "Content-Type: application/pdf\r\n\r\n").encode() + open(cv_pdf, "rb").read() + f"\r\n--{bnd}--\r\n".encode()
        data, hdr["Content-Type"] = body, f"multipart/form-data; boundary={bnd}"
    else:
        form["cv_file_upload_id"] = cv_id
        data, hdr["Content-Type"] = urllib.parse.urlencode(form).encode(), "application/x-www-form-urlencoded"
    req = urllib.request.Request(url.split("?")[0], data=data, headers=hdr)
    with urllib.request.urlopen(req, timeout=30) as r:
        code = r.status
    html2, _ = get(cfg, url)
    return {"already": False, "verified": already_applied(html2), "cv": cv_name, "code": code}


if __name__ == "__main__":
    a = sys.argv[1:] or ["check"]
    cfg = load_config()
    if a[0] == "check":
        try:
            print("OK" if listing(cfg) is not None else "SESSION_EXPIRED")
        except SessionExpired as e:
            print("SESSION_EXPIRED", e)
    elif a[0] == "job":
        u, applied, t = job_text(cfg, a[1])
        print(u); print("ALREADY_APPLIED" if applied else "NOT_APPLIED"); print(t)
    else:
        print(__doc__)
