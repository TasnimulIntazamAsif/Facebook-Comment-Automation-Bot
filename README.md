# 📱 Facebook Automation

A web app that likes, comments on and shares Facebook posts from many Android phones at once. It drives the phones over **ADB** (Android Debug Bridge) and reads each screen with **UIAutomator**, so it works on any screen size without hard-coded coordinates.

It is being turned into a multi-user SaaS. Admins control the phones and run the automation, users log in with email or Google, and new accounts wait for admin approval.

---

## ✨ Features

**Campaigns (users ↔ admin)**
- A user sends a request: the post link, sample comments (English or Bangla), which actions they want, roughly how many accounts, a preferred time and notes.
- The admin builds a plan on the campaign board: picks phones, writes a comment per phone (or fills them from the samples), chooses actions and timing, and sends a proposal with a message.
- The user sees the plan as counts, the exact comment texts and the timing (**never phone details**), then **approves** it or **asks for changes**. They can cancel until they approve, and delete a campaign any time it isn't scheduled or running.
- If the admin changes the plan after approval, the user has to approve again. Every step is kept in a timeline, and the other side gets an email.

**AI comment rephrasing**
- On **🔑 Settings** the admin picks a provider (OpenAI, Google Gemini, DeepSeek or any OpenAI-compatible API), enters an API key and model, and presses **Test**. Users never see this page.
- In the plan builder, **🤖 Rephrase with AI** turns the user's sample comments into one different comment per selected phone (never the same one twice; if the AI can't write enough, the remaining phones are left empty and marked), in the same language (Bangla stays Bangla), with an optional style note. **↻** on a row rewrites just that comment. The admin can still edit everything before sending the proposal, and the user previews the final comments.
- The key is stored encrypted in the database (derived from `JWT_SECRET`), used only by the server and never shown again: the page shows a hint like `sk-…abcd`. Only the sample comments are sent to the AI service.

**Dashboard, notifications and audit log**
- **📊 Dashboard** (admin home): campaigns needing attention, running and scheduled campaigns with live progress, accounts waiting, actions done today, phones online and busy, a 7-day chart of successful likes/comments/shares (with a table view), the top failure reasons and recent activity. A red warning shows when the worker isn't running.
- **🔔 Notifications:** a bell in the top bar for everyone. It shows the same events as the emails (new request, plan ready, approved, started, finished ...), with an unread count, links to the page and "Mark all read".
- **🧾 Audit log** (admin): every login, account change, campaign step and run, with search, action and date filters, and links to the user or campaign.

