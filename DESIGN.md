# Design

The visual system for the RegThreads UI (`src/regthreads/api/templates`, `static/app.css`,
`static/tour.js`). Read it before adding a page. Product context is in `PRODUCT.md`; the page list and
API contract are §7.

## The idea

Glass panes over a quiet field of colour. One **timeline** of the next 120 days sits at the top of the
briefing, a **dial** below it counts down to the date the reader should act on first, and everything
answers to what the reader says their company is. The direction and the palette were chosen by the
owner from an interactive prototype (decision.md D-089).

## Color: "Sleek and Futuristic"

Five colours, from the Visme article's scheme 16: `#2C3532` `#106466` `#D8B08C` `#FFCB9B` `#D2E9E3`.

| Token | Job |
|---|---|
| `--ink` `#2C3532`, `--ink-2`, `--ink-3` | Text. Solid `--ink` is also every primary button and selected control. |
| `--teal` `#106466` | Links, the brand mark, and a date that is **later** than 30 days. |
| `--soon` `#FFCB9B` with `--soon-edge` `#D8B08C` | A date **within 30 days**. Always carries dark text and a sand edge so it holds on a pale ground. |
| `--bg`, tinted from `#D2E9E3` | The ground. `--glass` panes sit on it. |
| `--mute` | A date that does not apply to the reader. |
| `--sand-ink`, `--sand-wash` | Things to check: a moved deadline, no date yet, a source not responding. Derived from the sand; there is no red in this system. |

Colour is never the only signal: every state also has words ("Applies to you", "Open for comments",
"No date yet"). Dark mode keeps the same roles on a deep green-black ground.

## Type

Hanken Grotesk (variable, self-hosted, OFL), one family. Display sizes are tight (`-0.035em`) and heavy (760);
body is 15px. `tabular-nums` is on globally. Reference numbers stay in the same face.

## Layout

- **Top bar.** A floating glass pill: brand, two links, search, monitor status, tour.
- **Hero.** The count of deadlines in the next 30 days, then who the reader is.
- **Timeline** (`.horizon`). Each date is a circle carrying the day of the month. Position uses
  `horizon_pos()`, which gives near dates more room; month ticks use the same function. Choosing a
  circle is a link (`?pick=`) that HTMX swaps in place, so it works without script.
- **Panes** (`.grid`). The dial, what is new, monitor health, and undated rules.
- **Every date ahead** and **Everything published** are date-led lists (`.slot`: date on the left,
  items on the right), shared with thread timelines.
- Radius: 28px panes, 14px buttons, full pills for chips and filters. One shadow, tinted teal.

## The guide and the tour

- `#guide` is a collapsed section under the hero: what the product does, three steps, and the words
  the reader will meet. It is always there.
- `tour.js` runs once on a first visit (remembered in `localStorage`), spotlighting the real panes one
  at a time. It can be replayed from the top bar or from the guide, and the page stays usable under
  it. Nothing else on the page depends on it.

## Motion

State only. Press feedback `scale(0.97)`; the picker and tour card ease in over 180–450ms; a filter
change fades the page while it reloads; the background drifts over 40 seconds. Everything collapses
under `prefers-reduced-motion`, and the glass falls back to solid under
`prefers-reduced-transparency`.

## Words

Plain ones. "Applies to you", not "addressed"; "deadline", not "effective date"; "Open for comments",
not "consultation"; "story", not "thread"; "Is it working?", not "monitor". Say what the system does
not know ("Could not tell who it applies to", "No date yet") instead of letting it read as "no".

## Stack notes

No client framework and no build step (§7). HTMX swaps `#main`; the profile picker is the native
Popover API; the tour is one small vanilla script. Icons are a handful of Tabler outlines inlined in
`_ui.html`.
