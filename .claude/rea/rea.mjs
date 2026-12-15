#!/usr/bin/env node
// Starts REA (https://github.com/morluto/rea, MIT licence) with the pinned version and the
// APK tools (JADX headless, Apktool) installed by .claude/rea/install.sh
// (Linux, macOS, cloud sessions) or by .claude/rea/install-windows.ps1 (Windows).
//
//   node .claude/rea/rea.mjs                     MCP server on stdio (used by .mcp.json)
//   node .claude/rea/rea.mjs <command> [...]     a REA command from the terminal,
//                                                e.g. inspect-android-package app.apk --detail summary --evidence_output out.json
//
// Works the same on Linux, macOS and Windows; `rea` does not need to be installed globally.
import { spawn } from 'node:child_process';
import { existsSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';

const REA_VERSION = '6.10.1';
const JADX_JAR = 'jadx-headless-mcp-0.7.1-all.jar';
const FAMILIES = 'android,apktool,artifact,adb,flutter';
const win = process.platform === 'win32';

export function toolDir() {
  if (process.env.REA_TOOLS_DIR) return process.env.REA_TOOLS_DIR;
  if (win) return join(process.env.LOCALAPPDATA || join(homedir(), 'AppData', 'Local'), 'rea');
  return join(process.env.XDG_CACHE_HOME || join(homedir(), '.cache'), 'rea-tools');
}

export function reaEnv(base = process.env) {
  const dir = toolDir();
  const env = { ...base };
  // REA looks for the JAR only when a tool uses it: the path can be set
  // even if the background installation has not finished yet.
  if (!env.REA_JADX_MCP_JAR) env.REA_JADX_MCP_JAR = join(dir, JADX_JAR);
  const apktool = join(dir, win ? 'apktool.bat' : 'apktool');
  const managed = existsSync(join(dir, '.install-state'));
  if (!env.REA_APKTOOL_COMMAND && (managed || existsSync(apktool))) env.REA_APKTOOL_COMMAND = apktool;
  if (!env.REA_MCP_TOOL_FAMILIES) env.REA_MCP_TOOL_FAMILIES = FAMILIES;
  return env;
}

function nodeOk(v = process.versions.node) {
  const [maj, min, pat] = v.split('.').map(Number);
  const ge = (a, b, c) => maj > a || (maj === a && (min > b || (min === b && pat >= c)));
  return (maj === 22 && ge(22, 23, 4)) || (maj === 24 && ge(24, 22, 1)) || ge(26, 12, 1);
}

function npxCommand() {
  const bin = dirname(process.execPath);
  const candidates = win
    ? [join(bin, 'node_modules', 'npm', 'bin', 'npx-cli.js')]
    : [join(bin, '..', 'lib', 'node_modules', 'npm', 'bin', 'npx-cli.js'),
       join(bin, 'node_modules', 'npm', 'bin', 'npx-cli.js')];
  const cli = candidates.find((p) => existsSync(p));
  if (cli) return { cmd: process.execPath, pre: [cli], shell: false };
  return { cmd: 'npx', pre: [], shell: win };
}

function main() {
  if (!nodeOk()) {
    process.stderr.write(`REA ${REA_VERSION} needs Node ^22.23.4, ^24.22.1 or >=26.12.1; here there is ${process.versions.node}.\n`);
    process.exit(1);
  }
  const args = process.argv.slice(2);
  const reaArgs = args.length ? args : ['--mcp'];
  const { cmd, pre, shell } = npxCommand();
  const child = spawn(cmd, [...pre, '-y', `rea-agents@${REA_VERSION}`, ...reaArgs], {
    stdio: 'inherit',
    env: reaEnv(),
    shell,
  });
  for (const sig of ['SIGINT', 'SIGTERM', 'SIGHUP']) {
    process.on(sig, () => { try { child.kill(sig); } catch { /* already exited */ } });
  }
  child.on('error', (e) => {
    process.stderr.write(`REA does not start: ${e.message}\n`);
    process.exit(1);
  });
  child.on('exit', (code, signal) => process.exit(code ?? (signal ? 1 : 0)));
}

if (import.meta.url === `file://${process.argv[1]}` || process.argv[1]?.endsWith('rea.mjs')) main();
