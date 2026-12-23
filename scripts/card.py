#!/usr/bin/env python3
"""Картка вакансії -> PNG + одне повідомлення в Telegram (фото + підпис із чернеткою відгуку).

  card.py send <card.json>     зрендерити і надіслати, зберегти чернетку, записати вердикт у jobs.json
  card.py render <card.json>   тільки PNG (друкує шлях), для перевірки

card.json (агент пише його після `jobs.py job <key>`):
{
 "key": "djinni:859729", "title": "...", "company": "...", "salary": "...", "format": "Remote, Ukraine",
 "experience": "2 years", "english": "B1", "verdict": "fit|maybe|no", "verdict_note": "...",
 "project": "1-2 речення про продукт", "requirements": ["..."], "nice": ["..."], "tasks": ["..."],
 "lang": "uk|en|ru"   мова ВАКАНСІЇ: усі тексти картки і чернетка цією мовою,
 "draft": "текст відгуку"   порожньо для "no",
 "draft_tr": "переклад чернетки мовою кандидата"   ОБОВ'ЯЗКОВО, якщо мова вакансії != card.reader_lang з config.yaml,
 "reader_lang": "uk"   мова кандидата (агент бере з card.reader_lang)
}
Підпис до фото <= 1024 видимих символів: інакше CAPTION_TOO_LONG, скороти draft і draft_tr.
Чернетка проходить draft_check.py: DRAFT_STYLE = перепиши за references/draft-style.md.
Змінні середовища: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID (див. .env.example). Шлях до Chrome/Chromium: config card.chrome.
"""
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import uuid

DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, DIR)
import draft_check  # noqa: E402
from common import Store, load_config  # noqa: E402

COLORS = {"fit": "#1f9d55", "maybe": "#d97706", "no": "#b91c1c"}
L = {
    "uk": {"verdict": {"fit": "Підходить", "maybe": "Під питанням", "no": "Не підходить"},
           "project": "Проєкт", "req": "Вимоги", "tasks": "Завдання", "nice": "Буде плюсом", "exp": "досвід {0}", "eng": "англ. {0}",
           "open": "Відкрити вакансію", "draft": "Чернетка відгуку:", "ok": "Відповідай «ок» на це повідомлення, і я надішлю відгук"},
    "ru": {"verdict": {"fit": "Подходит", "maybe": "Под вопросом", "no": "Не подходит"},
           "project": "Проект", "req": "Требования", "tasks": "Задачи", "nice": "Будет плюсом", "exp": "опыт {0}", "eng": "англ. {0}",
           "open": "Открыть вакансию", "draft": "Черновик отклика:", "ok": "Ответь «ок» на это сообщение, и я отправлю отклик"},
    "en": {"verdict": {"fit": "Good fit", "maybe": "Maybe", "no": "Not a fit"},
           "project": "Project", "req": "Requirements", "tasks": "Responsibilities", "nice": "Nice to have", "exp": "{0} experience",
           "eng": "English {0}", "open": "Open vacancy", "draft": "Draft reply:", "ok": "Reply \"ok\" to this message and I will send it"},
}
TR_LABEL = {"uk": "Переклад українською:", "ru": "Перевод на русский:", "en": "English translation:"}
SRC = {"dou": "DOU", "djinni": "Djinni", "telegram": "Telegram", "linkedin": "LinkedIn"}  # інші джерела: ключ як є


def lang_of(c):
    """Мова картки = мова вакансії: явний `lang`, інакше вгадується за текстом."""
    if c.get("lang") in L:
        return c["lang"]
    t = " ".join([c.get("title", ""), c.get("project", "")] + list(c.get("requirements") or []) + list(c.get("tasks") or []))
    cyr = len(re.findall(r"[а-яёіїєґ]", t, re.I))
    if cyr < len(re.findall(r"[a-z]", t, re.I)) * 0.3:
        return "en"
    return "uk" if re.search(r"[іїєґ]", t, re.I) else "ru"


def esc(s):
    return html.escape(str(s or ""))


def chrome_path(cfg):
    p = (cfg.get("card") or {}).get("chrome")
    return p or next((shutil.which(x) for x in ("google-chrome", "chromium", "chromium-browser") if shutil.which(x)), None)


