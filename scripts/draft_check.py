#!/usr/bin/env python3
"""Перевірка чернетки відгуку на шаблонність і типові ознаки AI-тексту.

  draft_check.py <чернетка.txt> [папка з іншими чернетками]

Папка за замовчуванням - та, де лежить файл. Вивід: `OK` або `DRAFT_STYLE` зі списком, що переписати (код 1).
Ловить: довгі тире, штампи (uk/en/ru), початок або фінал як в інших чернетках, переліки інструментів,
речення, що всі починаються з «я» / "I". Не ловить вигадані факти і не гарантує, що текст не впізнають як AI:
правила змісту в references/draft-style.md.
"""
import difflib
import glob
import os
import re
import sys

RECENT = 20  # з якою кількістю останніх чернеток порівнювати

CLICHES = [
    # en
    r"i['’]?(?:d| would) be (?:glad|happy|thrilled|excited|delighted) to", r"would be glad to", r"happy to (?:discuss|share|talk)",
    r"look(?:ing)? forward to", r"i am (?:excited|thrilled|writing to)", r"i['’]m (?:excited|thrilled|writing to)",
    r"proven track record", r"strong background", r"passionate about", r"perfect (?:fit|match)", r"great (?:fit|match)",
    r"aligns? (?:well |perfectly )?with", r"leverag\w+", r"results?-driven", r"seamless\w*", r"cutting-edge",
    r"with \d+\+? years (?:of experience )?in",
    # uk
    r"буду рад(?:ий|а)", r"із задоволенням", r"з радістю", r"цікавить позиція", r"відгукуюсь на вакансію",
    r"маю \d+\+? рок\w+ досвіду", r"з досвідом \d+\+? рок\w+", r"ідеально підхо\w+", r"обговорити деталі", r"багатий досвід",
    # ru
    r"буду рад(?:а)?\b", r"с удовольствием", r"интересует позиция", r"откликаюсь на вакансию",
    r"имею \d+\+? \w+ опыта", r"с опытом \d+\+? лет", r"идеально подхо\w+", r"обсудить детали", r"богатый опыт",
]
GREETING = re.compile(r"^(?:hi|hello|dear|вітаю|добрий день|доброго дня|привіт|здравствуйте|добрый день|привет)\b[^.!?\n]{0,40}[.!,]\s*", re.I)
NAME = re.compile(r"^(?:my name is|i['’]m|i am|мене звати|меня зовут)\s+\w+(?:\s+\w+)?[.!]\s*", re.I)


def sentences(t):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", t.strip()) if s.strip()]


def body(t):
    """Текст без вітання та імені: вони можуть повторюватись."""
    return NAME.sub("", GREETING.sub("", t.strip(), count=1), count=1)


def norm(s):
    return re.sub(r"[^\w ]+", "", s.lower()).strip()


def similar(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return False
    return a.split()[:5] == b.split()[:5] or difflib.SequenceMatcher(None, a, b, autojunk=False).ratio() > 0.72


def check(text, others=()):
    """Список зауважень; порожній = можна надсилати."""
    text, out = text.strip(), []
    if re.search(r"[\u2013\u2014]", text):
        out.append("довге тире: заміни комою, крапкою чи двокрапкою")
    for p in CLICHES:
        m = re.search(r"(?<!\w)" + p, text, re.I)
        if m:
            out.append(f"штамп «{m.group(0)}»: прибери або скажи конкретно")
    m = re.search(r"(?:[^\s,.:;()]+(?:\s[^\s,.:;()]+){0,3},\s+){3,}", text)
    if m:
        out.append(f"перелік «{m.group(0).strip()[:70]}...»: лиши 1-2 інструменти й покажи, що ними зроблено")
    ss = sentences(body(text))
    if len(ss) >= 4:
        me = sum(bool(re.match(r"(?:i|я)\b", s, re.I)) for s in ss)
        if me / len(ss) > 0.7:
            out.append(f"{me} з {len(ss)} речень починаються з «я» / \"I\": зміни побудову")
    for o in others:
        os_ = sentences(body(o))
        if not ss or not os_:
            continue
        if similar(ss[0], os_[0]):
            out.append(f"початок як в іншій чернетці: «{os_[0][:80]}»")
            break
    for o in others:
        os_ = sentences(body(o))
        if len(ss) > 1 and len(os_) > 1 and similar(ss[-1], os_[-1]):
            out.append(f"фінал як в іншій чернетці: «{os_[-1][:80]}»")
            break
    return out


def recent_drafts(folder, skip):
    """Останні чернетки з папки, крім файлу skip."""
    fs = [f for f in glob.glob(os.path.join(folder, "*.txt")) if os.path.basename(f) != os.path.basename(skip)]
    fs.sort(key=os.path.getmtime, reverse=True)
    return [open(f, encoding="utf-8").read() for f in fs[:RECENT]]


def require(text, folder, own_name):
    """Для card.py: зупинити надсилання, якщо чернетка шаблонна."""
    bad = check(text, recent_drafts(folder, own_name))
    if bad:
        raise SystemExit("DRAFT_STYLE: перепиши чернетку\n- " + "\n- ".join(bad))


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        sys.exit(__doc__)
    path = sys.argv[1]
    require(open(path, encoding="utf-8").read(), sys.argv[2] if len(sys.argv) > 2 else os.path.dirname(os.path.abspath(path)), path)
    print("OK")
