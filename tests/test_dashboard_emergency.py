# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Dashboard: «Close all and stop», «Resume» and «Unblock SYMBOL» (hidden in the site without a server)."""
import re

from tests.test_dashboard_page import HTML, SCRIPT, function_body, needs_node, page, run_js  # noqa: F401 (page: fixture)

HELD = "{ running: true, account: { broker: 'paper', cash: 5000, equity: 6000, market_value: 1000, positions: { SPY: 10 }, orders: [] } }"


@needs_node
def test_flatten_confirm_text_shows_position_and_value():
    held, tiny, none, unknown = run_js("""[
      flattenConfirmText({ account: { positions: { SPY: 12.5, QQQ: 0 }, market_value: 6250.5 } }),
      flattenConfirmText({ account: { positions: { 'ETH-USD': 0.00001234 }, market_value: 1.5 } }),
      flattenConfirmText({ account: { positions: {} } }), flattenConfirmText(null)]""")
    assert held.startswith("Close everything and stop the bot?") and "SPY 12.5" in held and "QQQ" not in held
    assert "6250.5" in held and "Resume" in held
    assert "ETH-USD 0.00001234" in tiny
    assert "no open positions" in none and "Resume" in none
    assert "are not known" in unknown


def test_page_flatten_asks_and_sends_one_request_with_a_key(page):
    u = page(f"""
      const status = STATUS({HELD});
      const p = await loaded({{ confirmAnswer: false, crypto: {{ randomUUID: (() => {{ let n = 0; return () => `key-${{++n}}`; }})() }} }}, status);
      p.el("ctl-flatten").textContent = "Close everything and stop";
      p.run('control("flatten")'); await p.settle();
      const cancelled = {{ asked: [...p.asked], sent: p.sentTo("/api/bot/flatten") }};
      p.net.confirm = true;
      p.run('control("flatten")'); await p.settle(); p.advance(0.15); p.run('control("flatten")'); await p.settle();
      const calls = p.calls.filter(c => c.url.includes("/api/bot/flatten"));
      return {{ cancelled, sent: calls.length, headers: calls[0].opts.headers, method: calls[0].opts.method,
               busy: p.el("ctl-flatten").textContent }};
    """)
    assert len(u["cancelled"]["asked"]) == 1 and "SPY 10" in u["cancelled"]["asked"][0] and u["cancelled"]["sent"] == 0
    assert u["sent"] == 1 and u["method"] == "POST" and u["busy"] == "Closing…"
    assert set(u["headers"]) == {"X-API-Key", "Idempotency-Key"} and u["headers"]["Idempotency-Key"] == "key-1"


def test_page_resume_only_with_kill_switch(page):
    u = page("""
      const out = {};
      for (const [name, extra] of [["absent", {}], ["off", { kill_switch: false }], ["on", { kill_switch: true }]]) {
        const p = await loaded({}, STATUS(extra));
        out[name] = { hidden: p.el("ctl-resume").hidden, status: p.el("status").textContent };
      }
      const p = await loaded({}, STATUS({ kill_switch: true }));
      p.el("ctl-resume").textContent = "Resume";
      p.run('control("resume")'); await p.settle();
      const asked = p.asked.length, sent = p.calls.filter(c => c.url.includes("/api/bot/resume"));
      out.click = { asked, sent: sent.length, headers: sent.length ? Object.keys(sent[0].opts.headers) : [] };
      return out;
    """)
    assert u["absent"]["hidden"] is True and u["off"]["hidden"] is True and u["on"]["hidden"] is False
    assert "Emergency switch" in u["on"]["status"] and "Emergency switch" not in u["off"]["status"]
    assert u["click"] == {"asked": 1, "sent": 1, "headers": ["X-API-Key"]}


UNCERTAIN = "[{ symbol: 'SPY', client_id: '20240305-1400-SPY-buy-x', side: 'BUY', since: '2024-03-05T14:03:00+00:00' }]"


def test_page_unblock_buttons_per_uncertain_symbol(page):
    u = page(f"""
      const p = await loaded({{ confirmAnswer: false }}, STATUS({{ uncertain_symbols: {UNCERTAIN} }}));
      const box = p.el("unblock-controls");
      const shown = {{ hidden: box.hidden, buttons: box.children.map(b => b.textContent), status: p.el("status").textContent }};
      box.children[0].click(); await p.settle();
      const cancelled = {{ asked: [...p.asked], sent: p.sentTo("/api/bot/unblock") }};
      p.net.confirm = true;
      box.children[0].click(); await p.settle(); box.children[0].click(); await p.settle();
      const calls = p.calls.filter(c => c.url.includes("/api/bot/unblock"));
      await p.respond("/api/bot/unblock", 200, {{ detail: "SPY unblocked" }});
      await p.respond("/api/status", 200, STATUS({{ uncertain_symbols: [] }})); await p.respond("/api/logs", 200, LOGS());
      return {{ shown, cancelled, urls: calls.map(c => c.url), opts: calls.map(c => [c.opts.method, Object.keys(c.opts.headers), c.opts.body ?? null]),
               afterHidden: box.hidden }};
    """)
    assert u["shown"]["hidden"] is False and u["shown"]["buttons"] == ["Unblock SPY"]
    assert "Blocked orders (uncertain outcome)" in u["shown"]["status"] and "SPY" in u["shown"]["status"]
    assert len(u["cancelled"]["asked"]) == 1 and "SPY" in u["cancelled"]["asked"][0] and u["cancelled"]["sent"] == 0
    assert u["urls"] == ["/api/bot/unblock?symbol=SPY"]            # a single send, symbol in the query
    assert u["opts"] == [["POST", ["X-API-Key"], None]]            # no body, no Content-Type
    assert u["afterHidden"] is True


def test_static_site_hides_flatten_resume_and_unblock(page):
    u = page(f"""
      const p = makePage({{ staticSite: true }});
      await p.settle();
      await p.respond("state/status.json", 200, STATUS({{ kill_switch: true, uncertain_symbols: {UNCERTAIN} }}));
      await p.respond("state/logs.json", 200, LOGS());
      return {{ controls: p.el("controls").hidden, unblock: p.el("unblock-controls").hidden,
               buttons: p.el("unblock-controls").children.length, status: p.el("status").textContent }};
    """)
    assert u["controls"] is True and u["unblock"] is True and u["buttons"] == 0
    assert "Emergency switch" in u["status"] and "Blocked orders (uncertain outcome)" in u["status"]


def test_new_control_buttons_have_ids_and_the_api_accepts_the_headers():
    assert re.search(r'<button id="ctl-flatten" type="button"[^>]*onclick="control\(\'flatten\'\)"', HTML)
    assert re.search(r'<button id="ctl-resume" type="button"[^>]*onclick="control\(\'resume\'\)"[^>]*hidden', HTML)
    controls = re.search(r'<div class="row" id="controls".*?</div>', HTML, re.S).group(0)
    assert 'id="ctl-flatten"' in controls and 'id="ctl-resume"' in controls     # inside #controls: hidden with STATIC
    assert re.search(r'id="unblock-controls"[^>]*hidden', HTML)
    body = function_body("control")
    assert '"Idempotency-Key"' in body and "window.confirm(" in body
    # No new header: CORS allows only X-API-Key and Idempotency-Key, so no Content-Type or body.
    assert "Content-Type" not in body and re.search(r'fetch\([^\n]*\{ method: "POST", headers, signal \}\)', body)
    from pathlib import Path
    assert 'allow_headers=["X-API-Key", "Idempotency-Key"]' in (Path(__file__).parent.parent / "main.py").read_text(
        encoding="utf-8")
