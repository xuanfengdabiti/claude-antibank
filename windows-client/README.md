# Claude Environment Client（Windows 客户端 · 初版）

把旧目录 `D:\fangfengclaude` 里手工维护的「防封环境」做成一个带授权、可一键配置、可回滚的 Windows 桌面软件：
用户先装好 Clash Verge 并选好节点，软件读取 Clash 当前 `Claude` 分组出口国家（GB / US），
自动完成时区/区域、定位策略、字体副本、Chrome 策略与扩展安装，并在失败时按事务快照回滚。

> 状态：初版（v0.1.0）。已通过 8 项单元/集成测试、真实 Clash 预检、授权激活端到端验证，并成功打出 PyInstaller 目录版可执行程序。

## 目录结构

```
windows-client/
├─ main.py                 入口：无参数=GUI；带参数=命令行/提权 worker
├─ client/
│  ├─ config.py            client_config.json 读取（内置 + 用户覆盖 + 环境变量）
│  ├─ clash.py             Clash 控制器发现、只读预检、出口 trace 与链路校验
│  ├─ regions.py           GB / US（需选时区）地区模板：locale、时区、坐标
│  ├─ system_settings.py   时区/区域/UI 语言、定位策略、IPv6、还原点（PowerShell）
│  ├─ registry.py          注册表读写/备份/恢复
│  ├─ fonts.py             用 fontTools 克隆中文字体并改成英文家族名（CEC Sans 等）
│  ├─ chrome.py            Chrome 持久策略 + ExtensionInstallForcelist
│  ├─ engine.py            事务引擎：预检 → 计划 → 还原点 → 应用 → 校验 → 回滚
│  ├─ licensing.py         激活/刷新/状态/停用；Ed25519 验签 + DPAPI 本地加密
│  ├─ elevation.py         UAC 提权（ShellExecuteExW runas）并等待 worker 退出
│  └─ gui.py               tkinter 桌面界面
├─ server/
│  ├─ license_core.py      Ed25519 签发/验签、PBKDF2 激活码、SQLite 库
│  ├─ server.py            授权 HTTP 服务（/v1/activate /refresh /deactivate /health）
│  └─ manage.py            管理 CLI：init / issue / revoke / list
├─ chrome-extension/       随客户端打包的扩展源码（manifest v3 + spoof.js）
├─ tools/pack_extension.py 用 Chrome 打包 CRX、算 Extension ID、生成 update.xml
├─ tools/build_onetime.py  生成一次性自动销毁脚本（内嵌负载）→ dist-onetime\ClaudeEnvClient-OneTime.ps1
├─ tools/onetime_template.ps1  一次性脚本模板（解包/还原点/Python 检测/清理/自删）
├─ scripts/
│  ├─ setup.ps1            一键（自动提权）：第 1 步先创建系统还原点 → 装依赖 → 自检 → 预检 → 应用 → 可选安装守护 → 体检
│  ├─ restore-point.ps1    系统还原点：-Check 可用性 / -Create 创建 / -List 列出 / -Restore <序号|latest> 还原（会重启）
│  ├─ check.ps1            只读体检：客户端状态 + 最近还原点 + 守护任务/心跳/状态/防火墙规则/日志
│  └─ guard/
│     ├─ claude-guard.ps1  实时守护（WMI 进程事件 + 网络事件 + Clash WebSocket + 防火墙封锁）
│     ├─ guard-watchdog.ps1 心跳过期重启守护任务
│     ├─ install-guard.ps1 / uninstall-guard.ps1 / unblock-guard.ps1
│     └─ guardian.config.example.json
├─ tests/                  单元与本地集成测试（regions / license / fonts / engine）
├─ _venv.ps1               构建虚拟环境定位（默认在 %LOCALAPPDATA%\ClaudeEnvClientBuild\venv）
├─ build.ps1               安装依赖 + PyInstaller 打包 → dist\ClaudeEnvClient\
├─ run_dev.ps1             开发模式启动 GUI / 命令行
├─ run_license_server.ps1  启动本机授权服务（默认 127.0.0.1:18765）
├─ license_admin.ps1       管理 CLI 包装
├─ client_config.json      随程序打包的默认配置
└─ license_public_key.pem  许可证验签公钥（由 license_admin.ps1 init 生成后复制）
```

## 环境要求

- Windows 10/11 x64，Python 3.12（`py -3.12` 或 `C:\Python312\python.exe`）
- 已安装并运行 Clash Verge（外部控制器开启，`Claude` 分组存在且当前节点为家宽出口）
- Google Chrome（扩展自动安装需要，路径自动探测）
- 首次构建需要联网装依赖：`cryptography`、`fonttools`、`pyinstaller`

