/* Integrated web reading shell: browser toolbar, native view selection bar, sync and AI actions. */
(function (PR) {
  "use strict";
  const S = PR.state;
  const meta = () => S.paper?.meta || {};
  const isWeb = () => meta().source_type === 'web';
  const webBridge = () => (window.parent !== window && window.parent.noetisWeb) || window.noetisWeb;
  const toolbar = () => PR.$("#webToolbar");
  const address = () => PR.$("#webAddress");
  const status = () => PR.$("#webStatus");

  let mounted = false;
  let state = null;
  let selection = null;
  let token = "";
  let scale = 1;
  let barActions = [];
  let lastBarHtml = "";
  let barTranslation = "";
  let barError = "";
  let barBusy = false;
  let barVisible = false;
  let inlineSeq = 0;
  let syncing = false;
  let toolbarOpen = false;
  let toolbarHover = false;
  let webToolbarHover = false;
  let addressFocused = false;
  let toolbarOpenTimer = null;
  let toolbarCloseTimer = null;
  let toolbarAnimFrame = null;
  let toolbarProgress = 0;
  let lastRenderedOffset = 0;

  const TOOLBAR_OPEN_DELAY = 90;
  const TOOLBAR_CLOSE_DELAY = 250;
  const TOOLBAR_OPEN_MS = 280;
  const TOOLBAR_CLOSE_MS = 220;

  const parentShell = () => window.parent?.noetisLiveTabs;
  const topbar = () => PR.$("#bar");
  const isAddressFocused = () => addressFocused;
  const shouldKeepToolbarOpen = () => toolbarHover || webToolbarHover || isAddressFocused() || syncing;
  const nowMs = () => (typeof performance !== "undefined" && typeof performance.now === "function" ? performance.now() : Date.now());
  const prefersReducedMotion = () => !!(typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

  function toolbarTargetHeight() {
    try {
      const getter = typeof getComputedStyle === "function" ? getComputedStyle : window.getComputedStyle;
      if (typeof getter === "function") {
        const raw = parseFloat(getter(document.documentElement)?.getPropertyValue?.("--web-toolbar-h"));
        if (Number.isFinite(raw) && raw > 0) return raw;
      }
    } catch (_) { /* fallback */ }
    return 44;
  }

  function notifyWebBounds() {
    if (typeof PR.syncWebBounds === "function") PR.syncWebBounds();
    else if (typeof PR.inlineWebBounds === "function") PR.inlineWebBounds();
    parentShell()?.reposition?.(PR.pid);
  }

  function stopToolbarAnim() {
    if (toolbarAnimFrame == null) return;
    if (typeof cancelAnimationFrame === "function") cancelAnimationFrame(toolbarAnimFrame);
    toolbarAnimFrame = null;
  }

  function clearToolbarOpen() {
    if (toolbarOpenTimer == null) return;
    clearTimeout(toolbarOpenTimer);
    toolbarOpenTimer = null;
  }

  function clearToolbarClose() {
    if (toolbarCloseTimer == null) return;
    clearTimeout(toolbarCloseTimer);
    toolbarCloseTimer = null;
  }

  function applyToolbarProgress(value, notify = true) {
    const p = Math.max(0, Math.min(1, Number(value) || 0));
    toolbarProgress = p;
    const offset = Math.round(p * toolbarTargetHeight());
    const style = document.documentElement?.style;
    if (style && typeof style.setProperty === "function") {
      style.setProperty("--web-toolbar-offset", offset + "px");
      style.setProperty("--web-toolbar-progress", p.toFixed(4));
    }
    document.body.classList.toggle("web-toolbar-animating", p > 0 && p < 1);
    const changed = offset !== lastRenderedOffset;
    lastRenderedOffset = offset;
    if (notify && changed) notifyWebBounds();
  }

  function animateToolbarTo(target) {
    stopToolbarAnim();
    const from = toolbarProgress;
    const delta = Math.abs(target - from);
    if (delta < 0.001) {
      applyToolbarProgress(target, false);
      return;
    }
    if (prefersReducedMotion() || typeof requestAnimationFrame !== "function") {
      applyToolbarProgress(target, true);
      return;
    }
    const baseMs = target > from ? TOOLBAR_OPEN_MS : TOOLBAR_CLOSE_MS;
    const duration = Math.max(40, Math.round(baseMs * delta));
    const start = nowMs();
    const easeOutCubic = (t) => 1 - Math.pow(1 - t, 3);
    let syncGuard = false;
    const step = (ts) => {
      if (syncGuard) {
        toolbarAnimFrame = null;
        applyToolbarProgress(target, true);
        return;
      }
      const elapsed = Math.max(0, (typeof ts === "number" ? ts : nowMs()) - start);
      const t = Math.min(1, elapsed / duration);
      const next = from + (target - from) * easeOutCubic(t);
      if (t >= 1) {
        toolbarAnimFrame = null;
        applyToolbarProgress(target, true);
        return;
      }
      applyToolbarProgress(next, true);
      syncGuard = true;
      toolbarAnimFrame = requestAnimationFrame(step);
      syncGuard = false;
    };
    syncGuard = true;
    toolbarAnimFrame = requestAnimationFrame(step);
    syncGuard = false;
  }

  function setToolbarOpen(open) {
    clearToolbarOpen();
    const next = !!open && isWeb();
    const target = next ? 1 : 0;
    if (toolbarOpen === next && document.body.classList.contains("web-toolbar-open") === next && Math.abs(toolbarProgress - target) < 0.001) return;
    toolbarOpen = next;
    document.body.classList.toggle("web-toolbar-open", next);
    animateToolbarTo(target);
  }

  function scheduleToolbarOpen() {
    clearToolbarClose();
    if (toolbarOpen || toolbarProgress > 0) {
      setToolbarOpen(true);
      return;
    }
    if (toolbarOpenTimer != null) return;
    toolbarOpenTimer = setTimeout(() => {
      toolbarOpenTimer = null;
      if (toolbarHover || webToolbarHover) setToolbarOpen(true);
    }, TOOLBAR_OPEN_DELAY);
  }

  function scheduleToolbarClose() {
    clearToolbarOpen();
    clearToolbarClose();
    toolbarCloseTimer = setTimeout(() => {
      toolbarCloseTimer = null;
      if (!shouldKeepToolbarOpen()) setToolbarOpen(false);
    }, TOOLBAR_CLOSE_DELAY);
  }

  function closeToolbarNow() {
    clearToolbarOpen();
    clearToolbarClose();
    stopToolbarAnim();
    toolbarHover = false;
    webToolbarHover = false;
    toolbarOpen = false;
    document.body.classList.remove("web-toolbar-open");
    document.body.classList.remove("web-toolbar-animating");
    applyToolbarProgress(0, false);
  }

  function isNative() {
    return !!(window.noetisDesktop && webBridge() && PR.store.mode === 'server' && isWeb());
  }

  function currentUrl() {
    return state?.url || meta().live_url || meta().url || '';
  }

  function inlineEnabled() {
    if (PR.pdfInlineTranslate?.get) return PR.pdfInlineTranslate.get();
    const value = PR.ls?.get?.("noetis-pdf-inline-translate", null);
    return value == null ? true : !!value;
  }

  function updateToolbar() {
    const bar = toolbar();
    if (!bar) return;
    const show = isWeb();
    bar.hidden = !show;
    if (!show) { closeToolbarNow(); return; }
    const native = isNative();
    const url = currentUrl();
    const input = address();
    if (input) {
      input.readOnly = !native;
      if (document.activeElement !== input && url) input.value = url;
    }
    const setDisabled = (action, disabled) => {
      const el = bar.querySelector('[data-web="' + action + '"]');
      if (el) el.disabled = !!disabled;
    };
    setDisabled("back", !native || !state?.canGoBack);
    setDisabled("forward", !native || !state?.canGoForward);
    setDisabled("reload", false);
    setDisabled("navigate", !native);
    bar.classList.toggle("loading", !!state?.loading);
    const label = S.paper?.meta?.title_en || S.paper?.meta?.title_zh || "";
    bar.setAttribute("aria-label", PR.t("网页工具栏") + (label ? " · " + label : ""));
  }

  function setStatus(text) {
    const el = status();
    if (el) el.textContent = text || "";
  }

  function applySynced(result) {
    if (!result) return;
    const m = meta();
    if (result.synced_at) m.web_synced_at = result.synced_at;
    if (Number.isFinite(Number(result.chunks))) {
      const count = Number(result.chunks);
      m.web_chunk_count = count;
      m.page_count = count;
      m.pages = Array.from({ length: count }, (_, i) => ({ n: i + 1 }));
    }
    if (Number.isFinite(Number(result.chars))) m.web_char_count = Number(result.chars);
    if (result.url) m.web_synced_url = result.url;
    if (result.title && (!m.title_en || m.web_placeholder)) {
      m.title_en = result.title;
      m.web_placeholder = false;
    }
    PR.refreshInspectorInfo?.();
    PR.pdfNotes?.refresh?.();
  }

  function showBar() {
    if (!selection || !isNative()) { hideBar(); return Promise.resolve(false); }
    const bounds = PR.inlineWebBounds?.();
    if (!bounds) { hideBar(); return Promise.resolve(false); }
    const html = buildBarHtml();
    const measureHost = PR.$("#webSelMeasure") || (() => {
      const el = document.createElement("div");
      el.id = "webSelMeasure";
      el.className = "web-sel-measure";
      document.body.append(el);
      return el;
    })();
    measureHost.innerHTML = html;
    const card = measureHost.firstElementChild;
    const width = Math.max(120, Math.round(card?.offsetWidth || 260)) + 8;
    const height = Math.max(36, Math.round(card?.offsetHeight || 40)) + 8;
    const rect = selectionRect(bounds);
    let left = rect.x + rect.width / 2 - width / 2;
    left = Math.max(bounds.x + 8, Math.min(bounds.x + bounds.width - width - 8, left));
    let top = rect.y - height - 8;
    if (top < bounds.y + 4) top = Math.min(bounds.y + bounds.height - height - 8, rect.y + rect.height + 8);
    top = Math.max(bounds.y + 4, top);
    lastBarHtml = html;
    barVisible = true;
    const root = document.documentElement;
    let computed = null;
    try {
      if (typeof getComputedStyle === "function") computed = getComputedStyle(root);
      else if (typeof window.getComputedStyle === "function") computed = window.getComputedStyle(root);
    } catch (_) { computed = null; }
    const readFont = (name) => String(computed?.getPropertyValue?.(name) || "").trim();
    const fonts = { zh: readFont("--reader-zh"), en: readFont("--reader-en"), ui: readFont("--ui") };
    return Promise.resolve(webBridge().bar(PR.pid, {
      token, rect: { x: Math.round(left), y: Math.round(top), width, height }, html,
      theme: root.dataset?.theme || "light",
      fonts,
      lang: root.lang || "zh-CN",
      target: root.dataset?.target || "",
    })).then(ok => { if (!ok) barVisible = false; return ok; }).catch(() => { barVisible = false; return false; });
  }

  function hideBar() {
    barVisible = false;
    if (isNative() && webBridge()?.hideBar) {
      void webBridge().hideBar(PR.pid).catch(() => {});
    }
  }

  function selectionRect(bounds) {
    const r = selection.rect;
    return {
      x: bounds.x + r.x * scale,
      y: bounds.y + r.y * scale,
      width: r.width * scale,
      height: r.height * scale,
    };
  }

  function buildBarHtml() {
    const buttons = [];
    const icon = (name) => (typeof PR.icon === "function" ? PR.icon(name, "sm") : "");
    const button = (action, content, extra = "") => {
      const index = buttons.length;
      buttons.push(action);
      return '<button type="button"' + extra + ' data-web-action="' + action + '" data-i="' + index + '">' + content + "</button>";
    };
    const on = inlineEnabled();
    const toggleTitle = on ? PR.t("浮条直接翻译：已开启（点击关闭）") : PR.t("浮条直接翻译：已关闭（点击开启）");
    let html = '<div class="web-sel" role="toolbar">' +
      '<div class="web-sel-row">' +
      button("note", icon("note") + PR.esc(PR.t("记笔记"))) +
      '<span class="web-sel-divider"></span>' +
      button("translate", icon("en") + PR.esc(PR.t("翻译"))) +
      button("ask", icon("sparkle") + PR.esc(PR.t("问 AI"))) +
      button("copy", icon("copy") + PR.esc(PR.t("复制"))) +
      '<span class="web-sel-divider"></span>' +
      button(
        "toggle-inline",
        '<span class="web-sel-dot" aria-hidden="true"></span>' + PR.esc(PR.t("浮译")),
        ' class="web-sel-inline-toggle' + (on ? " on" : "") + '" aria-pressed="' + String(on) + '" title="' + PR.esc(toggleTitle) + '"',
      ) +
      "</div>";
    if (on) {
      const bodyText = barError
        ? PR.t("翻译失败：{msg}", { msg: barError })
        : barTranslation
          ? barTranslation
          : (barBusy ? PR.t("正在翻译…") : PR.t("没有译文"));
      html += '<div class="web-sel-tr">' +
        '<div class="web-sel-tr-body' + (barError ? " err" : "") + '" role="status" aria-live="polite" aria-busy="' + String(!!barBusy) + '">' +
        PR.esc(bodyText) + '</div>' +
        '<div class="web-sel-tr-foot">' +
        button("copy-tr", icon("copy") + PR.esc(PR.t("复制译文"))) +
        button("retry-tr", PR.esc(PR.t("重译"))) +
        button("open-tr", PR.esc(PR.t("侧栏打开"))) +
        '</div></div>';
    }
    html += "</div>";
    barActions = buttons;
    return html;
  }

  let inlineCtrl = null;
  let barPaintTimer = 0;
  function cancelInline() {
    if (inlineCtrl) { inlineCtrl.abort(); inlineCtrl = null; }
    if (barPaintTimer) { clearTimeout(barPaintTimer); barPaintTimer = 0; }
  }
  function scheduleBarPaint(seq) {
    if (barPaintTimer) return;
    barPaintTimer = setTimeout(() => {
      barPaintTimer = 0;
      if (seq === inlineSeq && selection) void showBar();
    }, 55);
  }

  async function runInlineTranslation(force) {
    if (!selection) return;
    if (typeof PR.fetchSelectionTranslation !== "function") return;
    cancelInline();
    const seq = ++inlineSeq;
    const ctrl = typeof AbortController === "function" ? new AbortController() : null;
    inlineCtrl = ctrl;
    barBusy = true;
    barError = "";
    barTranslation = "";
    await showBar();
    try {
      const onDelta = (partial) => {
        if (seq !== inlineSeq || !selection || !partial) return;
        barTranslation = partial;
        scheduleBarPaint(seq);
      };
      const result = await PR.fetchSelectionTranslation(selection.quote, null, !!force, onDelta, ctrl?.signal);
      if (seq !== inlineSeq || !selection) return;
      barTranslation = result || "";
    } catch (error) {
      if (error?.name === "AbortError") return;
      if (seq !== inlineSeq || !selection) return;
      barError = error?.message || String(error);
    } finally {
      if (inlineCtrl === ctrl) inlineCtrl = null;
      if (barPaintTimer) { clearTimeout(barPaintTimer); barPaintTimer = 0; }
      if (seq === inlineSeq && selection) {
        barBusy = false;
        await showBar();
      }
    }
  }

  function clearSelection() {
    cancelInline();
    inlineSeq += 1;
    selection = null;
    token = "";
    barTranslation = "";
    barError = "";
    barBusy = false;
    barActions = [];
    lastBarHtml = "";
    hideBar();
  }

  function sourceLabel() {
    const m = meta();
    return selection?.title || m.title_en || m.title_zh || selection?.url || m.url || PR.t("网页");
  }

  function saveWebNote() {
    const note = {
      id: PR.uid("n"), anchor: "head", kind: "note", body: "",
      quote: selection.quote, context: selection.context || "",
      url: selection.url || currentUrl(), title: selection.title || meta().title_en || "",
      color: "yellow", created: PR.nowIso(), updated: PR.nowIso(),
    };
    if (PR.saveNote) PR.saveNote(note);
    else if (PR.commit) PR.commit({ op: "note", note });
    PR.openInspector?.("notes");
    PR.pdfNotes?.renderPanel?.();
    PR.pdfNotes?.openEditor?.(note.id);
    PR.toast(PR.t("已记下选段，继续写笔记"));
  }

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      PR.toast(PR.t("已复制"));
    } catch (_) {
      PR.toast(PR.t("复制失败，请手动选中"));
    }
  }

  PR.receiveWebSelection = function (message) {
    if (!message || (message.id && message.id !== PR.pid)) return;
    if (!message.selection) { clearSelection(); return; }
    const data = message.selection;
    selection = {
      quote: String(data.quote || "").trim(),
      context: String(data.context || ""),
      rect: { ...data.rect },
      url: String(data.url || currentUrl()),
      title: String(data.title || meta().title_en || ""),
    };
    token = String(message.token || "");
    scale = Number(message.scale) > 0 ? Number(message.scale) : 1;
    inlineSeq += 1;
    barTranslation = "";
    barError = "";
    barBusy = false;
    if (!selection.quote || !token) { clearSelection(); return; }
    PR.inspectorTranslationAuto?.(selection.quote, null);
    if (inlineEnabled()) void runInlineTranslation(false);
    else void showBar();
  };

  function hideBarSoon() {
    inlineSeq += 1;
    selection = null;
    token = "";
    hideBar();
  }

  PR.receiveWebBarPick = function (message) {
    if (!message || message.id !== PR.pid || message.token !== token || !selection) return;
    const action = barActions[message.index];
    if (!action) return;
    const current = selection;
    if (action === "toggle-inline") {
      const next = !inlineEnabled();
      if (PR.pdfInlineTranslate?.set) PR.pdfInlineTranslate.set(next);
      else PR.ls?.set?.("noetis-pdf-inline-translate", next);
      if (next) void runInlineTranslation(false);
      else {
        inlineSeq += 1;
        barTranslation = "";
        barError = "";
        barBusy = false;
        void showBar();
      }
      return;
    }
    if (action === "retry-tr") {
      void runInlineTranslation(true);
      return;
    }
    if (action === "copy-tr") {
      if (barTranslation) void copyText(barTranslation);
      return;
    }
    hideBarSoon();
    if (action === "translate" || action === "open-tr") {
      PR.translateSelection?.({ anchor: "head", quote: current.quote, rect: current.rect, page: null,
        context: current.context, url: current.url, title: current.title });
    } else if (action === "ask") {
      PR.chatAsk?.({ anchor: "head", quote: current.quote, page: null,
        source: current.title || current.url, context: current.context, url: current.url, title: current.title });
    } else if (action === "note") {
      selection = current;
      saveWebNote();
      selection = null;
      token = "";
    } else if (action === "copy") {
      void copyText(current.quote);
    }
  };

  PR.onWebBoundsChanged = function () {
    if (selection && isNative()) {
      if (PR.inlineWebBounds?.()) void showBar();
      else hideBar();
    }
  };

  PR.onWebState = function (next) {
    if (!next || (next.id && next.id !== PR.pid)) return;
    state = next;
    updateToolbar();
    if (next.loading) setStatus(PR.t("正在加载…"));
    else if (status()?.textContent === PR.t("正在加载…")) setStatus("");
    if (selection && next.url && selection.url && next.url !== selection.url) clearSelection();
  };

  PR.onWebSynced = function (result) {
    if (!result || (result.id && result.id !== PR.pid)) return;
    applySynced(result);
    const chunks = Number(result.chunks || meta().web_chunk_count || 0);
    setStatus(chunks ? PR.t("已同步 {n} 段", { n: chunks }) : PR.t("已同步网页正文"));
    PR.poll?.();
  };

  function fallbackExtract() {
    const frame = document.getElementById("webSnapshot");
    let doc = null;
    try { doc = frame?.contentDocument || null; } catch (_) { doc = null; }
    if (!doc) return null;
    const root = doc.querySelector("article") || doc.querySelector("main") || doc.body;
    if (!root) return null;
    const text = String(root.innerText || root.textContent || "")
      .replace(/\u00a0/g, " ").replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
    if (!text) return null;
    const m = meta();
    return {
      text,
      title: doc.title || m.title_en || "",
      url: m.live_url || m.url || "",
    };
  }

  PR.syncWebContext = async function (opts = {}) {
    if (!isWeb()) return null;
    if (syncing) return null;
    syncing = true;
    clearToolbarClose();
    setToolbarOpen(true);
    setStatus(PR.t("正在同步正文…"));
    try {
      let result;
      if (isNative()) {
        result = await webBridge().extractContent(PR.pid, opts.force === true);
        if (result?.syncError) throw new Error(result.syncError);
        const synced = result?.synced;
        if (synced) {
          applySynced({ ...synced, id: PR.pid });
          setStatus(PR.t("已同步 {n} 段", { n: synced.chunks || 0 }));
          PR.poll?.();
          if (!opts.silent) PR.toast(PR.t("网页正文已同步给 AI"));
          return synced;
        }
        if (result?.deduped) {
          setStatus(PR.t("网页正文已是最新"));
          if (!opts.silent) PR.toast(PR.t("网页正文已是最新"));
          return result;
        }
        throw new Error(PR.t("没有提取到网页正文"));
      }
      const extracted = fallbackExtract();
      if (!extracted) throw new Error(PR.t("没有提取到网页正文"));
      const synced = await PR.api("/api/p/" + PR.pid + "/web-context", {
        method: "POST", body: { url: extracted.url, title: extracted.title, text: extracted.text },
      });
      applySynced(synced);
      setStatus(PR.t("已同步 {n} 段", { n: synced.chunks || 0 }));
      PR.poll?.();
      if (!opts.silent) PR.toast(PR.t("网页正文已同步给 AI"));
      return synced;
    } catch (error) {
      const message = error?.message || String(error);
      setStatus(PR.t("同步失败：{msg}", { msg: message }));
      PR.toast(PR.t("同步失败：{msg}", { msg: message }));
      throw error;
    } finally {
      syncing = false;
      if (shouldKeepToolbarOpen()) clearToolbarClose();
      else setToolbarOpen(false);
    }
  };

  function bindToolbar() {
    if (mounted) return;
    mounted = true;
    const bar = toolbar();
    if (!bar) return;
    const top = topbar();
    const openNow = () => { clearToolbarClose(); setToolbarOpen(true); };
    top?.addEventListener("mouseenter", () => { toolbarHover = true; scheduleToolbarOpen(); });
    top?.addEventListener("mouseleave", () => { toolbarHover = false; scheduleToolbarClose(); });
    bar.addEventListener("mouseenter", () => { webToolbarHover = true; openNow(); });
    bar.addEventListener("mouseleave", () => { webToolbarHover = false; scheduleToolbarClose(); });
    const input = address();
    addressFocused = !!input && document.activeElement === input;
    const onFocusIn = () => {
      if (input && document.activeElement === input) addressFocused = true;
      openNow();
    };
    const onFocusOut = (event) => {
      if (event?.target === input) addressFocused = false;
      const next = event?.relatedTarget;
      if (next && (top?.contains?.(next) || bar?.contains?.(next))) return;
      scheduleToolbarClose();
    };
    const onAddressFocus = () => { addressFocused = true; openNow(); };
    const onAddressBlur = () => { addressFocused = false; scheduleToolbarClose(); };
    top?.addEventListener("focusin", onFocusIn);
    top?.addEventListener("focusout", onFocusOut);
    bar.addEventListener("focusin", onFocusIn);
    bar.addEventListener("focusout", onFocusOut);
    if (input) {
      input.addEventListener("focus", onAddressFocus);
      input.addEventListener("focusin", onAddressFocus);
      input.addEventListener("blur", onAddressBlur);
      input.addEventListener("focusout", onAddressBlur);
    }
    bar.addEventListener("click", async (event) => {
      const button = event.target.closest("[data-web]");
      if (!button || button.disabled) return;
      const action = button.dataset.web;
      if (action === "back") { try { await webBridge()?.back(PR.pid); } catch (error) { PR.toast(PR.t("操作失败：{msg}", { msg: error.message })); } }
      else if (action === "forward") { try { await webBridge()?.forward(PR.pid); } catch (error) { PR.toast(PR.t("操作失败：{msg}", { msg: error.message })); } }
      else if (action === "reload") {
        if (isNative()) { try { await webBridge()?.reload(PR.pid); } catch (error) { PR.toast(PR.t("操作失败：{msg}", { msg: error.message })); } }
        else {
          const frame = document.getElementById("webSnapshot");
          if (frame) {
            if (frame.hasAttribute("src")) frame.src = frame.getAttribute("src");
            else if (S.web_snapshot) frame.srcdoc = S.web_snapshot;
          }
        }
      } else if (action === "copy") {
        const url = currentUrl();
        if (url) void copyText(url);
      } else if (action === "sync") {
        try { await PR.syncWebContext({ force: true }); } catch (_) { /* toast already shown */ }
      } else if (action === "external") {
        try {
          if (isNative()) await webBridge()?.openExternal(PR.pid);
          else if (currentUrl()) window.open(currentUrl(), "_blank", "noopener");
        } catch (error) { PR.toast(PR.t("操作失败：{msg}", { msg: error.message })); }
      }
    });
    const form = PR.$("#webAddressForm");
    form?.addEventListener("submit", async (event) => {
      event.preventDefault();
      const value = address()?.value?.trim();
      if (!value || !isNative()) return;
      try { await webBridge()?.navigate(PR.pid, value); }
      catch (error) { PR.toast(PR.t("无法打开网页：{msg}", { msg: error.message })); }
    });
    address()?.addEventListener("keydown", (event) => {
      if (event.key === "Escape") { address().value = currentUrl(); address().blur(); }
    });
  }

  PR.webShell = {
    show() {
      bindToolbar();
      updateToolbar();
      if (isWeb() && !toolbarOpen) document.body.classList.remove("web-toolbar-open");
      if (isWeb() && currentUrl() && document.activeElement !== address()) {
        const input = address();
        if (input && !input.value) input.value = currentUrl();
      }
      // Ask the native view to attach once the shell classes are in place.
      if (isWeb()) {
        const attach = () => PR.syncInlineWeb?.();
        if (typeof requestAnimationFrame === "function") requestAnimationFrame(attach);
        else attach();
      }
    },
    refresh() { updateToolbar(); },
  };

  PR.on?.("pdf-inline-translate-changed", (enabled) => {
    if (!selection || !isNative()) return;
    if (enabled && inlineEnabled()) void runInlineTranslation(false);
    else {
      inlineSeq += 1;
      barTranslation = "";
      barError = "";
      barBusy = false;
      void showBar();
    }
  });
  PR.on?.("rendered", () => { if (isWeb()) PR.webShell.show(); });
  PR.on?.("remote", (changed) => {
    if (changed?.includes?.("paper")) {
      updateToolbar();
      PR.refreshInspectorInfo?.();
    }
  });
})(window.PR);
