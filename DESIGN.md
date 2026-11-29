# LivePoll UI system

The interface is implemented in `polls/static/polls/css/style.css`; the Django templates under
`polls/templates/` are the screen mockups and use the same production components. Font loading is
local/system-first (Inter, then Avenir/Segoe UI) so the app does not depend on a remote font service.
The landing hero uses the user-supplied 1920×1080 MP4 at
`polls/static/polls/video/hero.mp4` as a muted, looping background. A Pexels still frame remains as
the fallback poster and is credited on-screen; see its [source page](https://www.pexels.com/video/conference-16848788/)
and [license](https://www.pexels.com/license/).

## Screens and responsive behavior

- **Join / landing:** a full-bleed, cinematic hero with an audience video, three LivePoll message
  slides, oversized masked titles, a mist-wipe transition, drifting cloud layers, and a circular
  poll/quiz/word-cloud rail. The white join-code bar and create-poll link stay prominent over the
  hero; an Ocean-tinted feature-card section follows below. The rail becomes compact on phones.
- **Sign up / log in:** centered, single-column card with labeled inputs, primary submit, and a
  secondary account-switch link.
- **Dashboard:** two-column presentation-card grid that collapses to one column; each card shows
  theme, question count, join code, Edit, and Present. The empty state gives a direct create action.
- **Editor:** question cards with numbered order, type badge, content summary, and labeled reset /
  delete actions. The add-question form reveals options for polls/quizzes and range/labels for
  scales. AI generation is optional. Settings expand to title, five theme swatches, an accessible
  theme select, and the per-network audience limit. CSV export and presentation controls are in the
  page header.
- **Presenter / projector:** large join code and QR banner, live question stage, progress, answer
  count, chart/word-cloud/text-answer presentation, quiz leaderboard, AI actions, and a persistent
  Previous / Lock / Next control bar. The fullscreen control fills the display; the selected theme
  controls both light and Midnight (dark) projector treatments. Poll and quiz answers use horizontal
  bars; scale answers use vertical bars and an average; word clouds scale words to frequency; text
  answers use responsive masonry columns. Quiz reveals label the correct answer and the audience's
  choice in words as well as color.
- **Audience / phone:** single-column, thumb-friendly cards for waiting, quiz nickname, poll/quiz
  choices, scale values, text/word responses, confirmation, and closed/reconnecting states. Choice
  and scale targets are at least 48px high and text actions stack on mobile.
- **Error / loading states:** the join form's Django message presents an unknown code as an alert;
  WebSocket connection, presenter loading, empty questions/results, locked voting, and reconnecting
  each have visible text and live-region announcements.

## Components

- **Buttons:** 48px primary buttons, outlined/soft secondary buttons, compact 40px variants, and
  icon-only 44px actions with accessible names. Disabled actions remain visibly disabled.
- **Inputs:** 48px minimum height, 11px corners, clear labels, helpful placeholder contrast, and a
  3px visible focus ring.
- **Cards:** white/theme card surface, 14–20px corners, subtle border and low-elevation shadow.
- **Badges:** pill-shaped question-type and status labels; color is paired with visible text.
- **Option and scale buttons:** large bordered touch targets with distinct hover, selected, disabled,
  correct, and incorrect states. Reveal text includes ✓ Correct answer / ✕ Your answer.
- **Charts:** eight theme-controlled categorical colors. Bars animate in; axis labels use the
  regular text color. The quiz reveal includes an explicit correct-answer note.

## CSS tokens

Ocean is the default across the app, including newly created presentations. A presentation can
still use one of the other four themes when selected in its settings. Each theme defines `--bg`,
`--card`, `--text`, `--muted`, `--border`, `--primary`,
`--primary-dark`, `--on-primary`, `--soft`, `--soft-hover`, `--chosen`, `--danger`, `--success`,
`--shadow`, and `--c1` through `--c8`. The chart sequence in each row is c1–c8.

| Theme | bg | card | text | muted | border | primary | primary-dark | on-primary |
|---|---|---|---|---|---|---|---|---|
| Indigo | `#f6f7fb` | `#ffffff` | `#20213a` | `#65677d` | `#e5e6ef` | `#5145e5` | `#4034c4` | `#ffffff` |
| Emerald | `#f6f7fb` | `#ffffff` | `#20213a` | `#65677d` | `#e5e6ef` | `#067647` | `#055d39` | `#ffffff` |
| Sunset | `#fff8f2` | `#ffffff` | `#20213a` | `#65677d` | `#e5e6ef` | `#b54708` | `#8f3908` | `#ffffff` |
| Ocean | `#f4f8f8` | `#ffffff` | `#14283a` | `#52697a` | `#d9e4e6` | `#087e8b` | `#06636d` | `#ffffff` |
| Midnight | `#0c1222` | `#151e32` | `#f0f3ff` | `#a6b0c5` | `#2b3650` | `#a5b4fc` | `#c7d2fe` | `#171b35` |

| Theme | c1 | c2 | c3 | c4 | c5 | c6 | c7 | c8 |
|---|---|---|---|---|---|---|---|---|
| Indigo | `#5145e5` | `#0077b6` | `#07805b` | `#b54708` | `#c4325e` | `#7048c8` | `#146c94` | `#5b6b16` |
| Emerald | `#067647` | `#087f8c` | `#497d18` | `#a64b00` | `#b4234d` | `#6741a5` | `#086c9a` | `#817100` |
| Sunset | `#b54708` | `#b4234d` | `#9c5b00` | `#8b3f91` | `#067647` | `#245caa` | `#087f8c` | `#7048c8` |
| Ocean | `#2d6cdf` | `#087e8b` | `#067647` | `#b54708` | `#b4234d` | `#5145b8` | `#5b6b16` | `#7048c8` |
| Midnight | `#a5b4fc` | `#67d4ff` | `#6ce9a6` | `#ffcb70` | `#ff8eaa` | `#c4a4ff` | `#60d4c2` | `#e8e97b` |

## Layout and typography

- Spacing scale: 4, 8, 12, 16, 24, 32, 48, 64px (`--space-1` … `--space-8`).
- Corner scale: 10px small controls, 14px standard cards, 20px feature/stage cards, pill badges.
- Type scale: 12px helper labels, 13–14px metadata, 16px body, 18–22px section headings,
  32–45px page headings, and responsive 32–69px landing/presenter headlines.
- Main content max width is 1120px; presenter content max width is 1600px. At 680px and below,
  editor/dashboard grids collapse and audience controls use a single-column mobile layout.

## Motion and accessibility

- Page sections reveal on entry with a short, staggered fade/raise; the hero video is muted and
  decorative, while the overlaid live-poll preview remains readable.
- Results bars grow in over 300ms in the live chart and 750ms in the landing feature cards.
- New questions and audience options rise in over 280–360ms; answer cards and words fade/pop in over
  240–320ms; leaderboard rows slide in over 260ms.
- The landing hero introduces title words with a stagger, auto-advances its accessible rail every
  5.2 seconds, and reveals the next message with a 1.25-second right-to-left mist wipe. Cloud drift
  and parallax are subtle; pointer hover, keyboard focus, a pause control, and reduced-motion settings
  all stop autoplay.
- Button and progress feedback uses short 160–450ms transitions. Motion is never required to
  understand state. Under `prefers-reduced-motion`, the hero video pauses and hides behind its poster,
  and transitions/animations are reduced to near-zero.
- Body text and controls use high-contrast theme values; success/danger states also include explicit
  icons and labels. Focus rings are always visible for keyboard users, fields have labels, status
  changes use live regions, and interactive targets meet or exceed 44px.
