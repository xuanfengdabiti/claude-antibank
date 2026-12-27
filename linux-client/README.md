# Claude Environment Client — Linux 命令行版（cec）

> 位置：本仓库 `linux-client/`（Windows 版在 `../windows-client`，两者共用同一套授权服务器与公钥）
> 定位：Linux 上的一键防封环境配置工具，纯命令行（无 GUI）。核心逻辑与 Windows 版一致：**跟随 Clash `Claude` 分组的出口国家（GB/US）自动生成并应用一致的地区身份**，带预检、计划、快照、校验与回滚。

## 目录结构

```
linux-client/
├─ cec-linux                  启动脚本（可软链为 /usr/local/bin/cec）
├─ main.py                    CLI 入口（argparse 子命令）
├─ client_config.json         默认配置（licenseServer / group / proxyPort ...）
├─ license_public_key.pem     生产许可证公钥（与服务器一致）
├─ cec_linux/
│  ├─ config.py               配置加载（内置 + ~/.config/claude-env-client 覆盖 + 环境变量）
│  ├─ regions.py              地区模板（GB: Europe/London + en-GB；US: 必须指定 IANA 时区）
│  ├─ clash.py                控制器发现（Clash Verge/mihomo/guardian.config；支持 Unix socket）+ 预检（mode/分组/trace/链路）
│  ├─ clash_align.py          一键对齐 Clash 订阅/merge/基础配置/运行时（规则置顶、DNS 分流、TUN strict-route、IPv6、自动更新）
│  ├─ nm_ipv6.py              NetworkManager 所有有线/无线连接 ipv6.method=disabled（带备份/回滚）
│  ├─ system_identity.py      时区（timedatectl/文件兜底）、locale（/etc/locale.conf + environment.d）
│  ├─ ipv6.py                 /etc/sysctl.d/99-claude-ipv6.conf + sysctl（可选）
│  ├─ fonts.py                字体克隆（fontTools）+ fc-cache + 可选 fontconfig rejectfont/alias
│  ├─ chrome.py               Chrome/Chromium/Edge 策略 JSON（/etc/.../policies/managed）
│  ├─ firefox.py              Firefox profile user.js（标记区块合并，可回滚）
│  ├─ licensing.py            Ed25519 验签 + 激活/复查/解绑（同 Windows 协议）
│  ├─ engine.py               事务引擎：计划 → 备份 → 应用 → 校验 → 提交/失败自动回滚
│  └─ util.py                 原子写、命令执行、用户/root 判定
├─ scripts/
│  ├─ install.sh / uninstall.sh   安装到 /opt/claude-env-client（或 --user）
│  ├─ setup.sh                 Linux 一键配置（安装 → self-test → preflight → apply --full）
│  ├─ check.sh                    一键只读体检（PASS/WARN/FAIL）
│  └─ guard/                      守护（事件驱动 cec_linux/watcher.py + 旧轮询 guard.sh / block.sh / watchdog.sh / systemd 单元）
└─ tests/test_linux_cli.py    78 个单元测试（unittest）
```

## 依赖

- Python **3.9+**（仅标准库即可跑预检/计划/系统身份/浏览器策略/IPv6）
- 可选：`fonttools`（字体克隆，缺了会跳过字体项并提示）、`cryptography`（授权验签，缺了 activate/license-status 报错）
- 系统工具：`curl`（trace/IPv6 实测）、`timedatectl`/`localectl`（没有时脚本用文件兜底）、`fc-cache`（有则刷新字体缓存）、`nft`（仅守护封锁用）

```bash
sudo apt install python3 python3-fonttools python3-cryptography curl fonts-noto-cjk
# 或者: pip3 install fonttools cryptography --break-system-packages
```

## 安装

```bash
cd linux-client
# 若从 Windows 拷到 Linux 后脚本没有执行位，先执行：
chmod +x cec-linux scripts/*.sh scripts/guard/*.sh
bash scripts/install.sh --user          # 装到 ~/.local/share/claude-env-client + ~/.local/bin/cec（不需要 root）
sudo bash scripts/install.sh            # 装到 /opt/claude-env-client + /usr/local/bin/cec
# 或者不安装，直接使用：
./cec-linux --help                      # 等价于 python3 main.py --help
```

