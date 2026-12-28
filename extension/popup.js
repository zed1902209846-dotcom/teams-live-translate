const SERVER = 'http://127.0.0.1:8765';
const TEAMS_RE = /^https:\/\/(teams\.microsoft\.com|teams\.cloud\.microsoft|teams\.live\.com)\//;

const els = {
  dot: document.getElementById('dot'),
  serverText: document.getElementById('serverText'),
  route: document.getElementById('route'),
  modeTip: document.getElementById('modeTip'),
  start: document.getElementById('start'),
  stop: document.getElementById('stop'),
  status: document.getElementById('status'),
};

let health = null;

function getMode() {
  const checked = document.querySelector('input[name="mode"]:checked');
  return checked ? checked.value : 'captions';
}

function updateModeTip() {
  if (getMode() === 'captions') {
    els.modeTip.textContent = '抓取 Teams 自带实时字幕翻译（更准、更快、无需下载模型）。开始前请先在会议中打开「实时字幕」：按 Ctrl+Shift+L，或 更多 ⋯ → 语言和语音 → 打开实时字幕。';
  } else {
    els.modeTip.textContent = '捕获当前标签页的会议音频，用本机 Whisper 识别（首次使用会加载/下载模型）。适合 Teams 无法开字幕时使用。';
  }
}

async function loadMode() {
  try {
    const { captureMode } = await chrome.storage.local.get('captureMode');
    if (captureMode === 'audio' || captureMode === 'captions') {
      document.querySelectorAll('input[name="mode"]').forEach((el) => {
        el.checked = el.value === captureMode;
      });
    }
  } catch (e) {
    /* ignore */
  }
  updateModeTip();
}

document.querySelectorAll('input[name="mode"]').forEach((el) => {
  el.addEventListener('change', () => {
    chrome.storage.local.set({ captureMode: getMode() }).catch(() => {});
    updateModeTip();
  });
});

function setStatus(text, isError = false) {
  els.status.textContent = text;
  els.status.classList.toggle('error', isError);
}

function setServerUI(ok, data) {
  els.dot.className = 'dot ' + (ok ? 'on' : 'off');
  if (ok) {
    els.serverText.textContent = '本地服务已连接';
    const enabled = data.translate ? 'DeepSeek 翻译已配置' : '未配置 DeepSeek Key（只显示英文）';
    const stt = data.stt === 'cloud' ? `云端 STT (${data.model || ''})` : `本地 Whisper (${data.model || ''})`;
    let filterText = '';
    if (data.qa) {
      const fparts = [];
      if (Array.isArray(data.qa_only_speakers) && data.qa_only_speakers.length) {
        fparts.push('仅:' + data.qa_only_speakers.join('/'));
      }
      if (Array.isArray(data.qa_ignore_speakers) && data.qa_ignore_speakers.length) {
        fparts.push('忽略:' + data.qa_ignore_speakers.join('/'));
      }
      if (fparts.length) filterText = '（' + fparts.join('，') + '）';
    }
    let ctxText = '';
    if (data.qa && Array.isArray(data.qa_context_files) && data.qa_context_files.length) {
      ctxText = ` · 背景: ${data.qa_context_files.join(' + ')}`;
    }
    const qaText = data.qa ? `AI 问答开启${filterText}${ctxText}` : 'AI 问答关闭';
    els.route.textContent = `${stt} · ${data.source || 'auto'} → ${data.target || '中文'} · ${enabled} · ${qaText}`;
  } else {
    els.serverText.textContent = '本地服务未启动';
    els.route.textContent = '';
  }
}

async function checkServer() {
  try {
    const r = await fetch(SERVER + '/health', { cache: 'no-store' });
    const data = await r.json();
    health = data;
    setServerUI(true, data);
    return data;
  } catch (e) {
    health = null;
    setServerUI(false);
    return null;
  }
}

async function ensureOffscreen() {
  if (await chrome.offscreen.hasDocument()) return;
  await chrome.offscreen.createDocument({
    url: 'offscreen.html',
    reasons: ['USER_MEDIA'],
    justification: '捕获 Teams 标签页音频并发送到本机识别服务',
  });
}

