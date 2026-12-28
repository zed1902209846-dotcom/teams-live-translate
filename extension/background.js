// 消息中转 + 「抓取 Teams 实时字幕」会话管理
// - content script 抓到 Teams 字幕句子后发给 background，由 background 通过 WebSocket 发给本地服务
// - 本地服务返回的字幕译文 / AI 问答结果再转发回对应标签页的 content script

let caption = {
  ws: null,
  tabId: null,
  running: false,
  queue: [],
  pingTimer: null,
};
let qaAutoEnabled = true;

function sendToOffscreen(payload) {
  chrome.runtime.sendMessage({ target: 'offscreen', ...payload }).catch(() => {});
}

function sendCaptionPayload(obj) {
  const payload = JSON.stringify(obj);
  if (caption.ws && caption.ws.readyState === WebSocket.OPEN) {
    try {
      caption.ws.send(payload);
      return true;
    } catch (e) {
      if (caption.queue.length < 100) caption.queue.push(payload);
      return true;
    }
  }
  if (caption.running && caption.queue.length < 100) {
    caption.queue.push(payload);
    return true;
  }
  return false;
}

function sendToContent(tabId, payload) {
  if (!tabId) return;
  chrome.tabs.sendMessage(tabId, { target: 'content', ...payload }).catch(() => {});
}

function notifyPopup(status, message, mode) {
  chrome.runtime
    .sendMessage({ target: 'popup', type: 'status', status, message, mode })
    .catch(() => {});
}

function clearPing() {
  if (caption.pingTimer) {
    clearInterval(caption.pingTimer);
    caption.pingTimer = null;
  }
}

function openCaptionWs(wsUrl) {
  let ws;
  try {
    ws = new WebSocket(wsUrl);
  } catch (e) {
    caption.running = false;
    if (caption.tabId) {
      sendToContent(caption.tabId, { type: 'status', status: 'error', message: '无法连接本地服务：' + e.message });
    }
    caption.tabId = null;
    return;
  }
  caption.ws = ws;

  ws.onopen = () => {
    if (caption.ws !== ws) return;
    if (!qaAutoEnabled) {
      try {
        ws.send(JSON.stringify({ type: 'qa_toggle', enabled: false }));
      } catch (e) {
        /* ignore */
      }
    }
    const queued = caption.queue.splice(0);
    queued.forEach((payload) => {
      try {
        ws.send(payload);
      } catch (e) {
        /* ignore */
      }
    });
    sendToContent(caption.tabId, { type: 'status', status: 'running' });
    notifyPopup('running', undefined, 'captions');
    clearPing();
    caption.pingTimer = setInterval(() => {
      if (caption.ws && caption.ws.readyState === WebSocket.OPEN) {
        try {
          caption.ws.send('{"type":"ping"}');
        } catch (e) {
          /* ignore */
        }
      }
    }, 20000);
  };

  ws.onmessage = (ev) => {
    if (caption.ws !== ws) return;
    let data;
    try {
      data = JSON.parse(ev.data);
    } catch (e) {
      return;
    }
    if (!data || !data.type) return;
    if (data.type === 'pong') return;
    if (data.type === 'ready') {
      if (!data.translate) {
        sendToContent(caption.tabId, {
          type: 'status',
          status: 'running',
          message: '未配置 DeepSeek Key：只显示英文原文，中文译文与 AI 问答需在 server/.env 中填写 DEEPSEEK_API_KEY。',
        });
      }
      return;
    }
    if (data.type === 'subtitle' || data.type === 'translation' || data.type === 'qa') {
      sendToContent(caption.tabId, data);
    }
  };

  ws.onerror = () => {
    /* 随后会触发 onclose，在 onclose 里统一处理 */
  };

  ws.onclose = () => {
    if (caption.ws !== ws) return;
    caption.ws = null;
    clearPing();
    const tabId = caption.tabId;
    caption.running = false;
    caption.tabId = null;
    caption.queue = [];
    if (tabId) {
      sendToContent(tabId, { type: 'caption-capture', enabled: false });
      sendToContent(tabId, {
        type: 'status',
        status: 'error',
        message: '本地服务连接已断开（ws://127.0.0.1:8765），请确认 server 正在运行后重新点「开始翻译」。',
      });
    }
    notifyPopup('error', '本地服务连接已断开，请确认 server 正在运行。', 'captions');
  };
}

