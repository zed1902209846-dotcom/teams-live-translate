let wsSocket = null;
let mediaStream = null;
let captureCtx = null;
let playbackCtx = null;
let workletNode = null;
let currentTabId = null;
let qaAutoEnabled = true;

function notifyTab(payload) {
  if (!currentTabId) return;
  chrome.runtime
    .sendMessage({ target: 'background', type: 'to-tab', tabId: currentTabId, payload: { target: 'content', ...payload } })
    .catch(() => {});
}

function notifyPopup(status, message) {
  chrome.runtime.sendMessage({ target: 'popup', type: 'status', status, message }).catch(() => {});
}

function setStatus(status, message) {
  notifyTab({ type: 'status', status, message });
  notifyPopup(status, message);
}

function handleServerMessage(data) {
  if (!data || !data.type) return;
  if (data.type === 'ready') {
    setStatus('running');
    if (!data.translate) {
      notifyTab({
        type: 'status',
        status: 'running',
        message: '未配置 DeepSeek Key：只显示英文原文，中文译文需在 server/.env 中填写 DEEPSEEK_API_KEY。',
      });
    }
  } else if (data.type === 'subtitle' || data.type === 'translation' || data.type === 'qa') {
    notifyTab(data);
  }
}

async function stopInternal() {
  if (wsSocket) {
    try {
      if (wsSocket.readyState === WebSocket.OPEN) {
        wsSocket.send(JSON.stringify({ type: 'stop' }));
      }
      wsSocket.close();
    } catch (e) {
      /* ignore */
    }
    wsSocket = null;
  }
  if (workletNode) {
    try {
      workletNode.port.onmessage = null;
      workletNode.disconnect();
    } catch (e) {
      /* ignore */
    }
    workletNode = null;
  }
  if (captureCtx) {
    captureCtx.close().catch(() => {});
    captureCtx = null;
  }
  if (playbackCtx) {
    playbackCtx.close().catch(() => {});
    playbackCtx = null;
  }
  if (mediaStream) {
    mediaStream.getTracks().forEach((t) => t.stop());
    mediaStream = null;
  }
}

async function start({ streamId, tabId, wsUrl }) {
  await stopInternal();
  currentTabId = tabId;
  try {
    await startInternal({ streamId, wsUrl });
  } catch (e) {
    await stopInternal();
    throw e;
  }
}

async function startInternal({ streamId, wsUrl }) {
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: {
      mandatory: {
        chromeMediaSource: 'tab',
        chromeMediaSourceId: streamId,
      },
    },
    video: false,
  });
  mediaStream = stream;

  // tabCapture 会静音标签页本身，需要把音频重新接到输出设备，否则会议听不到声音
  playbackCtx = new AudioContext();
  const playSrc = playbackCtx.createMediaStreamSource(stream);
  playSrc.connect(playbackCtx.destination);
  await playbackCtx.resume().catch(() => {});

  // 独立的 16kHz 上下文用于识别；worklet 把 Float32 转成 Int16 PCM 发给本地服务
  captureCtx = new AudioContext({ sampleRate: 16000 });
  await captureCtx.audioWorklet.addModule('pcm-worklet.js');
  const capSrc = captureCtx.createMediaStreamSource(stream);
  const node = new AudioWorkletNode(captureCtx, 'pcm-capture');
  const mute = captureCtx.createGain();
  mute.gain.value = 0;
  capSrc.connect(node);
  node.connect(mute);
  mute.connect(captureCtx.destination);
  await captureCtx.resume().catch(() => {});
  workletNode = node;

  const ws = new WebSocket(wsUrl);
  ws.binaryType = 'arraybuffer';
  wsSocket = ws;

  ws.onopen = () => {
    if (!qaAutoEnabled) {
      try {
        ws.send(JSON.stringify({ type: 'qa_toggle', enabled: false }));
      } catch (e) {
        /* ignore */
      }
    }
    setStatus('running');
  };
  ws.onmessage = (ev) => {
    try {
      handleServerMessage(JSON.parse(ev.data));
    } catch (e) {
      /* ignore non-JSON */
    }
  };
  ws.onerror = () => {
    /* 随后会触发 onclose，在 onclose 里统一清理并提示 */
  };
  ws.onclose = () => {
    if (wsSocket === ws) {
      wsSocket = null;
      stopInternal()
        .catch(() => {})
        .then(() => setStatus('error', '本地服务连接已断开（ws://127.0.0.1:8765），请确认 server 正在运行后重新点「开始翻译」。'));
    }
  };

  node.port.onmessage = (ev) => {
    if (wsSocket && wsSocket.readyState === WebSocket.OPEN) {
      wsSocket.send(ev.data);
    }
  };
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || msg.target !== 'offscreen') return;

  if (msg.type === 'START') {
    start(msg)
      .then(() => sendResponse({ ok: true }))
      .catch((e) => {
        setStatus('error', '启动音频捕获失败：' + (e && e.message ? e.message : String(e)));
        sendResponse({ ok: false, error: e && e.message ? e.message : String(e) });
      });
    return true;
  }

  if (msg.type === 'STOP') {
    stopInternal()
      .then(() => {
        setStatus('stopped');
        sendResponse({ ok: true });
      })
      .catch((e) => sendResponse({ ok: false, error: String(e) }));
    return true;
  }

  if (msg.type === 'QA_TOGGLE') {
    qaAutoEnabled = !!msg.enabled;
    if (wsSocket && wsSocket.readyState === WebSocket.OPEN) {
      try {
        wsSocket.send(JSON.stringify({ type: 'qa_toggle', enabled: qaAutoEnabled }));
      } catch (e) {
        /* ignore */
      }
    }
    sendResponse({ ok: true });
    return;
  }

  if (msg.type === 'MANUAL_QA') {
    if (wsSocket && wsSocket.readyState === WebSocket.OPEN) {
      try {
        wsSocket.send(
          JSON.stringify({
            type: 'manual_qa',
            text: String(msg.text || ''),
            speaker: String(msg.speaker || ''),
          })
        );
      } catch (e) {
        /* ignore */
      }
    }
    sendResponse({ ok: true });
    return;
  }

  if (msg.type === 'GET_STATE') {
    sendResponse({ running: !!(wsSocket && wsSocket.readyState === WebSocket.OPEN) });
    return true;
  }
});
