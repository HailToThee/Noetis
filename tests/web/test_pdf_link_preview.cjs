const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

const ROOT = path.join(__dirname, "../../noetis/web/js/reader");

function load() {
  const PR = {};
  const window = { PR, devicePixelRatio: 1, addEventListener() {}, setTimeout, clearTimeout };
  const context = {
    window,
    document: {},
    PR,
    console,
    setTimeout,
    clearTimeout,
    getSelection: () => ({ isCollapsed: true }),
    localStorage: null,
  };
  for (const file of ["pdf-dest.js", "pdf-link-preview.js"]) {
    vm.runInNewContext(fs.readFileSync(path.join(ROOT, file), "utf8"), context, { filename: file });
  }
  return { PR, window, context };
}

function fakeTimers() {
  let now = 0, next = 1;
  const timers = new Map();
  return {
    setTimeout(fn, ms) {
      const id = next++;
      timers.set(id, { at: now + Math.max(0, Number(ms) || 0), fn });
      return id;
    },
    clearTimeout(id) { timers.delete(id); },
    advance(ms) {
      now += Math.max(0, Number(ms) || 0);
      const due = [...timers.entries()]
        .filter(([, timer]) => timer.at <= now)
        .sort((a, b) => a[1].at - b[1].at);
      for (const [id, timer] of due) {
        timers.delete(id);
        timer.fn();
      }
    },
  };
}

const settle = async (rounds = 8) => {
  for (let i = 0; i < rounds; i += 1) await new Promise((resolve) => setImmediate(resolve));
};

function fakeUi({ width = 520, height = 320 } = {}) {
  const ui = {
    open: false,
    shown: 0,
    hidden: 0,
    title: "",
    page: "",
    loadingText: "",
    canvases: [],
    scrolls: [],
    positions: [],
    readyCount: 0,
    setController() {},
    show(title, page, overlaid) {
      ui.open = true;
      ui.shown += 1;
      ui.title = overlaid || title;
      ui.page = page;
    },
    hide() {
      ui.open = false;
      ui.hidden += 1;
    },
    setPage(value) { ui.page = value; },
    loading(value) { ui.loadingText = value; },
    position(rect) { ui.positions.push(rect); },
    contentWidth: () => width,
    contentHeight: () => height,
    canvas(canvas, w, h, vx, vy) { ui.canvases.push({ canvas, w, h, vx, vy }); },
    scrollTo(top, left) { ui.scrolls.push({ top, left }); },
    ready() { ui.readyCount += 1; },
    contains() { return false; },
    isOpen() { return ui.open; },
  };
  return ui;
}

function fakePage({ view = [0, 0, 612, 792], onRender = null } = {}) {
  const page = {
    view,
    renders: 0,
    canceled: 0,
    getViewport({ scale }) {
      const width = (view[2] - view[0]) * scale;
      const height = (view[3] - view[1]) * scale;
      return {
        width,
        height,
        convertToViewportPoint(x, y) {
          return [(x - view[0]) * scale, (view[3] - y) * scale];
        },
      };
    },
    render() {
      page.renders += 1;
      let resolve, reject;
      const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
      const task = {
        promise,
        cancel() {
          page.canceled += 1;
          reject(Object.assign(new Error("cancelled"), { name: "RenderingCancelledException" }));
        },
        resolve() { resolve(); },
      };
      if (onRender) onRender(task, page);
      else Promise.resolve().then(() => resolve());
      return task;
    },
  };
  return page;
}

function fakePdf(pages = {}) {
  return {
    numPages: 10,
    getDestination: async (name) => pages.dest?.[name] || null,
    getPageIndex: async (ref) => ref.pageIndex,
    getPage: async (number) => pages[number] || (pages[number] = fakePage()),
  };
}

