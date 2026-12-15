"""The repo is public: the VM's IP is only in the VM_HOST secret (as in BoatRadar).

No file tracked by git writes it, neither as an IP (in place of the secret or the variable) nor inside
an sslip.io name; the only IP allowed in the examples is 130.61.10.20.
"""
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = {"130-61-10-20", "130.61.10.20"}
# local and private addresses (test services, containers) are not the VM's IP
LOCAL = re.compile(r"^(127\.|0\.0\.0\.0$|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)")


def _tracked():
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    keep = re.compile(r"\.(ya?ml|md|py|js|json|sh|html)$")
    return [f for f in out.split("\0") if f and (keep.search(f) or f.endswith("Dockerfile")) and (ROOT / f).is_file()]


def test_vm_ip_only_in_the_secret():
    files = _tracked()
    assert ".github/workflows/deploy-backend.yml" in files
    for f in files:
        text = (ROOT / f).read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(r"\b(\d{1,3}(?:-\d{1,3}){3})\.sslip\.io", text):
            assert m.group(1) in EXAMPLES, f"{f}: sslip.io name with a real IP: use the secret VM_HOST"
        for m in re.finditer(r"VM_HOST\s*[:=]\s*\$\{\{([^}]*)\}\}", text):
            assert m.group(1).strip() == "secrets.VM_HOST", f"{f}: VM_HOST must be taken only from the secret"
        if f.startswith(".github/workflows/"):
            for m in re.finditer(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text):
                assert m.group(0) in EXAMPLES or LOCAL.match(m.group(0)), f"{f}: IPv4 address written in the file: use the VM_HOST secret"
    for f in ("deploy-backend.yml", "pages.yml"):
        text = (ROOT / ".github/workflows" / f).read_text(encoding="utf-8")
        assert re.search(r"::add-mask::\$\{VM_HOST//\./-\}", text), f"{f}: ::add-mask:: of the dashed form"


def _workflows():
    return sorted((ROOT / ".github" / "workflows").glob("*.yml"))


def test_no_ip_in_the_sslip_names_with_dots():
    # also the dotted form, <app>.<IP with dots>.sslip.io (sslip.io accepts dots and dashes), in every tracked file
    for f in _tracked():
        text = (ROOT / f).read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(r"\b(\d{1,3}(?:\.\d{1,3}){3})\.sslip\.io", text):
            assert m.group(1) in EXAMPLES, f"{f}: sslip.io name with a real IP: use the secret VM_HOST"


def test_every_workflow_that_reads_vm_host_masks_the_dashed_form():
    # GitHub masks the secret as it is (with dots), not the dashed form of the sslip.io names
    readers = []
    for p in _workflows():
        text = p.read_text(encoding="utf-8")
        if "secrets.VM_HOST" not in text:
            continue
        # a caller that passes only VM_HOST to a common GateVM workflow has no scripts: GateVM masks the address
        if "uses: lorenzomp7/GateVM/" in text and not re.search(r"^\s+run:", text, re.M):
            continue
        readers.append(p)
    assert len(readers) >= 2, [p.name for p in readers]
    assert "deploy-backend.yml" in [p.name for p in readers], "the health job still reads VM_HOST here"
    for p in readers:
        text = p.read_text(encoding="utf-8")
        direct = re.search(r"::add-mask::\$\{VM_HOST//\./-\}", text)
        via = re.search(r"(\w+)=\"\$\{VM_HOST//\./-\}\"", text)
        assert direct or (via and f"::add-mask::${via.group(1)}" in text), \
            f"{p.name}: reads VM_HOST but does not mask the dashed form"