> 构建虚拟环境故意放在**项目目录之外**（`%LOCALAPPDATA%\ClaudeEnvClientBuild\venv`）：
> 本机对旧目录 `D:\fangfengclaude` 下的可执行文件做了限制（`python.exe` 放进去直接退出码 5），
> 放外面可同时兼容受限机器和普通机器。需要改位置时设置环境变量 `CLAUDE_ENV_VENV`。

## 快速开始

> 生产授权服务器已部署在 `https://new.chenbo.cc:18443`，客户端默认配置已指向它；下面 1)–3) 仅本地联调需要。

```powershell
cd windows-client

# 1) 初始化授权服务器数据（只做一次）：生成 Ed25519 密钥对 + SQLite 库
powershell -ExecutionPolicy Bypass -File .\license_admin.ps1 init
Copy-Item .\server_data\license_public_key.pem .\license_public_key.pem

# 2) 签发一个激活码
powershell -ExecutionPolicy Bypass -File .\license_admin.ps1 issue --customer demo --days 365 --max-devices 2

# 3) 启动本机授权服务（保持窗口）
powershell -ExecutionPolicy Bypass -File .\run_license_server.ps1

# 4) 开发模式启动客户端（或先跑命令行验证）
powershell -ExecutionPolicy Bypass -File .\run_dev.ps1 --preflight
powershell -ExecutionPolicy Bypass -File .\run_dev.ps1 --activate CEC-XXXXX-XXXXX-XXXXX-XXXXX
powershell -ExecutionPolicy Bypass -File .\run_dev.ps1            # 打开 GUI

# 5) 打包（需要先有 license_public_key.pem）
powershell -ExecutionPolicy Bypass -File .\build.ps1
# 产物：dist\ClaudeEnvClient\ClaudeEnvClient.exe（整目录分发，约 45 MB）
```

> 注意：exe 需连同 `_internal` 整个目录一起分发；若某台机器策略禁止运行可执行文件（双击无反应/退出码 5），请换到普通目录运行。
> 分发时把整个 `ClaudeEnvClient` 文件夹（含 `_internal`）一起拷走即可。

## 客户端界面流程

1. **授权码登录**：在「软件授权」区输入授权码 → 点「登录」。输入框默认掩码（`•`），点右侧「显示」可临时查看；无论登录成功还是失败都会清空输入框、重置掩码，并清除剪贴板里的授权码（只清含该授权码的剪贴板，不动无关内容）。授权服务器地址已内置为生产地址，界面不提供修改（防止误填本地地址）；仅在调试时可用环境变量 `CLAUDE_ENV_LICENSE_SERVER` 临时覆盖。
   许可证用 Ed25519 签名，本地用 Windows DPAPI 加密保存；到期前 24h 起需联网复查，断网有 168h 宽限（`offlineGraceHours`）。
2. **1. 只读预检**：检查系统/Chrome/Clash 控制器；读取 `Claude` 分组当前节点，经代理访问 `claude.ai/cdn-cgi/trace` 得到出口国家，并校验连接快照里链路经过 `Claude` 分组。
3. **2. 生成变更预览**：按出口国家生成地区模板（GB 固定 en-GB + Europe/London；US 必须手选时区），列出每个项目是否需要变更，不写系统。
4. **3. 创建还原点并应用**：再次预检 → 写计划到 `%LOCALAPPDATA%\ClaudeEnvClient\transactions\<id>\plan.json` → UAC 提权 worker 执行：
   （`requireLicense=true` 时）校验许可证 → 复核出口与链路 → **先创建系统还原点（失败即中止，不做任何修改）** → 逐项应用并记录快照 → 全部校验通过才 `COMMITTED`；任一步失败按快照回滚。
5. **撤销最近配置**：按最近事务快照恢复系统区域/时区、定位注册表、IPv6、字体、Chrome 策略（不需要许可证）。

命令行等价物：

```text
main.py --preflight                         只读预检（JSON）
main.py --dry-run [--no-chrome ...]         预检 + 计划预览（不落盘）
main.py --apply [--no-chrome ...]           先创建系统还原点 → 预检 → 计划 → 自动 UAC 应用（默认免授权）
main.py --apply --skip-restore-point ...    跳过还原点（不推荐；仅用于系统还原不可用的机器）
main.py --dns-check                         检查 Clash DNS 防泄漏对齐状态与实际解析（fake-ip）
main.py --apply --no-dns                    跳过 Clash DNS 对齐（不推荐）
main.py --rollback [TRANSACTION]            回滚最近一次（或指定事务），自动 UAC
main.py --status                            授权/最近事务/预检状态（含 DNS 状态）
main.py --activate <CODE>                   在线激活（仅 requireLicense=true 时需要）
main.py --license-status                    查看/刷新许可证状态
main.py --self-test                         版本、字体源、字体目录自检
main.py --country US --us-timezone "Eastern Standard Time" ...   指定地区（默认 AUTO=跟随出口）
```

