# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""config.js of the dashboard on Pages: first the VM, then Render (like BoatRadar's tools/config-pages.js)."""
import json
import re
from pathlib import Path

import pytest

from tools.config_pages import backends, config_js

ROOT = Path(__file__).resolve().parent.parent


def _apis(js: str) -> list:
    m = re.search(r"window\.QTS_APIS = (\[.*\]);", js)
    return json.loads(m.group(1))


def test_vm_then_render():
    lst = backends({"VM_HOST": "130.61.10.20"})
    assert lst == [
        {"url": "https://quant.130-61-10-20.sslip.io", "name": "Oracle VM", "sleeps": False},
        {"url": "https://quanttradingsystem.onrender.com", "name": "Render", "sleeps": True},
    ]


def test_config_js_has_list_and_first_server():
    js = config_js({"VM_HOST": "130.61.10.20"})
    assert _apis(js)[0]["name"] == "Oracle VM"
    assert "window.QTS_API = window.QTS_APIS[0].url;" in js


def test_api_host_and_render_host():
    lst = backends({"VM_HOST": "130.61.10.20", "API_HOST": "https://api.example.com/",
                    "RENDER_HOST": "https://other.onrender.com/"})
    assert [b["url"] for b in lst] == ["https://api.example.com", "https://other.onrender.com"]


@pytest.mark.parametrize("env", [
    {"VM_HOST": "300.1.2.3"},
    {"VM_HOST": "vm.example.com"},              # a name without API_HOST: sslip.io wants an IP
    {"VM_HOST": "130.61.10.20", "API_HOST": "a b"},
    {"VM_HOST": "130.61.10.20", "RENDER_HOST": "x;alert(1)"},
])
def test_invalid_values(env):
    with pytest.raises(ValueError) as e:
        config_js(env)
    assert "300.1.2.3" not in str(e.value)        # the secret's IP does not go in the messages


def test_pages_uses_the_script_in_vm_mode():
    text = (ROOT / ".github/workflows/pages.yml").read_text(encoding="utf-8")
    assert "tools/config_pages.py > _site/config.js" in text
    assert "RENDER_HOST" in text


def test_dashboard_knows_the_server_list():
    html = (ROOT / "templates/dashboard.html").read_text(encoding="utf-8")
    assert "window.QTS_APIS" in html
    assert "PRIMARY_RECHECK_MS" in html