**Automation (admin)**
- Like, comment and share (to the account's own feed) on a post. Pick any combination; on each phone the order is always Like → Comment → Share.
- A different comment for every phone, in **English or Bangla** (and emoji).
- Timers: a delay before each action, a random gap between phones *or* "finish all phones within N minutes", and a scheduled start time.
- Stop button that stops after the current action.
- Per-phone results for each action, with the reason when something fails.
- ADB status, Facebook login check and one-click Bangla keyboard install for each phone.
- Opens posts reliably: normal posts, `/share/...` links and photo-gallery posts.

**Accounts**
- Sign up / log in with email and password, or with Google.
- New accounts stay **pending** until an admin approves them. Admins can also reject, suspend, reactivate, delete, reset passwords, change roles and create users directly.
- Forgot / reset password by email, and change password from the Account page.
- Email notices: new sign-ups are sent to admins, approvals are sent to users.

**Web UI**
- Tailwind CSS. **Light mode by default** with a dark mode switch, remembered per browser.
- Admins see the Automation and Users pages. Regular users can't open admin pages or call admin APIs.

**Running campaigns (background worker)**
- The admin presses **Start now** (or schedules it for the plan's start time). A separate **worker** process runs it, so it keeps going if the web server restarts or the browser is closed.
- Several campaigns can run at once on different phones. A phone works on one run at a time, including runs started from the Automation page. A campaign whose phones are busy waits and shows which run has them.
- Live progress: the admin sees every phone's result with the reason for failures, and the user sees counts only ("8 of 12 likes done").
- **Stop** finishes the current action, then stops. **Retry failed & skipped** runs only what didn't work, on the same phones or on others you pick. A replacement phone takes over the unfinished actions and the comment text; a phone that already did an action on the post can't be given it again.
- **✉️ Message user** on the campaign page tells the user anything about that campaign, e.g. why it couldn't be done. They see it on their campaign page, in the bell and by email.
- If the worker dies mid-run, the campaign is marked **Interrupted** when it comes back. An action that was half done is marked **Unknown** and never repeated automatically, so nothing is posted twice.

---

## 🧱 Tech stack

| Part | Uses |
|---|---|
| Backend | Python 3.11+ (tested on 3.12), FastAPI, SQLAlchemy 2, Pydantic 2 |
| Database | PostgreSQL, schema changes through **Alembic** migrations |
| Auth | argon2 password hashing, JWT in httpOnly cookies, Google Sign-In, rate limiting (slowapi) |
| Phones | ADB platform tools, UIAutomator, [ADBKeyBoard](https://github.com/senzhk/ADBKeyBoard) for Bangla/emoji typing |
| Frontend | Plain HTML + JavaScript, Tailwind CSS v4 (pre-built, so Node isn't needed to run the app) |

---

## 🛠️ Requirements

1. **Python 3.11+**
2. **PostgreSQL** (local or remote)
3. **ADB platform tools** ([download](https://developer.android.com/tools/releases/platform-tools))
4. Android phones with **USB debugging** and **ADB over Wi-Fi** turned on, the **Facebook app** installed and logged in
5. Optional: **Node.js 18+**, only if you change the page design and need to rebuild the CSS

---

## 🚀 Setup (first time)

All commands are for Windows PowerShell, run from the project folder.

### 1. Install Python packages

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Create the `.env` file

```powershell
copy .env.example .env
```

Open `.env` and fill in at least these:

| Setting | What to put |
|---|---|
| `DATABASE_URL` | `postgresql://user:password@host:5432/dbname` (URL-encode special characters, e.g. `@` → `%40`) |
| `ADB_PATH` | Full path to `adb.exe`, **with forward slashes**, e.g. `C:/platform-tools/adb.exe` |
| `JWT_SECRET` | A long random string: `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `ADMIN_EMAIL` / `ADMIN_PASSWORD` | The first admin account (the password needs 8+ characters with letters and numbers) |

Optional:

| Setting | What it does |
|---|---|
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | Sends emails. For Gmail use `smtp.gmail.com`, port `587`, your address as user/from, and a Google **app password** |
| `GOOGLE_CLIENT_ID` | Turns on the "Sign in with Google" button. Easier to set on the Settings page (see below) |
| `APP_BASE_URL` | The address people open, used in email links (default `http://localhost:8000`) |
| `COOKIE_SECURE` | Set `true` when the site runs on HTTPS |
| `CORS_ORIGINS` | `*` or a comma-separated list of allowed origins |
| `TIMEZONE` | Time zone for database timestamps (default `Asia/Dhaka`) |

> ⚠️ Use forward slashes in paths. In double quotes, `\a` in `C:\...\adb.exe` is read as a special character and breaks the path.

### 3. Create the database tables

```powershell
alembic upgrade head
```

> **Database that already had the old tables** (`devices`, `comments`, `post_actions` ...) from before Alembic? Run `alembic stamp 0001` **once** first, then `alembic upgrade head`. This keeps your existing data.

### 4. Connect the phones

```powershell
adb connect 192.168.2.73:5555      # repeat for each phone
adb devices -l                     # every phone should show "device"
```

The phone list is in `config.json`. You can also manage it from the Automation page.

---

## ▶️ Running

**There is no separate frontend server.** The backend (FastAPI) serves the HTML pages itself, so starting the web server starts both.

| Part | Start command | Needed for |
|---|---|---|
| Backend + frontend | `python main.py` | The website and the API, on http://localhost:8000 |
| Worker | `python worker.py` | Running campaigns on the phones |
| CSS build (optional) | `npm run watch:css` | Only while changing the page design (run `npm install` once first) |

You run **two processes**: the web server and the worker. Open two terminals in the project folder:

```powershell
# terminal 1 - web server (backend + frontend)
.venv\Scripts\Activate.ps1
python main.py

# terminal 2 - background worker (runs campaigns on the phones)
.venv\Scripts\Activate.ps1
python worker.py
```

Without the worker, everything else works, but started campaigns wait. The campaign pages show a red warning when the worker isn't running. Only one worker can run at a time; a second one refuses to start. Stop it with `Ctrl + C`: running campaigns finish their current action and are marked *Interrupted*, so you can retry them later.

Auto-reload is off: restart the web server and the worker after changing Python code.

The server starts on **http://localhost:8000**. On the first start it creates the admin account from `ADMIN_EMAIL` / `ADMIN_PASSWORD`. You can remove `ADMIN_PASSWORD` from `.env` after that.

| Address | What it is |
|---|---|
| http://localhost:8000 | Web app. It sends you to login, then to your home page |
| http://localhost:8000/admin/dashboard | Dashboard (admin home) |
| http://localhost:8000/admin/campaigns | Campaign board (admin) |
| http://localhost:8000/admin/audit | Audit log (admin) |
| http://localhost:8000/admin/settings | Settings: AI provider and Google Sign-In (admin) |
| http://localhost:8000/admin | Automation panel (admin) |
| http://localhost:8000/admin/users | User management (admin) |
| http://localhost:8000/docs | API documentation (Swagger) |
| http://localhost:8000/health | Health check (shows if the database is connected) |

Stop the server with `Ctrl + C`. It listens on all network interfaces, so other devices on your network can open it at `http://<this PC's IP>:8000` if the Windows firewall allows it.

### Campaign workflow

1. **User:** **My campaigns → + New request**, fill in the post link and sample comments, then **Send request**.
2. **Admin:** **Campaigns** shows it under *Needs attention*. Open it, tick the actions, pick phones (**Select N online** uses the requested number), press **✨ Fill comments from samples** and edit them, set the timing, write a message and press **📨 Send proposal**. **💾 Save draft** keeps your work without showing it to the user. **Reject request** asks for a reason.
3. **User:** opens the campaign, reviews the plan and presses **✓ Approve plan** or **Request changes**.
4. **Admin:** approved campaigns appear under *Approved, ready to run*. Open one and press **▶️ Start now**, or **⏰ Start at …** if the plan has a start time. Watch the progress and per-phone results; use **⏹ Stop** or **↻ Retry failed & skipped** (it opens a device picker) as needed. If it can't be done, tell the user with **✉️ Message user**.
5. **User:** sees the progress as counts and gets an email when it starts and when it finishes.

### Device groups (phones in several IP ranges)

Each IP range gets a group with its own name, e.g. *Office A* = `192.168.2.0/24` (19 phones) and *Office B* = `192.168.5.0/24` (15 phones). Phones are named after their group and the last part of their IP: `Office A-73`.

**Add a range:** log in as admin → **Automation** → **Device groups** → **+ Group**, enter a name and range, then press **+ Add phones** and type the last numbers of the IPs (`10-24, 30`). This saves the list and runs `adb connect` on every phone. **🔌 Connect all** does that again, e.g. after a PC restart.

**Mix groups in a campaign:** when a user asks for 25 accounts, **Select 25 online** takes turns between the groups (13 + 12), using free phones first. To choose the split yourself, type a number for each group.

- Ranges can be `192.168.5.0/24`, `192.168.5.x` or `192.168.5.10-50`. Names must be different and ranges must not overlap.
- Phones are identified by their full IP, so two ranges never clash. Two separate networks that both use the **same** range (e.g. both `192.168.2.x`) can't be used together: change the range on one of the routers.
- This PC must be able to reach the new range (`Test-NetConnection 192.168.5.10 -Port 5555`), and wireless ADB must be on for each phone.
- Groups are stored in `config.json` under `device_groups`. Users never see groups or phones.

### Using the automation panel

1. Log in as admin → **Automation**.
2. Paste the **Post URL**.
3. Tick **Like**, **Comment** and/or **Share**, and set the waits.
4. Select phones in the device table and write a comment for each phone (if Comment is ticked).
5. Choose when to start and the gap between phones, then press **🚀 Start**.
6. Watch the results table. **⏹ Stop** stops after the current action.

**Bangla comments** need ADBKeyBoard on the phone. Select the phones and press **⌨️ Bangla keyboard** to install it on any phone that is missing it. The phone's normal keyboard is switched back after typing.

**FB Login Check** opens Facebook on every phone to see if it is logged in (takes about a minute).

---

## 👥 Managing users

- **Sign-ups:** new accounts appear under **Users → Pending** (a red counter shows in the menu). Approve or reject them; with email set up, admins get an email for each sign-up.
- **Create a user:** **Users → + New user**. These accounts are approved right away.
- **Suspend / reject:** the user is logged out immediately and sees the reason when they try to log in.
- **Another admin:** use **Make admin** on an active user, or from the command line:

```powershell
python -m app.cli create-admin        # asks for email, name and password
python -m app.cli make-admin EMAIL    # promotes an existing account
```

### Turning on Google Sign-In

1. Go to [Google Cloud Console](https://console.cloud.google.com/apis/credentials) → **APIs & Services** → **Credentials** (set up the OAuth consent screen if asked: External, app name, your email).
2. **Create credentials** → **OAuth client ID** → type **Web application**.
3. Under **Authorized JavaScript origins**, add the address you use, e.g. `http://localhost:8000` (and your real domain later).
4. Copy the client ID, open **🔑 Settings → Google Sign-In** as admin, paste it and press **Save**. The "Sign in with Google" button appears on the login and sign-up pages right away, with no restart. (Setting `GOOGLE_CLIENT_ID` in `.env` also works; the Settings page wins if both are set.)

No client secret is needed. While the consent screen is in *Testing* mode only its test users can sign in; publish it to let everyone in. New Google accounts wait for admin approval like any sign-up.

---

## 🧑‍💻 Development

### Run the tests

```powershell
pip install -r requirements-dev.txt
python -m pytest -q tests
```

The tests use the database in `.env`, but every test runs inside a transaction that is rolled back, so they leave no data behind.

### Change the database schema

1. Edit the models in `app/models/`.
2. Create a migration: `alembic revision --autogenerate -m "short description"`
3. Check the new file in `alembic/versions/`, then apply it: `alembic upgrade head`

### Change the page design

The CSS is built from `static/css/input.css` into `static/css/tailwind.css`, which is committed.

```powershell
npm install            # first time only
npm run build:css      # rebuild once
npm run watch:css      # rebuild on every change while you work
```

---

## 📁 Project structure

```
app/
  main.py            FastAPI app, device/automation API (/api/admin/...)
  config.py          Settings from .env
  database.py        Database connection
  cli.py             create-admin / make-admin commands
  automation/
    engine.py        Phone control: open post, like, comment, share, Bangla typing
  auth/              Passwords, login tokens, Google verification, access checks
  models/            Database tables
  schemas/           API request/response shapes
  routers/           /auth, /api/campaigns, /api/admin/... (campaigns, users, AI, settings) and the HTML pages
  services/          Campaign workflow, device locks and runs, user actions, notifications, email, audit log,
                     AI rephrasing, Google Sign-In setting, encryption of stored keys
  worker.py          Background worker that runs campaigns
alembic/             Database migrations
pages/               HTML pages (login, signup, admin/* incl. campaign board and plan builder, user/* campaigns)
static/
  css/               Tailwind source (input.css) and built CSS (tailwind.css)
  js/                Shared scripts: app.js (API + top bar), auth.js, theme.js
tests/               Automated tests
tools/ADBKeyboard.apk  Installed on phones for Bangla typing
scripts/windows/     Start, auto-start, uninstall and backup scripts
docker/              Container entrypoint (web / worker / adb)
Dockerfile           One image for all three services
docker-compose.yml   web, worker, adb and an optional PostgreSQL
config.json          Phone list and default post URL
main.py              Starts the web server
worker.py            Starts the background worker (app/worker.py)
```

Older standalone scripts (`facebook_like_bot.py`, `fb_commnt_auto_earlier.py`, `utils.py`) and `install_socksdroid.ps1` (installs the SOCKS5 proxy app on phones) are kept for reference. The web app doesn't use them.

---

## 🚢 Deployment

Pick one way to run it on the server PC: **Windows with auto-start**, or **Docker**. Don't run both against the same phones at once.

### Option A: Windows, starting automatically

After the first-time setup above, register the scheduled tasks. They start the web server and the worker when you log in, restart them within a minute if they crash, and back up the database every day at 02:00:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\windows\install-autostart.ps1
# or start at boot, before anyone logs in (run PowerShell as Administrator):
powershell -ExecutionPolicy Bypass -File scripts\windows\install-autostart.ps1 -AtStartup
```

Start them right away with `Start-ScheduledTask -TaskName 'FB Automation - Web'` (and `... - Worker`). Remove all three with `scripts\windows\uninstall-autostart.ps1`. The scripts `start-web.ps1` and `start-worker.ps1` can also be run by hand.

Phones on ADB over Wi-Fi are reconnected automatically (`adb connect`) the first time a run needs them, so a PC restart doesn't need manual `adb connect`.

### Option B: Docker

Needs Docker Compose 2.20 or newer. Stop the Windows version first (including the auto-start tasks): both use port 8000, and only one worker can run per database.

```powershell
docker compose up -d --build                      # uses DATABASE_URL from .env
docker compose --profile local-db up -d --build   # also runs PostgreSQL in a container
docker compose ps                                 # web and worker should become "healthy"
docker compose logs -f web worker                 # watch the logs
docker compose down                               # stop
```

- **Three containers from one image:** `web` (port `WEB_PORT`, default 8000), `worker`, and `adb`, a single adb server that web and worker share.
- `web` applies database migrations when it starts (after the local database is ready, if you use it); `worker` waits until `web` is healthy.
- `worker` is healthy while it keeps writing its heartbeat to the database. On `docker compose down` it gets up to 60 seconds to finish the current action.
- Settings come from `.env`; `ADB_PATH` is set by compose. With the local database, set `DATABASE_URL=postgresql://fb:<POSTGRES_PASSWORD>@db:5432/fb_automation`.
- **PostgreSQL installed on the same PC:** inside a container `localhost` is the container itself, so use `host.docker.internal` as the host in `DATABASE_URL`. PostgreSQL must accept connections from Docker.
- Create an admin from the command line with `docker compose exec web python -m app.cli create-admin`.
- `config.json` (the phone list) is mounted from the project folder, so edits from the UI are kept.
- **First run:** the containers have their own adb key, so a phone may show "Allow USB debugging?" **on its own screen** the first time Docker connects to it. Tick "Always allow" and tap **Allow**. Phones that don't ask for permission connect straight away.
- **The adb key is kept** in the `adb_keys` volume, so phones stay allowed after a rebuild or `docker compose down`. (`docker compose down -v` deletes the volume, and with it the key.)
- The containers must be able to reach the phones' IP addresses (192.168.x.x). With Docker Desktop on Windows they can by default.

**Connect all phones and check them** (PowerShell, from the project folder):

```powershell
(Get-Content config.json | ConvertFrom-Json).devices | ForEach-Object { docker compose exec -T worker adb connect $_ }
docker compose exec -T worker adb devices
```

| Status | What to do |
|---|---|
| `device` | Ready |
| `unauthorized` | Tap **Allow** on that phone's screen |
| `offline` or not listed | Check the phone's Wi-Fi and that it is on, then connect again |

**`adbkey: Permission denied` in `docker compose logs adb`?** The image was built before this was fixed, so adb can't save its key and phones can't be authorized. Update the code and run `docker compose up -d --build`.

### Database backups

`scripts\windows\backup-db.ps1` saves the database in `DATABASE_URL` to `backups\` and keeps the newest 14. The auto-start install schedules it daily at 02:00. It uses `pg_dump` if installed (the **PostgreSQL command line tools**, same major version as the server or newer); otherwise it runs `pg_dump` from the `postgres:18-alpine` Docker image (Docker Desktop must be running; use `-PgImage` for another server version). Restore with:

```powershell
pg_restore --clean --if-exists --dbname "<DATABASE_URL>" backups\fb_automation_<date>.dump
```

With the `local-db` container the script can't reach the database, because `db` is only a name inside Docker. Back it up with this instead (change `fb` and `fb_automation` if you changed them in `.env`):

```powershell
docker compose exec db pg_dump -U fb -Fc --no-owner -f /tmp/fb.dump fb_automation
docker compose cp db:/tmp/fb.dump backups/fb_automation_local.dump
```

Backups contain every account and campaign; keep them private (the folder is in `.gitignore`).

### Production checklist

- [ ] `JWT_SECRET` is a long random string (the server refuses to start with a missing or short one). Changing it logs everyone out, and the AI API key has to be entered again on the Settings page.
- [ ] Served over **HTTPS** (e.g. behind IIS, Caddy or nginx), with `COOKIE_SECURE=true` and `APP_BASE_URL=https://your-domain`.
- [ ] `CORS_ORIGINS` set to your own domain instead of `*`.
- [ ] `API_DOCS=false` if the server is reachable from the internet.
- [ ] `ADMIN_PASSWORD` removed from `.env` after the first admin exists.
- [ ] SMTP set up, so password resets and notices are emailed.
- [ ] The worker runs (the dashboard shows a red warning when it doesn't).
- [ ] Auto-start or Docker `restart: unless-stopped` in place, and daily backups scheduled.
- [ ] Phones: ADB over Wi-Fi on, Facebook logged in, Bangla keyboard installed where Bangla comments are used.

## 🔒 Security notes

- Never commit `.env`. It holds the database password, `JWT_SECRET`, SMTP password and admin password, and it is already in `.gitignore`.
- Every page and API checks the user's role on the server. `tests/test_security.py` checks every route automatically: a new route that isn't marked public, user-only or admin-only makes the tests fail.
- Users only ever see their own campaigns and notifications; asking for someone else's returns 404, so ids can't be probed.
- Pages are sent with security headers (Content-Security-Policy, no framing, nosniff). Login cookies are httpOnly and SameSite=Lax; passwords are stored as argon2 hashes.

## ⚠️ Known limitations

- The **Automation page** still runs one batch at a time, inside the web server. Restarting the server cuts that batch off; its phones are freed automatically about 2 minutes later. Campaigns are not affected, since they run in the worker.
- One worker per installation (it runs campaigns in parallel threads).
- Automating many Facebook accounts is against Facebook's terms and can get accounts restricted or banned.