function makeController(overrides = {}) {
  const { PR } = overrides.PR ? { PR: overrides.PR } : load();
  const timers = fakeTimers();
  const ui = overrides.ui || fakeUi(overrides.uiOptions);
  const pdf = overrides.pdf || fakePdf();
  const gotos = [];
  const controller = PR.pdfLinkPreview._test.createController({
    document: () => pdf,
    resolve: overrides.resolve || (async () => overrides.resolved || { pageNumber: 2, x: 100, y: 700 }),
    goto: (dest) => gotos.push(dest),
    selecting: () => !!overrides.selecting,
    t: (text, vars) => String(text).replace("{page}", vars?.page ?? ""),
    storage: null,
    ui,
    setTimeout: timers.setTimeout,
    clearTimeout: timers.clearTimeout,
    dpr: () => overrides.dpr || 1,
    createCanvas: overrides.createCanvas || (() => ({ width: 0, height: 0, style: {}, getContext() { return {}; } })),
    ...overrides.options,
  });
  return { controller, timers, ui, pdf, gotos };
}

const link = () => ({ matches: () => true });
const rect = { left: 100, top: 100, width: 80, height: 20, bottom: 120 };

test("resolves XYZ, FitH, FitR, Fit and numeric destinations", async () => {
  const { PR } = load();
  const view = [0, 0, 612, 792];
  const xyz = PR.pdfDest.parse([0, { name: "XYZ" }, 100, 700, 1.5], 10, view);
  assert.equal(xyz.pageIndex, 0);
  assert.equal(xyz.x, 100);
  assert.equal(xyz.y, 700);
  assert.equal(xyz.hasX, true);
  assert.equal(xyz.hasY, true);
  assert.equal(xyz.zoom, 1.5);

  const fith = PR.pdfDest.parse([0, { name: "FitH" }, 600], 10, view);
  assert.equal(fith.x, 0);
  assert.equal(fith.y, 600);
  assert.equal(fith.hasX, false);
  assert.equal(fith.hasY, true);

  const fitr = PR.pdfDest.parse([0, { name: "FitR" }, 50, 100, 500, 700], 10, view);
  assert.deepEqual([...fitr.rect], [50, 100, 500, 700]);
  assert.equal(fitr.x, 50);
  assert.equal(fitr.y, 700);

  const fit = PR.pdfDest.parse([0, { name: "Fit" }], 10, view);
  assert.equal(fit.x, 0);
  assert.equal(fit.y, 792);
  assert.equal(PR.pdfDest.parse([], 10, view), null);
  assert.equal(PR.pdfDest.parse([99, { name: "Fit" }], 10, view), null);

  const pdf = fakePdf();
  pdf.getDestination = async (name) => name === "fig" ? [{ pageIndex: 4 }, { name: "FitH" }, 600] : null;
  const named = await PR.pdfDest.resolve(pdf, "fig");
  assert.equal(named.pageNumber, 5);
  assert.equal(named.y, 600);
  const numeric = await PR.pdfDest.resolve(pdf, [2, { name: "XYZ" }, 10, 700]);
  assert.equal(numeric.pageNumber, 3);
  assert.equal(await PR.pdfDest.resolve(pdf, "broken"), null);
  assert.equal(await PR.pdfDest.resolve(null, "fig"), null);
});

test("waits for the hover delay and cancels a quick leave", async () => {
  const { controller, timers, ui } = makeController();
  const target = link();
  controller.scheduleShow(target, { dest: {} }, rect);
  timers.advance(100);
  controller.linkOut(target);
  timers.advance(300);
  await settle();
  assert.equal(ui.shown, 0);

  controller.scheduleShow(target, { dest: {} }, rect);
  timers.advance(239);
  await settle();
  assert.equal(ui.shown, 0);
  timers.advance(1);
  await settle();
  assert.equal(ui.shown, 1);
});

test("suppresses the preview while selecting text", async () => {
  const { controller, timers, ui } = makeController({ selecting: true });
  controller.scheduleShow(link(), { dest: {} }, rect);
  timers.advance(500);
  await settle();
  assert.equal(ui.shown, 0);
});

