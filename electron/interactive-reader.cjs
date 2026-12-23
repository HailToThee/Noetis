const path = require('node:path');
const archive = require('./interactive-archive.cjs');
const { createHash, randomUUID } = require('node:crypto');
const { webUrl, isolateSession } = require('./interactive-network.cjs');

function translations(paper) {
  const pairs = [];
  for (const block of paper.blocks || []) {
    for (const run of block.web_runs || []) {
      if (typeof run.en === 'string' && typeof run.zh === 'string') pairs.push([run.en, run.zh]);
    }
  }
  return pairs.concat(Object.entries(paper.web_visible?.[paper.meta?.target || 'zh'] || {}));
}

function selectionRuns(paper) {
  const result = [];
  for (const b of paper.blocks || []) {
    let en = 0, zh = 0;
    for (const run of b.web_runs || []) {
      if (typeof run.en !== "string") continue;
      result.push([b.id, run.en, en, zh]);
      en += run.en.length; zh += (run.zh ?? run.en).length;
    }
  }
  return result;
}

function cleanToolbarFonts(raw) {
  const fonts = {};
  if (!raw || typeof raw !== "object") return fonts;
  for (const key of ["zh", "en", "ui"]) {
    if (typeof raw[key] === "string") {
      const value = raw[key].trim().slice(0, 300);
      if (value) fonts[key] = value;
    }
  }
  return fonts;
}

function cleanToolbarString(value, limit) {
  return typeof value === "string" ? value.trim().slice(0, limit) : "";
}

function fitBounds(bounds, size, zoom) {
  if (!bounds || !['x', 'y', 'width', 'height'].every(key => Number.isFinite(bounds[key]))) return null;
  const y = Math.max(36, Math.min(size.height, Math.round(bounds.y * zoom)));
  const x = Math.max(0, Math.min(size.width, Math.round(bounds.x * zoom)));
  const width = Math.min(size.width - x, Math.round(bounds.width * zoom));
  const height = Math.min(size.height - y, Math.round(bounds.height * zoom));
  return width > 0 && height > 0 ? { x, y, width, height } : null;
}

function navigationHistory(contents) {
  return contents.navigationHistory || null;
}

function canGoBack(contents) {
  try {
    const history = navigationHistory(contents);
    if (history && typeof history.canGoBack === 'function') return history.canGoBack() === true;
    if (typeof contents.canGoBack === 'function') return contents.canGoBack() === true;
  } catch { /* Navigation history may not be ready yet. */ }
  return false;
}

function canGoForward(contents) {
  try {
    const history = navigationHistory(contents);
    if (history && typeof history.canGoForward === 'function') return history.canGoForward() === true;
    if (typeof contents.canGoForward === 'function') return contents.canGoForward() === true;
  } catch { /* Navigation history may not be ready yet. */ }
  return false;
}

