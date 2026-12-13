/* 阅读器 Aa、全局设置、字号快捷键和手机版导出共用的排版规则。 */
(function (PR) {
  "use strict";

  PR.TYPE_DEFAULTS = { fs: 21, measure: 35, lh: 1.9, font: "serif", customFont: "", margin: true };
  PR.savedDockSide = prefs => prefs.dockSide ?? (PR.ls.get("noetis-dock-left", false) ? "left" : "right");
  PR.typeRanges = {
    fs: { min: 13, max: 28, step: 1 },
    measure: { min: 26, max: 50, step: 1 },
    lh: { min: 1.5, max: 2.4, step: 0.05 },
  };

  PR.typeSlider = function (key, label, unit, value, { min, max, step }) {
    const limits = ' min="' + min + '" max="' + max + '" step="' + step + '" value="' + value + '"';
    const button = (direction, name, disabled) => '<button type="button" data-step="' + direction +
      '" aria-label="' + name + '"' + (disabled ? " disabled" : "") + '>' + (direction < 0 ? "−" : "+") + '</button>';
    return '<div class="type-slider"><label for="range-' + key + '">' + label + '</label>' +
      button(-1, PR.t("减小{setting}", {setting: label}), value <= min) +
      '<input type="range" id="range-' + key + '" data-r="' + key + '"' + limits + '>' +
      button(1, PR.t("增大{setting}", {setting: label}), value >= max) +
      '<label class="type-value"><input type="number" inputmode="' + (step < 1 ? "decimal" : "numeric") +
      '" data-rv="' + key + '" aria-label="' + label + unit + '"' + limits + '></label></div>';
  };

  PR.readingFontField = function (prefs) {
    const local = prefs.font === "custom" && prefs.customFont;
    const value = local ? PR.esc(prefs.customFont) : prefs.font === "sans" ? PR.t("黑体") : PR.t("宋体");
    const key = local ? "local:" + value : prefs.font === "sans" ? "sans" : "serif";
    return '<input class="input reading-font" type="text" role="combobox" aria-expanded="false" aria-autocomplete="list" ' +
      'aria-label="' + PR.t("字体") + '" placeholder="' + PR.t("搜索字体") + '" autocomplete="off" spellcheck="false" ' +
      'data-choice="' + key + '" value="' + value + '">';
  };

  const SERIF_ZH_FALLBACK = '"Noto Serif SC", "Source Han Serif SC", "Source Han Serif CN", "Songti SC", "STSong", serif';
  const SERIF_EN_FALLBACK = '"Source Serif 4", "Source Serif Pro", Charter, "Iowan Old Style", Georgia, "Noto Serif SC", serif';
  const SANS_ZH_FALLBACK = '"Noto Sans SC", "Source Han Sans SC", "PingFang SC", "Microsoft YaHei UI", "Microsoft YaHei", sans-serif';
  const SANS_EN_FALLBACK = '"Source Sans 3", "Segoe UI", "Helvetica Neue", Arial, "Noto Sans SC", sans-serif';
  const UI_FALLBACK = '"Noto Sans SC", "Segoe UI", "PingFang SC", "Microsoft YaHei UI", system-ui, sans-serif';

  PR.applyReadingFont = (prefs, root) => {
    if (!root?.style) return;
    const style = root.style;
    const font = prefs?.font || "serif";
    const name = String(prefs?.customFont || "").trim();
    const quoted = name ? '"' + name.replace(/["\\]/g, "\\$&") + '"' : "";
    if (font === "custom" && quoted) {
      style.setProperty("--reader-zh", quoted + ", " + SERIF_ZH_FALLBACK);
      style.setProperty("--reader-en", quoted + ", " + SERIF_EN_FALLBACK);
      style.setProperty("--reader-table", quoted + ", " + SERIF_EN_FALLBACK + ", " + SERIF_ZH_FALLBACK);
      style.setProperty("--serif-zh", quoted + ", " + SERIF_ZH_FALLBACK);
      style.setProperty("--ui", quoted + ", " + UI_FALLBACK);
    } else if (font === "sans") {
      style.setProperty("--reader-zh", SANS_ZH_FALLBACK);
      style.setProperty("--reader-en", SANS_EN_FALLBACK);
      style.setProperty("--reader-table", SANS_EN_FALLBACK + ", " + SANS_ZH_FALLBACK);
      style.setProperty("--serif-zh", SANS_ZH_FALLBACK);
      style.removeProperty("--ui");
    } else {
      style.removeProperty("--reader-zh");
      style.removeProperty("--reader-en");
      style.removeProperty("--reader-table");
      style.removeProperty("--serif-zh");
      style.removeProperty("--ui");
    }
  };

  PR.typeValues = function (key) {
    const { min, max, step } = PR.typeRanges[key];
    const steps = Math.round((max - min) / step);
    return Array.from({ length: steps + 1 }, (_, i) => Number((min + i * step).toFixed(2)));
  };

  PR.clampFontSize = function (size) {
    const { min, max } = PR.typeRanges.fs;
    return Math.min(max, Math.max(min, size));
  };
})(window.PR);
