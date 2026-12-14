const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

function util() {
  const PR = { t: x => x, lang: "zh" };
  let walkerNodes = [];
  const context = {
    window: { PR, addEventListener() {} },
    NodeFilter: { SHOW_TEXT: 4 },
    document: {
      addEventListener() {},
      createTreeWalker() {
        let index = 0;
        return { nextNode: () => (index < walkerNodes.length ? walkerNodes[index++] : null) };
      },
    },
    localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
    matchMedia: () => ({ matches: false, addEventListener() {} }),
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../../noetis/web/js/common/util.js"), "utf8"), context);
  PR._runSelection = (items) => {
    const pages = new Map();
    const getPage = (id) => {
      if (!pages.has(id)) pages.set(id, { id });
      return pages.get(id);
    };
    const root = { nodeType: 1, closest: (sel) => (sel === ".pdf-text-layer" ? root : null) };
    walkerNodes = items.map((it) => {
      const pageObj = getPage(it.page || 1);
      const height = it.height ?? 14;
      const right = it.right ?? (it.left + (it.width ?? Math.max(10, it.text.length * 7)));
      const parentElement = {
        getBoundingClientRect: () => ({
          top: it.top,
          bottom: it.top + height,
          left: it.left,
          right,
          width: right - it.left,
          height,
        }),
        closest: (sel) => {
          if (sel === ".pdf-text-layer") return it.outside ? null : root;
          if (sel.includes(".om-page")) return pageObj;
          return null;
        },
      };
      return { data: it.text, parentElement };
    });
    const range = {
      commonAncestorContainer: root,
      startContainer: walkerNodes[0],
      startOffset: 0,
      endContainer: walkerNodes[walkerNodes.length - 1],
      endOffset: walkerNodes[walkerNodes.length - 1].data.length,
      intersectsNode: () => true,
    };
    return PR.cleanSelection(PR.selectionText(range));
  };
  return PR;
}

test("PDF selection removes a hyphen only at a lowercase line break", () => {
  const PR = util();
  assert.equal(PR.dehyphenate("pol-\nicy"), "policy");
  assert.equal(PR.dehyphenate("pol-\n icy"), "policy");
  assert.equal(PR.dehyphenate("pol\u00adicy"), "policy");
  assert.equal(PR.dehyphenate("well-known"), "well-known");
  assert.equal(PR.dehyphenate("pol-\nICY"), "pol-\nICY");
  assert.equal(PR.dehyphenate("state-of-the-art"), "state-of-the-art");
});

test("PDF selection joins wrapped lines and keeps paragraph breaks", () => {
  const PR = util();
  assert.equal(PR.cleanSelection("This is one.\nThis is two."), "This is one. This is two.");
  assert.equal(PR.cleanSelection("This is one.\n\nThis is two."), "This is one.\n\nThis is two.");
  assert.equal(PR.cleanSelection("knowl-\nedge is here."), "knowledge is here.");
  assert.equal(PR.cleanSelection("a   b"), "a b");
  assert.equal(PR.cleanSelection("a\n\n\nb"), "a\n\nb");
  assert.equal(PR.cleanSelection("深度\n学习模型\n\n下一段。"), "深度学习模型\n\n下一段。");
});

test("inline subscripts, superscripts, and tall math lines never split a paragraph", () => {
  const PR = util();
  const text = PR._runSelection([
    // Line 1 with subscript W_0 and superscript ^2
    { text: "Fast weights W", top: 100, left: 70, right: 170, height: 14 },
    { text: "0", top: 109, left: 170, right: 176, height: 9 },
    { text: " minimize loss R", top: 100, left: 177, right: 290, height: 14 },
    { text: "2", top: 93, left: 290, right: 296, height: 9 },
    { text: " over all sequences,", top: 100, left: 297, right: 440, height: 14 },
    // Line 2 with extra +35% TeX lineskip from tall inline math, mid-sentence continuation
    { text: "and update parameters during inference for every step", top: 122, left: 70, right: 438, height: 14 },
    // Line 3 normal line
    { text: "without growing latency.", top: 139, left: 70, right: 240, height: 14 },
  ]);
  assert.equal(
    text,
    "Fast weights W0 minimize loss R2 over all sequences, and update parameters during inference for every step without growing latency."
  );
});

test("two-column and cross-page sentence wraps stay one paragraph while real breaks split", () => {
  const PR = util();
  // Sentence wraps seamlessly from Column 1 bottom to Column 2 top
  const colWrap = PR._runSelection([
    { text: "The model compresses long histories into weight space", top: 760, left: 70, right: 300, height: 14 },
    { text: "and retrieves contextual information across every", top: 777, left: 70, right: 298, height: 14 },
    { text: "timestep during evaluation without extra overhead.", top: 100, left: 340, right: 565, height: 14 },
    // Next paragraph in column 2 starts with first-line indent
    { text: "In addition, our method scales cleanly to 8K steps.", top: 117, left: 356, right: 565, height: 14 },
  ]);
  assert.equal(
    colWrap,
    "The model compresses long histories into weight space and retrieves contextual information across every timestep during evaluation without extra overhead.\n\nIn addition, our method scales cleanly to 8K steps."
  );

  // Sentence wraps across page break without indent
  const pageWrap = PR._runSelection([
    { page: 1, text: "Standard baselines discard suboptimal trajectories", top: 820, left: 70, right: 460, height: 14 },
    { page: 2, text: "even though those failures reveal corrective signals.", top: 80, left: 70, right: 455, height: 14 },
  ]);
  assert.equal(
    pageWrap,
    "Standard baselines discard suboptimal trajectories even though those failures reveal corrective signals."
  );
});

test("indented, block-spaced, short-last-line, and heading paragraphs split accurately", () => {
  const PR = util();
  // Block paragraphs (flush-left, no indent, short last line + normal/modest gap)
  const blockParas = PR._runSelection([
    { text: "Recent robot foundation models operate with short visuomotor context.", top: 100, left: 70, right: 460, height: 14 },
    { text: "At this context length, we unlock new robot capabilities for long tasks.", top: 117, left: 70, right: 458, height: 14 },
    { text: "This concludes paragraph one.", top: 134, left: 70, right: 250, height: 14 },
    { text: "DAgger Distillation Consider a robot rollout with human corrections.", top: 152, left: 70, right: 455, height: 14 },
  ]);
  assert.equal(
    blockParas,
    "Recent robot foundation models operate with short visuomotor context. At this context length, we unlock new robot capabilities for long tasks. This concludes paragraph one.\n\nDAgger Distillation Consider a robot rollout with human corrections."
  );

  // 2-line heading + paragraph selection (even with only 2 lines total!)
  const headingAndPara = PR._runSelection([
    { text: "3.3. Effective Learning from Context", top: 100, left: 70, right: 310, height: 16 },
    { text: "RoboTTT decouples fast weight updates from slow weight updates.", top: 126, left: 70, right: 460, height: 14 },
  ]);
  assert.equal(
    headingAndPara,
    "3.3. Effective Learning from Context\n\nRoboTTT decouples fast weight updates from slow weight updates."
  );
});

test("hanging-indented wrapped list items stay intact while new list items split", () => {
  const PR = util();
  const listText = PR._runSelection([
    { text: "• First contribution introduces a scalable sequence training", top: 100, left: 70, right: 455, height: 14 },
    { text: "recipe for visuomotor policies.", top: 117, left: 86, right: 290, height: 14 },
    { text: "• Second contribution evaluates ten-stage assembly tasks.", top: 134, left: 70, right: 440, height: 14 },
  ]);
  assert.equal(
    listText,
    "• First contribution introduces a scalable sequence training recipe for visuomotor policies.\n\n• Second contribution evaluates ten-stage assembly tasks."
  );
});
