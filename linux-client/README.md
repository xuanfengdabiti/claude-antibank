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
│  ├─ clash.py                控制器发现（Clash Verge/mihomo/guardian.config）+ 预检（mode/分组/trace/链路）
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
│  ├─ check.sh                    一键只读体检（PASS/WARN/FAIL）
│  └─ guard/                      守护脚本（guard.sh / block.sh / watchdog.sh / systemd 单元）
└─ tests/test_linux_cli.py    17 个单元测试（unittest）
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
| `cec apply [选项]` | 预检 + 计划 + 应用（需要 root；非 root 会自动 `sudo` 重跑自身） |
| `cec rollback [--transaction ID \| --list]` | 按快照回滚（默认最近一次事务；需要 root） |
| `cec status` | 当前环境状态：时区 / 语言 / IPv6 / 字体 / 浏览器策略 / 配置 |
| `cec diagnose [--no-network]` | **完整环境诊断**（推荐出错先跑）：系统/依赖/工具/配置/所有 Clash 控制器候选逐个探测/出口与链路/时区语言/IPv6/字体/浏览器策略/授权/授权服务器健康检查/最近日志；保存 `diagnose-<时间>.txt` + `.json` 到状态目录 `logs/` 并打印路径 |
| `cec logs [-n 60]` | 显示日志文件路径与末尾 N 行（默认 60） |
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
| `--no-chrome` | 关 | 不写 Chrome/Chromium/Edge 策略 |
| `--no-firefox` | 关 | 不写 Firefox `user.js` |
| `--ipv6` | 关 | 同时系统层禁用 IPv6 |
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
| `ipv6`（可选） | 写 `/etc/sysctl.d/99-claude-ipv6.conf`（all/default/lo=1）并 `sysctl --system` | 恢复原 conf 文件或删除，恢复原 `/proc/sys/...` 值 |
| `fonts` | 扫描 `/usr/share/fonts` 的 Noto CJK / Source Han / WenQuanYi / DroidSansFallback，用 fontTools 改 name 表为 `CEC Sans` / `CEC Serif` / `CEC Hei`，克隆到 `~/.local/share/fonts/ClaudeEnvClient/cec_*`，`fc-cache -f` | 删除本次新建的克隆文件（只允许删该目录内），重新 `fc-cache -f` |
| `fontconfig`（`--hide-fonts`） | `~/.config/fontconfig/conf.d/60-claude-env-client.conf`：`rejectfont` 原字体路径 + `alias` 原家族名 → 克隆家族名 | 恢复原文件或删除 |
| `chrome` | 对已安装的 Chrome/Chromium/Edge（存在 `/etc/opt/chrome`、`/etc/chromium`、`/etc/opt/edge`）写 `/etc/.../policies/managed/claude-env-client.json`：`AcceptLanguages`、`DnsOverHttpsMode=off`、`BuiltInDnsClientEnabled=false`、`WebRtcIPHandlingPolicy=disable_non_proxied_udp`、`DefaultGeolocationSetting=2`；`chromeExtensionId` 有效时追加 `ExtensionInstallForcelist` | 恢复原文件或删除 |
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

## 守护脚本（`scripts/guard/`，可选）

对应指导文档附录 A 的 Linux 实现，与 CLI 独立，按需安装：

- `guard.sh`：轮询守护（2s 廉价检查；无 Claude 且未封禁时跳过；控制器不可达/mode≠rule/端口/TUN/trace 国别异常 → 先杀 Claude 进程再 `nft` 封锁 → `logs/claude-guard.state=blocked`；连续 `okThreshold` 次健康 → 解封）。`CLAUDE_GUARD_DRY=1` 只记录不动作。
- **Claude 进程覆盖范围（桌面端 + Claude Code CLI）**：由两个配置共同决定：
  - `claudeProcs`（默认 `claude`）：精确进程名，匹配原生 `claude` 二进制 / 桌面端；
  - `claudeCmdPatterns`（默认 `@anthropic-ai/claude-code,claude-code/cli.js`）：命令行片段，只对 `node/nodejs/claude/claude-code/bun` 进程生效 —— 用来抓 **npm 版 Claude Code**（实际进程是 `node .../claude-code/cli.js`，进程名是 `node`）。
  - 杀进程按 PID（`kill -9 <pid>`），不会误杀其他 node 进程；`cec diagnose` 的「进程 / 守护匹配」一节会列出当前会被匹配到的进程和所有含 claude 字样的进程，方便按实测调整。
- `block.sh`：事件守护/外部调用的封锁动作（先杀后封 + 写 state，使用同一套进程匹配）。
- `watchdog.sh`：心跳超时（guard 45s / ws-watch 30s）→ `systemctl restart`。
- `systemd/`：`claude-guard.service`、`claude-guard-watchdog.service/.timer` 模板（`@INSTALL_DIR@` 由安装脚本替换）。
- `guardian.config.example.json`：`controller/secret/group/proxyPort/expectCountry/claudeProcs/claudeCmdPatterns/exitEndpointIp/exitEndpointPort/pollSec/okThreshold`。

```bash
cp scripts/guard/guardian.config.example.json /opt/claude-env-client/guardian.config.json
# 填好 secret、exitEndpointIp/exitEndpointPort（节点实际 IP:端口）
sudo bash scripts/guard/install-guard.sh
```

> `exitEndpointIp`/`exitEndpointPort` 留空时封锁为整机兜底（只放行回环），fail-closed 的预期代价；填上则额外放行出口端点。`claude-ws-watch.mjs`（事件守护）不在本包内，沿用仓库 `01-scripts/` 版本，systemd 单元按指导文档 §6.5 自行添加即可。

## 测试

```bash
python3 -m unittest discover -s tests -v   # 17 tests：regions/config/system/ipv6/chrome/firefox/fonts/licensing/engine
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
