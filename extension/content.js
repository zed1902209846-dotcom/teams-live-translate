(() => {
  if (window.__teamsLiveTranslateLoaded) return;
  window.__teamsLiveTranslateLoaded = true;

  const MAX_FINALS = 3;
  const MAX_QA_HISTORY = 12;
  const state = {
    finals: [],
    partial: null,
    qaHistory: [],
    qaIndex: -1,
    qaVisible: false,
    qaPending: null,
    qaAutoEnabled: true,
    translateEnabled: true,
    status: 'idle',
  };
  let host = null;
  let shadow = null;
  let els = {};
  let fontSize = 19;

  function buildOverlay() {
    if (host) return;
    host = document.createElement('div');
    host.id = 'teams-live-translate-host';
    Object.assign(host.style, {
      position: 'fixed',
      left: '50%',
      bottom: '28px',
      transform: 'translateX(-50%)',
      zIndex: '2147483647',
      width: 'min(880px, 92vw)',
      pointerEvents: 'auto',
    });
    shadow = host.attachShadow({ mode: 'open' });
    shadow.innerHTML = `
      <style>
        :host { all: initial; }
        * { box-sizing: border-box; }
        .panel {
          font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", "Helvetica Neue", Arial, sans-serif;
          color: #f8fafc;
          background: rgba(15, 23, 42, 0.86);
          backdrop-filter: blur(14px);
          -webkit-backdrop-filter: blur(14px);
          border: 1px solid rgba(148, 163, 184, 0.28);
          border-radius: 14px;
          box-shadow: 0 12px 40px rgba(0, 0, 0, 0.45);
          overflow: hidden;
          user-select: text;
        }
        .bar {
          display: flex;
          align-items: center;
          gap: 8px;
          padding: 7px 10px 7px 12px;
          background: rgba(30, 41, 59, 0.9);
          cursor: grab;
          font-size: 12px;
          color: #cbd5e1;
        }
        .bar:active { cursor: grabbing; }
        .dot { width: 8px; height: 8px; border-radius: 50%; background: #64748b; flex: none; }
        .dot.running { background: #22c55e; box-shadow: 0 0 0 3px rgba(34, 197, 94, 0.25); }
        .dot.error { background: #ef4444; }
        .title { font-weight: 600; color: #e2e8f0; letter-spacing: 0.2px; }
        .status { color: #94a3b8; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex: 1; }
        .btns { display: flex; gap: 4px; flex: none; }
        .btns button {
          border: none;
          background: rgba(148, 163, 184, 0.16);
          color: #cbd5e1;
          border-radius: 6px;
          padding: 3px 7px;
          font-size: 11px;
          cursor: pointer;
          line-height: 1.3;
        }
        .btns button:hover { background: rgba(148, 163, 184, 0.32); color: #fff; }
        .btns button.qa-on { background: rgba(34, 197, 94, 0.22); color: #86efac; }
        .btns button.qa-on:hover { background: rgba(34, 197, 94, 0.35); color: #dcfce7; }
        .btns button.qa-off { background: rgba(100, 116, 139, 0.22); color: #94a3b8; }
        .btns button.ask-btn { background: rgba(251, 191, 36, 0.2); color: #fde68a; }
        .btns button.ask-btn:hover { background: rgba(251, 191, 36, 0.34); color: #fffbeb; }
        .btns button.hist-btn { display: none; background: rgba(129, 140, 248, 0.22); color: #c7d2fe; }
        .btns button.hist-btn.show { display: inline-block; }
        .btns button.hist-btn:hover { background: rgba(129, 140, 248, 0.36); color: #fff; }
        .body { padding: 12px 16px 14px; }
        .subs { display: flex; flex-direction: column; gap: 10px; max-height: 34vh; overflow-y: auto; scrollbar-width: thin; }
        .qa {
          display: none;
          margin: 0 0 12px;
          padding: 10px 12px 12px 14px;
          border-radius: 10px;
          background: rgba(251, 191, 36, 0.08);
          border: 1px solid rgba(251, 191, 36, 0.28);
          border-left: 3px solid #fbbf24;
          max-height: 34vh;
          overflow-y: auto;
          scrollbar-width: thin;
        }
        .qa.show { display: block; }
        .qa.show + .subs { max-height: 20vh; }
        .qa-head {
          display: flex;
          align-items: center;
          gap: 7px;
          margin-bottom: 7px;
          font-size: 11.5px;
          color: #fbbf24;
          font-weight: 600;
          letter-spacing: 0.3px;
          flex-wrap: wrap;
        }
        .qa-head .tag {
          background: rgba(251, 191, 36, 0.16);
          border-radius: 999px;
          padding: 2px 8px;
        }
        .qa-head .tag.manual {
          background: rgba(129, 140, 248, 0.22);
          color: #c7d2fe;
        }
        .qa-head .ai-tag { color: #94a3b8; font-weight: 500; }
        .qa-head .checking {
          color: #6ee7b7;
          font-weight: 500;
          font-size: 11px;
          background: rgba(52, 211, 153, 0.14);
          border-radius: 999px;
          padding: 1px 7px;
        }
        .qa-nav {
          margin-left: auto;
          display: flex;
          align-items: center;
          gap: 4px;
        }
        .qa-nav button {
          border: none;
          background: rgba(148, 163, 184, 0.18);
          color: #cbd5e1;
          border-radius: 5px;
          padding: 2px 6px;
          font-size: 11px;
          cursor: pointer;
        }
        .qa-nav button:hover:not(:disabled) { background: rgba(148, 163, 184, 0.35); color: #fff; }
        .qa-nav button:disabled { opacity: 0.35; cursor: not-allowed; }
        .qa-nav .page { color: #94a3b8; font-size: 11px; font-weight: 500; min-width: 28px; text-align: center; }
        .qa-close {
          margin-left: 6px;
          border: none;
          background: transparent;
          color: #94a3b8;
          cursor: pointer;
          font-size: 12px;
          padding: 2px 4px;
        }
        .qa-close.alone { margin-left: auto; }
        .qa-close:hover { color: #fff; }
        .q-en { font-size: max(12.5px, calc(var(--fs, 19px) * 0.78)); line-height: 1.45; color: #fde68a; }
        .q-zh {
          font-size: var(--fs, 19px);
          line-height: 1.48;
          color: #ffffff;
          font-weight: 600;
          margin-top: 2px;
          white-space: pre-wrap;
          word-break: break-word;
          transition: opacity 0.15s ease;
        }
        .q-zh.pending {
          font-size: 13px;
          line-height: 1.4;
          color: #94a3b8;
          font-weight: 500;
          margin-top: 3px;
        }
        .qa-answer {
          margin-top: 9px;
          padding-top: 8px;
          border-top: 1px dashed rgba(148, 163, 184, 0.28);
        }
        .a-label { font-size: 11px; color: #94a3b8; margin-bottom: 4px; letter-spacing: 0.2px; }
        .a-zh {
          font-size: max(14px, calc(var(--fs, 19px) * 0.84));
          line-height: 1.55;
          color: #f1f5f9;
          white-space: pre-wrap;
          word-break: break-word;
        }
        .a-en {
          font-size: max(12.5px, calc(var(--fs, 19px) * 0.72));
          line-height: 1.48;
          color: #94a3b8;
          margin-top: 6px;
          white-space: pre-wrap;
          word-break: break-word;
        }
        .a-pending { font-size: 12.5px; color: #94a3b8; }
        .seg { padding-left: 10px; border-left: 2px solid rgba(129, 140, 248, 0.55); }
        .seg.old { opacity: 0.68; }
        .src-row { display: flex; align-items: flex-start; gap: 8px; }
        .src { flex: 1; font-size: max(12px, calc(var(--fs, 19px) * 0.74)); line-height: 1.45; color: #a5b4fc; }
        .src .spk { color: #f1f5f9; opacity: 0.78; font-weight: 600; }
        .seg-ask {
          flex: none;
          border: none;
          background: rgba(251, 191, 36, 0.14);
          color: #fde68a;
          border-radius: 5px;
          padding: 1px 6px;
          font-size: 11px;
          cursor: pointer;
          opacity: 0.58;
          line-height: 1.5;
        }
        .seg:hover .seg-ask, .seg-ask:hover { opacity: 1; background: rgba(251, 191, 36, 0.3); color: #fffbeb; }
        .zh { font-size: var(--fs, 19px); line-height: 1.5; color: #f8fafc; margin-top: 2px; white-space: pre-wrap; word-break: break-word; }
        .zh.pending { color: #64748b; font-size: 12px; }
        .partial { border-left-color: rgba(52, 211, 153, 0.7); }
        .partial .src { color: #6ee7b7; font-style: italic; opacity: 0.9; }
        .hint { font-size: 11.5px; color: #fbbf24; margin-top: 8px; line-height: 1.45; }
        .hint:empty { display: none; }
      </style>
      <div class="panel">
        <div class="bar">
          <span class="dot"></span>
          <span class="title">Teams 实时翻译</span>
          <span class="status">等待开始…</span>
          <span class="btns">
            <button data-act="qa-toggle" class="qa-on" title="开启或暂停自动检测老师提问（自己讲 PPT 时可暂停）">问答:开</button>
            <button data-act="ask-last" class="ask-btn" title="手动针对最新一句字幕生成参考答案">答上句</button>
            <button data-act="qa-history" class="hist-btn" title="重新展开问答历史">历史</button>
            <button data-act="smaller" title="缩小字幕">A-</button>
            <button data-act="bigger" title="放大字幕">A+</button>
            <button data-act="close" title="隐藏">隐藏</button>
          </span>
        </div>
        <div class="body">
          <div class="qa"></div>
          <div class="subs"></div>
          <div class="hint"></div>
        </div>
      </div>
    `;
    els = {
      panel: shadow.querySelector('.panel'),
      bar: shadow.querySelector('.bar'),
      dot: shadow.querySelector('.dot'),
      status: shadow.querySelector('.status'),
      qa: shadow.querySelector('.qa'),
      subs: shadow.querySelector('.subs'),
      hint: shadow.querySelector('.hint'),
      qaToggleBtn: shadow.querySelector('button[data-act="qa-toggle"]'),
      histBtn: shadow.querySelector('button[data-act="qa-history"]'),
    };
    els.bar.querySelectorAll('button').forEach((btn) => {
      btn.addEventListener('pointerdown', (e) => e.stopPropagation());
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        const act = btn.dataset.act;
        if (act === 'close') {
          host.style.display = 'none';
        } else if (act === 'bigger') {
          fontSize = Math.min(34, fontSize + 2);
          applyFontSize();
        } else if (act === 'smaller') {
          fontSize = Math.max(13, fontSize - 2);
          applyFontSize();
        } else if (act === 'qa-toggle') {
          setQaAutoEnabled(!state.qaAutoEnabled, true);
        } else if (act === 'ask-last') {
          triggerManualQA();
        } else if (act === 'qa-history') {
          if (state.qaHistory.length > 0) {
            if (state.qaIndex < 0 || state.qaIndex >= state.qaHistory.length) {
              state.qaIndex = state.qaHistory.length - 1;
            }
            state.qaVisible = true;
            renderQA();
          }
        }
      });
    });
    enableDrag();
    (document.body || document.documentElement).appendChild(host);
    syncQaToggleUI();
    restoreQaToggleFromStorage();
  }

  function syncQaToggleUI() {
    if (!els.qaToggleBtn) return;
    els.qaToggleBtn.textContent = state.qaAutoEnabled ? '问答:开' : '问答:关';
    els.qaToggleBtn.classList.toggle('qa-on', state.qaAutoEnabled);
    els.qaToggleBtn.classList.toggle('qa-off', !state.qaAutoEnabled);
  }

  function setQaAutoEnabled(enabled, persist) {
    state.qaAutoEnabled = !!enabled;
    syncQaToggleUI();
    if (chrome.runtime && chrome.runtime.sendMessage) {
      chrome.runtime
        .sendMessage({ target: 'background', type: 'qa-toggle', enabled: state.qaAutoEnabled })
        .catch(() => {});
    }
    if (persist && chrome.storage && chrome.storage.local) {
      chrome.storage.local.set({ qaAutoEnabled: state.qaAutoEnabled }).catch(() => {});
    }
  }

  function restoreQaToggleFromStorage() {
    if (!chrome.storage || !chrome.storage.local) return;
    chrome.storage.local
      .get('qaAutoEnabled')
      .then((res) => {
        if (typeof res.qaAutoEnabled === 'boolean') {
          setQaAutoEnabled(res.qaAutoEnabled, false);
        }
      })
      .catch(() => {});
  }

  function triggerManualQA(text, speaker) {
    let targetText = String(text || '').trim();
    let targetSpeaker = String(speaker || '').trim();
    if (!targetText) {
      if (state.finals.length > 0) {
        const last = state.finals[state.finals.length - 1];
        targetText = last.text || '';
        targetSpeaker = last.speaker || '';
      } else if (state.partial && state.partial.text) {
        targetText = state.partial.text;
        targetSpeaker = state.partial.speaker || '';
      }
    }
    if (!targetText) {
      setHint('暂无可回答的字幕，等有人说完一句话后再点「答上句」。');
      return;
    }
    if (chrome.runtime && chrome.runtime.sendMessage) {
      chrome.runtime
        .sendMessage({ target: 'background', type: 'manual-qa', text: targetText, speaker: targetSpeaker })
        .catch(() => {});
    }
  }

  function applyFontSize() {
    if (!host) return;
    shadow.querySelector('.panel').style.setProperty('--fs', fontSize + 'px');
  }

  function enableDrag() {
    let drag = null;
    els.bar.addEventListener('pointerdown', (e) => {
      if (e.target.closest('button')) return;
      const rect = host.getBoundingClientRect();
      drag = { startX: e.clientX, startY: e.clientY, left: rect.left, top: rect.top };
      try {
        els.bar.setPointerCapture(e.pointerId);
      } catch (err) {
        /* ignore */
      }
      e.preventDefault();
    });
    els.bar.addEventListener('pointermove', (e) => {
      if (!drag) return;
      const x = Math.max(0, Math.min(window.innerWidth - 80, drag.left + e.clientX - drag.startX));
      const y = Math.max(0, Math.min(window.innerHeight - 40, drag.top + e.clientY - drag.startY));
      host.style.left = x + 'px';
      host.style.top = y + 'px';
      host.style.bottom = 'auto';
      host.style.transform = 'none';
    });
    const end = (e) => {
      drag = null;
      try {
        els.bar.releasePointerCapture(e.pointerId);
      } catch (err) {
        /* ignore */
      }
    };
    els.bar.addEventListener('pointerup', end);
    els.bar.addEventListener('pointercancel', end);
  }

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  function renderSubs() {
    if (!els.subs) return;
    els.subs.textContent = '';
    state.finals.forEach((seg, i) => {
      const isOld = i < state.finals.length - 1 || state.partial;
      const wrap = el('div', 'seg' + (isOld ? ' old' : ''));
      const srcRow = el('div', 'src-row');
      const srcLine = el('div', 'src');
      if (seg.speaker) {
        srcLine.appendChild(el('span', 'spk', seg.speaker + ' · '));
      }
      srcLine.appendChild(document.createTextNode(seg.text));
      srcRow.appendChild(srcLine);
      const askBtn = el('button', 'seg-ask', '问');
      askBtn.title = '用这一句手动生成参考答案';
      askBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        triggerManualQA(seg.text, seg.speaker);
      });
      srcRow.appendChild(askBtn);
      wrap.appendChild(srcRow);
      if (seg.zh) {
        wrap.appendChild(el('div', 'zh', seg.zh));
      } else if (state.translateEnabled) {
        wrap.appendChild(el('div', 'zh pending', '翻译中…'));
      }
      els.subs.appendChild(wrap);
    });
    if (state.partial) {
      const wrap = el('div', 'seg partial');
      const partialLine = el('div', 'src');
      if (state.partial.speaker) {
        partialLine.appendChild(el('span', 'spk', state.partial.speaker + ' · '));
      }
      partialLine.appendChild(document.createTextNode(state.partial.text));
      wrap.appendChild(partialLine);
      els.subs.appendChild(wrap);
    }
    els.subs.scrollTop = els.subs.scrollHeight;
  }

  function syncHistoryButton() {
    if (!els.histBtn) return;
    const count = state.qaHistory.length;
    const showBtn = count > 0 && !state.qaVisible;
    els.histBtn.classList.toggle('show', showBtn);
    if (showBtn) {
      els.histBtn.textContent = `历史(${count})`;
    }
  }

  function renderQA() {
    if (!els.qa) return;
    syncHistoryButton();
    const prevScroll = els.qa.scrollTop;
    const showingHistory = state.qaVisible && state.qaIndex >= 0 && state.qaIndex < state.qaHistory.length;
    const qa = showingHistory ? state.qaHistory[state.qaIndex] : state.qaPending;

    els.qa.textContent = '';
    if (!qa) {
      els.qa.classList.remove('show');
      return;
    }
    els.qa.classList.add('show');

    const head = el('div', 'qa-head');
    head.appendChild(el('span', 'tag' + (qa.manual ? ' manual' : ''), qa.manual ? '手动问答' : '老师提问'));
    if (qa.speaker) {
      head.appendChild(el('span', 'ai-tag', qa.speaker));
    } else {
      head.appendChild(el('span', 'ai-tag', qa.manual ? '已触发' : 'AI 识别'));
    }
    if (showingHistory && state.qaPending) {
      head.appendChild(el('span', 'checking', '检测新提问…'));
    } else if (qa.streaming) {
      head.appendChild(el('span', 'checking', '流式生成中…'));
    }

    const total = state.qaHistory.length;
    if (showingHistory && total > 1) {
      const nav = el('span', 'qa-nav');
      const prevBtn = el('button', '', '◀');
      prevBtn.title = '上一条问答';
      prevBtn.disabled = state.qaIndex <= 0;
      prevBtn.addEventListener('click', () => {
        if (state.qaIndex > 0) {
          state.qaIndex -= 1;
          renderQA();
        }
      });
      const page = el('span', 'page', `${state.qaIndex + 1}/${total}`);
      const nextBtn = el('button', '', '▶');
      nextBtn.title = '下一条问答';
      nextBtn.disabled = state.qaIndex >= total - 1;
      nextBtn.addEventListener('click', () => {
        if (state.qaIndex < state.qaHistory.length - 1) {
          state.qaIndex += 1;
          renderQA();
        }
      });
      nav.appendChild(prevBtn);
      nav.appendChild(page);
      nav.appendChild(nextBtn);
      head.appendChild(nav);
    }

    const close = el('button', 'qa-close' + (!(showingHistory && total > 1) ? ' alone' : ''), '✕ 收起');
    close.addEventListener('click', () => {
      if (showingHistory) {
        state.qaVisible = false;
      } else {
        state.qaPending = null;
      }
      renderQA();
    });
    head.appendChild(close);
    els.qa.appendChild(head);

    if (qa.question_en) els.qa.appendChild(el('div', 'q-en', qa.question_en));
    if (qa.question_zh) {
      els.qa.appendChild(el('div', 'q-zh', qa.question_zh));
    } else {
      els.qa.appendChild(el('div', 'q-zh pending', qa.pending ? '正在判断并翻译问题…' : '问题翻译生成中…'));
    }

    const ans = el('div', 'qa-answer');
    ans.appendChild(el('div', 'a-label', '参考答案（AI 生成，仅供参考）'));
    const hasAnswer = !!(qa.answer_zh || qa.answer_en);
    if (!hasAnswer && (qa.pending || qa.streaming)) {
      ans.appendChild(el('div', 'a-pending', '正在生成参考答案…'));
    } else if (hasAnswer) {
      if (qa.answer_zh) ans.appendChild(el('div', 'a-zh', qa.answer_zh));
      if (qa.answer_en) ans.appendChild(el('div', 'a-en', qa.answer_en));
    } else {
      ans.appendChild(el('div', 'a-pending', '未能生成参考答案，请点「答上句」重试。'));
    }
    els.qa.appendChild(ans);
    els.qa.scrollTop = prevScroll;
  }

  function upsertConfirmedQA(msg, streaming) {
    let idx = state.qaHistory.findIndex((item) => item.id === msg.id);
    if (idx === -1) {
      const entry = {
        id: msg.id,
        manual: !!msg.manual,
        speaker: msg.speaker || '',
        question_en: msg.question_en || '',
        question_zh: msg.question_zh || '',
        answer_zh: msg.answer_zh || '',
        answer_en: msg.answer_en || '',
        streaming: !!streaming,
      };
      state.qaHistory.push(entry);
      if (state.qaHistory.length > MAX_QA_HISTORY) {
        state.qaHistory.shift();
        if (state.qaIndex > 0) state.qaIndex -= 1;
      }
      idx = state.qaHistory.length - 1;
      state.qaIndex = idx;
      state.qaVisible = true;
    } else {
      const entry = state.qaHistory[idx];
      if (msg.question_en) entry.question_en = msg.question_en;
      if (msg.question_zh) entry.question_zh = msg.question_zh;
      if (msg.answer_zh) entry.answer_zh = msg.answer_zh;
      if (msg.answer_en) entry.answer_en = msg.answer_en;
      if (msg.speaker) entry.speaker = msg.speaker;
      entry.streaming = !!streaming;
    }
    if (state.qaPending && state.qaPending.id === msg.id) {
      state.qaPending = null;
    }
  }

  function setOverlayStatus(status, message) {
    state.status = status;
    if (!els.dot) return;
    els.dot.className = 'dot' + (status === 'running' ? ' running' : status === 'error' ? ' error' : '');
    let text = message || '';
    if (!text) {
      if (status === 'running') text = '正在监听并翻译…';
      else if (status === 'stopped') text = '已停止';
      else if (status === 'error') text = '出错';
      else text = '等待开始…';
    }
    els.status.textContent = text;
    els.status.title = text;
  }

  function setHint(text) {
    if (els.hint) els.hint.textContent = text || '';
  }

  // ---------- 抓取 Teams 自带实时字幕（默认模式） ----------
  const CAPTION_SELECTOR = '[data-tid="closed-caption-text"]';
  const AUTHOR_SELECTOR = '[data-tid="author"]';
  let captionWatcher = null;

  function normalizeCaptionText(v) {
    return String(v || '')
      .replace(/\s+/g, ' ')
      .replace(/\u00a0/g, ' ')
      .trim();
  }

  function findCaptionSpeaker(node) {
    let cur = node;
    for (let depth = 0; cur && depth < 12; depth += 1) {
      const author = cur.querySelector ? cur.querySelector(AUTHOR_SELECTOR) : null;
      if (author && author.textContent && author.textContent.trim()) {
        return normalizeCaptionText(author.textContent);
      }
      cur = cur.parentElement;
    }
    const wrap =
      node.closest &&
      node.closest('[data-tid="closed-captions-v2-items-renderer"], [class*="ChatMessageCompact"]');
    const author = wrap ? wrap.querySelector(AUTHOR_SELECTOR) : null;
    return author && author.textContent ? normalizeCaptionText(author.textContent) : '';
  }

  function emitCaptionLine(text, speaker) {
    chrome.runtime
      .sendMessage({ target: 'background', type: 'caption-line', text, speaker: speaker || '' })
      .catch(() => {});
  }

  function startCaptionWatcher() {
    if (captionWatcher) return;
    const tracked = new Map();
    const seen = new Map();
    const watcher = {
      observer: null,
      scanTimer: 0,
      hintTimer: 0,
      hintText: '',
      tracked,
      seen,
      scheduleScan() {
        window.clearTimeout(watcher.scanTimer);
        watcher.scanTimer = window.setTimeout(scanCaptionNodes, 50);
      },
    };
    captionWatcher = watcher;

    function clearWatcherHint() {
      if (watcher.hintText && els.hint && els.hint.textContent === watcher.hintText) {
        setHint('');
      }
      watcher.hintText = '';
    }

    function commitCaption(state) {
      const fp = (state.speakerKey || '') + '|' + state.text.toLowerCase();
      const now = Date.now();
      state.emittedFp = fp;
      state.timer = 0;
      if (seen.has(fp) && now - seen.get(fp) < 120000) return;
      seen.set(fp, now);
      clearWatcherHint();
      emitCaptionLine(state.text, state.speaker);
    }

    function scheduleFinalize(node, state) {
      const now = Date.now();
      // 更快定稿：句末标点 400ms，逗号/分号 550ms，其他 800ms；最长等待 2.5s 强制提交
      let settle = 800;
      if (/[.?!。？！]$/.test(state.text)) settle = 400;
      else if (/[,;:，；：]$/.test(state.text)) settle = 550;
      const remaining = Math.max(0, 2500 - (now - state.firstSeenAt));
      const delay = Math.min(settle, remaining);
      const token = {};
      state.token = token;
      state.timer = window.setTimeout(() => finalizeCaption(node, token), Math.max(0, delay));
    }

    function showPartialCaption(text, speaker) {
      if (!els.subs) return;
      if (state.partial && state.partial.text === text && state.partial.speaker === (speaker || '')) return;
      state.partial = { text, speaker: speaker || '', fromCaptions: true };
      renderSubs();
    }

    function finalizeCaption(node, token) {
      if (captionWatcher !== watcher) return;
      const state = tracked.get(node);
      if (!state || state.token !== token || state.emittedFp) return;
      commitCaption(state);
    }

    function trackNode(node) {
      const text = normalizeCaptionText(node.textContent);
      const speaker = findCaptionSpeaker(node);
      const speakerKey = speaker.toLowerCase();
      let state = tracked.get(node);

      if (!text) {
        if (state) {
          if (state.timer) window.clearTimeout(state.timer);
          if (!state.emittedFp && state.text && state.text.length >= 2) commitCaption(state);
          tracked.delete(node);
        }
        return;
      }

      if (state) {
        if (state.emittedFp) {
          if (state.text === text && state.speakerKey === speakerKey) return;
          state = null;
        } else if (state.text === text && state.speakerKey === speakerKey) {
          return;
        }
      }

      if (state && state.timer) window.clearTimeout(state.timer);
      const now = Date.now();
      const fp = (speakerKey || '') + '|' + text.toLowerCase();
      const next = {
        text,
        speaker,
        speakerKey,
        token: null,
        timer: 0,
        firstSeenAt: state && !state.emittedFp ? state.firstSeenAt : now,
        emittedFp: '',
      };
      // 开始前已存在于页面上的旧字幕：记下指纹，不显示也不发送（避免重复翻译历史字幕）
      if (seen.has(fp) && now - seen.get(fp) < 120000) {
        next.emittedFp = fp;
        tracked.set(node, next);
        return;
      }
      tracked.set(node, next);
      clearWatcherHint();
      // 英文原文实时预览：不等定稿就先把正在增长的句子显示在悬浮窗里
      showPartialCaption(text, speaker);
      scheduleFinalize(node, next);
    }

    function scanCaptionNodes() {
      if (captionWatcher !== watcher) return;
      const nodes = document.querySelectorAll(CAPTION_SELECTOR);
      if (nodes.length > 0) clearWatcherHint();

      // 先处理已离开 DOM 但还没定稿的字幕行
      for (const [node, st] of tracked) {
        if (!node.isConnected && !st.emittedFp && st.text && st.text.length >= 2) {
          if (st.timer) window.clearTimeout(st.timer);
          commitCaption(st);
        }
      }

      // 找出当前正在增长/新出现的字幕行
      let activeNode = null;
      for (const node of nodes) {
        const text = normalizeCaptionText(node.textContent);
        if (!text) continue;
        const prev = tracked.get(node);
        if (!prev || prev.text !== text) activeNode = node;
      }
      // 出现了另一行字幕（换人/下一句开始）：上一行已经定型，立即提交，不再等 settle 计时器
      if (activeNode) {
        for (const [node, st] of tracked) {
          if (node === activeNode || st.emittedFp || !st.text || st.text.length < 2) continue;
          if (!node.isConnected || normalizeCaptionText(node.textContent) === st.text) {
            if (st.timer) window.clearTimeout(st.timer);
            commitCaption(st);
          }
        }
      }

      for (const node of nodes) trackNode(node);
      const now = Date.now();
      if (seen.size > 60) {
        for (const [fp, ts] of seen) {
          if (now - ts > 120000) seen.delete(fp);
        }
      }
    }

    // 开始前的旧字幕只记指纹不发送，避免重复翻译历史字幕
    const existing = document.querySelectorAll(CAPTION_SELECTOR);
    for (const node of existing) {
      const text = normalizeCaptionText(node.textContent);
      if (text) {
        const speaker = findCaptionSpeaker(node).toLowerCase();
        seen.set(speaker + '|' + text.toLowerCase(), Date.now());
      }
    }

    watcher.observer = new MutationObserver(() => watcher.scheduleScan());
    watcher.observer.observe(document.body || document.documentElement, {
      childList: true,
      subtree: true,
      characterData: true,
    });
    watcher.scheduleScan();

    watcher.hintTimer = window.setTimeout(() => {
      if (captionWatcher !== watcher) return;
      if (!document.querySelector(CAPTION_SELECTOR)) {
        watcher.hintText =
          '未检测到 Teams 实时字幕：请在会议中点「更多 ⋯ → 语言和语音 → 打开实时字幕」（或按 Ctrl+Shift+L），打开后字幕会自动出现在这里。';
        setHint(watcher.hintText);
      }
    }, 8000);
  }

  function stopCaptionWatcher() {
    const w = captionWatcher;
    captionWatcher = null;
    if (!w) return;
    if (w.observer) w.observer.disconnect();
    window.clearTimeout(w.scanTimer);
    window.clearTimeout(w.hintTimer);
    for (const state of w.tracked.values()) {
      if (state.timer) window.clearTimeout(state.timer);
    }
    w.tracked.clear();
    w.seen.clear();
    if (w.hintText && els.hint && els.hint.textContent === w.hintText) setHint('');
    if (state.partial) {
      state.partial = null;
      renderSubs();
    }
  }

  chrome.runtime.onMessage.addListener((msg) => {
    if (!msg || msg.target !== 'content') return;

    if (msg.type === 'caption-capture') {
      if (msg.enabled) {
        buildOverlay();
        startCaptionWatcher();
      } else {
        stopCaptionWatcher();
      }
      return;
    }

    if (msg.type === 'show-overlay') {
      buildOverlay();
      host.style.display = 'block';
      state.finals = [];
      state.partial = null;
      state.qaHistory = [];
      state.qaIndex = -1;
      state.qaVisible = false;
      state.qaPending = null;
      state.translateEnabled = true;
      setHint('');
      renderSubs();
      renderQA();
      setOverlayStatus('idle', '等待字幕…');
      applyFontSize();
      return;
    }

    buildOverlay();

    if (msg.type === 'status') {
      if (msg.status === 'error') {
        setOverlayStatus('error', msg.message || '无法连接本地服务');
      } else if (msg.status === 'running') {
        setOverlayStatus('running');
        if (msg.message) {
          setHint(msg.message);
          if (msg.message.includes('未配置 DeepSeek Key')) {
            state.translateEnabled = false;
            renderSubs();
          }
        }
      } else if (msg.status === 'stopped') {
        setOverlayStatus('stopped', '已停止');
      } else {
        setOverlayStatus(msg.status, msg.message);
      }
      return;
    }

    if (msg.type === 'subtitle') {
      if (msg.final) {
        // 抓取字幕模式可能同时在预览下一行，旧的定稿不要清掉新行的预览
        if (!state.partial || !state.partial.fromCaptions || state.partial.text === msg.text) {
          state.partial = null;
        }
        state.finals.push({ id: msg.id, text: msg.text, speaker: msg.speaker || '', zh: msg.translation || '' });
        if (state.finals.length > MAX_FINALS) state.finals.shift();
      } else {
        state.partial = { text: msg.text };
      }
      renderSubs();
      return;
    }

    if (msg.type === 'translation') {
      const seg = state.finals.find((s) => s.id === msg.id);
      if (seg) {
        seg.zh = msg.translation || '';
        renderSubs();
      }
      return;
    }

    if (msg.type === 'qa') {
      if (msg.event === 'question') {
        if (msg.manual) {
          // 手动触发：100% 展示，直接进入历史最新一条
          upsertConfirmedQA(msg, true);
        } else {
          // 自动候选：若当前正在查看真答案，只记录 qaPending 并在头部提示，绝不覆盖正在看的真答案
          state.qaPending = {
            id: msg.id,
            manual: false,
            speaker: msg.speaker || '',
            question_en: msg.question_en || '',
            question_zh: msg.question_zh || '',
            answer_zh: '',
            answer_en: '',
            pending: true,
          };
        }
        renderQA();
      } else if (msg.event === 'delta') {
        // 模型已确认是真问题并开始流式吐出：晋升进历史并实时刷新
        upsertConfirmedQA(msg, true);
        renderQA();
      } else if (msg.event === 'answer') {
        upsertConfirmedQA(msg, false);
        renderQA();
      } else if (msg.event === 'dismiss') {
        // 误报撤销：只清掉对应的 qaPending，保留正在查看的历史真答案
        if (state.qaPending && state.qaPending.id === msg.id) {
          state.qaPending = null;
          renderQA();
        }
      }
    }
  });
})();
