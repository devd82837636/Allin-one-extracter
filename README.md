# BatchX — batch → txt → files

A Telegram bot that does two jobs, in both directions:

1. **Link in → txt out.** You paste a coaching batch link (KGS / PE / APPX / any public page).
   The bot reads the batch and sends back a `.txt` where **every video and every PDF is its own line**.
2. **txt in → files out.** You send that `.txt` back to the bot and it uploads the real videos
   and PDFs to you **one by one, in order, in series**.

Multiple users, but every switch, quota and permission lives in the admin's hands.

---

## Features

- **Three ways to get in**, per coaching platform:
  - `token` — paste an access/bearer token
  - `login` — username/email/phone + password, the bot logs in and caches the token
  - `cookie` — paste a cookie string (sites that use session cookies instead of tokens)
  - plus **no-login mode**: any public batch/page link is scraped with zero setup
- **Pluggable adapters** — one small JSON recipe per site (`app/adapters/recipes/*.json`).
  Adding a new coaching app never touches the code.
- **Universal reader (no recipe needed)** — for any site it has never seen, the bot reads the
  page, then the JSON behind it (common `/api/v1/batch/<id>`, `/api/v1/courses/<id>/content`
  shapes, plus every endpoint it can find in inline scripts), and harvests every video and
  document URL in the response with its title. Unknown coaching app → paste the link, done.
- **One-command recipe builder** — send `/learn` a cURL command or a `.har` capture from the
  app; the bot finds the request that carries the files, detects the auth header, the batch id
  position and the item/title/video/pdf keys, then writes a ready recipe to `data/recipes/`.
- **Big files are split, not skipped** — anything above the upload cap is downloaded, cut into
  ordered parts (stream copy when keyframes allow, otherwise a fast re-encode) and sent as
  `part 1/4, 2/4, …`. Long-GOP, high-bitrate and VFR files included.
- **DRM detected early** — Widevine/PlayReady lessons are reported with their link instead of
  failing inside ffmpeg.
- **Structured txt export** — kind / index / subject / chapter / title + URL, machine-readable,
  and readable by the bot again (round-trip safe, unit tested).
- **Series sender** — downloads each item (HLS `.m3u8` is remuxed to `.mp4` with ffmpeg),
  uploads it, moves to the next; `/stop` pauses, `/resume` continues from the exact file.
- **Admin control** — approve/ban users, per-user daily quotas, global limits, upload size cap,
  public-mode on/off, series on/off, auto-send on/off, admins-only mode, broadcast, event log.
- **Encrypted credentials** — tokens/passwords sit in SQLite encrypted with a Fernet key in
  `data/secret.key` (chmod 600, auto-generated on first run).
- **Quotas** — per-user daily extractions and per-user daily file sends, reset every UTC day.
- SQLite + aiosqlite, aiogram 3, no external services.

---

## Quick start

### 1. Bot token + your Telegram id

1. Talk to **@BotFather** → `/newbot` → copy the token.
2. Start this bot, send `/myid`, copy the number it replies with.

### 2. Configure

```bash
cp .env.example .env
$EDITOR .env            # BOT_TOKEN=...   ADMIN_IDS=your_numeric_id
```

### 3. Run

Docker (recommended — ships with ffmpeg):

```bash
docker compose up -d --build
docker compose logs -f
```

or plain Python 3.10+:

```bash
./run.sh                # creates .venv, installs deps, starts the bot
```

ffmpeg must be on PATH if you want `.m3u8` batches remuxed into mp4 files
(`apt install ffmpeg`). Without it, HLS items are still listed in the txt, they just
can't be turned into a file.

### 4. First 30 seconds

- `/start` → the flow card.
- Paste a public link → you get the txt back.
- Send that txt back → confirm → files arrive one by one.
- `/admin` → approve users, set limits.

New users land in `pending` until you approve them (turn this off in `/admin → Settings`).

---

## The txt format

