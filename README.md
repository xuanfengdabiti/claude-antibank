<div align="center">

# Claude 防封工具箱

**Windows 上让 Claude 稳定走指定地区出口、自动体检修复、失败即熔断的一整套脚本。**

一键体检 · 15 项自检 · 规则自动更新 · 1 秒级熔断 · 事件驱动实时通道 · 改动可回滚 · 换机可迁移

</div>

---

## 这是什么

一套在 **Claude Desktop / Claude 网页版** 使用时，防止因出口 IP 抖动导致账号风险的工具链。核心解决三个问题：

1. **出口必须恒定** —— 进程级锁定 + 规则级兜底，只要 Clash 在规则模式，Claude 的流量永远走你指定的组
2. **链路一坏立刻熔断** —— 出口异常时先封杀 Claude，而不是让它拿真实 IP 去连 Anthropic
3. **改坏了能撤** —— 每次改动前自动快照，一条命令回滚

> 需要 **Clash Verge Rev**（TUN 模式）。不绑定任何具体机场或订阅。

---

## 两条线：订阅管 Clash，脚本管 Windows

```
┌─────────────────────────────┬──────────────────────────────┐
│        订阅（远程 YAML）      │      本地脚本（这台电脑）        │
├─────────────────────────────┼──────────────────────────────┤
│ · AI-UK 代理组               │ · 时区 / 区域格式 / 系统区域     │
│ · 分流规则（含进程规则）       │ · 语言列表                    │
│ · DNS 分流（国内 system）     │ · IPv6 关闭                   │
│ · TUN 参数                   │ · 浏览器语言（可选哪个浏览器）    │
│                             │ · 备份 / 回滚（死手开关）        │
└─────────────────────────────┴──────────────────────────────┘
```

**关键原则**：脚本绝对不碰 Clash 配置文件 —— 切订阅、更新订阅都不会破坏系统设置；
订阅里也自带 DNS 与规则，换电脑拉一次订阅就齐了。

订阅里具体要写什么，见 **[04-docs/订阅配置说明.md](04-docs/订阅配置说明.md)**。

---

## 四个核心机制

### 1. 进程级路由锁定

```yaml
rules:
  - PROCESS-NAME,claude.exe,AI-UK
  - PROCESS-PATH,%LOCALAPPDATA%\AnthropicClaude\claude.exe,AI-UK
find-process-mode: strict
```

只要 Clash 处于**规则模式**，`claude.exe` 的所有连接都强制走 `AI-UK` 组 —— 不依赖域名规则是否被订阅更新覆盖。实测连 `sentry.io` 这类遥测域名也一起锁定。

### 2. 三层熔断

| 层 | 频率 | 抓什么 | 组件 |
|---|---|---|---|
| **事件驱动** | ≈1 秒 | 连接链路实时变化（走错出口 / 被切 DIRECT） | `claude-ws-watch.mjs` |
| **模式守护** | 1 秒 | Clash 被切成 direct/global（自动改回 rule）、端口关闭、TUN 网卡消失 | `claude-guard-v5.ps1` |
| **深度校验** | 15 秒 | 出口 IP 国家不是期望值 | 同上 |

连续失败 → 防火墙封禁 `claude.exe` + 杀进程 + 关闭浏览器里的 Claude 标签页；恢复正常后自动解封。
**只处理 Claude，不动浏览器本体。**

### 3. DNS 零泄漏

- Clash DNS 走指定出口的 DoH
- 本地 `dns-drop-rr.py` 丢弃 SVCB/HTTPS（Type 64/65）查询，防止绕过代理直连
- IPv6 全网卡解绑 + `DisabledComponents=0xFF`

### 4. 一键体检 + 自动修复 + 回滚

```powershell
.\01-scripts\claude-guardian.ps1 -Check      # 只体检
.\01-scripts\claude-guardian.ps1 -Apply      # 体检 + 修复
.\01-scripts\claude-guardian.ps1 -Rollback   # 回滚到最近快照
```

---

## 快速开始

### 前置

