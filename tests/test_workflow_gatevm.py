"""The workflows of QuantTradingSystem call the common ones of GateVM (repo lorenzomp7/GateVM).

Before the v1 tag the reference is the commit SHA (40 characters) and not a branch: a change in GateVM does not change
the deploy or the sentinel of this repo by itself. Here we check that the five files point to the same commit and that
the values of this project (paths, cron, groups, Render service, keys) are the same as before. The data health check
stays here, as the job `health` of deploy-backend.yml: its script is run for real, with a fake curl and a fake sleep.
Workflows are read as text: standard library and pytest only.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

WF = Path(__file__).resolve().parent.parent / ".github" / "workflows"
COMMON = {
    "deploy-backend.yml": "deploy-project.yml",
    "sentinel.yml": "sentinel.yml",
    "sentinel-guard.yml": "sentinel-guard.yml",
    "render-keys.yml": "render-keys.yml",
    "render-relay.yml": "render-relay.yml",
}
TEXTS = {f: (WF / f).read_text(encoding="utf-8") for f in COMMON}
USES = re.compile(r"^\s+uses: lorenzomp7/GateVM/\.github/workflows/(\S+?)@([0-9a-f]{40}|\S+?) # (\S+)$", re.M)
GATEVM_SHA = "b9edf39d8312fac387edcf5344cfb695e8ce24e4"
SECRETS_ADMITTED = {"VM_HOST", "VM_SSH_KEY", "RENDER_API_KEY", "VALUE_1", "VALUE_2", "VALUE_3", "VALUE_4"}
# the VM address is built from pieces: the repo test_vm_host.py forbids a whole one in the sources
EXAMPLE_IP = "130.61.10.20"
EXAMPLE_DASHED = "130-61-10-20"
SSLIP = ".sslip" + ".io"


def test_each_file_calls_its_common_workflow_with_the_sha():
    shas = set()
    for f, common in COMMON.items():
        calls = USES.findall(TEXTS[f])
        assert len(calls) == 1, f
        name, ref, comment = calls[0]
        assert name == common, f
        assert re.fullmatch(r"[0-9a-f]{40}", ref), f"{f}: the SHA has 40 hex characters (then @v1, after the ok)"
        assert comment == "claude/english-interface", f
        shas.add(ref)
    assert shas == {GATEVM_SHA}, "the pin is the GateVM commit with the English names (it also compares the commit in /health)"
    assert len(shas) == 1, f"the five files must point to the same GateVM commit: {shas}"


def test_no_secrets_inherit_and_only_listed_secrets():
    for f, t in TEXTS.items():
        assert not re.search(r"secrets:\s*inherit", t), f
        for name, _ in re.findall(r"^\s+([A-Z_0-9]+): \$\{\{ secrets\.([A-Z_0-9]+) \}\}$", t, re.M):
            if f == "deploy-backend.yml" and name == "VM_HOST":
                continue
            assert name in SECRETS_ADMITTED, f"{f}: {name}"


def test_vm_host_only_from_secrets():
    for f, t in TEXTS.items():
        for line in t.split("\n"):
            if re.match(r"\s+VM_HOST:", line):
                assert re.fullmatch(r"\s+VM_HOST: \$\{\{ secrets\.VM_HOST \}\}", line), f"{f}: {line.strip()}"


@pytest.mark.parametrize("f", ["sentinel.yml", "sentinel-guard.yml", "render-keys.yml", "render-relay.yml"])
def test_the_work_is_in_gatevm(f):
    t = TEXTS[f]
    assert re.search(r"^permissions:", t, re.M), f
    assert "runs-on:" not in t and "steps:" not in t, "the work is in GateVM, not here"


def test_deploy_values_of_this_project():
    t = TEXTS["deploy-backend.yml"]
    assert "paths: ['**.py', requirements.txt, templates/**, Dockerfile, deploy/**, .github/workflows/deploy-backend.yml]" in t
    assert re.search(r"^permissions:\n  contents: read$", t, re.M)
    assert re.search(r"^concurrency:\n  group: deploy-backend\n  cancel-in-progress: false$", t, re.M)
    assert re.search(r"^    uses: lorenzomp7/GateVM/\.github/workflows/deploy-project\.yml@", t, re.M)
    assert re.search(r"^      app: quanttradingsystem$", t, re.M)
    assert re.search(r"^      host: quant$", t, re.M)
    assert "api_host: ${{ vars.API_HOST }}" in t
    assert "vm_user: ${{ vars.VM_USER || 'ubuntu' }}" in t
    assert re.search(r"^      keys: CONTROL_API_KEY$", t, re.M)
    assert "required_keys" not in t, "CONTROL_API_KEY stays optional, as before"
    assert re.search(r"^      package: \.$", t, re.M)
    assert re.search(r"^      checks: /health$", t, re.M)
    assert "VALUE_1: ${{ secrets.CONTROL_API_KEY }}" in t
    values = re.search(r"values: \|\n((?: {8}\S.*\n)+)", t).group(1).split("\n")
    assert [v.strip() for v in values if v.strip()] == [
        "CORS_ORIGINS=${{ vars.CORS_ORIGINS || 'https://lorenzomp7.github.io' }}",
        "SYMBOL=${{ vars.SYMBOL }}",
        "DATA_INTERVAL=${{ vars.DATA_INTERVAL }}",
        "DATA_PERIOD=${{ vars.DATA_PERIOD }}",
    ]


def test_sentinel_values_of_this_project():
    t = TEXTS["sentinel.yml"]
    assert 'cron: "7 * * * *"' in t
    assert re.search(r"^  group: sentinel$", t, re.M)
    assert "cancel-in-progress: ${{ github.event_name == 'push' }}" in t, "only the push stops the running one"
    assert "paths: [.github/workflows/sentinel.yml]" in t
    assert re.search(r"^      vm_apps: quant/health$", t, re.M)
    assert "api_host: ${{ vars.API_HOST }}" in t
    assert "render_host: ${{ vars.RENDER_HOST || 'quanttradingsystem.onrender.com' }}" in t
    assert re.search(r"^      render_path: /health$", t, re.M)
    assert "check_jq" not in t
    assert ("summary_jq: '{server: $u, status: .status, bot: .bot_running, relay: .standby.active, "
            "vm_seen_by_render: .standby.primary_ok}'") in t
    assert 'issue_title: "Sentinel: Oracle VM unreachable"' in t
    assert "after 3 minutes of VM down the bot restarts on Render (its own paper account). It closes by itself when the VM comes back." in t
    assert re.search(r"^      sentinel_file: sentinel\.yml$", t, re.M), "the shared sentinel queues itself by this file name"
    assert re.search(r"^      guard_file: sentinel-guard\.yml$", t, re.M), "the shared sentinel starts the guard by this file name"
    assert "interval: ${{ vars.SENTINEL_INTERVAL || vars.SENTINELLA_INTERVALLO || '' }}" in t
    assert "duration: ${{ inputs.duration || vars.SENTINEL_DURATION || vars.SENTINELLA_DURATA || '' }}" in t
    assert "VM_HOST: ${{ secrets.VM_HOST }}" in t


def test_guard_values_of_this_project():
    t = TEXTS["sentinel-guard.yml"]
    assert "workflows: [VM sentinel]" in t
    assert re.search(r"^  group: sentinel-guard$", t, re.M) and "cancel-in-progress: true" in t
    assert "after: ${{ format('{0}', inputs.after || github.event.workflow_run.id || '') }}" in t
    assert "rounds: ${{ vars.GUARD_ROUNDS || '' }}" in t
    assert "pause: ${{ vars.GUARD_PAUSE || '' }}" in t
    assert re.search(r"^      sentinel_name: VM sentinel$", t, re.M), "the name of the sentinel in the messages"
    assert re.search(r"^      sentinel_file: sentinel\.yml$", t, re.M), "the shared guard restarts this file"
    assert re.search(r"^permissions:\n  actions: write\n  contents: read\n  issues: write$", t, re.M)
    # the guard needs no VM address and no secret
    assert "VM_HOST" not in t and "secrets." not in t


def test_render_keys_values_of_this_project():
    t = TEXTS["render-keys.yml"]
    assert "group: render-keys" in t and "cancel-in-progress: false" in t
    assert "paths: ['.github/workflows/render-keys.yml']" in t
    assert 'render_service_id: "srv-dc85kjnavr4c73bl08l0"' in t
    assert 'render_service_name: "QuantTradingSystem"' in t
    assert re.search(r"^      keys: CONTROL_API_KEY$", t, re.M)
    assert re.search(r"^      required_keys: CONTROL_API_KEY$", t, re.M)
    assert "RENDER_API_KEY: ${{ secrets.RENDER_API_KEY }}" in t
    assert "VALUE_1: ${{ secrets.CONTROL_API_KEY }}" in t


def test_relay_values_of_this_project():
    t = TEXTS["render-relay.yml"]
    assert "group: render-keys" in t and "cancel-in-progress: false" in t
    assert "paths: ['.github/workflows/render-relay.yml']" in t
    # same service as render-keys.yml
    sid = re.search(r'render_service_id: "(srv-[a-z0-9]+)"', TEXTS["render-keys.yml"]).group(1)
    assert f'render_service_id: "{sid}"' in t
    assert 'render_service_name: "QuantTradingSystem"' in t
    assert re.search(r"^      variable: STANDBY_PRIMARY_URL$", t, re.M)
    assert re.search(r"^      host: quant$", t, re.M)
    assert re.search(r"^      path: /health$", t, re.M)
    assert "api_host: ${{ vars.API_HOST }}" in t
    assert "RENDER_API_KEY: ${{ secrets.RENDER_API_KEY }}" in t
    assert "VM_HOST: ${{ secrets.VM_HOST }}" in t


# --- job `health` of deploy-backend.yml ---------------------------------------------------------------------------

def _jobs(t):
    """Top-level jobs of the file: name -> text of the job."""
    body = t.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([a-z_]+):\n", body, flags=re.M)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts), 2)}


def test_health_job_comes_after_deploy_with_only_the_vm_host_secret():
    jobs = _jobs(TEXTS["deploy-backend.yml"])
    assert set(jobs) == {"deploy", "health"}
    s = jobs["health"]
    assert re.search(r"^    needs: deploy$", s, re.M)
    assert re.search(r"^    runs-on: ubuntu-latest$", s, re.M)
    assert re.search(r"^    timeout-minutes: 10$", s, re.M)
    assert re.findall(r"secrets\.([A-Z_0-9]+)", s) == ["VM_HOST"]
    assert "VM_HOST: ${{ secrets.VM_HOST }}" in s and "API_HOST: ${{ vars.API_HOST }}" in s
    assert len(re.findall(r"^\s+run: ", s, re.M)) == 1, "a single script step"
    assert "- name: Data health" in s
    assert "uses: lorenzomp7/GateVM" in jobs["deploy"]


def _script():
    """The block «run: |» of the step «Data health», without the YAML indentation."""
    lines = TEXTS["deploy-backend.yml"].splitlines()
    i = next(n for n, l in enumerate(lines) if l.strip() == "- name: Data health")
    j = next(n for n in range(i, len(lines)) if lines[n].strip() == "run: |")
    out = []
    for l in lines[j + 1:]:
        if l.strip() and not l.startswith(" " * 10):
            break
        out.append(l[10:])
    return "\n".join(out) + "\n"


FAKE_CURL = r'''#!/usr/bin/env bash
# fake curl: writes the body to the -o file, prints FAKE_CODE (the -w output), exits 7 if FAKE_CODE=000
out=""; url=""
echo "curl $*" >> "$STATE/events.log"
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    -w|--max-time) shift 2 ;;
    -*) shift ;;
    *) url="$1"; shift ;;
  esac
done
echo "$url" >> "$STATE/urls.log"
if [ "$FAKE_CODE" = 000 ]; then exit 7; fi
if [ -n "$out" ]; then
  echo '{"symbol": "SPY", "interval": "1h", "requested_source": "yahoo", "source": "yahoo", "last_bar": "2026-12-18T15:00:00", "age_seconds": 120, "orders_blocked": false, "detail": "ok"}' > "$out"
fi
printf '%s' "$FAKE_CODE"
'''
FAKE_SLEEP = r'''#!/usr/bin/env bash
echo "$*" >> "$STATE/sleeps.log"
echo "sleep $*" >> "$STATE/events.log"
'''

needs_bash = pytest.mark.skipif(shutil.which("bash") is None or shutil.which("python3") is None, reason="needs bash and python3 (they are in CI)")


def _run(tmp_path, code, api_host=""):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("curl", FAKE_CURL), ("sleep", FAKE_SLEEP)):
        f = bin_dir / name
        f.write_text(body, encoding="utf-8", newline="\n")
        f.chmod(0o755)
    work = tmp_path / "work"
    work.mkdir()
    for n in ("urls.log", "sleeps.log", "events.log"):
        (tmp_path / n).write_text("", encoding="utf-8")
    script = tmp_path / "health.sh"
    script.write_text(_script(), encoding="utf-8", newline="\n")
    summary = tmp_path / "summary.md"
    summary.write_text("", encoding="utf-8")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "STATE": str(tmp_path),
        "FAKE_CODE": code,
        "VM_HOST": EXAMPLE_IP,
        "API_HOST": api_host,
        "GITHUB_STEP_SUMMARY": str(summary),
    }
    p = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)], cwd=work, env=env,
                       capture_output=True, text=True, timeout=60)
    urls = (tmp_path / "urls.log").read_text(encoding="utf-8").splitlines()
    sleeps = (tmp_path / "sleeps.log").read_text(encoding="utf-8").splitlines()
    return p, urls, sleeps, summary.read_text(encoding="utf-8")


@needs_bash
def test_health_200_one_call_and_summary(tmp_path):
    p, urls, sleeps, summary = _run(tmp_path, "200")
    assert p.returncode == 0, p.stdout + p.stderr
    assert len(urls) == 1 and not sleeps
    assert "### Data health: HTTP 200" in summary
    for k in ("symbol", "source", "last_bar", "orders_blocked"):
        assert f"- {k}:" in summary


@needs_bash
def test_health_503_three_attempts_and_message(tmp_path):
    p, urls, sleeps, summary = _run(tmp_path, "503")
    assert p.returncode == 1
    assert len(urls) == 3 and len(sleeps) == 2
    assert "the bot is running but sends no orders" in p.stdout
    assert "### Data health: HTTP 503" in summary


@needs_bash
def test_health_000_three_attempts_and_message(tmp_path):
    p, urls, sleeps, summary = _run(tmp_path, "000")
    assert p.returncode == 1
    assert len(urls) == 3 and len(sleeps) == 2
    assert "does not respond (connection failed or over 90 s)" in p.stdout
    assert "### Data health: HTTP 000" in summary


@needs_bash
def test_health_other_code_message(tmp_path):
    p, urls, _, _ = _run(tmp_path, "500")
    assert p.returncode == 1
    assert len(urls) == 3
    assert "answers 500" in p.stdout


@needs_bash
def test_health_url_and_address_never_in_logs(tmp_path):
    p, urls, _, summary = _run(tmp_path, "200")
    assert urls == [f"https://quant.{EXAMPLE_DASHED}{SSLIP}/api/data-health"]
    visible = "\n".join(l for l in (p.stdout + p.stderr).splitlines() if not l.startswith("::add-mask::"))
    assert "::add-mask::" + EXAMPLE_DASHED in p.stdout
    for text in (visible, summary):
        assert EXAMPLE_DASHED not in text and EXAMPLE_IP not in text


@needs_bash
def test_health_api_host_replaces_the_sslip_name(tmp_path):
    p, urls, _, _ = _run(tmp_path, "200", api_host="api.example.test")
    assert p.returncode == 0, p.stdout + p.stderr
    assert urls == ["https://api.example.test/api/data-health"]


# --- QA additions: what the first version of the tests did not pin down -------------------------------------------

def _events(tmp_path):
    return (tmp_path / "events.log").read_text(encoding="utf-8").splitlines()


@needs_bash
def test_health_retries_wait_20_s_between_attempts_and_never_after_the_last(tmp_path):
    p, _, _, _ = _run(tmp_path, "503")
    kinds = [e.split()[0] + (" " + e.split()[1] if e.startswith("sleep") else "") for e in _events(tmp_path)]
    assert kinds == ["curl", "sleep 20", "curl", "sleep 20", "curl"], kinds


@needs_bash
def test_health_curl_has_the_90_s_timeout_and_the_data_health_url(tmp_path):
    _run(tmp_path, "200")
    (call,) = _events(tmp_path)
    assert " --max-time 90 " in call + " "
    assert " -w %{http_code} " in call + " "
    assert call.endswith("/api/data-health")


@needs_bash
def test_health_summary_lists_all_the_fields_of_the_answer(tmp_path):
    _, _, _, summary = _run(tmp_path, "200")
    for k in ("symbol", "interval", "requested_source", "source", "last_bar", "age_seconds", "orders_blocked", "detail"):
        assert f"- {k}: " in summary, k


@needs_bash
def test_health_other_code_message_is_complete(tmp_path):
    p, _, _, _ = _run(tmp_path, "500")
    assert "::error::/api/data-health answers 500: data check failed (see the summary)." in p.stdout


@needs_bash
def test_health_no_error_annotation_on_200(tmp_path):
    p, _, _, _ = _run(tmp_path, "200")
    assert "::error::" not in p.stdout


def _yaml(f):
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(TEXTS[f])


def _on(d):
    return d[True] if True in d else d["on"]  # PyYAML reads the key «on» as True


PERMISSIONS = {
    "deploy-backend.yml": {"contents": "read"},
    "sentinel.yml": {"contents": "read", "issues": "write", "actions": "write"},
    "sentinel-guard.yml": {"actions": "write", "contents": "read", "issues": "write"},
    "render-keys.yml": {"contents": "read"},
    "render-relay.yml": {"contents": "read"},
}
NAMES = {
    "deploy-backend.yml": "Deploy backend",
    "sentinel.yml": "VM sentinel",
    "sentinel-guard.yml": "Sentinel guard",
    "render-keys.yml": "Render keys",
    "render-relay.yml": "Render bot relay",
}


@pytest.mark.parametrize("f", list(COMMON))
def test_name_and_permissions_as_before(f):
    d = _yaml(f)
    assert d["name"] == NAMES[f]
    assert d["permissions"] == PERMISSIONS[f]


def test_triggers_as_before():
    exp = {
        "deploy-backend.yml": {"push": {"branches": ["main"], "paths": [
            "**.py", "requirements.txt", "templates/**", "Dockerfile", "deploy/**", ".github/workflows/deploy-backend.yml"]},
            "workflow_dispatch": None},
        "sentinel.yml": {"schedule": [{"cron": "7 * * * *"}],
                           "workflow_dispatch": {"inputs": {"duration": {
                               "description": "Seconds of checks before the next run starts "
                                              "(empty = 5 h 40 min; for tests)", "required": False, "default": ""}}},
                           "push": {"branches": ["main"], "paths": [".github/workflows/sentinel.yml"]}},
        "sentinel-guard.yml": {"workflow_run": {"workflows": ["VM sentinel"], "types": ["completed"]},
                                   "workflow_dispatch": {"inputs": {"after": {
                                       "description": "The sentinel run that is finishing (it does not count as running)",
                                       "required": False, "default": ""}}}},
        "render-keys.yml": {"workflow_dispatch": None,
                              "push": {"branches": ["main"], "paths": [".github/workflows/render-keys.yml"]}},
        "render-relay.yml": {"workflow_dispatch": None,
                                 "push": {"branches": ["main"], "paths": [".github/workflows/render-relay.yml"]}},
    }
    for f, e in exp.items():
        assert _on(_yaml(f)) == e, f


def test_with_and_secrets_are_exactly_these():
    exp_with = {
        "deploy-backend.yml": ["app", "host", "api_host", "vm_user", "keys", "values", "package", "checks"],
        "sentinel.yml": ["vm_apps", "api_host", "render_host", "render_path", "summary_jq", "issue_title",
                           "issue_text", "sentinel_file", "guard_file", "interval", "duration"],
        "sentinel-guard.yml": ["after", "rounds", "pause", "sentinel_name", "sentinel_file"],
        "render-keys.yml": ["render_service_id", "render_service_name", "keys", "required_keys"],
        "render-relay.yml": ["render_service_id", "render_service_name", "variable", "host", "path", "api_host"],
    }
    exp_sec = {
        "deploy-backend.yml": {"VM_HOST": "VM_HOST", "VM_SSH_KEY": "VM_SSH_KEY", "VALUE_1": "CONTROL_API_KEY"},
        "sentinel.yml": {"VM_HOST": "VM_HOST"},
        "sentinel-guard.yml": {},
        "render-keys.yml": {"RENDER_API_KEY": "RENDER_API_KEY", "VALUE_1": "CONTROL_API_KEY"},
        "render-relay.yml": {"RENDER_API_KEY": "RENDER_API_KEY", "VM_HOST": "VM_HOST"},
    }
    for f in COMMON:
        jobs = _yaml(f)["jobs"]
        (call,) = [j for j in jobs.values() if "uses" in j]
        assert sorted(call["with"]) == sorted(exp_with[f]), f
        got = {k: re.fullmatch(r"\$\{\{ secrets\.(\w+) \}\}", v).group(1) for k, v in call.get("secrets", {}).items()}
        assert got == exp_sec[f], f
