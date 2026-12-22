---
name: ai-job-search-agent
description: Use when running an automated job search for a person - scan job boards every 15 minutes, dedupe, assess each new vacancy against profile.md, send a Telegram card with a reply draft, and apply on Djinni only after the human replies "ok".
---

# AI job search agent

The agent searches vacancies for one person (the candidate), filters and deduplicates them,
assesses every new one against `profile.md`, sends a card with a reply draft to Telegram and
applies only after the candidate explicitly approves.

All paths below are relative to the folder with this SKILL.md.

## Setup check (first run)

1. `pip install -r requirements.txt` (plus `telethon` if Telegram channels are enabled).
2. `config.yaml` exists (copy of `config.example.yaml`), `.env` exists (copy of `.env.example`) with `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.
3. `profile.md` exists (copy of `profile.example.md`, filled in by the candidate). If it is missing, ask the candidate for it. Never invent profile facts.
4. Test: `python3 scripts/jobs.py scan --only openai,anthropic` must finish without a traceback.
5. Schedule the monitor (see below). Ask the candidate for the hours when cards are welcome.

## Scheduled run (every 15 minutes)

```
python3 scripts/jobs.py scan
```

Output lines (stable, safe to parse):
- `NEW <key> <url> :: title | company | salary | place` - new vacancy that passed the prefilter
- `CLOSED <key> <url> :: title | company | applied|not applied` - vacancy disappeared (2 checks in a row)
- `SESSION_EXPIRED <source>: ...` - tell the candidate what to refresh (Djinni cookies, Telegram session)
- empty output = nothing to do. If the scheduler supports it, do not wake the model on empty output.

For every `NEW` key in the same run:
1. `python3 scripts/jobs.py job <key>` - full text. `ALREADY_APPLIED` -> `jobs.py mark-applied <key>`, skip.
2. Assess against `profile.md`: verdict `fit`, `maybe` or `no`, plus one sentence why (`verdict_note`).
3. `no` -> `python3 scripts/jobs.py assess <key> no "<reason>"`; collect into one summary line, no card.
4. `fit` / `maybe` -> write `card.json` (format: `examples/card.example.json`) and run
   `python3 scripts/card.py send card.json`. This sends the PNG card with the draft in the caption,
   saves the draft to `data/drafts/<source>_<id>.txt` and sets status `notified`.

For every `CLOSED` key: tell the candidate in one line, then `python3 scripts/jobs.py ack-closed <key>`.

Every NEW key must get a verdict in the same run. Unassessed `new` records pile up and look like noise.

## Card rules

- Language of the card, the note and the draft = language the vacancy is published in. Set `"lang"` (`uk`, `en`, `ru`).
- `verdict` is always one of `fit|maybe|no` (canonical key), card.py translates the badge.
- Draft: one paragraph, 300-600 characters, no headings, only facts from `profile.md`, addressed to this specific vacancy.
- One vacancy = one message (photo + caption). Caption limit is 1024 characters, keep the draft short.

## Candidate replies in the chat

- "ok" as a reply to a card: take the key from the caption (`<code>source:id</code>`), then
  `python3 scripts/jobs.py apply <key> data/drafts/<source>_<id>.txt [salary_usd]`.
  Success only if the output has `verified_applied=True` (or `ALREADY_APPLIED`). Otherwise say it failed.
  `CV: none` means no CV was attached: tell the candidate.
- "ok all": apply to all cards of the last batch (`jobs.py list --status notified`) that have a draft.
- Edits to the text: rewrite the draft file, show it, apply after the next "ok".
- `NOT_SUPPORTED` (DOU, company sites, Telegram): send the link, the candidate applies manually, then `jobs.py mark-applied <key>`.
- "not interested" -> `jobs.py skip <key>`. "I applied myself" -> `jobs.py mark-applied <key>`.

## Hard rules

- Never apply without an explicit "ok" from the candidate for that vacancy (or "ok all" for the batch).
- Never invent experience, skills or numbers in drafts.
- Never send cookies, tokens or session files anywhere, never commit them.
- Do not scrape LinkedIn: high ban risk for the candidate's account. LinkedIn vacancies can come through Telegram digest channels.
- Keep the scan interval at 15 minutes or more. NVIDIA and DOU rate-limit aggressive clients.

## Dashboard

`python3 scripts/jobs.py list --json` dumps the whole storage. `examples/dashboard_summary.py` shows
a compact feed (fit/maybe, applied, closed, source health) that any web page or agent UI can render.

## Troubleshooting

- `djinni_err` / `SESSION_EXPIRED djinni`: cookies expired, re-export them (README).
- `dou_err ... http 403`: Cloudflare blocks the server IP, set `sources.dou.proxy.mode: ssh` with a host on a home IP.
- `nvidia_err ... 429`: too many requests, wait; do not run scans back to back.
- Errors of each source are in `jobs.json -> meta.<source>_err`; one failing source does not stop the others.