async function start() {
  setStatus('检查本地服务…');
  const data = await checkServer();
  if (!data) {
    setStatus('本地服务未启动：请先双击运行 server/start.command', true);
    return;
  }

  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !TEAMS_RE.test(tab.url || '')) {
    setStatus('请先切换到 Teams 网页版会议标签页（teams.microsoft.com 或 teams.cloud.microsoft），再点「开始翻译」。', true);
    return;
  }

  await chrome.runtime
    .sendMessage({ target: 'background', type: 'show-overlay', tabId: tab.id })
    .catch(() => {});

  if (getMode() === 'captions') {
    // 先停掉可能还在跑的音频模式
    await chrome.runtime.sendMessage({ target: 'offscreen', type: 'STOP' }).catch(() => {});
    const resp = await chrome.runtime.sendMessage({
      target: 'background',
      type: 'caption-start',
      tabId: tab.id,
      wsUrl: SERVER.replace('http', 'ws') + '/ws-captions',
    });
    if (resp && resp.ok) {
      els.start.disabled = true;
      els.stop.disabled = false;
      setStatus('正在监听 Teams 实时字幕并翻译…\n如果会议里还没开字幕：按 Ctrl+Shift+L，或 更多 ⋯ → 语言和语音 → 打开实时字幕。');
    } else {
      setStatus('启动失败：' + ((resp && resp.error) || '未知错误'), true);
    }
    return;
  }

  setStatus('正在准备音频捕获…');
  // 先停掉可能还在跑的字幕模式
  await chrome.runtime.sendMessage({ target: 'background', type: 'caption-stop' }).catch(() => {});
  try {
    await ensureOffscreen();
  } catch (e) {
    setStatus('创建后台音频上下文失败：' + e.message, true);
    return;
  }

  let streamId;
  try {
    streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: tab.id });
  } catch (e) {
    setStatus('无法捕获标签页音频：' + e.message, true);
    return;
  }

  const resp = await chrome.runtime.sendMessage({
    target: 'offscreen',
    type: 'START',
    streamId,
    tabId: tab.id,
    wsUrl: SERVER.replace('http', 'ws') + '/ws',
  });

  if (resp && resp.ok) {
    els.start.disabled = true;
    els.stop.disabled = false;
    setStatus('正在监听并翻译…（标签页上方出现“正在共享此标签页”提示是正常的）');
  } else {
    setStatus('启动失败：' + ((resp && resp.error) || '未知错误'), true);
  }
}

async function stop() {
  await chrome.runtime.sendMessage({ target: 'background', type: 'caption-stop' }).catch(() => {});
  await chrome.runtime.sendMessage({ target: 'offscreen', type: 'STOP' }).catch(() => {});
  els.start.disabled = false;
  els.stop.disabled = true;
  setStatus('已停止。');
}

els.start.addEventListener('click', () => {
  start().catch((e) => setStatus('启动失败：' + e.message, true));
});
els.stop.addEventListener('click', () => {
  stop().catch((e) => setStatus('停止失败：' + e.message, true));
});

// 接收 offscreen 的状态，用于更新按钮/提示
chrome.runtime.onMessage.addListener((msg) => {
  if (!msg || msg.target !== 'popup') return;
  if (msg.type === 'status') {
    if (msg.status === 'running') {
      els.start.disabled = true;
      els.stop.disabled = false;
      setStatus('正在监听并翻译…');
    } else if (msg.status === 'stopped') {
      els.start.disabled = false;
      els.stop.disabled = true;
    } else if (msg.status === 'error') {
      els.start.disabled = false;
      els.stop.disabled = true;
      setStatus(msg.message || '发生错误', true);
    }
  }
});

(async () => {
  await loadMode();
  const data = await checkServer();
  if (data) {
    let running = false;
    try {
      const st = await chrome.runtime.sendMessage({ target: 'background', type: 'capture-state' });
      if (st && st.running) running = true;
    } catch (e) {
      /* ignore */
    }
    if (!running) {
      try {
        const st = await chrome.runtime.sendMessage({ target: 'offscreen', type: 'GET_STATE' });
        if (st && st.running) running = true;
      } catch (e) {
        /* offscreen 尚未创建，忽略 */
      }
    }
    if (running) {
      els.start.disabled = true;
      els.stop.disabled = false;
      setStatus('正在监听并翻译…');
    } else {
      setStatus('在 Teams 会议标签页中点击「开始翻译」。');
    }
  } else {
    setStatus('本地服务未启动：请先双击运行 server/start.command', true);
  }
})();
