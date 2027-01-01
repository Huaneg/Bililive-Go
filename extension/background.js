// BiliLive Cookie 自动同步 —— 后台 service worker
//
// 思路：
//   1) 监听标签页导航，一旦检测到访问 bilibili.com，就读取 Cookie 并推送到 bililive-go
//   2) 另外用 alarms 每 6 小时主动同步一次（即使这段时间没打开 B站）
//   3) 推送前先调 nav 接口校验登录态，避免把失效 Cookie 推过去
//
// 注意：
//   - MV3 的 service worker 会被浏览器休眠，事件监听会把它唤醒，所以监听要写在顶层
//   - 推送频率有节流（默认 3 分钟内不重复推同一个 Cookie），避免刷新页面就发一次请求

const DEFAULTS = {
  server: 'http://192.168.31.31:8080',
  autoSync: true,
  throttleSeconds: 180,
};

// 只同步这些字段：核心登录凭证 + 设备指纹 + 票据。
// 刻意不整包搬运——B站 Cookie 里有很多含引号/空格的字段（如 bmg_af_sc={"..."}），
// Go 的 http.Cookie 解析会丢弃它们甚至影响整串解析，保持干净更稳。
const WANTED = [
  'SESSDATA', 'bili_jct', 'DedeUserID', 'DedeUserID__ckMd5', 'sid',
  'buvid3', 'buvid4', 'buvid_fp', 'b_nut', '_uuid',
  'bili_ticket', 'bili_ticket_expires',
  'CURRENT_QUALITY', 'LIVE_BUVID', 'bsource',
];

// ---------------- 配置读写 ----------------

async function getConfig() {
  const stored = await chrome.storage.local.get(['server', 'autoSync', 'throttleSeconds']);
  return {
    server: stored.server || DEFAULTS.server,
    autoSync: stored.autoSync !== undefined ? stored.autoSync : DEFAULTS.autoSync,
    throttleSeconds: stored.throttleSeconds || DEFAULTS.throttleSeconds,
  };
}

async function setStatus(patch) {
  const prev = (await chrome.storage.local.get('status')).status || {};
  const status = { ...prev, ...patch };
  await chrome.storage.local.set({ status });
  return status;
}

async function getStatus() {
  return (await chrome.storage.local.get('status')).status || {};
}

// ---------------- Cookie 读取与拼装 ----------------

async function readBiliCookies() {
  // 多路读取再合并，避免漏字段：
  //   - domain 参数命中 .bilibili.com 及子域
  //   - url 参数能拿到具体子域下发的 Cookie（如 live.bilibili.com）
  const seen = new Map();
  const queries = [
    { domain: 'bilibili.com' },
    { domain: '.bilibili.com' },
    { url: 'https://www.bilibili.com' },
    { url: 'https://live.bilibili.com' },
    { url: 'https://api.bilibili.com' },
  ];
  for (const q of queries) {
    try {
      const list = await chrome.cookies.getAll(q);
      for (const c of list) {
        if (!c || !c.name) continue;
        // 同名 Cookie 优先保留 domain 更精确 / 更新的那个
        const prev = seen.get(c.name);
        if (!prev || (c.domain || '').length > (prev.domain || '').length) {
          seen.set(c.name, c);
        }
      }
    } catch (_) { }
  }

  const kv = {};
  for (const [name, c] of seen) {
    if (c.value === undefined || c.value === null) continue;
    // 跳过会干扰 Go 端解析的脏值
    if (c.value.includes('"') || c.value.includes('\n')) continue;
    kv[name] = c.value;
  }

  const parts = [];
  for (const k of WANTED) {
    if (kv[k] !== undefined) parts.push(`${k}=${kv[k]}`);
  }
  // 兜底带上其它短小干净的字段（有些设备指纹字段名不固定）
  for (const [k, v] of Object.entries(kv)) {
    if (WANTED.includes(k)) continue;
    if (v.length <= 200) parts.push(`${k}=${v}`);
  }
  return { cookieStr: parts.join('; '), count: Object.keys(kv).length, raw: kv };
}

// 解析 SESSDATA 里编码的过期时间（第 2 段是 unix 秒）
function parseSessExp(sessdata) {
  if (!sessdata) return null;
  const segs = sessdata.split('%2C');
  if (segs.length < 2) return null;
  const ts = parseInt(segs[1], 10);
  if (!ts || Number.isNaN(ts)) return null;
  return ts * 1000;
}

