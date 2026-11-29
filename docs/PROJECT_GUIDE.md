# AgenticX Voice: Project Guide

A live audience-interaction platform (polls, quizzes, word clouds, Q&A, rankings and more) plus a Google-Forms-style form builder. Presenters build a deck of questions and share a join code. The audience answers from their phones and results update live.

---

## 1. Specifications

| Item | Value |
|---|---|
| Backend | Python 3.13, Django 5.2 |
| Real-time | Django Channels + Daphne (ASGI WebSockets) |
| Database | SQLite locally, PostgreSQL in production (`DATABASE_URL`) |
| Channel layer | In-memory locally, Redis in production (`REDIS_URL`) |
| Static files | WhiteNoise |
| Front end | Server-rendered templates, vanilla JavaScript, Chart.js |
| Fonts | Inter Variable, self-hosted (SIL Open Font License) |
| Exports | python-pptx (PowerPoint with native chart), CSV, Excel |
| QR codes | `qrcode` (SVG) |
| AI (optional) | Anthropic API: slide generation, summaries, grouping, moderation |
| Login | Internal use: email + password. No public registration. Accounts are created by an administrator (Django admin or `create_presenter`). Failed logins lock for 15 minutes after 5 tries. |
| Design system | Linen `#F1ECEE`, Navy `#14213D`, Amber `#FFB020` |
| Tests | 110 automated tests (`python manage.py test polls`) |

### Limits and security settings (environment variables)
| Setting | Default | Meaning |
|---|---|---|
| `DEBUG` | 0 | Must be 0 in production |
| `SECRET_KEY` | required in production | Django signing key |
| `LOGIN_MAX_FAILURES` / `LOGIN_LOCKOUT_SECONDS` | 5 / 900 | Login lockout (per email + network address) after repeated failures |
| `FORM_SUBMIT_MAX_PER_10MIN` | 20 | Form submissions per address per 10 minutes |
| `MAX_IMAGE_MB` | 5 | Upload size limit for images and logos |
| `TRUST_PROXY_HEADERS` | 0 | Set to 1 behind Render/Railway proxies |
| `AI_MODERATION` | 0 | AI filtering of audience text |
| `ANTHROPIC_API_KEY` | empty | Enables AI features (a built-in fallback is used when empty) |
| `AWS_STORAGE_BUCKET_NAME` | empty | Turns on S3-compatible storage for uploads (also `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_S3_ENDPOINT_URL`, `AWS_S3_REGION_NAME`) |

Other protections: CSRF on all forms and the self-paced endpoint, hashed IP addresses (never stored raw), a blocked-words filter, a 20-messages-per-10-seconds WebSocket rate limit per connection, a honeypot field on forms, and all-or-nothing form saves.

---

## 2. Roles

| Role | Who | Can do |
|---|---|---|
| **Visitor** | Anyone | See the home page, enter a join code, answer a form |
| **Audience member** | Anyone with a join code | Answer questions anonymously (a nickname is asked for only when the deck has a quiz) |
| **Presenter (account holder)** | A user created by an administrator | Build and run presentations and forms, view results and exports |
| **Remote presenter** | Anyone with the signed remote link | Move slides and control the session from a phone |
| **Admin (staff)** | Staff / superuser | Create users and reset passwords in Django admin (`/admin/`); platform admin page: activate or deactivate accounts |

---

## 3. Features

### 3.1 Question types (live and self-paced)
| Type | Audience action | Presenter sees |
|---|---|---|
| Poll (multiple choice) | Tap one option | Bar chart |
| True / False | Tap True or False | Bar chart |
| Quiz | Tap one option; faster correct answers earn more points | Bars, then the correct answer and a leaderboard when voting is locked |
| Scale (e.g. 1 to 5) | Tap a number | Distribution and average |
| Word cloud | Type a short word or phrase (3 per person) | Word cloud, with optional AI grouping |
| Open text | Type an answer (3 per person) | Live list of answers |
| Q&A | Ask a question; upvote others | Ranked question cards; presenter can mark answered, hide or delete |
| Ranking | Reorder items with arrows | Score chart (Borda count) |
| 100 points | Spread exactly 100 points over the options | Average points per option |
| Pin on image | Tap a spot on an image | Heatmap of pins on the image |
| Content slide | Nothing (informational title and bullets) | Title and bullet points |