## 命令

| 命令 | 说明 |
|---|---|
| `cec preflight` | 只读预检：Clash 控制器 / `mode=rule` / `Claude` 分组当前节点 / 经代理访问 `claude.ai/cdn-cgi/trace` 的出口国家 / `/connections` 链路校验 / 浏览器策略目录 |
| `cec plan [选项]` | 预检 + 生成变更预览（不写系统） |
| `cec align` | 一键对齐 Clash 配置（规则/DNS/TUN/IPv6/进程识别/关闭自动更新；带备份，失败可回滚） |
| `cec apply [选项]` | 预检 + 计划 + 应用（需要 root；非 root 会自动 `sudo` 重跑自身）；默认先对齐 Clash |
| `cec rollback [--transaction ID \| --list]` | 按快照回滚（默认最近一次事务；需要 root） |
| `cec status` | 当前环境状态：时区 / 语言 / IPv6 / 字体 / 浏览器策略 / 配置 |
| `cec diagnose [--no-network]` | **完整环境诊断**（推荐出错先跑）：系统/依赖/工具/配置/所有 Clash 控制器候选逐个探测/出口与链路/时区语言/IPv6/字体/浏览器策略/授权/授权服务器健康检查/最近日志；保存 `diagnose-<时间>.txt` + `.json` 到状态目录 `logs/` 并打印路径 |
| `cec logs [-n 60]` | 显示日志文件路径与末尾 N 行（默认 60） |
| `cec watch [--dry] [--once]` | **事件驱动实时守护**（内核进程事件 + 路由事件 + Clash WebSocket）；`--once` 只读体检（被守护进程 / 健康 / WebSocket），`--dry` 只记录不动作；需要 root（`sudo cec watch`） |
| `cec activate <授权码>` | 用授权码激活本机（生产服务器 `https://new.chenbo.cc:18443`） |
| `cec license-status [--offline]` | 查看/联网复查授权状态 |
| `cec deactivate` | 解除本机授权绑定 |
| `cec self-test` | 依赖/配置/公钥/状态目录自检 |
| `cec --version` | 版本 |

所有子命令都支持 `--json`（机器可读输出）和 `-v/--verbose`（调试日志同时打到终端和日志文件）；出错时退出码非 0（预检不通过=2，其他=1），并提示日志文件路径。

### 日志与排错（出问题怎么给我看）

- 每次运行都会把详细日志追加到 `~/.local/state/claude-env-client/logs/cec.log`（单文件超 2MB 自动轮转为 `cec.log.1`；时间戳 + 级别 + 模块；包含命令、平台/用户/路径、每一步 Clash 候选尝试与探测结果、计划项、应用/校验/回滚步骤、异常堆栈；**不会记录授权码、Clash secret、refresh token 等敏感值**）。
- 加 `-v` / `--verbose` 可以把同样的调试日志实时打到终端：`cec plan -v`。
- 出错时终端会打印 `详细日志已写入：<路径>`；也可以随时 `cec logs` 看最近日志。
- **推荐流程**：遇到任何问题先跑 `cec diagnose`，它会生成 `~/.local/state/claude-env-client/logs/diagnose-<时间>.txt`（人类可读）和 `.json`（完整数据），把 `.txt` 发出来即可定位。诊断内容覆盖：
  - 系统/发行版/内核/Python/是否 root/sudo 用户、全部路径、环境变量覆盖（secret 打码）
  - 依赖与系统工具是否可用（fontTools、cryptography、curl、timedatectl、localectl、fc-cache、nft、systemctl…）
  - Clash：**所有候选控制器逐个尝试的结果**（不可达/401/超时原因）、mode、TUN、分组当前节点、trace 出口国家与 IP、连接链路校验
  - 时区/语言/IPv6/字体源与克隆/fontconfig/浏览器策略目录与策略文件内容/Firefox user.js 区块
  - 授权状态、授权服务器 `/v1/health` 连通性、经代理 trace
  - 最近 40 行日志

