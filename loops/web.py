"""Pages. Sign-in is the cluster's job: the route sits behind the gateway sign-in. Every page
reads the app's own database. The writes are alert preferences, "Read now",
which starts a read of the log store, and two that fieldkit makes: a phone's device token, and
the version of the phone app that last called. Nothing here changes a loop or anything outside
the database."""

from __future__ import annotations

import datetime as dt
import math
import threading
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from fieldkit import api, design, guard, mail, markdown, metrics, pages, runs, scheduler
from fieldkit.db import DB

from . import alerts, catalogue, prices, reports, status, sweep, view
from .config import Settings
from .db import open_db

HERE = Path(__file__).parent
APP = "loops"
# The row in fieldkit's identities.json: name, accent and icon.
IDENTITY = "loops"
TABS = [
    ("needs", view.NEEDS_TITLE, "/"),
    ("loops", "Loops", "/loops"),
    ("runs", "Runs", "/runs"),
    ("reports", "Reports", "/reports"),
    ("reads", "Reads", "/reads"),
]
# What one of the app's own reads counts.
ITEMS = ("record", "records")
READ_CODES = {
    "started": ("ok", "Read started."),
    "busy": ("warn", "A read is already going."),
    "failed": ("bad", "The read stopped with an error. The app's log has the details."),
}


def source_item(row: Any, refused: int = 0) -> tuple[str, str]:
    """A source the last read could not show, for the status line. ``refused`` is how many loop
    records it did not take for their signature."""
    if row["error"] is not None or row["count"] is None:
        return "bad", f"{row['name'].capitalize()} not read: {row['error'] or 'no result'}"
    if refused and row["name"] == sweep.RECORDS:
        return "warn", f"{row['name'].capitalize()}: {refused} not taken for their signature"
    return "warn", f"{row['name'].capitalize()}: some were not in the agreed shape"


def next_read(s: Settings):
    """When the app's next scheduled read is due."""
    return scheduler.next_time(s.schedule, s.common.timezone)


# Do not expire the index exactly as a read starts. Check again promptly if it is still running.
READ_GRACE = dt.timedelta(seconds=5)


def _refresh_after(s: Settings, at: dt.datetime, running: bool) -> int:
    if running:
        return 5
    due = scheduler.next_time(s.schedule, s.common.timezone, at - READ_GRACE)
    return max(1, math.ceil((due.astimezone(dt.timezone.utc) + READ_GRACE - at).total_seconds()))


def _recent(db: DB):
    """A check on the lock can outlive a read. Recheck the row before calling it interrupted."""
    query = f"SELECT status, ({sweep.DELIVERED}) AS delivered FROM runs ORDER BY id DESC LIMIT 2"
    recent = db.all(query)
    if recent and recent[0]["status"] == "running":
        busy = runs.busy(db)
        recent = db.all(query)
        if busy and recent and recent[0]["status"] == "running":
            return True, next(iter(recent[1:]), None)
    return False, next(iter(recent), None)


def _overdue(s: Settings, last: float, at: dt.datetime, running: bool) -> bool:
    # A read may still be processing this slot. It cannot account for two missed slots.
    if running:
        since = dt.datetime.fromtimestamp(last, dt.timezone.utc)
        last = scheduler.next_time(s.schedule, s.common.timezone, since).timestamp()
    return scheduler.missed(s.schedule, s.common.timezone, last, at - READ_GRACE)


def _overview(db: DB, s: Settings, *, today: bool = False) -> dict:
    """Read the ledger before the lists so a new success cannot certify an older snapshot."""
    at = view.now()
    tz = s.common.timezone
    running, latest = _recent(db)
    last = runs.last_success(db, sweep.DELIVERED)
    if latest and not latest["delivered"]:
        state = "failed"
    elif not last:
        state = "reading" if running else "waiting"
    elif _overdue(s, last, at, running):
        state = "overdue"
    elif latest and latest["status"] == "partial":
        state = "partial"
    elif running:
        state = "reading"
    elif not db.one("SELECT 1 FROM loops LIMIT 1"):
        state = "no-loops"
    else:
        state = "healthy"
    answer = view.today(db, at, tz) if today else view.needs(db, at, tz, s.repo)
    return {
        **view.checked(answer, last, state, running),
        "refresh_after_seconds": _refresh_after(s, at, running),
    }


def _record_metrics(db: DB) -> dict[str, metrics.Family]:
    """What the check of the records' signatures found, for each loop. Only while there is a key,
    so it never reads as "none signed" where none can be checked."""
    rows = [
        ({"loop": r["loop"], "event": r["event"], "result": r["result"]}, r["n"], r["at"])
        for r in db.all("SELECT * FROM record_checks ORDER BY loop, event, result")
    ]
    times = [(labels, status.moment(at)) for labels, _, at in rows]
    return {
        "run_records": metrics.Family(
            [(labels, n) for labels, n, _ in rows],
            help="Records in the last read of the log store, by loop, event and signature.",
        ),
        "run_record_last_timestamp_seconds": metrics.Family(
            [(labels, at.timestamp()) for labels, at in times if at],
            help="Time of the newest such record, kept when a later read has none.",
        ),
    }


