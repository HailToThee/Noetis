const { contextBridge, ipcRenderer } = require("electron");

function subscribe(channel, callback) {
  const listener = (_event, data) => callback(data);
  ipcRenderer.on(channel, listener);
  return () => ipcRenderer.removeListener(channel, listener);
}

  // 只有受信任的桌面标签页外壳使用此接口，互动网页使用独立的预加载脚本。
contextBridge.exposeInMainWorld("noetisInteractive", {
  open: (id, mode) => ipcRenderer.invoke("noetis:interactive-open", id, mode),
  archive: id => ipcRenderer.invoke("noetis:interactive-archive", id),
  visibleTexts: id => ipcRenderer.invoke("noetis:interactive-visible-texts", id),
  display: (id, rect) => ipcRenderer.invoke("noetis:interactive-display", id, rect),
  close: id => ipcRenderer.invoke("noetis:interactive-close", id),
  language: (id, translated) => ipcRenderer.invoke("noetis:interactive-language", id, translated),
  selection: (id, command, data) => ipcRenderer.invoke("noetis:reader-selection", id, command, data),
  onSelection: callback => subscribe("noetis:reader-selection", callback),
  onState: callback => subscribe("noetis:interactive-state", callback),
  onLabels: callback => subscribe("noetis:label-batch", callback),
  onShortcut: callback => subscribe("noetis:interactive-shortcut", callback),
  navigate: (id, url) => ipcRenderer.invoke("noetis:web-navigate", id, url),
  back: (id) => ipcRenderer.invoke("noetis:web-back", id),
  forward: (id) => ipcRenderer.invoke("noetis:web-forward", id),
  reload: (id) => ipcRenderer.invoke("noetis:web-reload", id),
  openExternal: (id) => ipcRenderer.invoke("noetis:web-open-external", id),
  extractContent: (id, force) => ipcRenderer.invoke("noetis:web-extract-content", id, force === true),
});

contextBridge.exposeInMainWorld("noetisWeb", {
  open: (id, mode) => ipcRenderer.invoke("noetis:web-open", id, mode),
  close: id => ipcRenderer.invoke("noetis:web-close", id),
  display: (id, rect) => ipcRenderer.invoke("noetis:web-display", id, rect),
  navigate: (id, url) => ipcRenderer.invoke("noetis:web-navigate", id, url),
  back: id => ipcRenderer.invoke("noetis:web-back", id),
  forward: id => ipcRenderer.invoke("noetis:web-forward", id),
  reload: id => ipcRenderer.invoke("noetis:web-reload", id),
  openExternal: id => ipcRenderer.invoke("noetis:web-open-external", id),
  extractContent: (id, force) => ipcRenderer.invoke("noetis:web-extract-content", id, force === true),
  bar: (id, data) => ipcRenderer.invoke("noetis:web-bar", id, data),
  hideBar: id => ipcRenderer.invoke("noetis:web-hide-bar", id),
  onState: callback => subscribe("noetis:web-state", callback),
  onSelection: callback => subscribe("noetis:web-selection", callback),
  onExtracted: callback => subscribe("noetis:web-extracted", callback),
  onSynced: callback => subscribe("noetis:web-synced", callback),
  onBarPick: callback => subscribe("noetis:web-bar-pick", callback),
});

contextBridge.exposeInMainWorld("noetisDesktop", {
  isElectron: true,
  platform: process.platform,
  windowZoom: (percent) => ipcRenderer.invoke("noetis:window-zoom", percent),
  minimize: () => ipcRenderer.invoke("noetis:window-minimize"),
  toggleMaximize: () => ipcRenderer.invoke("noetis:window-toggle-maximize"),
  close: () => ipcRenderer.invoke("noetis:window-close"),
  isMaximized: () => ipcRenderer.invoke("noetis:window-is-maximized"),
  onMaximized: (callback) => subscribe("noetis:window-maximized", callback),
  pickFolder: () => ipcRenderer.invoke("noetis:pick-folder"),
  saveExport: (payload) => ipcRenderer.invoke("noetis:save-export", payload),
  exportDirectory: () => ipcRenderer.invoke("noetis:export-directory"),
  relaunch: () => ipcRenderer.invoke("noetis:relaunch"),
  updateState: () => ipcRenderer.invoke("noetis:update-state"),
  downloadUpdate: () => ipcRenderer.invoke("noetis:update-download"),
  installUpdate: () => ipcRenderer.invoke("noetis:update-install"),
  navigate: (id, url) => ipcRenderer.invoke("noetis:web-navigate", id, url),
  back: (id) => ipcRenderer.invoke("noetis:web-back", id),
  forward: (id) => ipcRenderer.invoke("noetis:web-forward", id),
  reload: (id) => ipcRenderer.invoke("noetis:web-reload", id),
  openExternal: (id) => ipcRenderer.invoke("noetis:web-open-external", id),
  extractContent: (id, force) => ipcRenderer.invoke("noetis:web-extract-content", id, force === true),
  onUpdateState: (callback) => {
    const listener = (_event, state) => callback(state);
    ipcRenderer.on("noetis:update-state", listener);
    return () => ipcRenderer.removeListener("noetis:update-state", listener);
  },
  /* 退出软件前来一下：页面写完回一声，主进程才停后端（见 main.cjs） */
  onBeforeQuit: (callback) => {
    const listener = async () => {
      try {
        const result = await callback();
        const ok = result !== false && !(Array.isArray(result) && result.some(value => value === false));
        ipcRenderer.send("noetis:page-saved", { ok });
      } catch (error) {
        ipcRenderer.send("noetis:page-saved", { ok: false, error: error.message });
      }
    };
    ipcRenderer.on("noetis:before-quit", listener);
    return () => ipcRenderer.removeListener("noetis:before-quit", listener);
  },
});
