"""Відповіді на відгуки: поле reply_status = waiting | rejected | replied | closed.

Джерела (ТІЛЬКИ читання, нічого не позначається прочитаним):
  1) Djinni inbox за cookies: списки /my/inbox?bucket=apply|unread|archive. Береться лише
     превью останнього повідомлення, самі треди не відкриваються (інакше відповідь рекрутера
     стане прочитаною). Тред відкривається тільки тоді, коли останнє повідомлення ваше, щоб
     знайти вакансію ручного відгуку, якого немає в сховищі.
  2) Пошта через IMAP: скринька відкривається в режимі readonly, листи читаються через
     BODY.PEEK, прапорці не змінюються. Пароль - пароль застосунку в .env (IMAP_PASSWORD).
     Збіг листа з відгуком: id або посилання вакансії, інакше компанія (+ назва вакансії).
  3) Вручну: агент читає пошту чи чати своїм інструментом і викликає
     jobs.py reply <key> <status> "<суть>".

Виклик: jobs.py replies (або автоматично зі scan не частіше ніж раз на replies.every_hours).
Друкує рядки REPLY <key> <status> :: компанія | назва | джерело: суть.
"""
import datetime as dt
import email
import email.header
import email.utils
import html as H
import imaplib
import os
import re

import djinni
from common import norm, now, text

STATUSES = ("waiting", "rejected", "replied", "closed")

REJ = re.compile(r"на\s?жаль|к сожалению|unfortunately|не готов[іиы]+ (за)?пропон|не можемо (за)?пропон|не можем предложить"
                 r"|обрали іншого|выбрали другого|other candidates?|another candidate|not (be )?moving forward"
                 r"|decided (not )?to (proceed|move)|regret to|відмов|отказ|не актуальн|неактуальн"
                 r"|position has been filled|role has been filled|already filled|знайшли кандидат|нашли кандидат"
                 r"|закрили позицію|не підходите|не подходите|not a fit|not the right fit", re.I)
CLOSED = re.compile(r"ваканс\w+ (закрит|закрыт)|вакансію закрито|вакансию закрыли|position (has been|was|is) closed"
                    r"|job (is|has been) closed|no longer accepting|більше не актуальна", re.I)
OWN = re.compile(r"^\s*(Ви відгукнулись|Ви відгукнулися|Ви:|Вы:|You:|You applied)", re.I)
DIGEST = re.compile(r"DOU Daily|newsletter|digest|дайджест|розсилк|рассылк|job alert", re.I)
PII = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+|\+?\d[\d \-()]{8,}\d|https?://\S+|t\.me/\S+|@\w{4,}")


def classify(t):
    if CLOSED.search(t):
        return "closed"
    if REJ.search(t):
        return "rejected"
    return "replied"


def gist(t, n=140):
    """Коротка суть без контактів і посилань."""
    t = re.split(r"Кандидат:|Candidate:|Телефон:|Phone:", t or "")[0]
    t = re.sub(r"\s+", " ", PII.sub("...", H.unescape(t))).strip()
    return t[:n] + ("..." if len(t) > n else "")


def set_reply(rec, status, src, t, events, when=None):
    g = gist(t)
    if rec.get("reply_status") == status and rec.get("reply_gist") == g:
        return
    rec.update(reply_status=status, reply_source=src, reply_gist=g, reply_at=when or now())
    if status != "waiting":
        events.append(f"REPLY {rec['key']} {status} :: {rec.get('company', '')} | {rec.get('title', '')} | {src}: {g}")


def _applied(s):
    return [r for r in s["jobs"].values() if r["status"] == "applied" or r.get("prev_status") == "applied"]


# ---------- Djinni inbox ----------

