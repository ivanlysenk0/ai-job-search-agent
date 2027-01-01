#!/usr/bin/env python3
"""Адаптація резюме під конкретну вакансію без вигадок: резюме збирає агент, скрипт перевіряє.

Джерело фактів: cv.json (копія cv.example.json, заповнена з резюме кандидата). Агент нічого не пише
в резюме з голови: він тільки вибирає факти за id, змінює їх порядок і може перефразувати пункт під
терміни вакансії. Перевірка не збере PDF, якщо з'явилися нові цифри, терміни, технології, місця роботи
або заголовок не зі списку `titles`.

  tailor.py facts                      усі факти з id (агент читає їх перед складанням tailored.json)
  tailor.py check <tailored.json>      перевірка на вигадки (exit 1, якщо є помилки)
  tailor.py build <tailored.json> <cv.pdf>   check + звірка PDF, який зібрав агент, з планом і фактами + звіт:
                                       data/cv/<key>.pdf, .result.json, .md
  tailor.py send <tailored.json> <cv.pdf>    build + PDF і звіт у Telegram відповіддю на картку вакансії
  Без <cv.pdf> скрипт збере простий шаблон без фото й оформлення кандидата: тільки запасний варіант.

tailored.json:
{
  "key": "djinni:123", "company": "...", "vacancy": "назва вакансії",
  "title": "<один із cv.json -> titles>",
  "summary": ["s1", {"id": "s2", "text": "перефразування мовою резюме",
                     "tr": "переклад нового тексту мовою звіту", "change": "що змінено і навіщо, мовою звіту"}],
  "skills": [{"group": "API", "items": ["REST API", "Postman"]}],   тільки елементи з cv.json, у потрібному порядку
  "experience": {"job1": ["j1a", {"id": "j1b", "text": "...", "tr": "...", "change": "..."}]},
                                                                    місця роботи завжди в хронології, змінюється лише набір і порядок пунктів
  "extra": ["x1"],                                                   додатковий блок (проєкти тощо), [] = прибрати
  "highlights": [{"req": "вимога вакансії", "note": "чим кандидат її закриває", "facts": ["j1a"]}],
  "gaps": ["вимоги, яких у резюме немає: у резюме НЕ вписуються, тільки в звіт"],
  "dropped_note": {"x2": "коротко, що прибрано і чому"}
}
Мова звіту: config cv.report_lang (uk за замовчуванням). Резюме лишається мовою cv.json.
"""
import html as H
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
import urllib.request
import uuid

DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, DIR)
from common import ROOT, Store, load_config, resolve  # noqa: E402

LBL = {
    "uk": {"for": "Резюме під", "title": "Заголовок", "hl": "Що підсвічено", "rw": "Що перефразовано", "now": "Стало",
           "tr": "Переклад", "dr": "Що прибрано як нерелевантне", "gap": "Чого немає в резюме (не вписано)",
           "more": "Звіт нижче окремим повідомленням"},
    "ru": {"for": "Резюме под", "title": "Заголовок", "hl": "Что подсвечено", "rw": "Что переформулировано", "now": "Стало",
           "tr": "Перевод", "dr": "Что убрано как нерелевантное", "gap": "Чего нет в резюме (не вписано)",
           "more": "Отчёт ниже отдельным сообщением"},
    "en": {"for": "CV for", "title": "Title", "hl": "Highlighted", "rw": "Reworded", "now": "Now",
           "tr": "Translation", "dr": "Removed as irrelevant", "gap": "Not in the CV (not added)",
           "more": "Report below in a separate message"},
}
# Слова, які можуть стояти з великої літери і не є новими фактами
COMMON = set("""i the a an in on for with and to of by from as at or our my we is are was were be this that it its
qa e2e ui api apis ux it sql""".split())