## 免授权直接运行（脚本）

不需要激活码，也不要求填 Chrome Extension ID（未填时只写 Chrome 策略、不装扩展）：

```powershell
cd windows-client
# 一键（自动提权）：第 1 步先创建系统还原点 → 装依赖 → 自检 → 预检 → 应用 → 可选安装守护 → 体检
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 -Guard          # 同时安装实时守护
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 -NoChrome -NoFonts
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 -NoDns              # 跳过 Clash DNS 对齐（不推荐）
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 -SkipRestorePoint  # 跳过还原点（不推荐）

# 单独体检（客户端状态 + DNS 防泄漏 + 最近还原点 + 守护任务/心跳/状态/防火墙规则/最近日志）
powershell -ExecutionPolicy Bypass -File scripts\check.ps1

# 直接用 CLI
$py = "$env:LOCALAPPDATA\ClaudeEnvClientBuild\venv\Scripts\python.exe"
& $py main.py --self-test
& $py main.py --preflight
& $py main.py --apply --no-chrome
& $py main.py --dns-check
& $py main.py --rollback
& $py main.py --status
```

> 授权默认关闭（`client_config.json` 的 `requireLicense: false`）。要启用授权校验：
> 把 `requireLicense` 改成 `true` 或设置环境变量 `CLAUDE_ENV_REQUIRE_LICENSE=1`，此时 `--apply` 才会校验许可证。

### 执行结果汇总（每个配置项成功/失败一目了然）

`setup.ps1`（以及一次性脚本）结束时都会打印这样一份汇总，哪步失败、哪个配置项没做成直接看这里：

```text
================ 执行结果汇总 ================
[成功] 1. 系统还原点（备份）  序号 12，2026-12-27 16:20:00（出问题运行 scripts\restore-point.ps1 -Restore latest 或 rstrui.exe）
[成功] 2. Python 依赖  已就绪（cryptography / fontTools / pyyaml）
[成功] 3. 自检  版本 0.1.0，管理员=是
[成功] 4. 只读预检  出口 GB，节点 CHENBO-DE-UK，分组 Claude，链路校验通过
[成功] 5. 应用配置  事务 3f2a…（已提交）
      [成功] 系统区域 → en-GB；时区 → Europe/London
      [成功] 关闭真实定位并设置 GB 默认坐标
      [无需修改] 生成并注册当前用户英文家族名字体副本（已是目标状态）
      [成功] 写入 Chrome 持久策略并安装指定扩展
      [成功] DNS 防泄漏：Clash fake-ip + Claude 分组 DoH + 国内 geosite:cn→system + TUN 劫持 53
      [提示] Chrome 扩展 ID 未配置：仅写入 Chrome 策略，不安装扩展。
[跳过] 6. 实时守护  未安装（需要时加 -Guard 或运行 scripts\guard\install-guard.ps1）
[成功] 7. 体检  已完成（详见上方体检输出）
------------------------------------------------
结果：全部成功。
```

失败时同样逐项标注：`[失败]`（附原因）、`[已回滚]`（已应用但随后按快照回滚）、`[未执行]`（前面失败所以没轮到），
最后一行给出「结果：失败（哪几步）」，脚本退出码为 1。`main.py --apply` 直接运行时 JSON 里也带
`summary` 字段（`items[].result` = `success` / `failed` / `rolled_back` / `not_run` / `unchanged`），
在终端里还会把同样内容的汇总打印到 stderr（stdout 仍是纯 JSON）。

## DNS 防泄漏（Clash fake-ip + 分组 DoH + TUN 劫持 53）

`--apply` / `setup.ps1` / 一次性脚本默认都会执行（`--no-dns`、`setup.ps1 -NoDns` 可关闭）。思路与 Linux 端 `clash_align.py` 一致：
**不改系统 DNS（保持 DHCP），把 Clash Verge 的 DNS 配置对齐成「国内走 system、国外/AI 走出口分组 DoH、TUN 劫持 53」**，
并在应用后通过 Clash 控制器重载、立刻校验实际解析结果。

对齐内容（所有写入都先备份到 `%LOCALAPPDATA%\ClaudeEnvClient\backups\clash-dns-<时间>`，回滚时原样恢复并重载）：

