// claude-ws-watch.mjs —— 事件驱动版：订阅 mihomo /connections WebSocket，
// Claude 的连接一出现「没走 AI-UK」，毫秒级把它关掉。
//
// 用法：
//   node claude-ws-watch.mjs            # 正常执行（会封禁+杀进程）
//   node claude-ws-watch.mjs --dry      # 只记录，不动手
//
// 日志：<INSTALL_DIR>\logs\ws-watch.log
// 心跳：<INSTALL_DIR>\logs\ws-watch.heartbeat

import { appendFileSync, writeFileSync } from 'node:fs';
import { execSync } from 'node:child_process';

const DRY = process.argv.includes('--dry');
import { CONFIG } from './ws-config.mjs';
const CTRL = CONFIG.ctrl;
const LOG = CONFIG.log;
const HB = CONFIG.hb;
const CLAUDE_EXE = CONFIG.claudeExe;
const REQUIRED_CHAIN = CONFIG.group;
const NEED_HITS = 1;          // 命中即动手（空 chains 的快照会被忽略，防重载瞬态）
const COOLDOWN_MS = 5000;

let hits = 0;
let lastAction = 0;

function log(msg) {
  const line = `${new Date().toISOString()} ${msg}\n`;
  try { appendFileSync(LOG, line); } catch {}
}

function isClaudeConn(c) {
  const p = (c.metadata?.processPath || '').toLowerCase();
  const h = (c.metadata?.host || '').toLowerCase();
  if (p.includes('anthropicclaude') || p.endsWith('\\claude.exe')) return true;
  return false;
}

function chainOf(c) {
  return (c.chains || []).join('>');
}

function act(reason) {
  const now = Date.now();
  if (now - lastAction < COOLDOWN_MS) return;
  lastAction = now;
  if (DRY) { log(`[dry] would block+kill: ${reason}`); return; }
  try {
    try {
      execSync(`netsh advfirewall firewall add rule name="ClaudeGuard-Block-claude" dir=out program="${CLAUDE_EXE}" action=block enable=yes`, { stdio: 'ignore' });
      log('firewall block added');
    } catch {}
    try {
      execSync('taskkill /IM claude.exe /F', { stdio: 'ignore' });
      log('taskkill claude.exe');
    } catch {}
    log(`BLOCKED: ${reason}`);
  } catch (e) {
    log(`action failed: ${e.message}`);
  }
}

function handleSnapshot(text) {
  let data;
  try { data = JSON.parse(text); } catch { return; }
  const conns = data.connections || [];
  try { writeFileSync(HB, new Date().toISOString()); } catch {}
  const bad = conns.filter((c) => isClaudeConn(c) && (c.chains || []).length > 0 && !(c.chains || []).includes(REQUIRED_CHAIN));
  if (bad.length === 0) { hits = 0; return; }
  hits++;
  const sample = bad[0];
  const reason = `${bad.length} claude conn(s) not via ${REQUIRED_CHAIN}: host=${sample.metadata?.host} chain="${chainOf(sample)}" rule=${sample.rule || '-'}`;
  log(`hit ${hits}/${NEED_HITS}: ${reason}`);
  if (hits >= NEED_HITS) { act(reason); hits = 0; }
}

function connect() {
  log('connecting to mihomo WS');
  const ws = new WebSocket(CTRL);
  ws.onopen = () => log('WS connected');
  ws.onmessage = (ev) => { try { handleSnapshot(typeof ev.data === 'string' ? ev.data : ''); } catch {} };
  ws.onerror = () => { try { ws.close(); } catch {} };
  ws.onclose = () => { log('WS closed, retry in 2s'); setTimeout(connect, 2000); };
}

log(`ws-watch started (dry=${DRY}, need=${NEED_HITS})`);
connect();
setInterval(() => {}, 1 << 30);
