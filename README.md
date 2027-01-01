# loops

Loops: a read-only dashboard for loops, which are recurring scheduled agent runs. Each run
writes a few JSON records to a log store (VictoriaLogs): a start, a finish with its outcome and
a summary, and sometimes a longer report. This app reads those records into its own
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
- **A loop's prices**, for a loop that follows some: the cheapest and middle price each day, every
  item listed now with its link, price and price history, and the items that have gone.
- **Runs**: every run of every loop, filtered by loop and outcome.
- **Reports**: figures for the loops that still run, over this week and the 12 whole weeks
  before it: how many runs were due and how they ended, each loop's reliability, how often it
  changes something, how often it asks for a person, the time its runs took, and the failed and
  missed runs of each week. A loop has a reliability once 10 of its runs were due, and a share
  of runs that changed something once 10 have finished. Each list shows 10 loops and says how
  many it leaves out. Retired loops are in no figure.
- **Reads**: this app's own reads of the log store.

A summary can have up to three parts with an empty line between them: a headline, its
findings as a paragraph on one line, and one fact per line with two spaces between the label and value. Lists show the
headline. The loop and run details show the findings under it and put the rows first in the facts
table. Other summaries stay as written.

A loop is **stale** when its last successful run (or, with none, its first record) is older
than the allowance its records name; only the outcomes `changed` and `nothing` are successes.
A start with no finish shows as running until that allowance has passed.

A loop is **retired** when a retire record is newer than its last start. A loop deleted from the
catalogue without one counts as retired once it has sent no record for 28 days, as the recorder's
own status and the stale alert then no longer have it: its last failure or request leaves Today and
Needs you, and its runs stay. This needs a good read of the catalogue after its last record and of
the log store after the 28 days. If it sends a record or is in the catalogue again, it is a loop again.

The report is written by an agent that may have read mail and web pages, so it is drawn from a
small Markdown subset (headings, paragraphs, lists, bold, italics, code, tables) with
everything escaped. Markdown links and images stay plain text. A bare `https://` address, in a
report, a summary or a needs-you text, is a link that shows exactly where it goes.

## Where the data comes from

| Source          | What                                                      | Setting                            |
| --------------- | --------------------------------------------------------- | ---------------------------------- |
| VictoriaLogs    | each loop's records, stream `{app="<app>",loop="<slug>"}` | `LOOPS_LOGS_URL`, `LOOPS_LOGS_APP` |
| GitHub REST API | the catalogue: `loops/<slug>/prompt.md` in one repository | `LOOPS_REPO`, `LOOPS_GITHUB_TOKEN` |