```
#BATCHX 1
#title: Physics — Batch X
#adapter: pe
#source: https://site.example.com/batch?batch_id=77
#created: 2026-12-16T08:00:00Z
#count: 3
#videos: 2
#pdfs: 1
#---
[VIDEO][001][Physics][Kinematics] Kinematics L1
https://cdn.example.com/1.m3u8

[PDF][002][Physics][Kinematics] Kinematics notes
https://cdn.example.com/1.pdf

[VIDEO][003][Chemistry] Thermo doubt #2
https://cdn.example.com/2.mp4
```

Each item is exactly two lines: a bracketed header and its URL. The bot parses this back
into the same structure, which is what makes the reverse direction work.

It also accepts **hand-made lists**, so you can feed it anything:

```
1. Motion L1
https://example.com/motion1.mp4
https://example.com/motion1.pdf
```

---

## Commands

| Command | What it does |
|---|---|
| `/start` | flow card + menu |
| `/help` | full instructions |
| `/extract <link>` | extract a batch (or just paste the link) |
| `/token <site> <token>` | save a bearer token |
| `/login <site> <user> <pass>` | save a login (bot fetches the token itself) |
| `/cookie <site> <cookies>` | save a cookie string |
| `/learn <curl …>` or `/learn` + send a `.har` | turn one captured request into a working recipe (saved to `data/recipes/`) |
| `/creds` | which logins are stored |
| `/logout [site]` | forget creds |
| `/account` | status, quotas, usage |
| `/stop` | stop a running series |
| `/resume` | continue the last series |
| `/myid` | your Telegram id |
| `/admin` | admin panel (admins only) |

Send a `.txt` document at any time → import → “Send all N files”.

---

## How extraction works

```
url ──► adapter.matches() ──► RecipeAdapter      (site has a recipe: login/token JSON API)
                          ├─► AutoAdapter        (never-seen site: page + JSON sniffing)
                          └─► PublicHtmlAdapter  (plain public page)
                                     │
                                     ▼
                             Course(items[])  ──► txt file ──► Telegram
                                     │                          │
                                     └──── job row (SQLite) ◄───┘
                                                │
                        txt uploaded ◄──────────┘
                                     │
                                     ▼
        download ─► over the cap? split into parts ─► send_video / send_document
                          (HLS? ffmpeg remux)               │
                                     └──── cursor++ per file ─┘
```

Adapters are tried in order and the first one that returns real files wins; if a named recipe
is stale or half-filled, the bot retries with `auto` and then `public`, so a broken recipe
never means a dead batch.

`RecipeAdapter` handles: query/regex/path batch-id extraction, login POST → `token_path`,
custom auth header, pagination (`next_path`), and a field map that can emit a video **and**
a PDF from the same lesson object. `AutoAdapter` needs no recipe: it reads the page, follows
the in-page/API responses course apps usually use, and harvests every media URL it can reach
(`app/services/deepscan.py`).

---

## Adding / fixing a coaching platform

You need **one captured request** per platform — the batch content endpoint as the app makes it.

### Fastest way: let the bot write the recipe

1. Capture one request from the app: mitmproxy / HTTP Toolkit / Charles, or devtools → Network,
   right-click the request that returns the lesson list → **Copy as cURL**. A full `.har`
   export works the same way.
2. In the bot: `/learn <paste the cURL>` — or send `/learn`, then the `.har` file.

The builder picks the request that actually carries media, reads the auth header, works out
where the batch id sits in the URL, locates the item list and the title / video / pdf keys,
optionally re-runs the request to verify it returns files, and saves
`data/recipes/<site>.json`. Restart (or just paste a batch link — new recipes load on start)
and it is live. `/learn` with no argument shows the expected format.

### Manual way: write the recipe JSON

1. Open the app/web on a phone or desktop with a proxy (**mitmproxy**, **Charles**, or browser
   devtools → Network), open one batch, find the JSON request that returns the lesson list.
2. Copy: host, path, query params, auth header, and two field names (title, video url).
3. Edit `app/adapters/recipes/<site>.json`:

