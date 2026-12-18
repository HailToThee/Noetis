(() => {
  'use strict';
  const bridge = window.noetisInteractive;
  const webBridge = window.noetisWeb;
  if (!bridge && !webBridge) return;
  const $ = selector => document.querySelector(selector);
  const t = (key, vars) => window.PR.t(key, vars);
  const toolbar = $('#interactiveToolbar'), pane = $('#panes');
  const status = $('#interactiveStatus'), language = $('#interactiveLanguage');
  const translate = $('#interactiveTranslate'), retry = $('#interactiveRetry');
  const tabs = new Map();
  const webTabs = new Map();
  let active, covered, paused = false;

  function coverSnapshot() {
    const entry = tabs.get(active);
    const next = !paused && entry && !entry.inline && !entry.error ? active : undefined;
    if (next === covered) return;
    if (covered) window.noetisTabs.setSnapshotCovered(covered, false);
    covered = next;
    if (covered) window.noetisTabs.setSnapshotCovered(covered, true);
  }

  function display() {
    const entry = tabs.get(active);
    const shown = !!entry && !paused;
    if (toolbar) toolbar.hidden = !shown || !!entry?.inline;
    coverSnapshot();
    const web = webTabs.get(active);
    let displayId = null, rect = null, useWeb = false;
    if (web?.shown && web.loaded) {
      const pr = document.getElementById('pane-' + active)?.contentWindow?.PR;
      const bounds = pr?.inlineWebBounds?.();
      if (bounds) {
        displayId = active;
        rect = { x: bounds.x, y: bounds.y, width: bounds.width, height: bounds.height };
        useWeb = true;
      }
    } else if (shown) {
      const frame = document.getElementById('pane-' + active);
      const box = entry.inline ? frame?.contentWindow?.PR?.inlineWebBounds?.() : pane.getBoundingClientRect();
      if (box) {
        displayId = active;
        rect = { x: box.x, y: box.y, width: box.width, height: box.height };
      }
    }
    if (displayId) {
      const target = useWeb ? webBridge : bridge;
      if (target?.display) void target.display(displayId, rect).catch(() => {});
    } else if (webBridge?.display) {
      void webBridge.display(null, null).catch(() => {});
    } else if (bridge?.display) {
      void bridge.display(null, null).catch(() => {});
    }
  }

  function render() {
    const entry = tabs.get(active);
    if (!entry) return;
    coverSnapshot();
    if (status) status.textContent = entry.notice || (entry.error ? t('交互网页加载失败')
      : !entry.ready ? t('正在打开交互网页…')
      : entry.message && ['queued', 'running', 'partial', 'error', 'confirm'].includes(entry.job) ? entry.message
      : entry.count ? t('已载入 {n} 条译文', { n: entry.count }) : t('暂无译文'));
    if (entry.archiving && !entry.notice) status.textContent = t('正在保存离线资源…');
    if (entry.offline) status.textContent = (entry.missing ? t('离线 · 部分资源缺失') : t('离线')) + ' · ' + status.textContent;
    const archive = $('#interactiveArchive'), network = $('#interactiveNetwork'), visible = $('#interactiveVisible');
    if (archive) {
      archive.hidden = !!entry.offline;
      archive.disabled = !entry.ready || entry.saving || entry.archiving;
    }
    if (network) {
      network.hidden = !entry.hasArchive;
      network.textContent = entry.offline ? t('切回联网') : t('打开离线网页');
    }
    if (visible) visible.disabled = !entry.ready || entry.translating;
    if (language) {
      language.textContent = entry.translated ? t('显示原文') : t('显示译文');
      language.disabled = !entry.ready || !entry.count;
    }
    if (translate) translate.disabled = !entry.ready || ['queued', 'running'].includes(entry.job);
    if (retry) retry.hidden = !entry.error;
  }

  function drop(id, switching = false) {
    clearTimeout(tabs.get(id)?.suspendTimer);
    const hadOld = tabs.delete(id);
    const hadWeb = webTabs.delete(id);
    if (hadWeb && webBridge?.close) void webBridge.close(id).catch(() => {});
    if (!switching) void display();
    return hadOld && bridge?.close ? bridge.close(id).catch(() => {}) : Promise.resolve();
  }

  async function open(id, mode, translated = true, inline = false) {
    if (!bridge) return;
    const old = tabs.get(id);
    if (old) {
      if (inline === old.inline) return;
      old.inline = inline; old.translated = translated;
      render(); void display(); void bridge.language(id, translated).catch(() => {});
      return;
    }
    const entry = { translated, mode, inline };
    tabs.set(id, entry);
    render();
    void display();
    try { await bridge.open(id, mode); if (tabs.get(id) === entry) await bridge.language(id, entry.translated); }
    catch {
      if (tabs.get(id) === entry) { entry.error = true; render(); if (inline) document.getElementById('pane-' + id)?.contentWindow.PR?.inlineWebFailed?.(); }
    }
  }

  const readerFor = id => document.getElementById('pane-' + id)?.contentWindow.PR;
  async function translateLabels(id, entry) {
    if (entry.labelBusy || active !== id || !entry.translated) return;
    entry.labelBusy = true;
    try {
      while (entry.labelQueue.size && tabs.get(id) === entry && active === id && entry.translated) {
        const batch = []; let size = 0;
        for (const text of entry.labelQueue) {
          if (batch.length === 96 || size + text.length > 12000) break;
          batch.push(text); size += text.length; entry.labelQueue.delete(text);
        }
        await window.noetisTabs.translateVisible(id, batch);
      }
    } catch (err) {
      entry.notice = err.message; if (active === id) render();
    } finally { entry.labelBusy = false; }
  }
  bridge?.onLabels(({id, texts}) => {
    const entry = tabs.get(id);
    if (!entry?.translated || id !== active) return;
    entry.labelQueue ||= new Set();
    for (const t of texts) if (entry.labelQueue.size < 500) entry.labelQueue.add(t);
    void translateLabels(id, entry);
  });
  bridge?.onSelection(message => {
    if (message.id !== active || !tabs.get(active)?.inline) return;
    readerFor(active)?.receiveLiveSelection?.(message);
  });
  bridge?.onState(value => {
    const entry = tabs.get(value.id);
    if (!entry) return;
    const notifyReady = entry.inline && value.ready && !entry.ready;
    Object.assign(entry, value);
    if (notifyReady) readerFor(value.id)?.syncLiveMarks?.(true);
    if (entry.inline && entry.error) document.getElementById('pane-' + value.id)?.contentWindow.PR?.inlineWebFailed?.();
    if (active === value.id) render();
  });
  webBridge?.onState(state => {
    if (!state || !state.id) return;
    const entry = webTabs.get(state.id);
    if (entry) entry.state = state;
    readerFor(state.id)?.onWebState?.(state);
    if (state.error) readerFor(state.id)?.inlineWebFailed?.();
  });
  webBridge?.onSynced(result => {
    if (!result || !result.id) return;
    readerFor(result.id)?.onWebSynced?.(result);
  });
  webBridge?.onSelection(message => {
    if (!message || message.id !== active) return;
    readerFor(active)?.receiveWebSelection?.(message);
  });
  webBridge?.onBarPick(message => {
    if (!message || message.id !== active) return;
    readerFor(active)?.receiveWebBarPick?.(message);
  });
  bridge?.onShortcut(event => window.noetisTabs.keyboard({ ...event, preventDefault() {}, stopImmediatePropagation() {} }));
  if (language) language.onclick = () => {
    const entry = tabs.get(active);
    if (!entry) return;
    entry.translated = !entry.translated;
    render();
    void bridge.language(active, entry.translated).catch(() => {});
  };
  const snapshot = $('#interactiveSnapshot');
  if (snapshot) snapshot.onclick = async () => {
    const id = active;
    await drop(id);
    const reader = document.getElementById('pane-' + id)?.contentWindow.PR;
    if (reader && !reader.syncInlineWeb?.()) reader.loadWebSnapshot?.();
  };
  async function reopen(id, mode) {
    await drop(id, true);
    if (id === active) await open(id, mode);
  }
  if (retry) retry.onclick = () => void reopen(active, tabs.get(active)?.mode);
  const networkBtn = $('#interactiveNetwork');
  if (networkBtn) networkBtn.onclick = () => void reopen(active, tabs.get(active)?.offline ? 'online' : 'offline');
  const archiveBtn = $('#interactiveArchive');
  if (archiveBtn) archiveBtn.onclick = async () => {
    const id = active, entry = tabs.get(id);
    if (!entry) return;
    entry.saving = true; entry.notice = t('正在保存离线资源…'); render();
    try {
      const result = await bridge.archive(id);
      entry.notice = t('已保存 {n} 项资源，跳过 {m} 项', {n:result.count, m:result.missed});
    } catch (error) { entry.notice = error.message; }
    finally { entry.saving = false; if (id === active) render(); }
  };
  const visibleBtn = $('#interactiveVisible');
  if (visibleBtn) visibleBtn.onclick = async () => {
    const id = active, entry = tabs.get(id);
    if (!entry) return;
    entry.translating = true; entry.notice = t('正在翻译画面文字…'); render();
    try {
      const texts = await bridge.visibleTexts(id);
      const result = texts.length ? await window.noetisTabs.translateVisible(id, texts) : {count:0};
      entry.notice = t('已补译 {n} 条画面文字', {n:result.count});
    } catch (error) { entry.notice = error.message; }
    finally { entry.translating = false; if (id === active) { render(); void display(); } }
  };
  if (translate) translate.onclick = async () => {
    const id = active;
    paused = true;
    await display();
    try { await window.noetisTabs.translateInteractive(id); }
    finally { paused = false; render(); void display(); }
  };
  new ResizeObserver(() => void display()).observe(pane);
  function scheduleRelease(id) {
    const entry = tabs.get(id);
    if (!entry || entry.suspended) return;
    clearTimeout(entry.suspendTimer);
    entry.suspendTimer = setTimeout(() => {
      if ((active === id && !document.hidden) || tabs.get(id) !== entry) return;
      if (entry.saving || entry.translating) { scheduleRelease(id); return; }
      entry.suspended = true;
      void bridge.close(id).catch(() => {});
    }, 15000);
  }
  function select(id) {
    if (active !== id) { readerFor(active)?.closeLiveSelection?.(); scheduleRelease(active); }
    active = id;
    const entry = tabs.get(id);
    clearTimeout(entry?.suspendTimer);
    if (entry?.suspended) {
      tabs.delete(id);
      void open(id, entry.mode, entry.translated, entry.inline);
    }
    const web = webTabs.get(id);
    if (web?.state) readerFor(id)?.onWebState?.(web.state);
    document.getElementById('pane-' + id)?.contentWindow.PR?.syncInlineWeb?.();
    render(); void display();
  }
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) scheduleRelease(active);
    else select(active);
  });
  function webInline(id, wanted, opts) {
    if (!webBridge) return false;
    let entry = webTabs.get(id);
    if (!wanted) {
      if (entry) entry.shown = false;
      void display();
      return true;
    }
    if (!entry) {
      entry = { shown: true, opening: false, loaded: false, state: null };
      webTabs.set(id, entry);
    }
    entry.shown = true;
    if (id === active && !entry.opening && !entry.loaded) {
      entry.opening = true;
      Promise.resolve()
        .then(() => webBridge.open(id, opts?.mode || 'online'))
        .then(state => {
          if (webTabs.get(id) !== entry) return;
          entry.opening = false;
          entry.loaded = true;
          if (state) { entry.state = state; readerFor(id)?.onWebState?.(state); }
          void display();
        })
        .catch(error => {
          if (webTabs.get(id) !== entry) return;
          entry.opening = false;
          entry.error = error;
          readerFor(id)?.inlineWebFailed?.();
        });
    }
    void display();
    return true;
  }
  function inline(id, wanted, language) {
    const entry = tabs.get(id);
    if (entry && !entry.inline) return false;
    if (!wanted) { if (entry) void drop(id); return false; }
    if (id !== active) return true;
    if (!entry) void open(id, undefined, language, true);
    else if (entry.translated !== language) {
      entry.translated = language;
      void bridge.language(id, language).catch(() => {});
    }
    return !entry?.error;
  }
  window.noetisLiveTabs = {
    open, drop, select, inline, webInline,
    reposition: id => { if (id === active) void display(); },
  };
})();
