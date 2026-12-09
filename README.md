# loopwatch

Loops: a read-only dashboard for loops, which are recurring scheduled agent runs. Each run
writes a few JSON records to a log store (VictoriaLogs): a start, a finish with its outcome and
a one-line summary, and sometimes a longer report. This app reads those records into its own
SQLite database, keeps them for good (the log store keeps 28 days) and shows them.

It decides nothing and changes nothing outside its own database. The one button, **Read now**,
starts a read of the log store. It has no sign-in of its own: put every path except `/health`
and `/metrics` behind one.

## Pages

- **Needs you**: one item per loop whose newest finished run asked for a person, with what it
  asked, when, and a link to the run.
- **Loops**: every loop with its purpose, state (OK, Stale, Failed, Partial, Running, Retired),
  newest summary, last run, schedule and next due time. Retired loops are folded away at the
  bottom.
- **A loop's page**: its facts, a link to its prompt on GitHub, and its runs, newest first.
  A scheduled time at which no run started is a row of its own.
- **A run's page**: outcome, summary, times, the sources it covered and those blocked, what it
  needs from a person, its note, model and saved state, and its report.
- **Runs**: every run of every loop, filtered by loop and outcome.
- **Reads**: this app's own reads of the log store.

A loop is **stale** when its last successful run (or, with none, its first record) is older
than the allowance its records name; only the outcomes `changed` and `nothing` are successes.
A start with no finish shows as running until that allowance has passed.

The report is written by an agent that may have read mail and web pages, so it is drawn from a
small Markdown subset (headings, paragraphs, lists, bold, italics, code, tables) with
everything escaped. Links and images stay plain text.

## Where the data comes from

| Source          | What                                                        | Setting                                    |
| --------------- | ----------------------------------------------------------- | ------------------------------------------ |
| VictoriaLogs    | each loop's records, stream `{app="<app>",loop="<slug>"}`   | `LOOPWATCH_LOGS_URL`, `LOOPWATCH_LOGS_APP` |
| GitHub REST API | the catalogue: `loops/<slug>/prompt.md` in one repository   | `LOOPWATCH_REPO`, `LOOPWATCH_GITHUB_TOKEN` |

From each prompt file only the `Schedule:` line (a five-field cron line, UTC) and the
`Purpose:` line are kept. The prompt itself is never stored or shown. The catalogue is
optional: a loop in neither still shows from its records. The token needs read access to the
repository's contents and nothing else.

## Settings

| Name                      | Default       | What                                                          |
| ------------------------- | ------------- | ------------------------------------------------------------- |
| `LOOPWATCH_LOGS_URL`      |               | base address of the log store                                 |
| `LOOPWATCH_LOGS_APP`      | `loops`       | the `app` label the loops' records carry                      |
| `LOOPWATCH_REPO`          |               | `owner/name` of the catalogue repository                      |
| `LOOPWATCH_GITHUB_TOKEN`  |               | read-only token for that repository                           |
| `LOOPWATCH_PUBLIC_URL`    |               | the address people open; its host is always served            |
| `LOOPWATCH_ALLOWED_HOSTS` |               | other host names to serve, comma separated                    |
| `LOOPWATCH_TZ`            | `UTC`         | the time zone times are shown in                              |
| `LOOPWATCH_SCHEDULE`      | `*/5 * * * *` | when the app reads the log store                              |
| `LOOPWATCH_DATA`          | `./data`      | where the database lives                                      |

## For a phone app

Read-only JSON under `/api/v1`: `needs`, `loops`, `loops/{slug}`, `runs` (with the page's
`loop` and `outcome` filters), `runs/{id}`, `reads` and `status`. Every label, tone and time
wording is sent ready to show; a report is sent as `report_blocks`. Examples are in
`tests/fixtures/phone/`.

## Run it

```sh
python -m loopwatch serve   # pages on :8080 and the scheduled reads
python -m loopwatch sweep   # one read now
```

`GET /metrics` exports `loopwatch_last_success_timestamp_seconds`, the finish time of the last
read in which the log store answered: alert on its age.

To look at the pages with invented data and no network:

```sh
uv run --no-project --with-requirements requirements.txt --with-requirements requirements-dev.txt python scripts/demo.py
```

## Tests

```sh
uv run --no-project --with-requirements requirements.txt --with-requirements requirements-dev.txt python -m pytest -q
```
