# loops agent guide

Loops: a read-only dashboard for scheduled agent runs. `README.md` covers what it shows and how
to run it; this file holds what the code does not say.

- Pipeline: `loops/sweep.py` `run()` reads the loops' records from the log store
  (`logs.py`) and, hourly, the catalogue from GitHub (`catalogue.py`), and stores them
  (`db.py`). Freshness: `status.py`. Wording for pages and phone: `view.py`. Pages and
  `/api/v1`: `web.py` and `templates/`. The scheduler, run ledger, guard, page macros and
  metrics come from `fieldkit`; change them there, not here.
- Words: Loop, Run, Summary (the one line a run writes), Report (its longer Markdown). The
  app's own fetches from the log store are Reads (`/reads`), never runs.
- Before pushing:
  `uv run --no-project --with-requirements requirements.txt --with-requirements requirements-dev.txt python -m pytest -q`,
  then black, isort, flake8, pylint, ruff and mypy with the configs in `.github/linters/`.
- Run it with invented data and no network: `uv run ... python scripts/demo.py` (see the file).

## Review rules

- **Read-only.** No page or route changes anything except "Read now", which starts a read,
  and the phone's device routes, which keep or forget its token in this app's own database.
  The app never writes to the log store, to GitHub or to a loop.
- **The Report is a security boundary.** Its text was written by a model that read outside
  mail and web pages. `markdown.py` is the only code that turns it into markup: a small
  subset, every piece escaped, Markdown links and images left as plain text, no raw HTML. The
  one link it writes (`markdown.linked`) is for a bare `https://` address, whose words are the
  address itself. Do not add a Markdown library or a `| safe` filter. Summaries and needs-you
  text go through `linked`; notes and state values are plain escaped text.
- **The prompt is never stored or shown.** Only its `Schedule:` and `Purpose:` lines are kept;
  pages link to the file on GitHub.
- **A failed read is not an empty one.** A source that failed is recorded in `run_sources`;
  what was stored before stays. Records are kept for good and never deleted.
- **Storing a record twice changes nothing**, in any order: rows are keyed on loop and run and
  each kind of record writes its own columns.
- **Freshness follows the recorder.** `status.py` mirrors the recorder's own status rule; if
  that rule changes, change both and the tests.
- **Page and phone share their words.** Every label, tone and time wording comes from one
  function in `view.py`; a phone route sends strings or null, never a code for the phone to
  word.
- **Nothing private in the repository.** No real hostnames, loop names or tokens; tests use
  invented loops and make secret-shaped values at runtime.

## Different from the other apps, on purpose

- **Names.** The repository and image are `loopwatch`; the package, identity, settings prefix
  and the name on the cluster are `loops`. The rename stopped short of the repository.
- **Runs are the loops' runs.** `/runs` and `/api/v1/runs` list what the loops ran. The app's
  own run ledger, which every other app shows at `/runs`, is at `/reads`, `/reads/now` and
  `/api/v1/reads`, because a Read is not a Run. `templates/reads.html` (the shared runs page
  with "read" wording) and the `/api/v1/runs` route registered ahead of `api.mount` exist only
  for this, and go when fieldkit lets the shared page and mount take those words and paths.
- **Nothing is sent.** No alerts, mail or push, so no Notifications tab, no `push` extra, no
  `push-test` and no `--no-notify`. A phone still registers its device through `api.mount`,
  and its alert history is empty.
- **No `seen` table.** The app stores records, it does not watch items for news.
- **A web page's `?page=` is read here** (`web.page_number`), as fieldkit's own pages read
  theirs: `api.page_number` answers a bad value in JSON, which is right for the phone only.
