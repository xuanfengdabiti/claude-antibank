# Claude 防封 · 经验总纲

> 定稿：2026-11-20 ｜ 机器：Windows 11 IoT LTSC（Administrator）
> 所有结论都来自这台机器上的实测，不是网上抄的。

---

## 一、先搞清楚：Claude 到底看什么

按可靠性从高到低：

| 层级 | 信号 | 可控性 |
|---|---|---|
| **硬判据** | 出口 IP 的归属国 / 类型（住宅 vs 机房）/ 信誉 | 可控（选节点） |
| **硬判据** | 账号本身：注册地、支付方式、手机号、登录跳跃 | 半可控 |
| **强信号** | 系统时区、系统语言/区域 | 完全可控 |
| **中信号** | DNS 解析器所在国、IPv6 是否暴露、WebRTC | 可控 |
| **弱信号** | 浏览器字体、UA、Emoji 渲染、屏幕分辨率、插件数 | 部分可控 |
| **噪音** | 各种"泄漏检测网站"的分数 | 不必追 |

**注意**：那个流传的"隐写标记"（把 `Today's` 的撇号换成别的 Unicode、把日期 `-` 换成 `/`）触发条件是 **系统时区属中国 + 使用非官方中转**。我们两条都不满足（时区 Europe/London，走官方 API），所以不会被打标。

---

## 二、这台机器的最终形态

### 出口

```
Claude / Anthropic 域名 → AI-UK 组 → YG-personal-UK → 81.128.197.148（BT 住宅 · 伯明翰 · AS2856）
其它外网              → 落云组 → REALITY-443-chenbo → 82.139.204.6（德国线路机）
国内站点              → DIRECT
Clash 模式            → rule（★ 绝不能是 global）
```

实测：`claude.ai/cdn-cgi/trace` → `ip=81.128.197.148 loc=GB`

### DNS

```
系统 DNS(127.0.0.1) → dns-drop-rr.py（丢弃 SVCB/HTTPS 查询）
                    → mihomo 127.0.0.1:1053（fake-ip）
                    → https://1.1.1.1/dns-query#AI-UK（英国出口解析）
```

实测解析器：`104.22.203.42 / United Kingdom · Cloudflare`

**为什么全走英国**：试过 4 种"国内走国内"的方案，全部导致国内站点打不开或解析到海外节点（详见第四节）。
唯一正解是再挂一个本地分流器（mosdns），目前没上。

### 系统

| 项 | 值 |
|---|---|
| 时区 | `Europe/London` |
| 区域格式 | `en-GB` |
| 系统区域 | `en-GB` |
| 语言列表 | **en-GB（可含 zh-Hans-CN，见第五节权衡）** |
| 代码页 | 850 |
| IPv6 | 网卡全解绑 + `DisabledComponents=0xFF` |
| 定位 | lfsvc 自动；策略 `DisableLocation=0`；ConsentStore=Allow |

### 浏览器

**Firefox「claude-uk」**（主要用它上 Claude 网页）
```js
font.system.whitelist = "Arial,Times New Roman,Courier New,Segoe UI,Calibri,Tahoma,Verdana,Consolas,
                         Sans UI,Sans UI Light,Sans UI Display,Song Serif,Song Serif Mono,
                         Hei Sans,Kai Script,Fang Serif,Deng Sans"
font.name-list.sans-serif.x-western = "Segoe UI,Sans UI,Song Serif"
geo.provider.network.url            = "http://127.0.0.1:8899/geolocate"
geo.provider.ms-windows-location    = false
media.peerconnection.enabled        = false
network.trr.mode                    = 5
network.http.http3.enable           = false
network.dns.native_https_rr.enabled = false
```
原理：白名单里放的是**改名的中文字体**（`Sans UI`=雅黑、`Song Serif`=宋体、`Hei Sans`=黑体…）。
页面脚本探测 `Microsoft YaHei` / `SimSun` 一律"不存在"→ 字体项 0 分；但屏幕渲染靠这些中性名字体，中文照常显示。

**Chrome**
```
策略：DnsOverHttpsMode=off · BuiltInDnsClientEnabled=0 · ApplicationLocaleValue=en-GB
     WebRtcIPHandlingPolicy=disable_non_proxied_udp
参数：--lang=en-GB --accept-lang=en-GB,en,en-US --disable-features=UseDnsHttpsSvcb --disable-quic
```

### Claude 桌面端

- 版本 0.14.10，官方签名（Anthropic, PBC）
- 所有 Anthropic 域名实测走 `YG-personal-UK > AI-UK` → GB
- 遥测（statsig / sentry / featuregates）→ AI-UK
- 静态资源（gstatic / chromewebstore）→ 德国节点，无身份影响
- `Cowork VM` 组件只在 MSIX 商店版里，exe 版没有（少一个虚拟网卡风险）

---

## 三、守护体系（防止"代理挂了用真实 IP"）

