/* Hover previews for internal PDF links, rendered from the real PDF page. */
(function (PR) {
  "use strict";

  const STORAGE_KEY = "noetis-pdf-link-preview";
  const SHOW_DELAY = 240;
  const HIDE_DELAY = 200;
  const MAX_CANVAS_PIXELS = 4500000;
  const CACHE_LIMIT = 6;
  const CACHE_PIXELS = 24000000;
  const TOP_SAFE = 54;
  const TARGET_TOP = 58;

  const clamp = (n, a, b) => Math.max(a, Math.min(b, n));

  function previewScale(baseWidth, baseHeight, viewWidth, dpr, maxPixels) {
    const width = Math.max(1, viewWidth);
    const d = Math.max(1, Math.min(Number(dpr) || 1, 2));
    let cssScale = clamp((width / Math.max(1, baseWidth)) * 1.42, 1.65, 2.2);
    let outputScale = d;
    const pixels = baseWidth * cssScale * baseHeight * cssScale * outputScale * outputScale;
    if (pixels > maxPixels) {
      outputScale = Math.sqrt(maxPixels / Math.max(1, baseWidth * cssScale * baseHeight * cssScale));
    }
    return { cssScale, outputScale };
  }

  function detectContentLeft(canvas, cssWidth, cssHeight, vy) {
    if (!canvas || !canvas.width || !canvas.height || cssWidth <= 0 || cssHeight <= 0) return null;
    let ctx;
    try { ctx = canvas.getContext("2d"); } catch (_) { return null; }
    if (!ctx || typeof ctx.getImageData !== "function") return null;
    const scaleX = canvas.width / cssWidth;
    const scaleY = canvas.height / cssHeight;
    const y0 = Math.max(0, Math.floor((vy - 24) * scaleY));
    const y1 = Math.min(canvas.height, Math.ceil((vy + 220) * scaleY));
    const bandH = y1 - y0;
    if (bandH <= 0) return null;
    let data;
    try { data = ctx.getImageData(0, y0, canvas.width, bandH).data; } catch (_) { return null; }
    const w = canvas.width;
    const startX = Math.floor(w * 0.01);
    const stepY = Math.max(1, Math.floor(bandH / 80));
    const stepX = Math.max(1, Math.floor(w / 600));
    let minX = w;
    for (let y = 0; y < bandH; y += stepY) {
      const rowOffset = y * w * 4;
      for (let x = startX; x < minX; x += stepX) {
        const idx = rowOffset + x * 4;
        if (data[idx] < 245 || data[idx + 1] < 245 || data[idx + 2] < 245) {
          minX = x;
          break;
        }
      }
    }
    if (minX >= w) return null;
    return minX / scaleX;
  }

  function targetScroll(vx, vy, contentWidth, contentHeight, canvasWidth, canvasHeight) {
    const maxTop = Math.max(0, canvasHeight - contentHeight);
    const maxLeft = Math.max(0, canvasWidth - contentWidth);
    let left = 0;
    if (maxLeft > 0) {
      if (maxLeft <= 96) {
        const centered = Math.round(maxLeft / 2);
        left = (vx >= centered + 12 && vx <= centered + contentWidth - 12)
          ? centered
          : clamp(vx - 26, 0, maxLeft);
      } else {
        left = clamp(vx - 26, 0, maxLeft);
      }
    }
    return {
      top: clamp(vy - TARGET_TOP, 0, maxTop),
      left,
    };
  }

  function placeCard(anchor, cardWidth, cardHeight, viewportWidth, viewportHeight, hostRect, topSafe = TOP_SAFE) {
    const pad = 8;
    const minLeft = Math.max(pad, hostRect ? hostRect.left + pad : pad);
    const maxLeft = Math.min(viewportWidth - cardWidth - pad, hostRect ? hostRect.right - cardWidth - pad : viewportWidth - cardWidth - pad);
    let left = anchor.left + anchor.width / 2 - cardWidth / 2;
    left = clamp(left, Math.min(minLeft, maxLeft), Math.max(minLeft, maxLeft));
    let top = anchor.bottom + pad;
    if (top + cardHeight > viewportHeight - pad) top = anchor.top - cardHeight - pad;
    top = clamp(top, topSafe, Math.max(topSafe, viewportHeight - cardHeight - pad));
    return { left, top };
  }

  function createController(options) {
    const {
      document: pdfDocument,
      resolve,
      goto,
      selecting,
      t = (text) => text,
      storage = null,
      ui,
      setTimeout: setT = setTimeout,
      clearTimeout: clearT = clearTimeout,
      dpr = () => 1,
      createCanvas = () => document.createElement("canvas"),
      maxCanvasPixels = MAX_CANVAS_PIXELS,
      showDelay = SHOW_DELAY,
      hideDelay = HIDE_DELAY,
      cacheLimit = CACHE_LIMIT,
      cachePixels = CACHE_PIXELS,
    } = options;

    let enabled = true;
    try { enabled = !storage || storage.getItem(STORAGE_KEY) !== "0"; } catch (_) { enabled = true; }
    let pending = null, current = null;
    let showTimer = null, hideTimer = null;
    let generation = 0, pendingSeq = 0, task = null;
    let cache = new Map(), cachePixelsTotal = 0;
    let hoverLink = false, hoverCard = false;

    const clearShow = () => { if (showTimer) { clearT(showTimer); showTimer = null; } };
    const clearHide = () => { if (hideTimer) { clearT(hideTimer); hideTimer = null; } };

    function trimCache() {
      while (cache.size > cacheLimit || cachePixelsTotal > cachePixels) {
        const first = cache.entries().next().value;
        if (!first) break;
        cache.delete(first[0]);
        const evicted = first[1];
        cachePixelsTotal -= evicted.pixels || 0;
        if (evicted.canvas && !evicted.canvas.isConnected) {
          evicted.canvas.width = 0;
          evicted.canvas.height = 0;
        }
      }
    }

    function closeCard() {
      generation += 1;
      if (task) {
        try { task.cancel(); } catch (_) { /* Render may already be settled. */ }
        task = null;
      }
      current = null;
      hoverCard = false;
      ui.hide();
    }

    function hide() {
      pending = null;
      hoverLink = false;
      clearShow();
      clearHide();
      closeCard();
    }

    function scheduleHide() {
      clearHide();
      hideTimer = setT(() => {
        hideTimer = null;
        if (!hoverCard && !hoverLink) hide();
      }, hideDelay);
    }

    function scheduleShow(link, binding, rect) {
      clearShow();
      clearHide();
      if (!enabled || selecting() || !binding || binding.dest == null) {
        if (!enabled || selecting()) hide();
        else if (current && !hoverCard) scheduleHide();
        return;
      }
      if (current && current.link === link) {
        hoverLink = true;
        return;
      }
      hoverLink = true;
      const seq = ++pendingSeq;
      pending = { link, binding, rect, seq };
      showTimer = setT(() => {
        showTimer = null;
        if (!pending || pending.seq !== seq) return;
        const next = pending;
        pending = null;
        show(next);
      }, showDelay);
    }

    function linkOut(link) {
      hoverLink = false;
      if (pending && pending.link === link) {
        pending = null;
        clearShow();
      }
      if (current) scheduleHide();
    }

    function cardEnter() {
      hoverCard = true;
      clearHide();
    }

    function cardLeave() {
      hoverCard = false;
      scheduleHide();
    }

    function cardScroll() {
      clearHide();
    }

    function mainScroll() {
      hide();
    }

    function escape() {
      hide();
    }

    function jump() {
      if (!current || !current.resolved || current.binding.dest == null) return;
      const dest = current.binding.dest;
      hide();
      try { goto(dest); } catch (_) { /* Destination is already validated. */ }
    }

    async function renderPage(page, scale, key) {
      const cssViewport = page.getViewport({ scale: scale.cssScale });
      const viewport = page.getViewport({ scale: scale.cssScale * scale.outputScale });
      const canvas = createCanvas();
      canvas.width = Math.max(1, Math.floor(viewport.width));
      canvas.height = Math.max(1, Math.floor(viewport.height));
      if (canvas.style) {
        canvas.style.width = cssViewport.width + "px";
        canvas.style.height = cssViewport.height + "px";
      }
      const context = canvas.getContext("2d", { alpha: false });
      const render = page.render({ canvasContext: context, viewport });
      task = render;
      try {
        await render.promise;
      } catch (error) {
        if (error?.name !== "RenderingCancelledException") console.warn("PDF link preview render failed", error);
        return null;
      } finally {
        if (task === render) task = null;
      }
      const item = {
        canvas,
        viewport: cssViewport,
        cssWidth: cssViewport.width,
        cssHeight: cssViewport.height,
        pixels: canvas.width * canvas.height,
      };
      cache.set(key, item);
      cachePixelsTotal += item.pixels;
      trimCache();
      return item;
    }

    async function show(request) {
      if (!request) return;
      if (!enabled || selecting()) return;
      const doc = pdfDocument();
      if (!doc) return;
      if (task) {
        try { task.cancel(); } catch (_) { /* Render may already be settled. */ }
        task = null;
      }
      const my = ++generation;
      ui.show(t("链接预览"), "", request.binding.title || "");
      ui.position(request.rect);
      ui.loading(t("正在加载预览…"));
      current = { ...request, resolved: null };
      let resolved = null;
      try { resolved = await resolve(request.binding.dest); } catch (_) { resolved = null; }
      if (!resolved || my !== generation) {
        if (my === generation) hide();
        return;
      }
      current.resolved = resolved;
      ui.setPage(t("第 {page} 页", { page: resolved.pageNumber }));
      let page;
      try { page = await doc.getPage(resolved.pageNumber); } catch (_) { page = null; }
      if (!page || my !== generation) {
        if (my === generation) hide();
        return;
      }
      const base = page.getViewport({ scale: 1 });
      const viewWidth = Math.max(1, ui.contentWidth());
      const viewHeight = Math.max(1, ui.contentHeight());
      const scale = previewScale(base.width, base.height, viewWidth, dpr(), maxCanvasPixels);
      const key = `${resolved.pageNumber}@${scale.cssScale.toFixed(2)}@${scale.outputScale.toFixed(2)}`;
      let item = cache.get(key);
      if (item) {
        cache.delete(key);
        cache.set(key, item);
      } else {
        item = await renderPage(page, scale, key);
      }
      if (!item || my !== generation) return;
      const point = item.viewport.convertToViewportPoint(resolved.x, resolved.y);
      let vx = clamp(point[0], 0, item.cssWidth);
      const vy = clamp(point[1], 0, item.cssHeight);
      const pageLeft = Array.isArray(resolved.view) ? resolved.view[0] : 0;
      const missingX = resolved.hasX === false || (resolved.hasX == null && resolved.x <= pageLeft + 2) || resolved.x <= pageLeft + 2;
      let scrollTargetX = vx;
      if (missingX) {
        const detected = detectContentLeft(item.canvas, item.cssWidth, item.cssHeight, vy);
        if (detected != null) {
          scrollTargetX = detected;
          vx = clamp(detected - 10, 6, item.cssWidth);
        }
      }
      ui.canvas(item.canvas, item.cssWidth, item.cssHeight, vx, vy);
      const actualWidth = Math.max(1, ui.contentWidth());
      const actualHeight = Math.max(1, ui.contentHeight());
      const scroll = targetScroll(scrollTargetX, vy, actualWidth, actualHeight, item.cssWidth, item.cssHeight);
      ui.scrollTo(scroll.top, scroll.left);
      ui.ready();
      if (!hoverCard && !hoverLink && !request.link.matches?.(":hover")) scheduleHide();
    }

    function setEnabled(value) {
      enabled = !!value;
      try { storage?.setItem(STORAGE_KEY, enabled ? "1" : "0"); } catch (_) { /* Storage may be unavailable. */ }
      if (!enabled) hide();
    }

    return {
      scheduleShow,
      linkOut,
      cardEnter,
      cardLeave,
      cardScroll,
      mainScroll,
      escape,
      jump,
      hide,
      setEnabled,
      enabled: () => enabled,
      state: () => ({
        enabled,
        pending: !!pending,
        current: !!current,
        cacheSize: cache.size,
        cachePixels: cachePixelsTotal,
        generation,
      }),
    };
  }

  function createDomUi() {
    let controller = null;
    let card = null, scroll = null, stage = null, titleEl = null, pageEl = null;
    let loadingEl = null, dot = null, jumpBtn = null, closeBtn = null;

    function ensure() {
      if (card) return;
      card = document.createElement("div");
      card.id = "pdfLinkPreview";
      card.className = "pdf-link-preview";
      card.hidden = true;
      card.setAttribute("role", "dialog");
      card.setAttribute("aria-label", PR.t("链接预览"));
      card.innerHTML =
        '<div class="pdf-link-preview-head">' +
          '<span class="pdf-link-preview-title"></span>' +
          '<span class="pdf-link-preview-page"></span>' +
          '<button class="pdf-link-preview-jump" type="button"></button>' +
          '<button class="pdf-link-preview-close" type="button"></button>' +
        '</div>' +
        '<div class="pdf-link-preview-scroll" tabindex="0">' +
          '<div class="pdf-link-preview-stage"><span class="pdf-link-preview-dot" hidden></span></div>' +
          '<div class="pdf-link-preview-loading" hidden></div>' +
        '</div>';
      document.body.append(card);
      scroll = card.querySelector(".pdf-link-preview-scroll");
      stage = card.querySelector(".pdf-link-preview-stage");
      titleEl = card.querySelector(".pdf-link-preview-title");
      pageEl = card.querySelector(".pdf-link-preview-page");
      loadingEl = card.querySelector(".pdf-link-preview-loading");
      dot = card.querySelector(".pdf-link-preview-dot");
      jumpBtn = card.querySelector(".pdf-link-preview-jump");
      closeBtn = card.querySelector(".pdf-link-preview-close");
      jumpBtn.textContent = PR.t("跳转");
      closeBtn.textContent = "×";
      closeBtn.setAttribute("aria-label", PR.t("关闭"));
      card.addEventListener("pointerenter", () => controller?.cardEnter());
      card.addEventListener("pointerleave", () => controller?.cardLeave());
      card.addEventListener("wheel", (event) => event.stopPropagation(), { passive: true });
      scroll.addEventListener("wheel", (event) => event.stopPropagation(), { passive: true });
      scroll.addEventListener("scroll", (event) => {
        event.stopPropagation();
        controller?.cardScroll();
      }, { passive: true });
      jumpBtn.addEventListener("click", () => controller?.jump());
      closeBtn.addEventListener("click", () => controller?.hide());
    }

    return {
      setController(next) { controller = next; },
      show(title, page, overlaid) {
        ensure();
        titleEl.textContent = overlaid || title;
        pageEl.textContent = page;
        card.hidden = false;
        card.classList.add("open");
      },
      hide() {
        if (!card) return;
        card.hidden = true;
        card.classList.remove("open", "ready");
        dot.hidden = true;
      },
      setPage(text) {
        ensure();
        pageEl.textContent = text;
      },
      loading(text) {
        ensure();
        loadingEl.hidden = false;
        loadingEl.textContent = text;
        stage.replaceChildren(dot);
        dot.hidden = true;
        jumpBtn.disabled = true;
      },
      position(rect) {
        ensure();
        card.style.visibility = "hidden";
        card.style.left = "0px";
        card.style.top = "0px";
        const width = card.offsetWidth || 780;
        const height = card.offsetHeight || 458;
        const host = document.querySelector("#originalMain")?.getBoundingClientRect();
        const at = placeCard(rect, width, height, window.innerWidth, window.innerHeight, host);
        card.style.left = Math.round(at.left) + "px";
        card.style.top = Math.round(at.top) + "px";
        card.style.visibility = "";
      },
      contentWidth() {
        ensure();
        return scroll.clientWidth || scroll.offsetWidth || 778;
      },
      contentHeight() {
        ensure();
        return scroll.clientHeight || scroll.offsetHeight || 420;
      },
      canvas(canvas, width, height, vx, vy) {
        ensure();
        stage.style.width = width + "px";
        stage.style.height = height + "px";
        stage.replaceChildren(canvas, dot);
        dot.hidden = false;
        dot.style.left = vx + "px";
        dot.style.top = vy + "px";
        loadingEl.hidden = true;
      },
      scrollTo(top, left) {
        ensure();
        scroll.scrollTop = Math.max(0, Math.min(scroll.scrollHeight - scroll.clientHeight, top));
        scroll.scrollLeft = Math.max(0, Math.min(scroll.scrollWidth - scroll.clientWidth, left));
      },
      ready() {
        ensure();
        loadingEl.hidden = true;
        jumpBtn.disabled = false;
        card.classList.add("ready");
      },
      contains(node) { return !!card && !!node && card.contains(node); },
      isOpen() { return !!card && !card.hidden; },
    };
  }

  function init() {
    if (typeof document === "undefined" || !document.body || !PR.originalView) return;
    const ui = createDomUi();
    let storage = null;
    try { storage = window.localStorage; } catch (_) { /* Storage may be unavailable. */ }
    const controller = createController({
      document: () => PR.originalView.document(),
      resolve: (dest) => PR.originalView.resolveDestination(dest),
      goto: (dest) => PR.originalView.gotoDestination(dest),
      selecting: () => PR.originalView.isSelecting(),
      t: PR.t,
      storage,
      ui,
      dpr: () => Math.min(window.devicePixelRatio || 1, 2),
      createCanvas: () => document.createElement("canvas"),
      setTimeout: (fn, ms) => window.setTimeout(fn, ms),
      clearTimeout: (id) => window.clearTimeout(id),
    });
    ui.setController(controller);
    PR.pdfLinkPreview = Object.assign(PR.pdfLinkPreview || {}, {
      enabled: controller.enabled,
      setEnabled: controller.setEnabled,
      toggle: () => { controller.setEnabled(!controller.enabled()); return controller.enabled(); },
      hide: controller.hide,
    });

    document.addEventListener("pointerover", (event) => {
      if (event.pointerType === "touch") return;
      const link = event.target.closest?.("#originalMain [data-noetis-link-preview]");
      if (!link) return;
      if (event.buttons !== 0 || PR.originalView.isSelecting()) {
        controller.hide();
        return;
      }
      const binding = PR.originalView.annotationFor(link);
      if (!binding) return;
      controller.scheduleShow(link, binding, link.getBoundingClientRect());
    }, true);
    document.addEventListener("pointerout", (event) => {
      const link = event.target.closest?.("#originalMain [data-noetis-link-preview]");
      if (!link) return;
      if (link.contains(event.relatedTarget) || ui.contains(event.relatedTarget)) return;
      controller.linkOut(link);
    }, true);
    document.addEventListener("pointerdown", (event) => {
      if (ui.contains(event.target)) return;
      controller.hide();
    }, true);
    document.addEventListener("mousedown", (event) => {
      if (ui.contains(event.target)) return;
      if (event.target.closest?.("#originalMain .pdf-text-layer")) controller.hide();
    }, true);
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") controller.hide();
    }, true);
    document.addEventListener("scroll", (event) => {
      if (event.target.closest?.("#originalMain .om-scroll")) controller.mainScroll();
    }, true);
    document.addEventListener("selectionchange", () => {
      if (ui.isOpen() && PR.originalView.isSelecting()) controller.hide();
    });
    window.addEventListener("resize", () => controller.hide(), { passive: true });
    PR.on("pdf-page", () => controller.hide());
    PR.on("pdf-link-jump", () => controller.hide());
  }

  PR.pdfLinkPreview = {
    _test: {
      createController,
      previewScale,
      detectContentLeft,
      targetScroll,
      placeCard,
      clamp,
    },
  };

  const hasDOM = typeof document !== "undefined" && !!document.body;
  if (hasDOM && PR.originalView) init();
})(window.PR);
