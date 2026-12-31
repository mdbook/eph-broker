"""ticket_check.py: "Check a ticket" on the Settings page, POST /actions/setup-check {"ticket"}: why does it not start?

It asks the rules that a start goes through, in the order of a start, and never copies one:

  1. what the queue asks: the labels that hold a ticket back, the row its labels and people start, a paused broker, a paused
     row, unsigned instructions, the limit of failed tries, a run that is done already
  2. adapters/cc.py, _run_worker: the code of a start itself, up to the line before it cuts a worktree. Rehearsal is that
     adapter with none of its ways out: it has no queue, no journal, no poster, no notifier and no list of runs, and where
     the real one would do something to this host (CCAdapter._reached and its neighbours) it stops or skips it.
  3. adapters/cc.py, used_up_login, asked of the real adapter: what a start asks right before its first turn

The answer names the first thing that stops the ticket: {"ticket": {id, title, url}, "stop": a word of STOPS or "" when it
starts, "kind", "repo", "model", "detail"}. For "login", `detail` is the login, `until` the time it waits for, and `known`
says whether the login gave that time or the broker guessed when to try again. The page makes the sentence and the link to
the field (web/settings.js).

Somebody whose rules don't reach all work gets the same answer for a ticket they may not see as for one that is not there.
For them the place of the ticket has to be known first, so a ticket without a kind or a repo is not shown either.
"""
import logging
import re
import threading
import types

import places
import repo_catalog
import routing
import settings_lists
import site_env
import ticket_fetch
import tickets
from adapters.cc import CCAdapter, _ticket_text_is_done
from prompts import PromptNotApproved

log = logging.getLogger("eph-broker.ticket-check")

STOPS = ("held", "done", "unread", "nokind", "draining", "recovery", "journal", "unsigned", "paused", "tries", "live",
         "finished", "norepo", "deny", "repo", "kind", "login", "other")
LAUNCHER = "tfa"                        # starts an agent of its own, outside the queue and the adapter
MOST = 20                               # tickets in the list to pick from
_LINK = re.compile(r"(?:.*/tasks/|#)?(\d{1,18})/?(?:[?#].*)?", re.DOTALL)
_ALERT = re.compile(r"^.*?\bvikunja:task:\d+(?: run_id=\S+)? (?:not spawned|rejected|parked|aborted|failed): ", re.DOTALL)
_one_at_a_time = threading.Lock()


class _Over(BaseException):
    """The rehearsal has its answer. No Exception, so that no handler of a start takes it for a failed run."""

    def __init__(self, stop="", detail="", repo=None):
        super().__init__(stop)
        self.stop, self.detail, self.repo = stop, detail, repo


class _NoWorktrees:
    base_repo = None

    def __getattr__(self, name):
        raise _Over("other", "the check went too far")          # nothing here may ever cut, push or remove


class Rehearsal(CCAdapter):
    """The real start of one ticket without a worker. Everything the constructor isn't given logs a line and does nothing."""

    def __init__(self, real, row, ticket):
        key = ticket.ref
        super().__init__(router=routing.Router(rows=real.router.rows, stamps={key: row}), worktree_mgr=_NoWorktrees(),
                         prompt_loader=real.prompt_loader, envelope_parser=None, ticket_fetch_sleep=lambda s: None,
                         alert_ops=self._refused)
        self.ticket, self.repo, self.route, self.granted = ticket, None, None, False

    def answer(self):
        """(the word of STOPS, its detail)"""
        key = self.ticket.ref
        try:
            self._run_worker(key, {"source": "vikunja", "event_names": ["task.updated"], "task_id": tickets.vikunja_id(key)},
                             "check")
        except _Over as over:
            self.repo = over.repo or self.repo
            return over.stop, over.detail
        return "other", ""

    # ---- what a start tells people
    def _refused(self, msg, subject=None):
        raise _Over("other", _ALERT.sub("", msg).strip())

    def _tracker_fetch(self, ref):
        return self.ticket

    def _tracker_comment(self, ref, body, run_id):
        return True

    def _post_ticket_note(self, *args, **more):
        pass

    def _dash_url(self, ref):
        return ""

    def _refuse_no_repo(self, key, run_id):
        raise _Over("norepo")

    def _refuse_declared_repo(self, key, run_id, kind, ticket_text, declared, reason, alert):
        raise _named(declared)

    def _code_repo_park(self, key, run_id, headline, detail_html, alert, quiet=False):
        if alert.startswith("repo inference unsure"):
            raise _Over("norepo")
        if alert.startswith("declared repo"):
            raise _named(routing.declared_repo_token(self.ticket.text))
        raise _Over("other", re.sub(r"<[^>]+>", "", headline))

    def _refuse_kind_repo(self, key, run_id, route, reason, repos, ticket_text):
        self.route = route
        named = routing.parse_repo_token(ticket_text) or routing.parse_repo_ref(ticket_text)
        if not named and not routing.declared_line(ticket_text, "repo:"):
            raise _Over("norepo") if repos else _Over("other", reason)
        raise _Over("kind", named or "")

    # ---- what a start does to this host
    def _reached(self, step, route, repo=None, granted=False):
        self.route = route
        if step == "place":
            self.granted = granted
            if getattr(route, "capability", "read") in ("read", "code", "general"):
                return                                  # these cut a worktree or need none: go on until then
        # the others get their folder by a fetch or a clone, so for them it ends here, with the last gate asked first
        try:
            self.prompt_loader.load(route.prompt_class, route.domain)
        except PromptNotApproved:
            raise _Over("unsigned", "%s/%s" % (route.domain, route.prompt_class)) from None
        raise _Over()

    def _note_place(self, key, route, repo):
        self.repo = repo
        return super()._note_place(key, route, repo)

    def _repo_copy(self, catalog, repo):
        return catalog.local_path(repo)

    def _shadow_pick(self, key, ticket_text, declared):
        pass

    def _prepare_tests(self, repo, runner):
        return runner, None


