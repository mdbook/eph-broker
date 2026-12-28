"""fleetctl/report.py: a short fact sheet about an agent the supervise loop pages about, saved before a restart wipes it.

One JSON file per episode in FLEETCTL_REPORT_DIR (unset: off), readable by its owner only. The page names the file.

Facts only. Command arguments, environments, pane text, message text and error texts (they can quote a launcher's
output) are never put in: a program's name is cut to its first word, because a process can write its arguments there.

Nothing here holds up the supervise loop. Reporter.begin() starts two threads and returns: one reads the facts, the other
waits for them for at most limit_s and writes what there is by then. So a hung read gives a file with less in it, and a
full disk gives a page that names a missing file, with the reason in the log. A restart does not wait either: when the
read is slow, the facts can be from after it. `read_at` and the age of the processes show that.

Clean-up keeps MAX_FILES files and MAX_AGE_S seconds, by the time in the file's name. It only touches names of exactly the
form file_name() makes.
"""
import json
import logging
import os
import re
import threading
import time
import uuid

log = logging.getLogger("eph-broker.fleetctl.report")

MAX_FILES = 100
MAX_AGE_S = 14 * 86400.0
TIDY_EVERY_S = 3600.0
LIMIT_S = 10.0              # how long the file waits for the facts
DECIDE_S = 300.0            # a report that was neither kept nor dropped by then is dropped
MAX_THREADS = 64            # with this many still running (hung reads, a hung disk), no new report is begun
MAX_PROCESSES = 300

# What a report is about, by the first part of the escalation subject. Other subjects get none.
REASONS = {"session": "it cannot be checked or started, keeps dying or is down",
           "liveness": "whether it is alive cannot be told",
           "ready": "it was started but did not come up",
           "dead": "every pane of its session is dead",
           "dialog": "it is stuck on a dialog",
           "stall": "it is stalled",
           "restart": "a restart on request failed"}

_OURS = re.compile(r"fleetctl-report-([0-9]{8}T[0-9]{6}Z)-[A-Za-z0-9_-]+-[0-9a-f]{8}\.json(\.tmp)?\Z")


def _stamp(at):
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(at))


def file_name(agent, kind, now):
    return "fleetctl-report-%s-%s-%s-%s.json" % (
        _stamp(now), re.sub("[^A-Za-z0-9_-]", "_", agent)[:64], kind, uuid.uuid4().hex[:8])


def program(text):
    """The program's name out of a process title or command, or None. `K=V` in front of a command is not a name."""
    word = (text or "").split(None, 1)[:1]
    return os.path.basename(word[0])[:64] or None if word and "=" not in word[0] else None


def processes(top):
    """The process `top` and everything below it, parents first, from /proc. None when it cannot be read."""
    try:
        with open("/proc/uptime") as f:
            uptime = float(f.read().split()[0])
        tick, children, found = os.sysconf("SC_CLK_TCK"), {}, {}
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                with open("/proc/%s/stat" % pid, "rb") as f:
                    head, rest = f.read().decode("utf-8", "replace").rsplit(")", 1)
            except (OSError, ValueError):               # it has just ended
                continue
            fields = rest.split()
            found[int(pid)] = {"pid": int(pid), "parent": int(fields[1]), "state": fields[0],
                               "age_s": round(max(0.0, uptime - int(fields[19]) / tick), 1),
                               "program": program(head.split("(", 1)[1])}
            children.setdefault(int(fields[1]), []).append(int(pid))
    except (OSError, ValueError, IndexError):
        return None
    out, pending = [], [top]
    for pid in pending:                                 # grows while it is read
        if pid in found and len(out) < MAX_PROCESSES:
            out.append(found.pop(pid))
            pending += children.get(pid, ())
    return out or None


class Report:
    """One file in the making. It is written once keep() is called, and never after drop()."""

    def __init__(self, reporter, file, facts, read_pane, now):
        self.file, self.kept = file, False
        self._reporter, self._facts, self._read_pane, self._now = reporter, facts, read_pane, now
        self._found = {"pane": None, "processes": None, "read_at": None}
        self._read, self._decided = threading.Event(), threading.Event()
        self.threads = [threading.Thread(target=target, name="fleetctl-report", daemon=True)
                        for target in (self._read_facts, self._save)]

    def keep(self):
        self.kept = True
        self._decided.set()

    def drop(self):
        self._decided.set()

    def _read_facts(self):
        try:
            pane = self._read_pane() if self._read_pane is not None else None
            if pane is not None:
                self._found["pane"] = {"dead": pane.dead, "pid": pane.pid, "program": program(pane.command),
                                       "width": pane.width, "height": pane.height, "path": pane.path}
                if pane.pid and not pane.dead:          # a dead pane's pid may be another process by now
                    self._found["processes"] = processes(pane.pid)
            self._found["read_at"] = time.time()
        except Exception as e:                          # the text may quote what was read: type only
            log.warning("fleetctl report: reading the facts for %s failed: %s", self.file, type(e).__name__)
        finally:
            self._read.set()

    def _save(self):
        if not self._read.wait(self._reporter.limit_s):
            log.warning("fleetctl report: the facts for %s are slow, saving it without them", self.file)
        found = dict(self._found)
        self._decided.wait(DECIDE_S)
        if self.kept:
            self._reporter.write(self.file, dict(self._facts, **found), self._now)