### `plan` / `apply` 选项

| 选项 | 默认 | 说明 |
|---|---|---|
| `--country AUTO\|GB\|US` | `AUTO` | 目标地区；`AUTO` 跟随 Clash 出口（选择与实际出口不一致会报错） |
| `--timezone <IANA>` | 空 | **US 出口必填**：`America/New_York`、`America/Chicago`、`America/Denver`、`America/Phoenix`、`America/Los_Angeles`、`America/Anchorage`、`Pacific/Honolulu` |
| `--no-system` | 关 | 不修改时区与系统语言 |
| `--no-fonts` | 关 | 不生成字体克隆 |
| `--hide-fonts` | 关 | 额外写 fontconfig `rejectfont` + `alias`（隐藏中文原名，别名指向 `CEC *` 克隆体；有风险，先测中文显示再开） |
| `--no-clash` | 关 | 跳过 Clash 配置对齐（默认 apply 会先对齐） |
| `--no-chrome` | 关 | 不写 Chrome/Chromium/Edge 策略 |
| `--no-firefox` | 关 | 不写 Firefox `user.js` |
| `--ipv6` | 关 | 同时系统层禁用 IPv6 |
| `--proxy-env` | 关 | 写入 `~/.config/environment.d/95-claude-env-proxy.conf`（`HTTP_PROXY/HTTPS_PROXY/ALL_PROXY=http://127.0.0.1:<proxyPort>`，`NO_PROXY=127.0.0.1,localhost,::1`），让 **Claude Code / 第三方客户端（如 Agentero）** 在不用 TUN 时也走 Clash 混合端口 |
| `--full` | 关 | Linux 一键完整配置：等价于同时打开 `--ipv6 --hide-fonts --proxy-env` |
| `--skip-license` | 关 | 仅本次跳过授权检查（`requireLicense=true` 时有用） |
| `--no-sudo` | 关 | 非 root 时直接报错，不自动 sudo |

### 典型流程

```bash
cec preflight                 # 1) 确认出口是 GB/US 且链路经过 Claude 分组
cec plan                      # 2) 看会改什么（不落盘）
sudo cec apply                # 3) 应用（自动备份+校验，失败自动回滚）
cec status                    # 4) 看当前状态
bash scripts/check.sh --country GB   # 5) 一键体检（PASS/WARN/FAIL）
sudo cec rollback             # 需要时回滚最近一次
```

## apply 具体改什么（与回滚）

