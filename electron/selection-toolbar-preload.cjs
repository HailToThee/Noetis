const {ipcRenderer} = require("electron");
window.addEventListener("DOMContentLoaded", () => {
  const bar = document.getElementById("selbar");
  let token;
  ipcRenderer.on("noetis:toolbar-paint", (_event, model) => {
    token = model.token;
    const root = document.documentElement;
    root.dataset.theme = typeof model.theme === "string" && model.theme ? model.theme : "light";
    if (typeof model.lang === "string" && model.lang) root.lang = model.lang;
    else root.lang = "zh-CN";
    root.dataset.target = typeof model.target === "string" ? model.target : "";
    const fonts = model.fonts && typeof model.fonts === "object" ? model.fonts : {};
    for (const [key, name] of [["zh", "--reader-zh"], ["en", "--reader-en"], ["ui", "--ui"]]) {
      const value = typeof fonts[key] === "string" ? fonts[key].trim().slice(0, 300) : "";
      if (value) root.style.setProperty(name, value);
      else if (typeof root.style.removeProperty === "function") root.style.removeProperty(name);
    }
    bar.innerHTML = model.html;
  });
  bar.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (event.isTrusted && button) ipcRenderer.send("noetis:toolbar-pick", token, [...bar.querySelectorAll("button")].indexOf(button));
  });
});