- Windows 10/11
- [Clash Verge Rev](https://github.com/clash-verge-rev/clash-verge-rev)（开启 TUN 模式）
- **Node.js 18+**（实时通道需要；没有会跳过）
- Python 3（可选，只有 DNS 过滤器和坐标服务需要）

### 1. 准备节点

编辑 `02-browser/enhancements/ClaudeProxies.yaml`，把占位符换成**你自己的**节点，节点名要和 `ClaudeGroups.yaml` 里 `AI-UK` 组的 `proxies` 列表一致。

### 2. 装增强配置

在 Clash Verge 里挂载这 4 个扩展配置（`设置 → 配置 → 扩展配置`），或者：

```powershell
.\01-scripts\claude-guardian.ps1 -Migrate
```

### 3. 探测 + 注册 + 体检

```powershell
cd 01-scripts
.\claude-guardian.ps1 -Init      # 自动探测本机环境，生成 guardian.config.json
.\claude-guardian.ps1 -Setup     # 注册所有计划任务与静默启动器
.\claude-guardian.ps1 -Apply     # 体检 + 修复
```

期望结果：`FAIL=0`，且 `Claude 出口` 的国家符合 `expectCountry`。

### 4. 开机自启

`-Setup` 已注册 `ClaudeGuardian-Boot`：开机 30 秒后静默跑一次 `-Apply`。

---

## 命令一览

### 系统环境脚本（claude-env.ps1）

| 命令 | 作用 |
|---|---|
| `claude-env.ps1 -Check` | 只读体检（时区/区域/语言/IPv6/DNS/浏览器列表） |
| `claude-env.ps1 -Backup` | 采集当前系统原值到 `backups\env-<时间戳>\state.json` |
| `claude-env.ps1 -Apply` | 按目标值修改（自动备份 + 死手开关，失败自动回滚） |
| `claude-env.ps1 -Restore` | 从最近备份逐项还原 |
| `-Browsers "1,3"` / `all` | 指定要改语言的浏览器（不填则交互选择） |

### Clash 守护脚本（claude-guardian.ps1）

| 命令 | 作用 |
|---|---|
| `-Check` | 只体检，不改任何东西 |
| `-Apply` | 体检 + 自动补齐（拉取最新分流规则并集合并） |
| `-UpdateRules` | 只拉取并应用最新规则 |
| `-Rollback` | 回到最近一次快照 |
| `-Init` | 重新探测环境，重写 `guardian.config.json` |
| `-Setup` | 注册/修复计划任务与启动器 |
| `-Migrate` | 把增强配置装进新的 Clash Verge 并绑定当前订阅 |

### 安全变更包装器（safe-apply.ps1）

任何会动网络的脚本都应该用它包一层：

```powershell
.\safe-apply.ps1 -Name "改名" -Files a.yaml,b.json `
    -ApplyCommand "powershell -File apply.ps1" `
    -VerifyCommand "powershell -File verify.ps1" `
    -TimeoutSec 90
```

验证连续失败或超时 → 独立看门狗进程自动还原文件并执行恢复命令。

## 15 项体检

Clash 模式 · 出口组 · 核心域名覆盖 · 规则在线更新 · DNS 上游 · DNS 策略 · DNS 过滤器 · 坐标服务 · IPv6 禁用 · 时区 · 语言列表 · Claude 出口 · 守护任务 ×3 · 桌面端安装

每次运行都会尝试从 [ip.net.coffee/claude/site.html](https://ip.net.coffee/claude/site.html) 拉最新规则，**并集合并**（网站规则优先 + 保留本地独有规则），拉取失败则保留现有规则。

---

## 目录结构

```
.
├── 一键检测修复.cmd                 双击入口（自动提权）
├── guardian.config.example.json    配置模板（真配置不提交）
├── 01-scripts/
│   ├── claude-env.ps1              系统环境脚本（时区/语言/IPv6/浏览器）
│   ├── claude-env-browser.ps1      浏览器语言读写与校验
│   ├── safe-apply.ps1              安全变更包装器（死手开关）
│   ├── safe-rollback-watchdog.ps1  独立回滚看门狗
│   ├── claude-guardian.ps1         主脚本：检测/修复/回滚/迁移/注册
│   ├── guardian-boot.ps1           开机静默自检
│   ├── claude-guard-v5.ps1         出口守护（1 秒级）
│   ├── claude-ws-watch.mjs         实时通道（订阅 mihomo WebSocket）
│   ├── ws-config.mjs               实时通道配置读取
│   ├── claude-guard-watchdog.ps1   看门狗（心跳超时自动拉起）
│   ├── dns-drop-rr.py              DNS 过滤器（需 Python）
│   └── geo-provider.py             坐标服务（需 Python）
├── 02-browser/
│   ├── enhancements/               Clash 增强配置（Merge/Rules/Groups）
│   ├── firefox-user.js             Firefox 隐私与字体加固
│   ├── chrome-policies.reg         Chrome 企业策略
│   └── chrome-font-spoof/          字体指纹伪装扩展
├── 03-server/
│   ├── update-ai-whitelist.py      线路机 AI 白名单自动更新（systemd timer）
│   └── landing-ai-only.sh          落地侧 AI-only 白名单脚本
└── 04-docs/
    ├── 订阅配置说明.md             ★ 订阅要写什么（AI-UK/规则/DNS）
    ├── 经验总纲.md                 判定原理、踩坑记录、维护手册
    └── 迁移指南.md                 换电脑的完整步骤
```

---

## 注意事项

- **别用全局模式**。`global` 会让所有规则失效，守护会自动改回 `rule`，但最好一开始就别切。
- **维护前先停守护**，否则切节点/改 DNS 会被判为故障并封杀 Claude：
  ```powershell
  Disable-ScheduledTask -TaskName ClaudeGuard, ClaudeWsWatch
  # 维护完
  Enable-ScheduledTask -TaskName ClaudeGuard, ClaudeWsWatch
  ```
- **`guardian.config.json` 含控制器密钥**，已加入 `.gitignore`，不要提交。
- 本工具只做**本机流量治理**，不解决账号本身的问题（注册地、支付方式、登录跳跃等）。

---

## 免责声明

本项目仅供学习与个人网络环境管理使用。请遵守 Anthropic 的服务条款与所在地区法律法规。作者不对使用后果承担任何责任。

## License

MIT