def cfg_cv(cfg):
    c = cfg.get("cv") or {}
    base = resolve(cfg, c.get("base") or "cv.json")
    if not os.path.exists(base):
        raise SystemExit(f"немає {base}: скопіюйте cv.example.json у cv.json і заповніть з резюме кандидата")
    out = os.path.join(cfg["data_dir"], "cv")
    os.makedirs(out, exist_ok=True)
    return json.load(open(base, encoding="utf-8")), out, c


def facts(B):
    f = dict(B.get("summary", {}))
    for e in B.get("experience", []):
        f.update(e.get("bullets", {}))
    f.update((B.get("extra") or {}).get("bullets", {}))
    return f


def _items(lst):
    for x in lst or []:
        yield (x, None) if isinstance(x, str) else (x["id"], x.get("text"))


def nums(t):
    return set(re.findall(r"\d+(?:[.,/]\d+)?%?", t or ""))


def check(B, T, conf=None):
    conf = conf or {}
    F, errs = facts(B), []
    corpus = json.dumps(B, ensure_ascii=False).lower()
    forbidden = [w for w in conf.get("forbidden_terms") or [] if w.lower() not in corpus]
    base_skill = {i for g in B.get("skills", []) for i in g["items"]}
    if T.get("title") not in B.get("titles", []):
        errs.append(f"title не зі списку titles у cv.json: {T.get('title')!r}")
    exp_ids = {e["id"]: set(e.get("bullets", {})) for e in B.get("experience", [])}
    blocks = [("summary", T.get("summary")), ("extra", T.get("extra"))]
    for k, v in (T.get("experience") or {}).items():
        if k not in exp_ids:
            errs.append(f"experience: немає такого місця роботи {k}")
        blocks.append((f"experience.{k}", v))
    for name, lst in blocks:
        for fid, text in _items(lst):
            if fid not in F:
                errs.append(f"{name}: немає факту {fid}"); continue
            if name.startswith("experience.") and fid not in exp_ids.get(name.split(".", 1)[1], set()):
                errs.append(f"{name}: факт {fid} з іншого місця роботи")
            if not text:
                continue
            extra = nums(text) - nums(F[fid])
            if extra:
                errs.append(f"{fid}: нові цифри {sorted(extra)}")
            body = re.sub(r"(^|[.!?:;]\s+)\S+", r"\1", text)  # перше слово речення з великої літери - не термін
            for w in re.findall(r"\b[A-ZА-ЯІЇЄҐ][\w+#./-]*[\w+#]|\b[A-Z]{2,}\b", body):
                if w.lower() not in corpus and w.lower() not in COMMON:
                    errs.append(f"{fid}: термін, якого немає у вихідному резюме: {w}")
            for w in forbidden:
                if re.search(rf"\b{re.escape(w)}\b", text, re.I):
                    errs.append(f"{fid}: заборонений термін (його немає в резюме): {w}")
    for g in T.get("skills") or []:
        for i in g.get("items", []):
            if i not in base_skill:
                errs.append(f"skills: немає у вихідному резюме: {i!r}")
    for h in T.get("highlights") or []:
        for fid in h.get("facts", []):
            if fid not in F:
                errs.append(f"highlights: немає факту {fid}")
        if not h.get("note"):
            errs.append(f"highlight «{h.get('req')}»: потрібне поле note")
    for name, lst in blocks:
        for x in lst or []:
            if isinstance(x, dict) and x.get("text") and not (x.get("tr") and x.get("change")):
                errs.append(f"{x['id']}: до перефразування потрібні поля tr і change")
    return errs