function startCaptions(tabId, wsUrl) {
  stopCaptions(false);
  caption.tabId = tabId;
  caption.running = true;
  caption.queue = [];
  // 通知页面 content script 开始监视 Teams 字幕 DOM
  sendToContent(tabId, { type: 'caption-capture', enabled: true });
  openCaptionWs(wsUrl);
  return { ok: true };
}

function stopCaptions(notifyContent) {
  const tabId = caption.tabId;
  const ws = caption.ws;
  caption.running = false;
  caption.ws = null;
  caption.tabId = null;
  caption.queue = [];
  clearPing();
  if (ws) {
    try {
      if (ws.readyState === WebSocket.OPEN) ws.send('{"type":"stop"}');
      ws.close();
    } catch (e) {
      /* ignore */
    }
  }
  if (tabId) {
    sendToContent(tabId, { type: 'caption-capture', enabled: false });
    if (notifyContent) sendToContent(tabId, { type: 'status', status: 'stopped' });
  }
}

function handleCaptionLine(msg, sender) {
  if (!caption.running || !caption.ws) return;
  const senderTabId = sender && sender.tab && sender.tab.id;
  if (senderTabId != null && caption.tabId != null && senderTabId !== caption.tabId) return;
  const payload = JSON.stringify({
    type: 'caption',
    text: String(msg.text || ''),
    speaker: String(msg.speaker || ''),
  });
  if (caption.ws.readyState === WebSocket.OPEN) {
    try {
      caption.ws.send(payload);
    } catch (e) {
      if (caption.queue.length < 100) caption.queue.push(payload);
    }
  } else if (caption.queue.length < 100) {
    caption.queue.push(payload);
  }
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || !msg.target) return;

  if (msg.target === 'background') {
    if (msg.type === 'show-overlay') {
      (async () => {
        try {
          // 页面在安装扩展之前就打开了，需要重新注入 content script
          await chrome.scripting.executeScript({
            target: { tabId: msg.tabId },
            files: ['content.js'],
          });
        } catch (e) {
          console.warn('inject content.js failed:', e);
        }
        try {
          await chrome.tabs.sendMessage(msg.tabId, { target: 'content', type: 'show-overlay' });
        } catch (e) {
          console.warn('notify content failed:', e);
        }
        sendResponse({ ok: true });
      })();
      return true;
    }

    if (msg.type === 'to-tab') {
      chrome.tabs.sendMessage(msg.tabId, msg.payload).catch(() => {});
      return;
    }

    if (msg.type === 'caption-start') {
      sendResponse(startCaptions(msg.tabId, msg.wsUrl));
      return;
    }

    if (msg.type === 'caption-stop') {
      stopCaptions(true);
      sendResponse({ ok: true });
      return;
    }

    if (msg.type === 'caption-line') {
      handleCaptionLine(msg, sender);
      return;
    }

    if (msg.type === 'qa-toggle') {
      qaAutoEnabled = !!msg.enabled;
      if (!sendCaptionPayload({ type: 'qa_toggle', enabled: qaAutoEnabled })) {
        sendToOffscreen({ type: 'QA_TOGGLE', enabled: qaAutoEnabled });
      }
      sendResponse({ ok: true, enabled: qaAutoEnabled });
      return;
    }

    if (msg.type === 'manual-qa') {
      const payload = {
        type: 'manual_qa',
        text: String(msg.text || ''),
        speaker: String(msg.speaker || ''),
      };
      if (!sendCaptionPayload(payload)) {
        sendToOffscreen({ type: 'MANUAL_QA', text: payload.text, speaker: payload.speaker });
      }
      sendResponse({ ok: true });
      return;
    }

    if (msg.type === 'capture-state') {
      sendResponse({
        running: caption.running,
        mode: caption.running ? 'captions' : null,
        tabId: caption.tabId,
        qaAutoEnabled,
      });
      return;
    }
  }
});

// 标签页被关闭或离开 Teams 时，自动结束抓取会话
chrome.tabs.onRemoved.addListener((tabId) => {
  if (caption.running && caption.tabId === tabId) {
    stopCaptions(false);
    notifyPopup('stopped', undefined, 'captions');
  }
});

chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
  if (!caption.running || caption.tabId !== tabId) return;
  if (changeInfo.url && !/^https:\/\/(teams\.microsoft\.com|teams\.cloud\.microsoft|teams\.live\.com)\//.test(changeInfo.url)) {
    stopCaptions(false);
    notifyPopup('stopped', undefined, 'captions');
  }
});