def create_app(  # pylint: disable=too-many-locals,too-many-statements
    s: Settings, opened: DB | None = None, start_scheduler: bool = False
) -> FastAPI:
    db = opened or open_db(s.common.db_path)
    tz = s.common.timezone
    app = FastAPI(
        title="loops",
        docs_url=None,
        redoc_url=None,
        # No login here, so no CSRF cookie: a write another site made the browser send is refused.
        dependencies=[Depends(guard.same_origin)],
    )
    tpl = Jinja2Templates(directory=HERE / "templates")
    pages.register(tpl.env, IDENTITY, TABS, tz=tz)
    tpl.env.globals["needs_title"] = view.NEEDS_TITLE
    tpl.env.filters["linked"] = markdown.linked
    design.mount(app)

    def base() -> dict:
        last = db.one("SELECT * FROM runs ORDER BY id DESC LIMIT 1")
        # What the last read could not show, so a stale page says which part is stale.
        unread = (
            db.all(
                "SELECT name, count, error, partial FROM run_sources WHERE run_id = ?"
                " AND (error IS NOT NULL OR count IS NULL OR partial) ORDER BY name",
                last["id"],
            )
            if last
            else []
        )
        refused = db.one("SELECT SUM(n) n FROM record_checks WHERE result = 'refused'")["n"] or 0
        return {
            "version": s.common.version,
            "sign_out_url": s.common.sign_out_url,
            "last": last,
            "running": runs.busy(db),
            "status_extra": [source_item(u, refused) for u in unread],
        }

    def page(request: Request, name: str, nav: str, **ctx):
        found = ctx.get("needs") or view.needs(db, view.now(), tz, s.repo)
        counts = {"needs": found["count"] or None}
        return tpl.TemplateResponse(request, name, {**base(), "nav": nav, "counts": counts, **ctx})

    def loop_row(slug: str):
        if not catalogue.SLUG.fullmatch(slug):
            return None
        return db.one("SELECT * FROM loops WHERE slug = ?", slug)

    def run_row(run_id: str):
        if not (run_id.isascii() and run_id.isdigit() and len(run_id) < 16):
            return None
        return view.one_run(db, "id = ?", int(run_id))

    @app.get("/", response_class=HTMLResponse)
    def needs(request: Request):
        return page(request, "needs.html", "needs", needs=_overview(db, s))

    @app.get("/loops", response_class=HTMLResponse)
    def loops(request: Request):
        return page(request, "loops.html", "loops", loops=view.loops(db, view.now(), tz, s.repo))

    @app.get("/loops/{slug}", response_class=HTMLResponse)
    def loop(request: Request, slug: str):
        row = loop_row(slug)
        if row is None:
            raise pages.not_found("Loop not found", "Open Loops", "/loops")
        at = view.now()
        item = view.loop_item(db, row, at, tz, s.repo)
        q = request.query_params.get("q", "").strip()
        found = view.run_list(db, at, tz, pages.page_number(request), loop=slug, q=q, clamp=True)
        return page(
            request,
            "loop.html",
            "loops",
            loop=view.loop_detail(item),
            prices=prices.link(db, slug),
            runs=found,
            pg=pages.pager(found["page"], view.PER_PAGE, found["total"]),
            query={"q": q},
            empty=view.runs_empty(q=q),
        )

    @app.get("/loops/{slug}/prices", response_class=HTMLResponse)
    def loop_prices(request: Request, slug: str):
        row = loop_row(slug)
        if row is None:
            raise pages.not_found("Loop not found", "Open Loops", "/loops")
        item = view.loop_item(db, row, view.now(), tz, s.repo)
        return page(request, "prices.html", "loops", loop=item, prices=prices.view(db, slug, tz))

    # The address a loop's mail carries. Mails already sent keep it, so it must not change.
    @app.get("/loops/{slug}/runs/{run}", response_class=HTMLResponse)
    def mailed_run(request: Request, slug: str, run: str):
        row = db.one("SELECT id FROM loop_runs WHERE loop = ? AND run = ?", slug, run)
        if row is not None:
            target = f"/runs/{row['id']}"
            if request.query_params.get("fk_open") == f"runs/{slug}/{run}":
                target = pages.href(target, fk_open=f"runs/{slug}/{run}")
            return RedirectResponse(target, status_code=302)
        if not (catalogue.SLUG.fullmatch(slug) and alerts.RUN_ID.fullmatch(run)):
            raise pages.not_found("Run not found", "Open Runs", "/runs")
        known = loop_row(slug)
        return page(
            request,
            "waiting.html",
            "runs",
            slug=slug,
            title=known["name"] if known else catalogue.spoken(slug),
            known=known is not None,
            retry=request.url.path,
            empty=view.RUN_WAITING,
        )

    @app.get("/runs", response_class=HTMLResponse)
    def all_runs(request: Request):
        asked = request.query_params
        slug, kind = asked.get("loop", ""), asked.get("outcome", "")
        q = asked.get("q", "").strip()
        found = view.run_list(
            db, view.now(), tz, pages.page_number(request), slug, kind, q, clamp=True
        )
        return page(
            request,
            "runs.html",
            "runs",
            runs=found,
            pg=pages.pager(found["page"], view.PER_PAGE, found["total"]),
            selects=[
                (
                    n,
                    f["label"],
                    [(c["value"], c["label"]) for c in f["choices"]],
                    f["current"],
                    f["blank"],
                )
                for n, f in view.filters(db, slug, kind).items()
            ],
            query={k: v for k, v in (("q", q), ("loop", slug), ("outcome", kind)) if v},
            empty=view.runs_empty(slug, kind, q),
            show_all_label=view.SHOW_ALL,
        )

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    def one_run(request: Request, run_id: str):
        row = run_row(run_id)
        if row is None:
            raise pages.not_found("Run not found", "Open Runs", "/runs")
        return page(
            request,
            "run.html",
            "runs",
            run=view.run_detail(row, view.now(), tz),
            # The Report is drawn by fieldkit.markdown alone: see that module before changing this.
            report=markdown.render(row["report"]) if row["report"] else "",
        )

    def frame(nav: str, **more) -> dict:
        """What a page that fieldkit draws needs around it."""
        ctx = base()
        found = view.needs(db, view.now(), tz, s.repo)
        return {**ctx, "nav": nav, "counts": {"needs": found["count"] or None}, **more}

    reports.mount(
        app, tpl, db, tz, template="reports.html", context=lambda _request: frame("reports")
    )

    pages.runs_page(
        app,
        tpl,
        db=db,
        path="/reads",
        items=ITEMS,
        schedule=s.schedule,
        tz=tz,
        run_now="/reads/now",
        title="Reads",
        noun="read",
        doing="Reading",
        note="Each read fetches the loops' new records from the log store. These are not runs of a loop.",
        context=lambda _request: frame("reads", run_codes=READ_CODES),
        status=lambda _request: base()["status_extra"],
    )
    pages.run_now(
        app, start=lambda trigger: sweep.start(db, s, trigger), path="/reads/now", back="/reads"
    )

    def gauges() -> dict:
        items = view.loops(db, view.now(), tz, s.repo)["items"]
        return {
            "loops": len(items),
            "loops_stale": sum(1 for i in items if i["state"] == "stale"),
            "needs_you": sum(1 for i in items if i["needs_human"]),
            **(_record_metrics(db) if s.checks_records else {}),
        }

    metrics.mount(
        app,
        APP,
        s.common.version,
        lambda: runs.last_success(db, sweep.DELIVERED),
        gauges,
        what="Finish time of the last read in which the log store answered.",
        db=db,
        schedule=s.schedule,
        tz=tz,
    )

    # the loops' own mails point here; phone app 0.3.0 is the first that opens the link
    mail.open_page(app, tpl, db=db, since="0.3.0")
    phone(app, db, s)
    pages.errors(app, tpl, version=s.common.version)
    # last, so it runs first: a refused request must not count as the last phone to call
    hosts = guard.allowed_hosts(s.allowed_hosts, s.common.public_url)
    guard.warn_if_open(hosts, setting="LOOPS_ALLOWED_HOSTS")
    app.add_middleware(guard.HostGuard, hosts=hosts)

    if start_scheduler:
        scheduler.start(s.schedule, tz, lambda: sweep.run(db, s), "sweep")
        if scheduler.missed(s.schedule, tz, runs.last_started(db)):
            # a fresh volume, or a restart that cost the last scheduled read: read now
            threading.Thread(target=sweep.run, args=(db, s, "start"), daemon=True).start()
    return app


