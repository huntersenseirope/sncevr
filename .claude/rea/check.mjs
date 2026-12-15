#!/usr/bin/env node
// Checks that REA works the way Claude uses it: starts this repo's MCP server
// (.claude/rea/rea.mjs), asks for the list of tools and, if you pass an APK, reads its
// manifest with inspect_android_package (needs JADX).
//
//   node .claude/rea/check.mjs              server and tools
//   node .claude/rea/check.mjs app.apk      also a real analysis
//
// Exits with 1 if something is wrong.
import { spawn } from 'node:child_process';
import { existsSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { reaEnv, toolDir } from './rea.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const apk = process.argv[2] ? resolve(process.argv[2]) : null;
const env = reaEnv();
console.log(`tools in: ${toolDir()}`);
console.log(`  JADX:    ${existsSync(env.REA_JADX_MCP_JAR) ? 'yes' : 'NO'}  ${env.REA_JADX_MCP_JAR}`);
console.log(`  Apktool: ${env.REA_APKTOOL_COMMAND && existsSync(env.REA_APKTOOL_COMMAND) ? 'yes' : 'NO'}  ${env.REA_APKTOOL_COMMAND ?? '(from the PATH)'}`);

const child = spawn(process.execPath, [join(here, 'rea.mjs')], { stdio: ['pipe', 'pipe', 'pipe'] });
let buf = '';
let stderr = '';
let nextId = 1;
const waiting = new Map();
child.stderr.on('data', (d) => { stderr += d; });
child.stdout.on('data', (d) => {
  buf += d;
  let i;
  while ((i = buf.indexOf('\n')) >= 0) {
    const line = buf.slice(0, i).trim();
    buf = buf.slice(i + 1);
    let msg;
    try { msg = JSON.parse(line); } catch { continue; }
    if (msg.id != null && waiting.has(msg.id)) {
      waiting.get(msg.id)(msg);
      waiting.delete(msg.id);
    }
  }
});

function send(obj) { child.stdin.write(JSON.stringify(obj) + '\n'); }
function call(method, params, ms) {
  const id = nextId++;
  send({ jsonrpc: '2.0', id, method, params });
  return new Promise((ok, ko) => {
    const t = setTimeout(() => ko(new Error(`${method}: no answer in ${ms / 1000} s`)), ms);
    waiting.set(id, (m) => { clearTimeout(t); ok(m); });
  });
}

let failed = false;
try {
  // The first start downloads REA with npx: it can take a minute.
  const init = await call('initialize', {
    protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 'rea-check', version: '1' },
  }, 180000);
  if (init.error) throw new Error('initialize: ' + JSON.stringify(init.error));
  send({ jsonrpc: '2.0', method: 'notifications/initialized' });
  console.log(`MCP server: ${init.result.serverInfo?.name} ${init.result.serverInfo?.version}`);

  const list = await call('tools/list', {}, 60000);
  const names = (list.result?.tools ?? []).map((t) => t.name);
  console.log(`MCP tools: ${names.length}`);
  for (const n of ['inspect_android_package', 'inspect_apk_signature', 'decode_android_resources',
    'identify_flutter_build', 'pull_adb_package']) {
    const ok = names.includes(n);
    if (!ok) failed = true;
    console.log(`  ${ok ? 'yes' : 'NO'}  ${n}`);
  }

  if (apk) {
    const res = await call('tools/call', {
      name: 'inspect_android_package', arguments: { path: apk, detail: 'summary' },
    }, 600000);
    const text = JSON.stringify(res.result ?? res.error);
    const pkg = text.match(/"package_name":"([^"]+)"/);
    const ver = text.match(/"version_name":"([^"]+)"/);
    if (res.error || res.result?.isError || !pkg) {
      failed = true;
      console.log('inspect_android_package: ERROR');
      console.log(text.slice(0, 1200));
    } else {
      console.log(`inspect_android_package: ${pkg[1]} ${ver ? ver[1] : ''} (JADX works)`);
    }
  }
} catch (e) {
  failed = true;
  console.log('ERROR: ' + e.message);
  const tail = stderr.split('\n').filter((l) => l && !l.startsWith('Picked up')).slice(-15).join('\n');
  if (tail) console.log(tail);
} finally {
  child.kill();
}
console.log(failed ? 'REA: NOT ready' : 'REA: ready');
process.exit(failed ? 1 : 0);
