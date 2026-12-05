#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""update-ai-whitelist.py —— 自动更新线路机 in-yg-personal 的 AI 白名单

数据源：https://ip.net.coffee/claude/site.html
策略：  合并（本地基线 ∪ 网站最新），只增不减，避免网站改版导致 Claude 断供
流程：  抓取 → 解析 → 对比 → 有变化才写库并重启 x-ui（失败自动回滚）
日志：  /var/log/ai-whitelist.log
"""
import json, os, re, shutil, sqlite3, subprocess, sys, time, urllib.request

DB = "/etc/x-ui/x-ui.db"
CFG = "/usr/local/x-ui/bin/config.json"
BACKUP_DIR = "/root/x-ui-backup"
LOG = "/var/log/ai-whitelist.log"
URL = "https://ip.net.coffee/claude/site.html"
INBOUND_TAG = "in-yg-personal"
OUTBOUND = "landing-uk"

# 本地基线：网站没列全 / 改版时兜底
BASELINE_DOMAINS = [
    "domain:anthropic.com", "domain:claude.ai", "domain:claude.com", "domain:clau.de",
    "domain:claudemcpclient.com", "domain:claudemcpcontent.com", "domain:claudeusercontent.com",
    "domain:anthropic.auth0.com", "domain:anthropic-com.ghost.io",
    "domain:anthropic.com.cdn.cloudflare.net", "domain:servd-anthropic-website.b-cdn.net",
    "domain:sentry.io", "domain:statsigapi.net", "domain:browser-intake-us5-datadoghq.com",
    "keyword:datadog", "keyword:sentry", "keyword:sift",
    "domain:intercom.io", "domain:intercomcdn.com", "domain:cdn.usefathom.com",
    "domain:withpersona.com", "domain:frompersona.com", "domain:maps.googleapis.com",
    "domain:openai.com", "domain:chatgpt.com", "domain:oaistatic.com", "domain:oaiusercontent.com",
]
BASELINE_IPS = ["160.79.104.0/21"]


def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    print(line)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def fetch(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 whitelist-updater"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "ignore")


def parse(html):
    """返回 (domains, ips)"""
    text = re.sub(r"(?s)<script.*?</script>", "", html)
    text = re.sub(r"(?s)<style.*?</style>", "", text)
    for tag in ("<br>", "<br/>", "<br />", "</p>", "</div>", "</li>", "</tr>", "</td>"):
        text = text.replace(tag, "\n")
    text = re.sub(r"<[^>]+>", "", text)
    text = (text.replace("&nbsp;", " ").replace("&amp;", "&")
                .replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"'))

    domains, ips = [], []

    # 1) 规则块：DOMAIN-SUFFIX,x / DOMAIN,x / DOMAIN-KEYWORD,x / IP-CIDR,x
    for line in text.splitlines():
        t = line.strip()
        m = re.match(r"^(DOMAIN-SUFFIX|DOMAIN|DOMAIN-KEYWORD|IP-CIDR6?)\s*,\s*([^,\s]+)", t)
        if not m:
            continue
        kind, val = m.group(1), m.group(2).strip('"\'`')
        if kind == "DOMAIN-SUFFIX":
            domains.append("domain:" + val)
        elif kind == "DOMAIN":
            domains.append("full:" + val)
        elif kind == "DOMAIN-KEYWORD":
            domains.append("keyword:" + val)
        elif kind in ("IP-CIDR", "IP-CIDR6"):
            ips.append(val)

    # 2) 表格里的裸域名（KYC 等小节可能没写进规则块）
    dom_re = re.compile(r"\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}\b")
    for line in text.splitlines():
        t = line.strip().strip('"\'`')
        if not t or len(t) > 60 or " " in t:
            continue
        if dom_re.fullmatch(t):
            domains.append("domain:" + t)

    # 去重保序
    def uniq(seq):
        seen, out = set(), []
        for x in seq:
            if x not in seen:
                seen.add(x)
                out.append(x)
        return out

    return uniq(domains), uniq(ips)


def load_template():
    con = sqlite3.connect(DB)
    rows = dict(con.execute("select key,value from settings"))
    con.close()
    return json.loads(rows["xrayTemplateConfig"])


def build_rules(tpl, domains, ips):
    rt = tpl.setdefault("routing", {})
    rt["domainStrategy"] = "AsIs"
    rules = rt.get("rules", [])

    allow_dom = {"type": "field", "ruleTag": "ai-allow-dom", "inboundTag": [INBOUND_TAG],
                 "domain": domains, "outboundTag": OUTBOUND}
    allow_ip = {"type": "field", "ruleTag": "ai-allow-ip", "inboundTag": [INBOUND_TAG],
                "ip": ips, "outboundTag": OUTBOUND}
    deny = {"type": "field", "ruleTag": "ai-deny", "inboundTag": [INBOUND_TAG],
            "outboundTag": "blocked"}

    # 去掉上一版由本脚本管理的三条（按 ruleTag 或按结构识别）
    kept = []
    for r in rules:
        if r.get("ruleTag") in ("ai-allow-dom", "ai-allow-ip", "ai-deny"):
            continue
        if r.get("inboundTag") == [INBOUND_TAG]:
            continue
        kept.append(r)

    rt["rules"] = [allow_dom, allow_ip] + kept + [deny]
    return rt["rules"]


def health_ok():
    r = subprocess.run(["systemctl", "is-active", "--quiet", "x-ui"])
    if r.returncode != 0:
        return False
    out = subprocess.run(["ss", "-lnt"], capture_output=True, text=True).stdout
    return ":2087" in out and ":443" in out


def main():
    try:
        html = fetch(URL)
    except Exception as e:
        log("抓取失败，保留现有白名单: %s" % e)
        return 0

    web_dom, web_ip = parse(html)
    if len(web_dom) < 5:
        log("解析结果过少(%d)，疑似页面改版，保留现有白名单" % len(web_dom))
        return 0

    domains = list(dict.fromkeys(BASELINE_DOMAINS + web_dom))
    ips = list(dict.fromkeys(BASELINE_IPS + web_ip))

    tpl = load_template()
    old = json.dumps((tpl.get("routing") or {}).get("rules", []), sort_keys=True, ensure_ascii=False)
    build_rules(tpl, domains, ips)
    new = json.dumps(tpl["routing"]["rules"], sort_keys=True, ensure_ascii=False)

    if old == new:
        log("无变化（domain=%d ip=%d）" % (len(domains), len(ips)))
        return 0

    os.makedirs(BACKUP_DIR, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S")
    bk = os.path.join(BACKUP_DIR, ts)
    os.makedirs(bk, exist_ok=True)
    shutil.copy2(DB, os.path.join(bk, "x-ui.db"))
    if os.path.exists(CFG):
        shutil.copy2(CFG, os.path.join(bk, "config.json"))

    con = sqlite3.connect(DB)
    con.execute("update settings set value=? where key='xrayTemplateConfig'",
                (json.dumps(tpl, ensure_ascii=False),))
    con.commit()
    con.close()

    log("白名单已更新：domain=%d ip=%d（新增 %d 条），重启 x-ui 生效"
        % (len(domains), len(ips), len(set(domains) - set(BASELINE_DOMAINS))))
    subprocess.run(["systemctl", "restart", "x-ui"], check=False)
    time.sleep(6)

    if not health_ok():
        log("!! 重启后服务异常，回滚")
        shutil.copy2(os.path.join(bk, "x-ui.db"), DB)
        if os.path.exists(os.path.join(bk, "config.json")):
            shutil.copy2(os.path.join(bk, "config.json"), CFG)
        subprocess.run(["systemctl", "restart", "x-ui"], check=False)
        time.sleep(5)
        log("回滚完成，x-ui=%s" % subprocess.run(
            ["systemctl", "is-active", "x-ui"], capture_output=True, text=True).stdout.strip())
        return 1

    log("更新完成，服务正常")
    return 0


if __name__ == "__main__":
    sys.exit(main())
