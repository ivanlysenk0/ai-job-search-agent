# AI-агент для пошуку роботи

Скіл і скрипти, з якими AI-агент сам шукає вакансії замість вас. Кожні 15 хвилин він перевіряє джерела, відкидає дублі та те, що явно не підходить, читає нові вакансії й порівнює їх з вашим профілем. Якщо вакансія підходить, у Telegram приходить картка: коротко про проєкт, вимоги, оцінка і готовий чорновик відгуку. Ви відповідаєте «ок», і агент відправляє відгук (на Djinni). Без вашого «ок» агент нікуди не відгукується.

Агент також стежить, чи вакансію закрили, і повідомляє про це. Усе зберігається в одному JSON-файлі, тож дашборд можна зібрати будь-де: у веб-інтерфейсі агента, у Notion, у простій HTML-сторінці.

## Для кого

- Для тих, хто шукає роботу в IT і втомився щодня гортати Djinni, DOU і канали.
- Для тих, у кого вже є AI-агент з доступом до терміналу і планувальником (Claude Code, Codex, Hermes, OpenClaw або подібний) і хто хоче дати йому реальну корисну роботу.

Приклад у конфігу налаштований на QA та AI-автоматизацію в Україні, але ролі, рівні й локації змінюються регулярними виразами в `config.yaml`.

## Що потрібно

- Агент, який уміє запускати команди в терміналі й має планувальник (cron, scheduled tasks).
- Python 3.9+.
- Telegram-бот (створюється через @BotFather) і ваш chat id.
- Google Chrome або Chromium для рендеру карток.
- За бажанням: акаунт Djinni (для стрічки «Для мене» і відгуків), Telegram API id/hash (для читання каналів).

## Встановлення

1. Клонуйте репозиторій і встановіть залежності:
   ```
   git clone https://github.com/ivanlysenk0/ai-job-search-agent.git
   cd ai-job-search-agent
   pip install -r requirements.txt
   ```
2. Скопіюйте шаблони:
   ```
   cp config.example.yaml config.yaml
   cp .env.example .env
   cp profile.example.md profile.md
   ```
3. Заповніть `.env`: токен бота і chat id. Щоб дізнатися chat id, напишіть боту будь-що і відкрийте `https://api.telegram.org/bot<TOKEN>/getUpdates`.
4. Заповніть `profile.md`: досвід, навички, очікування, що підходить і що ні. Агент пише відгуки тільки з фактів цього файлу.
5. У `config.yaml` увімкніть потрібні джерела і підправте фільтри.
6. Перевірте запуск без жодних логінів:
   ```
   python3 scripts/jobs.py scan --only openai,anthropic
   python3 scripts/jobs.py list
   ```
   Перший прогін OpenAI і Anthropic позначає все, що вже висить на сайті, як `filtered` (базова лінія). Далі приходитимуть тільки нові.
7. Підключіть скіл до агента: покладіть папку репозиторію туди, де ваш агент шукає скіли (наприклад `~/.claude/skills/ai-job-search-agent/` для Claude Code), або просто скажіть агенту прочитати `SKILL.md`.
8. Створіть у планувальнику агента задачу раз на 15 хвилин: «Виконай скіл ai-job-search-agent: scheduled run». Агент запускає `jobs.py scan`, оцінює нові вакансії і надсилає картки.

### Cookies Djinni

Скрипт не логіниться сам і не зберігає пароль. Він використовує cookies вашої сесії:

1. Увійдіть на djinni.co у звичайному браузері.
2. Експортуйте cookies домену djinni.co у JSON (розширення на кшталт Cookie-Editor, кнопка Export -> JSON). Потрібен масив об'єктів з полями `name` і `value`, серед них мають бути `sessionid` і `csrftoken`.
3. Збережіть файл як `secrets/djinni_cookies.json` (шлях змінюється в `config.yaml`). Папка `secrets/` вже в `.gitignore`.
4. Перевірка: `python3 scripts/djinni.py check` має вивести `OK`.

Сесія живе кілька тижнів. Коли вона злетить, скан виведе `SESSION_EXPIRED djinni`, і агент попросить оновити cookies.

### Telegram-канали

1. Отримайте `api_id` і `api_hash` на https://my.telegram.org, впишіть у `.env` як `TG_API_ID` і `TG_API_HASH`.
2. `pip install telethon`, потім один раз `python3 scripts/tg_scan.py --login` (код прийде в Telegram). З'явиться файл сесії в `secrets/`.
3. Додайте канали в `config.yaml` (`sources.telegram.channels`). Парсер `generic` для каналів, де один пост це одна вакансія, `digest` для дайджестів з багатьма вакансіями в пості.

