# free signals: https://194-242-56-10.sslip.io/m/gh
"""Sentinel guard (sentinel-guard.yml): the script now lives in GateVM, here is only the caller.

Until the move to the common workflows of GateVM this file ran the script of the step with a fake gh, date and sleep
(stuck run cancelled, forced cancel, run in progress ends the guard, the ending run is not counted). That behavior is
tested in GateVM (test/cancello.test.js, case G1, with the same fake gh); here we check that the caller passes the
values of this project and nothing else: no secret and no VM address.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEXT = (ROOT / ".github/workflows/sentinel-guard.yml").read_text(encoding="utf-8")


def test_starts_when_the_sentinel_ends_or_by_hand():
    assert re.search(r"^  workflow_run:\n    workflows: \[VM sentinel\]\n    types: \[completed\]$", TEXT, re.M)
    assert re.search(r"^  workflow_dispatch:\n    inputs:\n      after:", TEXT, re.M)
    # the sentinel starts the guard with -f after=<its run id>: the input keeps this name
    assert re.search(r"^      after:\n        description: .*\n        required: false\n        default: \"\"$", TEXT, re.M)


def test_passes_after_rounds_pause_and_name():
    assert "after: ${{ format('{0}', inputs.after || github.event.workflow_run.id || '') }}" in TEXT
    assert "rounds: ${{ vars.GUARD_ROUNDS || '' }}" in TEXT
    assert "pause: ${{ vars.GUARD_PAUSE || '' }}" in TEXT
    # the sentinel workflow is called «VM sentinel»: the messages name it like that
    assert re.search(r"^      sentinel_name: VM sentinel$", TEXT, re.M)


def test_group_and_permissions():
    assert re.search(r"^concurrency:\n  group: sentinel-guard\n", TEXT, re.M)
    assert "cancel-in-progress: true" in TEXT
    assert re.search(r"^permissions:\n  actions: write\n  contents: read\n  issues: write$", TEXT, re.M)


def test_no_secret_and_no_vm_address():
    assert "secrets" not in TEXT.replace("# ", "").split("jobs:")[1]
    assert "VM_HOST" not in TEXT
    assert "runs-on:" not in TEXT and "steps:" not in TEXT
