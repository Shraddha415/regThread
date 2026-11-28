# Design

The visual system for the RegThreads UI (`src/regthreads/api/templates`, `static/app.css`). Read it
before adding a page. Product context is in `PRODUCT.md`; the page list and API contract are §7.

## The idea

A wall calendar. The reader's real question is "by when", so **dates organise every list** and the
page opens on a three-month calendar instead of a row of metric tiles. Scene: one person at a desk in
daylight at the start of the working day, so the default is a bright, quiet surface; dark follows the
system setting.

## Color: two inks

| Token | Job |
|---|---|
| `--ink`, `--ink-2`, `--ink-3` | All text and every interactive control. A selected filter is solid ink. |
| `--red`, `--red-wash` | **Only** a date that binds within 30 days, and a failing state. Never decoration, never a button. |
| `--paper`, `--band`, `--rule`, `--rule-2` | Surface, quiet fill, hairline, control border. Neutrals lean slightly blue. |
| `--ok`, `--warn`, `--warn-wash` | Source health and "check this against the original" only. |

Red is withheld from a date that is not addressed to the reader: it turns grey and says so in words.
Nothing is ever communicated by color alone; every state has a text label.

## Type: one family, two widths

Archivo (variable, self-hosted, OFL). UI text at normal width; **date numerals at 66% width, weight
700**, which is what makes the date gutter read as a calendar. Reference numbers use 88% width, not a
monospace. Fixed rem scale: 13, 14, 15 (body), 17, 21, 30, and 28 to 56 for date numerals.
`tabular-nums` is on globally.

## Layout

- **Date gutter.** Every list of documents is a `.slot`: a fixed-width date block on the left, items
  on the right, a hairline above. Deadlines, the change log and thread timelines all use it.
- **Calendar.** Real `<table>` month grids, Monday first. A day with a deadline is a link to that
  slot in the list (`#due-YYYY-MM-DD`).
- **Rail.** A narrow sticky column for "is it watching?" and the reader's profile. It drops below the
  content under 60rem.
- Radius: 6px on controls and chips, 10px on panels. Panels are bordered, never shadowed; the only
  shadow is on the profile popover.
- No cards as page structure, no eyebrow labels, no icon tiles, no gradient text.

## Motion

Product UI: state only. Press feedback `scale(0.97)` at 140ms; popover enters from its trigger corner
in 160ms; a filter change fades the list while it reloads; a slot reached from the calendar flashes
once. Cross-page view transitions are on. All of it collapses under `prefers-reduced-motion`.

## Words

- Say what the system does not know: "Addressee not extracted", "No effective date found", "Summary
  pending". Never let unknown read as "does not apply".
- Distinguish a compliance date from a consultation deadline in the label itself.
- The reader is "you"; their company's entity types are "who you are".
- Sample data is announced on every page while `pipeline_state['dev.seed']` exists.

## Stack notes

No client framework and no build step (§7). HTMX swaps `#main` when a filter changes; the same form
works as a plain GET without JavaScript. The profile dialog is the native Popover API. Icons are a
handful of Tabler outlines inlined in `_ui.html`.