| 层 | 文件 | 写入内容 |
|---|---|---|
| 当前订阅 | `profiles\<uid>.yaml` | `dns.enable: true`、`enhanced-mode: fake-ip`、`fake-ip-range: 198.18.0.1/16`、`ipv6: false`、`nameserver: [https://1.1.1.1/dns-query#<分组>]`、`nameserver-policy`（`geosite:cn → system`、`geosite:anthropic` 与 anthropic/claude/statsig 域名 → 分组 DoH）、`default-nameserver` / `proxy-server-nameserver: [223.5.5.5, 119.29.29.29]`、`direct-nameserver: [system]`、`direct-nameserver-follow-policy: false`、`find-process-mode: strict`、`ipv6: false`、`tun.strict-route: true`、`tun.ipv6: false`、`tun.dns-hijack: [any:53]` |
| Profile Enhancement（merge） | `profiles\<merge uid>.yaml` | 同上 DNS/tun 字段，**订阅自动更新也不会把 DNS 冲掉** |
| Verge 全局 DNS 覆盖 | `dns_config.yaml` | 同样对齐 `nameserver` / `nameserver-policy`，避免打开 DNS 覆盖时把 DNS 指到 `#PROXY` 或真实 DNS |
| 运行时配置 | `%ProgramData%\clash-verge-service\users\<hash>\runtime\config.yaml`（非服务模式为 `clash-verge.yaml`） | 同上，并调用 `PUT /configs?force=true` 重载，立即生效 |
| 订阅选项 | `profiles.yaml` | 当前订阅 `allow_auto_update: false`、`update_interval: 0`，防止更新覆盖 DNS/规则 |

校验与提示：

- 应用后校验上述各层是否都对齐（任一项不满足则回滚并报「DNS 防泄漏配置校验失败」）。
- 重载后实测解析 `claude.ai`：返回 `198.18.x.x`（fake-ip）说明系统 DNS 已被 Clash 接管；返回真实 IP 会给出提示。
- 若 Clash Verge 的 TUN 未开启，会明确告警「系统 DNS 不会被劫持到 Clash，仍可能泄露」，请在 Verge 里开启 TUN 模式后重跑。
- Chrome 侧同时已有策略 `DnsOverHttpsMode=off`、`BuiltInDnsClientEnabled=0`、`QuicAllowed=0`（见 Chrome 策略项），避免浏览器绕过 Clash 自己走 DoH。
- 单独检查：`main.py --dns-check`（JSON：`aligned` / `issues` / `warnings` / `tunEnabled` / `live.fakeIp`）或 `scripts\check.ps1` 的「DNS 防泄漏」小节。
- 只读预检不会改任何东西；`--dry-run` 里 DNS 项会显示是否需要修改。

## 系统还原点（第一步备份 / 出问题一键还原）

**脚本的第一步一定是创建系统还原点**，在修改任何系统设置之前完成；**创建失败就中止，不做任何修改**（fail-closed）。

```powershell
cd windows-client
# 只检查这台机器能不能用系统还原（不修改任何东西）
powershell -ExecutionPolicy Bypass -File scripts\restore-point.ps1 -Check
# 手动创建一个还原点（会自动请求管理员）
powershell -ExecutionPolicy Bypass -File scripts\restore-point.ps1 -Create -Description "before config"
# 列出所有还原点
powershell -ExecutionPolicy Bypass -File scripts\restore-point.ps1 -List
# 还原到最新（或指定序号）：会二次确认并重启电脑
powershell -ExecutionPolicy Bypass -File scripts\restore-point.ps1 -Restore latest
powershell -ExecutionPolicy Bypass -File scripts\restore-point.ps1 -Restore 12 -Force   # 不询问
# 也可以直接用 Windows 自带的“系统还原”界面
rstrui.exe
```

细节：

