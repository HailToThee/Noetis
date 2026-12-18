/* PDF-only annotations: marks over the original page, page-margin cards and the notes panel. */
(function (PR) {
  "use strict";
  const S = PR.state;
  const COLORS = ["yellow", "green", "blue", "pink"];
  const COLOR_LABEL = { yellow: PR.t("黄色"), green: PR.t("绿色"), blue: PR.t("蓝色"), pink: PR.t("红色") };
  const STYLE_LABEL = { highlight: PR.t("高亮"), underline: PR.t("下划线") };
  const state = { color: "yellow", filterColor: "all", filterType: "all", expanded: new Set(), editor: null };
  const number = (v) => (Number.isFinite(Number(v)) ? Number(v) : 0);
  const noteById = (id) => (S.reader.notes || {})[id];
  const allNotes = () => Object.values(S.reader.notes || {}).filter((n) => !n.deleted);
  const pageNotes = (page) => allNotes().filter((n) => number(n.page) === number(page));
  const discPage = (e) => {
    const direct = number(e?.page);
    if (direct) return direct;
    const match = String(e?.anchor || "").match(/^p(\d+)(?:-|$)/i);
    return match ? Number(match[1]) : 0;
  };
  const pageDiscussions = (page) => (S.discussion.entries || []).filter((e) => discPage(e) === number(page));
  const colorOf = (n) => (COLORS.includes(n.color) ? n.color : "yellow");
  const styleOf = (n) => (n.style === "underline" ? "underline" : "highlight");
  const pageNode = (page) => PR.$('#originalMain .om-page[data-page="' + number(page) + '"]');

  function rectsFromRange(range, node) {
    if (!range || !node || !node.getBoundingClientRect) return [];
    const box = node.getBoundingClientRect();
    if (!box.width || !box.height) return [];
    const raw = [...range.getClientRects()]
      .filter((r) => r.width > 1 && r.height > 1)
      .map((r) => {
        const left = Math.max(r.left, box.left), right = Math.min(r.right, box.right);
        const top = Math.max(r.top, box.top), bottom = Math.min(r.bottom, box.bottom);
        return { x: (left - box.left) / box.width, y: (top - box.top) / box.height,
                 w: (right - left) / box.width, h: (bottom - top) / box.height };
      })
      .filter((r) => r.w > 0 && r.h > 0)
      .sort((a, b) => a.y - b.y || a.x - b.x);
    const merged = [];
    for (const r of raw) {
      const last = merged[merged.length - 1];
      const sameLine = last && Math.abs((last.y + last.h / 2) - (r.y + r.h / 2)) < Math.max(last.h, r.h) * .4;
      if (sameLine && r.x <= last.x + last.w + .02) {
        const right = Math.max(last.x + last.w, r.x + r.w);
        const bottom = Math.max(last.y + last.h, r.y + r.h);
        last.x = Math.min(last.x, r.x);
        last.y = Math.min(last.y, r.y);
        last.w = right - last.x;
        last.h = bottom - last.y;
      } else merged.push({ ...r });
    }
    return merged;
  }

  function captureSelection(range, node) {
    const rects = rectsFromRange(range, node);
    return rects.length ? { page: number(node.closest(".om-page")?.dataset.page), rects } : null;
  }

  function create(selection, opts = {}) {
    if (!selection || !selection.page || !selection.rects?.length) return null;
    const note = {
      id: PR.uid("n"), kind: "note", page: number(selection.page),
      style: opts.style === "underline" ? "underline" : "highlight",
      color: COLORS.includes(opts.color) ? opts.color : state.color,
      quote: String(selection.quote || "").trim(), body: String(opts.body || ""),
      rects: selection.rects.map((r) => ({ x: +r.x.toFixed(5), y: +r.y.toFixed(5), w: +r.w.toFixed(5), h: +r.h.toFixed(5) })),
      created: PR.nowIso(), updated: PR.nowIso(),
    };
    PR.commit({ op: "note", note });
    try { getSelection()?.removeAllRanges(); } catch (_) { /* Selection may be gone. */ }
    refresh();
    return note;
  }

  function save(note, patch) {
    if (!note) return null;
    const next = { ...note, ...patch, updated: PR.nowIso() };
    PR.commit({ op: "note", note: next });
    refresh();
    return next;
  }

  function remove(note) {
    if (!note) return;
    PR.commit({ op: "note_del", id: note.id });
    refresh();
  }

  function markHtml(note) {
    if (!note.rects?.length) return "";
    const cls = "pdf-mark " + styleOf(note) + " c-" + colorOf(note);
    return note.rects.map((r) => '<i class="' + cls + '" data-note="' + PR.esc(note.id) + '" style="left:' +
      (r.x * 100).toFixed(3) + "%;top:" + (r.y * 100).toFixed(3) + "%;width:" + (r.w * 100).toFixed(3) +
      "%;height:" + (r.h * 100).toFixed(3) + '%"></i>').join("");
  }

  function quoteHtml(text) {
    const q = String(text || "").trim();
    return q ? '<div class="pdf-note-quote">' + PR.t("「{q}」", { q: PR.esc(q.slice(0, 220)) }) + "</div>" : "";
  }

  function mineCard(n) {
    const body = String(n.body || "").trim();
    return '<article class="pdf-note-card c-' + colorOf(n) + '" data-pdf-note-card="' + PR.esc(n.id) + '">' +
      '<header><span>' + PR.esc(STYLE_LABEL[styleOf(n)]) + " · " + PR.esc(COLOR_LABEL[colorOf(n)]) + "</span><time>" + PR.esc(PR.shortTime(n.updated || n.created)) + "</time></header>" +
      quoteHtml(n.quote) + (body ? '<div class="pdf-note-body">' + PR.mdBlocks(body) + "</div>" : "") +
      '<footer><button data-pdf-note="edit">' + PR.t("编辑") + '</button><button data-pdf-note="ask">' + PR.t("问 AI") + '</button><button data-pdf-note="del">' + PR.t("删除") + "</button></footer></article>";
  }

  function aiCard(e) {
    const q = String(e.q || "").trim();
    return '<article class="pdf-note-card ai" data-pdf-disc-card="' + PR.esc(e.id) + '">' +
      '<header><span>' + PR.t("AI · 边注") + "</span><time>" + PR.esc(PR.shortTime(e.updated || e.at)) + "</time></header>" +
      quoteHtml(e.quote) + (q ? '<div class="pdf-note-q">' + PR.esc(q) + "</div>" : "") +
      '<div class="pdf-note-body">' + PR.mdBlocks(e.body || "") + "</div>" +
      '<footer><button data-pdf-disc="ask">' + PR.t("追问") + '</button><button data-pdf-disc="del">' + PR.t("删除") + "</button></footer></article>";
  }

  function renderPage(page, node) {
    node = node || pageNode(page);
    if (!node) return;
    let layer = node.querySelector(".pdf-marks-layer");
    if (!layer) {
      layer = document.createElement("div");
      layer.className = "pdf-marks-layer";
      node.insertBefore(layer, node.querySelector(".pdf-text-layer"));
    }
    layer.innerHTML = pageNotes(page).map(markHtml).join("");
    renderCards(page, node);
  }

  function renderCards(page, node) {
    const mine = pageNotes(page).filter((n) => String(n.body || "").trim());
    const ai = pageDiscussions(page);
    let host = node.querySelector(".pdf-page-notes");
    if (!mine.length && !ai.length) {
      host?.remove();
      state.expanded.delete(number(page));
      return;
    }
    if (!host) {
      host = document.createElement("div");
      host.className = "pdf-page-notes";
      node.append(host);
    }
    const inspector = PR.$("#pdfInspector.open");
    const rightLimit = inspector ? inspector.getBoundingClientRect().left : window.innerWidth;
    const space = rightLimit - node.getBoundingClientRect().right;
    const expanded = state.expanded.has(number(page));
    const wide = space >= 258;
    host.classList.toggle("wide", wide);
    host.classList.toggle("compact", !wide);
    host.classList.toggle("expanded", !wide && expanded);
    const total = mine.length + ai.length;
    if (!wide && !expanded) {
      host.innerHTML = '<button class="pdf-notes-badge" type="button" data-pdf-notes-expand="' + number(page) + '" title="' +
        PR.esc(PR.t("这一页有 {n} 条边注", { n: total })) + '">' + PR.icon("note", "sm") +
        "<b>" + total + "</b></button>";
    } else {
      const head = !wide
        ? '<div class="pdf-notes-head"><span>' + PR.t("第 {p} 页边注", { p: number(page) }) + " (" + total + ')</span>' +
          '<button type="button" class="pdf-notes-close" data-pdf-notes-collapse="' + number(page) + '" title="' + PR.t("收起") + '">' + PR.t("收起") + " ×</button></div>"
        : "";
      host.innerHTML = head + mine.map(mineCard).join("") + ai.map(aiCard).join("");
    }
  }

  function updateTabBadge() {
    const tab = PR.$('#pdfInspector [data-inspector-tab="notes"]');
    if (!tab) return;
    const web = (S.paper?.meta || {}).source_type === "web";
    const count = allNotes().filter((n) => number(n.page) || (web && n.quote)).length + (S.discussion.entries || []).filter((e) => discPage(e)).length;
    tab.textContent = count ? PR.t("笔记") + " (" + count + ")" : PR.t("笔记");
  }

  function refresh() {
    PR.$$("#originalMain .om-page").forEach((node) => renderPage(number(node.dataset.page), node));
    updateTabBadge();
    renderPanel();
  }

  function refreshLayout() {
    PR.$$("#originalMain .om-page").forEach((node) => {
      const p = number(node.dataset.page);
      if (node.querySelector(".pdf-page-notes") || pageNotes(p).some((n) => String(n.body || "").trim()) || pageDiscussions(p).length) {
        renderCards(p, node);
      }
    });
  }

  function panelItems() {
    const items = [];
    const web = (S.paper?.meta || {}).source_type === "web";
    for (const n of allNotes()) {
      const page = number(n.page);
      if (!page && !web) continue;
      if (!page && !n.quote) continue;
      if (state.filterType === "ai") continue;
      if (state.filterColor !== "all" && colorOf(n) !== state.filterColor) continue;
      items.push({ kind: "note", page, time: n.created || n.updated || "", data: n });
    }
    if (state.filterType !== "mine" && state.filterColor === "all") {
      for (const e of S.discussion.entries || []) {
        const p = discPage(e);
        if (!p) continue;
        items.push({ kind: "ai", page: p, time: e.at || e.updated || "", data: e });
      }
    }
    return items.sort((a, b) => a.page - b.page || (a.time > b.time ? -1 : 1));
  }

  function renderPanel() {
    const host = PR.$("#pdfInspector [data-pane='notes']");
    if (!host) return;
    const items = panelItems();
    const dot = (c) => '<button class="pdf-filter-dot dot-' + c + (state.filterColor === c ? " on" : "") + '" data-pdf-filter-color="' + c + '" title="' + PR.esc(COLOR_LABEL[c]) + '"></button>';
    host.innerHTML = '<div class="pdf-notes-panel">' +
      '<div class="pdf-notes-filters">' +
      '<span class="pdf-filter-label">' + PR.t("颜色") + "</span>" +
      '<button class="pdf-filter-chip' + (state.filterColor === "all" ? " on" : "") + '" data-pdf-filter-color="all">' + PR.t("全部") + "</button>" + COLORS.map(dot).join("") +
      '<span class="pdf-filter-label">' + PR.t("类型") + "</span>" +
      '<button class="pdf-filter-chip' + (state.filterType === "all" ? " on" : "") + '" data-pdf-filter-type="all">' + PR.t("全部") + "</button>" +
      '<button class="pdf-filter-chip' + (state.filterType === "mine" ? " on" : "") + '" data-pdf-filter-type="mine">' + PR.t("我的标注") + "</button>" +
      '<button class="pdf-filter-chip' + (state.filterType === "ai" ? " on" : "") + '" data-pdf-filter-type="ai">' + PR.t("AI 边注") + "</button></div>" +
      '<div class="pdf-notes-list">' + (items.length ? items.map((it) => {
        const body = '<div class="pdf-note-page">' + (it.page ? PR.t("第 {p} 页", { p: it.page }) : PR.t("网页")) + "</div>" +
          (it.kind === "ai" ? aiCard(it.data) : mineCard(it.data));
        return '<div class="pdf-note-panel-item" data-pdf-jump="' + (it.page || 0) + '" data-pdf-jump-id="' + PR.esc(it.data.id) + '">' + body + "</div>";
      }).join("") : '<p class="pdf-notes-empty">' + PR.t("还没有标注。选中 PDF 文字后可以高亮、下划线或记笔记。") + "</p>") + "</div></div>";
  }

  function openEditor(id) {
    const n = noteById(id);
    if (!n) return;
    state.editor = { id, color: colorOf(n) };
    let box = PR.$("#pdfNoteEditor");
    if (!box) {
      box = document.createElement("div");
      box.id = "pdfNoteEditor";
      box.className = "pdf-note-editor";
      document.body.append(box);
    }
    box.innerHTML = '<div class="pdf-note-editor-head"><b>' + PR.t("笔记") + '</b><button data-pdf-editor="close" aria-label="' + PR.t("关闭") + '">×</button></div>' +
      '<div class="pdf-note-editor-quote">' + PR.esc((n.quote || "").slice(0, 220)) + "</div>" +
      '<textarea data-pdf-editor="text" rows="5" placeholder="' + PR.t("写下你的理解、疑问或联想…（支持 $公式$、**粗体**）") + '">' + PR.esc(n.body || "") + "</textarea>" +
      '<div class="pdf-note-editor-foot"><span class="pdf-note-colors">' + COLORS.map((c) =>
        '<button class="pdf-color-dot dot-' + c + (state.editor.color === c ? " on" : "") + '" data-pdf-editor-color="' + c + '" title="' + PR.esc(COLOR_LABEL[c]) + '"></button>').join("") + "</span>" +
      '<button class="btn sm line" data-pdf-editor="delete">' + PR.t("删除") + '</button><span class="grow"></span>' +
      '<button class="btn sm" data-pdf-editor="cancel">' + PR.t("取消") + '</button><button class="btn sm primary" data-pdf-editor="save">' + PR.t("保存") + "</button></div>";
    box.classList.add("open");
    const ta = box.querySelector("textarea");
    ta.focus();
    ta.setSelectionRange(ta.value.length, ta.value.length);
  }

  function closeEditor() {
    state.editor = null;
    PR.$("#pdfNoteEditor")?.classList.remove("open");
  }

  function saveEditor() {
    const box = PR.$("#pdfNoteEditor"), ed = state.editor;
    if (!box || !ed) return;
    const n = noteById(ed.id);
    if (!n) return closeEditor();
    save(n, { body: box.querySelector("textarea")?.value || "", color: ed.color });
    closeEditor();
  }

  function markMenu(n, x, y) {
    let box = PR.$("#pdfMarkMenu");
    if (!box) {
      box = document.createElement("div");
      box.id = "pdfMarkMenu";
      box.className = "pdf-mark-menu";
      document.body.append(box);
    }
    box.dataset.note = n.id;
    box.innerHTML = '<div class="pdf-mark-menu-colors">' + COLORS.map((c) =>
      '<button class="pdf-color-dot dot-' + c + (colorOf(n) === c ? " on" : "") + '" data-pdf-mark-color="' + c + '" title="' + PR.esc(COLOR_LABEL[c]) + '"></button>').join("") +
      '<button class="pdf-mark-style" data-pdf-mark-style="' + (styleOf(n) === "highlight" ? "underline" : "highlight") + '">' +
      (styleOf(n) === "highlight" ? PR.t("改成下划线") : PR.t("改成高亮")) + "</button></div>" +
      '<div class="pdf-mark-menu-actions"><button data-pdf-mark-action="note">' + PR.t("笔记") + '</button>' +
      '<button data-pdf-mark-action="ask">' + PR.t("问 AI") + '</button><button data-pdf-mark-action="delete">' + PR.t("删除") + "</button></div>";
    box.style.left = Math.max(8, Math.min(innerWidth - 260, x - 90)) + "px";
    box.style.top = Math.max(56, Math.min(innerHeight - 130, y + 12)) + "px";
    box.classList.add("open");
  }

  function closeMarkMenu() { PR.$("#pdfMarkMenu")?.classList.remove("open"); }

  async function jump(page, id) {
    PR.openInspector?.("notes");
    const p = number(page);
    if (!p) {
      const card = PR.$('#pdfInspector [data-pdf-disc-card="' + CSS.escape(id || "") + '"], #pdfInspector [data-pdf-note-card="' + CSS.escape(id || "") + '"]');
      if (card) card.scrollIntoView({ block: "nearest", behavior: "smooth" });
      return;
    }
    await PR.originalView?.gotoPage?.(p);
    setTimeout(() => {
      const node = pageNode(page);
      node?.classList.add("pdf-flash-page");
      if (id) node?.querySelectorAll('.pdf-mark[data-note="' + id + '"]').forEach((m) => m.classList.add("flash"));
      setTimeout(() => {
        node?.classList.remove("pdf-flash-page");
        node?.querySelectorAll(".pdf-mark.flash").forEach((m) => m.classList.remove("flash"));
      }, 1200);
    }, 60);
  }

  function ask(n) {
    closeMarkMenu();
    closeEditor();
    PR.chatAsk?.({ anchor: "head", quote: n.quote || "", page: number(n.page) || null,
      source: n.page ? PR.t("原文 P.{p}", { p: n.page }) : PR.t("原文") });
  }

  async function revealPageNotes(page, entryId) {
    const p = number(page);
    if (!p) return;
    if (PR.originalView?.currentPage?.() !== p) await PR.originalView?.gotoPage?.(p);
    state.expanded.add(p);
    renderPage(p);
    const host = pageNode(p)?.querySelector(".pdf-page-notes");
    if (host) {
      const target = (entryId && host.querySelector('[data-pdf-disc-card="' + entryId + '"]')) || host;
      target.scrollIntoView({ block: "nearest", behavior: "smooth" });
      target.classList.remove("pdf-notes-flash");
      void target.offsetWidth;
      target.classList.add("pdf-notes-flash");
      setTimeout(() => target.classList.remove("pdf-notes-flash"), 1200);
    }
  }

  async function deleteDiscussion(id) {
    try {
      await PR.api("/api/p/" + PR.pid + "/discussion_del", { method: "POST", body: { id } });
      S.discussion.entries = (S.discussion.entries || []).filter((e) => e.id !== id);
      refresh();
      PR.renderChat?.();
    } catch (e) { PR.toast(PR.t("删除失败：{msg}", { msg: PR.esc(e.message) })); }
  }

  document.addEventListener("click", async (event) => {
    const collapse = event.target.closest("[data-pdf-notes-collapse]");
    if (collapse) {
      const page = number(collapse.dataset.pdfNotesCollapse);
      state.expanded.delete(page);
      renderPage(page);
      return;
    }
    const expand = event.target.closest("[data-pdf-notes-expand]");
    if (expand) {
      const page = number(expand.dataset.pdfNotesExpand);
      state.expanded.has(page) ? state.expanded.delete(page) : state.expanded.add(page);
      renderPage(page);
      return;
    }
    if (state.expanded.size && !event.target.closest(".pdf-page-notes, #pdfMarkMenu, #pdfNoteEditor, [data-c='pin']")) {
      const pagesToClose = [...state.expanded];
      state.expanded.clear();
      pagesToClose.forEach((p) => renderPage(p));
    }
    const filterColor = event.target.closest("[data-pdf-filter-color]");
    if (filterColor) { state.filterColor = filterColor.dataset.pdfFilterColor; renderPanel(); return; }
    const filterType = event.target.closest("[data-pdf-filter-type]");
    if (filterType) { state.filterType = filterType.dataset.pdfFilterType; renderPanel(); return; }
    const markAction = event.target.closest("[data-pdf-mark-action]");
    if (markAction) {
      const box = PR.$("#pdfMarkMenu"), n = noteById(box?.dataset.note);
      if (!n) return;
      if (markAction.dataset.pdfMarkAction === "note") openEditor(n.id);
      else if (markAction.dataset.pdfMarkAction === "ask") ask(n);
      else if (markAction.dataset.pdfMarkAction === "delete") { remove(n); closeMarkMenu(); }
      return;
    }
    const markColor = event.target.closest("[data-pdf-mark-color]");
    if (markColor) {
      const box = PR.$("#pdfMarkMenu"), n = noteById(box?.dataset.note);
      if (!n) return;
      save(n, { color: markColor.dataset.pdfMarkColor });
      markMenu(noteById(n.id), box.getBoundingClientRect().left + 90, box.getBoundingClientRect().top - 12);
      return;
    }
    const markStyle = event.target.closest("[data-pdf-mark-style]");
    if (markStyle) {
      const box = PR.$("#pdfMarkMenu"), n = noteById(box?.dataset.note);
      if (!n) return;
      save(n, { style: markStyle.dataset.pdfMarkStyle });
      markMenu(noteById(n.id), box.getBoundingClientRect().left + 90, box.getBoundingClientRect().top - 12);
      return;
    }
    const noteAction = event.target.closest("[data-pdf-note]");
    if (noteAction) {
      const card = noteAction.closest("[data-pdf-note-card]");
      const n = card && noteById(card.dataset.pdfNoteCard);
      if (!n) return;
      if (noteAction.dataset.pdfNote === "edit") openEditor(n.id);
      else if (noteAction.dataset.pdfNote === "ask") ask(n);
      else if (noteAction.dataset.pdfNote === "del") remove(n);
      return;
    }
    const discAction = event.target.closest("[data-pdf-disc]");
    if (discAction) {
      const card = discAction.closest("[data-pdf-disc-card]");
      const e = card && (S.discussion.entries || []).find((x) => x.id === card.dataset.pdfDiscCard);
      if (!e) return;
      if (discAction.dataset.pdfDisc === "del") deleteDiscussion(e.id);
      else if (discAction.dataset.pdfDisc === "ask") PR.chatAsk?.({ anchor: "head", quote: e.quote || "", page: number(e.page) || null,
        source: e.page ? PR.t("原文 P.{p}", { p: e.page }) : PR.t("原文") });
      return;
    }
    const editor = event.target.closest("[data-pdf-editor]");
    if (editor) {
      const act = editor.dataset.pdfEditor;
      if (act === "close" || act === "cancel") closeEditor();
      else if (act === "save") saveEditor();
      else if (act === "delete" && state.editor) { remove(noteById(state.editor.id)); closeEditor(); }
      return;
    }
    const editorColor = event.target.closest("[data-pdf-editor-color]");
    if (editorColor && state.editor) {
      state.editor.color = editorColor.dataset.pdfEditorColor;
      PR.$$("#pdfNoteEditor [data-pdf-editor-color]").forEach((b) => b.classList.toggle("on", b === editorColor));
      return;
    }
    const jumpEl = event.target.closest("[data-pdf-jump]");
    if (jumpEl && !event.target.closest("[data-pdf-note], [data-pdf-disc]")) {
      jump(number(jumpEl.dataset.pdfJump), jumpEl.dataset.pdfJumpId);
      return;
    }
    const layer = event.target.closest?.("#originalMain .pdf-text-layer");
    if (layer) {
      const sel = getSelection();
      if (sel && !sel.isCollapsed) return;
      const node = layer.closest(".om-page");
      const page = number(node?.dataset.page);
      const box = node?.getBoundingClientRect();
      if (!box) return;
      const x = (event.clientX - box.left) / box.width, y = (event.clientY - box.top) / box.height;
      const n = pageNotes(page).find((note) => (note.rects || []).some((r) => x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h));
      if (n) { event.preventDefault(); markMenu(n, event.clientX, event.clientY); }
      else closeMarkMenu();
    } else if (!event.target.closest("#pdfMarkMenu, #pdfNoteEditor")) {
      closeMarkMenu();
    }
  }, true);

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (state.editor) closeEditor();
    closeMarkMenu();
    if (state.expanded.size) {
      const pagesToClose = [...state.expanded];
      state.expanded.clear();
      pagesToClose.forEach((p) => renderPage(p));
    }
  });

  PR.on("reader", () => refresh());
  PR.on("remote", (names) => { if (names?.includes?.("reader") || names?.includes?.("discussion")) refresh(); });
  window.addEventListener("resize", PR.debounce(() => refreshLayout(), 150));

  PR.pdfNotes = {
    create, refresh, refreshLayout, renderPage, renderPanel, openEditor, save, remove, jump, revealPageNotes,
    rectsFromRange, captureSelection,
    setColor: (c) => { if (COLORS.includes(c)) state.color = c; },
    color: () => state.color,
    colors: COLORS,
  };
})(window.PR);