```
ClaudeGuard（开机启动 · SYSTEM · 隐藏窗口）—— v5
  每 1 秒：查 Clash 模式（必须 rule）+ 7897 端口
         ├─ 模式被切成 direct/global → 立刻自动改回 rule（实测 1 秒内）
         └─ 控制器/端口异常 → 计一次失败
  每 5 秒：查 TUN 网卡 Meta 是否存在（Clash 挂了会消失）
  每 15 秒：经代理请求 claude.ai/cdn-cgi/trace，要求 loc=GB
  连续 2 次不达标 → 封禁 claude.exe 出站 + 杀进程 + 关闭浏览器 Claude 标签页
  连续 4 次正常 → 解除封禁

ClaudeGuard-Watchdog（每分钟）
  心跳 >45s 未更新 → 重新拉起 ClaudeGuard
```

**进程级兜底**（写在 Clash 规则最前面，见 `05-tools\add-process-rule.py`）：
```
PROCESS-NAME,claude.exe,AI-UK
PROCESS-PATH,%USERPROFILE%\AppData\Local\AnthropicClaude\claude.exe,AI-UK
find-process-mode: strict
```
效果：**只要 Clash 处于规则模式，claude.exe 的所有流量都强制走 AI-UK**（实测 `rule=ProcessName`，连 sentry.io 这类非 Anthropic 域名也走英国），不依赖域名规则是否被订阅更新覆盖。

**为什么必须这么做**：Clash 是 TUN 模式，core 一挂，TUN 网卡消失，系统路由瞬间回落物理网卡 —— Claude 会拿真实 IP 直连。v5 把这个窗口从 20~40 秒压到 **1~2 秒**。

**为什么只杀 claude.exe 不杀浏览器**：v3 曾把 chrome/firefox 整只杀掉，太粗暴；v4 起改为只关闭标题含 Claude/claude.ai/anthropic 的标签页。

配套任务：`DNSDropRR`（丢弃 DNS Type 64/65）、`GeoProvider`（固定伯明翰坐标 127.0.0.1:8899）。

### 实时通道：`ClaudeWsWatch`（事件驱动）

轮询再快也有延迟，所以另外加了一条**事件驱动**通道：

```
node claude-ws-watch.mjs
   └─ 订阅 ws://127.0.0.1:9097/connections（mihomo 的 WebSocket，约 1 条/秒推送）
      扫描所有连接的 metadata.processPath == AnthropicClaude\claude.exe
      只要出现 chains 里不含 AI-UK（例如 DIRECT / 别的节点）→ 立刻 netsh 封禁 + taskkill
```

**实测**：把 claude.exe 的进程规则临时改成 DIRECT 后，watcher 在下一个推送（约 1 秒）就打出
`10 claude conn(s) not via AI-UK: host=assets-proxy.anthropic.com chain="DIRECT" rule=ProcessName`
并执行封杀（dry 模式只记录）。

- 资源占用：一个常驻 node 进程 + 每秒解析一次几十 KB 的 JSON，CPU 基本为 0；
- 误判保护：`chains` 为空的快照直接跳过（Clash 重载瞬间会出现空链）；
- 自愈：用 `claude-ws-watch.cmd` 包了一层 `:loop`，node 退出 2 秒内自动重启（实测杀掉后 10 秒内已恢复）；
- 看门狗同时监控两个心跳：`claude-guard.heartbeat`（45s）与 `ws-watch.heartbeat`（30s）。

**三层防护的关系**：

| 层 | 延迟 | 抓什么 |
|---|---|---|
| ClaudeWsWatch（WS 事件） | **≈1 秒** | 连接链路的实时变化（走错出口/直连） |
| ClaudeGuard v5（1s 轮询） | ≈1~2 秒 | Clash 模式被改、端口关闭；模式自动改回 |
| ClaudeGuard v5（15s 深度） | ≤15 秒 | 出口 IP 国家不是 GB |

> 注意：因为守护会自动把模式改回 rule，**想临时用 global/direct 必须先停守护**，否则 1 秒内就被改回去。

---

## 四、踩坑清单（每一条都是真金白银换的）

| # | 尝试 | 结果 | 根因 |
|---|---|---|---|
| 1 | 全局 nameserver 换成英国 BT DNS | 国内站点解析到海外节点，慢/打不开 | 所有域名从英国解析，失去 CN 优化 |
| 2 | 加 `#DIRECT` 让国内 DoH 直连 | 国内 DNS 全废 | 这条线路对 DoH 直连不友好 |
| 3 | `respect-rules: true` + 直连规则 | 全盘断网 | mihomo 解析 DoH 域名时绕回自己的 TUN，死循环 |
| 4 | `geosite:cn` 分流 + 关 `tun.dns-hijack` | 国内域名全 000 | 关掉 hijack 后 mihomo 的 UDP DNS 无人应答 |
| 5 | `geosite:cn` 分流（保留 hijack） | 国内域名 HTTP 500 | mihomo 直连国内 DoH 拿不到答案 |
| 6 | 把落云组也切到英国节点（全流量走英国） | 节点被压垮，全站 TLS 握手失败 | 那条 BT 家宽扛不住全量流量 |
| 7 | 系统级改名中文字体 | 开始菜单/输入法变方块 | Windows 字体回退链断裂，需 reg 导入回滚 |
| 8 | 微软拼音注册到 en-GB | 不激活 | 微软拼音 TSF 校验语言；**小狼毫可以** |
| 9 | Chrome `--load-extension` 加载扩展 | 被忽略 | Chrome 137+ 移除该开关 |
| 10 | 扩展里用 `@font-face` 把中文字体指向不存在字体 | 导致方框乱码（hex tofu） | 定义了的 face 没有字形时 Chrome 渲染成十六进制方块；该段已删 |
| 11 | **Clash 切到 global 模式** | 所有规则失效，claude.ai 走德国 → 守护判失败 → 反复杀浏览器 | 全局模式下 MATCH 规则都不生效 |

