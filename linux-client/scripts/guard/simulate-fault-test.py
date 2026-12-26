#!/usr/bin/env python3
"""独立故障模拟：不碰真实 nft、不杀真实进程、不改真实网络。"""
import sys, tempfile, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from cec_linux import watcher

class FakeChecker:
    def __init__(self): self.result = watcher.CheckResult(True, loc="GB")
    def check(self): return self.result

now = {"t": 100.0}
cfg = watcher.GuardConfig(fail_threshold=2, ok_threshold=2, trace_min_interval_sec=1.0)
root = Path(tempfile.mkdtemp(prefix="guard-sim-"))
actions = watcher.GuardActions(cfg, root)
applied, deleted, killed = [], [], []
actions._nft_apply = lambda text: (applied.append(text), True)[1]
actions._nft_delete = lambda: deleted.append(1)
actions.kill_guarded = lambda: (killed.append(1), [123])[1]
scan = lambda: {123: ("claudeProcs", watcher.ProcInfo(123, 1, "claude", "claude"))}
checker = FakeChecker()
obj = watcher.Watcher(cfg, root, checker=checker, actions=actions, clock=lambda: now["t"], scan=scan)

print("1) 初始健康:", obj.evaluate("startup"), "state=", actions.state(), "armed=", obj.armed)
checker.result = watcher.CheckResult(False, "trace failed (proxy/exit unreachable)", hard=False)
print("2) 模拟一次短暂 trace 超时:", obj.evaluate("connection activity"), "state=", actions.state(), "kill=", len(killed))
now["t"] += 1.0
print("3) 模拟持续故障(连续2次):", obj.evaluate("connection activity"), "state=", actions.state(), "kill=", len(killed), "nft_apply=", len(applied))
if applied: print("   nft 规则:\n" + "\n".join("   "+l for l in applied[-1].splitlines()))
checker.result = watcher.CheckResult(True, loc="GB")
print("4a) 模拟恢复(第1次):", obj.evaluate("recovery check"), "state=", actions.state())
print("4b) 模拟恢复(第2次):", obj.evaluate("recovery check"), "state=", actions.state(), "nft_delete=", len(deleted))
actions.block("sim block again")
print("5a) 再次封锁后 state=", actions.state())
actions.cleanup_on_exit()
print("5b) 模拟守护退出: state=", actions.state(), "nft_delete=", len(deleted))
print("6) 连接检查: agentero->github.com =", watcher.check_connections({"connections":[{"metadata":{"process":"agentero","host":"github.com"},"chains":["PROXY"]}]}, cfg)[0],
      "| claude->claude.ai DIRECT =", watcher.check_connections({"connections":[{"metadata":{"process":"claude","host":"claude.ai"},"chains":["DIRECT"]}]}, cfg)[0])
print("SIMULATION OK")
