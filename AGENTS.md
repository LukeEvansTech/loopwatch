# loops agent guide

Loops: a read-only dashboard for scheduled agent runs. `README.md` covers what it shows and how
to run it; this file holds what the code does not say.

Where it differs from the family's specification (fieldkit `APP.md`, "An app that does less, or
more"): it sends outcomes and Needs you requests by native push only. Its ledger
is of Reads, shown at `/reads` by the shared runs page with `noun="read"`; `/runs` and its own
`/api/v1/runs`, registered ahead of `api.mount`, are the loops' runs; and the repository keeps
the older name `loopwatch`. One thing the specification does not cover: there is no `seen`
table, since the app stores records and watches nothing for news.

- Pipeline: `loops/sweep.py` `run()` reads the loops' records from the log store
  (`logs.py`) and, hourly, the catalogue from GitHub (`catalogue.py`), and stores them
  (`db.py`). Prices a loop follows: `prices.py`, stored from `prices` records and worded there. Freshness: `status.py`. Wording for pages and phone: `view.py`. The Reports page's figures: `reports.py`. Pages and
  `/api/v1`: `web.py` and `templates/`. The scheduler, run ledger, guard, page macros and
  metrics come from `fieldkit`; change them there, not here.
- Words: Loop, Run, Summary (the headline a run writes), findings (the sentences under it),
  Report (its longer Markdown). People see a loop's name, never its slug; `loops.name` always
  holds one. The
  app's own fetches from the log store are Reads (`/reads`), never runs.
- Before pushing:
  `uv run --no-project --with-requirements requirements.txt --with-requirements requirements-dev.txt python -m pytest -q`,
  then black, isort, flake8, pylint, ruff and mypy with the configs in `.github/linters/`.
- Run it with invented data and no network: `uv run ... python scripts/demo.py` (see the file).

## Review rules

- **Read-only.** No page or route changes anything except "Read now", which starts a read,
  the guarded alert switch and the phone's device routes, which keep or forget its token in this app's own database.
  One thing is kept on any phone request: the phone app's version, when it changed, in the same
  database. Mail links always have a web destination.
  The app never writes to the log store, to GitHub or to a loop.
- **The Report is a security boundary.** Its text was written by a model that read outside
  mail and web pages. `fieldkit.markdown` is the only code that turns it into markup: a small
  subset, every piece escaped, Markdown links and images left as plain text, no raw HTML. The
  one link it writes (`markdown.linked`) is for a bare `https://` address, whose words are the
  address itself. Do not add a Markdown library or a `| safe` filter. Summaries and needs-you
  text go through `linked`; notes and state values are plain escaped text.
- **The prompt is never stored or shown.** Only its `Name:`, `Schedule:` and `Purpose:` lines are kept;
  pages link to the file on GitHub.
- **A failed read is not an empty one.** A source that failed is recorded in `run_sources`;
  what was stored before stays. Records are kept for good and never deleted.
- **Storing a record twice changes nothing**, in any order: rows are keyed on loop and run and
  each kind of record writes its own columns.
- **What a signature covers is a contract** with the programs that write the records. The rule is in
  `loops/signed.py`; the example in `tests/test_signed.py` is the same on both sides, so a change to
  either is a new `sig_version`, never an edit. A refused record is counted, logged and shown, never
  dropped in silence.
- **Freshness follows the recorder.** `status.py` mirrors the recorder's own status rule; if
  that rule changes, change both and the tests.
- **Page and phone share their words.** Every label, tone and time wording comes from one
  function in `view.py` (a loop's prices: in `prices.py`); a phone route sends strings or null, never a code for the phone to
  word.
- **Nothing private in the repository.** No real hostnames, loop names or tokens; tests use
  invented loops and make secret-shaped values at runtime.

## Tell fieldkit what you build

When a change adds or alters something that does not come from fieldkit (a page part, a mail
part, a helper, an API shape, an alert, how a scheduled run behaves; on the phone a view, a
modifier or a setting), open an issue before you merge:

- server or web or mail: `gh issue create -R LukeEvansTech/fieldkit --label from-app`
- phone: `gh issue create -R LukeEvansTech/fieldkit-ios --label from-app`

Title: `<app>: <what it is>`. Body: what it does, the pull request, and which other apps could
use it. Do not wait for an answer; merge as usual.

fieldkit is a public repository: no personal data, prices, customer names or cluster internals
in the issue.

Not needed for wording, prompts, sources, version pins, or a fix inside logic only this app has.
