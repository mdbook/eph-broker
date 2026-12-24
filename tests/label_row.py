"""What the suites need where routing.py has only the public rows. In a tree with every row this does nothing.

- The label row: many suites route their made-up tickets through a read-only worker on the "ansible" label. A stand-in
  made from the row a routes.json "read" row starts from takes its place, so those tests run in every tree.
- A test that reads another row this tree doesn't have, or starts a worker whose hook files it doesn't have, is skipped.

Test-only: the shipped table and hooks are checked without it (the test that every exported row has its prompt and
hooks imports routing.py in a fresh process).
"""
import unittest

import routing
from adapters import cc

LANE_ROWS = {"_WIKI_DOCS_ROW", "_INBOX_ROW", "_MAIL_ROW", "_ZULIP_INBOX_ROW", "_INFRA_ROW", "_INFRA_GENERAL_ROW",
             "INFRA_ASSIGNEE", "INFRA_GENERAL_LABEL", "INBOX_ROW_SOURCE", "WIKI_ROW_LABEL"}


def _missing(name):
    if name in LANE_ROWS:
        raise unittest.SkipTest(f"routing.{name} is not in this tree")
    raise AttributeError(f"module 'routing' has no attribute {name!r}")


def _require_hook_files(settings, capability, check=cc._require_hook_files):
    try:
        check(settings, capability)
    except ValueError as e:
        if capability in ("inbox", "inbox-chat") and "inbox_trash_guard.py" in str(e):
            raise unittest.SkipTest(f"the {capability} hook files are not in this tree") from e
        raise


def install():
    """Call again after a test reloads routing.py, which builds a fresh table."""
    row = routing._READ_ROW
    if vars(routing).get("_ANSIBLE_ROW") is row:
        return
    routing.ANSIBLE_ROW_LABEL = "ansible"
    routing._ANSIBLE_ROW = row
    row.domain, row.prompt_class, row.agent = "ansible", "read-report", "ansible"
    entry = ("vikunja:task", "ansible", row)
    routing._BASE_PROFILES.insert(0, entry)
    routing.PROFILES.insert(0, entry)
    routing._assigned_or_labelled_ansible, routing._has_ansible_signal = routing._label_signal_predicates("ansible")
    routing.__getattr__ = _missing
    cc._require_hook_files = _require_hook_files


install()
