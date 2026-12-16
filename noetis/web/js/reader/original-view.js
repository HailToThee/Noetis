/* Original PDF view powered by pdfjs-dist (the Zotero engine). */
(function (PR) {
  "use strict";
  const S = PR.state;
  const root = () => PR.$("#originalMain");
  const scroller = () => PR.$("#originalMain .om-scroll");
  const pagesHost = () => PR.$("#originalMain .om-pages");
  const MAX_CANVAS_PIXELS = 4500000;
  const MAX_CACHED_PAGES = 12;
  const MAX_CONCURRENCY = 2;
  const FIT_MAX_WIDTH = 1000;
  const SCROLL_DEBOUNCE = 70;
  let pdfjs, pdf, source, entries = [], scale = 1, preview = 0, previewTimer = 0;
  let current = 1, observer, fitMode = "", layoutTimer = 0;
  let searchQuery = "", searchMatches = [], searchIndex = 0, searchSeq = 0, focusSeq = 0;
  const pageMatches = new Map();
  const pageTextCache = new Map();
  let canHighlight = typeof CSS !== "undefined" && !!CSS.highlights && typeof Highlight !== "undefined";
  let highlightAll = null, highlightCurrent = null;
  if (canHighlight) {
    try {
      highlightAll = new Highlight(); highlightCurrent = new Highlight();
      CSS.highlights.set("er-search-hit", highlightAll);
      CSS.highlights.set("er-search-current", highlightCurrent);
    } catch (_) {
      canHighlight = false; highlightAll = highlightCurrent = null;
    }
  }

  const jobs = new Map();
  const runningJobs = new Set();
  let jobSeq = 0, thumbnailsActive = false;
  let scrollTimer = 0, touchTick = 0;
  let renderCount = 0, cacheHits = 0, maxCanvasPixels = 0;
  let firstPaintMs = 0, firstPaintStarted = 0;
  let navigationPaintMs = 0;
  let pdfLoadMs = 0, firstPageLoadMs = 0, firstPageRenderMs = 0;
  let isSelecting = false, selectionEntry = null;
  const annotationBindings = new WeakMap();
  const escapeAttribute = (value) => (typeof CSS !== "undefined" && CSS.escape
    ? CSS.escape(String(value))
    : String(value).replace(/["\\]/g, "\\$&"));

  const pages = () => ((S.paper && S.paper.meta && S.paper.meta.pages) || []);
  const clamp = (n, a, b) => Math.max(a, Math.min(b, n));
  const cappedDpr = () => Math.min(window.devicePixelRatio || 1, 2);
  const settle = (entry, ok) => {
    const waiters = entry?.waiters;
    if (entry) entry.waiters = null;
    if (waiters) for (const resolve of waiters) resolve(ok);
  };
  const idle = (fn) => (typeof requestIdleCallback === "function"
    ? requestIdleCallback(fn, { timeout: 200 })
    : setTimeout(fn, 16));

  function linkService() {
    return {
      eventBus: { on() {}, off() {}, dispatch() {} },
      addLinkAttributes(link, url, newWindow) {
        link.href = url;
        link.target = newWindow || /^https?:/i.test(url) ? "_blank" : "_self";
        link.rel = "noopener noreferrer";
      },
      getDestinationHash: () => "#",
      getAnchorUrl: () => "#",
      goToPage: (page) => gotoPage(page),
      goToDestination: async (dest) => {
        await gotoDestination(dest);
      },
      executeNamedAction() {},
      executeSetOCGState() {},
      getAttachmentContent: () => null,
    };
  }

  let loadPromise = null;
  function load() {
    if (pdf) return Promise.resolve(pdf);
    if (loadPromise) return loadPromise;
    if (PR.store.mode !== "server") return Promise.resolve(null);
    loadPromise = (async () => {
      try {
        pdfjs = await import("/web/vendor/pdfjs/pdf.mjs");
        pdfjs.GlobalWorkerOptions.workerSrc = "/web/vendor/pdfjs/pdf.worker.mjs";
        pdf = await pdfjs.getDocument({
          url: "/p/" + PR.pid + "/source.pdf",
          cMapUrl: "/web/vendor/pdfjs/cmaps/",
          cMapPacked: true,
          standardFontDataUrl: "/web/vendor/pdfjs/standard_fonts/",
          wasmUrl: "/web/vendor/pdfjs/wasm/",
          disableAutoFetch: false,
          disableStream: false,
        }).promise;
        return pdf;
      } catch (error) {
        PR.toast(PR.t("PDF 加载失败：{msg}", { msg: error.message }), null, 5000);
        return null;
      }
    })();
    loadPromise.finally(() => { loadPromise = null; });
    return loadPromise;
  }

  function label() {
    const total = pdf ? pdf.numPages : pages().length;
    PR.$$('[data-om="total"]').forEach((el) => (el.textContent = "/ " + (total || 1)));
    PR.$$('[data-om="page-input"]').forEach((el) => { if (document.activeElement !== el) el.value = String(current); });
    PR.$$('[data-om="zoom"]').forEach((el) => (el.textContent = Math.round(scale * 100) + "%"));
    const count = searchMatches.length ? (searchIndex + 1) + " / " + searchMatches.length : "";
    PR.$$('[data-om="search-count"]').forEach((el) => (el.textContent = count));
  }

  function sizeNode(entry) {
    const width = entry.baseWidth * scale;
    entry.node.style.width = width + "px";
    entry.node.style.height = entry.baseHeight * scale + "px";
    entry.node.style.setProperty("--scale-factor", scale);
    entry.node.style.setProperty("--total-scale-factor", scale);
  }

  function geometryFor(page, cssScale) {
    const cssViewport = page.getViewport({ scale: cssScale });
    const limit = Math.sqrt(MAX_CANVAS_PIXELS / Math.max(1, cssViewport.width * cssViewport.height));
    const outputScale = Math.min(cappedDpr(), limit);
    const viewport = page.getViewport({ scale: cssScale * outputScale });
    return { cssViewport, viewport };
  }

  function cancelEntry(entry) {
    if (!entry) return;
    entry.renderToken = null;
    entry.renderingScale = 0;
    if (entry.task) {
      try { entry.task.cancel(); } catch (_) { /* Render may already be settled. */ }
      entry.task = null;
    }
    settle(entry, false);
  }

  function clearPage(entry) {
    if (!entry) return;
    if (isSelecting && entry === selectionEntry) return;
    cancelEntry(entry);
    const canvas = entry.canvas || entry.node.querySelector("canvas");
    if (canvas) {
      canvas.width = 0;
      canvas.height = 0;
      canvas.remove();
    }
    entry.canvas = null;
    entry.node.querySelector(".pdf-text-layer")?.replaceChildren();
    entry.node.querySelector(".pdf-annotation-layer")?.replaceChildren();
    entry.renderedScale = 0;
    entry.lastUsed = 0;
    entry.textMap = null;
    entry.searchText = "";
    entry.searchRaw = null;
    entry.node.classList.add("is-loading");
  }

  function commitCanvas(entry, canvas) {
    const node = entry.node;
    const oldCanvas = entry.canvas || node.querySelector("canvas");
    node.insertBefore(canvas, node.firstChild);
    if (oldCanvas && oldCanvas !== canvas) oldCanvas.remove();
    entry.canvas = canvas;
    entry.lastUsed = ++touchTick;
    entry.renders = (entry.renders || 0) + 1;
    entry.textMap = null;
    entry.searchText = "";
    entry.searchRaw = null;
    node.classList.remove("is-loading");
    node.querySelector(".pdf-text-layer")?.replaceChildren();
    node.querySelector(".pdf-annotation-layer")?.replaceChildren();
    PR.pdfNotes?.renderPage?.(entry.number, node);
  }

  function commitText(entry, textDiv) {
    const oldText = entry.node.querySelector(".pdf-text-layer");
    if (oldText) oldText.replaceWith(textDiv);
    else entry.node.append(textDiv);
    if (searchQuery) applySearch(entry);
  }

  function commitAnnotations(entry, annotationDiv) {
    const old = entry.node.querySelector(".pdf-annotation-layer");
    if (old) old.replaceWith(annotationDiv);
    else entry.node.append(annotationDiv);
  }

  function bindAnnotationElements(entry, annotations, annotationDiv) {
    if (!annotations || !annotationDiv) return;
    for (const annotation of annotations) {
      if (!annotation || annotation.id == null) continue;
      const element = annotationDiv.querySelector('[data-annotation-id="' + escapeAttribute(annotation.id) + '"]');
      if (!element) continue;
      const url = annotation.url || annotation.unsafeUrl || "";
      if (annotation.dest == null && !url) continue;
      annotationBindings.set(element, {
        page: entry.number,
        id: annotation.id,
        dest: annotation.dest == null ? null : annotation.dest,
        url,
        title: annotation.title || annotation.contents || "",
      });
      element.setAttribute("data-noetis-link-preview", annotation.dest == null ? "external" : "internal");
    }
  }

  function queuePage(entry, priority) {
    if (!pdf || !entry) return;
    if (isSelecting && entry === selectionEntry) return;
    if (entry.renderedScale === scale && entry.canvas) {
      entry.lastUsed = ++touchTick;
      cacheHits += 1;
      return;
    }
    const key = "p" + entry.number;
    const existing = jobs.get(key);
    if (existing) {
      existing.priority = Math.min(existing.priority, priority);
      return;
    }
    if (entry.renderToken) return;
    const job = {
      key, thumb: false, entry, priority, seq: ++jobSeq,
      run: () => renderPage(entry),
      cancel: () => cancelEntry(entry),
    };
    jobs.set(key, job);
    if (priority === 0) {
      for (const running of runningJobs) if (running.thumb) running.cancel?.();
    }
    pump();
  }

  function ensureRendered(entry, priority = 0) {
    if (!entry) return Promise.resolve(false);
    if (entry.renderedScale === scale && entry.canvas) {
      entry.lastUsed = ++touchTick;
      return Promise.resolve(true);
    }
    return new Promise((resolve) => {
      (entry.waiters || (entry.waiters = [])).push(resolve);
      queuePage(entry, priority);
    });
  }

  function pickJob() {
    let best = null;
    for (const job of jobs.values()) {
      if (job.thumb && !thumbnailsActive) continue;
      if (!best || job.priority < best.priority || (job.priority === best.priority && job.seq < best.seq)) best = job;
    }
    return best;
  }

  function pump() {
    while (runningJobs.size < MAX_CONCURRENCY) {
      const job = pickJob();
      if (!job) break;
      jobs.delete(job.key);
      runningJobs.add(job);
      job.run().catch(() => null).then((result) => job.done?.(result ?? null)).finally(() => {
        runningJobs.delete(job);
        pump();
      });
    }
  }

  async function renderPage(entry) {
    if (!pdf || !entry) return;
    if (isSelecting && entry === selectionEntry) return;
    if (entry.renderedScale === scale && entry.canvas) return;
    if (entry.renderingScale === scale) return;
    const token = {};
    entry.renderToken = token;
    entry.renderingScale = scale;
    try {
      const page = await pdf.getPage(entry.number);
      if (entry.renderToken !== token) return;
      const { cssViewport, viewport } = geometryFor(page, scale);
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.floor(viewport.width));
      canvas.height = Math.max(1, Math.floor(viewport.height));
      canvas.setAttribute("aria-hidden", "true");
      maxCanvasPixels = Math.max(maxCanvasPixels, canvas.width * canvas.height);
      const context = canvas.getContext("2d", { alpha: false });
      const task = page.render({ canvasContext: context, viewport });
      entry.task = task;
      renderCount += 1;
      const renderStarted = performance.now();
      await task.promise;
      if (entry.renderToken !== token) return;
      if (entry.number === 1 && !firstPageRenderMs) firstPageRenderMs = Math.round(performance.now() - renderStarted);
      commitCanvas(entry, canvas);
      if (entry.number === 1 && !firstPaintMs && firstPaintStarted) {
        firstPaintMs = Math.round(performance.now() - firstPaintStarted);
        navigationPaintMs = Math.round(performance.now());
      }

      const textDiv = document.createElement("div");
      textDiv.className = "pdf-text-layer textLayer";
      if (pdfjs.TextLayer) {
        try {
          const textLayer = new pdfjs.TextLayer({
            textContentSource: page.streamTextContent(),
            container: textDiv,
            viewport: cssViewport,
          });
          await textLayer.render();
        } catch (error) {
          if (error?.name !== "RenderingCancelledException") console.warn("PDF text layer failed", error);
        }
      }
      const endOfContent = document.createElement("div");
      endOfContent.className = "endOfContent";
      textDiv.append(endOfContent);
      if (entry.renderToken !== token) return;
      commitText(entry, textDiv);

      const annotationDiv = document.createElement("div");
      annotationDiv.className = "pdf-annotation-layer annotationLayer";
      let annotations = [];
      if (pdfjs.AnnotationLayer) {
        try {
          annotations = await page.getAnnotations();
          const layer = new pdfjs.AnnotationLayer({
            div: annotationDiv,
            page,
            viewport: cssViewport,
            linkService: linkService(),
          });
          await layer.render({ annotations, renderForms: false, enableScripting: false });
        } catch (_) { /* Annotations are optional. */ }
      }
      if (entry.renderToken !== token) return;
      bindAnnotationElements(entry, annotations, annotationDiv);
      commitAnnotations(entry, annotationDiv);
      entry.renderedScale = scale;
      entry.lastUsed = ++touchTick;
      evict();
    } catch (error) {
      if (error?.name !== "RenderingCancelledException") console.warn("PDF page render failed", error);
    } finally {
      if (entry.renderToken === token) {
        entry.renderToken = null;
        entry.task = null;
        entry.renderingScale = 0;
      }
      settle(entry, entry.renderedScale === scale);
    }
  }

  async function drawThumbnail(number, job) {
    const page = await pdf.getPage(number);
    const base = page.getViewport({ scale: 1 });
    const { viewport } = geometryFor(page, 136 / base.width);
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.floor(viewport.width));
    canvas.height = Math.max(1, Math.floor(viewport.height));
    canvas.style.width = "100%";
    canvas.style.height = "100%";
    maxCanvasPixels = Math.max(maxCanvasPixels, canvas.width * canvas.height);
    const task = page.render({ canvasContext: canvas.getContext("2d", { alpha: false }), viewport });
    job.task = task;
    await task.promise;
    return canvas;
  }

  function renderThumbnail(number) {
    return new Promise((resolve) => {
      if (!pdf || !thumbnailsActive) { resolve(null); return; }
      const key = "t" + number;
      const existing = jobs.get(key);
      if (existing) { (existing.waiters || (existing.waiters = [])).push(resolve); return; }
      for (const running of runningJobs) if (running.key === key) { resolve(null); return; }
      const job = {
        key, thumb: true, priority: 2, seq: ++jobSeq,
        waiters: [resolve],
        run: () => drawThumbnail(number, job),
        cancel: () => { try { job.task?.cancel(); } catch (_) { /* Already settled. */ } },
        done: (result) => {
          const waiters = job.waiters || [];
          job.waiters = null;
          for (const done of waiters) done(result);
        },
      };
      jobs.set(key, job);
      pump();
    });
  }

  function setThumbnailsActive(active) {
    const next = !!active;
    if (next === thumbnailsActive) return;
    thumbnailsActive = next;
    if (!next) {
      for (const job of [...jobs.values()]) {
        if (!job.thumb) continue;
        jobs.delete(job.key);
        job.done?.(null);
      }
      for (const job of [...runningJobs]) if (job.thumb) job.cancel?.();
    }
    pump();
  }

  function evict() {
    const box = scroller()?.getBoundingClientRect();
    const live = entries.filter((entry) => entry.canvas && entry.renderedScale === scale);
    if (live.length <= MAX_CACHED_PAGES) return;
    const visible = new Set();
    if (box) {
      for (const entry of live) {
        const rect = entry.node.getBoundingClientRect();
        if (rect.bottom >= box.top && rect.top <= box.bottom) visible.add(entry.number);
      }
    }
    const victims = live
      .filter((entry) => entry.number !== current && !visible.has(entry.number))
      .sort((a, b) => {
        const da = Math.abs(a.number - current), db = Math.abs(b.number - current);
        if (da !== db) return db - da;
        return (a.lastUsed || 0) - (b.lastUsed || 0);
      });
    let count = live.length;
    for (const victim of victims) {
      if (count <= MAX_CACHED_PAGES) break;
      clearPage(victim);
      count -= 1;
    }
  }

  function updatePriorities(touch = false) {
    const host = scroller();
    if (!host || !entries.length) return;
    const box = host.getBoundingClientRect();
    const visible = new Set();
    for (const entry of entries) {
      const rect = entry.node.getBoundingClientRect();
      if (rect.bottom >= box.top && rect.top <= box.bottom) visible.add(entry.number);
    }
    if (!visible.size) visible.add(current);
    const keep = new Set();
    for (const number of visible) {
      keep.add(number);
      if (number > 1) keep.add(number - 1);
      if (number < entries.length) keep.add(number + 1);
    }
    keep.add(current);
    if (touch) {
      for (const number of visible) {
        const entry = entries[number - 1];
        if (entry) entry.lastUsed = ++touchTick;
      }
    }
    for (const number of visible) queuePage(entries[number - 1], 0);
    for (const number of keep) queuePage(entries[number - 1], 1);
    for (const job of [...jobs.values()]) {
      if (job.thumb) continue;
      if (!keep.has(job.entry.number)) {
        jobs.delete(job.key);
        job.cancel?.();
      }
    }
    for (const entry of entries) {
      if (entry.renderToken && !keep.has(entry.number)) cancelEntry(entry);
    }
    evict();
  }

  function scheduleRefresh() {
    clearTimeout(scrollTimer);
    scrollTimer = setTimeout(() => updatePriorities(), SCROLL_DEBOUNCE);
  }

  function buildPlaceholders() {
    const list = pages();
    const host = pagesHost();
    if (!host) return;
    host.replaceChildren();
    entries = list.map((page, index) => {
      const node = document.createElement("div");
      node.className = "om-page is-loading";
      node.dataset.page = String(index + 1);
      node.style.aspectRatio = (page.w || 612) + " / " + (page.h || 792);
      node.innerHTML = '<div class="pdf-marks-layer"></div><div class="pdf-text-layer textLayer"></div><div class="pdf-annotation-layer annotationLayer"></div>';
      host.append(node);
      return {
        node, number: index + 1,
        baseWidth: Number(page.w) || 612,
        baseHeight: Number(page.h) || 792,
        renderedScale: 0, renderingScale: 0, lastUsed: 0, canvas: null,
      };
    });
    for (const entry of entries) sizeNode(entry);
    PR.pdfNotes?.refresh?.();
    observer?.disconnect();
    observer = new IntersectionObserver(() => scheduleRefresh(), { root: scroller(), rootMargin: "40% 0px" });
    for (const entry of entries) observer.observe(entry.node);
    label();
  }

  async function measurePages(doc) {
    if (doc !== pdf) return;
    for (let start = 2; start <= doc.numPages; start += 8) {
      const end = Math.min(doc.numPages, start + 7);
      const anchor = entries[current - 1];
      const beforeTop = anchor?.node.offsetTop || 0;
      let changed = false;
      for (let number = start; number <= end; number += 1) {
        if (pdf !== doc) return;
        const page = await doc.getPage(number);
        const viewport = page.getViewport({ scale: 1 });
        const entry = entries[number - 1];
        if (!entry) continue;
        if (Math.abs(entry.baseWidth - viewport.width) > .01 || Math.abs(entry.baseHeight - viewport.height) > .01) {
          entry.baseWidth = viewport.width;
          entry.baseHeight = viewport.height;
          sizeNode(entry);
          changed = true;
        }
      }
      if (changed) {
        const host = scroller();
        if (host) host.scrollTop += (anchor?.node.offsetTop || 0) - beforeTop;
      }
      await new Promise((resolve) => idle(resolve));
      if (pdf !== doc) return;
    }
  }

  async function render() {
    const started = performance.now();
    if (!firstPaintStarted) firstPaintStarted = started;
    const doc = await load();
    if (!doc) {
      pagesHost()?.replaceChildren(PR.el("div", { class: "om-empty" }, PR.t("离线版没有原始 PDF 文件，请在桌面版查看原文。")));
      return;
    }
    if (!pdfLoadMs) pdfLoadMs = Math.round(performance.now() - started);
    const pageStarted = performance.now();
    const first = await doc.getPage(1);
    if (!firstPageLoadMs) firstPageLoadMs = Math.round(performance.now() - pageStarted);
    const base = first.getViewport({ scale: 1 });
    const list = pages();
    if (!list.length) {
      const count = doc.numPages;
      for (let i = 1; i <= count; i++) list.push({ w: base.width, h: base.height });
      S.paper.meta.pages = list;
    }
    if (source !== pdf) {
      source = pdf;
      buildPlaceholders();
      fit();
    }
    label();
    queuePage(entries[0], 0);
    if (entries[1]) queuePage(entries[1], 0);
    updatePriorities(true);
    ensureRendered(entries[0]).then(() => {
      if (pdf === doc) idle(() => { if (pdf === doc) measurePages(doc); });
    });
  }

  function updateScale(next, keep = true) {
    const host = scroller();
    const anchorEntry = keep && host ? entries[current - 1] : null;
    const anchor = anchorEntry ? {
      page: current,
      ratio: (host.scrollTop - anchorEntry.node.offsetTop) / Math.max(1, anchorEntry.node.offsetHeight),
    } : null;
    const previous = scale;
    scale = clamp(next, .2, 5);
    if (Math.abs(scale - previous) < .0001) return;
    for (const entry of entries) {
      if (entry.renderToken) cancelEntry(entry);
      sizeNode(entry);
    }
    const box = host?.getBoundingClientRect();
    for (const entry of entries) {
      if (!entry.canvas) continue;
      const rect = entry.node.getBoundingClientRect();
      const near = box && rect.bottom >= box.top - 200 && rect.top <= box.bottom + 200;
      if (!near && Math.abs(entry.number - current) > 3) clearPage(entry);
    }
    preview = 0;
    label();
    if (anchor && entries[anchor.page - 1]) {
      const entry = entries[anchor.page - 1];
      host.scrollTop = entry.node.offsetTop + entry.node.offsetHeight * anchor.ratio - host.clientHeight * .3;
    }
    updatePriorities(true);
    PR.pdfNotes?.refresh?.();
  }

  function fit(mode = "width") {
    const host = scroller();
    if (!host || !entries.length) return;
    let maxW = 0, maxH = 0;
    for (const entry of entries) {
      maxW = Math.max(maxW, entry.baseWidth);
      maxH = Math.max(maxH, entry.baseHeight);
    }
    const available = Math.max(180, host.clientWidth - 40);
    const byWidth = Math.min(available / maxW, FIT_MAX_WIDTH / maxW);
    const next = mode === "page" ? Math.min(byWidth, (host.clientHeight - 24) / maxH) : byWidth;
    fitMode = mode;
    if (Math.abs(next - scale) < .005) return;
    updateScale(next, false);
  }

  async function resolveDestination(dest) {
    if (PR.pdfDest?.resolve) return PR.pdfDest.resolve(pdf, dest);
    try {
      const resolved = typeof dest === "string" ? await pdf.getDestination(dest) : dest;
      if (!Array.isArray(resolved) || !resolved.length) return null;
      const index = await pdf.getPageIndex(resolved[0]);
      if (!Number.isInteger(index) || index < 0) return null;
      return { pageNumber: index + 1, x: 0, y: null };
    } catch (_) {
      return null;
    }
  }

  async function gotoDestination(dest) {
    const resolved = await resolveDestination(dest);
    if (!resolved) return false;
    await gotoPage(resolved.pageNumber, resolved.y, resolved.x);
    PR.emit("pdf-link-jump", { page: resolved.pageNumber });
    return true;
  }

  async function gotoPage(page, y = null, x = null) {
    const total = pdf ? pdf.numPages : entries.length;
    current = clamp(Number(page) || 1, 1, total || 1);
    const entry = entries[current - 1];
    if (entry) {
      scroller().scrollTop = Math.max(0, entry.node.offsetTop - 12);
      if (y != null && pdf) {
        try {
          const proxy = await pdf.getPage(current);
          const viewport = proxy.getViewport({ scale });
          const point = viewport.convertToViewportPoint(Number.isFinite(x) ? x : 0, y);
          scroller().scrollTop = Math.max(0, entry.node.offsetTop + point[1] - 60);
          entry.node.classList.add("is-jump-target");
          clearTimeout(entry.jumpTimer);
          entry.jumpTimer = setTimeout(() => entry.node.classList.remove("is-jump-target"), 1200);
        } catch (_) { /* Keep page top for unusual destinations. */ }
      }
    }
    label();
    updatePriorities(true);
    PR.emit("pdf-page", current);
  }

  function track() {
    const host = scroller();
    if (!host || !entries.length) return;
    const middle = host.scrollTop + host.clientHeight * .35;
    let page = entries[0].number;
    for (const entry of entries) { if (entry.node.offsetTop <= middle) page = entry.number; else break; }
    if (page !== current) { current = page; label(); PR.emit("pdf-page", page); }
  }

  function buildIndex(entry) {
    const spans = [...entry.node.querySelectorAll(".pdf-text-layer span")];
    const map = [], chars = [];
    let offset = 0;
    for (const span of spans) {
      const text = span.textContent || "";
      map.push({ span, start: offset, end: offset + text.length });
      for (let i = 0; i < text.length; i += 1) {
        const ch = text[i];
        if (/\s/.test(ch)) continue;
        chars.push({ ch: ch.toLowerCase(), raw: offset + i });
      }
      offset += text.length;
    }
    entry.textMap = map;
    entry.searchText = chars.map((c) => c.ch).join("");
    entry.searchRaw = chars.map((c) => c.raw);
  }

  function findMatches(entry, needle) {
    const hay = entry.searchText || "";
    const map = entry.textMap || [];
    if (!hay || !needle || !map.length) return [];
    const out = [];
    let from = 0;
    while (from <= hay.length - needle.length) {
      const at = hay.indexOf(needle, from);
      if (at < 0) break;
      const rawStart = entry.searchRaw[at];
      const rawEnd = entry.searchRaw[at + needle.length - 1] + 1;
      let first = -1, last = -1;
      for (let i = 0; i < map.length; i += 1) if (rawStart >= map[i].start && rawStart < map[i].end) { first = i; break; }
      for (let i = map.length - 1; i >= 0; i -= 1) if (rawEnd > map[i].start && rawEnd <= map[i].end) { last = i; break; }
      if (first >= 0 && last >= first) out.push({ page: entry.number, startIndex: first, endIndex: last, startOffset: rawStart - map[first].start, endOffset: rawEnd - map[last].start });
      from = at + Math.max(1, needle.length);
    }
    return out;
  }

  function rangeFor(entry, match) {
    const a = entry.textMap?.[match.startIndex], b = entry.textMap?.[match.endIndex];
    if (!a?.span.isConnected || !b?.span.isConnected) return null;
    const startNode = a.span.firstChild, endNode = b.span.firstChild;
    if (!startNode || !endNode) return null;
    try {
      const range = document.createRange();
      range.setStart(startNode, Math.min(match.startOffset, startNode.length));
      range.setEnd(endNode, Math.min(match.endOffset, endNode.length));
      return range;
    } catch (_) { return null; }
  }

  function countMatches(hay, needle) {
    if (!hay || !needle) return 0;
    let count = 0, from = 0;
    const step = Math.max(1, needle.length);
    while (from <= hay.length - needle.length) {
      const at = hay.indexOf(needle, from);
      if (at < 0) break;
      count += 1;
      from = at + step;
    }
    return count;
  }

  function activeDomMatchFor(entry) {
    const active = searchMatches[searchIndex];
    if (!active || active.page !== entry.number) return -1;
    const list = pageMatches.get(entry.number) || [];
    if (!list.length) return -1;
    return clamp(active.pageIndex, 0, list.length - 1);
  }

  function paintClassHighlights() {
    for (const entry of entries) {
      for (const span of entry.node.querySelectorAll(".pdf-text-layer span")) span.classList.remove("search-hit", "search-current");
      const list = pageMatches.get(entry.number) || [];
      const activeIdx = activeDomMatchFor(entry);
      for (let m = 0; m < list.length; m += 1) {
        const match = list[m];
        const cls = m === activeIdx ? "search-current" : "search-hit";
        for (let i = match.startIndex; i <= match.endIndex; i += 1) {
          entry.textMap?.[i]?.span.classList.add(cls);
        }
      }
    }
  }

  function paintHighlights() {
    if (isSelecting) return;
    if (!canHighlight) return paintClassHighlights();
    highlightAll.clear(); highlightCurrent.clear();
    for (const entry of entries) {
      const list = pageMatches.get(entry.number) || [];
      const activeIdx = activeDomMatchFor(entry);
      for (let m = 0; m < list.length; m += 1) {
        const range = rangeFor(entry, list[m]);
        if (!range) continue;
        if (m === activeIdx) highlightCurrent.add(range);
        else highlightAll.add(range);
      }
    }
  }

  function applySearch(entry) {
    if (!entry) return;
    buildIndex(entry);
    const needle = String(searchQuery || "").toLowerCase().replace(/\s+/g, "");
    pageMatches.set(entry.number, needle ? findMatches(entry, needle) : []);
    paintHighlights();
  }

  function nearestMatchIndex(matches, anchorPage) {
    if (!matches.length) return 0;
    const host = scroller();
    const box = host?.getBoundingClientRect();
    const anchorEntry = entries[anchorPage - 1];
    if (box && anchorEntry?.canvas) {
      const list = pageMatches.get(anchorPage) || [];
      for (let i = 0; i < matches.length; i += 1) {
        const m = matches[i];
        if (m.page < anchorPage) continue;
        if (m.page > anchorPage) return i;
        const dom = list[clamp(m.pageIndex, 0, Math.max(0, list.length - 1))];
        const range = dom ? rangeFor(anchorEntry, dom) : null;
        if (!range) return i;
        const rect = range.getBoundingClientRect();
        if (rect.bottom >= box.top + 8) return i;
      }
    }
    const idx = matches.findIndex((m) => m.page >= anchorPage);
    return idx >= 0 ? idx : 0;
  }

  async function focusMatch() {
    const seq = ++focusSeq;
    const match = searchMatches[searchIndex];
    if (!match) return;
    const entry = entries[match.page - 1];
    if (!entry) return;
    const readyOnPage = !!entry.canvas && entry.renderedScale === scale && !!entry.node.querySelector(".pdf-text-layer span");
    if (!readyOnPage) {
      await gotoPage(match.page);
      if (seq !== focusSeq) return;
      await ensureRendered(entry);
      if (seq !== focusSeq) return;
    } else if (current !== match.page) {
      current = match.page;
      label();
      PR.emit("pdf-page", current);
    }
    if (!entry.canvas || seq !== focusSeq) return;
    const needle = String(searchQuery || "").toLowerCase().replace(/\s+/g, "");
    if (needle && (!entry.textMap || !pageMatches.has(entry.number))) {
      buildIndex(entry);
      pageMatches.set(entry.number, findMatches(entry, needle));
    }
    paintHighlights();
    const list = pageMatches.get(entry.number) || [];
    const dom = list[clamp(match.pageIndex, 0, Math.max(0, list.length - 1))];
    const range = dom ? rangeFor(entry, dom) : null;
    const host = scroller();
    if (!range || !host) return;
    const rect = range.getBoundingClientRect(), box = host.getBoundingClientRect();
    host.scrollTop += rect.top - box.top - host.clientHeight / 2 + rect.height / 2;
  }

  async function search(query) {
    const seq = ++searchSeq;
    const text = String(query || "").trim();
    searchQuery = text;
    searchMatches = [];
    searchIndex = 0;
    pageMatches.clear();
    if (!text || !pdf) {
      for (const entry of entries) if (entry.canvas) applySearch(entry);
      paintHighlights();
      label();
      return;
    }
    const needle = text.toLowerCase().replace(/\s+/g, "");
    const anchorPage = current;
    const found = [];
    for (let n = 1; n <= pdf.numPages; n++) {
      let joined = pageTextCache.get(n);
      if (joined === undefined) {
        const page = await pdf.getPage(n);
        if (seq !== searchSeq) return;
        const content = await page.getTextContent();
        if (seq !== searchSeq) return;
        joined = content.items.map((item) => String(item.str || "")).join("").toLowerCase().replace(/\s+/g, "");
        pageTextCache.set(n, joined);
      }
      const hits = countMatches(joined, needle);
      for (let i = 0; i < hits; i += 1) found.push({ page: n, pageIndex: i });
    }
    if (seq !== searchSeq) return;
    searchMatches = found;
    if (!searchMatches.length) { PR.toast(PR.t("没有找到")); paintHighlights(); label(); return; }
    for (const entry of entries) {
      if (!entry.canvas) continue;
      if (!entry.textMap) buildIndex(entry);
      pageMatches.set(entry.number, findMatches(entry, needle));
    }
    searchIndex = nearestMatchIndex(searchMatches, anchorPage);
    await focusMatch();
    if (seq !== searchSeq) return;
    paintHighlights();
    label();
  }

  async function searchStep(delta) {
    if (!searchMatches.length) return;
    searchIndex = (searchIndex + delta + searchMatches.length) % searchMatches.length;
    await focusMatch();
    paintHighlights();
    label();
  }

  function clean(text) {
    return PR.dehyphenate(String(text || ""))
      .replace(/\n(?=(?:Abstract|Keywords:|Index Terms|References|Acknowledg(?:e)?ments?|Appendix|\d+(?:\.\d+)*\s+[A-Z]))/g, "\n\n")
      .replace(/([^\n])\n(?=[^\n])/g, "$1 ")
      .replace(/[ \t]+\n/g, "\n")
      .replace(/\n{3,}/g, "\n\n")
      .trim();
  }

  function selectionLayerFrom(target) {
    return target?.closest?.("#originalMain .pdf-text-layer") || null;
  }

  function endTextSelection() {
    if (!isSelecting) return;
    isSelecting = false;
    selectionEntry = null;
    for (const layer of PR.$$("#originalMain .pdf-text-layer.selecting")) layer.classList.remove("selecting");
    for (const end of PR.$$("#originalMain .pdf-text-layer .endOfContent.active")) end.classList.remove("active");
    if (searchQuery) paintHighlights();
  }

  document.addEventListener("mousedown", (event) => {
    if (event.button !== 0) return;
    const layer = selectionLayerFrom(event.target);
    if (!layer) return;
    isSelecting = true;
    selectionEntry = entries[Number(layer.closest(".om-page")?.dataset.page) - 1] || null;
    layer.classList.add("selecting");
    layer.querySelector(".endOfContent")?.classList.add("active");
    PR.$("#pdfselbar")?.classList.remove("open");
    PR.$("#selbar")?.classList.remove("open");
    if (selectionEntry?.renderToken) cancelEntry(selectionEntry);
  }, true);
  document.addEventListener("mousemove", (event) => {
    if (isSelecting && !(event.buttons & 1)) endTextSelection();
  }, true);
  document.addEventListener("mouseup", endTextSelection, true);
  document.addEventListener("pointerup", endTextSelection, true);
  document.addEventListener("pointercancel", endTextSelection, true);
  document.addEventListener("dragend", endTextSelection, true);
  window.addEventListener("blur", endTextSelection);

  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-om]");
    if (!button) return;
    const action = button.dataset.om;
    if (action === "prev") gotoPage(current - 1);
    else if (action === "search-prev") searchStep(-1);
    else if (action === "search-next") searchStep(1);
    else if (action === "next") gotoPage(current + 1);
    else if (action === "fit") fit("width");
    else if (action === "page") fit("page");
    else if (action === "in") { fitMode = ""; updateScale(scale * 1.1); }
    else if (action === "out") { fitMode = ""; updateScale(scale / 1.1); }
  });
  document.addEventListener("keydown", (event) => {
    const searchInput = event.target.closest("[data-om='search']");
    if (searchInput && event.key === "Enter") {
      event.preventDefault();
      const val = searchInput.value.trim();
      if (val && val === searchQuery && searchMatches.length) searchStep(event.shiftKey ? -1 : 1);
      else search(val);
    } else if (searchInput && event.key === "Escape") {
      event.preventDefault();
      if (searchInput.value) { searchInput.value = ""; search(""); }
      searchInput.blur();
    }
    if (event.target.closest("[data-om='page-input']") && event.key === "Enter") {
      event.preventDefault();
      gotoPage(Number(event.target.value));
    }
  });
  document.addEventListener("input", (event) => {
    const searchInput = event.target.closest("[data-om='search']");
    if (searchInput && !searchInput.value.trim() && searchQuery) search("");
  });
  document.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "f" && document.body.classList.contains("view-original")) {
      event.preventDefault();
      const input = PR.$("[data-om='search']");
      input?.focus(); input?.select();
    }
  });
  document.addEventListener("scroll", (event) => {
    if (event.target.closest && event.target.closest("#originalMain .om-scroll")) {
      track();
      scheduleRefresh();
    }
  }, { passive: true, capture: true });
  document.addEventListener("wheel", (event) => {
    if (!event.ctrlKey || !event.target.closest("#originalMain .om-scroll")) return;
    event.preventDefault();
    const host = scroller(), pagesEl = pagesHost();
    if (!host || !pagesEl) return;
    preview = preview || scale;
    preview = clamp(preview * Math.exp(-event.deltaY * .0015), .2, 5);
    pagesEl.style.transformOrigin = "50% 0";
    pagesEl.style.transform = "scale(" + preview / scale + ")";
    clearTimeout(previewTimer);
    previewTimer = setTimeout(() => {
      const committed = preview;
      preview = 0;
      pagesEl.style.transform = "";
      fitMode = "";
      updateScale(committed);
    }, 150);
  }, { passive: false });
  document.addEventListener("copy", (event) => {
    const selection = getSelection();
    if (!selection || selection.isCollapsed || !event.clipboardData || !selection.rangeCount) return;
    const range = selection.getRangeAt(0);
    const node = range.startContainer;
    const element = node.nodeType === 1 ? node : node.parentElement;
    if (!element?.closest("#originalMain .pdf-text-layer")) return;
    const raw = PR.selectionText ? PR.selectionText(range) : selection.toString();
    event.clipboardData.setData("text/plain", clean(raw || selection.toString()));
    event.preventDefault();
  });

  const layoutObserver = typeof ResizeObserver !== "undefined" ? new ResizeObserver(() => {
    clearTimeout(layoutTimer);
    layoutTimer = setTimeout(() => { if (fitMode) fit(fitMode); }, 150);
  }) : null;
  if (layoutObserver && scroller()) layoutObserver.observe(scroller());

  PR.originalView = {
    show: () => { render().then(() => updatePriorities(true)); },
    render,
    fit,
    gotoPage,
    gotoDestination,
    resolveDestination,
    annotationFor: (element) => annotationBindings.get(element) || null,
    pageEntry: (number) => entries[Number(number) - 1] || null,
    isSelecting: () => isSelecting
      || (typeof getSelection === "function" && !getSelection().isCollapsed)
      || !!PR.$("#pdfselbar")?.classList.contains("open"),
    search,
    searchStep,
    currentPage: () => current,
    document: () => pdf,
    viewport: (page) => pdf?.getPage(page).then((p) => p.getViewport({ scale })),
    renderThumbnail,
    setThumbnailsActive,
    refresh: () => updatePriorities(true),
    stats: () => ({
      firstPaintMs: Math.round(firstPaintMs),
      navigationPaintMs,
      pdfLoadMs,
      firstPageLoadMs,
      firstPageRenderMs,
      renderCount,
      cacheHits,
      maxCanvasPixels,
      maxCanvasPixelsLimit: MAX_CANVAS_PIXELS,
      cachedPages: entries.filter((entry) => entry.canvas && entry.renderedScale === scale).map((entry) => entry.number),
      pageRenders: Object.fromEntries(entries.map((entry) => [entry.number, entry.renders || 0])),
      scale,
      dpr: cappedDpr(),
    }),
  };
})(window.PR);
