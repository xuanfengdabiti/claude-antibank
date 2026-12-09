# inject-ai-profile.py —— 把 AI 分组/规则/DNS 只注入到当前订阅的 profile 文件
# 用法：python inject-ai-profile.py --profile <yaml> --node <ai-node.json> [--builtin]
import io, sys, os, json, shutil, argparse

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '05-tools', 'pylibs'))
import yaml

BUILTIN = {
    "name": "YG-personal-UK", "type": "vless", "server": "82.139.204.6", "port": 2087,
    "uuid": "a6efa7f9-73ee-4e12-a9f6-69b2936b85f9", "encryption": "", "tls": True,
    "servername": "chenbo.cc", "flow": "xtls-rprx-vision", "client-fingerprint": "chrome",
    "network": "tcp",
    "reality-opts": {"public-key": "hSz970A2WEMw1wOsx9TSaNkJOVwELWnwjkfQ2ex4X3o",
                     "short-id": "8cf014d279397f29"},
}

AI_RULES = [
 "PROCESS-NAME,claude.exe,AI-UK",
 r"PROCESS-PATH-REGEX,(?i)\\AnthropicClaude\\claude\.exe$,AI-UK",
 "DOMAIN-SUFFIX,anthropic.com,AI-UK","DOMAIN-SUFFIX,claude.ai,AI-UK","DOMAIN-SUFFIX,claude.com,AI-UK",
 "DOMAIN-SUFFIX,clau.de,AI-UK","DOMAIN-SUFFIX,claudemcpclient.com,AI-UK","DOMAIN-SUFFIX,claudemcpcontent.com,AI-UK",
 "DOMAIN-SUFFIX,claudeusercontent.com,AI-UK","DOMAIN,servd-anthropic-website.b-cdn.net,AI-UK",
 "DOMAIN,anthropic.com.cdn.cloudflare.net,AI-UK","DOMAIN,anthropic.auth0.com,AI-UK","DOMAIN,anthropic-com.ghost.io,AI-UK",
 "DOMAIN-SUFFIX,sentry.io,AI-UK","DOMAIN-SUFFIX,statsigapi.net,AI-UK","DOMAIN,browser-intake-us5-datadoghq.com,AI-UK",
 "DOMAIN-KEYWORD,datadog,AI-UK","DOMAIN-KEYWORD,sift,AI-UK","DOMAIN-SUFFIX,intercom.io,AI-UK","DOMAIN-SUFFIX,intercomcdn.com,AI-UK",
 "DOMAIN,cdn.usefathom.com,AI-UK","IP-CIDR,160.79.104.0/21,AI-UK,no-resolve","IP-ASN,399358,AI-UK,no-resolve",
 "DOMAIN-SUFFIX,statsig.com,AI-UK","DOMAIN-KEYWORD,sentry,AI-UK","DOMAIN-SUFFIX,withpersona.com,AI-UK","DOMAIN-SUFFIX,frompersona.com,AI-UK",
 "DOMAIN-SUFFIX,maps.googleapis.com,AI-UK","DOMAIN-SUFFIX,openai.com,AI-UK","DOMAIN-SUFFIX,chatgpt.com,AI-UK","DOMAIN-SUFFIX,oaistatic.com,AI-UK",
 "DOMAIN-SUFFIX,oaiusercontent.com,AI-UK","DOMAIN-SUFFIX,sora.com,AI-UK","DOMAIN-SUFFIX,chat.com,AI-UK","DOMAIN-SUFFIX,featuregates.org,AI-UK",
 "DOMAIN-SUFFIX,featureassets.org,AI-UK","DOMAIN-SUFFIX,chatgpt.livekit.cloud,AI-UK","IP-CIDR6,2607:6bc0::/32,AI-UK,no-resolve",
]

DIRECT_RULES = [
 "DOMAIN,novel.snssdk.com,PROXY",
 "DOMAIN-SUFFIX,235698.xyz,PROXY",
 "PROCESS-NAME,短剧播放器.exe,DIRECT",
 "PROCESS-PATH-REGEX,(?i)guo-v\\d.*\\\\短剧播放器\\.exe$,DIRECT",
 "DOMAIN-SUFFIX,snssdk.com,DIRECT",
 "DOMAIN-SUFFIX,fqnovel.com,DIRECT",
 "DOMAIN-SUFFIX,zijieapi.com,DIRECT",
 "DOMAIN-SUFFIX,pstatp.com,DIRECT",
 "DOMAIN-SUFFIX,bytedance.com,DIRECT",
 "DOMAIN-SUFFIX,douyin.com,DIRECT",
 "DOMAIN-SUFFIX,toutiao.com,DIRECT",
 "DOMAIN-SUFFIX,amemv.com,DIRECT",
 "DOMAIN-SUFFIX,ixigua.com,DIRECT",
]