def render_html(B, T):
    F, e = facts(B), H.escape
    li = lambda lst: "".join(f"<li>{e(text or F[fid])}</li>" for fid, text in _items(lst))
    summ = " ".join(e(text or F[fid]) for fid, text in _items(T.get("summary")))
    skills = "".join(f"<tr><td class=g>{e(g['group'])}</td><td>{e(', '.join(g['items']))}</td></tr>" for g in T.get("skills") or [] if g.get("items"))
    exp = ""
    for job in B.get("experience", []):
        bl = (T.get("experience") or {}).get(job["id"], [])
        exp += f"<div class=job><b>{e(job['head'])}</b> <span class=d>{e(job.get('dates', ''))}</span>" + (f"<ul>{li(bl)}</ul>" if bl else "") + "</div>"
    ex = B.get("extra") or {}
    extra = f"<h2>{e(ex.get('title', 'Projects'))}</h2><ul>{li(T['extra'])}</ul>" if T.get("extra") else ""
    sec = lambda title, body: f"<h2>{e(title)}</h2>{body}" if body else ""
    lab = B.get("labels") or {}
    return f"""<!doctype html><html><head><meta charset=utf-8><title>CV {e(B.get('name', ''))}</title><style>
@page {{ size: A4; margin: 14mm 15mm; }}
body {{ font-family: 'Inter','Helvetica Neue',Arial,sans-serif; font-size: 10.2pt; color:#1d232b; line-height:1.38; }}
h1 {{ font-size: 21pt; margin:0; }} .t {{ font-size: 12pt; color:#2f5f9e; margin:2px 0 6px; font-weight:600; }}
.c {{ color:#555; font-size:9.2pt; margin-bottom:10px; }}
h2 {{ font-size: 11.5pt; text-transform: uppercase; letter-spacing:.06em; color:#2f5f9e; border-bottom:1px solid #d5dde8; padding-bottom:2px; margin:13px 0 6px; }}
ul {{ margin:3px 0 6px 0; padding-left:17px; }} li {{ margin-bottom:2px; }}
table {{ border-collapse: collapse; width:100%; }} td {{ vertical-align: top; padding:2px 0; }} td.g {{ width:30%; font-weight:600; }}
.job {{ margin-bottom:7px; }} .d {{ color:#666; font-size:9.2pt; }}
</style></head><body>
<h1>{e(B.get('name', ''))}</h1><div class=t>{e(T['title'])}</div>
<div class=c>{' · '.join(e(x) for x in B.get('contacts', []))}</div>
{sec(lab.get('summary', 'Summary'), f'<p>{summ}</p>' if summ else '')}
{sec(lab.get('skills', 'Skills'), f'<table>{skills}</table>' if skills else '')}
{sec(lab.get('experience', 'Experience'), exp)}{extra}
{sec(lab.get('languages', 'Languages'), f"<p>{e(B.get('languages', ''))}</p>" if B.get('languages') else '')}
{sec(lab.get('education', 'Education'), '<ul>' + ''.join(f'<li>{e(x)}</li>' for x in B.get('education', [])) + '</ul>' if B.get('education') else '')}
{sec(lab.get('about', 'About'), f"<p>{e(B.get('about', ''))}</p>" if B.get('about') else '')}
</body></html>"""


def _sq(t):
    """Лише літери й цифри: переноси рядків, дефіси, лігатури й маркери списку не заважають порівнянню."""
    return "".join(ch for ch in unicodedata.normalize("NFKC", t or "").lower() if ch.isalnum())