def djinni_threads(cfg):
    out, seen = [], set()
    for b in ("apply", "unread", "archive"):
        h, url = djinni.get(cfg, f"/my/inbox?bucket={b}")
        if "/login" in url:
            raise djinni.SessionExpired("потрібні свіжі cookies Djinni")
        for part in re.split(r'(?=<div\s+id="mt-\d+")', h)[1:]:
            tid = re.search(r'id="mt-(\d+)"', part).group(1)
            if tid in seen:
                continue
            seen.add(tid)
            cm = re.search(r'class="company_name.*?<span>(.*?)</span>.*?<span>\s*(.*?)\s*</span>', part, re.S)
            ti = re.search(r'class="to-job"[^>]*>\s*(.*?)\s*</a>', part, re.S)
            pv = re.search(r'class="message-text-inner[^"]*"\s*>(.*?)</a>', part, re.S)
            out.append({"thread": tid, "bucket": b,
                        "company": H.unescape(cm.group(1).strip()) if cm else "",
                        "person": H.unescape(cm.group(2).strip()) if cm else "",
                        "title": text(ti.group(1)).split("\n")[0].strip() if ti else "",
                        "preview": text(pv.group(1)) if pv else ""})
    return out


def scan_djinni_inbox(cfg, s, events):
    jobs = s["jobs"]
    applied = [r for r in _applied(s) if r.get("source") == "djinni"]
    by_thread = {r["dj_thread"]: r for r in applied if r.get("dj_thread")}
    for r in applied:
        if not r.get("dj_thread"):
            try:
                h, _ = djinni.get(cfg, r["url"])
                m = re.search(r"/my/inbox/(\d+)/", h)
            except Exception:
                m = None
            if m:
                r["dj_thread"] = m.group(1)
                by_thread[m.group(1)] = r
    for th in djinni_threads(cfg):
        rec = by_thread.get(th["thread"])
        if not rec:
            cand = [r for r in jobs.values() if r.get("source") == "djinni" and norm(r.get("company")) == norm(th["company"])
                    and norm(r.get("title")) == norm(th["title"])]
            if len(cand) == 1:
                rec = cand[0]
            elif OWN.match(th["preview"]) or (th["bucket"] == "apply" and not th["preview"]):
                h, _ = djinni.get(cfg, f"/my/inbox/{th['thread']}/")  # останнє повідомлення ваше: відкриття нічого не «прочитає»
                m = re.search(r'href="/jobs/(\d+)-([^"/?]+)/', h)
                if m:
                    key = f"djinni:{m.group(1)}"
                    rec = jobs.get(key) or jobs.setdefault(key, {
                        "key": key, "source": "djinni", "url": f"{djinni.BASE}/jobs/{m.group(1)}-{m.group(2)}/",
                        "title": th["title"], "company": th["company"], "first_seen": now(), "status": "new"})
            if not rec:
                s["meta"].setdefault("replies_unmatched", {})[th["thread"]] = f"{th['company']} | {th['title']}"
                continue
            rec["dj_thread"] = th["thread"]
            if rec.get("status") not in ("applied", "closed"):
                rec.update(status="applied", applied_at=rec.get("applied_at") or now(), applied_by="human-manual")
                events.append(f"REPLY {rec['key']} waiting :: {th['company']} | {th['title']} | djinni: ручний відгук додано")
        pv = th["preview"]
        if OWN.match(pv) or not pv:
            if rec.get("reply_source") != "email" and rec.get("reply_status") not in ("rejected", "closed"):
                set_reply(rec, "waiting", "djinni", "", events, rec.get("reply_at") or rec.get("applied_at"))
        else:
            set_reply(rec, classify(pv), "djinni", pv, events)


# ---------- пошта через IMAP ----------

def _hdr(v):
    return str(email.header.make_header(email.header.decode_header(v or "")))


def _body(msg):
    for part in msg.walk() if msg.is_multipart() else [msg]:
        ct = part.get_content_type()
        if ct in ("text/plain", "text/html"):
            raw = part.get_payload(decode=True) or b""
            t = raw.decode(part.get_content_charset() or "utf-8", "replace")
            return text(t) if ct == "text/html" else t
    return ""