Файл `.session` дає повний доступ до вашого Telegram. Тримайте його тільки на своєму сервері.

## Джерела

| Джерело | Як | Логін |
|---|---|---|
| Djinni | стрічка «Для мене» + повнотекстовий пошук за ключами | cookies |
| DOU | RSS категорії + сторінки компаній | ні, але див. обмеження |
| OpenAI | відкритий Ashby API | ні |
| Anthropic | відкритий Greenhouse API | ні |
| NVIDIA | Workday API, фільтр за локацією | ні |
| mono | відкритий API talents.fintech-it.group | ні |
| Telegram-канали | Telethon, сесія користувача, тільки читання | так |
| Обрані компанії | їхня сторінка на DOU + пошук на Djinni за назвою | як у DOU/Djinni |

Дублі відсіюються за ключем джерела, за посиланням (Telegram-пост з посиланням на вже відому вакансію Djinni/DOU) і за парою «назва + компанія».

## Обмеження

- DOU стоїть за Cloudflare. З IP дата-центрів запити часто отримують 403. Варіант: `sources.dou.proxy.mode: ssh` і хост з домашнім IP (наприклад ваш ноутбук, доступний по ssh), тоді curl виконується там.
- Сайти EPAM і SoftServe закриті антиботами, тому їхні вакансії беруться через DOU і Djinni.
- LinkedIn не парситься навмисно: це реальний ризик бану акаунта. Вакансії з LinkedIn можна отримувати через Telegram-дайджести.
- Автоматичний відгук працює тільки на Djinni. На DOU, сайтах компаній і в Telegram агент дає посилання, відгукуєтеся ви самі.
- Агент не відгукується без вашого «ок». Це правило в `SKILL.md`, і його не варто прибирати.
- Оцінка вакансій робиться моделлю, тож вона іноді помиляється. Для цього в картці є вердикт «під питанням».
- Верстка сайтів змінюється. Якщо джерело зламалось, помилка з'явиться в `jobs.json -> meta.<source>_err`, інші джерела працюють далі.

## Безпека

- Не комітьте `.env`, `config.yaml`, `profile.md`, `secrets/`, `data/`, cookies і `.session`. Усе це вже в `.gitignore`, перевіряйте `git status` перед push.
- Cookies Djinni і сесія Telegram дорівнюють доступу до ваших акаунтів. Не пересилайте їх у чати і не давайте агенту відправляти їх кудись.
- Бот надсилає картки тільки в `TELEGRAM_CHAT_ID`. Якщо це група, додавайте туди тільки себе.

## Файли

```
SKILL.md                 інструкція для агента (формат Agent Skills)
scripts/jobs.py          сканери, дедуп, статуси, закриття, відгук
scripts/djinni.py        клієнт Djinni за cookies
scripts/card.py          PNG-картка + повідомлення в Telegram мовою вакансії
scripts/tg_scan.py       читання Telegram-каналів
scripts/common.py        конфіг, сховище, HTTP
config.example.yaml      джерела, фільтри, компанії, проксі для DOU
.env.example             токен бота, chat id, Telegram API
profile.example.md       шаблон профілю кандидата
examples/                приклад картки і експорт для дашборду
```

Корисні команди: `python3 scripts/jobs.py --help`, `jobs.py list --json` (усе сховище для дашборду), `jobs.py list --json | python3 examples/dashboard_summary.py` (короткий фід).

## English

An agent skill plus Python scripts that turn any terminal-capable AI agent (Claude Code, Codex, Hermes, OpenClaw) into a job search assistant. Every 15 minutes it scans Djinni, DOU, OpenAI, Anthropic, NVIDIA, mono and Telegram channels, drops duplicates and obvious mismatches, assesses new vacancies against your `profile.md` and sends a Telegram card with a reply draft in the language of the vacancy. Reply "ok" and it applies on Djinni. It never applies without your approval. Setup: copy `config.example.yaml`, `.env.example`, `profile.example.md`, run `python3 scripts/jobs.py scan --only openai,anthropic`, then point your agent at `SKILL.md` and schedule it every 15 minutes. LinkedIn is not scraped on purpose (account ban risk). Never commit cookies, tokens or session files.

## Ліцензія

MIT, див. [LICENSE](LICENSE).

Автор: Ivan Lysenko