- 创建前会自动 `Enable-ComputerRestore C:\`（打开 C 盘系统保护）并把注册表
  `SystemRestorePointCreationFrequency` 设为 `0`，绕过 Windows 默认「24 小时只允许一个还原点」的限制；
  创建后会**校验新还原点确实出现在列表里**（最多等 40 秒），查不到也算失败。
- 描述只用 ASCII 安全字符（`ClaudeEnvClient <事务号>`），避免中文描述在还原界面乱码。
- `setup.ps1` 建好还原点后会把 `CLAUDE_ENV_RESTORE_POINT_DONE=1` 传给后续步骤，`--apply` 不会重复创建；
  `--apply` 直接运行时也会先建还原点（记录在 `%LOCALAPPDATA%\ClaudeEnvClient\restore-point.json` 和事务 `state.json` 的 `restorePoint` 字段）。
- 确需跳过：`setup.ps1 -SkipRestorePoint`、`main.py --apply --skip-restore-point`，
  或环境变量 `CLAUDE_ENV_SKIP_RESTORE_POINT=1`（仅建议用于系统还原组件被精简的机器，例如部分精简版 / IoT 镜像）。
- 如果机器上没有系统还原组件（缺 `srclient.dll`、`SystemRestoreProv` WMI 提供程序或 COM 类未注册、被组策略
  `DisableSR=1` 禁用、系统盘剩余空间不足 1GB），`-Check` / `-Create` / `--apply` 都会给出具体诊断并中止。

## 一次性自动销毁脚本（发给别人电脑用）

把整个客户端 + 脚本打包成**单个 .ps1**，在目标电脑上双击/右键运行：自动提权 → 解包到临时目录 →
**先建系统还原点** → 依赖/自检/预检/应用/体检 → 删除临时目录 → **自动销毁脚本自身**，不在对方电脑上留文件。

```powershell
cd windows-client
# 生成（改了客户端代码后重新生成一次即可）
$py = "$env:LOCALAPPDATA\ClaudeEnvClientBuild\venv\Scripts\python.exe"
& $py tools\build_onetime.py
# 产物：dist-onetime\ClaudeEnvClient-OneTime.ps1（约 100 KB，内嵌负载）
```

在目标电脑上运行（右键“使用 PowerShell 运行”，或命令行）：

```powershell
powershell -ExecutionPolicy Bypass -File .\ClaudeEnvClient-OneTime.ps1
powershell -ExecutionPolicy Bypass -File .\ClaudeEnvClient-OneTime.ps1 -Guard          # 同时安装实时守护
powershell -ExecutionPolicy Bypass -File .\ClaudeEnvClient-OneTime.ps1 -NoChrome -NoFonts
powershell -ExecutionPolicy Bypass -File .\ClaudeEnvClient-OneTime.ps1 -NoDns           # 跳过 Clash DNS 对齐（不推荐）
powershell -ExecutionPolicy Bypass -File .\ClaudeEnvClient-OneTime.ps1 -NoInstallPython   # 没 Python 时不要自动装
powershell -ExecutionPolicy Bypass -File .\ClaudeEnvClient-OneTime.ps1 -NoPause          # 结束不等回车
powershell -ExecutionPolicy Bypass -File .\ClaudeEnvClient-OneTime.ps1 -SkipRestorePoint  # 跳过还原点（不推荐）