def scan_imap(cfg, s, events):
    host, user, pwd = os.environ.get("IMAP_HOST"), os.environ.get("IMAP_USER"), os.environ.get("IMAP_PASSWORD")
    if not (host and user and pwd):
        raise RuntimeError("IMAP_HOST / IMAP_USER / IMAP_PASSWORD не задані в .env")
    applied = _applied(s)
    if not applied:
        return
    days = int((cfg.get("replies") or {}).get("imap_days", 30))
    since = (dt.datetime.now() - dt.timedelta(days=days)).strftime("%d-%b-%Y")
    done = s["meta"].setdefault("replies_email_seen", [])
    M = imaplib.IMAP4_SSL(host, int(os.environ.get("IMAP_PORT") or 993))
    try:
        M.login(user, pwd)
        M.select(os.environ.get("IMAP_FOLDER") or "INBOX", readonly=True)  # readonly: прапорці не змінюються
        _, data = M.search(None, "SINCE", since)
        for num in (data[0].split() if data and data[0] else [])[-300:]:
            _, d = M.fetch(num, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID FROM SUBJECT DATE)] BODY.PEEK[TEXT]<0.4000>)")
            parts = [x[1] for x in d if isinstance(x, tuple)]
            if not parts:
                continue
            hdr = email.message_from_bytes(parts[0])
            mid = hdr.get("Message-ID") or num.decode()
            if mid in done:
                continue
            done.append(mid)
            subj, frm = _hdr(hdr.get("Subject")), _hdr(hdr.get("From"))
            if DIGEST.search(subj) or user.lower() in frm.lower():
                continue
            body = _body(email.message_from_bytes(parts[0] + b"\r\n" + (parts[1] if len(parts) > 1 else b"")))
            try:
                when = email.utils.parsedate_to_datetime(hdr["Date"]).astimezone(dt.timezone.utc).isoformat(timespec="seconds")
            except Exception:
                when = now()
            blob = f"{subj} {body[:1500]}"
            hit = [r for r in applied if r["key"].split(":", 1)[1] in blob or (r.get("url") and r["url"] in blob)]
            if not hit:
                nb = norm(f"{frm} {blob}")
                byc = [r for r in applied if r.get("company") and len(norm(r["company"])) >= 3
                       and re.search(rf"\b{re.escape(norm(r['company']))}\b", nb)]
                hit = [r for r in byc if norm(r.get("title")) and norm(r["title"]) in nb] or (byc if len(byc) == 1 else [])
            if len(hit) != 1 or when < (hit[0].get("applied_at") or ""):
                continue
            r = hit[0]
            if (r.get("reply_at") or "") > when and r.get("reply_status") != "waiting":
                continue
            set_reply(r, classify(blob), "email", f"{subj}. {body[:400]}", events, when)
    finally:
        try:
            M.logout()
        except Exception:
            pass
    s["meta"]["replies_email_seen"] = done[-1000:]


def run(cfg, s, events, force=False):
    rc = cfg.get("replies") or {}
    if not rc.get("enabled") and not force:
        return
    last = s["meta"].get("replies_at", "")
    hours = float(rc.get("every_hours", 1))
    if not force and last > (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)).isoformat():
        return
    s["meta"]["replies_at"] = now()
    srcs = []
    if rc.get("djinni_inbox", True) and ((cfg.get("sources") or {}).get("djinni") or {}).get("enabled"):
        srcs.append(("djinni", scan_djinni_inbox))
    if rc.get("imap"):
        srcs.append(("email", scan_imap))
    for name, fn in srcs:
        try:
            fn(cfg, s, events)
            s["meta"].pop(f"replies_{name}_err", None)
        except djinni.SessionExpired as e:
            events.append(f"SESSION_EXPIRED djinni: {e}")
        except Exception as e:
            s["meta"][f"replies_{name}_err"] = f"{now()} {type(e).__name__}: {e}"[:200]
    for r in s["jobs"].values():
        if r["status"] == "closed" and r.get("prev_status") == "applied" and r.get("reply_status") not in ("rejected", "closed"):
            set_reply(r, "closed", r["source"], "вакансію закрили", events, r.get("closed_at"))
        elif r["status"] == "applied" and not r.get("reply_status"):
            r.update(reply_status="waiting", reply_at=r.get("applied_at"))