def verify_pdf(B, T, pdf):
    """Звіряє PDF, який зібрав агент, з планом (tailored.json) і фактами (cv.json). Повертає (помилки, попередження)."""
    if not shutil.which("pdftotext") or not shutil.which("pdfinfo"):
        raise SystemExit("для звірки PDF потрібні pdftotext і pdfinfo (пакет poppler-utils, на macOS: brew install poppler)")
    raw = subprocess.run(["pdftotext", pdf, "-"], capture_output=True, text=True, timeout=60).stdout
    if len(_sq(raw)) < 200:
        return ["у PDF немає тексту (скан або картинка): ATS його не прочитає, збери PDF з текстовим шаром"], []
    body, F, errs, warns = _sq(raw), facts(B), [], []

    def there(t):
        q = _sq(t)
        return q in body or (len(q) > 80 and q[:35] in body and q[-35:] in body)  # пункт розірвано межею сторінки

    blocks = [T.get("summary"), T.get("extra")] + list((T.get("experience") or {}).values())
    plan = [(fid, text or F[fid]) for lst in blocks for fid, text in _items(lst)]
    if not there(T["title"]):
        errs.append(f"немає заголовка: {T['title']}")
    errs += [f"{fid}: пункт є в плані, але його немає в PDF: {t[:70]}" for fid, t in plan if not there(t)]
    used, kept = {fid for fid, _ in plan}, "".join(_sq(t) for _, t in plan)
    errs += [f"{fid}: пункт прибрано в плані, але він лишився в PDF: {t[:70]}" for fid, t in F.items()
             if fid not in used and len(_sq(t)) >= 20 and _sq(t) not in kept and there(t)]
    errs += [f"навичка з плану не потрапила в PDF: {i}" for g in T.get("skills") or [] for i in g.get("items", []) if not there(i)]
    errs += [f"немає місця роботи: {p}" for x in B.get("experience", []) for p in re.split(r"\s+[·|–-]\s+", x["head"]) if not there(p)]
    # вигадки в самому PDF: цифри, яких немає ні у фактах, ні в плані (номери сторінок не рахуються)
    known = json.dumps([B, [T["title"]] + [t for _, t in plan]], ensure_ascii=False)
    digits, runs = re.sub(r"\D", "", known), set(re.findall(r"\d+", known))
    lines = [x for x in raw.splitlines() if not re.fullmatch(r"\W*(page|сторінка|стор\.?)?\W*\d+\W*((of|з|із|/)\W*\d+)?\W*", x.strip(), re.I)]
    new = sorted(n for n in set(re.findall(r"\d+", "\n".join(lines))) - runs if not (len(n) >= 3 and n in digits))
    if new:
        errs.append(f"цифри, яких немає в cv.json: {new}. Вигадка - прибери; є в оригіналі резюме - додай у cv.json")
    low = known.lower()
    terms = {w for w in re.findall(r"\b[A-Z][\w+#.]*[\w+#]", "\n".join(lines)) if w.lower() not in low and w.lower() not in COMMON}
    if terms:
        warns.append("слова, яких немає в cv.json (заголовки розділів - нормально, технології чи компанії - прибери): " + ", ".join(sorted(terms)[:40]))
    meta = subprocess.run(["pdfinfo", pdf], capture_output=True, text=True, timeout=30).stdout
    mt = re.search(r"^Title:[ \t]*(.*)$", meta, re.M)
    for v in (T.get("company"), T.get("vacancy")):
        if v and mt and len(_sq(v)) > 2 and _sq(v) in _sq(mt.group(1)) and _sq(v) not in _sq(T["title"]):
            errs.append(f"у метаданих PDF (Title) є «{v}», рекрутер побачить це у вкладці браузера: зміни назву документа перед експортом")
    pages = re.search(r"^Pages:\s*(\d+)", meta, re.M)
    warns.append(f"сторінок: {pages.group(1) if pages else '?'}. Відкрий PDF і подивись очима: фото, відступи, переноси, порядок навичок")
    return errs, warns