// ---------------- 校验与推送 ----------------

// 浏览器端校验：credentials:'include' 让浏览器带上自己的 Cookie。
// 仅作为「本地兜底判断」——浏览器 fetch 无法手动设置 Cookie 头，
// 真正可靠的校验是推送后让**程序服务端**代发请求（见 verifyByServer）。
async function verifyLogin() {
  try {
    const resp = await fetch('https://api.bilibili.com/x/web-interface/nav', {
      credentials: 'include',
      cache: 'no-store',
    });
    const data = await resp.json();
    if (data.code !== 0) {
      return { ok: false, reason: data.message || `code=${data.code}` };
    }
    const d = data.data || {};
    if (!d.isLogin) return { ok: false, reason: '未登录' };
    return { ok: true, uname: d.uname, vip: d.vipStatus === 1 };
  } catch (e) {
    return { ok: false, reason: '校验请求失败: ' + e.message };
  }
}

// 服务端校验：把 Cookie 发给录播程序，由它代发 nav 请求。
// 服务端是 Go 程序，可以自由设置 Cookie 请求头，校验结果最可信。
async function verifyByServer(server, cookieStr) {
  try {
    const url = server.replace(/\/+$/, '') + '/api/bilibili/cookie/verify';
    const resp = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cookie: cookieStr }),
    });
    if (!resp.ok) return { ok: false, reason: `校验接口 HTTP ${resp.status}` };
    const data = await resp.json();
    if (data.code === 0 && data.data && data.data.isLogin) {
      return { ok: true, uname: data.data.uname, vip: data.data.vipStatus === 1 };
    }
    return { ok: false, reason: data.message || (data.data ? '未登录' : `code=${data.code}`) };
  } catch (e) {
    return { ok: false, reason: '服务端校验失败: ' + e.message };
  }
}

async function pushToServer(server, cookieStr) {
  const url = server.replace(/\/+$/, '') + '/api/config';
  const resp = await fetch(url, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ cookies: { 'live.bilibili.com': cookieStr } }),
  });
  const text = await resp.text();
  let json = null;
  try { json = JSON.parse(text); } catch (_) { }
  if (!resp.ok) {
    return { ok: false, reason: `HTTP ${resp.status}: ${text.slice(0, 150)}` };
  }
  if (json && json.err_no !== 0) {
    return { ok: false, reason: json.err_msg || text.slice(0, 150) };
  }
  return { ok: true };
}

// ---------------- 主流程 ----------------

let syncing = false;

async function syncNow(trigger = 'manual', force = false) {
  if (syncing) return { ok: false, reason: '正在同步中' };
  syncing = true;
  try {
    const cfg = await getConfig();
    const status = await getStatus();

    // 节流：非强制且距上次成功推送太近，直接跳过
    if (!force && status.lastSuccessAt) {
      const gap = (Date.now() - status.lastSuccessAt) / 1000;
      if (gap < cfg.throttleSeconds) {
        return { ok: true, skipped: true, reason: `距上次同步 ${Math.round(gap)}s，节流跳过` };
      }
    }

    const { cookieStr, count, raw } = await readBiliCookies();
    if (!cookieStr || !raw.SESSDATA) {
      await setStatus({ lastError: '未找到 B站 Cookie（请先在浏览器登录 B站）', lastTryAt: Date.now(), lastTrigger: trigger });
      return { ok: false, reason: '未找到 B站 Cookie' };
    }

    const expTs = parseSessExp(raw.SESSDATA);

    // 先推送，再让服务端校验——顺序很重要：
    // 浏览器端无法手动设 Cookie 头，只有程序（Go）能真正带着 Cookie 请求 nav，
    // 因此「推送 + 服务端复核」才是可靠的验证方式。
    const push = await pushToServer(cfg.server, cookieStr);
    if (!push.ok) {
      await setStatus({
        lastError: `推送失败：${push.reason}`,
        lastTryAt: Date.now(),
        lastTrigger: trigger,
        sessExpAt: expTs,
      });
      return { ok: false, reason: push.reason };
    }

    let verify = await verifyByServer(cfg.server, cookieStr);
    // 兼容旧版程序（没有 /api/bilibili/cookie/verify 接口）时退回浏览器端校验
    if (!verify.ok && /40[0-9]|404/.test(String(verify.reason))) {
      const local = await verifyLogin();
      if (local.ok) verify = local;
    }

    await setStatus({
      lastSuccessAt: Date.now(),
      lastTryAt: Date.now(),
      lastTrigger: trigger,
      lastError: verify.ok ? '' : `已推送，但服务端校验未通过（${verify.reason}）`,
      uname: verify.ok ? verify.uname : '',
      vip: verify.ok ? verify.vip : false,
      cookieCount: count,
      cookieLength: cookieStr.length,
      sessExpAt: expTs,
      verifyOk: verify.ok,
      verifyReason: verify.ok ? '' : verify.reason,
    });
    // 记住上次推送的 Cookie，内容没变就不重复推
    await chrome.storage.local.set({ lastPushedCookie: cookieStr });
    return { ok: true, uname: verify.ok ? verify.uname : '', verifyFailed: !verify.ok, verifyReason: verify.reason };
  } catch (e) {
    await setStatus({ lastError: '异常: ' + e.message, lastTryAt: Date.now(), lastTrigger: trigger });
    return { ok: false, reason: e.message };
  } finally {
    syncing = false;
  }
}