---

## 五、权衡：中文输入 vs 检测分数（已解决）

| 语言列表 | 检测分（本地 Go 检查器 region_exposure） | 中文输入 |
|---|---|---|
| 仅 `en-GB` + 小狼毫（挂在 en-GB 下） | **0** | 能打，但输入法可能失焦 |
| `en-GB` + `zh-Hans-CN`（小狼毫挂在 zh-CN 下） | **65** | 能打，绑定稳定 |
| **`en-GB` + `zh-Hant-HK`（小狼毫挂在 zh-HK 下）** ✅ 当前 | **0** | **能打，绑定稳定** |

**关键发现**：那个本地检查器的 `containsMainlandLocale` 只认 `zh-cn / zh-hans / simplified / chs` 这些标记，
**不认 `zh-hant-hk`**。所以用「繁体中文(香港)」这个语言标签挂小狼毫，既拿到了原生中文语言绑定（输入法不再丢焦点），
又不会被打上大陆标记 —— 这是两全的解法。

输出仍是简体：Rime 的 schema 是 `luna_pinyin_simp`（朙月拼音·简化字），跟 Windows 语言标签无关。

> 补充：输入法"失焦"的真正元凶其实是 **msrdc（WSL 的 RemoteApp 窗口每 12~23 秒抢一次前台）+ `ForegroundLockTimeout=0`**，
> 跟语言标签没直接关系。`.wslconfig` 里 `guiApplications=false` + `ForegroundLockTimeout=200000` 才是根治。

回滚到 `zh-Hans-CN`：
```powershell
$l = New-WinUserLanguageList en-GB; $l.Add('zh-Hans-CN'); Set-WinUserLanguageList $l -Force
```

---

## 六、不可控项（别浪费时间）

1. **ipfinal 的"匿名网络 · 代理标记被部分数据源命中"** —— BT 段里有大量转售 IP，某些库会误标；四个主流库（ipinfo/ipwho/ipapi/iplocation）都判它是英国 BT ISP，换 IP 也去不掉。
2. **DNS 泄漏检测页那 20 个 Cloudflare IP** —— 是 anycast 地址被该站的 IP 库标成 US/DE，实际 EDNS 实测出口在英国。
3. **Emoji 渲染 +2 分** —— UA 推断操作系统，Windows 最低就是 +2，任何真机都压不到 0。
4. **`🇬🇧 ISP-UK-BT-Chen` 节点名不副实** —— 实际是法兰克福机房（AS979 NetLab Global），别用。

---

## 七、日常维护

```powershell
# 五秒自查
curl.exe -s -x http://127.0.0.1:7897 https://claude.ai/cdn-cgi/trace      # 要 loc=GB
curl.exe -s -x http://127.0.0.1:7897 https://edns.ip-api.com/json         # dns.geo 要 UK
curl.exe -6 -sS --max-time 5 https://ipv6.icanhazip.com                   # 要报错
Get-Content <INSTALL_DIR>\logs\claude-guard.heartbeat                 # 45 秒内

# 任务状态
Get-ScheduledTask -TaskName 'ClaudeGuard*','DNSDropRR','GeoProvider' | Select TaskName,State

# 守护日志
Get-Content <INSTALL_DIR>\logs\claude-guard.log -Tail 30

# 维护前必停（否则切节点/改 DNS 会被判失败并封杀）
Disable-ScheduledTask -TaskName ClaudeGuard; Disable-ScheduledTask -TaskName ClaudeGuard-Watchdog
# 维护后
Enable-ScheduledTask -TaskName ClaudeGuard; Enable-ScheduledTask -TaskName ClaudeGuard-Watchdog
```

**切节点的铁律**：永远用 Clash Verge 的「规则模式」，绝不用「全局」。全局模式下 36 条 AI-UK 规则全部失效。

---

## 八、实测数据存档

| 检测点 | 结果 |
|---|---|
| `claude.ai/cdn-cgi/trace` | `81.128.197.148 / GB` |
| EDNS 解析器 | `Cloudflare · United Kingdom` |
| fuck-claude.app | 2/100（Emoji +2，其余 0） |
| claude-tester-six | 3/100 |
| 本地 Go 检查器 | region 0（仅 en-GB）／65（含 zh-Hans-CN）；compatibility 100／59 |
| ip.net.coffee | 出口 GB，DNS GB |
| ipfinal | 可用，1 项告警（IP 库误标） |