| operation | 写入位置 / 命令 | 回滚 |
|---|---|---|
| `system` | 时区：`timedatectl set-timezone <tz>`（无 systemd 时写 `/etc/timezone` + `/etc/localtime` 软链）；语言：`/etc/locale.conf` 的 `LANG=xx_XX.UTF-8` + `~/.config/environment.d/90-claude-env-client.conf` | 恢复原时区（或删除新建文件/软链）、原 locale.conf 与 env.d |
| `clash`（默认开） | 对齐当前 Clash Verge 订阅 profile、merge、基础 `config.yaml`、`clash-verge.yaml`、服务运行时 `config.yaml` 与 `profiles.yaml`：Claude 规则置顶（去重、删 Windows 专属规则）、DNS 分流 + ipv6:false、TUN strict-route:true + ipv6:false、find-process-mode:strict、关闭自动更新；本机规则保留在 Claude 规则之后 | 使用事务备份文件恢复（`cec rollback`），对齐前的副本在状态目录 `backups/clash-align-*` |
| `ipv6`（可选） | 写 `/etc/sysctl.d/99-claude-ipv6.conf`（all/default/lo=1）并 `sysctl --system`；同时把 NetworkManager 所有有线/无线连接 `ipv6.method` 设为 `disabled` | 恢复原 conf 文件或删除，恢复原 `/proc/sys/...` 值；NetworkManager 按 UUID 恢复原 `ipv6.method` |
| `proxyenv`（可选，`--proxy-env`） | `~/.config/environment.d/95-claude-env-proxy.conf`：`HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY=http://127.0.0.1:<proxyPort>`、`NO_PROXY=127.0.0.1,localhost,::1` | 恢复原文件或删除 |
| `fonts` | 扫描 `/usr/share/fonts` 与 `~/.local/share/fonts` 的 CJK 字体（含 Noto CJK / Source Han / WenQuanYi / Droid / Microsoft YaHei / SimSun / AR PL / WPS 等），用 fontTools 改 name 表为 `CEC Sans` / `CEC Serif` / `CEC Hei`，克隆到 `~/.local/share/fonts/ClaudeEnvClient-user/cec_*`，`fc-cache -f` | 删除本次新建的克隆文件（只允许删该目录内），重新 `fc-cache -f` |
| `fontconfig`（`--hide-fonts`） | `~/.config/fontconfig/conf.d/60-claude-env-client.conf`：`rejectfont` 原字体路径 + `alias` 原家族名 → 克隆家族名 | 恢复原文件或删除 |
| `chrome` | 对已安装的 Chrome/Chromium/Edge（存在 `/etc/opt/chrome`、`/etc/chromium`、`/etc/opt/edge`）写 `/etc/.../policies/managed/claude-env-client.json`：`AcceptLanguages`、`DnsOverHttpsMode=off`、`BuiltInDnsClientEnabled=false`、`WebRtcIPHandling=disable_non_proxied_udp`、`QuicAllowed=false`、`DefaultGeolocationSetting=2`；`chromeExtensionId` 有效时追加 `ExtensionInstallForcelist` | 恢复原文件或删除 |
| `firefox` | 对 `~/.mozilla/firefox/*` 的每个 profile 写 `user.js` 的 `// >>> claude-env-client` 区块（`intl.locale.requested`、`general.useragent.locale`、`network.trr.mode=5`、`network.dns.native_https_rr.enabled=false`、`network.http.http3.enable=false`、`media.peerconnection.enabled=false`），保留原有内容 | 恢复原 `user.js` 或删除 |

> 没检测到的项（例如没装 Chrome、没有中文字体、没有 Firefox）不会失败，会写入 `warnings` 并跳过。
> 应用前会重新预检：出口国家、分组或链路校验任一变化即中止且不做任何修改。
> 事务快照在 `~/.local/state/claude-env-client/transactions/<id>/`（`plan.json` / `state.json`），`~/.local/state/claude-env-client/latest.json` 指向最近一次。

## 配置（`client_config.json`）

内置配置在安装目录的 `client_config.json`，用户级覆盖在 `~/.config/claude-env-client/client_config.json`（只接受 6 个键：`clashController`、`clashSecret`、`proxyPort`、`group`、`chromeExtensionId`、`chromeExtensionUpdateUrl`；`licenseServer` 不可被用户覆盖，只能内置或环境变量）。

| 键 | 默认 | 说明 |
|---|---|---|
| `licenseServer` | `https://new.chenbo.cc:18443` | 授权服务器（非 HTTPS 只允许 127.0.0.1/localhost） |
| `licensePublicKeyFile` | `license_public_key.pem` | 验签公钥（安装目录或状态目录） |
| `clashController` / `clashSecret` | `auto` | 自动探测：`guardian.config.json`、`~/.local/share/io.github.clash-verge-rev.clash-verge-rev/{verge.yaml,clash-verge.yaml,config.yaml}`、`~/.config/{clash,mihomo}/config.yaml`、`/etc/mihomo/config.yaml`、`127.0.0.1:9097/9090` |
| `proxyPort` | `7897` | Clash 混合端口（用于 trace 出口检测） |
| `group` | `Claude` | Clash 分组名 |
| `chromeExtensionId` | `REPLACE_WITH_EXTENSION_ID` | 32 位 a–p 的扩展 ID；有效时写 `ExtensionInstallForcelist` |
| `chromeExtensionUpdateUrl` | Web Store | 扩展更新地址 |
| `offlineGraceHours` | `168` | 断网宽限小时 |
| `requireLicense` | `false` | **Linux 版默认不强制授权**（方便实验）；产品分发可设为 `true`（或环境变量 `CLAUDE_ENV_REQUIRE_LICENSE=1`） |