AI_DOMAINS = ["+.openai.com","+.chatgpt.com","+.oaistatic.com","+.oaiusercontent.com","+.sora.com",
              "+.chat.com","+.openai.org","+.anthropic.com","+.claude.ai","+.claudeusercontent.com",
              "+.clau.de","+.statsig.com","+.statsigapi.net","+.featuregates.org","+.featureassets.org",
              "+.chatgpt.livekit.cloud"]

def build_node(cfg):
    nodes = []
    for n in (cfg or {}).get("nodes", []):
        if not n or n.get("server") in (None, "", "REPLACE_ME") or n.get("uuid") in (None, "", "REPLACE_ME"):
            continue
        node = {
            "name": n.get("name"), "type": n.get("type", "vless"), "server": n.get("server"),
            "port": int(n.get("port", 443)), "uuid": n.get("uuid"), "encryption": "", "tls": True,
            "servername": n.get("sni", ""), "flow": n.get("flow", ""),
            "client-fingerprint": n.get("clientFingerprint", "chrome"), "network": n.get("network", "tcp"),
        }
        rp = n.get("realityPublicKey")
        if rp and rp != "REPLACE_ME":
            ro = {"public-key": rp}
            if n.get("realityShortId"):
                ro["short-id"] = n["realityShortId"]
            node["reality-opts"] = ro
        nodes.append(node)
    return nodes

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    ap.add_argument("--node", default="")
    ap.add_argument("--builtin", action="store_true")
    ap.add_argument("--group", default="AI-UK")
    a = ap.parse_args()

    cfg = None
    if a.node and os.path.exists(a.node):
        cfg = json.load(io.open(a.node, encoding="utf-8-sig"))
    group = (cfg or {}).get("group") or a.group
    nodes = [] if a.builtin else build_node(cfg)
    if not nodes:
        nodes = [BUILTIN]

    prof = a.profile
    shutil.copyfile(prof, prof + ".bak-aiuk")
    d = yaml.safe_load(io.open(prof, encoding="utf-8")) or {}

    proxies = d.setdefault("proxies", [])
    for node in nodes:
        if not any(x.get("name") == node["name"] for x in proxies):
            proxies.insert(0, node)

    members = [n["name"] for n in nodes]
    groups = d.setdefault("proxy-groups", [])
    g = next((x for x in groups if x.get("name") == group), None)
    if g is None:
        groups.insert(0, {"name": group, "type": "select", "proxies": members})
    else:
        g.setdefault("proxies", [])
        for m in members:
            if m not in g["proxies"]:
                g["proxies"].insert(0, m)

    rules = d.setdefault("rules", [])
    all_rules = AI_RULES + DIRECT_RULES
    d["rules"] = all_rules + [r for r in rules if r not in all_rules]

    dns = d.setdefault("dns", {})
    dns["enable"] = True
    dns["listen"] = "127.0.0.1:1053"
    dns["ipv6"] = False
    dns["nameserver"] = ["https://1.1.1.1/dns-query#" + group]
    dns["default-nameserver"] = ["223.5.5.5", "119.29.29.29"]
    dns["proxy-server-nameserver"] = ["223.5.5.5", "119.29.29.29"]
    pol = dns.get("nameserver-policy") or {}
    for dom in AI_DOMAINS:
        pol[dom] = ["https://1.1.1.1/dns-query#" + group]
    pol["geosite:cn"] = ["system"]
    dns["nameserver-policy"] = pol

    yaml.safe_dump(d, io.open(prof, "w", encoding="utf-8"), allow_unicode=True, sort_keys=False)

    # 同步把覆盖规则写进该订阅绑定的 rules 增强模板（否则会被模板里的 hongguo 规则抢先）
    try:
        profiles_yaml = os.path.join(os.path.dirname(os.path.dirname(prof)), "profiles.yaml")
        if os.path.exists(profiles_yaml):
            uid = os.path.splitext(os.path.basename(prof))[0]
            pcfg = yaml.safe_load(io.open(profiles_yaml, encoding="utf-8")) or {}
            item = next((it for it in pcfg.get("items", []) if it.get("uid") == uid), None)
            rules_uid = ((item or {}).get("option") or {}).get("rules")
            if rules_uid:
                rf = os.path.join(os.path.dirname(prof), rules_uid + ".yaml")
                if os.path.exists(rf):
                    rd = yaml.safe_load(io.open(rf, encoding="utf-8")) or {}
                    pre = rd.get("prepend") or []
                    overrides = ["DOMAIN,novel.snssdk.com,PROXY", "DOMAIN-SUFFIX,235698.xyz,PROXY"]
                    pre = overrides + [x for x in pre if x not in overrides]
                    rd["prepend"] = pre
                    yaml.safe_dump(rd, io.open(rf, "w", encoding="utf-8"), allow_unicode=True, sort_keys=False)
    except Exception as e:
        pass

    print(json.dumps({"ok": True, "profile": prof, "group": group, "members": members}, ensure_ascii=False))

if __name__ == "__main__":
    main()