// ---------------- 事件：访问 B站时自动同步 ----------------

const BILI_URL_RE = /^https?:\/\/([a-z0-9-]+\.)*bilibili\.com(\/|$)/i;

chrome.tabs.onUpdated.addListener(async (tabId, changeInfo, tab) => {
  if (changeInfo.status !== 'complete') return;
  const url = tab && tab.url;
  if (!url || !BILI_URL_RE.test(url)) return;

  const cfg = await getConfig();
  if (!cfg.autoSync) return;

  // 等 2 秒，让页面把 Cookie 写好（比如登录后的 SESSDATA）
  setTimeout(() => {
    syncNow('浏览B站:' + new URL(url).hostname).catch(() => { });
  }, 2000);
});

// 也监听 Cookie 变化：登录/退出会改写 SESSDATA，立刻同步（带节流）
chrome.cookies.onChanged.addListener(async (info) => {
  try {
    const domain = info.cookie && info.cookie.domain || '';
    if (!domain.includes('bilibili.com')) return;
    const name = info.cookie && info.cookie.name;
    // 只在核心凭证变化时触发，避免无关 Cookie 抖动频繁推送
    if (!['SESSDATA', 'bili_jct', 'DedeUserID'].includes(name)) return;
    if (info.removed) return;

    const cfg = await getConfig();
    if (!cfg.autoSync) return;
    setTimeout(() => { syncNow('Cookie变化:' + name).catch(() => { }); }, 1500);
  } catch (_) { }
});

// ---------------- 定时兜底同步 ----------------

chrome.runtime.onInstalled.addListener(async () => {
  const cfg = await getConfig();
  await chrome.storage.local.set({ server: cfg.server, autoSync: cfg.autoSync, throttleSeconds: cfg.throttleSeconds });
  chrome.alarms.create('periodic-sync', { periodInMinutes: 360 }); // 6 小时
});

chrome.runtime.onStartup.addListener(() => {
  chrome.alarms.create('periodic-sync', { periodInMinutes: 360 });
  syncNow('浏览器启动').catch(() => { });
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === 'periodic-sync') {
    syncNow('定时同步').catch(() => { });
  }
});

// ---------------- 供 popup 调用的消息接口 ----------------

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  (async () => {
    if (msg.type === 'sync') {
      sendResponse(await syncNow('手动', true));
    } else if (msg.type === 'getStatus') {
      const cfg = await getConfig();
      const status = await getStatus();
      const { cookieStr, count, raw } = await readBiliCookies();
      sendResponse({
        cfg, status,
        hasSess: !!raw.SESSDATA,
        cookieCount: count,
        cookieLength: cookieStr.length,
        sessExpAt: parseSessExp(raw.SESSDATA),
      });
    } else if (msg.type === 'saveConfig') {
      await chrome.storage.local.set(msg.cfg);
      sendResponse({ ok: true });
    } else {
      sendResponse({ ok: false, reason: 'unknown type' });
    }
  })();
  return true; // 异步响应
});