```json
{
  "id": "kgs",
  "name": "KGS",
  "match": ["kgs"],
  "base": "https://api.kgs.example.com",
  "auth": {
    "required": true,
    "login": {
      "method": "POST",
      "path": "/v1/auth/login",
      "json": { "username": "{username}", "password": "{password}" },
      "token_path": "data.access_token"
    },
    "header": "Authorization",
    "value": "Bearer {token}"
  },
  "batch": {
    "path": "/v1/batches/{batch_id}",
    "id": { "query": "batch_id", "regex": "batch(?:Id|_id)=([A-Za-z0-9_-]+)", "last_path": true },
    "items_path": "data.subjects",
    "title_path": "data.batch_name",
    "map": {
      "title": ["title", "name"],
      "section": ["subject"],
      "chapter": ["chapter"],
      "video": ["video_url", "hls_url"],
      "pdf": ["pdf_url", "notes_url"]
    },
    "pagination": { "next_path": "data.next", "max_pages": 10 }
  }
}
```

Restart the bot, `/token kgs <token>`, paste a batch link. **No code changes.**

Recipe fields:

| Field | Meaning |
|---|---|
| `match` | substrings that route a URL to this adapter |
| `auth.required` | `false` = public JSON, never asks for a token |
| `auth.login` | optional; if present, `/login` works (uses `json` or `data` body) |
| `auth.header` / `auth.value` | how the token is sent (`{token}` placeholder) |
| `batch.id` | how to pull the batch id out of the pasted URL (query → regex → last path segment) |
| `batch.items_path` | dot-path to the item list (`data.items`) |
| `batch.map.*` | dot-path or list of fallbacks per field; `video` + `pdf` may both exist |
| `batch.pagination.next_path` | dot-path to the next page URL (optional) |

Shipped recipes (`kgs`, `pe`, `appx`) contain **placeholder hosts/paths** — they are the
shape to fill in, not working endpoints. `openbatch.json` is a working example of a
no-login JSON batch.

**Public pages need no recipe at all:** the built-in scraper pulls every `mp4 / m3u8 / mpd /
webm / mkv / pdf / notes` link out of the HTML, out of inline `<script>` JSON, and out of
relative `<a href>` links.

**Unknown platform with an API?** The universal reader (`auto`) tries the request shapes course
apps usually use — `/api/batch/<id>`, `/api/v1/batches/<id>`, `/api/course/<id>/content`,
`/api/v1/courses/<id>/items`, … — plus any endpoint it can find inside the page's scripts,
then walks whatever JSON comes back and keeps every field whose value is a real file
(`video_url`, `hls_url`, `play_url`, `file`, `download_url`, `pdf_url`, `notes_url`, … with
the nearest `title` / `chapter` / `subject` as its name). Auth is optional: with `/token`,
`/login` or `/cookie` saved it sends them; without them it tries the public request.
If a login is required and nothing is stored, the bot says so instead of returning an empty txt.

---

## Admin control

`/admin` → 

- **Pending / Users** — approve, ban, unban, reset today's usage, drop stored logins,
  set per-user daily extract limit and daily send limit (`default` = follow global).
- **Settings** — 🟢/⚪️ switches:
  - *Approve new users* — pending queue on/off
  - *Public no-login mode* — allow scraping public links
  - *Txt → files sending* — allow the reverse direction at all
  - *Auto-send after extract* — skip the confirm button
  - *Admins only* — nobody but admins can extract
  - Max upload MB, default daily extracts, default daily sends
- **Stats** — user counts, latest-day totals, recent event log.
- **Broadcast** — message every approved user.

Everything is stored in SQLite (`data/batchx.sqlite3`), so restarts keep your settings.
`.env` values only seed the very first run; after that the panel is the source of truth.

---

## Limits and behaviour

- Upload cap defaults to **49 MB** — the Telegram cloud bot limit is 50 MB. A file bigger than
  the cap is **split into ordered parts** and sent one after another (`part 1/4 … 4/4`):
  stream copy when the video has usable keyframes, otherwise a fast re-encode sized to the
  budget. `SPLIT_LARGE_FILES=false` turns that off and falls back to "skip + keep the link".
  If you run a **local Bot API server**, raise `MAX_UPLOAD_MB` accordingly.