def render(cfg, c):
    col = COLORS.get(c.get("verdict"), "#475569")
    T = L[lang_of(c)]
    ul = lambda items: "".join(f"<li>{esc(i)}</li>" for i in (items or [])[:7])  # noqa: E731
    chips = " ".join(f'<span class="chip">{esc(x)}</span>' for x in
                     [c.get("salary"), c.get("format"), c.get("experience") and T["exp"].format(c["experience"]),
                      c.get("english") and T["eng"].format(c["english"])] if x)
    src = SRC.get(c["key"].split(":")[0], c["key"].split(":")[0])
    sec = lambda t, body: f'<div class="sec"><h3>{t}</h3>{body}</div>' if body else ""  # noqa: E731
    page = f"""<!doctype html><html><head><meta charset="utf-8"><style>
    body{{margin:0;background:#eef2f7;font-family:'Noto Sans','DejaVu Sans',sans-serif;}}
    .card{{box-sizing:border-box;width:860px;margin:20px;background:#fff;border-radius:22px;padding:34px 38px;box-shadow:0 4px 18px #0001}}
    .top{{display:flex;justify-content:space-between;align-items:center;color:#64748b;font-size:20px}}
    .badge{{background:{col};color:#fff;border-radius:999px;padding:7px 18px;font-size:20px;font-weight:700}}
    h1{{font-size:38px;line-height:1.2;margin:16px 0 6px;color:#0f172a}}
    h2{{font-size:26px;margin:0 0 16px;color:#334155;font-weight:600}}
    .chip{{display:inline-block;background:#f1f5f9;border-radius:10px;padding:6px 13px;margin:0 8px 8px 0;font-size:20px;color:#0f172a}}
    .note{{border-left:5px solid {col};padding:8px 14px;margin:12px 0 4px;font-size:21px;color:#334155;background:#f8fafc}}
    .sec h3{{font-size:21px;text-transform:uppercase;letter-spacing:.05em;color:#64748b;margin:22px 0 8px}}
    .sec p,.sec li{{font-size:23px;line-height:1.4;color:#0f172a}} .sec ul{{margin:0;padding-left:26px}} .sec li{{margin:3px 0}}
    </style></head><body><div class="card">
    <div class="top"><span>{esc(src)}</span><span class="badge">{esc(T["verdict"].get(c.get("verdict", ""), c.get("verdict", "")))}</span></div>
    <h1>{esc(c["title"])}</h1><h2>{esc(c.get("company"))}</h2><div>{chips}</div>
    {f'<div class="note">{esc(c.get("verdict_note"))}</div>' if c.get("verdict_note") else ""}
    {sec(T["project"], f"<p>{esc(c.get('project'))}</p>" if c.get("project") else "")}
    {sec(T["req"], f"<ul>{ul(c.get('requirements'))}</ul>" if c.get("requirements") else "")}
    {sec(T["tasks"], f"<ul>{ul(c.get('tasks'))}</ul>" if c.get("tasks") else "")}
    {sec(T["nice"], f"<ul>{ul(c.get('nice'))}</ul>" if c.get("nice") else "")}
    </div></body></html>"""
    chrome = chrome_path(cfg)
    if not chrome:
        raise SystemExit("Chrome/Chromium не знайдено: встановіть його або вкажіть card.chrome у config.yaml")
    tmp = tempfile.mkdtemp()
    hp, raw = os.path.join(tmp, "c.html"), os.path.join(tmp, "raw.png")
    png = os.path.join(cfg["data_dir"], "cards", c["key"].replace(":", "_") + ".png")
    os.makedirs(os.path.dirname(png), exist_ok=True)
    open(hp, "w", encoding="utf-8").write(page)
    subprocess.run([chrome, "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
                    "--force-device-scale-factor=1.5", f"--screenshot={raw}", "--window-size=900,2400", "file://" + hp],
                   capture_output=True, timeout=60)
    from PIL import Image  # обрізати порожній фон під карткою
    im = Image.open(raw).convert("RGB")
    bg, (w, h) = im.getpixel((5, 5)), im.size
    bottom = h
    for y in range(h - 1, 0, -4):
        row = im.crop((0, y, w, y + 1)).getcolors(10000)
        if not (len(row) == 1 and row[0][1] == bg):
            bottom = min(h, y + 30)
            break
    im.crop((0, 0, w, bottom)).save(png)
    return png


