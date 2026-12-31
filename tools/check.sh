#!/bin/sh
# check.sh: the full test gate, CI-host neutral. Any CI (or a human) runs: sh tools/check.sh
# It splits into two shards that can run side by side: sh tools/check.sh 1/2 and sh tools/check.sh 2/2. Every command
# goes through `run SHARD`; keep the two about equally long. tests/test_check.py checks the split.
# Suites skip what the host cannot run. CI runs this through tools/check-skips.py, which fails on those skips.
# The unittest suites with such skips run with -v, because only -v prints the reason.
set -eu
case "$#:$*" in
  0:) shard=all ;;
  1:1/2) shard=1 ;;
  1:2/2) shard=2 ;;
  *) echo "usage: sh tools/check.sh [1/2 | 2/2]" >&2; exit 2 ;;
esac
cd "$(dirname "$0")/.."

run() {
  suite_shard=$1
  shift
  case "$suite_shard" in 1|2|export) ;; *) echo "check.sh: no shard $suite_shard for: $*" >&2; exit 2 ;; esac
  case "$shard:$suite_shard" in
    all:*|"$suite_shard:$suite_shard") "$@" ;;
  esac
}

run 1 python3 coalescer.py --selftest
run 1 python3 tests/test_check.py
run 1 python3 tests/test_drain.py
run 1 python3 tests/test_drain_boundaries.py
run 1 python3 tests/test_used_up_login.py
run 1 python3 tests/test_restart.py
run 1 python3 -m unittest discover -s tests -p test_dispatch_priority.py
run 1 python3 -m unittest discover -s tests -p test_move_to_front.py
run 1 python3 tests/test_actions.py
run 1 python3 tests/test_steer.py
run 1 python3 tests/test_broker.py
run 1 python3 tests/test_companions.py
run 1 python3 tests/test_hermes.py
run 1 python3 tests/test_hermes_gate.py
run 1 python3 tests/test_access_modules.py
run 2 python3 tests/test_codex.py
run 2 python3 tests/test_sandbox.py -v
run 2 python3 tests/test_worker_processes.py -v
run 2 python3 tests/test_fleetctl_runtime.py -v
run 2 python3 tests/test_fleetctl_panes.py
# the RPM must ship fleetctl/: import it from a tree staged from the spec's own copy lines
run 2 python3 tools/check-packaged-imports.py fleetctl fleetctl.registry fleetctl.runtime fleetctl.tmux fleetctl.watchdog fleetctl.panes fleetctl.clear
# codex OFFLINE real-binary probe: skips (and passes) with no codex binary on PATH / CODEX_BIN, so it runs safely
# here with nothing installed; ops / a CI host with the binary present gets it exercised for real.
run 2 python3 tests/test_codex_probe.py
run 2 python3 tests/test_harness_parity.py
run 2 python3 tests/test_gate_providers.py
run 2 python3 tests/test_routes.py
run 2 python3 tests/test_routing_overrides.py
run 2 python3 tests/test_tickets.py
run 2 python3 tests/test_trackers.py
run 2 python3 tests/test_connections.py
run 2 python3 tests/test_github_tracker.py
run 2 python3 tests/test_vikunja_bridge.py
run 2 python3 tests/test_notify.py
run 2 python3 tests/test_fleetctl.py
run 2 python3 tests/test_fleetctl_temporary.py
run 2 python3 tests/test_fleetctl_bus.py
run 2 python3 tests/test_fleetctl_supervise.py
run 2 python3 tests/test_fleetctl_drivers.py
run 2 python3 tests/test_fleetctl_restarts.py
run 2 python3 tests/test_fleetctl_mode_restarts.py
run 2 python3 tests/test_fleetctl_report.py
run 2 python3 tests/test_fleetctl_clear.py
run 2 python3 tests/test_fleetctl_verbs.py
run 2 python3 tests/test_fleetctl_context.py
run 2 python3 tests/test_fleetctl_mode.py
run 2 python3 tests/test_fleetctl_mode_set.py
run 2 python3 tests/test_fleetctl_models.py
run 2 python3 tests/test_fleetctl_watchdog.py
run 2 python3 tests/test_fleetctl_leases.py
run 2 python3 tests/test_fleetctl_launcher.py -v
run 2 python3 tests/test_fleetctl_usage.py
run 2 python3 tests/test_fleetctl_heartbeat.py
run 2 python3 tests/test_fleetctl_heartbeat_sender.py
run 2 python3 tests/test_fleetctl_ratchet.py
run 2 python3 tests/test_fleetctl_metrics.py
run 2 python3 tests/test_fleetctl_status.py
run 2 python3 tests/test_fleetctl_service.py
run 2 python3 tests/test_fleetctl_api.py
run 2 python3 tests/test_fleetctl_api_actions.py
run 2 python3 tests/test_fleetctl_boxes.py -v
run 2 python3 tools/check-packaging.py fleetctl.zulip_bus
run 2 python3 tests/test_events.py
run 2 python3 tests/test_oidc.py
run 2 python3 tests/test_access.py
run 2 python3 tests/test_access_lists.py
run 2 python3 tests/test_access_page.py
run 2 python3 tests/test_access_browser.py
run 2 python3 tests/test_config.py
run 2 python3 tests/test_settings.py
run 2 python3 tests/test_settings_lists.py
run 2 python3 tests/test_models.py
run 1 python3 tests/test_instructions.py
run 1 python3 tests/test_ticket_check.py
run 1 python3 tests/test_settings_page.py
run 1 python3 tests/test_settings_models_page.py
run 2 python3 tests/test_quickstart.py
run 2 python3 -m unittest discover -v -s tests -p 'test_viewer_*.py'
run 2 python3 -m unittest discover -v -s tests -p 'test_run_view.py'
# the pytest suites; pytest is not a dependency, so a host without it skips the suite
modhost_suite() {
  if python3 -c 'import pytest' 2>/dev/null; then python3 -m pytest -q -rs -p no:cacheprovider viewer/clients/hermes-plugin/test_agentdir_retry.py tests/test_modhost.py
  else echo "  SKIP  test_modhost.py, test_agentdir_retry.py: pytest unavailable"; fi
}
run 2 modhost_suite
run 2 python3 viewer/clients/hermes-plugin/test_agentdir_plugin.py
run 2 python3 tools/render-prompts.py --check
# the n8n nodes are JavaScript; skip them on a host without node
n8n_suite() {
  if command -v node >/dev/null 2>&1; then node --test integrations/n8n-nodes-eph-broker/test/*.test.js
  else echo "  SKIP  n8n-nodes-eph-broker: node unavailable"; fi
}
run 2 n8n_suite
