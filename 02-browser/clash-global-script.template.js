// 全局扩展脚本模板 —— 由 deploy-ai.ps1 渲染后写入 Clash Verge
// 占位符由 deploy-ai.ps1 渲染：代理数组 / 组名 / 组成员
function main(config, profileName) {
  const NODES = __NODES_JSON__;
  const GROUP = '__GROUP_NAME__';
  const MEMBERS = __GROUP_MEMBERS_JSON__;
  const DNS_TAG = '#' + GROUP;

  // ---------- 1) 代理 ----------
  config.proxies = config.proxies || [];
  NODES.forEach(n => {
    if (!config.proxies.some(p => p.name === n.name)) config.proxies.unshift(n);
  });

  // ---------- 2) AI 组 ----------
  config['proxy-groups'] = config['proxy-groups'] || [];
  let g = config['proxy-groups'].find(x => x.name === GROUP);
  if (!g) {
    config['proxy-groups'].unshift({ name: GROUP, type: 'select', proxies: MEMBERS.slice() });
  } else {
    g.type = 'select';
    g.proxies = g.proxies || [];
    MEMBERS.forEach(m => { if (!g.proxies.includes(m)) g.proxies.push(m); });
  }

  // ---------- 3) AI 规则 ----------
  const aiRules = [
    'PROCESS-NAME,claude.exe,' + GROUP,
    'PROCESS-PATH-REGEX,(?i)\\\\AnthropicClaude\\\\claude\\.exe$,' + GROUP,
    'DOMAIN-SUFFIX,anthropic.com,' + GROUP,
    'DOMAIN-SUFFIX,claude.ai,' + GROUP,
    'DOMAIN-SUFFIX,claude.com,' + GROUP,
    'DOMAIN-SUFFIX,clau.de,' + GROUP,
    'DOMAIN-SUFFIX,claudemcpclient.com,' + GROUP,
    'DOMAIN-SUFFIX,claudemcpcontent.com,' + GROUP,
    'DOMAIN-SUFFIX,claudeusercontent.com,' + GROUP,
    'DOMAIN,servd-anthropic-website.b-cdn.net,' + GROUP,
    'DOMAIN,anthropic.com.cdn.cloudflare.net,' + GROUP,
    'DOMAIN,anthropic.auth0.com,' + GROUP,
    'DOMAIN,anthropic-com.ghost.io,' + GROUP,
    'DOMAIN-SUFFIX,sentry.io,' + GROUP,
    'DOMAIN-SUFFIX,statsigapi.net,' + GROUP,
    'DOMAIN,browser-intake-us5-datadoghq.com,' + GROUP,
    'DOMAIN-KEYWORD,datadog,' + GROUP,
    'DOMAIN-KEYWORD,sift,' + GROUP,
    'DOMAIN-SUFFIX,intercom.io,' + GROUP,
    'DOMAIN-SUFFIX,intercomcdn.com,' + GROUP,
    'DOMAIN,cdn.usefathom.com,' + GROUP,
    'IP-CIDR,160.79.104.0/21,' + GROUP + ',no-resolve',
    'IP-ASN,399358,' + GROUP + ',no-resolve',
    'DOMAIN-SUFFIX,statsig.com,' + GROUP,
    'DOMAIN-KEYWORD,sentry,' + GROUP,
    'DOMAIN-SUFFIX,withpersona.com,' + GROUP,
    'DOMAIN-SUFFIX,frompersona.com,' + GROUP,
    'DOMAIN-SUFFIX,maps.googleapis.com,' + GROUP,
    'DOMAIN-SUFFIX,openai.com,' + GROUP,
    'DOMAIN-SUFFIX,chatgpt.com,' + GROUP,
    'DOMAIN-SUFFIX,oaistatic.com,' + GROUP,
    'DOMAIN-SUFFIX,oaiusercontent.com,' + GROUP,
    'DOMAIN-SUFFIX,sora.com,' + GROUP,
    'DOMAIN-SUFFIX,chat.com,' + GROUP,
    'DOMAIN-SUFFIX,featuregates.org,' + GROUP,
    'DOMAIN-SUFFIX,featureassets.org,' + GROUP,
    'DOMAIN-SUFFIX,chatgpt.livekit.cloud,' + GROUP,
    'IP-CIDR6,2607:6bc0::/32,' + GROUP + ',no-resolve'
  ];
  config.rules = (config.rules || []).filter(r => aiRules.indexOf(r) < 0 && !/,(' + GROUP + ')$/.test(r));
  config.rules = aiRules.concat(config.rules);

  // ---------- 4) DNS ----------
  const dns = config.dns || {};
  dns.enable = true;
  dns.listen = '127.0.0.1:1053';
  dns.ipv6 = false;
  dns['prefer-h3'] = false;
  dns['respect-rules'] = false;
  dns['default-nameserver'] = ['223.5.5.5', '119.29.29.29'];
  dns['proxy-server-nameserver'] = ['223.5.5.5', '119.29.29.29'];
  dns.nameserver = ['https://1.1.1.1/dns-query' + DNS_TAG];
  const policy = dns['nameserver-policy'] || {};
  ['+.openai.com','+.chatgpt.com','+.oaistatic.com','+.oaiusercontent.com','+.sora.com','+.chat.com','+.openai.org','+.anthropic.com','+.claude.ai','+.claudeusercontent.com','+.clau.de','+.statsig.com','+.statsigapi.net','+.featuregates.org','+.featureassets.org','+.chatgpt.livekit.cloud']
    .forEach(d => { policy[d] = ['https://1.1.1.1/dns-query' + DNS_TAG]; });
  policy['geosite:cn'] = ['system'];
  dns['nameserver-policy'] = policy;
  config.dns = dns;

  // ---------- 5) 其它 ----------
  config['find-process-mode'] = 'strict';
  config.mode = 'rule';
  if (!config.profile) config.profile = {};
  config.profile['store-selected'] = true;

  return config;
}