test("keeps the card open while hovered and closes after leaving", async () => {
  const { controller, timers, ui } = makeController();
  const target = link();
  controller.scheduleShow(target, { dest: {} }, rect);
  timers.advance(240);
  await settle();
  assert.equal(ui.isOpen(), true);

  controller.linkOut(target);
  controller.cardEnter();
  timers.advance(300);
  assert.equal(ui.isOpen(), true);

  controller.cardScroll();
  assert.equal(ui.isOpen(), true);

  controller.cardLeave();
  timers.advance(199);
  assert.equal(ui.isOpen(), true);
  timers.advance(1);
  assert.equal(ui.isOpen(), false);
});

test("main scroll and Escape close the preview", async () => {
  const first = makeController();
  first.controller.scheduleShow(link(), { dest: {} }, rect);
  first.timers.advance(240);
  await settle();
  first.controller.mainScroll();
  assert.equal(first.ui.isOpen(), false);

  const second = makeController();
  second.controller.scheduleShow(link(), { dest: {} }, rect);
  second.timers.advance(240);
  await settle();
  second.controller.escape();
  assert.equal(second.ui.isOpen(), false);
});

test("reuses the page canvas for the same target page", async () => {
  const page = fakePage();
  const pdf = fakePdf({ 2: page });
  const { controller, timers, ui } = makeController({ pdf });
  controller.scheduleShow(link(), { dest: { ref: 1 } }, rect);
  timers.advance(240);
  await settle();
  assert.equal(ui.canvases.length, 1);
  assert.equal(page.renders, 1);

  controller.scheduleShow(link(), { dest: { ref: 2 } }, rect);
  timers.advance(240);
  await settle();
  assert.equal(ui.canvases.length, 2);
  assert.equal(page.renders, 1);
});

test("cancels an in-flight preview when the hover target changes", async () => {
  let firstTask = null;
  const firstPage = fakePage({ onRender: (task) => { firstTask = task; } });
  const secondPage = fakePage();
  const pdf = fakePdf({ 2: firstPage, 3: secondPage });
  const resolve = async (dest) => dest.page === 2
    ? { pageNumber: 2, x: 100, y: 700 }
    : { pageNumber: 3, x: 100, y: 600 };
  const { controller, timers, ui } = makeController({ pdf, resolve });

  controller.scheduleShow(link(), { dest: { page: 2 } }, rect);
  timers.advance(240);
  await settle();
  assert.ok(firstTask);

  controller.scheduleShow(link(), { dest: { page: 3 } }, rect);
  timers.advance(240);
  await settle();
  assert.equal(firstPage.canceled, 1);
  assert.equal(secondPage.renders, 1);
  assert.equal(ui.canvases.length, 1);
});

test("clicking jump closes the card and navigates to the destination", async () => {
  const { controller, timers, ui, gotos } = makeController();
  const dest = { page: 2 };
  controller.scheduleShow(link(), { dest }, rect);
  timers.advance(240);
  await settle();
  assert.equal(ui.isOpen(), true);
  controller.jump();
  assert.equal(ui.isOpen(), false);
  assert.deepEqual(gotos, [dest]);
});

test("calculates preview scale, target scroll and card placement", () => {
  const { PR } = load();
  const scale = PR.pdfLinkPreview._test.previewScale(612, 792, 778, 2, 4500000);
  assert.ok(scale.cssScale >= 1.65 && scale.cssScale <= 2.2);
  assert.ok(scale.outputScale <= 2);

  // Portrait page slightly wider than card: center horizontally to trim side margins cleanly
  const centered = PR.pdfLinkPreview._test.targetScroll(120, 400, 558, 360, 604, 780);
  assert.equal(centered.top, 342);
  assert.equal(centered.left, 23);

  // Wide page overflowing significantly: keep target near left with gutter for the dot
  const wide = PR.pdfLinkPreview._test.targetScroll(500, 700, 520, 320, 840, 1080);
  assert.equal(wide.top, 642);
  assert.equal(wide.left, 320);

  const below = PR.pdfLinkPreview._test.placeCard(
    { left: 100, top: 100, width: 80, height: 20, bottom: 120 },
    520, 360, 1400, 900, { left: 0, right: 1200 }, 54
  );
  assert.equal(below.top, 128);
  assert.ok(below.left >= 8);

  const above = PR.pdfLinkPreview._test.placeCard(
    { left: 100, top: 700, width: 80, height: 20, bottom: 720 },
    520, 360, 1400, 900, { left: 0, right: 1200 }, 54
  );
  assert.ok(above.top + 360 <= 900);
});

