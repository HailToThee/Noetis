const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

function util() {
  const PR = { t: x => x, lang: "zh" };
  const context = {
    window: { PR, addEventListener() {} },
    document: { addEventListener() {} },
    localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
    matchMedia: () => ({ matches: false, addEventListener() {} }),
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../../noetis/web/js/common/util.js"), "utf8"), context);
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
