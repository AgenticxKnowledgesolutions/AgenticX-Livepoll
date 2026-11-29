# LivePoll – Phases 1 to 4

A Mentimeter-style live audience app built with Django, Django Channels (WebSockets),
Chart.js and the Claude API.

See [DESIGN.md](DESIGN.md) for the UI screens, reusable components, theme tokens, spacing, and motion specification.

## What it does

**Phase 1 – live polls**
- Presenter sign-up / login, presentations with several questions
- 8-digit join code (`1234 5678`); audience joins on a phone, no login
- Live results over WebSockets, one vote per browser per question
- Presenter controls: next / previous (arrow keys work too), lock / unlock voting

**Phase 2 – more question types**
- **Poll** (multiple choice), **Scale** (e.g. 1–5 or 0–10 with labels),
  **Word cloud**, **Open text**, **Quiz**
- Quiz: one correct answer (start it with `*`), points for correct answers plus a speed bonus
  (up to +100 in the first 30 seconds), nicknames, **leaderboard**.
  Locking voting on a quiz question reveals the correct answer and shows the leaderboard.
- **QR code** on the presenter screen to join by scanning
- **CSV export** of every answer (button on the presentation page)
- Basic word filter (`BLOCKED_WORDS`), presenter can hide any open-text answer with ✕
- Word cloud / open text: each person can send up to 3 answers

**Phase 3 – AI (needs an Anthropic API key)**
- **Generate questions** from a topic (presentation page)
- **Group answers**: clusters open text into themes, merges near-duplicate words in a word cloud
- **Summarize** one question or the whole presentation (cached per question while the number
  of answers is unchanged, so repeat clicks cost nothing)
- **AI moderation** (`AI_MODERATION=1`): every open-text / word-cloud answer is checked before it
  is shown; flagged answers are held back and counted on the presenter screen

AI is only called from the Django backend, and only when the presenter clicks a button
(except moderation, which you switch on yourself). Audience text is treated as untrusted
data in every prompt. Leave `ANTHROPIC_API_KEY` empty and all AI buttons disappear.

**Phase 4 – polish, safety and deployment**
- **Themes**: Indigo, Emerald, Sunset, Ocean and Midnight (dark). Pick one in the presentation's
  *Settings*; presenter screen, charts and audience phones all follow it.
- **Duplicate-vote protection** (several layers):
  - one answer per person per question, enforced by a database constraint
  - anonymous id kept in a 30-day cookie
  - optional *max people per network address* limit (Settings, off by default; stores only a salted
    hash of the address, never the address itself)
  - per-connection rate limit against scripts that spam messages
  - **Reset answers** button per question (handy after a test run)
- **Automated tests**: `python manage.py test` (see section 4)
- **Deployment files**: `render.yaml`, `build.sh`, `Procfile`, `/healthz` health check, and a startup
  check that refuses to run with `DEBUG=0` and the default secret key

## 1. Run it locally

```bash
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env              # Windows: copy .env.example .env  (keeps DEBUG=1 for local use)

python manage.py migrate
python manage.py createsuperuser  # optional: for /admin and the platform-admin page
python -m daphne -p 8000 config.asgi:application
```

Open http://127.0.0.1:8000/ . No Redis is needed locally (in-memory channel layer).
Accounts use username + password (sign up on the site). `DEBUG` is **off by default**, so a
real deployment is safe unless you opt in to debug mode; local development needs `DEBUG=1` in `.env`.

## Slide themes and PowerPoint export

Five professionally designed **slide themes** are available when you create or edit a presentation
(pick one on *New presentation*, or in the editor under *Settings & theme*). Preview every design at
`/themes/` (eight slide types per theme: title, content, multiple choice, rating scale, quiz, word cloud,
results chart and thank-you).

| Theme | Look |
|---|---|
| Modern Business | Navy, white and amber |
| Creative Gradient | Purple, blue and pink gradient with glass panels |
| Elegant Minimal | Linen and beige, serif type, fine rules |
| Corporate Blue | Solid blue title bar and corner accent |
| Dark Executive | Black and charcoal with a gold frame |

**A theme changes only the slide canvas.** The navbar, sidebar, presenter toolbar, join code + QR, timer,
presenter remote, Next/Previous and session controls never change (they sit outside `.slide-canvas`; the
test-suite checks this). Old theme names stored in existing presentations are mapped automatically.

*Export PPTX* builds a real PowerPoint file in the presentation's theme (add `?theme=<key>` to override it).
`/themes/<key>/sample.pptx` downloads a sample deck of the eight designs.

## App layout

`Dashboard` (workspace overview) · `Presentations` · `Forms` · `Slide themes` · `Profile` · `Admin` (staff).
On tablets and phones the sidebar becomes a hamburger drawer. Shared components live in
`polls/static/polls/css/ui-kit.css`; slide themes in `slide-themes.css`.

## 2. Turn on the AI features

1. Create an API key in the Anthropic Console.
2. Put it in `.env`:
   ```
   ANTHROPIC_API_KEY=sk-ant-...
   ```
   Optional: `ANTHROPIC_MODEL` (default `claude-sonnet-5-5`), `ANTHROPIC_MODERATION_MODEL`
   (default `claude-haiku-5-5`), `AI_MODERATION=1`.
3. Restart `runserver`. You will see "Generate questions with AI" on the presentation page and
   an "AI tools" panel on the presenter screen.

Check the model names against the Anthropic docs if a request fails with a "model not found" error.

## 3. Try it