function register({ app, ipcMain, WebContentsView, session, trustedWindow, backendJson, getWindow, shell }) {
  const entries = new Map();
  const guestSessions = new Map();
  const toolbar = require("./selection-overlay.cjs")({WebContentsView, ipcMain, getWindow});
  let active, bounds;
  let backendToken = "";

  function send(entry) {
    if (entries.get(entry.id) !== entry || entry.window.isDestroyed()) return;
    const contents = entry.window.webContents;
    if (!contents.isDestroyed()) {
      contents.send('noetis:interactive-state', { id: entry.id, ready: entry.ready, error: entry.error,
        count: entry.pairs.length, job: entry.job, message: entry.message, offline: entry.offline,
        missing: entry.missing, hasArchive: entry.hasArchive, archiving: !!entry.saving });
    }
  }

  function webState(entry) {
    const contents = entry?.contents;
    if (!contents || (typeof contents.isDestroyed === 'function' && contents.isDestroyed())) return null;
    let url = '', title = '';
    try { url = typeof contents.getURL === 'function' ? contents.getURL() : ''; } catch {}
    try { title = typeof contents.getTitle === 'function' ? contents.getTitle() : ''; } catch {}
    if (!url && entry.url) url = entry.url.href;
    if (!title && entry.titleFallback) title = entry.titleFallback;
    return {
      url,
      title,
      canGoBack: canGoBack(contents),
      canGoForward: canGoForward(contents),
      loading: typeof contents.isLoading === 'function' ? contents.isLoading() === true : !!entry.loading,
      ready: !!entry.ready,
      error: !!entry.error,
    };
  }

  function broadcastState(entry) {
    if (!entry || entries.get(entry.id) !== entry || !entry.window || entry.window.isDestroyed()) return;
    const state = webState(entry);
    if (!state) return;
    const sender = entry.window.webContents;
    if (typeof sender.isDestroyed === 'function' && sender.isDestroyed()) return;
    sender.send('noetis:web-state', { id: entry.id, ...state });
  }

  function matchesSource(entry, raw) {
    try {
      const current = new URL(raw), source = entry.sourceUrl;
      return current.origin === source.origin && current.pathname === source.pathname;
    } catch { return false; }
  }

  function show() {
    const window = getWindow();
    if (!window || window.isDestroyed()) return;
    const [width, height] = window.getContentSize();
    const rect = fitBounds(bounds, { width, height }, window.webContents.getZoomFactor());
    for (const entry of entries.values()) {
      if (!entry.view) continue;
      const windowVisible = typeof window.isVisible !== 'function' || window.isVisible();
      const minimized = typeof window.isMinimized === 'function' && window.isMinimized();
      const visible = Boolean(entry.id === active && rect && entry.ready && !entry.error && windowVisible && !minimized);
      if (entry.id === active && rect && (!entry.rect || Object.keys(rect).some(key => rect[key] !== entry.rect[key]))) {
        entry.view.setBounds(rect);
        entry.rect = rect;
      }
      if (visible === entry.visible) continue;
      entry.visible = visible;
      entry.view.setVisible(visible);
      if (!visible && (entry.selectionToken || entry.webBarShown)) {
        toolbar.hide();
        entry.selectionToken = null;
        entry.webBarShown = false;
      }
      if (entry.ready && entry.contents && !entry.contents.isDestroyed()) entry.contents.send('noetis:interactive-visibility', visible);
    }
  }

  function close(id) {
    const entry = entries.get(id);
    if (!entry) return;
    if (entry.selectionToken || entry.webBarShown) toolbar.hide();
    entries.delete(id);
    entry.abort.abort();
    clearInterval(entry.timer);
    clearTimeout(entry.archiveTimer);
    clearTimeout(entry.extractTimer);
    if (entry.offlineSession && entry.contents && !entry.contents.isDestroyed()) {
      entry.contents.once('destroyed', () => entry.offlineSession.protocol.unhandle('https'));
    }
    if (entry.view && !entry.window.isDestroyed()) entry.window.contentView.removeChildView(entry.view);
    if (entry.contents && !entry.contents.isDestroyed()) entry.contents.close();
  }

  function reset() {
    for (const id of entries.keys()) close(id);
    toolbar.destroy();
    active = undefined;
    bounds = undefined;
  }

  const boundWindows = new WeakSet();
  function bind(window) {
    if (boundWindows.has(window)) return;
    boundWindows.add(window);
    for (const event of ['resize', 'show', 'hide', 'minimize', 'restore']) window.on(event, show);
    window.on('closed', reset);
    window.webContents.on('did-start-navigation', details => {
      if (details.isMainFrame && !details.isSameDocument) reset();
    });
  }

  function apply(entry) {
    if (!entry.ready || !entry.contents || entry.contents.isDestroyed()) return;
    const current = entry.contents.getURL();
    if (!matchesSource(entry, current)) return;
    entry.contents.send('noetis:interactive-text', entry.pairs, entry.supplemental, entry.runs);
    entry.contents.send('noetis:interactive-language', entry.translated);
  }

  async function refresh(entry) {
    if (entry.refreshing || entries.get(entry.id) !== entry) return;
    entry.refreshing = true;
    try {
      const versions = await backendJson(`${entry.api}/versions`);
      if (versions.paper === entry.paperVersion && versions.job === entry.jobVersion) return;
      if (versions.paper !== entry.paperVersion) {
        const result = await backendJson(`${entry.api}/part/paper`);
        entry.pairs = translations(result.data || {});
        entry.runs = selectionRuns(result.data || {});
        entry.supplemental = Object.keys(result.data?.web_visible?.[result.data?.meta?.target || 'zh'] || {});
        entry.paperVersion = result.version;
        apply(entry);
      }
      if (versions.job !== entry.jobVersion) {
        const result = await backendJson(`${entry.api}/part/job`);
        entry.job = result.data?.state;
        entry.message = result.data?.message;
        entry.jobVersion = result.version;
      }
      send(entry);
    } catch { /* 等待后端重新连接时，保留上次保存的译文。 */ }
    finally { entry.refreshing = false; }
  }

  async function ensureBackendToken() {
    if (backendToken) return backendToken;
    const info = await backendJson('/api/library');
    if (typeof info?.token === 'string') backendToken = info.token;
    return backendToken;
  }

  async function uploadWebContext(entry, payload) {
    const token = await ensureBackendToken();
    if (!token) throw new Error('Backend token unavailable');
    return backendJson(`${entry.api}/web-context`, token, {
      url: payload.url,
      title: payload.title,
      description: payload.description || '',
      text: payload.text,
    });
  }

  async function extractEntry(entry, { force = false, auto = false } = {}) {
    const contents = entry.contents;
    if (!contents || contents.isDestroyed()) throw new Error('Page is not open');
    let raw;
    if (typeof contents.executeJavaScriptInIsolatedWorld === 'function') {
      raw = await contents.executeJavaScriptInIsolatedWorld(999, [{
        code: 'globalThis.noetisExtractWebPage ? globalThis.noetisExtractWebPage() : null',
      }]);
    } else if (typeof contents.executeJavaScript === 'function') {
      raw = await contents.executeJavaScript('globalThis.noetisExtractWebPage ? globalThis.noetisExtractWebPage() : null');
    }
    if (!raw || typeof raw.text !== 'string' || !raw.text.trim()) {
      throw new Error('No readable article text');
    }
    const url = typeof raw.url === 'string' && raw.url ? raw.url : contents.getURL();
    const title = typeof raw.title === 'string' ? raw.title : (typeof contents.getTitle === 'function' ? contents.getTitle() : '');
    const description = typeof raw.description === 'string' ? raw.description : '';
    const hash = createHash('sha256').update(url + '\0' + raw.text).digest('hex');
    const result = {
      ok: true,
      url,
      title,
      description,
      text: raw.text,
      chars: raw.text.length,
      bytes: Buffer.byteLength(raw.text, 'utf8'),
      hash,
      changed: entry.lastUploadHash !== hash,
      deduped: false,
    };
    if (!force && entry.lastUploadHash === hash) {
      result.deduped = true;
      result.synced = entry.lastSync || null;
      return result;
    }
    try {
      const synced = await uploadWebContext(entry, { url, title, description, text: raw.text });
      entry.lastUploadHash = hash;
      entry.lastSync = synced;
      result.synced = synced;
      if (entry.window && !entry.window.isDestroyed()) {
        entry.window.webContents.send('noetis:web-synced', { id: entry.id, ...synced });
      }
    } catch (error) {
      result.syncError = error.message;
      if (!auto) throw error;
    }
    return result;
  }

  function scheduleExtract(entry) {
    clearTimeout(entry.extractTimer);
    entry.extractTimer = setTimeout(() => {
      entry.extractTimer = null;
      if (entries.get(entry.id) !== entry || !entry.contents || entry.contents.isDestroyed()) return;
      void extractEntry(entry, { auto: true }).catch(() => {});
    }, 700);
  }

  async function openEntry(id, mode, webMode) {
    if (entries.has(id)) {
      const entry = entries.get(id);
      if (webMode) entry.webMode = true;
      send(entry);
      return entry;
    }
    const window = getWindow();
    bind(window);
    const entry = {
      id, window, api: `/api/p/${id}`, pairs: [], ready: false, translated: true, visible: false,
      abort: new AbortController(), urls: new Map(), dir: path.join(app.getPath('userData'), 'OfflineWeb', id),
      webMode: !!webMode, selectionToken: null, webSelectionToken: null, webBarShown: false,
      lastUploadHash: "", lastSync: null, loading: false,
    };
    entries.set(id, entry);
    try {
      const { data: paper, version } = await backendJson(`${entry.api}/part/paper`);
      if (entries.get(id) !== entry || window.isDestroyed()) return entry;
      const url = webUrl(paper?.meta?.live_url || paper?.meta?.interactive_url || paper?.meta?.url);
      if (paper?.meta?.source_type !== 'web' || !url) throw new Error('This article needs a public URL');
      const initialUrl = url.href;
      const archiveUrl = new URL(url.href);
      archiveUrl.hash = '';
      entry.sourceUrl = new URL(url.href);
      entry.url = archiveUrl;
      entry.pairs = translations(paper);
      entry.runs = selectionRuns(paper);
      entry.supplemental = Object.keys(paper.web_visible?.[paper.meta?.target || 'zh'] || {});
      entry.paperVersion = version;
      entry.titleFallback = String(paper.meta?.title_en || paper.meta?.title_zh || '');
      // Per-site browser session; isolated from the user's normal browser.
      const index = await archive.read(entry.dir, archiveUrl.href);
      if (entries.get(id) !== entry) return entry;
      entry.hasArchive = !!index;
      entry.offline = !!index && mode !== 'online';
      const sessionKey = entry.webMode ? 'web' : url.origin;
      let guest = guestSessions.get(sessionKey);
      if (entry.offline) {
        guest = session.fromPartition('noetis-local-' + randomUUID());
        entry.offlineSession = guest;
        isolateSession(guest, url, index);
        archive.replay(guest, entry.dir, index, () => {
          if (!entry.missing) { entry.missing = true; send(entry); }
        });
      } else if (!guest) {
        const partition = entry.webMode
          ? 'persist:noetis-web'
          : `persist:noetis-interactive-${createHash('sha256').update(url.origin).digest('hex')}`;
        guest = session.fromPartition(partition);
        if (entry.webMode && typeof guest.getUserAgent === 'function' && typeof guest.setUserAgent === 'function') {
          const ua = String(guest.getUserAgent() || '')
            .replace(/\s+Electron\/[^\s]+/g, '')
            .replace(/\s+Noetis\/[^\s]+/g, '')
            .replace(/\s{2,}/g, ' ')
            .trim();
          if (ua) guest.setUserAgent(ua);
        }
        isolateSession(guest, url, false, { allowWrite: entry.webMode });
        function record(details) {
          const owner = [...entries.values()].find(e => e.contents?.id === details.webContentsId);
          if (!owner || owner.urls.size >= archive.maxFiles || details.method !== 'GET' || !webUrl(details.url)) return;
          owner.urls.set(details.url, details.redirectURL || null);
        }
        guest.webRequest.onResponseStarted(record);
        guest.webRequest.onBeforeRedirect(record);
        guestSessions.set(sessionKey, guest);
      }
      const preloadList = typeof guest.getPreloadScripts === 'function' ? guest.getPreloadScripts() : [];
      if (typeof guest.registerPreloadScript === 'function' &&
          !preloadList.some(s => s.filePath === path.join(__dirname, 'interactive-labels.cjs'))) {
        for (const file of ['interactive-canvas.cjs', 'interactive-labels.cjs']) {
          guest.registerPreloadScript({ type: 'frame', filePath: path.join(__dirname, file) });
        }
      }
      const view = new WebContentsView({ webPreferences: {
        session: guest, contextIsolation: true, nodeIntegration: false, sandbox: true,
        preload: path.join(__dirname, 'interactive-page.js'),
      } });
      const contents = view.webContents;
      Object.assign(entry, { view, contents });
      view.setVisible(false);
      window.contentView.addChildView(view);
      show();
      if (id === active) toolbar.warm(window);

      contents.setWindowOpenHandler(({ url: target }) => {
        const next = webUrl(target);
        if (next) void contents.loadURL(next.href).catch(() => {});
        return { action: 'deny' };
      });
      contents.on('will-navigate', details => {
        if (!webUrl(details.url)) details.preventDefault();
      });
      contents.on('will-redirect', details => {
        if (details.isMainFrame !== false && !webUrl(details.url)) details.preventDefault();
      });
      contents.on('will-attach-webview', event => event.preventDefault());
      contents.ipc.on('noetis:label-batch', (event, texts) => {
        if (entry.webMode || !entry.visible || active !== id || !entry.translated || event.senderFrame !== contents.mainFrame || !matchesSource(entry, contents.getURL())) return;
        if (!Array.isArray(texts) || texts.length > 96 || texts.some(t => typeof t !== 'string' || t.length > 1500) || texts.join('').length > 12000) return;
        window.webContents.send('noetis:label-batch', { id, texts });
      });
      contents.ipc.on('noetis:guest-selection', (event, selection) => {
        if (entry.webMode || !entry.visible || active !== id || event.senderFrame !== contents.mainFrame || !matchesSource(entry, contents.getURL())) return;
        toolbar.hide();
        entry.selectionToken = selection ? randomUUID() : null;
        window.webContents.send('noetis:reader-selection', { id, token: entry.selectionToken, selection,
          scale: contents.getZoomFactor() / window.webContents.getZoomFactor() });
      });
      contents.ipc.on('noetis:web-selection', (event, raw) => {
        if (!entry.visible || active !== id || event.senderFrame !== contents.mainFrame) return;
        let selection = null;
        if (raw && typeof raw === 'object' && typeof raw.quote === 'string' && raw.quote.trim()) {
          if (raw.quote.length > 24000) return;
          const rect = raw.rect && typeof raw.rect === 'object' ? raw.rect : null;
          if (!rect || !['x', 'y', 'width', 'height'].every(key => Number.isFinite(rect[key]))) return;
          selection = {
            quote: raw.quote.slice(0, 24000),
            context: typeof raw.context === 'string' ? raw.context.slice(0, 4000) : '',
            rect: { x: rect.x, y: rect.y, width: rect.width, height: rect.height },
            url: typeof raw.url === 'string' ? raw.url.slice(0, 2048) : contents.getURL(),
            title: typeof raw.title === 'string' ? raw.title.slice(0, 500) : contents.getTitle(),
          };
        }
        entry.webSelectionToken = selection ? randomUUID() : null;
        if (!selection) {
          toolbar.hide();
          entry.webBarShown = false;
        }
        const scale = contents.getZoomFactor() / (window.webContents.getZoomFactor() || 1);
        window.webContents.send('noetis:web-selection', {
          id, token: entry.webSelectionToken, selection, scale,
        });
      });
      contents.on('dom-ready', () => {
        const colors = {yellow:'#f8e6a1',green:'#c8e3b5',blue:'#bedcf2',pink:'#f2c8d9'};
        if (typeof contents.insertCSS === 'function') {
          void contents.insertCSS(Object.entries(colors).map(([c,v]) =>
            '::highlight(er-'+c+'){background-color:'+v+';color:#171717}::highlight(er-'+c+'-u){text-decoration:underline '+v+' 2px}').join('')).catch(() => {});
        }
        entry.ready = true;
        entry.error = undefined;
        show();
        if (matchesSource(entry, contents.getURL())) {
          contents.send('noetis:interactive-visibility', entry.visible);
          apply(entry);
          contents.send('noetis:selection-marks', entry.marks || []);
        }
        send(entry);
        broadcastState(entry);
      });
      const failed = () => {
        entry.ready = false;
        entry.error = true;
        show();
        send(entry);
        broadcastState(entry);
      };
      contents.on('did-start-loading', () => {
        entry.loading = true;
        broadcastState(entry);
      });
      contents.on('did-stop-loading', () => {
        entry.loading = false;
        broadcastState(entry);
      });
      contents.on('did-navigate', (_event, url) => {
        entry.ready = true;
        entry.error = undefined;
        broadcastState(entry);
      });
      contents.on('did-navigate-in-page', (_event, url, isMainFrame) => {
        if (isMainFrame === false) return;
        broadcastState(entry);
        scheduleExtract(entry);
      });
      contents.on('page-title-updated', () => broadcastState(entry));
      contents.on('did-finish-load', () => {
        clearTimeout(entry.archiveTimer);
        broadcastState(entry);
        scheduleExtract(entry);
        if (entry.hasArchive || entry.offline || !matchesSource(entry, contents.getURL())) return;
        entry.archiveTimer = setTimeout(() => {
          if (entry.visible && ![...entries.values()].some(other => other.saving)) {
            void saveArchive(entry).catch(() => {});
          }
        }, 5000);
      });
      contents.on('render-process-gone', () => {
        failed();
        if (!window.isDestroyed() && entry.view) window.contentView.removeChildView(entry.view);
        entry.view = null;
        entry.abort.abort();
        if (!contents.isDestroyed()) contents.close();
      });
      contents.on('unresponsive', () => {
        failed();
        if (!window.isDestroyed() && entry.view) window.contentView.removeChildView(entry.view);
        entry.view = null;
        entry.abort.abort();
        if (!contents.isDestroyed()) contents.close();
      });
      contents.on('did-fail-load', (_event, code, _message, _url, main) => {
        if (main && code !== -3) failed();
      });
      contents.on('before-input-event', (event, input) => {
        if (input.type !== 'keyDown') return;
        if (entry.visible && active === id && entry.selectionToken && !input.control && !input.meta && !input.alt) {
          const shortcut = input.key === 'Escape' ? 'escape' :
            ({KeyN:'n', KeyQ:'q'}[input.code] || (!input.shift && /^Digit[1-4]$/.test(input.code) && input.code.slice(-1)));
          if (shortcut && (shortcut === 'escape' || entry.selectionKeys)) {
            event.preventDefault();
            if (!input.isAutoRepeat) window.webContents.send('noetis:reader-selection',{id,token:entry.selectionToken,shortcut});
            return;
          }
        }
        if (!(input.control || input.meta) || !['Tab', 'w', 'W'].includes(input.key)) return;
        event.preventDefault();
        window.webContents.send('noetis:interactive-shortcut', { key: input.key, ctrlKey: true, shiftKey: input.shift });
      });
      if (!entry.webMode) {
        entry.timer = setInterval(() => { if (entry.visible) void refresh(entry); }, 2300);
        void refresh(entry);
      }
      contents.loadURL(initialUrl).catch(() => { if (!entry.ready) failed(); });
      return entry;
    } catch (error) {
      if (entries.get(id) === entry) close(id);
      throw error;
    }
  }

  function requireEntry(id) {
    const entry = entries.get(id);
    if (!entry || !entry.contents || entry.contents.isDestroyed()) throw new Error('Page is not open');
    return entry;
  }

  ipcMain.handle('noetis:interactive-open', async (event, id, mode) => {
    trustedWindow(event);
    if (typeof id !== 'string' || !/^[a-f0-9]{12}$/.test(id)) throw new Error('Invalid article ID');
    if (entries.has(id)) return send(entries.get(id));
    const entry = await openEntry(id, mode, false);
    send(entry);
  });

  ipcMain.handle('noetis:web-open', async (event, id, mode) => {
    trustedWindow(event);
    if (typeof id !== 'string' || !/^[a-f0-9]{12}$/.test(id)) throw new Error('Invalid article ID');
    const entry = await openEntry(id, mode || 'online', true);
    send(entry);
    return webState(entry);
  });

  function setDisplay(id, rect) {
    active = typeof id === 'string' && /^[a-f0-9]{12}$/.test(id) ? id : undefined;
    bounds = rect && ['x', 'y', 'width', 'height'].every(key => Number.isFinite(rect[key])) ? rect : undefined;
    show();
    if (entries.has(active)) {
      const entry = entries.get(active);
      if (!entry.webMode) void refresh(entry);
      broadcastState(entry);
    }
  }

  ipcMain.handle('noetis:interactive-display', (event, id, rect) => {
    trustedWindow(event);
    setDisplay(id, rect);
  });

  ipcMain.handle('noetis:web-display', (event, id, rect) => {
    trustedWindow(event);
    setDisplay(id, rect);
  });

  ipcMain.handle('noetis:web-navigate', async (event, id, raw) => {
    trustedWindow(event);
    const entry = requireEntry(id);
    let value = typeof raw === 'string' ? raw.trim() : '';
    if (value && !/^[a-z][a-z0-9+.-]*:/i.test(value)) value = 'https://' + value;
    const target = webUrl(value);
    if (!target) throw new Error('Only public http/https pages can be opened');
    await entry.contents.loadURL(target.href);
    broadcastState(entry);
    return webState(entry);
  });

  ipcMain.handle('noetis:web-back', async (event, id) => {
    trustedWindow(event);
    const entry = requireEntry(id);
    const history = navigationHistory(entry.contents);
    if (history && typeof history.canGoBack === 'function' && history.canGoBack()) {
      history.goBack();
    } else if (typeof entry.contents.goBack === 'function' && canGoBack(entry.contents)) {
      entry.contents.goBack();
    }
    broadcastState(entry);
    return webState(entry);
  });

  ipcMain.handle('noetis:web-forward', async (event, id) => {
    trustedWindow(event);
    const entry = requireEntry(id);
    const history = navigationHistory(entry.contents);
    if (history && typeof history.canGoForward === 'function' && history.canGoForward()) {
      history.goForward();
    } else if (typeof entry.contents.goForward === 'function' && canGoForward(entry.contents)) {
      entry.contents.goForward();
    }
    broadcastState(entry);
    return webState(entry);
  });

  ipcMain.handle('noetis:web-reload', (event, id) => {
    trustedWindow(event);
    const entry = requireEntry(id);
    if (typeof entry.contents.reload === 'function') entry.contents.reload();
    broadcastState(entry);
    return webState(entry);
  });

  ipcMain.handle('noetis:web-open-external', async (event, id) => {
    trustedWindow(event);
    const entry = requireEntry(id);
    const target = webUrl(entry.contents.getURL());
    if (!target) throw new Error('No public page to open');
    const opener = shell || require('electron').shell;
    await opener.openExternal(target.href);
    return true;
  });

  ipcMain.handle('noetis:web-extract-content', async (event, id, force) => {
    trustedWindow(event);
    const entry = requireEntry(id);
    return extractEntry(entry, { force: force === true });
  });

  ipcMain.handle('noetis:web-bar', async (event, id, data) => {
    trustedWindow(event);
    const entry = entries.get(id);
    if (!entry || !entry.visible || active !== id || !data || typeof data !== 'object') return false;
    if (!data.token || data.token !== entry.webSelectionToken) return false;
    const rect = data.rect;
    if (!rect || !['x', 'y', 'width', 'height'].every(key => Number.isFinite(rect[key])) ||
        rect.width < 1 || rect.height < 1 || typeof data.html !== 'string' || data.html.length > 96000) return false;
    entry.webBarShown = true;
    await toolbar.show(entry.window, {
      id, token: data.token, channel: 'noetis:web-bar-pick', rect,
      html: data.html, theme: typeof data.theme === 'string' ? data.theme.slice(0, 32) : 'light',
      fonts: cleanToolbarFonts(data.fonts),
      lang: cleanToolbarString(data.lang, 32),
      target: cleanToolbarString(data.target, 64),
    });
    return true;
  });

  ipcMain.handle('noetis:web-hide-bar', (event, id) => {
    trustedWindow(event);
    const entry = entries.get(id);
    if (entry) entry.webBarShown = false;
    toolbar.hide();
    return true;
  });

  ipcMain.handle('noetis:web-close', (event, id) => {
    trustedWindow(event);
    close(id);
  });

  function current(event, id) {
    trustedWindow(event);
    const entry = entries.get(id);
    if (!entry?.ready || !entry.visible || !entry.contents || entry.contents.isDestroyed()) throw new Error('Page is not visible');
    return entry;
  }
  ipcMain.handle('noetis:reader-selection', async (event, id, command, data) => {
    trustedWindow(event);
    const entry = entries.get(id);
    if (!entry) return;
    if (command === "marks") {
      entry.marks = data;
      if (entry.ready && !entry.contents.isDestroyed()) entry.contents.send("noetis:selection-marks", data);
      return;
    }
    if (command === "clear") {
      if (entry.selectionToken !== data) return;
      entry.selectionToken = null; toolbar.hide();
      if (entry.ready && !entry.contents.isDestroyed()) entry.contents.send("noetis:selection-clear");
    } else if (command === "toolbar" && entry.visible && active === id && data.token === entry.selectionToken && data.token) {
      const rect = data.rect;
      if (!rect || !Object.values(rect).every(Number.isFinite) || rect.width < 1 || rect.height < 1 || data.html.length > 32000) return;
      entry.selectionKeys = data.shortcuts;
      await toolbar.show(entry.window, {id, ...data});
    } else if (command === "reveal" && entry.ready && entry.visible && active === id && entry.marks?.some(m => m.id === data)) {
      entry.contents.send("noetis:selection-reveal",data);
    } else if (command === "backdrop" && entry.visible && active === id) {
      const shot = await entry.contents.capturePage();
      if (!shot.isEmpty()) return 'data:image/jpeg;base64,' + shot.toJPEG(75).toString('base64');
    }
  });
  ipcMain.handle('noetis:interactive-visible-texts', (event, id) => {
    const entry = current(event, id);
    return entry.contents.executeJavaScriptInIsolatedWorld(999, [{code:'globalThis.noetisVisibleTexts()'}]);
  });
  function saveArchive(entry) {
    if (!entry.contents || entry.contents.isDestroyed() || !matchesSource(entry, entry.contents.getURL())) {
      return Promise.reject(new Error('Only the original article can be archived'));
    }
    if (!entry.saving) {
      entry.saving = archive.save(entry).then(result => {
        entry.hasArchive = true;
        return result;
      }).finally(() => { entry.saving = null; send(entry); });
      send(entry);
    }
    return entry.saving;
  }
  ipcMain.handle('noetis:interactive-archive', (event, id) => {
    const entry = current(event, id);
    if (entry.offline) throw new Error('Open the online page to save new resources');
    return saveArchive(entry);
  });
  ipcMain.handle('noetis:interactive-close', (event, id) => { trustedWindow(event); close(id); });
  ipcMain.handle('noetis:interactive-language', (event, id, translated) => {
    trustedWindow(event);
    const entry = entries.get(id);
    if (!entry) return;
    entry.translated = ['original-first', 'translation-first'].includes(translated) ? translated : translated === true;
    if (entry.ready && entry.contents && !entry.contents.isDestroyed()) entry.contents.send('noetis:interactive-language', entry.translated);
  });

  async function ensureAgentEntry() {
    const currentEntry = active ? entries.get(active) : null;
    if (currentEntry && currentEntry.webMode && currentEntry.contents && !currentEntry.contents.isDestroyed()) {
      return currentEntry;
    }
    for (const candidate of entries.values()) {
      if (candidate.webMode && candidate.contents && !candidate.contents.isDestroyed()) {
        return candidate;
      }
    }
    const info = await backendJson('/api/library');
    if (!info?.token) throw new Error('Backend token unavailable');
    const browserInfo = await backendJson('/api/browser', info.token, {});
    const id = browserInfo?.id;
    if (!id) throw new Error('Could not open built-in browser');
    const win = getWindow();
    if (win && !win.isDestroyed() && win.webContents && !win.webContents.isDestroyed()) {
      void win.webContents.executeJavaScript(
        `window.noetisTabs?.open?.(${JSON.stringify('/read/' + id)})`
      ).catch(() => {});
    }
    for (let i = 0; i < 20; i += 1) {
      const e = entries.get(id);
      if (e && e.contents && !e.contents.isDestroyed()) return e;
      await new Promise(r => setTimeout(r, 150));
    }
    return await openEntry(id, 'online', true);
  }

  return {
    ensureAgentEntry,
    syncAgentEntry: entry => extractWebContent(entry, { force: true }),
  };
}

module.exports = { register, translations, fitBounds };
