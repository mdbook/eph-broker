# Trackers and connections

The broker takes tickets from connections. Three are always there: `vikunja`, `gitlab` and `github`, with the settings,
secrets and addresses from [configuration.md](configuration.md). You can add more, also a second one of the same provider,
and a new provider is one file in `trackers/`. The first half of this page is how that works today. The second half,
from [The design](#the-design) on, has the reasons and what is still to come.

## Add a connection

The easy way is **Settings > Connections > Add a connection**. It asks for what the provider needs, then lists the steps for
the other side: the secrets to set on the host, the address to enter there, and a test. It is the setting `trackers`, which
you can also write by hand, in `settings.json` or as `trackers:` in the [config file](configuration.md#the-config-file):

```json
{"version": 1, "settings": {
  "trackers": [
    {"name": "github-work", "kind": "github", "title": "GitHub at work", "authors": ["kim"], "bot": "kim-bot"}
  ],
  "ISSUE_REPO_MAP": "github-work:acme/app=/srv/git/app"
}}
```

| Key | Meaning |
|---|---|
| `name` | Small letters, digits and dashes, up to 40. It is the first part of every ticket ref (`github-work:acme/app#7`), so it can't be changed later without losing track of open tickets |
| `kind` | The provider: `github`, or the `kind` of an adapter you added. Vikunja and GitLab issues can be there only once |
| `title` | What the Settings page calls it |
| `authors` | Whose new tickets start work, in any letter case. **An added connection without it starts nothing** |
| `off` | `true` switches one of the first three off. An added one you take out of the list |
| the rest | The fields of that provider. For GitHub, `bot` is the account whose issues are ignored |

It counts after a restart. A wrong list stops the broker from starting, with the reason, and the Settings page doesn't save one.

**Secrets.** Each added connection has its own, and their names follow from its name: `TRACKER_GITHUB_WORK_TOKEN` and
`TRACKER_GITHUB_WORK_WEBHOOK_SECRET` for the one above. They go in the broker's [environment file](configuration.md#secrets).
The fixed start `TRACKER_` means that no connection can be named so that it reads another secret of the host. Workers don't get
them.

**Address.** The other side sends to `POST /tracker/<name>`. `/tracker/github` and `/tracker/gitlab` are the same as
`/webhooks/github` and `/webhooks/gitlab`, which keep working.

| Answer | When |
|---|---|
| 404 | No connection has this name, or it is off |
| 401 | The signature is missing or wrong, or the secret is not set on the host |
| 413, 400 | The body is too large, or no JSON |
| 200 | Accepted. `subject_keys` has the tickets it was about; an empty list means that nothing in it counts |

**The first three** keep their settings. An entry for one of them in `trackers` only adds to it: `{"name": "github", "kind":
"github", "authors": ["kim"]}` gives GitHub its own list. Without `authors` there, `ISSUE_AUTHOR_ALLOWLIST` counts for GitHub and
GitLab as before. That list never counts for a connection you added.

**What starts work.** A new ticket by one of the `authors` starts the worker for issues, in the repo that `ISSUE_REPO_MAP`
names for `<connection>:<project>`. A label or an assigned person starts a row of [routes.json](routes.md) that names the
connection in `match.tracker`. Such a row works in its own `repo`, not in the one from `ISSUE_REPO_MAP`. Rows without it count in
Vikunja only, so a label in one tracker never starts work that belongs to another. A provider without `authors` starts work only on
a label or an assigned person: a new ticket that already carries the label starts nothing there.

## Write an adapter

One file in `trackers/`, for example `trackers/bugs.py`. The broker loads every file in that folder at the start, and the class
says what the provider is. The Settings page draws its row, form, checks and steps from `about`, so there is no page code to
write. `tests/made_up_tracker.py` is a complete small one that the tests run.

```python
import hashlib, hmac
import trackers

@trackers.provider
class BugsTracker(trackers.Tracker):
    name = kind = "bugs"
    about = {
        "name": "Bug tracker", "noun": "bug", "starts": ["label", "new"],
        "can": {"comment": True, "label": "Not built yet", "assign": "It has no people"},
        "fields": [{"f": "url", "as": "web", "label": "Address", "need": True}, trackers.AUTHORS,
                   {"f": "bot", "as": "who", "label": "The broker's account there", "none": "Nobody"}],
        "maps": {"label": "Projects in the bug tracker", "add": "Add a project", "like": r"^[a-z]+/[a-z]+$",
                 "bad": "is not a project there. Write it as team/project."},
        "secrets": [{"key": "token", "use": "Reads and writes bugs", "env": "TOKEN"},
                    {"key": "webhook", "use": "Checks what the bug tracker sends", "env": "WEBHOOK_SECRET"}],
        "where": "In the bug tracker under Hooks."}

    def verify(self, headers, raw):
        secret = self.secret("webhook")
        want = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        return bool(secret) and hmac.compare_digest(want.encode(), (headers.get("X-Bugs-Signature") or "").encode())

    def normalize(self, headers, payload): ...
    def is_self(self, evt): ...
    def comment(self, ref, html_body, run_id): ...
    def test(self): ...
```

What `about` can have:

| Key | Meaning |
|---|---|
| `name`, `noun` | What the provider is called, and what a ticket is called there |
| `starts` | What can start work: `label`, `person` (an assigned person), `new` (a new ticket). `new` needs `trackers.AUTHORS` in `fields` |
| `can` | `comment`, `label`, `assign`: `True`, or a sentence that says why not. The page shows both |
| `fields` | The settings of one connection. `f` is the key in `trackers`. `as` is `web` (an address), `link` (one with `{}` in it), `text`, `list` or `who` (one account). `label`, `hint`, `none` (what empty means), `add`, `ph` (an example) and `need` are for the form |
| `secrets` | `key` is what `self.secret(key)` finds it by, `env` the end of its name on the host, `use` what it is for |
| `where` | Where the broker's address goes over there |
| `maps` | Its tickets name a project, so each repo on the page says which one: `label`, `add`, and a pattern `like` with the sentence `bad` |
| `site` | The address to show when there is no field for one |
| `note` | One more sentence that somebody has to know |
| `only` | There can be just one connection, and why |

What the methods have to do is under [The Tracker interface](#the-tracker-interface). Three rules decide whether it is safe:

- `verify` returns `True` only for a good signature. No secret, no header or an error is a no. It gets the raw bytes.
- `is_self` returns `True` for whatever the broker may have written itself, **also when the adapter can't tell**. Without the
  method everything is dropped.
- Read secrets with `self.secret(key)` when you need them. Never log them, and never follow a redirect with a token
  (`trackers.NoRedirect`). `trackers.ask` does both for `test()`.

The broker takes only `event_name`, `repo`, `issue`, `title`, `body`, `web_url`, `doer`, `labels` and `assignees` from an event,
and sets the source itself. So an adapter can't speak for another connection. An event without a `doer` is dropped.
`event_name` is `issues.opened` for a new ticket, `issue.labeled` for a label and `issue.assigned` for a person.

An adapter is code that runs inside the broker with all its secrets. Read one before you add it.

## The design

Built: ticket refs, the interface, the adapters for Vikunja, GitLab and GitHub issues, the list of connections and their
address. Still a plan: GitHub pull requests, Jira, and Vikunja without a tap. GitHub PR payloads are ignored until there is a
safe way to review them. [github-issues.md](github-issues.md) lists what each adapter covers.

## Why

Before the refs the broker knew two trackers. Vikunja tickets arrive through a tap at `POST /event` and every
write goes through one script (`BROKER_MCP_SH`) with Vikunja tool names and integer ids. GitLab issues
arrive at `POST /webhooks/gitlab`, and the broker only comments on them (`trackers/gitlab.py`). GitHub opened issues arrive at
`POST /webhooks/github` ([github-issues.md](github-issues.md)). Adding a tracker means touching a dozen files, because
the ticket id is an `int` almost everywhere.

The fix has three parts: a `Tracker` interface, tickets addressed by a string ref, and a registry of enabled
trackers. GitHub is the first new adapter, issues and pull requests both, because its webhooks are signed and
the code already half-expects it.

## Goals and non-goals

Goals:

- One interface every tracker implements, so a new tracker is one module plus tests.
- Tickets addressed by an opaque string ref instead of a Vikunja integer.
- Vikunja and GitLab keep working with no config change, and Vikunja calls stay byte-identical.
- Each tracker verifies its own webhooks and recognizes its own echoes, fail-closed.

Not in scope: Bitbucket and Azure DevOps, syncing state between trackers, custom-field mapping, and the broker
opening its own pull requests on GitHub (MRs keep opening on GitLab for now). Reviewing and commenting on
pull requests that people open is in scope.

## Ticket refs

A ref is a string `<tracker>:<native>`. `<tracker>` is the name the tracker is registered under and
`<native>` is whatever that tracker needs to find the ticket. Only the adapter ever parses `<native>`.

| Tracker | Ref | Notes |
|---|---|---|
| Vikunja | `vikunja:task:42` | unchanged from today's subject key |
| GitLab issues | `gitlab:group/app#7` | unchanged from today's subject key |
| GitHub issues | `github:owner/repo#45` | unchanged from today's subject key |
| GitHub pull requests | `github:owner/repo#46` | same form: issues and PRs share one number space on GitHub |

The ref is the subject key. That's deliberate: the coalescer already keys GitHub and GitLab issues this way,
and keeping `vikunja:task:<n>` means no rewrite of the subjects saved in the broker's journal, no change to the
routing namespace `vikunja:task`, and no change to existing branch names or the CD ticket lookup.

A small module, `tickets.py`, owns the grammar:

- `ref_from_key(key)` returns the ref for a tracker subject, or `None` for keys that aren't tickets
  (`zulip:`, `gmail:`, `mr:`, and the `:?`/`:unknown` sentinels). It replaces `_task_id_from_key` in
  `adapters/cc.py` and the copy in `app.py`'s `_launch_tfa`.
- `tracker_of(ref)` returns the registry name.
- `slug(ref)` returns a filesystem- and branch-safe name. For `vikunja:task:<n>` it returns exactly what
  `worktree._safe` returns today (`vikunja_task_42`). For any other ref it appends the first 8 hex
  characters of the ref's sha256, because `_safe` maps `github:a/b#45` and `github:a_b#45` to the same
  string.

Normalized events carry `ref`. `task_id` stays on Vikunja events as a legacy alias until every reader has
moved.

## The Tracker interface

```python
class Tracker:
    name: str                      # registry name, the ref prefix
    kind: str                      # implementation: "vikunja", "gitlab", "github"

    # intake
    def verify(self, headers, raw) -> bool
    def normalize(self, headers, payload) -> list[dict]

    # read
    def fetch(self, ref) -> Ticket | None
    def url(self, ref) -> str

    # write back
    def can_comment(self, ref) -> bool   # False without credentials: the result isn't queued for a retry
    def comment(self, ref, html, run_id) -> bool   # False is retried until it posts (outbox.py)
    def label(self, ref, name) -> bool
    def assign(self, ref, user) -> bool
    def link_mr(self, ref, mr_url, title, run_id) -> bool
    def review(self, ref, html, run_id) -> bool
    def close(self, ref) -> bool

    # echo guard
    def is_self(self, evt) -> bool
```

`Ticket` is a small dataclass: `ref`, `title`, `body`, `done`, `labels`, `assignees`, `creator`,
`project`, `url`, `is_pr`, and `text`, the rendered block the worker's brief embeds. The worker prompt and the
fail-closed checks read fields, never tracker markup.

What each method has to do:

- `verify` checks the webhook's signature or token against a secret named in config (the name, not the
  value). An unset secret or a missing header returns `False`. There is no fail-open mode.
- `normalize` turns one webhook into zero or more broker events, each with `source`, `event_name`, `ref`,
  `doer`, `labels`, `assignees`, `title`, `body`, `web_url`, and for comments `comment`, `comment_id` and
  any `run_id` it found in the body. Anything it doesn't understand returns `[]`, which is acked with 200
  so the tracker doesn't disable the hook.
- `fetch` returns the ticket or `None` on any failure. Callers already fail closed on `None`.
- `comment` posts HTML (or the tracker's nearest format) and must keep the broker's run marker in a form
  `normalize` can read back (see the echo guard section). Bodies are capped like today's.
- `label` and `assign` take names. The adapter resolves names to ids. Vikunja keeps using
  `PARKED_LABEL_ID` and numeric user ids under the hood.
- `link_mr` defaults to a comment that names the MR, which is all the broker does today. An adapter can do
  better (a GitLab issue link, a GitHub "mentioned" reference).
- `review(ref, html, run_id)` posts a review on a pull request. It defaults to `comment`, and only the GitHub
  adapter overrides it. A review is always the plain "comment" kind: the broker never approves or requests
  changes, so a worker's verdict can't satisfy or block a branch protection rule.
- `close` defaults to `False`. The broker never closes tickets today and this design doesn't change that.
  It's on the interface so a later CD step can opt in per tracker.
- `is_self` returns `True` when the event's author is this tracker's own bot account.

Every write returns `bool` and never raises, matching `poster.py`.

## Registry and intake

Built, as the setting `trackers` and `POST /tracker/<name>`: see [Add a connection](#add-a-connection). An earlier version
of this plan had a file `config/trackers.json` in which each entry named its environment variables. The names now follow from the
connection instead, because a list that can be changed on a page must not be able to point at any secret of the host.

`POST /webhooks/gitlab` keeps its CD pipeline branch. `POST /event` stays for taps that already send normalized
events (the Vikunja tap), with its HMAC check. An event there can't claim to come from an added connection. Still a plan: an
optional `ref` field on it.

`POST /rerun` accepts `{"ref": "github:owner/repo#45"}` and keeps `{"task_id": 42}` as an alias for
`vikunja:task:42`.

## Echo guard per tracker

The broker must never start work because of its own comment. Today three things catch that, and each one
moves behind the interface.

1. Run marker. `poster.stamp` appends `<!-- broker-run:<run_id> -->` to every body, and the tap or
   `routing.comment_forward_admissible` reads it back. Each adapter's `comment` stamps and its `normalize`
   extracts. Vikunja, GitLab and GitHub all keep HTML comments in Markdown, so they share the current
   marker. A tracker that strips comments (Jira's document format does) needs its own carrier, such as an
   issue property, and that adapter isn't done until the round trip is tested.
2. Bot identity. `provenance.classify` drops events whose author is a known agent or bot, by username.
   Usernames differ per tracker, so `is_self` is checked first: an event whose `doer` is the tracker's own
   bot login is always an echo. `provenance.json` keeps working for the other agent accounts. GitHub also
   marks bot senders (`sender.type == "Bot"`), and the adapter treats that as `is_self` when the login
   matches `bot_login`.
3. Active runs. `echo_guard.py` builds `vikunja:task:{task_id}` by hand on line 74. It switches to
   `evt["ref"]`, so the active-run check works for every tracker.

`provenance.is_agent_handoff` and `mention_handoff.py` are Vikunja-only by design (they read Vikunja's
assignee and mention shapes). They get an explicit `tracker_of(ref) == "vikunja"` guard.

## GitHub, the first new adapter

Intake: a repo or org webhook with content type JSON and a secret, sending `issues`, `issue_comment`,
`pull_request`, `pull_request_review` and `pull_request_review_comment`.

- `verify`: HMAC-SHA256 of the raw body against the `sha256=<hex>` signature header GitHub sends with a
  webhook secret, compared in constant time.
- `normalize`, issues: `issues.opened`, `issues.labeled`, `issues.assigned`, `issues.edited` and
  `issue_comment.created` map to events with `ref = github:<owner>/<repo>#<number>`, `doer = sender.login`,
  `labels` and `assignees` from the issue, and the comment body for comments.
- `normalize`, pull requests: `pull_request.opened`, `pull_request.labeled`, `pull_request_review.submitted`,
  `pull_request_review_comment.created`, and `issue_comment.created` on a PR (the payload's issue carries a
  `pull_request` key) map to events with the same ref form, `kind = "pull"`, `doer = sender.login`, and the PR's
  `head_sha`, `head_repo`, `base_ref` and `draft` flag. `pull_request.synchronize` (new commits) is
  forward-only: it reaches a live worker on that PR and never starts one. Everything else is dropped.
- `fetch`, `comment`, `review`, `label`, `assign`, `close`: GitHub's REST API over `urllib` with a token from
  `token_env`, same style as `gitlab_mr.py`. No new dependencies. A PR comment goes to the issue comments
  endpoint, a review to the PR reviews endpoint with `event: COMMENT`.

Triggers, and why labels come first:

- On a public repo anyone can open an issue or a pull request, so `issues.opened` or `pull_request.opened`
  alone must never start a worker. The GitHub row needs either an `authors` list or a label trigger, and the
  loader refuses a public setup with neither. Today's code already enforces the author half for every forge
  source: `Router.classify` drops a GitHub or GitLab issue whose author isn't in `ISSUE_AUTHOR_ALLOWLIST`
  (empty by default, so intake is off), and `/event` refuses unsigned events by default. The per-tracker
  `authors` list replaces that global setting.
- The gate checks the event's `doer`, the person asking. For `pull_request.opened` that's the PR author. For a
  comment or a review it's the commenter, so a listed maintainer can ask for a review of a stranger's PR with a
  comment, and a stranger's comment on any PR starts nothing.
- Applying a label needs triage access on the repo, which makes a label a reasonable trust gate.
  `routes.json` rows gain an optional `"tracker"` in `match` (default `vikunja`) and an optional `"kind"`
  (`issue` or `pull`, default `issue`), so a site can say "label `eph:review` on a GitHub PR runs
  `review/code`".
- Assigning an issue to a bot account needs a GitHub App. Assignee triggers wait for that.

What a PR worker does:

- The default PR row is the reviewer: a throwaway read-only worktree at the PR's `head_sha`, the same path
  `mr:` reviews take today. The PR's code is untrusted. The worker reads the diff and never runs the PR's
  tests, hooks or scripts. Its verdict goes back as one `review` (comment kind) with the run marker, plus
  inline notes folded into the review body.
- A change row can push follow-up commits to the PR branch only when `head_repo` is the base repo (not a
  fork) and the repo is in `ISSUE_REPO_MAP`. Fork PRs get review only. The push uses the same push-host and
  allowlist checks as every other worker branch.
- A draft PR is skipped unless a label asks for it.

The issue or PR body, comments and diff are untrusted, exactly like a GitLab issue body today: capped and
wrapped as data in the brief. The repo must be in `ISSUE_REPO_MAP` or the spawn fails closed, as it does now.

## Migration plan

Each step is its own merge request with the full suite green. Every step after the first adds a parity test
proving Vikunja argv and GitLab behavior are unchanged.

1. Refs. Add `tickets.py` (`ref_from_key`, `tracker_of`, `vikunja_id`). Replace `_task_id_from_key`
   (`adapters/cc.py`) and the copy in `app.py`'s `_launch_tfa`. Put `ref` on every normalized event,
   keeping `task_id`. Fix `echo_guard.py:74`. No behavior change. `slug` waits for the first step that cuts a
   worktree for a non-Vikunja ref.
2. Interface and Vikunja adapter. Add `trackers/` with the base class and `VikunjaTracker`, which wraps the
   current `poster.py` and `ticket_fetch.py` and keeps their Vikunja parsing to itself. The adapter turns the
   ref back into the integer at the edge, so the tool calls are byte-identical. Then move the callers:
   - `adapters/cc.py`: the comment and label posters in `_post_envelope`, `_nag_push_refused`, `_save_wip`,
     `_save_patch`, `_notify_mr_opened`, `_notify_mr_verdict`, `_post_mr_verdict`, `_post_ticket_note`, the
     fail-closed comments in `_run_worker`, and the overload path's own comment. `_TICKET_DONE_RE` and the
     `ticket_meta` readers become `Ticket.done`, `Ticket.labels` and `Ticket.creator`. The injected
     `comment_poster`, `label_poster` and `ticket_fetcher` keep taking the integer id: they're the Vikunja
     adapter's internals, and `CCAdapter` calls them through its registry.
   - `app.py`: wiring, `_rerun_allowed`, `_comment_respawn`, `ops_rerun`, `_repo_parked_prune`, the self-assign
     call in `_launch_tfa`, and the mention handoff assign.
   - `poster.py` and `ticket_fetch.py`: become the Vikunja adapter's internals. Their public functions stay
     as thin wrappers for one release so out-of-tree callers don't break.
   - `cd.py` moved to step 3, with GitLab write-back: `_BY_MR` and `_BY_SHA` store refs. `_tid_in` also
     matches `key=<ref>` in the MR description (`gitlab_mr.open_mr` already writes it), so non-Vikunja
     tickets resolve. The deploy hand-off line's `ticket=` field keeps the bare number for Vikunja, since an
     external consumer reads it.
   - `envelope.py` moved to step 3 too (its `task_id` reaches a lot of tests): `escalate` takes a ref. Until
     then the usage-cap exhaustion and no-envelope paths in `adapters/cc.py` still escalate through
     `envelope_parser.escalate`, which comments with `poster.post_comment` directly (wired in `app.py`).
     `site_env.ticket_url` is already behind `Tracker.url`, with `TICKET_URL_TEMPLATE` kept as the Vikunja
     adapter's setting.
3. (Built, as the setting `trackers`.) Registry and endpoint. The loader, `POST /tracker/<name>`, the `/webhooks/gitlab`
   alias, and `ref` on `/rerun`. Add `GitLabTracker` with intake moved from `forge.py` and new write-back
   (issue notes, labels), off unless `token_env` is set. Per-tracker window lookup in `coalescer._win`
   falls back to the tracker name.
4. GitHub. `GitHubTracker` for issues and pull requests, `review` write-back, the `match.tracker` and
   `match.kind` fields in `routes.json`, the author-or-label rule, the PR reviewer row and the same-repo-only
   push rule, `tickets.slug`, and docs.
5. Later, in demand order: Jira Cloud, Vikunja as a direct API adapter (so nobody needs the tap), Linear,
   and the broker opening its own GitHub pull requests as the MR side.

Some things stay Vikunja-only and refuse other refs (fail-closed): write grants (`write_grant.py` names the
grant file by the integer id and an external wrapper reads it), the launcher row's session naming in
`_live_tfa_session`, and the mention handoff.

## Testing

- Contract tests: one shared suite every registered adapter runs against recorded, synthetic webhooks.
  Verify rejects a bad or missing signature and an unset secret. Normalize maps each fixture to the expected
  events and drops the rest. A comment's run marker survives `comment` then `normalize`. `is_self` catches
  the bot's own comment.
- GitHub PR fixtures: a stranger's `pull_request.opened` and a stranger's comment start nothing, a listed
  commenter on a stranger's PR starts a review, `synchronize` only forwards, a fork PR never gets a change
  row, and a review's run marker survives `review` then `normalize`.
- Parity tests: without the setting `trackers`, the Vikunja tool-call JSON and the GitLab intake results are
  identical to today's, on the existing fixtures.
- Writes are tested against a stub HTTP server and a stub `BROKER_MCP_SH`. No test touches a real tracker.

## Decisions

- `match.tracker` in `routes.json` defaults to `vikunja`. A label name that means something on one tracker
  can't quietly start work from another.
- GitLab write-back uses `GITLAB_ISSUE_TOKEN` when it's set, and falls back to the MR token so one token is
  enough to start. On a public project, set a Reporter-level `GITLAB_ISSUE_TOKEN`: the MR token may be able to
  merge, and a comment token doesn't need to.
- `normalize` rejects a ref longer than 200 characters or containing whitespace or control characters. The
  event is dropped and logged, never truncated.