### 3.2 Live presenting
- **Ready screen** before going live: join code, QR code, copyable link, "N people have joined" and a big **Start presentation** button. The audience waits until you start.
- **Join pill** in the toolbar (or press **J**) shows the code and QR again for latecomers, so the slide keeps the whole screen.
- Next / previous slide (arrow keys), full screen, lock or unlock voting, hide results.
- Optional synchronised countdown timer (15, 30 or 60 seconds) shown on every audience phone; it locks voting at zero.
- **⋯ More** menu: Timer, Phone remote, Sound effects, Archive this run, Clear votes on this question.
- **End presentation** is saved: the audience (including anyone who joins or refreshes later) sees the thank-you screen. The presenter gets View results / Save this run / Run again.
- **Quiz finish:** winner announcement and top-3 podium on the presenter screen; each phone shows its own rank ("You finished 2nd of 7").
- **Live quiz leaderboard:** on every quiz question the presenter sees a leaderboard. While voting is open it shows the standings *before* this question, so it never gives the answer away. When voting is locked it updates with the new points and ▲/▼ movement. After the reveal, each phone shows the correct answer, the question's **explanation**, the top 5 and "You are 2nd of 7 · ▲ 1".
- **Quiz explanations:** an optional explanation per quiz question, shown with the correct answer (never earlier).
- **Presenter notes:** private notes per question, shown only on the presenter screen and the phone remote (never sent to the audience).
- Audience emoji reactions floating on the presenter screen.
- **Phone remote** (signed link and QR code): previous / next, lock, hide results, timer and **Start**; shows your private notes.
- Live "people in room" and "answers" counters.
- Moderation: blocked-words filter, optional AI moderation, hide individual responses, close accepting responses.