def result(B, T):
    """Було / стало для звіту і дашборду."""
    F = facts(B)
    tx = lambda lst: [text or F[fid] for fid, text in _items(lst)]
    blocks = [T.get("summary"), T.get("extra")] + list((T.get("experience") or {}).values())
    used = {fid for lst in blocks for fid, _ in _items(lst)}
    return {
        "key": T.get("key"), "company": T.get("company"), "vacancy": T.get("vacancy"),
        "before": {"title": (B.get("titles") or [""])[0], "summary": list(B.get("summary", {}).values()),
                   "skills": B.get("skills", []),
                   "experience": [{"head": e["head"], "dates": e.get("dates", ""), "bullets": list(e.get("bullets", {}).values())} for e in B.get("experience", [])],
                   "extra": list((B.get("extra") or {}).get("bullets", {}).values())},
        "after": {"title": T["title"], "summary": tx(T.get("summary")), "skills": [g for g in T.get("skills") or [] if g.get("items")],
                  "experience": [{"head": e["head"], "dates": e.get("dates", ""), "bullets": tx((T.get("experience") or {}).get(e["id"], []))} for e in B.get("experience", [])],
                  "extra": tx(T.get("extra"))},
        "highlights": [{"req": h["req"], "note": h.get("note", ""), "facts": [F[f] for f in h["facts"]]} for h in T.get("highlights") or []],
        "rewrites": [{"id": x["id"], "before": F[x["id"]], "after": x["text"], "tr": x.get("tr", ""), "change": x.get("change", "")}
                     for lst in blocks for x in lst or [] if isinstance(x, dict) and x.get("text")],
        "dropped": [{"id": f, "text": F[f], "note": (T.get("dropped_note") or {}).get(f, "")} for f in F if f not in used],
        "gaps": T.get("gaps") or [],
    }


def report(R, lang):
    L, e = LBL.get(lang, LBL["uk"]), H.escape
    out = [f"<b>{L['for']}: {e(R.get('vacancy') or '')} - {e(R.get('company') or '')}</b>", f"{L['title']}: {e(R['after']['title'])}"]
    q = lambda title, body: out.append(f"\n{title}:\n<blockquote expandable>{body}</blockquote>")
    if R["highlights"]:
        q(L["hl"], "\n".join(f"• {e(h['req'])}: {e(h['note'])}" for h in R["highlights"]))
    if R["rewrites"]:
        q(L["rw"], "\n\n".join(f"• {e(r['change'])}\n{L['now']}: {e(r['after'])}\n{L['tr']}: {e(r['tr'])}" for r in R["rewrites"]))
    if R["dropped"]:
        q(L["dr"], "\n".join(f"• {e(d['note'] or d['text'][:90])}" for d in R["dropped"]))
    if R["gaps"]:
        q(L["gap"], "\n".join(f"• {e(g)}" for g in R["gaps"]))
    return "\n".join(out)


def chrome(cfg):
    p = (cfg.get("card") or {}).get("chrome")
    return p or next((shutil.which(x) for x in ("google-chrome", "chromium", "chromium-browser") if shutil.which(x)), None)


def slug(key):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", key or "job")[:80]