- Download cap is separate (`MAX_DOWNLOAD_MB`, default 900) — it has to stay above the upload
  cap, otherwise oversized files would never be fetched and could never be split.
- Videos protected by Widevine/PlayReady are reported with their link; the link stays in the txt.
- One extraction produces one txt + one job. The series sender is per chat; `/stop` finishes
  the current file and stops.
- Failures are per item: one dead link does not kill the rest of the series.
- Daily quotas reset at 00:00 UTC.
- Credentials are encrypted at rest; `/logout` wipes them.

---

## Project layout

```
bot.py                       entrypoint: config, db, middleware, routers
app/
  config.py                  .env → Config
  db.py                      SQLite schema + queries (users, usage, creds, jobs, settings, events)
  models.py                  Course / Item
  keyboards.py               inline keyboards
  adapters/
    base.py                  BaseAdapter + Ctx
    public_html.py            no-login HTML/JSON scraper
    universal.py              universal reader: any site, any JSON shape, no recipe
    recipe_api.py             config-driven JSON API adapter (login + token + pagination)
    recipes/*.json            one file per coaching platform
  export/txt.py               render / parse / filename / summary
  services/
    extract.py                adapter pick + fallback chain + cleanup + caps
    deepscan.py               media harvesting from arbitrary JSON/HTML
    recipe_builder.py         cURL / .har → recipe JSON (/learn)
    fetch.py                  download, HLS→mp4, size guard
    split.py                  oversized video/PDF → ordered parts
    delivery.py               series sender (retry, split, progress, cancel)
    creds.py                  encrypted credential storage helpers
  handlers/
    common.py                 access middleware, quotas, txt delivery
    user.py                   user commands, extract flow, txt import, series
    admin.py                  admin panel
tests/                       txt round-trip, adapters, universal reader, /learn, splitting (24 tests)
```

---

## Tests

```bash
python -m unittest discover -s tests -t . -v
```

Covers: txt render→parse round-trip and idempotency, plain-list parsing, duplicate dropping,
public scraper (anchors, relative links, script JSON, empty page), recipe login→token→map,
token-direct flow, missing-creds refusal, dot-path helper.

```bash
python -m compileall -q app bot.py     # syntax check
```

---

## Deploy on Render (free tier)

Render's free plan only has **web services** — no free background workers — so the bot runs as a
web service: `bot.py` starts a tiny HTTP health server on `$PORT` and long-polls Telegram in the
same process. That's exactly what Render's health check needs.

### Files involved (paths from the repo root)

| Path | Why it matters on Render |
|---|---|
| `Dockerfile` | build recipe — installs ffmpeg + deps, `CMD ["python", "-m", "bot"]` |
| `render.yaml` | blueprint: free Docker web service, health check `/health`, env vars |
| `app/health.py` | the `$PORT` HTTP server (`/health`) Render pings |
| `bot.py` | entrypoint; starts the health server only when `PORT` exists |
| `.env.example` | reference for every env var — **never commit `.env`** |
| `.dockerignore` | keeps `.env`, `data/`, `tests/` out of the image |

### 1. Push the repo to GitHub

```bash
cd batchx-bot
git init
git add .
git commit -m "BatchX telegram bot"
git branch -M main
git remote add origin https://github.com/<your-username>/batchx-bot.git
git push -u origin main
```

`.gitignore` already excludes `.env`, `data/`, `*.sqlite3` — confirm with `git status` that no
token is staged before you push.

### 2. Create the service on Render

**Blueprint way (recommended, uses `render.yaml`):**

1. Render dashboard → **New +** → **Blueprint**
2. Connect GitHub → pick `batchx-bot` → **Apply**
3. Render reads `render.yaml`, creates a **free Docker web service** named `batchx-bot`

**Manual way (same result):**

1. **New +** → **Web Service** → pick the repo
2. Language: **Docker**, Branch: `main`, Dockerfile path: `./Dockerfile`
3. Instance type: **Free**
4. Health check path: `/health`
5. **Create Web Service**

### 3. Environment variables (Render → your service → Environment)