### 3.3 Self-paced mode
Turn on in presentation settings and share `/p/<join code>/`. People see every question on one page and answer in their own time. Progress is saved, so reloading keeps answers.
- **Quizzes:** the correct answer and the explanation appear right after each answer. At the end a **results screen** shows the score, points and a "Review what you missed" list, with a **Play again** button (it clears only that person's own answers).
- **Practice banks:** settings **Shuffle the answer options** and **Questions per person** (e.g. 10 random questions out of 65, in random order, kept stable while the person reloads).

### 3.4 Slide themes (slide area only)
Five themes: **Modern Business, Creative Gradient, Elegant Minimal, Corporate Blue, Dark Executive**. A theme changes only the slide canvas (title, options, charts, background). It never changes the navbar, sidebar, presenter toolbar, join code and QR, timer, remote, next / previous or session controls.

### 3.5 Branding
Per presentation: brand colour (recolours charts and accents on the slide), logo (shown in the slide corner) and an optional **background picture** behind the slide text (with an automatic light or dark overlay so text stays readable). All of it applies to the slide area only. A right-to-left layout switch supports Arabic, Hebrew and Urdu.

### 3.6 Results and reporting
- Responses dashboard per presentation (per question and per participant, with delete options).
- Sessions history: archive a run, then reset and run again.
- Printable report page (also saveable as PDF from the browser).
- Export: **PowerPoint** (editable shapes and a real chart, in any of the five themes), **CSV** (spreadsheet-injection safe).
- Optional AI summary of each question's results.
- **History:** archive a run to keep a snapshot. Each past run has a results page (per-question bars and the quiz leaderboard) and a CSV download.

### 3.7 Building help
- **Quiz bank import:** `python manage.py load_quiz_bank you@company.com` creates the MBA 532 Business Analytics bank (65 questions with explanations) as five unit decks and a mixed Grand Challenge, all self-paced with shuffled options. Safe to run twice. Use `--file` for your own JSON bank (same format as `polls/data/ba532_quiz_bank.json`).
- **Templates**: 13 ready-made decks (team retro, trivia quiz, town hall, workshop icebreaker, product strategy and more).
- **Generate with AI**: describe a topic, get a full deck (a smart fallback is used when no API key is set).
- **Import PowerPoint**: each slide becomes a content slide.
- **Duplicate** a presentation or a single question, **drag-and-drop reorder** (arrow buttons as fallback), **slide thumbnails** in your theme, an **icon picker** for question types, **image upload or URL** on any question, and **delete with Undo** (8 seconds).

### 3.8 Forms module (Google-Forms style)
A separate module for registrations and surveys at `/f/<share code>/`.
- Question types: short answer, paragraph, multiple choice, checkboxes, dropdown, linear scale, multiple-choice grid, checkbox grid, date, time, file upload; content blocks: title and description, image, text announcement.
- Sections, required questions, autosave, publish and unpublish, duplicate, archive, rename.
- Responses view, delete one or all, **CSV and Excel export**, QR code for the form link.
- Import questions from another form, create from a template.
- A simpler form flow (`/forms/<code>/`) also exists for forms built from a presentation, with validation, required answers and a per-address rate limit.

### 3.9 Accounts and security
There is **no public sign-up**. Only people with an account can build presentations; the audience never needs one.
- **Creating accounts:** `python manage.py create_presenter name@company.com Full Name` (prints a random temporary password), or add a user in Django admin (`/admin/` → Users → Add; use the email as the username and leave "Staff status" off).
- **Logging in:** the home page has a login card (email + password, with Show/Hide). Wrong credentials show an inline error. Signed-in people who open `/` go straight to `/dashboard/`. Protected pages send visitors to `/?next=…` and bring them back after login (only same-site links are followed).
- **Forgotten password:** an administrator sets a new one in Django admin. There is no public reset page.
- **Logout** is a POST to `/logout/` and returns to `/`.
- Also: login lockout, password validators, custom 404 and 500 pages, `robots.txt`, health check at `/healthz`.

---

## 4. Working flows

### 4.1 Presenter: live session
1. **Sign up** (username and password) and log in. You land on the **Dashboard**.
2. **Create** a presentation: blank, from a template, generated with AI, or imported from PowerPoint.
3. In the **Editor** add questions (choose a type, write the question, add options or an image). Pick a theme, brand colour and logo in settings.
4. Click **Present live**. The screen shows the join code and QR code.
5. The audience joins. Move through the slides; results update live. Use the timer, lock voting, and reveal quiz answers.
6. **End presentation**, then view **Responses**, the **Report**, export PowerPoint or CSV, or **Archive run** and reset for next time.

### 4.2 Audience: live
1. Open the site and type the join code, or scan the QR code.
2. If the deck has a quiz, enter a name (or continue as a guest).
3. Answer each question as the presenter moves to it. Send emoji reactions any time.
4. After the session ends, see "Thank you" and the final quiz score.

### 4.3 Audience: self-paced
1. Open the shared `/p/<code>/` link.
2. Answer questions in any order; a progress bar shows how many are done.
3. Reloading keeps earlier answers. A thank-you card appears when everything is answered.

### 4.4 Remote control
In the presenter screen click **Remote**, then scan the QR code on a phone. The phone page has next / previous, lock voting and timer controls.

### 4.5 Forms
1. **Forms** → create blank or from a template → build questions (autosaves).
2. **Publish** and share the link or QR code.
3. Respondents fill and submit once. Closed or already-submitted forms show a friendly message.
4. Owner opens **Responses** and exports CSV or Excel.

### 4.6 Real-time architecture
Browser ↔ WebSocket `/ws/p/<code>/` ↔ Channels group per presentation ↔ database. Audience messages (answer, nickname, reaction) are validated by the server. Presenter messages (next, previous, toggle voting, timer, end) are accepted only from the owner or a valid remote token. Results are broadcast to everyone, and the audience gets masked results while voting is open.

---

## 5. Page by page

### Public pages
| Page | URL | Content |
|---|---|---|
| **Home** | `/` | Dark navbar (Features, Use Cases, How it works, FAQ, Log in) and a mobile menu. Hero: tagline and the public "Enter join code" box on the left, the **login card** on the right (below the hero on phones). Question-formats section, presenter remote section, use cases, three-step how-it-works, FAQ, a "Log in" banner and footer. Signed-in users are redirected to the dashboard. |
| **Join** | `POST /join/` | Validates the code (5 wrong tries per minute allowed), then opens the audience page. |
| **Log in** | `POST /login/` | Handled by the home page login card (a failed login shows the home page again with the error). `/accounts/login/` and `GET /login/` redirect to `/`. |
| **404 / 500** | any bad URL | Friendly error pages. |

### Audience pages
| Page | URL | Content |
|---|---|---|
| **Live audience** | `/v/<code>/` | Header with a LIVE badge, optional timer bar, name card (quiz decks only), the current question card (themed and branded), a reaction bar, a "Session concluded" card with final score. |
| **Self-paced** | `/p/<code>/` | Intro card, progress bar, one card per question, thank-you card. |
| **Respondent form** | `/f/<share code>/`, `/forms/<code>/` | The form with sections, validation messages, a submit confirmation or "already submitted" / "closed" pages. |

### Presenter workspace (signed-in, with sidebar and hamburger drawer on mobile)
| Page | URL | Content |
|---|---|---|
| **Dashboard** | `/dashboard/` | Workspace stats, recent presentations and forms, quick actions. |
| **Presentations** | `/presentations/` | Grid of decks with themed cover thumbnails, buttons for Generate with AI, Import PowerPoint, New blank, Generate Form, and the templates gallery. |
| **New presentation** | `/presentations/new/` | Title and a visual theme picker. |
| **Editor** | `/presentations/<id>/` | Tab bar (Edit, Responses, Report, History). Slide list with thumbnails (drag, duplicate, edit, reset answers, delete with undo). A right panel with settings (title, theme, branding and background, right-to-left, self-paced, address limit) and the "Add a question" builder (icon type picker, options, quiz correct answer, scale labels, image, private notes). |
| **Present live** | `/presentations/<id>/present/` | Ready screen first (join code, QR, Start). Then: toolbar (Join pill, Full screen, ⋯ More, End presentation), question counter and progress, "in room" and "answers" counters, the themed slide canvas with the live chart or cloud, presenter notes card, and a control bar (previous, hide results, lock voting, next). |
| **Presenter remote** | `/presentations/<id>/remote/` | Phone-friendly controls. Needs the signed token link. |
| **Responses** | `/presentations/<id>/responses/` | Totals, per-question tables and per-participant answers, with delete controls. |
| **History** | `/presentations/<id>/sessions/` | Archived runs with counts, a **View results** page and a **CSV** download for each. |
| **Report** | `/presentations/<id>/report/` | Printable summary with tables and charts for every question. |
| **Slide themes** | `/themes/` | Gallery of the five themes with eight slide designs each and a sample PowerPoint download per theme. |
| **Forms dashboard** | `/forms/` | All forms with status, response counts and actions. |
| **Form editor** | `/forms/<id>/edit/` | Section and question editor with autosave, settings and publish toggle. |
| **Form responses** | `/forms/<id>/responses/` | Summary and individual responses, delete, CSV and Excel export, QR code. |
| **Profile** | `/profile/` | Username and account details; **Change password** at `/profile/password/`. |
| **Platform admin** | `/platform-admin/` | Staff only: user list, activate or deactivate, platform totals. |

### Endpoints worth knowing
`/healthz` (health check), `/robots.txt`, `/presentations/<id>/export.pptx?theme=…`, `/presentations/<id>/export.csv`, `/themes/<key>/sample.pptx`, `/presentations/<id>/qr.svg`, `/ws/p/<code>/` (WebSocket).

---

## 6. Data model (summary)
- **Presentation**: owner, title, join code, current slide, theme, accepting responses, address limit, self-paced, brand colour, brand logo, right-to-left.
- **Slide**: type, question, order, voting open, image, scale settings, required (forms), cached AI summary. **Option**: text, order, is-correct.
- **Participant** (anonymous id + nickname), **Response** (option / value / text, points, hidden flag, hashed address), **SessionInstance** (archived run snapshot).
- **Form** module: Form, FormSection, FormQuestion, FormOption, FormGridRow/Column, FormResponse, QuestionResponse.

---

## 7. Running and deploying
- **Run locally:** activate `venv`, `python manage.py migrate`, then `python -m daphne -b 127.0.0.1 -p 8000 config.asgi:application`.
- **Tests:** `python manage.py test polls`.
- **Deploy:** `render.yaml` and a `Dockerfile` are included (Postgres + Redis). Set `SECRET_KEY`, `ALLOWED_HOSTS`, `DATABASE_URL`, `REDIS_URL`, `DEBUG=0`.

## 8. Known gaps
- Uploaded images, logos and backgrounds need persistent storage on free hosting (the disk resets on restart). Set `AWS_STORAGE_BUCKET_NAME` (+ keys, optional `AWS_S3_ENDPOINT_URL` for Cloudflare R2) to use S3-compatible storage. This is built but not tested against a real bucket.
- No email, so no password-reset by email.
- No team workspaces, payments, integrations or a public API.
- Exported PowerPoint files were checked with an approximate renderer, not in real PowerPoint.
