#!/usr/bin/env python3
"""Vacancies from Telegram channels via a user session (Telethon, read only).

  python tg_scan.py           print JSON list of new items after prefilter (called by jobs.py scan)
  python tg_scan.py --login   one-time interactive login, creates the .session file

Needs: pip install telethon; TG_API_ID / TG_API_HASH from https://my.telegram.org in .env;
channels in config.yaml (sources.telegram.channels). State: data/tg_state.json (last message id per channel).
First run per channel takes only the last 24 hours.

Parsers:
  generic - one post = one vacancy; the first line is the title; posts tagged as CVs are skipped
  digest  - digest posts: header "<Country> · <Level> — N", then items "• Title" + indented meta line
"""
import asyncio
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, DIR)
from common import load_config, resolve  # noqa: E402


def build_filters(cfg):
    f = cfg.get("filters") or {}
    rx = lambda k, d: re.compile(f.get(k) or d, re.I)  # noqa: E731
    return {"role": rx("role_regex", r"\bqa\b"), "ai": rx("ai_role_regex", r"\bai\b"),
            "skip": rx("skip_regex", r"\bsenior\b"), "off": rx("off_topic_regex", r"marketing")}


def title_ok(F, t):
    return bool(F["role"].search(t) or F["ai"].search(t)) and not F["off"].search(t) and not F["skip"].search(t)


def digest_items(m, F, ch):
    t = m.message or ""
    lines = t.split("\n")
    head = lines[0] if lines else ""
    hm = re.search(r"([A-Za-z][A-Za-z ]+?) · ([A-Za-z ]+?) [—-] \d+", head)
    if not hm:
        return []
    country, level = hm.group(1).strip(), hm.group(2).strip()
    countries = ch.get("countries") or []
    levels = ch.get("levels") or []
    urls = [e.url for e in (m.entities or []) if getattr(e, "url", None)]
    items, cur = [], None
    for ln in lines[1:]:
        if ln.startswith("• "):
            cur = {"title": ln[2:].strip(), "meta": ""}
            items.append(cur)
        elif cur is not None and ln.startswith("   "):
            cur["meta"] = (cur["meta"] + " " + ln.strip()).strip()
    out = []
    for i, it in enumerate(items):
        if countries and country not in countries:
            continue
        if levels and level not in levels:
            continue
        if not title_ok(F, it["title"]):
            continue
        parts = [p.strip() for p in it["meta"].split("·")]
        out.append({"n": i, "title": it["title"], "company": parts[0] if len(parts) > 1 else "",
                    "place": f"{country}, {it['meta']}", "url": urls[i] if i < len(urls) else "",
                    "text": head + "\n" + it["title"] + "\n" + it["meta"]})
    return out


def generic_items(m, F, ch):
    t = m.message or ""
    if re.search(r"#candidate|#cv\b|#resume|шукаю роботу|ищу работу", t, re.I):
        return []
    first = next((l for l in t.split("\n") if l.strip()), "")
    if not re.search(ch.get("vacancy_regex") or r"#vacanc|#job|#hiring|шукаємо|вакансі|hiring|looking for", t, re.I):
        return []
    if not title_ok(F, first):
        return []
    title = re.sub(r"^[^\wА-Яа-яІіЇїЄєҐґ]+", "", first).strip()[:120]
    urls = [e.url for e in (m.entities or []) if getattr(e, "url", None)] + re.findall(r"https?://\S+", t)
    return [{"n": 0, "title": title, "company": "", "place": "", "url": urls[0] if urls else "", "text": t[:3000]}]


async def main(login=False):
    from telethon import TelegramClient
    cfg = load_config()
    tg = (cfg.get("sources") or {}).get("telegram") or {}
    api_id, api_hash = os.environ.get("TG_API_ID"), os.environ.get("TG_API_HASH")
    if not api_id or not api_hash:
        print(json.dumps({"error": "TG_API_ID / TG_API_HASH not set"}))
        return
    session = resolve(cfg, tg.get("session_file", "secrets/telegram"))
    os.makedirs(os.path.dirname(session), exist_ok=True)
    c = TelegramClient(session, int(api_id), api_hash)
    if login:
        await c.start()
        print("logged in, session saved:", session + ".session")
        await c.disconnect()
        return
    await c.connect()
    if not await c.is_user_authorized():
        print(json.dumps({"error": "SESSION_EXPIRED"}))
        return
    F = build_filters(cfg)
    state_path = os.path.join(cfg["data_dir"], "tg_state.json")
    st = json.load(open(state_path)) if os.path.exists(state_path) else {}
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    found = []
    for ch in tg.get("channels") or []:
        ref = ch["id"]
        name = ch.get("name") or str(ref)
        parse = digest_items if ch.get("parser") == "digest" else generic_items
        ent = await c.get_entity(ref)
        last = st.get(str(ref))
        top = last or 0
        async for m in c.iter_messages(ent, limit=300, **({"min_id": last} if last else {})):
            top = max(top, m.id)
            if not last and m.date < since:
                break
            for it in parse(m, F, ch):
                user = getattr(ent, "username", None)
                it.update(channel=name, msg_id=m.id,
                          link=f"https://t.me/{user}/{m.id}" if user else f"https://t.me/c/{str(ent.id)}/{m.id}")
                it["key"] = f"tg:{name}:{m.id}:{it['n']}"
                found.append(it)
        st[str(ref)] = top
    await c.disconnect()
    json.dump(st, open(state_path, "w"))
    print(json.dumps(found, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main(login="--login" in sys.argv))