test("brushing past an adjacent link or returning from card to link keeps current card open", async () => {
  const { controller, timers, ui } = makeController();
  const first = link();
  const neighbor = link();
  controller.scheduleShow(first, { dest: { ref: 1 } }, rect);
  timers.advance(240);
  await settle();
  assert.equal(ui.isOpen(), true);

  // Brush past neighbor link for 50ms on the way to the card
  controller.linkOut(first);
  controller.scheduleShow(neighbor, { dest: { ref: 2 } }, rect);
  timers.advance(50);
  assert.equal(ui.isOpen(), true);
  controller.linkOut(neighbor);
  controller.cardEnter();
  timers.advance(300);
  assert.equal(ui.isOpen(), true);

  // Move from card back onto the original link
  controller.scheduleShow(first, { dest: { ref: 1 } }, rect);
  controller.cardLeave();
  timers.advance(300);
  assert.equal(ui.isOpen(), true);
});

test("LRU eviction releases disconnected preview canvas memory", async () => {
  const canvases = [];
  const resolve = async (dest) => ({ pageNumber: dest.page, x: 100, y: 700 });
  const { controller, timers } = makeController({
    resolve,
    createCanvas: () => {
      const c = { width: 0, height: 0, isConnected: false, style: {}, getContext() { return {}; } };
      canvases.push(c);
      return c;
    },
    options: { cacheLimit: 2 },
  });
  for (const page of [1, 2, 3]) {
    controller.scheduleShow(link(), { dest: { page } }, rect);
    timers.advance(240);
    await settle();
  }
  assert.equal(canvases.length, 3);
  assert.equal(canvases[0].width, 0);
  assert.equal(canvases[0].height, 0);
  assert.ok(canvases[1].width > 0);
  assert.ok(canvases[2].width > 0);
});

test("FitH destinations auto-detect left content margin and align scrollLeft + dot directly to text start", async () => {
  const { controller, timers, ui } = makeController({
    uiOptions: { width: 778, height: 420 },
    resolved: { pageNumber: 2, x: 0, y: 643, hasX: false, hasY: true, view: [0, 0, 612, 792] },
    createCanvas: () => {
      const c = {
        width: 0,
        height: 0,
        style: {},
        getContext() {
          return {
            getImageData(_sx, _sy, sw, sh) {
              const data = new Uint8ClampedArray(sw * sh * 4);
              data.fill(255);
              // Paint dark text pixels starting at x = ~18% of canvas width (108pt / 612pt)
              const inkX = Math.round(sw * (108 / 612));
              for (let y = 0; y < sh; y += 1) {
                for (let x = inkX; x < inkX + 20 && x < sw; x += 1) {
                  const i = (y * sw + x) * 4;
                  data[i] = 20; data[i + 1] = 20; data[i + 2] = 20;
                }
              }
              return { data };
            },
          };
        },
      };
      return c;
    },
  });
  controller.scheduleShow(link(), { dest: "cite.demo" }, rect);
  timers.advance(240);
  await settle();
  assert.equal(ui.canvases.length, 1);
  // Red dot should move off x=0 to just left of the detected content (~185px)
  assert.ok(ui.canvases[0].vx > 150 && ui.canvases[0].vx < 220, `expected vx near 185, got ${ui.canvases[0].vx}`);
  // Horizontal scroll should skip the empty white margin (~168px instead of 0)
  assert.ok(ui.scrolls[0].left > 140 && ui.scrolls[0].left < 200, `expected scrollLeft near 168, got ${ui.scrolls[0].left}`);
});
