import { readFileSync } from 'node:fs';

// 读取 guardian.config.json（若存在），让 ws-watch 也能跟着换机器
const CFG_PATH = new URL('./../guardian.config.json', import.meta.url);
let cfg = {};
try { cfg = JSON.parse(readFileSync(CFG_PATH, 'utf8').replace(/^\uFEFF/, '')); } catch {}

export const CONFIG = {
  ctrl: process.env.CLAUDE_GUARD_CTRL || `ws://${cfg.controller || '127.0.0.1:9097'}/connections?token=${cfg.secret || ''}`,
  log: cfg.wsLog || new URL('./../logs/ws-watch.log', import.meta.url).pathname.replace(/^\//, ''),
  hb: cfg.wsHeartbeat || new URL('./../logs/ws-watch.heartbeat', import.meta.url).pathname.replace(/^\//, ''),
  claudeExe: cfg.claudeExe || `${process.env.LOCALAPPDATA || 'C:\\Users\\Public'}\\AnthropicClaude\\claude.exe`,
  group: cfg.group || 'AI-UK',
  proxyPort: cfg.proxyPort || 7897
};