def caption(c, url):
    T = L[lang_of(c)]
    lines = [f"<b>{esc(c['title'])}</b>\n{esc(c.get('company'))}"]
    meta = " · ".join(x for x in [c.get("salary"), c.get("format")] if x)
    if meta:
        lines.append(esc(meta))
    lines.append(f'<a href="{esc(url)}">{T["open"]}</a> · <code>{esc(c["key"])}</code>')
    d, tr = (c.get("draft") or "").strip(), (c.get("draft_tr") or "").strip()
    if d:
        lines.append(f"\n{T['draft']}\n<blockquote expandable>{esc(d)}</blockquote>")
        if tr:  # переклад чернетки мовою кандидата, якщо вакансія іншою мовою
            lines.append(f"{TR_LABEL.get(c.get('reader_lang') or '', 'Переклад:')}\n<blockquote expandable>{esc(tr)}</blockquote>")
        lines.append(T["ok"])
    cap = "\n".join(lines)
    if visible_len(cap) > 1024:  # ліміт підпису до фото в Telegram; обрізати HTML не можна, теги зламаються
        cap = "\n".join(lines[:-1])
    if visible_len(cap) > 1024:
        raise SystemExit(f"CAPTION_TOO_LONG: {visible_len(cap)} > 1024. Скороти draft і draft_tr (приблизно по 400 символів)")
    return cap


def visible_len(h):
    return len(html.unescape(re.sub(r"<[^>]+>", "", h)))


def send(cfg, c):
    reader = (cfg.get("card") or {}).get("reader_lang")
    if reader and c.get("draft") and lang_of(c) != reader and not c.get("draft_tr"):
        raise SystemExit(f"DRAFT_TR_REQUIRED: вакансія {lang_of(c)}, кандидат читає {reader}: додай draft_tr (переклад чернетки)")
    c.setdefault("reader_lang", reader)
    store = Store(cfg)
    s = store.load()
    url = s["jobs"][c["key"]]["url"]
    if c.get("draft"):
        d = os.path.join(cfg["data_dir"], "drafts")
        os.makedirs(d, exist_ok=True)
        draft_check.require(c["draft"], d, c["key"].replace(":", "_") + ".txt")
        open(os.path.join(d, c["key"].replace(":", "_") + ".txt"), "w", encoding="utf-8").write(c["draft"].strip())
    png = render(cfg, c)
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not tok or not chat:
        raise SystemExit("вкажіть TELEGRAM_BOT_TOKEN і TELEGRAM_CHAT_ID у .env")
    b = uuid.uuid4().hex
    body = b""
    for k, v in {"chat_id": chat, "caption": caption(c, url), "parse_mode": "HTML"}.items():
        body += f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    body += f'--{b}\r\nContent-Disposition: form-data; name="photo"; filename="card.png"\r\nContent-Type: image/png\r\n\r\n'.encode()
    body += open(png, "rb").read() + f"\r\n--{b}--\r\n".encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{tok}/sendPhoto", data=body,
                                 headers={"Content-Type": f"multipart/form-data; boundary={b}"})
    r = json.load(urllib.request.urlopen(req, timeout=60))
    print(f"sent={r.get('ok')} message_id={r.get('result', {}).get('message_id')} png={png}")
    if r.get("ok"):
        cd = os.path.join(cfg["data_dir"], "cards")
        json.dump(c, open(os.path.join(cd, c["key"].replace(":", "_") + ".json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        s = store.load()
        rec = s["jobs"][c["key"]]
        rec.update(verdict=c.get("verdict", ""), note=c.get("verdict_note", ""), lang=lang_of(c),
                   tg_message_id=r["result"]["message_id"])
        if rec["status"] == "new":
            rec["status"] = "notified"
        store.save(s)


if __name__ == "__main__":
    if len(sys.argv) < 3 or sys.argv[1] not in ("send", "render"):
        sys.exit(__doc__)
    cfg = load_config()
    card = json.load(open(sys.argv[2], encoding="utf-8"))
    print(render(cfg, card)) if sys.argv[1] == "render" else send(cfg, card)
