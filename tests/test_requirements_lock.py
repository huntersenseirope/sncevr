# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""requirements-lock.txt (pip-compile, with hashes) must match requirements.txt and be what CI installs."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK = (ROOT / "requirements-lock.txt").read_text(encoding="utf-8")


# No `packaging` import: it is only a transitive dependency of pytest, so this small parser handles the
# simple "name[extras] >=a,<b" lines of requirements.txt.
def canonicalize_name(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def _version(text):
    return tuple(int(x) for x in re.findall(r"\d+", text)[:3])


def _satisfies(version, specifier):
    have = _version(version)
    ops = {">=": lambda a, b: a >= b, "<=": lambda a, b: a <= b, "==": lambda a, b: a == b,
           ">": lambda a, b: a > b, "<": lambda a, b: a < b}
    for part in specifier.split(","):
        m = re.fullmatch(r"\s*(>=|<=|==|>|<)\s*(\d+(?:\.\d+)*)\s*", part)
        assert m, f"unsupported specifier '{part}' (extend the parser in this test)"
        want = _version(m[2])
        width = max(len(have), len(want))
        pad = lambda t: t + (0,) * (width - len(t))
        if not ops[m[1]](pad(have), pad(want)):
            return False
    return True


def _top_level():
    out = []
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            m = re.fullmatch(r"([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?\s*(.*)", line)
            assert m, line
            out.append((m[1], m[2]))
    return out


def _pins():
    # "name==version \" lines; extras are stripped (--strip-extras) so the name is plain.
    return {canonicalize_name(m[1]): m[2] for m in re.finditer(r"^([A-Za-z0-9_.-]+)==(\S+)", LOCK, re.M)}


def test_every_top_level_requirement_is_pinned_and_satisfied():
    pins = _pins()
    top = _top_level()
    assert top, "requirements.txt has no requirements?"
    for req_name, specifier in top:
        name = canonicalize_name(req_name)
        assert name in pins, f"{req_name} missing from requirements-lock.txt (regenerate it)"
        assert not specifier or _satisfies(pins[name], specifier), (
            f"{req_name}=={pins[name]} in the lock does not satisfy '{specifier}' (regenerate it)")


def test_version_parser_sanity():
    assert _satisfies("2.3.1", ">=2.1,<3.0") and not _satisfies("3.0.0", ">=2.1,<3.0")
    assert _satisfies("1.26", ">=1.26.0") and not _satisfies("2.5.0", "<2.5")


def test_every_pinned_package_has_a_sha256_hash_and_header_is_as_expected():
    blocks = re.split(r"(?m)^(?=[A-Za-z0-9_.-]+==)", LOCK)[1:]
    assert len(blocks) == len(_pins()) and blocks
    for b in blocks:
        assert "--hash=sha256:" in b, b.splitlines()[0]
    head = LOCK.split("\n\n", 1)[0] if "\n\n" in LOCK else LOCK[:600]
    assert "Python 3.12" in LOCK[:400] and "--generate-hashes" in LOCK[:600], head


def _workflow(name):
    import yaml

    return yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))


def _install_step(steps):
    return next(s for s in steps if s.get("name") == "Dependencies")


def test_pages_workflow_installs_the_lock_with_hashes():
    steps = _workflow("pages.yml")["jobs"]["build"]["steps"]
    assert "pip install --require-hashes -r requirements-lock.txt" in _install_step(steps)["run"]
    setup = next(s for s in steps if str(s.get("uses", "")).startswith("actions/setup-python"))
    assert setup["with"]["cache-dependency-path"] == "requirements-lock.txt"


def test_ci_lock_job_mirrors_the_pages_install_step():
    pages = _install_step(_workflow("pages.yml")["jobs"]["build"]["steps"])
    steps = _workflow("test.yml")["jobs"]["lock"]["steps"]
    assert _install_step(steps)["run"] == pages["run"]
    runs = "\n".join(s.get("run", "") for s in steps)
    assert "pip check" in runs and "tools.bot_once" in runs


def test_dependabot_watches_pip_monthly():
    import yaml

    cfg = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    pip = [u for u in cfg["updates"] if u["package-ecosystem"] == "pip"]
    assert len(pip) == 1
    assert pip[0]["directory"] == "/" and pip[0]["schedule"]["interval"] == "monthly"