# 换电脑时，如果那台电脑的 Clash 不是默认的「Claude 分组 / 7897 端口 / 自动探测」，按实际改：
powershell -ExecutionPolicy Bypass -File .\ClaudeEnvClient-OneTime.ps1 -ClashGroup Claude -ProxyPort 7897
powershell -ExecutionPolicy Bypass -File .\ClaudeEnvClient-OneTime.ps1 -ClashController 127.0.0.1:9097 -ClashSecret <secret>
```

行为说明：

- 目标机没有 Python 3.12 时**默认自动下载安装**（`python.org` 官方安装包，静默安装；`-NoInstallPython` 可关闭）。
- 还原点失败即中止、不做任何修改（与 `setup.ps1` 同一套 fail-closed 逻辑）；成功后会留下
  `%LOCALAPPDATA%\ClaudeEnvClient\restore-point.json` 与事务记录，可用 `rstrui.exe` 还原。
- 结束时会停一下「按回车键退出」，方便看汇总（`-NoPause` 可跳过）；汇总里逐项标 `[成功]` / `[失败]` / `[跳过]` / `[无需修改]` / `[已回滚]` / `[未执行]`。
- 结束时删除：临时解包目录 `%TEMP%\cec-ot-*`、脚本自身文件，以及 PowerShell 命令历史里提到该脚本的行；
  传 `-KeepScript` 可保留脚本（调试用）。
- 加 `-Guard` 时守护脚本会复制到 `%ProgramData%\ClaudeEnvClient\guard`（计划任务需要长期存在的脚本，这部分不随临时目录删除）。
- 内嵌负载做了简单混淆（zip → XOR → base64），目的是防顺手解包，不是密码学保护；脚本**运行前**拿到文件的人仍可解开，
  真正的“防盗”是**运行后不留任何文件**。临时目录里的解包文件在运行期间短暂存在，结束后一并删除。

## 实时守护（Windows，事件驱动 fail-closed）

`scripts\guard\claude-guard.ps1` 与 Linux 的 `cec watch` 语义一致：**不轮询检测**，有事件才动作。

| 触发（实时） | 行为 |
|---|---|
| WMI `Win32_ProcessStartTrace/StopTrace` | `claude.exe` / `claude-desktop` / Claude Code CLI（`node.exe` 且命令行含 `@anthropic-ai/claude-code`）/ `agentero.exe` 及其进程树启动的瞬间校验健康 |
| `NetworkChange.NetworkAvailabilityChanged` / `NetworkAddressChanged` | 链路断开立即校验（断网 fail-closed） |
| mihomo WebSocket `/connections` | 被守护进程的 Anthropic 连接链路不含 `Claude` 分组 → 立即封锁；有连接活动时重新校验出口 |
| mihomo WebSocket `/logs?level=warning` | Claude 分组 / Anthropic 域名拨号失败达到阈值 → 封锁 |
| WebSocket 断开超过 `wsDeadSec` | 被守护进程在跑（或已封锁）→ 封锁 |
| 对账兜底 `reconcileSec` | 仅防事件丢失，默认 10s |

健康校验：控制器可达、`mode=rule`（自动改回）、实际 `mixed-port` 端口可连、`requireTun` 时 TUN 开启、
经代理访问 `claude.ai/cdn-cgi/trace` 的 `loc == expectCountry`；trace 失败默认按 `failThreshold` 连续计数后封锁（`strictNetwork=true`）。

封锁动作：先 `CloseMainWindow` → `Stop-Process -Force` 关闭被守护进程（含进程树），再用 Windows 防火墙
（组 `ClaudeGuard`）出站阻止：解析出的 Anthropic IP + 静态 CIDR（`160.79.104.0/21`、`2607:6bc0::/32`），
以及被守护进程的可执行文件（如 `claude.exe`）本身；`node.exe` 不会整体封（避免影响其他 Node 程序）。
**退出/崩溃不清规则**：处于 `blocked` 时保留防火墙规则，下次启动会立即重新下发；恢复方式为健康复检连续通过
`okThreshold` 次自动解封，或显式运行 `unblock-guard.ps1`。

```powershell
# 只读体检（JSON）：健康 / WebSocket / 被守护进程 / 状态
powershell -ExecutionPolicy Bypass -File scripts\guard\claude-guard.ps1 -Once
# 前台试跑（只记录，不杀不封）
powershell -ExecutionPolicy Bypass -File scripts\guard\claude-guard.ps1 -Dry
# 安装为计划任务（开机自启、SYSTEM、带看门狗每分钟检查心跳）——需要管理员
powershell -ExecutionPolicy Bypass -File scripts\guard\install-guard.ps1
# 一键解封（停用任务 + 删除 ClaudeGuard 防火墙规则 + state=open）
powershell -ExecutionPolicy Bypass -File scripts\guard\unblock-guard.ps1
# 彻底卸载（删任务 + 删规则）
powershell -ExecutionPolicy Bypass -File scripts\guard\uninstall-guard.ps1
```

守护配置：`%ProgramData%\ClaudeEnvClient\guardian.config.json`（`install-guard.ps1` 会从
`scripts\guard\guardian.config.example.json` 复制一份；也可用 `-ConfigPath` 或环境变量
`CLAUDE_GUARD_ROOT` / `CLAUDE_GUARD_CONFIG` 指定）。日志：`logs\claude-guard.log`，
状态：`logs\claude-guard.state`，心跳：`logs\claude-guard.heartbeat`（看门狗超过 45s 未更新就重启任务）。

## 配置项（client_config.json）

| 键 | 说明 | 默认 |
|---|---|---|
| `licenseServer` | 授权服务地址；非 `https://` 仅允许 `127.0.0.1` / `localhost`；**仅内置配置或 `CLAUDE_ENV_LICENSE_SERVER` 生效，用户级覆盖文件不能改它** | `https://new.chenbo.cc:18443` |
| `licensePublicKeyFile` | 许可证验签公钥文件名（内置目录或 `%LOCALAPPDATA%\ClaudeEnvClient\`） | `license_public_key.pem` |
| `clashController` / `clashSecret` | `auto` 时自动探测：`guardian.config.json`、`%ProgramData%\clash-verge-service\users\*\runtime\config.yaml`、`verge.yaml`、9097/9090 | `auto` |
| `proxyPort` | 经 Clash 混合端口做出口 trace | `7897` |
| `group` | Clash 分组名 | `Claude` |
| `chromeExtensionId` | 32 位 a–p 的扩展 ID；无效时只写 Chrome 策略、不安装扩展（不再硬失败） | `REPLACE_WITH_EXTENSION_ID` |
| `chromeExtensionUpdateUrl` | 扩展更新地址（Web Store 或自建 update.xml） | `https://clients2.google.com/service/update2/crx` |
| `offlineGraceHours` | 断网宽限小时数 | `168` |
| `requestTimeoutSec` | 网络请求超时 | `10` |
| `requireLicense` | 是否要求许可证；默认 `false`（免授权直接可跑），环境变量 `CLAUDE_ENV_REQUIRE_LICENSE` 可覆盖 | `false` |