def _named(repo):
    """The repo that a ticket names is not one of ours, or the owner keeps it out."""
    try:
        catalog = repo_catalog.get_catalog()
        for one in catalog.all:
            if repo in (one.path, one.short, one.local):
                hit = next((g for g in catalog.deny_globs if repo_catalog._glob_hit(one, [g])), None)
                if hit:
                    return _Over("deny", hit, one.path)
    except Exception as e:                              # no catalog here: the allowlist alone decides
        log.info("check: no repo catalog (%s)", type(e).__name__)
    return _Over("repo", repo or "")


def _before(broker, ticket, row):
    """What stops a ticket before its start: (word, detail), or None."""
    key, queue = ticket.ref, broker.coalescer
    if site_env.has_hold_label(ticket.labels):
        return "held", next(str(x) for x in ticket.labels if site_env.has_hold_label([x]))
    if _ticket_text_is_done(ticket.text):
        return "done", ""
    if row is None:
        why = ticket_fetch.ticket_meta_error(ticket.text) if ticket.creator is None else ""
        return ("unread", why) if why else ("nokind", "")
    if row == LAUNCHER:
        return None
    with queue.lock:
        live, finished = key in queue.live, key in queue.completed
        failed = (queue.tries.get(key) or {}).get("failed", 0)
    if live:
        return "live", ""
    if queue.try_stopped(key):
        return "tries", str(failed)
    if finished:
        return "finished", ""
    return _queue_stops(queue, row)


def _queue_stops(queue, row):
    from coalescer import row_paused, row_unsigned
    if row_unsigned(row):
        return "unsigned", row_unsigned(row)
    if row_paused(row):
        return "paused", ""
    stop = queue.held_up()
    return (stop, "") if stop else None


def _login(adapter, run):
    """What a run that got through the rehearsal waits for: ("login", the login, {until, known}), or None. The real adapter
    says it, for only that one knows the queue."""
    worker = types.SimpleNamespace(key=run.ticket.ref, write_grant_path=run.granted or None)     # all that it asks of a worker
    login = adapter.used_up_login(worker, run.route)
    if not login:
        return None
    until, known = adapter.coalescer.login_reset(login)
    return ("login", login, {"until": round(until), "known": known}) if until else None         # it ended just now


def _search(text):
    """The tickets to pick from: (list, why there is none)."""
    try:
        try:
            found = settings_lists.tracker_tickets("tasks", text)
        except settings_lists.NoList as e:
            if "HTTP 40" not in str(e):
                raise
            found = settings_lists.tracker_tickets("tasks/all", text)       # Vikunja before 1.0
    except settings_lists.NoList as e:
        return [], str(e)
    return [{"id": str(t["id"]), "title": str(t.get("title") or ""),
             "labels": [str(x.get("title")) for x in t.get("labels") or [] if isinstance(x, dict)]}
            for t in found if not t.get("done")][:MOST], ""


def check(broker, body, asked):
    """(code, answer) for POST /actions/setup-check."""
    text = body.get("ticket", "")
    if not isinstance(text, str) or len(text) > 300:
        return 400, {"ok": False, "error": "ticket must be a number, a link or words"}
    everything = asked.rules is None or asked.can("work.see")
    out = {"ok": True, "limited": not everything, "ticket": None, "list": [], "why": ""}
    number = _LINK.fullmatch(text.strip())
    if number is None:
        if everything:
            out["list"], out["why"] = _search(text.strip())
        return 200, out
    if not _one_at_a_time.acquire(timeout=20):          # a question can ask the tracker and the forge
        return 429, {"ok": False, "error": "another ticket is being checked, try again"}
    try:
        found = _answer(broker, tickets.vikunja_ref(number.group(1)), asked, everything)
    finally:
        _one_at_a_time.release()
    return 200, {**out, **(found or {})}


def _answer(broker, ref, asked, everything):
    tracker = broker.adapter.tracker(ref)
    ticket = tracker.fetch(ref) if tracker is not None else None
    if ticket is None:
        return None
    row = broker.router.signal_row(ref, {"source": "vikunja", "assignees": ticket.assignees, "labels": ticket.labels})
    first, run, last = _before(broker, ticket, row), None, ("", "")
    if row not in (None, LAUNCHER) and (first is None or not everything):
        run = Rehearsal(broker.adapter, row, ticket)
        last = run.answer()
    repo = run.repo if run else None
    if not everything and not asked.can("work.see", work=places.place(row, repo)):
        return None
    stop, detail, *more = first or last
    if run is not None and not stop:
        stop, detail, *more = _login(broker.adapter, run) or ("", "")
    route = run.route if run else None
    model = "" if route is None or stop else route.backend if route.backend not in ("", "claude") else route.model
    return {"ticket": {"id": str(tickets.vikunja_id(ref)), "title": ticket.title, "url": ticket.url, "labels": ticket.labels},
            "stop": stop, "detail": detail, "kind": row or "", "repo": repo or "", "model": model or "", **(more[0] if more else {})}