def build(cfg, path, agent_pdf=None):
    B, out, conf = cfg_cv(cfg)
    T = json.load(open(path, encoding="utf-8"))
    errs = check(B, T, conf)
    if errs:
        print("CHECK_FAILED"); print("\n".join(errs)); sys.exit(1)
    sl = slug(T.get("key"))
    hp, pdf, rj, md = (os.path.join(out, f"{sl}.{x}") for x in ("html", "pdf", "result.json", "md"))
    if agent_pdf:
        if not os.path.exists(agent_pdf):
            raise SystemExit(f"немає файлу {agent_pdf}")
        errs, warns = verify_pdf(B, T, agent_pdf)
        if errs:
            print("PDF_CHECK_FAILED"); print("\n".join(errs)); sys.exit(1)
        for w in warns:
            print("УВАГА", w)
        if os.path.abspath(agent_pdf) != os.path.abspath(pdf):
            shutil.copyfile(agent_pdf, pdf)
    else:
        ch = chrome(cfg)
        if not ch:
            raise SystemExit("Chrome/Chromium не знайдено: встановіть або вкажіть card.chrome у config.yaml")
        print("TEMPLATE: простий шаблон без фото й оформлення кандидата. Краще збери PDF сам і передай його другим аргументом")
        open(hp, "w", encoding="utf-8").write(render_html(B, T))
        if os.path.exists(pdf):
            os.remove(pdf)
        subprocess.run([ch, "--headless=new", "--no-sandbox", "--disable-gpu", "--no-pdf-header-footer",
                        f"--print-to-pdf={pdf}", "file://" + hp], capture_output=True, timeout=90)
        if not os.path.exists(pdf):
            print("PDF_FAILED"); sys.exit(1)
    R = result(B, T)
    json.dump(R, open(rj, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    open(md, "w", encoding="utf-8").write(report(R, conf.get("report_lang") or "uk"))
    store = Store(cfg)
    s = store.load()
    if T.get("key") in s["jobs"]:
        s["jobs"][T["key"]].update(cv_pdf=pdf, cv_result=rj)
        store.save(s)
    print(f"OK {pdf}\n{rj}\n{md}")
    return T, pdf, md, conf


def _tg(method, fields, files=None):
    tok = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not tok:
        raise SystemExit("вкажіть TELEGRAM_BOT_TOKEN і TELEGRAM_CHAT_ID у .env")
    b = uuid.uuid4().hex
    body = b"".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items() if v not in (None, ""))
    for k, (name, data) in (files or {}).items():
        body += f'--{b}\r\nContent-Disposition: form-data; name="{k}"; filename="{name}"\r\nContent-Type: application/pdf\r\n\r\n'.encode() + data + b"\r\n"
    body += f"--{b}--\r\n".encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/{method}", data=body,
                                 headers={"Content-Type": f"multipart/form-data; boundary={b}"})
    return json.load(urllib.request.urlopen(req, timeout=60))


def send(cfg, path, agent_pdf=None):
    T, pdf, md, conf = build(cfg, path, agent_pdf)
    rep = open(md, encoding="utf-8").read()
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    reply_to = Store(cfg).load()["jobs"].get(T.get("key"), {}).get("tg_message_id") or ""
    vis = len(H.unescape(re.sub(r"<[^>]+>", "", rep)))
    L = LBL.get(conf.get("report_lang") or "uk", LBL["uk"])
    cap = rep if vis <= 1024 else rep.split("\n")[0] + "\n" + L["more"]
    name = conf.get("file_name") or "CV.pdf"  # без назви компанії, як і у відгуку
    r = _tg("sendDocument", {"chat_id": chat, "caption": cap, "parse_mode": "HTML", "reply_to_message_id": reply_to,
                             "allow_sending_without_reply": "true"}, {"document": (name, open(pdf, "rb").read())})
    ok = r.get("ok")
    if ok and cap is not rep:
        ok = _tg("sendMessage", {"chat_id": chat, "text": rep[:4096], "parse_mode": "HTML",
                                 "reply_to_message_id": r["result"]["message_id"]}).get("ok")
    print("SENT" if ok else f"SEND_FAILED {r}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    cfg = load_config()
    if cmd == "facts":
        B, _, _ = cfg_cv(cfg)
        print("TITLES:"); [print(" -", t) for t in B.get("titles", [])]
        print("SKILLS:"); [print(f" - {g['group']}: {g['items']}") for g in B.get("skills", [])]
        print("EXPERIENCE:", {e["id"]: list(e.get("bullets", {})) for e in B.get("experience", [])})
        for k, v in facts(B).items():
            print(f"{k}: {v}")
    elif cmd == "check" and len(sys.argv) > 2:
        B, _, conf = cfg_cv(cfg)
        e = check(B, json.load(open(sys.argv[2], encoding="utf-8")), conf)
        print("OK" if not e else "CHECK_FAILED\n" + "\n".join(e)); sys.exit(1 if e else 0)
    elif cmd == "build" and len(sys.argv) > 2:
        build(cfg, *sys.argv[2:4])
    elif cmd == "send" and len(sys.argv) > 2:
        send(cfg, *sys.argv[2:4])
    else:
        sys.exit(__doc__)
