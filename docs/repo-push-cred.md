# Push credentials and repo inference

## Push credential for a repo

Ticket and mail workers never push. The broker pushes each ticket worker's commit to a new branch, as the user it
runs as, using git's credential store. It needs one line per repo:

```text
https://<user>:<token>@gitlab.example.com/group/app.git
```

- The file is `~/.git-credentials` of the broker's user, or the path in `REPO_CRED_FILE`. Make it mode 0600
  and owned by that user.
- The token needs the `write_repository` scope, and a role on the project that may push new branches
  (Developer is enough unless your branch protection says otherwise). `<user>` is the token's user name.
- The broker always sets `credential.useHttpPath=true`, so the line has to name the repo's own path. A
  host-only line (`https://<user>:<token>@gitlab.example.com`) won't match. Write the path the same way the
  checkout's origin does, with or without `.git`.
- The broker only reads the store; a failed push never rewrites or erases a line.
- The checkout's origin must be `https://` on a host listed in `BROKER_PUSH_HOSTS`. If GitLab runs on another port than
  443, name the port in all three places: the origin, the credential line and `BROKER_PUSH_HOSTS`
  (`gitlab.example.com:8443`). The broker pushes to that
  URL and refuses an ssh origin, or a URL with a token embedded in it.

This is separate from `GITLAB_MR_TOKEN`, which the broker uses for the API (opening the MR and posting notes).
One token can do both if it has the `api` scope, but it still has to be written into the credential store.

## Pushing the mail workers' own repo

The mail workers (triage and chat) commit to a checkout that stays between runs, and they can't push. With
`INBOX_PUSH_ENABLED=1` (default **off**) the broker pushes that checkout after each run, also after a failed one.
It uses the credential line, the `BROKER_PUSH_HOSTS` check and the git options described above, so repo hooks don't
run. The token's role must be allowed to push to the default branch.

- The broker asks GitLab for the default branch and its commit. The clone's `origin/main` ref is not used. If the clone
  is on another branch, nothing is pushed and the log says so.
- The push is fast-forward only and covers that one branch. If GitLab has commits the clone lacks, nothing is
  pushed; bring the clone up to date by hand.
- A failed push doesn't change the run's result. The broker logs it and sends one alert to `OPS_HANDLE`. Each
  cause is alerted again only after a push worked or the clone was already up to date, after a day, or after a broker
  restart. An alert that could not be delivered is tried again after the next run.