环境变量：`CLAUDE_ENV_LICENSE_SERVER`、`CLAUDE_ENV_CLASH_CONTROLLER`、`CLAUDE_ENV_CLASH_SECRET`、`CLAUDE_ENV_PROXY_PORT`、`CLAUDE_ENV_CLASH_GROUP`、`CLAUDE_ENV_EXTENSION_ID`、`CLAUDE_ENV_REQUIRE_LICENSE`、`CLAUDE_ENV_SKIP_LICENSE`、`CLAUDE_ENV_HOME`（状态目录，默认 `~/.local/state/claude-env-client`）、`CLAUDE_ENV_CONFIG_HOME`（默认 `~/.config/claude-env-client`）、`CLAUDE_ENV_SYSROOT`（测试用假根目录）。

## 授权

与 Windows 版同一套接口与签名：`POST /v1/activate`、`/v1/refresh`、`/v1/deactivate`、`GET /v1/health`，许可证 Ed25519 签名、绑定 `installationId`、24h 复查、168h 离线宽限。Linux 没有 DPAPI，许可证记录存为状态目录下 `license.bin`（0600，仅含签名许可证与 refresh token，不含授权码）。

```bash
cec activate CEC-XXXXX-XXXXX-XXXXX-XXXXX
cec license-status
cec deactivate
```

> 已实测：`cec activate` → 已激活（customer chenbo）→ `license-status` → `deactivate` 解绑成功。

## 实时守护（`cec watch` / `scripts/guard/`，可选）

