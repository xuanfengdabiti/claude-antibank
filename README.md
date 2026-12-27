# Claude 防封环境工具（Windows 客户端 + Linux 命令行版）

> 跨平台 Claude 防封环境一键配置与回滚：跟随 Clash `Claude` 分组的出口国家（GB / US）自动生成一致的地区身份（时区 / 语言 / 字体 / 浏览器策略 / DNS 防泄漏对齐 / IPv6 可选），带在线授权、只读预检、变更预览、事务快照与失败自动回滚。

## 目录结构

```
├─ windows-client\          Windows 桌面客户端（tkinter GUI + CLI，PyInstaller 打包）
│  ├─ client\               预检 / 地区模板 / 系统设置 / 字体克隆 / Chrome 策略 / DNS 防泄漏对齐 / 授权 / 事务引擎 / GUI
│  ├─ server\               授权服务器（激活码签发、Ed25519 许可证、设备绑定、管理 CLI）
│  ├─ scripts\              setup.ps1（第 1 步先建系统还原点）/ restore-point.ps1 / check.ps1 + guard\（实时守护、计划任务安装/卸载/解封）
│  ├─ chrome-extension\     随客户端分发的浏览器扩展源码（crx 已打包）
│  ├─ tests\                单元测试
│  ├─ build.ps1 / run_dev.ps1 / license_admin.ps1 / _venv.ps1
│  └─ README.md             构建 / 授权 / 扩展打包 / 实时守护 / 故障排查
├─ linux-client\            Linux 命令行版 cec（纯 Python 3 + bash 脚本，无需打包）
│  ├─ cec_linux\            地区模板 / Clash 预检 / 时区语言 / IPv6 / 字体克隆 / Chrome&Firefox 策略 / 授权 / 事务引擎 / 日志 / 诊断
│  ├─ scripts\              install.sh / uninstall.sh / check.sh + guard\（守护脚本与 systemd 单元）
│  ├─ tests\                单元测试（78 个）
│  └─ README.md             用法 / apply 改什么 / 回滚 / 日志与诊断 / 守护 / 故障排查
└─ docs\
   └─ 跨平台防封环境改造指导.md   设计手册（信号模型 / 六条不变量 / 三平台适配 / 验收 / 回滚）
```

## 快速开始

### Windows

```powershell
cd windows-client
powershell -ExecutionPolicy Bypass -File .\run_dev.ps1 --preflight
powershell -ExecutionPolicy Bypass -File .\run_dev.ps1 --apply      # 免授权直接应用（自动 UAC）
powershell -ExecutionPolicy Bypass -File .\run_dev.ps1            # 打开 GUI（只填授权码 + 登录；requireLicense=false 时无需登录）
powershell -ExecutionPolicy Bypass -File .\build.ps1              # 重新打包 dist\ClaudeEnvClient\ClaudeEnvClient.exe

# 免授权一键脚本 + 实时守护（Windows 事件驱动，语义同 Linux cec watch）
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1        # 先建系统还原点（失败即中止）→装依赖→自检→预检→应用→体检
powershell -ExecutionPolicy Bypass -File scripts\restore-point.ps1 -Check   # 检查系统还原是否可用
powershell -ExecutionPolicy Bypass -File scripts\restore-point.ps1 -Restore latest   # 还原到最新还原点（会重启）
powershell -ExecutionPolicy Bypass -File scripts\check.ps1        # 客户端 + DNS 防泄漏 + 最近还原点 + 守护体检
powershell -ExecutionPolicy Bypass -File .\run_dev.ps1 --dns-check   # 只读检查 Clash DNS 防泄漏对齐与实际解析
powershell -ExecutionPolicy Bypass -File scripts\guard\install-guard.ps1   # 安装计划任务守护（管理员）
powershell -ExecutionPolicy Bypass -File scripts\guard\unblock-guard.ps1   # 一键解封（管理员）

# 生成发给别人电脑用的一次性脚本（内嵌客户端，先建还原点，跑完自动销毁）
$py = "$env:LOCALAPPDATA\ClaudeEnvClientBuild\venv\Scripts\python.exe"; & $py tools\build_onetime.py
# 产物：dist-onetime\ClaudeEnvClient-OneTime.ps1
```

> GUI 授权区只有「授权码 + 登录」，授权服务器地址内置（`https://new.chenbo.cc:18443`），用户级配置不能覆盖；输入框默认掩码，可点「显示」查看，登录后自动清空并清理剪贴板。

### Linux

```bash
cd linux-client
chmod +x cec-linux scripts/*.sh scripts/guard/*.sh
bash scripts/setup.sh                     # 一键防封：安装→对齐 Clash→apply→体检（不涉及授权）
sudo bash scripts/setup.sh --system       # 系统级 + systemd 守护
cec self-test && cec preflight && cec plan
sudo cec align && sudo cec apply          # 也可分开执行；apply 默认先对齐 Clash
cec diagnose                              # 出错时先跑这个，生成 diagnose-*.txt 发给开发者
bash scripts/check.sh --country GB        # 一键体检
```

## 授权服务器

- 客户端内置生产地址：`https://new.chenbo.cc:18443`（HTTPS；仅本机调试允许 `http://127.0.0.1`）
- 服务端代码在 `windows-client/server/`：`license_core.py`（PBKDF2 激活码、Ed25519 签发、SQLite）、`server.py`（HTTP 接口）、`manage.py`（issue / list / revoke）
- 接口：`POST /v1/activate`、`POST /v1/refresh`、`POST /v1/deactivate`、`GET /v1/health`
- 客户端只保存签名许可证与 refresh token（Windows 用 DPAPI，Linux 用 0600 文件），不保存授权码；24h 复查 + 168h 离线宽限

## 文档

- Windows 客户端详细说明：`windows-client/README.md`
- Linux 命令行版详细说明：`linux-client/README.md`
- 环境改造原理与验收：`docs/跨平台防封环境改造指导.md`

## 测试

```bash
# Linux CLI
cd linux-client && python3 -m unittest discover -s tests -v
# Windows 客户端
cd windows-client && python -m unittest discover -s tests -v
```
