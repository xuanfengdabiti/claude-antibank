// 全局扩展脚本：为任何订阅自动注入 AI-UK 组 / AI 规则 / DNS 分流
// 作用：换订阅、订阅更新、切换配置都不会丢失 AI 配置
function main(config, profileName) {
  const PROXY = 'YG-personal-UK';

  // ---------- 1) 代理 ----------
  config.proxies = config.proxies || [];
  if (!config.proxies.some(p => p.name === PROXY)) {
    config.proxies.unshift({
      name: PROXY,
      type: 'vless',
      server: '82.139.204.6',
      port: 2087,
      uuid: 'a6efa7f9-73ee-4e12-a9f6-69b2936b85f9',
      encryption: '',
      tls: true,
      servername: 'chenbo.cc',
      flow: 'xtls-rprx-vision',
      'client-fingerprint': 'chrome',
      'reality-opts': {
        'public-key': 'hSz970A2WEMw1wOsx9TSaNkJOVwELWnwjkfQ2ex4X3o',
        'short-id': '8cf014d279397f29'
      },
      network: 'tcp'
    });
  }

  // ---------- 2) AI-UK 组 ----------
  config['proxy-groups'] = config['proxy-groups'] || [];
  let g = config['proxy-groups'].find(x => x.name === 'AI-UK');
  if (!g) {
    config['proxy-groups'].unshift({ name: 'AI-UK', type: 'select', proxies: [PROXY] });
  } else {
    g.type = 'select';
    g.proxies = g.proxies || [];
    if (!g.proxies.includes(PROXY)) g.proxies.unshift(PROXY);
  }

  // ---------- 3) AI 规则（永远置顶，先删旧防重复） ----------
  const aiRules = [
    'PROCESS-NAME,claude.exe,AI-UK',
    'PROCESS-PATH-REGEX,(?i)\\\\AnthropicClaude\\\\claude\\.exe$,AI-UK',
    'DOMAIN-SUFFIX,anthropic.com,AI-UK',
    'DOMAIN-SUFFIX,claude.ai,AI-UK',
    'DOMAIN-SUFFIX,claude.com,AI-UK',
    'DOMAIN-SUFFIX,clau.de,AI-UK',
    'DOMAIN-SUFFIX,claudemcpclient.com,AI-UK',
    'DOMAIN-SUFFIX,claudemcpcontent.com,AI-UK',
    'DOMAIN-SUFFIX,claudeusercontent.com,AI-UK',
    'DOMAIN,servd-anthropic-website.b-cdn.net,AI-UK',
    'DOMAIN,anthropic.com.cdn.cloudflare.net,AI-UK',
    'DOMAIN,anthropic.auth0.com,AI-UK',
    'DOMAIN,anthropic-com.ghost.io,AI-UK',
    'DOMAIN-SUFFIX,sentry.io,AI-UK',
    'DOMAIN-SUFFIX,statsigapi.net,AI-UK',
    'DOMAIN,browser-intake-us5-datadoghq.com,AI-UK',
    'DOMAIN-KEYWORD,datadog,AI-UK',
    'DOMAIN-KEYWORD,sift,AI-UK',
    'DOMAIN-SUFFIX,intercom.io,AI-UK',
    'DOMAIN-SUFFIX,intercomcdn.com,AI-UK',
    'DOMAIN,cdn.usefathom.com,AI-UK',
    'IP-CIDR,160.79.104.0/21,AI-UK,no-resolve',
    'IP-ASN,399358,AI-UK,no-resolve',
    'DOMAIN-SUFFIX,statsig.com,AI-UK',
    'DOMAIN-KEYWORD,sentry,AI-UK',
    'DOMAIN-SUFFIX,withpersona.com,AI-UK',
    'DOMAIN-SUFFIX,frompersona.com,AI-UK',
    'DOMAIN-SUFFIX,maps.googleapis.com,AI-UK',
    'DOMAIN-SUFFIX,openai.com,AI-UK',
    'DOMAIN-SUFFIX,chatgpt.com,AI-UK',
    'DOMAIN-SUFFIX,oaistatic.com,AI-UK',
    'DOMAIN-SUFFIX,oaiusercontent.com,AI-UK',
    'DOMAIN-SUFFIX,sora.com,AI-UK',
    'DOMAIN-SUFFIX,chat.com,AI-UK',
    'DOMAIN-SUFFIX,featuregates.org,AI-UK',
    'DOMAIN-SUFFIX,featureassets.org,AI-UK',
    'DOMAIN-SUFFIX,chatgpt.livekit.cloud,AI-UK',
    'IP-CIDR6,2607:6bc0::/32,AI-UK,no-resolve'
  ];
  const keepRules = [
    'DOMAIN-KEYWORD,agagag,DIRECT',
    'PROCESS-NAME,ToDesk.exe,DIRECT',
    'PROCESS-NAME,todesk-mcp.exe,DIRECT',
    'PROCESS-NAME,CoreToolsMgrHelper.exe,DIRECT',
    'PROCESS-PATH-REGEX,(?i)\\\\ToDesk\\\\,DIRECT',
    'DOMAIN-SUFFIX,todesk.com,DIRECT',
    'DOMAIN-SUFFIX,todesk.cn,DIRECT',
    'DOMAIN-SUFFIX,todesk.net,DIRECT',
    'DOMAIN-SUFFIX,todesk.com.cn,DIRECT',
    'DOMAIN-KEYWORD,todesk,DIRECT',
    'DOMAIN-KEYWORD,wwwweb,DIRECT',
    'DOMAIN-KEYWORD,fqnovel,DIRECT',
    'DOMAIN-KEYWORD,kidamita,DIRECT'
  ];
  const all = aiRules.concat(keepRules);
  config.rules = (config.rules || []).filter(r => !all.includes(r));
  config.rules = all.concat(config.rules);

  // ---------- 4) DNS 分流 ----------
  const dns = config.dns || {};
  dns.enable = true;
  dns.listen = '127.0.0.1:1053';
  dns.ipv6 = false;
  dns['prefer-h3'] = false;
  dns['respect-rules'] = false;
  dns['default-nameserver'] = ['223.5.5.5', '119.29.29.29'];
  dns['proxy-server-nameserver'] = ['223.5.5.5', '119.29.29.29'];
  dns.nameserver = ['https://1.1.1.1/dns-query#AI-UK'];
  const policy = dns['nameserver-policy'] || {};
  const aiDomains = ['+.openai.com','+.chatgpt.com','+.oaistatic.com','+.oaiusercontent.com','+.sora.com','+.chat.com','+.openai.org','+.anthropic.com','+.claude.ai','+.claudeusercontent.com','+.clau.de','+.statsig.com','+.statsigapi.net','+.featuregates.org','+.featureassets.org','+.chatgpt.livekit.cloud'];
  aiDomains.forEach(d => { policy[d] = ['https://1.1.1.1/dns-query#AI-UK']; });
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
