(function (PR) {
  "use strict";
  const body = document.body;
  const shell = () => window.parent !== window && window.parent.noetisLiveTabs;
  const webBridge = () => (window.parent !== window && window.parent.noetisWeb) || window.noetisWeb;

  function publicHttpUrl(raw) {
    try {
      const url = new URL(raw);
      if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) return false;
      const host = url.hostname.replace(/^\[|\]$/g, '').toLowerCase().replace(/\.$/, '');
      if (!host || host === 'localhost' || host.endsWith('.localhost') || host.endsWith('.local') ||
          host.endsWith('.internal') || host.endsWith('.onion')) return false;
      if (/^(127\.|10\.|0\.|192\.168\.|169\.254\.|172\.(1[6-9]|2\d|3[01])\.)/.test(host) ||
          host === '::1' || /^f[cd]/i.test(host) || /^fe80:/i.test(host)) return false;
      return host.includes('.') || host.includes(':');
    } catch { return false; }
  }

  PR.canOpenWebView = () => {
    const meta = PR.state.paper?.meta;
    if (!meta || meta.source_type !== 'web' || PR.store.mode !== 'server' || !window.noetisDesktop) return false;
    if (window.parent === window || !shell()?.webInline || !webBridge()) return false;
    return publicHttpUrl(meta.live_url || meta.interactive_url || meta.url || '');
  };
  PR.canOpenInteractiveWeb = () => PR.canOpenWebView();

  let failed = false, watching = false, scheduled = false, lastBoundsSig = null;
  const key = () => "noetis-live-layout-" + PR.pid;

  function overlayOpen() {
    if (document.querySelector('.dialog-backdrop.open, dialog[open], #translationApiDlg.open, #settings.open, #drawer.open, #scrim.open, #popover.open, #orderMenu.open, #selbar.open, #blockbar.open, #pdfNoteEditor.open, #pdfMarkMenu.open, .menu.open, #chatTemplateDialog[open], #chatSources[open], #importDlg.open, #confirmDlg.open')) return true;
    return body.classList.contains('drawer-open') || body.classList.contains('inspector-resizing');
  }

  PR.inlineWebBounds = () => {
    const meta = PR.state.paper?.meta;
    if (!meta || meta.source_type !== 'web' || !body.classList.contains('web-inline') || document.hidden) return null;
    if (overlayOpen()) return null;
    const frameEl = window.frameElement;
    const frame = frameEl?.getBoundingClientRect ? frameEl.getBoundingClientRect() : { x: 0, y: 0 };
    const bar = PR.$("#bar");
    const toolbar = PR.$("#webToolbar");
    const barBottom = bar ? bar.getBoundingClientRect().bottom : 0;
    const toolbarVisible = !!(toolbar && !toolbar.hidden && (
      body.classList.contains("web-toolbar-open") || body.classList.contains("web-toolbar-animating")
    ));
    const toolbarBottom = toolbarVisible && typeof toolbar.getBoundingClientRect === "function"
      ? toolbar.getBoundingClientRect().bottom : 0;
    const top = Math.max(0, barBottom, toolbarBottom);
    const inspector = PR.$("#pdfInspector");
    const inspectorOpen = !!inspector && (inspector.classList.contains('open') || body.classList.contains('pdf-inspector-open'));
    const right = inspectorOpen && typeof inspector.getBoundingClientRect === 'function'
      ? inspector.getBoundingClientRect().left : window.innerWidth;
    const width = Math.max(0, Math.min(window.innerWidth, right));
    return { x: frame.x, y: frame.y + top, width, height: Math.max(0, window.innerHeight - top) };
  };

  function applyBounds(force = false) {
    if (!body.classList.contains("web-inline")) return;
    const next = PR.inlineWebBounds();
    const sig = next ? [Math.round(next.x), Math.round(next.y), Math.round(next.width), Math.round(next.height)].join(",") : "hidden";
    if (!force && sig === lastBoundsSig) return;
    lastBoundsSig = sig;
    PR.onWebBoundsChanged?.();
    shell()?.reposition?.(PR.pid);
  }

  function updateBounds() {
    if (scheduled || !body.classList.contains("web-inline")) return;
    scheduled = true;
    requestAnimationFrame(() => {
      scheduled = false;
      if (!body.classList.contains("web-inline")) return;
      applyBounds();
    });
  }

  PR.syncWebBounds = () => {
    scheduled = false;
    applyBounds(true);
  };

  function watch() {
    if (watching) return;
    watching = true;
    const size = new ResizeObserver(updateBounds);
    const state = new MutationObserver(updateBounds);
    for (const el of document.querySelectorAll("#bar, #webToolbar, #pdfInspector, #stage")) if (el) size.observe(el);
    const observed = ["#drawer", "#scrim", "#settings", "#orderMenu", ".dialog-backdrop", "#popover", "#webToolbar",
      "#selbar", "#blockbar", "#pdfInspector", "#translationApiDlg", "#chatTemplateDialog", "#chatSources",
      "#pdfNoteEditor", "#pdfMarkMenu", "#toast", "#webSelMeasure"];
    for (const el of document.querySelectorAll(observed.join(','))) {
      state.observe(el, { attributes: true, attributeFilter: ["class", "hidden", "open", "style"] });
    }
    state.observe(document.body, { attributes: true, attributeFilter: ["class"], childList: true });
    const modalState = new MutationObserver(updateBounds);
    modalState.observe(document.body, { attributes: true, attributeFilter: ["class"], subtree: true });
    document.addEventListener("toggle", updateBounds, true);
    window.addEventListener("resize", updateBounds);
    document.addEventListener("visibilitychange", updateBounds);
  }

  PR.inlineWebFailed = () => {
    if (failed) return;
    failed = true;
    body.classList.remove("web-inline");
    shell()?.webInline?.(PR.pid, false);
    PR.toast(PR.t("内置网页加载失败，已切换到网页快照"));
    PR.loadWebSnapshot?.();
  };

  PR.syncInlineWeb = () => {
    const meta = PR.state.paper?.meta;
    if (!meta || meta.source_type !== 'web') {
      body.classList.remove("web-inline");
      shell()?.webInline?.(PR.pid, false);
      return false;
    }
    if (!shell()?.webInline) {
      body.classList.remove("web-inline");
      return false;
    }
    const wanted = !failed && PR.canOpenWebView() && (body.classList.contains('view-web') || body.classList.contains('web-native'));
    body.classList.toggle('web-inline', !!wanted);
    lastBoundsSig = null;
    if (wanted) {
      watch();
      shell().webInline(PR.pid, true, { language: PR.readingView() });
    } else {
      shell().webInline(PR.pid, false);
      if (body.classList.contains('view-web') || body.classList.contains('web-native')) PR.loadWebSnapshot?.();
    }
    return !!wanted;
  };

  PR.detectInlineWeb = () => { PR.syncInlineWeb(); };
  PR.enableInlineWeb = () => {
    if (!PR.canOpenWebView()) return;
    failed = false;
    PR.ls.set(key(), true);
    PR.syncInlineWeb();
  };
  PR.openInteractiveWeb = () => {
    if (PR.canOpenWebView()) return PR.syncInlineWeb();
  };
})(window.PR);