用户级覆盖：`%LOCALAPPDATA%\ClaudeEnvClient\client_config.json`（只接受 `clashController`、`clashSecret`、`proxyPort`、`group`、`chromeExtensionId`、`chromeExtensionUpdateUrl` 这 6 个用户键；`licenseServer` 不在其中，避免旧配置把客户端指到本地地址），
也可用环境变量 `CLAUDE_ENV_LICENSE_SERVER` / `CLAUDE_ENV_CLASH_CONTROLLER` / `CLAUDE_ENV_CLASH_SECRET` / `CLAUDE_ENV_PROXY_PORT` / `CLAUDE_ENV_CLASH_GROUP` / `CLAUDE_ENV_EXTENSION_ID`。
调试时可用 `CLAUDE_ENV_HOME` 改变客户端数据目录（许可证、事务、日志）。

## 授权服务器

**生产环境（已部署）**：`https://new.chenbo.cc:18443`

| 项 | 位置 / 值 |
|---|---|
| 服务代码 | `/opt/claude-license/server/`（root 所有，只读） |
| 数据（私钥、DB） | `/var/lib/claude-license/`（专用服务用户，目录 700、文件 600） |
| systemd | `claude-license.service`：专用低权限用户、`ProtectSystem=strict`、`NoNewPrivileges`、只监听 `127.0.0.1:18765` |
| 对外入口 | nginx：`18443 ssl`，仅放行 `/v1/`，限速 30r/m，其余路径 404，隐藏上游 `Server` 头 |
| 客户端内置公钥 | `license_public_key.pem`（服务器上的公钥副本） |

管理命令（在服务器上执行，**私钥只在服务器上，不要拷回本地**）：

```bash
cd /opt/claude-license
# 签发
runuser -u claudelic -- env HOME=/var/lib/claude-license python3 -m server.manage issue \
    --db /var/lib/claude-license/licenses.db --customer 张三 --days 365 --max-devices 1
# 查看 / 吊销
runuser -u claudelic -- env HOME=/var/lib/claude-license python3 -m server.manage list   --db /var/lib/claude-license/licenses.db
runuser -u claudelic -- env HOME=/var/lib/claude-license python3 -m server.manage revoke --db /var/lib/claude-license/licenses.db --license-id <id>
# 服务状态 / 日志
systemctl status claude-license
journalctl -u claude-license -n 50 --no-pager
```

接口：`POST /v1/activate`、`POST /v1/refresh`、`POST /v1/deactivate`、`GET /v1/health`，请求/响应均为 JSON。
安全设计：激活码 PBKDF2-SHA256（24 万次）存储、refresh token 只存哈希、许可证 Ed25519 签名并绑定 `installationId`/设备数/有效期、客户端 DPAPI 加密保存、24h 复查 + 168h 断网宽限。

本地联调（可选）：`license_admin.ps1 init` 会在 `server_data\` 自建一套**开发用**密钥与库，与生产密钥无关；
本地联调时用环境变量 `CLAUDE_ENV_LICENSE_SERVER=http://127.0.0.1:18765`（或直接改 `client_config.json` 的内置值）并把开发公钥放进客户端目录，正式构建请保持生产公钥与 `https://new.chenbo.cc:18443`。

## Chrome 扩展自动安装

Chrome 的 `ExtensionInstallForcelist` 只能从「Web Store」或「带 update_url 的自建更新源」安装，所以需要先给扩展定 ID 并托管：

```powershell
# 1) 用本机 Chrome 打包（首次会生成 chrome-extension.pem，它决定扩展 ID，后续必须一直用它）
& "$env:LOCALAPPDATA\ClaudeEnvClientBuild\venv\Scripts\python.exe" tools\pack_extension.py `
    --update-url https://你的域名/ext/update.xml
# 输出：chrome-extension.crx、chrome-extension.pem、server_data\extension\update.xml 和 Extension ID

# 2) 把 chrome-extension.crx 与 update.xml 上传到你的服务器（/ext/ 目录）