**事件驱动，不轮询**：内核/套接字事件到达即判定、即封锁（毫秒级），覆盖 **Claude 桌面端、Claude Code CLI、第三方客户端（如 [Agentero](https://github.com/poco-ai/Agentero)）**；网络断开/代理异常时 **fail-closed（断网即不可用）**。对应指导文档 §4 的「事件通道 + 兜底」双路设计，Linux 用纯 Python 标准库实现（`cec_linux/watcher.py`，无需 Node）。

### 实时事件通道（检测主路径）

| 事件源 | 实现 | 触发动作 | 延迟 |
|---|---|---|---|
| 进程启动/exec/改名 | netlink proc connector（`CN_IDX_PROC`，内核直接推送 `FORK/EXEC/COMM/EXIT`） | 被守护进程（或其进程树成员）一启动就做完整健康校验；不健康**立即**杀进程 + `nft` 封锁 | 毫秒级 |
| 断网/链路变化 | rtnetlink（`RTMGRP_LINK \| ROUTE \| ADDR`）：非 `lo` 网卡丢 `IFF_RUNNING`、默认路由被删、TUN 消失 | 立即校验；异常立即封锁；链路恢复后校验通过自动解封 | 毫秒级 |
| Claude 连接链走错 | mihomo WebSocket `/connections`（长连接推送快照） | **仅 Anthropic 主机**（`claude.ai`/`anthropic.com`/`claude.com`/`claudeusercontent.com`）的连接 `chains` 不含 `group`（如 `Claude`）→ 立即封锁；非 Anthropic 目标（如 Agentero 访问 github.com 走 PROXY）不构成违规；空 `chains`（Clash 重载瞬态）忽略；被守护进程有连接活动 → 触发 trace 校验 | 毫秒–1s |
| 节点/出口拨号失败 | mihomo WebSocket `/logs?level=warning` | 含 `dial` + 错误词，且涉及 `group` / `claude.ai` / `anthropic` / 被守护进程名 → 窗口（`dialFailWindowSec`，默认 10s）内累计 `dialFailThreshold`（默认 2）次 → 封锁 | 秒级 |
| 控制器失联 | WebSocket 断开/关闭 | 断开超过 `wsDeadSec`（默认 3s）且被守护进程在运行（或处于封锁态）→ 封锁；自动重连（`wsReconnectSec`） | 3s |

**兜底对账**：`reconcileSec`（默认 10s）做一次全量对账，只在 proc connector 不可用或事件丢失时兜底；proc connector 打不开时自动缩短为 2s 并在日志说明。它不是检测主路径。

### 覆盖哪些程序

| 目标 | 匹配方式（`guardian.config.json`） | 说明 |
|---|---|---|
| Claude 桌面端 / 原生二进制 Claude Code | `claudeProcs`（默认 `claude`） | 进程名精确匹配 |
| npm 版 Claude Code | `claudeCmdPatterns`（默认 `@anthropic-ai/claude-code,claude-code/cli.js`） | 命令行片段，仅对 `node/nodejs/claude/claude-code/bun` 进程生效（npm 版是 `node .../claude-code/cli.js`，进程名是 `node`） |
| 第三方客户端（Agentero 等） | `clientProcs`（默认 `agentero,Agentero`） | 根进程 **及其整棵进程树**：Tauri 的 WebKit 子进程、通过 ACP spawn 的 `claude`/`codex`/`opencode` 子进程都会在启动事件里被识别、被一起杀掉 |
| 其它 AI CLI（可选） | 自行加到 `claudeProcs` / `clientProcs` / `claudeCmdPatterns` | `cec diagnose` 的「进程 / 守护匹配」与 `cec watch --once` 会列出会被匹配到的进程（`via` 标明规则），按实测补配置 |

- 杀进程按匹配到的 PID（含进程树）`kill -9`，不会误杀其他 node 进程；日志记录 `KILLED guarded pids: ...`。
- 第三方客户端（Agentero）通过 ACP（stdio）拉起 Claude Code/Codex/OpenCode，**出网主力是被 spawn 的 agent 子进程**；进程树匹配 + Claude Code 规则双保险。
- 第三方客户端**非 Anthropic 流量**（如 github.com 走 PROXY/DIRECT）不要求走 `Claude` 组，不会被误封。
- 客户端层：`cec apply --proxy-env` 会写用户级 `HTTP(S)_PROXY`（不用 TUN 时让 CLI/第三方客户端也走 Clash）；用 TUN 时由 Clash 接管。

### 健康校验（控制器/端口/TUN 异常即 fail-closed；trace 超时按指南 §4.2 只记录）

| 检查 | 异常判定 |
|---|---|
| 控制器 | 不可达 / 超时 / HTTP 错误 |
| 模式 | `mode != rule`（先自动 PATCH 回 `rule`，0.4s 后复检仍不对 → 计数，达 `failThreshold` 封锁） |
| 代理端口 | `127.0.0.1:<proxyPort>` 关闭 |
| TUN | 未启用（`requireTun=true` 时） |
| 出口 trace | 经代理访问 `claude.ai/cdn-cgi/trace`：`loc != expectCountry` → **立即**封锁；失败/超时/无 `loc` 默认按 `failThreshold` 连续计数后封锁（`strictNetwork=true`，fail-closed）；显式设 `strictNetwork=false` 才退回只记录（指南 §4.2） |

- 封锁动作（**目的地址级，不是整机断网**）：先 `SIGTERM`→`SIGKILL` 所有被守护 PID（含进程树），再解析 Anthropic 域名（`getent` + 直连公共 DNS 兜底，总时限 `resolveTimeoutSec` 默认 2s，覆盖 Clash fake-IP 198.18.0.0/15）得到目的地址，在 `table inet claude_guard` 中仅对**这些目的地址（解析结果 + 静态 CIDR `160.79.104.0/21`、`2607:6bc0::/32`）**出站 `drop`；`lo` 与 `exitEndpointIp:exitEndpointPort` 始终放行，root 默认**不放行**（`allowRoot=false`，防止 sudo 绕过；需要时显式打开）。`blockMode: "full"` 可切到「非 root 全部出站 drop」的整机封锁（root/mihomo 仍放行以便恢复校验）。即使解析失败，静态 CIDR 仍会生效。写 `logs/claude-guard.state=blocked`。
- 解封：健康校验连续通过 `okThreshold`（默认 2）次后删除 nft 表、`state=open`。封锁态下每 `blockedRecheckSec`（默认 3s）复检一次，恢复即通。
- **fail-closed 语义**：
  - 只要有被守护进程在跑（或已处于 blocked），就必须通过健康校验，否则封锁：没有「武装前宽限期」。Clash 未就绪 / 控制器失联 / 链路断开 / WebSocket 断开超时 / 拨号失败都按此处理。
  - 退出不清表：`SIGTERM/SIGINT`、`systemctl stop`、异常崩溃时**保留**已有封锁与 `state=blocked`；下次启动若仍是 `blocked` 会立即重新下发 nft 规则。要解除封锁：等健康复检连续通过 `okThreshold` 次自动解封，或显式运行 `unblock-network.sh`。
  - 无被守护进程运行且未封锁时不做任何校验、也不会封锁（空闲机器不会被锁；空闲零开销）。
  - root（mihomo/系统）与 `lo`、exit 端点始终放行，封锁后 mihomo 仍能拨出口，恢复校验可通过。
- 调试：`sudo cec watch --dry`（只记录不杀不封）、`cec watch --once`（只读体检：被守护进程 / 健康 / WebSocket 连通性；trace 超时且 `strictNetwork=false` 时按通过处理）。
- **一键恢复网络**：`bash scripts/guard/unblock-network.sh` 先停/禁用守护与 watchdog、删除 `claude_guard` 表、置 `state=open`；**默认不改系统网络文件**，需要按快照恢复网络配置时加 `--restore`（`--full` 一并恢复 DNS/sysctl）。见下「网络备份与恢复」。
- **安全启停（带备份/回滚）**：`bash scripts/guard/guard-control.sh start|stop|status`。`start` 先跑只读体检，Clash/网络未就绪就拒绝启动；启动前备份网络，启动失败自动回滚到未启用状态；`stop` 前也备份并清掉 `claude_guard` 表。

### 安装与文件

```bash
cp scripts/guard/guardian.config.example.json /opt/claude-env-client/guardian.config.json
# 填好 secret、exitEndpointIp/exitEndpointPort（节点实际 IP:端口）
sudo bash scripts/guard/install-guard.sh      # 安装 claude-guard.service（ExecStart: cec-linux watch）+ watchdog timer
cec watch --once                               # 只读体检
sudo cec watch --dry                           # 前台试跑，只记录
```

- `cec_linux/watcher.py`：事件驱动守护（proc connector / rtnetlink / mihomo WebSocket / nft 封锁 / 状态机）。
- `guard.sh` + `block.sh`：旧轮询兜底实现（`pollSec` 轮询），仅在不想用事件守护时手动运行；`block.sh` 也可被外部事件脚本调用。
- `watchdog.sh`：心跳（`logs/claude-guard.heartbeat`，守护每 2s 刷新）超过 `watchdogGuardSec`（45s）→ `systemctl restart claude-guard`。
- `systemd/`：`claude-guard.service`（事件守护）、`claude-guard-watchdog.service/.timer`（模板 `@INSTALL_DIR@` 由安装脚本替换）。
- `guardian.config.example.json`：`controller/secret/group/proxyPort/expectCountry/claudeProcs/claudeCmdPatterns/clientProcs/strictNetwork/requireTun/allowRoot/blockMode/blockCidrs/resolveTimeoutSec/failThreshold/okThreshold/traceTimeoutSec/traceMinIntervalSec/dialFailWindowSec/dialFailThreshold/wsDeadSec/wsReconnectSec/blockedRecheckSec/reconcileSec/exitEndpointIp/exitEndpointPort`（`pollSec` 仅旧轮询脚本使用；`strictNetwork` 默认 `true`、`requireTun` 默认 `false`、`allowRoot` 默认 `false`、`blockMode` 默认 `dest`）。

> 封锁是**目的地址级**的（见上）；`exitEndpointIp/exitEndpointPort` 留空时仍放行 root 与 `lo`，不会断掉整机。proc connector 需要 root（`CAP_NET_ADMIN`）与内核 `CONFIG_PROC_EVENTS`（Ubuntu/Debian 通用内核默认开启）；不可用时自动退回对账扫描并在日志说明。

### 网络备份与恢复（每次变更都可回滚）

所有会动系统网络的改动都先留快照再动手，恢复本身也先存一份「恢复前快照」：

```bash
# 备份当前正常网络（一次一份，latest 指向最近）
bash scripts/guard/backup-network.sh
# 一键恢复（先停守护/删 claude_guard，再按快照恢复；--full 一并恢复 DNS/NetworkManager/sysctl）
bash scripts/guard/unblock-network.sh            # 只解封：停守护 + 删 nft 表 + state=open（不动系统文件）
bash scripts/guard/unblock-network.sh --restore  # 解封 + 按快照恢复 netplan/NetworkManager/hosts
bash scripts/guard/unblock-network.sh --full     # 解封 + 恢复 DNS/sysctl/resolv.conf
```

- 快照位置：`~/.local/share/claude-net-backup/<时间戳>/`（`latest` 软链），含 nft/iptables、ip addr/route/rule、netplan、NetworkManager、resolved、hosts、IPv6 sysctl、代理环境文件。
- 恢复前自动生成 `pre-restore-<时间戳>/` 快照，任何时候都能用 `--restore-snapshot <目录>` 回到那一步。
- 卸载守护：`bash scripts/guard/uninstall-guard.sh`（先删表、放行网络）；需要桌面图标可自行创建启动器执行 `bash scripts/guard/unblock-network.sh`。

## 测试

```bash
python3 -m unittest discover -s tests -v   # 78 tests：regions/config/system/clash_align/ipv6/chrome/firefox/fonts/licensing/engine/guard watcher
```

## Linux 与 Windows 版的差异（有意为之）

1. **无系统定位服务**：Linux 没有可关的系统定位；定位只靠浏览器策略 `DefaultGeolocationSetting=2` 拒绝。
2. **许可证存储**：Windows 用 DPAPI；Linux 用 0600 文件（无 DPAPI）。
3. **字体源**：Windows 用微软雅黑/宋体等；Linux 扫 Noto CJK / Source Han / WenQuanYi / DroidSansFallback，克隆家族名统一 `CEC Sans` / `CEC Serif` / `CEC Hei`。
4. **浏览器策略位置**：Windows 注册表 → Linux `/etc/opt/chrome/policies/managed/*.json` 等；`ApplicationLocaleValue` 在 Linux 不写（UI 语言由 `LANG` 决定）。
5. **关标签页**：Linux X11/Wayland 不可靠，跳过（杀进程已足够）。
6. **默认不强制授权**（`requireLicense=false`），方便实验；需要时改配置即可。
7. **权限**：`apply`/`rollback` 需要 root，脚本自动 `sudo -E` 重跑并把状态目录/用户目录传回给 root 进程（避免写进 `/root`）。

## 故障排查

| 现象 | 处理 |
|---|---|
| `preflight` 连不上控制器 | 确认 Clash Verge/mihomo 在跑、外部控制器开启；在 `~/.config/claude-env-client/client_config.json` 写 `clashController`/`clashSecret`，或放一份 `guardian.config.json` |
| `mode` 不是 `rule` | 在 Clash 切回 rule（守护会 2s 改回，维护前先停守护） |
| 出口国家不对/未返回 loc | 检查 `Claude` 分组节点与代理端口；`curl -x http://127.0.0.1:7897 https://claude.ai/cdn-cgi/trace` |
| 字体项被跳过 | 装中文字体：`sudo apt install fonts-noto-cjk`；装 fontTools：`sudo apt install python3-fonttools` |
| 中文变方块 | 不要删系统字体；`--hide-fonts` 有风险，先 `fc-list : family` 确认克隆体已注册再开 |
| 浏览器策略不生效 | 确认 Chrome/Chromium 装在 `/etc/opt/chrome`、`/etc/chromium` 等 deb 路径；flatpak/snap 无系统策略目录；重启浏览器后看 `chrome://policy` |
| 改完语言/时区没变 | 重新登录桌面会话（或重启）；`environment.d` 只对 systemd 用户会话生效 |
| `apply` 报“需要 root” | 用 `sudo cec apply`，或不要加 `--no-sudo` 让它自动 sudo |
| 想彻底恢复 | `sudo cec rollback`（最近一次）；多次应用按 `cec rollback --list` 逐个回滚；字体/策略也可手动删对应文件 |