- With `REPO_INFER_ENABLED=1` the `ci.skip` rule [below](#worker-ci-with-inference-enabled) applies to this push too.

## Repo inference (experimental)

Without inference, a tracker code ticket must name its repo with a `repo:/absolute/path` line, or with
only the name of the folder (`repo:app`) when one repo on the allowlist is called that. When several are, no worker starts and
the ticket gets a comment with their full names. With `REPO_INFER_ENABLED=1`, the code row can also pick the repo itself. The catalog is the list of repos in the
GitLab groups in `REPO_CATALOG_NS` ([one or several](configuration.md#repo-catalog-groups)), read with
`GITLAB_MR_TOKEN`. A picked repo uses an existing checkout found
under `REPO_LOCAL_ROOTS` or `REPO_LOCAL_DIRS`, or is cloned into `REPO_CLONE_ROOT`. The pick walks a ladder of
steps:

1. an explicit `repo:` line, which may also name a catalog repo (`repo: group/app`, or `repo: app` when only one is called
   that; else the ticket parks with a comment that lists the full names);
2. a strong match between the ticket text and a repo name. A title that starts with `name:` (`app: fix the
   login`), where `name` is exactly a catalog repo, wins first, even for a common word;
   - if that title prefix, or a `group/name` spelled out in the ticket, names a GitLab project that exists but
     is not in the catalog (the broker account is not a member of it), the ticket parks with a comment naming
     the missing membership. The lookup only sees projects `GITLAB_MR_TOKEN` can read; anything else falls
     through to the next step. Add the broker account to the project and give it a push credential, then
     re-trigger;
3. an optional local classifier, `tools/laya_pick_daemon.py` (a model of about 2.4 GB that the broker asks over a
   unix socket; `packaging/eph-laya-pick.service` is an example unit, not installed by the RPM);
4. an optional OpenAI-compatible model at `REPO_INFER_4B_URL`, which has to agree with step 3;
5. otherwise the ticket parks with a comment that suggests the top three repos.

`REPO_DENY` repos are never picked, and `REPO_TIER_B` repos only through an explicit `repo:` line or an exact
name. Both lists are required when inference is on (empty is allowed).

The general row runs the same ladder when its ticket has no `repo:/absolute/path` line
(`GENERAL_REPO_INFER_ENABLED`, on by default once `REPO_INFER_ENABLED=1`). A confident pick cuts from that
catalog repo, which counts as allowlisted for that inference path only (routes.json rows and their spawn gate
still use `GENERAL_REPO_ALLOWLIST` alone). When the ticket names no repo at all, the row's default repo is used
straight away and no model is asked; a catalog outage then still runs it in the default. When it names one the
ladder can't settle on (or a `name:` title prefix while the catalog is down), the ticket parks like a code
ticket, and with `REPO_INFER_COMMENT_RERUN_ENABLED` a comment naming the repo re-runs it while the ticket stays
assigned to the general row. Either way the ticket comment and the worker's brief (`repo_choice`) say which repo and why. This part was built for the original
deployment and is still experimental. [settings.md](settings.md#repo-inference-experimental) lists every
knob.

Before it clones an inferred repo, the broker calls `repo_catalog.has_push_cred()`. If the repo has no push
credential, the ticket parks (it gets the `PARKED_LABEL_ID` label). A repo counts as pushable when the
credential store has a line for exactly that repo's path, as above. A local checkout with an ssh origin also
passes this check, but the push itself is then refused (see above), so give every checkout an https origin.

### Worker CI with inference enabled

With `REPO_INFER_ENABLED=1`, worker MR pushes omit `-o ci.skip` only when the checkout is on
`CODE_REPO_ALLOWLIST` or the push destination (`ns/name`) is on `CD_REPO_ALLOWLIST`, and the entire MR leaves
CI config unchanged. The broker compares committed blobs against the merge base with the MR target,
including earlier changes on continued branches and MR-comment iterations. Uncommitted files do not count.

The broker fetches the project's `ci_config_path` from the trusted GitLab API at push time, not from the
worker tree or a stale catalog. An explicit null/empty setting selects `.gitlab-ci.yml`; missing metadata,
an unreadable/missing entrypoint, or an external entrypoint (`path@group/project` or a URL) keeps `ci.skip`.
An unused root `.gitlab-ci.yml` does not protect a custom entrypoint.
The protected config is that entrypoint plus recursively included local files, including glob matches and
child-pipeline `trigger:include` files. Changes, additions, deletions or renames of those files keep
`ci.skip`. Conditional includes are checked regardless of their rules. Remote/project/component/artifact
includes, variable paths, unsupported patterns, symlinks, unreadable git data or YAML that cannot be parsed
also keep `ci.skip`: the broker cannot prove their local dependencies unchanged. Parsing uses the existing
optional PyYAML loader; without PyYAML, existing CI configs keep `ci.skip`.

Inferred repos on neither allowlist and incomplete WIP pushes still carry `ci.skip`. With inference off,
pushes are unchanged and do not add it. This pre-push guard lets trusted, unchanged CI run before review
without executing worker-edited CI config. CD still requires reviewer PASS and a green pipeline; it does not
create a pipeline after review. If CI was skipped, a human must review the config and arrange a pipeline.

### One token for the whole namespace

- `REPO_PUSH_BROAD_CRED_ENABLED` (default **off**; `1`/`true`/`yes`/`on` turns it on, the same parsing as the
  other repo-inference flags): lets one namespace-wide token push to any catalog repo that has no credential of its
  own. When it is off, `has_push_cred`, `ensure_clone`, `publish_mr` and `save_wip` behave exactly as
  before.
- `GITLAB_PUSH_TOKEN`: the env var that holds the broad token. The broker reads it by name. To use a
  different var, set `GITLAB_PUSH_TOKEN_ENV` to that var's name. Minting and installing the token happens outside the broker.

With the flag on:

- `has_push_cred` also returns True when the token var is set and not empty. If the var is unset,
  `has_push_cred` gives the same answer as with the flag off, so the ticket parks cleanly.
- For a repo with no credential of its own, `ensure_clone` (clone/fetch) and the worker-branch pushes
  (`publish_mr`, `save_wip`) add `-c credential.helper=` options. They use an inline helper that expands
  the token var inside git's helper shell and answers only `get`, and only for `protocol=https` with
  `host=GITLAB_HOST` (the netloc of `GITLAB_API`) exactly; for any other host it prints nothing. The token value is never put in argv, a
  URL, a log line or a repo's `.git/config`. The first, empty `credential.helper=` stops the
  `~/.git-credentials` store from saving the token after a successful push.
- A repo that has its own credential keeps using it. The broad token is not added for that repo.
- The flag does not change `REPO_DENY`, `REPO_TIER_B`, the catalog or `CD_REPO_ALLOWLIST`. Denied repos stay
  unreachable. Tier B repos are still reachable only through an explicit `repo:` line or an exact-name
  match. CD auto-merge is still opt-in for each repo.