# 3) 在 client_config.json（或 GUI 的 Extension ID 输入框）填：
#    "chromeExtensionId": "<上面算出的 ID>"
#    "chromeExtensionUpdateUrl": "https://你的域名/ext/update.xml"
```

已用本机 Chrome 实测打包成功：扩展 ID `cmjmedbbkhmlbjjcpbcljjaghnkoafkk`（对应 `chrome-extension.pem`，版本 1.0.3）。
如果不想自建更新源，也可以把 `chrome-extension/` 作为不公开（Unlisted）扩展发布到 Chrome Web Store，填商店分配的 ID、更新地址保持默认即可。

## 测试

```powershell
$py = "$env:LOCALAPPDATA\ClaudeEnvClientBuild\venv\Scripts\python.exe"
cd windows-client
& $py -m unittest discover -s tests -t . -v
```

覆盖：地区模板（GB 自动 / US 必须选时区 / 其它地区拒绝）、DPAPI 加解密、激活→刷新→停用全链路、篡改签名被拒、
TTF 与 TTC 字体克隆改名、免授权默认值与 Chrome 扩展缺省时的计划生成、系统还原点（描述清洗、失败诊断、
`CLAUDE_ENV_RESTORE_POINT_DONE` 复用 / `CLAUDE_ENV_SKIP_RESTORE_POINT` 跳过、`--apply` 在还原点失败时中止）、
应用结果汇总（已提交/已回滚/失败/未执行逐项判定）、DNS 防泄漏对齐（fake-ip/分组 DoH/geosite:cn→system 匹配、泄漏字段拒绝、
多层对齐与幂等、自动更新关闭、备份回滚、写入中途失败自动恢复、TUN 关闭告警、重载失败上报、动态分组名、fake-ip 判定）。
当前结果：52/52 通过（构建 venv 内，需 `pyyaml`）。

## 故障排查

| 现象 | 原因 / 处理 |
|---|---|
| `.venv\Scripts\python.exe` 退出码 5、`ensurepip` 失败 | 旧目录下可执行文件被限制；脚本已改用 `%LOCALAPPDATA%\ClaudeEnvClientBuild\venv`（新目录下 exe 可直接运行） |
| 授权服务起不来，`WinError 10013` | 端口被 Windows 保留（如 8765 落在 8726–8825 保留段）；已默认改 18765，或换 `--port` |
| `无法连接 Clash 控制器` | Clash Verge 没开、外部控制器没开，或 `guardian.config.json` 里 secret 不对；可用 `CLAUDE_ENV_CLASH_CONTROLLER=127.0.0.1:9097` + `CLAUDE_ENV_CLASH_SECRET=...` 指定 |
| `选择地区 XX 与实际出口 YY 不一致` | 出口国家与所选地区不符，先在 Clash 里切好节点，或目标地区选 AUTO |
| `创建系统还原点失败` | 脚本第一步，失败即中止不做修改。先跑 `scripts\restore-point.ps1 -Check` 看诊断：①系统还原组件被精简/损坏（缺 `srclient.dll`、`SystemRestoreProv` 的 COM 类未注册，常见于精简版 / IoT 镜像，报 `Provider load failure`）→ 换正常 Windows 电脑，或确认风险后加 `-SkipRestorePoint` / `--skip-restore-point`；②组策略 `DisableSR=1` 禁用系统还原 → 在 `gpedit.msc` 关闭；③系统盘剩余空间不足 1GB → 清理磁盘；④`Checkpoint-Computer` 返回成功但 40 秒内查不到新还原点 → 打开「系统属性 → 系统保护」确认 C 盘保护已开启 |
| 想回到配置前的状态 | 运行 `scripts\restore-point.ps1 -Restore latest`（或 `rstrui.exe` 选还原点，会重启）；只想撤销本软件的改动则用 `--rollback` |
| `Chrome 扩展自动安装需要有效的 Extension ID` | 已改为非致命：未填 ID 时只写 Chrome 策略、跳过扩展安装；需要扩展时按上一节打包扩展并填写 ID |
| 守护封锁后想恢复网络 | 管理员运行 `scripts\guard\unblock-guard.ps1`（停用任务 + 删除 ClaudeGuard 防火墙规则 + state=open）；或修好 Clash 后等健康复检自动解封 |
| 应用后需要生效 | 系统区域/IPv6 需注销或重启；Chrome 需完全退出后重开 |
| `DNS 防泄漏` 项失败 / 提示 TUN 未开启 | 先确认 Clash Verge 正在运行、当前订阅是你要用的那个；开启 Verge 的 TUN 模式后重跑；用 `main.py --dns-check` 看具体未对齐的层与 `live.fakeIp`。写入前的原文件在 `%LOCALAPPDATA%\ClaudeEnvClient\backups\clash-dns-*`，也可直接 `--rollback` |
| 本机没装 `pyyaml` | `setup.ps1` 会自动 `pip install -r requirements.txt`；手工执行 `python -m pip install pyyaml` |

## 已知限制（下一版可做）

- 仅 Windows；macOS 版本未开始。
- 第一步的系统还原点依赖 Windows 自带的「系统还原」组件；精简版 / 部分 IoT 镜像把它删掉了（缺 `srclient.dll`、
  `SystemRestoreProv` COM 类未注册），这类机器上脚本会按设计中止不做修改（需显式 `-SkipRestorePoint` 才继续）。
- 未校验许可证 `features` 字段（目前只校验签名、设备、有效期）。
- 字体克隆把 TTC 里多个字面统一改成同一英文家族名（如 `CEC Sans`），够用但不够精细。
- GUI 未暴露 `chromeExtensionUpdateUrl`、`clashSecret` 等设置（改 `client_config.json` 或环境变量）。
- 未做自动更新、崩溃上报、日志轮转。