def phone(app: FastAPI, db: DB, s: Settings) -> None:
    """The JSON a phone app reads: the same functions as the pages, so the same words. A loop's runs are ``/api/v1/runs``; the app's own reads are ``/api/v1/reads``."""
    tz = s.common.timezone

    @app.get("/api/v1/today")
    def today_json() -> dict:
        return _overview(db, s, today=True)

    @app.get("/api/v1/needs")
    def needs_json() -> dict:
        return _overview(db, s)

    @app.get("/api/v1/loops")
    def loops_json() -> dict:
        at = view.now()
        running, _ = _recent(db)
        read = runs.last_success(db, sweep.DELIVERED)
        return {
            **view.loops(db, at, tz, s.repo),
            "last_success_at": api.iso(read),
            "refresh_after_seconds": _refresh_after(s, at, running),
        }

    def marked(text: str | None) -> str | None:
        """The text with its visible addresses marked by FieldKit, or None when it has none."""
        linked = str(markdown.linked(text))
        return "<br>".join(linked.splitlines()) if "<a " in linked else None

    def detail(item: dict) -> dict:
        """The phone draws the update and the app's facts in the same table. What the loop wrote
        also goes marked where it holds an address; the original stays for older phones."""
        for line in item["progress"]:
            if html := marked(line["value"]):
                line["html"] = html
        item["lines"] = item.pop("progress") + item["lines"]
        for key, name in (
            ("summary", "summary_html"),
            ("findings", "findings_html"),
            ("needs_human", "needs_html"),
        ):
            if html := marked(item[key]):
                item[name] = html
        return item

    def run_page(request: Request, slug: str, kind: str, q: str) -> dict:
        n = api.page_number(request)
        found = view.run_list(db, view.now(), tz, n, slug, kind, q)
        return {
            **api.paged(found["items"], n, found["total"], view.PER_PAGE),
            "count_text": found["count_text"],
        }

    @app.put("/api/v1/loops/{slug}/alerts", dependencies=[Depends(guard.same_origin)])
    def update_alerts(slug: str, change: alerts.Change) -> dict:
        return alerts.preference(db, slug, change)

    def known(slug: str):
        row = None
        if catalogue.SLUG.fullmatch(slug):
            row = db.one("SELECT * FROM loops WHERE slug = ?", slug)
        if row is None:
            raise api.Problem(404, "No loop by that name.")
        return row

    @app.get("/api/v1/loops/{slug}/prices")
    def prices_json(slug: str) -> dict:
        found = prices.view(db, known(slug)["slug"], tz)
        return {k: v for k, v in found.items() if k != "chart"}  # the page's own geometry

    @app.get("/api/v1/loops/{slug}")
    def loop_json(request: Request, slug: str) -> dict:
        row = known(slug)
        item = view.loop_item(db, row, view.now(), tz, s.repo)
        q = request.query_params.get("q", "").strip()
        empty = view.runs_empty(q=q)
        return {
            "alert": alerts.preference(db, slug),
            "prices": prices.link(db, slug),
            "loop": detail(view.loop_detail(item)),
            "runs": run_page(request, slug, "", q),
            "needs_title": view.NEEDS_TITLE,
            "empty_title": empty[0],
            "empty_text": empty[1],
        }

    # Registered before api.mount, whose own /api/v1/runs (the app's reads) would otherwise
    # answer here: the first route added wins. The reads are served at /api/v1/reads below.
    @app.get("/api/v1/runs")
    def runs_json(request: Request) -> dict:
        asked = request.query_params
        slug, kind = asked.get("loop", ""), asked.get("outcome", "")
        q = asked.get("q", "").strip()
        if kind and kind not in view.FILTER:
            raise api.Problem(400, "Outcome is not one of the choices.")
        empty = view.runs_empty(slug, kind, q)
        return {
            **run_page(request, slug, kind, q),
            "filters": view.filters(db, slug, kind),
            "show_all_label": view.SHOW_ALL,
            "empty_title": empty[0],
            "empty_text": empty[1],
        }

    @app.get("/api/v1/runs/{run_id}")
    def run_json(run_id: str) -> dict:
        row = None
        if run_id.isascii() and run_id.isdigit() and len(run_id) < 16:
            row = view.one_run(db, "id = ?", int(run_id))
        if row is None:
            raise api.Problem(404, "No run by that id.")
        return detail(view.run_detail(row, view.now(), tz))

    @app.get("/api/v1/loops/{slug}/runs/{run}")
    def mailed_run_json(slug: str, run: str) -> dict:
        row = view.one_run(db, "loop = ? AND run = ?", slug, run)
        if row is None:
            raise api.Problem(404, view.RUN_WAITING[0] + ".")
        return detail(view.run_detail(row, view.now(), tz))

    @app.get("/api/v1/reads")
    def reads_json(request: Request) -> dict:
        return api.runs_page(db, runs.Ledger(), api.page_number(request), items=ITEMS)

    # api.mount adds the phone's device routes (PUT and DELETE /api/v1/devices/{token}) and the
    # alert history shared with the phone.
    api.mount(
        app,
        name=APP,
        version=s.common.version,
        db=db,
        next_run=lambda: next_read(s),
        delivered=sweep.DELIVERED,
        items=ITEMS,
        noun="read",
        doing="Reading",
        common=s.common,
    )
