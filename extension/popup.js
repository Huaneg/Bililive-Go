// BiliLive Cookie 同步 —— 弹窗逻辑

const $ = (id) => document.getElementById(id);

function fmtTime(ts) {
  if (!ts) return '—';
  const d = new Date(ts);
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getMonth() + 1}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function fmtLeft(ts) {
  if (!ts) return '—';
  const days = Math.floor((ts - Date.now()) / 86400000);
  const dateStr = fmtTime(ts).slice(0, 5);
  if (days < 0) return `${dateStr}（已过期）`;
  return `${dateStr}（还有 ${days} 天）`;
}

function setMsg(text, cls) {
  const el = $('msg');
  el.textContent = text || '';
  el.style.color = cls === 'bad' ? '#cf1322' : cls === 'ok' ? '#389e0d' : '#888';
}

async function loadStatus() {
  const resp = await chrome.runtime.sendMessage({ type: 'getStatus' });
  if (!resp) return;

  $('server').value = resp.cfg.server || '';
  $('autoSync').checked = !!resp.cfg.autoSync;

  $('cookieCount').textContent = resp.cookieCount ? `${resp.cookieCount} 个字段` : '未找到';
  $('cookieLen').textContent = resp.cookieLength ? `${resp.cookieLength} 字符` : '—';
  $('hasSess').innerHTML = resp.hasSess
    ? '<span class="ok">已获取</span>'
    : '<span class="bad">缺失（请先登录 B站）</span>';
  $('sessExp').textContent = resp.sessExpAt ? fmtLeft(resp.sessExpAt) : '—';

  const st = resp.status || {};
  if (st.uname) {
    $('uname').innerHTML = `${st.uname}${st.vip ? ' <span class="warn">大会员</span>' : ''}`;
  } else if (st.verifyOk === false) {
    $('uname').innerHTML = '<span class="warn">未能校验</span>';
  } else {
    $('uname').textContent = '—';
  }
  $('lastSync').textContent = st.lastSuccessAt
    ? `${fmtTime(st.lastSuccessAt)}（${st.lastTrigger || ''}）`
    : '从未';

  if (st.lastError) {
    // 「已推送但校验未通过」属于警告而非失败
    const isWarn = String(st.lastError).startsWith('已推送');
    setMsg((isWarn ? '⚠️ ' : '⚠️ ') + st.lastError, isWarn ? 'ok' : 'bad');
  } else if (st.lastSuccessAt) {
    setMsg('✅ 同步正常', 'ok');
  }
}

// 保存配置（输入后自动保存）
async function saveConfig() {
  await chrome.runtime.sendMessage({
    type: 'saveConfig',
    cfg: {
      server: $('server').value.trim() || 'http://192.168.31.31:8080',
      autoSync: $('autoSync').checked,
    },
  });
  $('saveHint').textContent = '已保存';
  setTimeout(() => { $('saveHint').textContent = ''; }, 1500);
}

$('server').addEventListener('change', saveConfig);
$('autoSync').addEventListener('change', saveConfig);

$('syncBtn').addEventListener('click', async () => {
  const btn = $('syncBtn');
  btn.disabled = true;
  btn.textContent = '同步中…';
  setMsg('正在校验并推送…');
  try {
    const r = await chrome.runtime.sendMessage({ type: 'sync' });
    if (r && r.ok) {
      if (r.verifyFailed) {
        setMsg('✅ 已推送到录播程序（浏览器校验未通过，程序端会再验证）', 'ok');
      } else {
        setMsg('✅ 同步成功' + (r.uname ? `（${r.uname}）` : ''), 'ok');
      }
    } else {
      setMsg('❌ ' + ((r && r.reason) || '未知错误'), 'bad');
    }
  } catch (e) {
    setMsg('❌ ' + e.message, 'bad');
  } finally {
    btn.disabled = false;
    btn.textContent = '立即同步';
    await loadStatus();
  }
});

loadStatus();