class Reporter:
    """Writes the reports into `folder`. begin() and tidy() are for one thread, the supervisor's."""

    def __init__(self, folder, limit_s=LIMIT_S):
        self.folder, self.limit_s = folder, limit_s
        self.context = None         # the ContextWatcher whose last sweep gives an agent's tokens, or None
        self._threads = []          # those that may still run
        self._tidied_at = None
        self._writing = threading.Lock()

    def begin(self, agent, kind, facts, read_pane, now):
        """Start on a report, a Report to keep or drop. `facts` is what the caller knows, `read_pane` returns the PaneFacts
        (None: the agent has no pane). None when it could not be started."""
        try:
            facts = dict({"agent": agent, "reason": REASONS[kind], "noticed_at": now,
                          "context_tokens": self._tokens(agent)}, **facts)
            report = Report(self, file_name(agent, kind, now), facts, read_pane, now)
            return report if self._start(report.threads) else None
        except Exception as e:                          # a page must go out without its report
            log.warning("fleetctl report: no report about %s: %s", agent, type(e).__name__)
            return None

    def tidy(self, now):
        """Clean up on a thread of its own, at most every TIDY_EVERY_S."""
        if self._tidied_at is not None and 0 <= now - self._tidied_at < TIDY_EVERY_S:
            return
        self._tidied_at = now
        try:
            self._start([threading.Thread(target=self._tidy, args=(now,), name="fleetctl-report", daemon=True)])
        except RuntimeError as e:                       # no thread to be had
            log.warning("fleetctl report: no clean-up: %s", e)

    def _start(self, threads):
        self._threads = [t for t in self._threads if t.is_alive()]
        if len(self._threads) + len(threads) > MAX_THREADS:
            log.warning("fleetctl report: too many reports are still being written, skipping one")
            return False
        for thread in threads:
            thread.start()
            self._threads.append(thread)
        return True

    def _tokens(self, agent):
        agents = self.context.status().get("agents", {}) if self.context is not None else {}
        return agents.get(agent, {}).get("tokens")

    def _tidy(self, now):
        with self._writing:
            self._prune(now, MAX_FILES)

    def write(self, file, data, now):
        path = os.path.join(self.folder, file)
        try:
            with self._writing:
                os.makedirs(self.folder, mode=0o700, exist_ok=True)
                self._prune(now, MAX_FILES - 1)
                fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as f:
                        json.dump(data, f, indent=1)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(path + ".tmp", path)
                except BaseException:
                    os.unlink(path + ".tmp")
                    raise
        except Exception as e:
            log.warning("fleetctl report: cannot save %s: %s", path, getattr(e, "strerror", None) or type(e).__name__)

    def _prune(self, now, keep):
        """Delete the reports that are too old, and the oldest of the rest beyond `keep`."""
        try:
            names = sorted((n for n in os.listdir(self.folder) if _OURS.match(n)), reverse=True)    # newest first
        except FileNotFoundError:
            return
        except OSError as e:
            log.warning("fleetctl report: cannot clean up %s: %s", self.folder, e.strerror)
            return
        oldest = _stamp(now - MAX_AGE_S)
        for i, name in enumerate(names):
            if i >= keep or _OURS.match(name).group(1) < oldest:
                try:
                    os.unlink(os.path.join(self.folder, name))
                except OSError as e:
                    log.warning("fleetctl report: cannot delete the old report %s: %s", name, e.strerror)


def from_env():
    """The Reporter for FLEETCTL_REPORT_DIR, or None when it is unset (off) or not an absolute path."""
    folder = os.path.expanduser(os.environ.get("FLEETCTL_REPORT_DIR", "").strip())
    if not folder:
        return None
    if not os.path.isabs(folder):
        log.error("fleetctl config: FLEETCTL_REPORT_DIR=%r is not an absolute path, no reports", folder)
        return None
    return Reporter(folder)


def connect(supervisor, context):
    """Let the reports show the context size the watcher read last. Either part may be None (off)."""
    reports = getattr(supervisor, "reports", None)
    if reports is not None:
        reports.context = context
