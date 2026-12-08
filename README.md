# 防封 Claude · 本机环境总目录

> 位置：`<INSTALL_DIR>`
> 用途：把「让 Claude 看起像英国本地用户」相关的脚本、配置、备份、文档集中在一处。
> 最后更新：2026-12-08

## 目录结构

```
<INSTALL_DIR>
├─ Claude防封一键检测修复.cmd   ← 唯一入口（双击）
├─ guardian.config.json         ← 本机探测参数（控制器/组名/任务名）
├─ 01-scripts\                 脚本
├─ 02-browser\                 浏览器侧配置（策略 / Firefox user.js / 字体伪装扩展）
├─ 03-backups\                 历史备份
├─ 04-docs\                    文档
├─ 05-tools\                   检测工具 + PyYAML 依赖
├─ backups\                    运行期备份（safe-apply / 快照）
├─ logs\                       日志与心跳
└─ snapshots\                  每次 -Apply 前的配置快照
```

## 当前架构（一句话版）

| 层 | 做法 |
|---|---|
| 出口 IP | Claude/Anthropic → `AI-UK` 组 → 英国 BT 住宅 `81.128.197.148`；其余外网 → 德国线路机；国内 → DIRECT |
| AI 配置位置 | **只写在当前订阅的 profile 文件里**（不写全局脚本，切订阅不串味） |
| DNS | 国内 `geosite:cn → system`（运营商）；国外 → `https://1.1.1.1/dns-query#AI-UK`；mihomo 监听 1053，TUN 劫持 :53 |
| IPv6 | 网卡全解绑 + `DisabledComponents=0xFF` + `dns.ipv6=false` |
| 时区/语言 | `Europe/London`、`en-GB`、语言列表仅 `en-GB`（小狼毫挂 en-GB 打中文） |
| 字体 | 系统字体保留；`lguk_*` 改名为 Sans UI / Song Serif 等；Firefox 字体白名单 |
| 守护 | `ClaudeGuard`（1s 检测，异常封杀 claude.exe）、`ClaudeWsWatch`（事件级）、`Watchdog`（心跳）、`Boot`（开机自检）、`ClashExitGuard`（关 Clash 清理） |

## 一键脚本两个选项

```
[1] 基础部署 / 检测修复
    环境自举（Python/Node/Clash 缺失自动下载安装）
    + 系统伪装 + 浏览器语言（单浏览器自动改，多浏览器列出让用户选）

[2] 家宽节点部署
    读 01-scripts\ai-node.json（占位时用内置 YG）
    AI 分组/规则/DNS 只注入【当前订阅】
    + 安装掉线守护
```

## 常用命令

```powershell
# 只检测
powershell -File <INSTALL_DIR>\01-scripts\claude-guardian.ps1 -Check

# 基础部署（不装 AI）
powershell -File <INSTALL_DIR>\01-scripts\claude-guardian.ps1 -Apply -DeployMode Basic

# 家宽节点部署（注入当前订阅）
powershell -File <INSTALL_DIR>\01-scripts\claude-guardian.ps1 -Apply -DeployMode HomeNode

# 回滚最近一次快照
powershell -File <INSTALL_DIR>\01-scripts\claude-guardian.ps1 -Rollback

# 切换订阅后，让当前订阅没有 AI 分组 = 正常现象（AI 只在上次注入的那个订阅里）
```

## 文档索引

| 文档 | 内容 |
|---|---|
| `04-docs\操作全记录.md` | 从头到尾的所有操作与当前状态 |
| `04-docs\环境总览.md` | 当前环境细节（网络/DNS/系统/浏览器/守护） |
| `04-docs\一键脚本说明.md` | 两个选项的具体行为 |
| `04-docs\订阅配置说明.md` | AI 分组/规则/DNS 的订阅内配置 |
| `04-docs\换电脑迁移指南.md` | 换机器步骤 |
| `04-docs\检查清单与回滚手册.md` | 验收清单、常见故障、回滚 |
| `04-docs\字体伪装说明.md` | 中文字体检测与三层处理 |

## 注意

1. **AI 分组只在注入过的那个订阅里**。切到别的订阅看不到 AI-UK 是正常的；要用就在那个订阅上再跑一次 `[2]`。
2. `lguk_*` 字体文件**不能删**（Firefox 靠它们渲染中文）。
3. 改完订阅/环境后，守护会自动校验；异常时防火墙会封 `claude.exe`，恢复后自动解除。
4. 私有仓库备份包含真实节点参数，转公开前必须脱敏。
