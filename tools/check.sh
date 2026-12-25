#!/bin/sh
# check.sh: the full test gate, CI-host neutral. Any CI (or a human) runs: sh tools/check.sh
# Suites skip what the host cannot run. CI runs this through tools/check-skips.py, which fails on those skips.
# The unittest suites with such skips run with -v, because only -v prints the reason.
set -eu
cd "$(dirname "$0")/.."
python3 coalescer.py --selftest
python3 tests/test_check.py
python3 tests/test_drain.py
python3 tests/test_drain_boundaries.py
python3 -m unittest discover -s tests -p test_dispatch_priority.py
python3 -m unittest discover -s tests -p test_move_to_front.py
python3 tests/test_actions.py
python3 tests/test_steer.py
python3 tests/test_broker.py
python3 tests/test_companions.py
python3 tests/test_hermes.py
python3 tests/test_hermes_gate.py
python3 tests/test_codex.py
python3 tests/test_sandbox.py -v
python3 tests/test_fleetctl_runtime.py -v
python3 tests/test_fleetctl_panes.py
# the RPM must ship fleetctl/: import it from a tree staged from the spec's own copy lines
python3 tools/check-packaged-imports.py fleetctl fleetctl.registry fleetctl.runtime fleetctl.tmux fleetctl.watchdog fleetctl.panes fleetctl.clear
# codex OFFLINE real-binary probe: skips (and passes) with no codex binary on PATH / CODEX_BIN, so it runs safely
# here with nothing installed; ops / a CI host with the binary present gets it exercised for real.
python3 tests/test_codex_probe.py
python3 tests/test_harness_parity.py
python3 tests/test_gate_providers.py
python3 tests/test_routes.py
python3 tests/test_routing_overrides.py
python3 tests/test_tickets.py
python3 tests/test_trackers.py
python3 tests/test_github_tracker.py
python3 tests/test_vikunja_bridge.py
python3 tests/test_notify.py
python3 tests/test_fleetctl.py
python3 tests/test_fleetctl_bus.py
python3 tests/test_fleetctl_supervise.py
python3 tests/test_fleetctl_clear.py
python3 tests/test_fleetctl_context.py
python3 tests/test_fleetctl_watchdog.py
python3 tools/check-packaging.py fleetctl.zulip_bus
python3 tests/test_events.py
python3 tests/test_config.py
python3 tests/test_quickstart.py
python3 -m unittest discover -v -s tests -p 'test_viewer_*.py'
# the one pytest suite; pytest is not a dependency, so a host without it skips the suite
if python3 -c 'import pytest' 2>/dev/null; then python3 -m pytest -q -rs -p no:cacheprovider tests/test_modhost.py
else echo "  SKIP  test_modhost.py: pytest unavailable"; fi
python3 viewer/clients/hermes-plugin/test_agentdir_plugin.py
python3 tools/render-prompts.py --check
# the n8n nodes are JavaScript; skip them on a host without node
if command -v node >/dev/null 2>&1; then node --test integrations/n8n-nodes-eph-broker/test/*.test.js
else echo "  SKIP  n8n-nodes-eph-broker: node unavailable"; fi