Limit inserts into this stream to trusted writers. At ingest, verify each writer's
identity and allow it to set `loop` only to its own slug. Apply that rule to every
event, including missed runs and retirements. Loopwatch uses `app` to select
records and `loop` to assign them. Neither label identifies the writer. A signature does:
see [Signed run records](#signed-run-records).

From each prompt file only three lines are kept: `Name:`, the loop's name as people see it
(without one, `disk-health` is shown as "Disk health"), `Schedule:` (a five-field cron line, UTC)
and `Purpose:`. The prompt itself is never stored or shown. The catalogue is
optional: a loop in neither still shows from its records. The token needs read access to the
repository's contents and nothing else.

## Settings

| Name                     | Default       | What                                               |
| ------------------------ | ------------- | -------------------------------------------------- |
| `LOOPS_LOGS_URL`         |               | base address of the log store                      |
| `LOOPS_LOGS_APP`         | `loops`       | the `app` label the loops' records carry           |
| `LOOPS_RECORD_KEYS`      |               | `<loop>=<key>` for each loop with a key of its own |
| `LOOPS_RECORD_KEY`       |               | the key of every other loop                        |
| `LOOPS_UNSIGNED_RECORDS` | `accept`      | `accept` or `refuse` a record without a signature  |
| `LOOPS_REPO`             |               | `owner/name` of the catalogue repository           |
| `LOOPS_GITHUB_TOKEN`     |               | read-only token for that repository                |
| `LOOPS_PUBLIC_URL`       |               | the address people open; its host is always served |
| `LOOPS_ALLOWED_HOSTS`    |               | other hostnames to serve, comma separated          |
| `LOOPS_TZ`               | `UTC`         | the time zone times are shown in                   |
| `LOOPS_SCHEDULE`         | `*/5 * * * *` | when the app reads the log store                   |
| `LOOPS_DATA`             | `./data`      | where the database lives                           |

## Signed run records

A loop's record can carry a signature, and the app verifies it with the key of the loop that the
record names. Without a key here, records are read as they always were.

A signed record has three more fields, all text:

- `sig_version`: `1`.
- `sig_time`: when it was signed, in whole seconds since 1970 (ten digits).
- `sig`: HMAC-SHA256 as 64 lowercase hexadecimal characters, over these bytes in UTF-8, where every
  line ends with one line feed, the last one too:

```text
<app>/run/1
<loop>
<run>
<event>
<sig_time>
<name> <length of the value in bytes>
<value>
```

The last two lines are there once for every other field of the record, in the order of the names,
with these rules:

- Every value is text. A field whose value is empty is left out, as are fields whose names start
  with `_`. The other names are lowercase letters, digits and `_`, starting with a letter.
- `summary` counts under that name, also when the log store hands it back as `_msg`.
- `<run>` is letters, digits, `:` or `-`, and an empty line for an event that belongs to no run.
- `tests/test_signed.py` has a complete example.

A key is used as it stands, as text: 32 or more letters, digits or `_ + / = -`. `LOOPS_RECORD_KEYS`
has one entry for each loop, with spaces or line ends between them, so one field of a secret can
hold it and reach the app as an environment variable (`secretKeyRef`). While a key changes, write
both with a comma between them and no space:

```text
disk-health=<key>
mail-poll=<new key>,<old key>
```

A loop with an entry is held to its own key: the shared `LOOPS_RECORD_KEY` does not fit it. With only
the shared key everything works too, but then a signature says that one of the loops made the record,
not which one. The same is true of loops whose jobs can read each other's keys.

| Record                                     | No key at all | `accept` | `refuse` |
| ------------------------------------------ | ------------- | -------- | -------- |
| signature fits                             | taken         | taken    | taken    |
| signature wrong, incomplete or out of time | taken         | refused  | refused  |
| no signature                               | taken         | taken    | refused  |
| any, for a loop that has no key            | taken         | taken    | refused  |

- A signature is in time when it was made in the last 28 days and no more than 10 minutes ahead of
  the app's clock.
- A signed record is dated by `sig_time`, so one that arrives again changes nothing. Of two for the
  same run and event the one signed last stays, and one without a checked signature never replaces it.
- Every event is checked. The programs that write `missed` and `prices` records sign them as well,
  each with the key of the loop it names.
- What was stored before stays. With `refuse`, an older record without a signature that arrives late
  changes nothing.
- `refuse` without any key stops the app at start-up, as does a key or an entry of another shape.

A refused record is never silent. The log names the loop, the event and the reason, the read shows as
incomplete, and the loop is under **Needs attention** in Today until a later record of it is taken.
Its last success gets older as if no record had come, so it turns **Stale** at the same time. While
there is a key, `/metrics` has two more series, with the labels `loop`, `event` and `result` (`signed`,
`unsigned` or `refused`; `unsigned` includes a signature that could not be checked for want of a key):

- `loops_run_records`: how many there were in the last read.
- `loops_run_record_last_timestamp_seconds`: the time of the newest one. It stays when a later read
  has none.

A name the app has not seen before counts as `(unknown)`; the log has it. For an alert on loops that
are late, use `loops_loops_stale`: it follows only the records that were taken.

To switch it on:

1. Make a key for each loop (`openssl rand -hex 32`). Give each loop's job its own key and no
   other loop's. The app takes the records as before. Check that a new record in the log store has
   the three fields.
2. Set `LOOPS_RECORD_KEYS`, `LOOPS_RECORD_KEY` or both here. The next read goes back 28 days, so the
   metrics show at once which loops sign. No series with `result="refused"` should be there.
3. Wait until, for every event of every loop that still runs, the newest `signed` time is later than
   the newest `unsigned` one. A weekly loop takes a week. Then set `LOOPS_UNSIGNED_RECORDS=refuse`.

To go back, undo the steps from the last to the first. The first read with a new key, without any key
again, or after `refuse` is taken away also goes back 28 days, so it takes what fits only now.
Taking out the entry of one loop while other keys stay does not: what was refused for that loop
before the last hour stays out.

To add a loop, give its job a key and add its entry here before its first run. To change a key, write
`<loop>=<new key>,<old key>` here, then give the job the new key, and take the old one out here after
its next run. If someone else may know the old key, write only the new one, and at once.

## Price records

A loop, or a job that reads for it, can have the prices it finds kept. One record in the loop's
own stream is one read of one source:

| Field      | What                                                                                                    |
| ---------- | ------------------------------------------------------------------------------------------------------- |
| `event`    | `prices`                                                                                                |
| `read_at`  | when the source was read, UTC, to the second; the same source and time again is ignored                 |
| `source`   | the site's name                                                                                         |
| `complete` | `true` when every listing was read; only then can an item count as gone                                 |
| `money`    | the currency sign, the same in every read of a loop                                                     |
| `mark`     | optional: a price to compare with, named by `mark_label`                                                |
| `items`    | a JSON list of `{"url", "title", "detail", "price"}`, `https` links only; empty only in a complete read |

## Linking to a run

`/loops/{slug}/runs/{run}`, with the `run` value of the loop's own records, opens that run's page.
A loop's mail uses it, and a mail already sent keeps it, so the address does not change. Before the
run's records are read it shows a page that says so.

`/open?to=/loops/{slug}/runs/{run}&phone=runs/{slug}/{run}` opens the same run in the phone app on an
iPhone or iPad, once the last phone to call `/api/v1` had version 0.3.0 or later of the app, the
first that opens the link. Anything else gets the page, which includes an older app and an iPad
whose browser calls itself a Mac. For a loop's own page: `to=/loops/{slug}` and `phone=loops/{slug}`.

## For a phone app

Today lists outstanding requests and current problems first, including ones from previous days.
Each other active loop gets one row for its latest change finished today in `LOOPS_TZ`.
A later quiet check leaves that update in place. A Report by itself does not count as news.

Read-only JSON under `/api/v1`: `today`, `needs`, `loops`, `loops/{slug}`, `loops/{slug}/prices`, `runs` (with the page's
`loop` and `outcome` filters), `runs/{id}`, `loops/{slug}/runs/{run}` (a run by the ID its loop
knows), `reports` (the sections of the Reports page), `reads` and `status`. Every label, tone and time wording is sent ready to show; a report
is sent as `report_blocks`. When what a loop wrote contains a link, loop and run details
include it marked beside the original: `needs_html` for `needs_human`, `summary_html`, `findings_html`,
and `html` beside the `value` in a row of `lines`. FieldKit escapes the text and links only visible
HTTPS addresses, just as on the page. Examples are in
`tests/fixtures/phone/`. A phone registers and removes its device token with `PUT` and
`DELETE /api/v1/devices/{token}`. Any phone request also keeps the version of the app that called,
for diagnostics. The loop detail includes its alert label, enabled value and revision.
Send the new boolean and last revision to `PUT /api/v1/loops/{slug}/alerts`. A stale
write returns 409. The switch affects this loop across registered phones.

A run that asks for a person sends one **Needs you** notification to registered phones,
even when routine alerts are off. It shows the loop's name and up to 500 characters of
`needs_human`. Tap it to open the run and read the full request. The same notification
takes the place of the usual alert, which has the loop's name, the run's headline and up to 240
characters of its findings, with the outcome first when the run was partial or failed. The figures,
the Report and the saved state stay out of alerts.

The switch controls alerts for changes, partial runs and failures. A **Nothing to do**
run stays in history and sends an alert only if it asks for a person.
Daily and less frequent loops start on. Frequent and unknown schedules start off.
The first successful read is silent. Subsequent finishes use the run ID for a durable
delivery receipt, so overlapping reads and restarts do not repeat an accepted alert.
Turning routine alerts off cancels outstanding retries for those outcomes. Read crashes are
reported separately. Set `APNS_TOPIC`, `APNS_KEY_ID`, `APNS_TEAM_ID` and
`APNS_PRIVATE_KEY_B64` to enable native delivery. Loops ignores `APPRISE_URLS`.
The phone can read history at `/api/v1/notifications`.

A phone that has not opened the app for 90 days is dropped at the next send and registers again
when it is opened. `APNS_KEEP_DAYS` changes the number of days; `0` keeps every phone.
`push-phones` lists the registered phones and `push-forget` removes one (see Run it).

## Run it

```sh
python -m loops serve                 # pages on :8080 and the scheduled reads
python -m loops sweep                 # one read now
python -m loops push-phones           # the registered phones: start of the token, when last seen
python -m loops push-forget a1b2c3d4  # remove the one phone whose token starts with that
```

`GET /metrics` exports `loops_last_success_timestamp_seconds`, the finish time of the last
read in which the log store answered: alert on its age. With a key for signed records it has two
more series, described under [Signed run records](#signed-run-records).

To look at the pages with invented data and no network:

```sh
uv run --no-project --with-requirements requirements.txt --with-requirements requirements-dev.txt python scripts/demo.py
```

## Tests

```sh
uv run --no-project --with-requirements requirements.txt --with-requirements requirements-dev.txt python -m pytest -q
```