| Key | Value |
|---|---|
| `BOT_TOKEN` | token from **@BotFather** |
| `ADMIN_IDS` | your numeric Telegram id (send `/myid` to the bot) |
| `DATA_DIR` | `/app/data` |
| `DROP_PENDING_UPDATES` | `false` — keeps messages sent while the free instance was asleep |
| `REQUIRE_APPROVAL` | `true` (new users wait for your approval) |
| `PUBLIC_MODE` | `true` (public links work with no login) |
| `MAX_UPLOAD_MB` | `49` (Telegram cloud bot limit) |

Save → Render redeploys automatically. Never put the token in the repo.

### 4. Watch the first deploy

Logs should end with:

```
health server listening on 0.0.0.0:10000
starting BatchX
adapters: appx, kgs, openbatch, pe
```

Then open `https://<service-name>.onrender.com/health` → `{"status":"ok","service":"batchx-bot"}`.
Status badge must be **Live** (not "Deploy failed" / "No open ports detected").

### 5. Keep it awake (free tier sleeps after ~15 min idle)

While asleep the bot can't answer Telegram. Ping the health endpoint every 10 minutes:

1. Create a free monitor at **cron-job.org** (or UptimeRobot)
2. URL: `https://<service-name>.onrender.com/health`, interval: **10 minutes**
3. Save. First run happens immediately.

Without a pinger the bot answers only after a cold start (~30–60s) triggered by your next request.

### 6. First run

- `/start` → flow card
- `/myid` → copy the number (must match `ADMIN_IDS`)
- `/admin` → **Pending** → approve yourself if needed
- Paste a public batch link → txt back; send the txt → files arrive one by one

### Free-tier limits you should know

| Limit | Consequence |
|---|---|
| **Ephemeral filesystem** | SQLite (`/app/data/batchx.sqlite3`) resets on every deploy/restart — users, quotas and saved logins are wiped. Free plan has no persistent disks. |
| 512 MB RAM / 0.1 CPU | ffmpeg remuxing (`.m3u8` → `.mp4`) is slow; a restart mid-series loses progress → `/resume` |
| Spin-down after 15 min idle | fixed by the pinger in step 5 |
| 750 instance-hours/month | one always-on free service fits |
| 50 MB Telegram upload cap | keep `MAX_UPLOAD_MB=49` |

If you need data to survive restarts, run the same Docker image on a host with a volume
(Fly.io volume, a €4 VPS) — or attach a Render disk, which is a paid plan feature.

### Updating

```bash
git add . && git commit -m "change" && git push
```

Render auto-deploys on push (`autoDeploy: true`). Data resets again on free tier — expected.

---

## Deploy on a VPS (systemd)

```bash
git init && git add . && git commit -m init        # or just scp the folder
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
apt install -y ffmpeg
```

`/etc/systemd/system/batchx.service`:

```ini
[Unit]
Description=BatchX bot
After=network.target

[Service]
WorkingDirectory=/opt/batchx-bot
EnvironmentFile=/opt/batchx-bot/.env
ExecStart=/opt/batchx-bot/.venv/bin/python -m bot
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
systemctl enable --now batchx && journalctl -u batchx -f
```

---

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `response is not valid JSON (page probably needs login)` | wrong endpoint or expired token → `/token` again |
| `got an HTML page instead of a file` | the URL is a player page, not the media file; the recipe should point at the real `.m3u8`/`.mp4` |
| `ffmpeg failed` | playlist needs the same auth headers — check the recipe's auth header, or install ffmpeg |
| nothing downloads, 403 | login works for the JSON API but files sit on a CDN with its own token; `/cookie` the CDN cookie or use the site's signed URL field |
| bot silent | token wrong, or the process died: `journalctl -u batchx -n 50` / `docker compose logs` |
| user stuck at "waiting for admin approval" | `/admin → Pending`, or turn off *Approve new users* |

---

## Notes

- Credentials are supplied by the user of this bot and stored encrypted; nothing is sent
  anywhere except the platform the credential belongs to.
- Respect the size and rate limits of the platform you connect to — adapters do no
  aggressive retrying by design (`SEND_DELAY` between uploads, per-item failures only).