1. Log in, create a presentation, add one question of each type
   (quiz example options: `*Paris` / `London` / `Berlin`).
2. **Start presenting**: you'll see the code, the QR code and the live results.
3. Open the join link in other browsers / private windows / your phone
   (same Wi-Fi: `http://<your-computer-ip>:8000`). Each browser counts as one person.
4. Use **Next →**, **Lock voting** (reveals quiz answers + leaderboard), **Group answers**,
   **Summarize**.

## 4. Run the tests

```bash
python manage.py test
```

The tests cover answer rules (one vote, closed voting, quiz points, text limits, word filter, IP
limit), permissions (only the owner can open or export a presentation), CSV formula safety, the QR
code, theme settings, validation of AI output (the real API is mocked, no key or cost needed) and the
WebSocket consumer (connect, live results reach the presenter, only the presenter can change slides,
rate limiting). Run them after every change you make.

## 5. Project layout

```
config/              settings, urls, asgi (HTTP + WebSocket routing)
polls/models.py      Presentation, Slide, Option, Participant, Response
polls/consumers.py   WebSocket: answers, nicknames, next/prev/lock, rate limit
polls/services.py    results/state, saving answers, quiz points, IP limit, broadcast
polls/ai.py          Claude API: generate, group, summarize, moderate
polls/views.py       pages, QR code, CSV export, AI + moderation endpoints, /healthz
polls/tests.py       automated tests
polls/templates/     HTML        polls/static/   CSS (themes) + present.js + audience.js
render.yaml          Render Blueprint (web + PostgreSQL + Redis)
build.sh / Procfile  build and start commands for any host
```

## 6. Deploy on Render

1. Make sure the migration files exist and are committed:
   ```bash
   python manage.py makemigrations polls
   git add . && git commit -m "Add migrations" && git push
   ```
   (`db.sqlite3` and `.env` are in `.gitignore` and must never be committed.)
2. In the Render dashboard choose **New > Blueprint**, select your GitHub repo and apply.
   `render.yaml` creates the web service, a PostgreSQL database and a Key Value (Redis) instance, and
   wires `DATABASE_URL` and `REDIS_URL` for you. `SECRET_KEY` is generated automatically.
3. When asked, paste `ANTHROPIC_API_KEY` (optional, only for the AI features).
4. After the first deploy, open the service's **Shell** tab and create your admin user if you want
   the admin panel: `python manage.py createsuperuser`.
5. Visit `https://<your-service>.onrender.com/` and run a test presentation with your phone.

Things to know:
- WebSockets and Redis are required for live updates with more than one server process. Redis is
  already included in the Blueprint.
- Custom domain: add it to the `ALLOWED_HOSTS` environment variable (comma separated) and to
  `CSRF_TRUSTED_ORIGINS` as `https://yourdomain.com`.
- The free plans are for testing: the web service sleeps when idle (first visit is slow) and the free
  database expires. Use paid plans before a real event.
- Check the plan names in `render.yaml` against Render's current docs if the Blueprint reports an
  error. Other hosts (Railway, Fly, a VPS) work too: use `build.sh` as the build step and the
  `Procfile` command (`daphne ...`) as the start command, and set the same environment variables.
- Behind a proxy keep `TRUST_PROXY_HEADERS=1` (already set in `render.yaml`); it only affects the
  optional per-address limit.

Environment variables used: `DEBUG`, `SECRET_KEY`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`,
`DATABASE_URL`, `REDIS_URL`, `TRUST_PROXY_HEADERS`, `LOG_LEVEL`, `ANTHROPIC_API_KEY`,
`ANTHROPIC_MODEL`, `ANTHROPIC_MODERATION_MODEL`, `AI_MODERATION`, `BLOCKED_WORDS`, `LOGIN_MAX_FAILURES`, `LOGIN_LOCKOUT_SECONDS`.

### Production checklist
- `DEBUG=0`, a random `SECRET_KEY` (32+ chars), `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS` (https URL).
- PostgreSQL via `DATABASE_URL` and Redis via `REDIS_URL` (needed for more than one process).
- Verify with `DEBUG=0 python manage.py check --deploy`.
- Logins lock for 15 minutes after 5 failed attempts per username+address.
- Health check endpoint: `/healthz`. Export results as CSV or PowerPoint (.pptx) from the editor.

## 7. Known limits

- Anonymous voting cannot be made perfectly cheat-proof: someone can use another browser or clear
  cookies to answer again. For high-stakes votes use the per-address limit, or add login for voters.
- The per-address limit is best effort (shared Wi-Fi networks and mobile carriers share addresses),
  so it is off by default.
- Accounts use only a username and password (no email). A forgotten password is reset by an admin
  in the Django admin panel (`/admin/`). Google login is planned as a future enhancement.
- Uploaded slide images are stored on the server disk (`media/`). On hosts with an ephemeral disk
  (Render free) attach a persistent disk or move uploads to object storage such as S3.
- AI calls block for a few seconds while the model answers; fine for a presenter clicking a button.
- Every connected phone runs a few small database queries on each slide change. This is fine for
  classrooms and workshops; add caching before audiences of many thousands.

## Accounts (internal use, no public sign-up)

```
python manage.py createsuperuser                                   # the first administrator (once)
python manage.py create_presenter name@company.com Full Name       # a presenter; prints a temporary password
```

People log in on the home page with their email and password. An administrator can add users, switch accounts off
and set a new password in the Django admin (`/admin/`). Failed logins lock for 15 minutes after 5 tries.
