/* Chrome-style PDF sidebar: native outline + virtualized thumbnails. */
(function (PR) {
  "use strict";
  const bar = () => PR.$("#pdfSidebar");
  const state = { open: false, tab: "outline", outline: [], current: 1, doc: null, thumbs: [], observer: null };
  const storeKey = "noetis-pdf-sidebar";

  async function documentProxy() {
    if (state.doc) return state.doc;
    for (let i = 0; i < 60 && !state.doc; i++) {
      state.doc = PR.originalView?.document?.();
      if (!state.doc) await new Promise(r => setTimeout(r, 100));
    }
    return state.doc;
  }

  async function destination(dest) {
    const doc = await documentProxy();
    if (typeof dest === "string") dest = await doc.getDestination(dest);
    if (!Array.isArray(dest) || !dest.length) return null;
    const ref = dest[0];
    const page = typeof ref === "number" ? ref + 1 : (await doc.getPageIndex(ref)) + 1;
    const kind = dest[1]?.name || "";
    const args = dest.slice(2);
    let y = null;
    if (kind === "XYZ") y = args[1];
    else if (["FitH", "FitBH", "FitV"].includes(kind)) y = args[0];
    return { page, y: Number.isFinite(y) ? y : null };
  }

  function outlineRow(item, level, parent) {
    const row = document.createElement("div");
    row.className = "outline-row";
    row.style.paddingLeft = (8 + level * 14) + "px";
    const hasChildren = Array.isArray(item.items) && item.items.length > 0;
    row.innerHTML = (hasChildren ? '<button class="outline-toggle" aria-label="' + PR.esc(PR.t("展开")) + '">▸</button>' : '<span class="outline-dot"></span>') +
      '<button class="outline-title"></button>';
    const title = row.querySelector(".outline-title");
    title.textContent = item.title || PR.t("未命名章节");
    title.title = item.title || "";
    const child = document.createElement("div");
    child.className = "outline-children";
    child.hidden = level > 0;
    if (hasChildren) {
      row.querySelector(".outline-toggle").addEventListener("click", (event) => {
        event.stopPropagation();
        child.hidden = !child.hidden;
        row.querySelector(".outline-toggle").textContent = child.hidden ? "▸" : "▾";
      });
      item.items.forEach((kid) => child.append(outlineRow(kid, level + 1, child)));
    }
    const jump = async () => {
      if (item.url) { window.open(item.url, "_blank", "noopener"); return; }
      const target = await destination(item.dest);
      if (target) PR.originalView?.gotoPage(target.page, target.y);
    };
    title.addEventListener("click", jump);
    destination(item.dest).then((target) => {
      if (target) { row._page = target.page; markCurrent(state.current); }
    }).catch(() => {});
    parent.append(row, child);
    return row;
  }

  function renderOutline() {
    const host = PR.$("#pdfSidebar .outline-list");
    host.replaceChildren();
    if (!state.outline.length) {
      host.innerHTML = '<p class="sidebar-empty">' + PR.t("此 PDF 无内置目录") + ' <button class="linkish" data-sidebar-tab="thumbs">' + PR.t("查看缩略图") + "</button></p>";
      if (state.tab === "outline") switchTab("thumbs");
      return;
    }
    state.outline.forEach((item) => host.append(outlineRow(item, 0, host)));
    markCurrent(state.current);
  }

  function markCurrent(page) {
    state.current = page;
    let best = null;
    for (const node of PR.$$("#pdfSidebar .outline-row")) {
      const item = node._outline;
      if (!item) continue;
    }
    for (const node of PR.$$("#pdfSidebar .outline-title")) {
      node.classList.remove("active");
    }
    // Highlight the last visible outline entry whose destination page <= current.
    for (const node of PR.$$("#pdfSidebar .outline-row")) {
      const target = node._page;
      if (target != null && target <= page) best = node;
    }
    best?.querySelector(".outline-title")?.classList.add("active");
    markThumbs(page);
  }

  function thumbsActive() {
    return state.open && state.tab === "thumbs";
  }

  function syncThumbnails() {
    PR.originalView?.setThumbnailsActive?.(thumbsActive());
    if (thumbsActive()) queueVisibleThumbs();
  }

  async function renderThumb(cell) {
    if (!thumbsActive() || cell.dataset.rendered === "1" || cell.dataset.rendering === "1") return;
    cell.dataset.rendering = "1";
    const canvas = await PR.originalView?.renderThumbnail?.(Number(cell.dataset.page));
    delete cell.dataset.rendering;
    if (!canvas || !cell.isConnected || !thumbsActive()) return;
    cell.querySelector(".thumb-canvas")?.replaceChildren(canvas);
    cell.dataset.rendered = "1";
  }

  function queueVisibleThumbs() {
    const host = PR.$("#pdfSidebar .thumb-list");
    if (!host) return;
    const box = host.getBoundingClientRect();
    state.thumbs.forEach((cell) => {
      if (cell.dataset.rendered === "1") return;
      const rect = cell.getBoundingClientRect();
      if (rect.bottom >= box.top - 200 && rect.top <= box.bottom + 200) renderThumb(cell);
    });
  }

  function makeThumbs() {
    const host = PR.$("#pdfSidebar .thumb-list");
    if (!state.doc || state.thumbs.length) { syncThumbnails(); return; }
    host.replaceChildren();
    state.thumbs = [];
    for (let n = 1; n <= state.doc.numPages; n++) {
      const cell = document.createElement("button");
      cell.className = "thumb-cell";
      cell.dataset.page = String(n);
      cell.innerHTML = '<div class="thumb-canvas"></div><div class="thumb-label">' + n + "</div>";
      cell.addEventListener("click", () => PR.originalView?.gotoPage(n));
      host.append(cell);
      state.thumbs.push(cell);
    }
    state.observer?.disconnect();
    state.observer = new IntersectionObserver((items) => {
      if (!thumbsActive()) return;
      for (const item of items) if (item.isIntersecting) renderThumb(item.target);
    }, { root: host, rootMargin: "200px 0px" });
    state.thumbs.forEach(cell => state.observer.observe(cell));
    markThumbs(state.current);
    syncThumbnails();
  }

  function markThumbs(page) {
    for (const cell of state.thumbs) {
      const on = Number(cell.dataset.page) === page;
      cell.classList.toggle("active", on);
      if (on) cell.scrollIntoView({ block: "nearest" });
    }
  }

  function switchTab(tab) {
    state.tab = tab;
    PR.$$("#pdfSidebar [data-sidebar-tab]").forEach(b => b.classList.toggle("on", b.dataset.sidebarTab === tab));
    PR.$("#pdfSidebar .outline-pane").hidden = tab !== "outline";
    PR.$("#pdfSidebar .thumb-pane").hidden = tab !== "thumbs";
    if (tab === "thumbs") makeThumbs();
    syncThumbnails();
    state.outline.length ? null : tab === "outline" && switchTab("thumbs");
  }

  function toggle(force) {
    state.open = force == null ? !state.open : !!force;
    bar().classList.toggle("open", state.open);
    document.body.classList.toggle("pdf-sidebar-open", state.open);
    PR.ls.set(storeKey, { open: state.open, tab: state.tab });
    if (state.open && state.tab === "thumbs") makeThumbs();
    syncThumbnails();
  }

  async function load() {
    state.doc = await documentProxy();
    if (!state.doc) return;
    try { state.outline = (await state.doc.getOutline()) || []; } catch (_) { state.outline = []; }
    if (!state.outline.length) state.tab = "thumbs";
    renderOutline();
    switchTab(state.tab);
  }

  document.addEventListener("click", (event) => {
    const tab = event.target.closest("[data-sidebar-tab]");
    if (tab) { switchTab(tab.dataset.sidebarTab); return; }
    if (event.target.closest("[data-pdf-sidebar-close]")) toggle(false);
  });
  PR.on("pdf-page", (page) => markCurrent(Number(page) || 1));
  PR.on("rendered", () => { if (!state.outline.length) load(); });
  PR.$("#pdfSidebar .thumb-list")?.addEventListener("scroll", () => {
    if (thumbsActive()) queueVisibleThumbs();
  }, { passive: true });
  PR.togglePdfSidebar = toggle;
  PR.toggleDrawer = toggle;
  const saved = PR.ls.get(storeKey, null);
  if (saved?.tab) state.tab = saved.tab;
  setTimeout(load, 300);
  if (saved?.open) toggle(true);
})(window.PR);
