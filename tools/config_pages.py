#!/usr/bin/env python3
# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""
Writes config.js for GitHub Pages in VM mode: the dashboard's server list, first the Oracle VM (always
on) then Render (it falls asleep), like BoatRadar's tools/config-pages.js. The page switches to Render by itself
when the VM does not answer and goes back to the VM as soon as it answers again.

Inputs (environment variables, from pages.yml):
  VM_HOST     the VM's IP (secret, never written in the repo) → https://quant.<IP with dashes>.sslip.io
  API_HOST    HTTPS name of the API on the VM, if there is a domain (instead of sslip.io)
  RENDER_HOST name of the backup service on Render (default quanttradingsystem.onrender.com)

Usage: python3 tools/config_pages.py > _site/config.js
Exits with 1, writing nothing, if an address is not a valid host name.
"""
from __future__ import annotations

import json
import os
import re
import sys

RENDER_DEFAULT = "quanttradingsystem.onrender.com"
_LABEL = r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
NAME_RE = re.compile(rf"^{_LABEL}(?:\.{_LABEL})*$", re.I)
IPV4_RE = re.compile(r"^(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(\.(25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}$")


def _is_name(h: str) -> bool:
    return bool(IPV4_RE.match(h)) if re.fullmatch(r"[\d.]+", h) else bool(NAME_RE.match(h))


def clean_host(value: str | None, name: str) -> str:
    """'https://x.onrender.com/' → 'x.onrender.com'; empty → ''."""
    host = re.sub(r"/+$", "", re.sub(r"^https?://", "", str(value or "").strip(), flags=re.I))
    if host and not _is_name(host):
        raise ValueError(f"{name} not valid: a host name is required, e.g. {RENDER_DEFAULT}")
    return host


def backends(env: dict) -> list[dict]:
    vm_ip = str(env.get("VM_HOST") or "").strip()
    if vm_ip and not IPV4_RE.match(vm_ip) and not env.get("API_HOST"):
        # no value in the message: it is the secret with the VM's IP
        raise ValueError("VM_HOST not valid: the VM's public IP is required (or set API_HOST)")
    api = clean_host(env.get("API_HOST"), "API_HOST")
    vm = api or (vm_ip and f"quant.{vm_ip.replace('.', '-')}.sslip.io")
    out = []
    if vm:
        out.append({"url": f"https://{vm}", "name": "Oracle VM", "sleeps": False})
    render = clean_host(env.get("RENDER_HOST") or RENDER_DEFAULT, "RENDER_HOST")
    if render.lower() != (vm or "").lower():
        out.append({"url": f"https://{render}", "name": "Render", "sleeps": True})
    return out


def config_js(env: dict) -> str:
    lst = backends(env)
    return (f"window.QTS_APIS = {json.dumps(lst, separators=(',', ':'))};\n"
            "window.QTS_API = window.QTS_APIS[0].url;\n")


if __name__ == "__main__":
    try:
        sys.stdout.write(config_js(dict(os.environ)))
    except ValueError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        sys.exit(1)
