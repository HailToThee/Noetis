/* Dedicated AutoResearch workbench controller: projects, Experiment Tree, playbooks, live chat & logs. */
(function (PR) {
  "use strict";
  const $ = (sel, root = document) => root.querySelector(sel);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const st = {
    token: "",
    projects: [],
    models: [],
    defaultModel: "",
    playbooks: [],
    browserAvailable: false,
    projectId: "",
    project: null,
    tree: { roots: [], nodes: [] },
    threads: [],
    threadId: "",
    selectedRunId: "",
    selectedRunDetail: null,
    activeTab: "overview",
    playbook: "",
    streaming: null,
    pollTimer: null,
    editingProjectId: "",
  };

  const GEAR_SVG = '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M10 13a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM16.5 10l1.5 1-1.3 2.3-1.8-.3-.8 1.3.7 1.7-2 1.1-1.2-1.4h-3.2L7.2 17l-2-1.1.7-1.7-.8-1.3-1.8.3L2 11l1.5-1L2 9l1.3-2.3 1.8.3.8-1.3-.7-1.7 2-1.1 1.2 1.4h3.2L12.8 3l2 1.1-.7 1.7.8 1.3 1.8-.3L18 9z"/></svg>';

  function toast(msg) {
    const el = $("#arToast");
    if (!el) return;
    el.textContent = msg;
    el.hidden = false;
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => { el.hidden = true; }, 4000);
  }

  async function api(url, opts = {}) {
    const headers = { ...(opts.headers || {}) };
    if (opts.method === "POST") {
      headers["Content-Type"] = "application/json";
      headers["X-Token"] = st.token;
    }
    const res = await fetch(url, {
      ...opts,
      headers,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
  }

  function toolLabel(name) {
    const map = {
      academic_search: PR.t("学术文献检索"),
      experiment_tree: PR.t("查看实验树"),
      experiment_create_worktree: PR.t("创建实验 Worktree"),
      experiment_run: PR.t("运行实验命令"),
      experiment_status: PR.t("查看实验状态"),
      experiment_stop: PR.t("停止实验"),
      experiment_log_metrics: PR.t("记录实验指标"),
      experiment_diff: PR.t("查看 Git Diff"),
      worktree_list: PR.t("浏览代码目录"),
      worktree_read: PR.t("读取实验代码"),
      worktree_write: PR.t("修改实验代码"),
      library_search: PR.t("检索文献库"),
      library_read_paper: PR.t("读取论文原文"),
      library_import_paper: PR.t("导入论文"),
      research_save_note: PR.t("保存调研笔记"),
      browser_state: PR.t("读取当前网页"),
      browser_screenshot: PR.t("截取网页画面"),
      browser_navigate: PR.t("打开网页"),
      browser_click: PR.t("点击网页元素"),
      browser_type: PR.t("输入网页内容"),
      browser_scroll: PR.t("滚动网页"),
      browser_back: PR.t("网页后退"),
    };
    return map[name] || name;
  }

  function renderMd(text) {
    if (PR?.mdBlocks) return PR.mdBlocks(text || "", { cite: false, xref: false });
    if (PR?.md) return PR.md(text || "", { cite: false, xref: false });
    return esc(text || "").replace(/\n/g, "<br>");
  }

  function renderToolSteps(steps, live) {
    if (!steps || !steps.length) return "";
    const rows = steps.map(step => {
      const icon = step.status === "running" ? "…" : step.status === "error" ? "!" : "✓";
      return `<div class="ar-tool-step"><span>${icon}</span><strong>${esc(toolLabel(step.name))}</strong>` +
        (step.detail ? `<span class="ar-tool-detail" title="${esc(step.detail)}">${esc(step.detail)}</span>` : "") + `</div>`;
    }).join("");
    return '<details class="ar-tools"' + (live ? " open" : "") + '><summary>' + esc(PR.t("Agent 步骤（{n}）", { n: steps.length })) + '</summary><div class="ar-tool-list">' + rows + '</div></details>';
  }

  function currentThread() {
    return st.threads.find(x => x.id === st.threadId) || null;
  }

  function renderProjects() {
    const box = $("#arProjectList");
    if (!st.projects.length) {
      box.innerHTML = '<div class="ar-item"><span class="sub">' + esc(PR.t("暂无项目，点击 + 新建")) + '</span></div>';
    } else {
      const cfgLabel = esc(PR.t("项目配置"));
      box.innerHTML = st.projects.map(p => {
        const tip = [p.name, p.repo_path, p.ssh_host ? "SSH: " + p.ssh_host : ""].filter(Boolean).join(" · ");
        return '<div class="ar-item' + (p.id === st.projectId ? " on" : "") + '" data-proj="' + esc(p.id) + '">' +
          '<span class="t" title="' + esc(tip) + '">' + esc(p.name) + '</span>' +
          '<span class="tail"><span class="sub">' + (p.run_count || 0) + '</span>' +
          '<button type="button" class="gear" data-edit-proj="' + esc(p.id) + '" title="' + cfgLabel + '" aria-label="' + cfgLabel + '">' + GEAR_SVG + '</button>' +
          '</span></div>';
      }).join("");
    }
    const metaEl = $("#arProjectMeta");
    if (metaEl) {
      if (st.project) {
        const parts = [st.project.name];
        if (st.project.repo_path) parts.push(st.project.repo_path);
        if (st.project.ssh_host) parts.push("SSH: " + st.project.ssh_host);
        metaEl.textContent = parts.join(" · ");
      } else {
        metaEl.textContent = "";
      }
    }
  }

  function renderThreads() {
    const box = $("#arThreadList");
    if (!st.threads.length) {
      box.innerHTML = '<div class="ar-item"><span class="sub">' + esc(PR.t("开始一段新的 AutoResearch 调研")) + '</span></div>';
      return;
    }
    box.innerHTML = st.threads.map(th =>
      '<div class="ar-item' + (th.id === st.threadId ? " on" : "") + '" data-thread="' + esc(th.id) + '">' +
      '<span class="t" title="' + esc(th.title) + '">' + esc(th.title) + '</span>' +
      '<button type="button" class="del" data-del-thread="' + esc(th.id) + '" title="' + esc(PR.t("删除")) + '">×</button></div>'
    ).join("");
  }

  function renderTree() {
    const box = $("#arTree");
    const nodes = st.tree?.nodes || [];
    if (!nodes.length) {
      box.innerHTML = '<div class="ar-item"><span class="sub">' + esc(PR.t("暂无实验节点")) + '</span></div>';
      return;
    }
    const byId = new Map(nodes.map(n => [n.id, n]));
    const html = [];
    const visited = new Set();
    function walk(id, depth) {
      if (visited.has(id) || !byId.has(id)) return;
      visited.add(id);
      const n = byId.get(id);
      const status = n.running ? "running" : (n.status || "created");
      const metrics = Object.entries(n.metrics || {}).slice(0, 3).map(([k, v]) => `${k}=${v}`).join(" ");
      html.push(
        `<div class="ar-node${n.id === st.selectedRunId ? " on" : ""}" data-run="${esc(n.id)}" style="margin-left:${Math.min(depth * 14, 56)}px">` +
        `<div class="ar-node-top"><span class="ar-dot ${esc(status)}"></span><span class="ar-node-name">${esc(n.name)}</span></div>` +
        `<div class="ar-node-meta"><span>${esc(n.head_commit || n.id)}</span>${metrics ? `<span>${esc(metrics)}</span>` : ""}</div></div>`
      );
      for (const child of n.children || []) walk(child, depth + 1);
    }
    for (const rootId of st.tree.roots || []) walk(rootId, 0);
    for (const n of nodes) walk(n.id, 0);
    box.innerHTML = html.join("");
  }

  function renderPlaybooks() {
    const sel = $("#arPlaybook");
    if (!sel) return;
    sel.innerHTML = '<option value="">' + esc(PR.t("通用模式")) + '</option>' +
      st.playbooks.map(pb => '<option value="' + esc(pb.id) + '">' + esc(PR.t(pb.title)) + '</option>').join("");
    sel.value = st.playbook || "";
    sel.classList.toggle("on", !!st.playbook);
  }

  function renderMessages() {
    const box = $("#arMessages");
    const th = currentThread();
    const msgs = th ? (th.messages || []) : [];
    if (!msgs.length) {
      box.innerHTML = '<div class="ar-welcome"><h2>' + esc(st.project ? st.project.name : "AutoResearch") + '</h2>' +
        '<p>' + esc(PR.t("可同时调用 arXiv / Semantic Scholar / OpenAlex、本地文献库、内置浏览器，并在隔离 Git Worktree 中读写代码、本地或 SSH 运行实验并记录指标。")) + '</p></div>';
      return;
    }
    box.innerHTML = msgs.map(m => {
      if (m.role === "user") {
        return '<div class="ar-msg user"><div class="ar-bubble">' + esc(m.content) + '</div></div>';
      }
      const live = st.streaming && st.streaming.msg === m;
      const provInfo = { provider: m.provider, model_id: m.model_id, model: m.model, thread_model: th?.model };
      const avIcon = PR.providerIcon ? PR.providerIcon(provInfo, st.models) : "";
      const avTitle = PR.providerLabel ? PR.providerLabel(provInfo, st.models) : "";
      return '<div class="ar-msg ai' + (m.error ? " err" : "") + '">' +
        '<div class="ar-who">' + (avIcon ? '<span class="ar-av" title="' + esc(avTitle) + '">' + avIcon + '</span>' : "") +
        '<span>' + esc(m.model || "AutoResearch") + '</span>' + (live ? "<span>…</span>" : "") + '</div>' +
        '<div class="ar-tools-slot">' + renderToolSteps(m.tool_steps, live) + '</div>' +
        '<div class="ar-body">' + (m.error ? esc(m.error) : (m.content ? renderMd(m.content) : esc(PR.t("思考与调研中…")))) + '</div></div>';
    }).join("");
    box.scrollTop = box.scrollHeight;
  }

  function renderLiveMessage() {
    if (!st.streaming) return;
    const lastAi = $("#arMessages .ar-msg.ai:last-child");
    if (!lastAi) return;
    const slot = $(".ar-tools-slot", lastAi);
    if (slot) slot.innerHTML = renderToolSteps(st.streaming.msg.tool_steps, true);
    const body = $(".ar-body", lastAi);
    if (body) body.innerHTML = st.streaming.msg.content ? renderMd(st.streaming.msg.content) : esc(PR.t("思考与调研中…"));
    const box = $("#arMessages");
    if (box.scrollHeight - box.scrollTop - box.clientHeight < 180) box.scrollTop = box.scrollHeight;
  }

  function renderInspector() {
    const empty = $("#arInspectorEmpty");
    const body = $("#arInspectorBody");
    const detail = st.selectedRunDetail;
    if (!detail?.run) {
      empty.hidden = false;
      body.hidden = true;
      return;
    }
    empty.hidden = true;
    body.hidden = false;
    const run = detail.run;
    const treeNode = (st.tree.nodes || []).find(n => n.id === run.id) || run;
    $("#arRunName").textContent = run.name || run.id;
    const status = run.running ? "running" : (run.status || "created");
    $("#arRunStatus").textContent = status;
    $("#arRunSub").textContent = [run.branch, run.head_commit, run.worktree_path].filter(Boolean).join(" · ");
    $("#arRunStopBtn").hidden = !run.running;
    $("#arRunStartBtn").hidden = !!run.running;
    if (run.command && !$("#arRunCmdInput").value) $("#arRunCmdInput").value = run.command;

    for (const btn of document.querySelectorAll(".ar-tab")) {
      btn.classList.toggle("on", btn.dataset.arTab === st.activeTab);
    }
    $("#arPaneOverview").hidden = st.activeTab !== "overview";
    $("#arPaneLogs").hidden = st.activeTab !== "logs";
    $("#arPaneDiff").hidden = st.activeTab !== "diff";
    $("#arPaneArtifacts").hidden = st.activeTab !== "artifacts";

    const deltas = treeNode.metric_deltas || {};
    const metricRows = Object.entries(run.metrics || {}).map(([k, v]) => {
      const d = deltas[k];
      const dHtml = typeof d === "number" ? `<span class="${d >= 0 ? "ar-delta-pos" : "ar-delta-neg"}">${d >= 0 ? "+" : ""}${d}</span>` : "-";
      return `<tr><td>${esc(k)}</td><td><strong>${esc(v)}</strong></td><td>${dHtml}</td></tr>`;
    }).join("");
    $("#arPaneOverview").innerHTML =
      (run.hypothesis ? '<p><strong>' + esc(PR.t("假设")) + '：</strong>' + esc(run.hypothesis) + '</p>' : "") +  // i18n-ok punctuation
      (run.summary ? '<p><strong>' + esc(PR.t("结论")) + '：</strong>' + esc(run.summary) + '</p>' : "") +  // i18n-ok punctuation
      (metricRows ? '<table class="ar-metrics-table"><thead><tr><th>Metric</th><th>Value</th><th>Δ</th></tr></thead><tbody>' + metricRows + '</tbody></table>'
        : '<p class="ar-status-pill">' + esc(PR.t("暂无记录指标。脚本输出 NOETIS_METRICS: {...} 或由 Agent 自动记录。")) + '</p>');

    $("#arPaneLogs").textContent = detail.log || PR.t("暂无运行日志。");
    const diff = detail.diff || {};
    $("#arPaneDiff").textContent = diff.is_git
      ? ((diff.status ? diff.status + "\n\n" : "") + (diff.diff || PR.t("相对基线无代码改动。")))
      : PR.t("当前实验未绑定 Git 仓库。");

    const arts = run.artifacts || [];
    $("#arPaneArtifacts").innerHTML = arts.length
      ? arts.map(a => '<div class="ar-artifact-card"><a href="' + esc(a.url) + '" target="_blank" rel="noopener">' + esc(a.name) + '</a>' +
          (a.kind === "image" ? '<img src="' + esc(a.url) + '" alt="' + esc(a.name) + '">' : "") + '</div>').join("")
      : '<p class="ar-status-pill">' + esc(PR.t("暂无产物图表。可将图像保存到 $NOETIS_ARTIFACTS_DIR。")) + '</p>';
  }

  async function loadRunDetail(rid) {
    if (!st.projectId || !rid) {
      st.selectedRunDetail = null;
      renderInspector();
      return;
    }
    try {
      st.selectedRunDetail = await api(`/api/research/projects/${st.projectId}/runs/${rid}?tail=300`);
      renderInspector();
      clearTimeout(st.pollTimer);
      if (st.selectedRunDetail?.run?.running) {
        st.pollTimer = setTimeout(() => void refreshProject(true), 2000);
      }
    } catch (err) {
      toast(err.message);
    }
  }

  async function refreshProject(keepRun = false) {
    if (!st.projectId) {
      st.project = null;
      st.tree = { roots: [], nodes: [] };
      st.threads = [];
      st.selectedRunId = "";
      st.selectedRunDetail = null;
      renderProjects(); renderThreads(); renderTree(); renderMessages(); renderInspector();
      return;
    }
    const data = await api(`/api/research/projects/${st.projectId}`);
    st.project = data.project;
    st.tree = data.tree || { roots: [], nodes: [] };
    st.threads = data.threads || [];
    if (!st.threads.some(x => x.id === st.threadId)) st.threadId = st.threads[0]?.id || "";
    if (!keepRun || !st.tree.nodes.some(n => n.id === st.selectedRunId)) {
      st.selectedRunId = st.tree.nodes[st.tree.nodes.length - 1]?.id || "";
    }
    renderProjects(); renderThreads(); renderTree(); renderMessages();
    await loadRunDetail(st.selectedRunId);
  }

  let userPickedModel = false;
  let modelsRefreshPromise = null;
  let lastModelsSig = "";

  function renderModels(models, defaultId) {
    st.models = Array.isArray(models) ? models : [];
    st.defaultModel = defaultId || st.models[0]?.id || "";
    const sel = $("#arModel");
    if (!sel) return;
    const prev = sel.value || "";
    const hasPrev = prev && st.models.some(m => m.id === prev);
    const hasDef = st.defaultModel && st.models.some(m => m.id === st.defaultModel);
    const nextVal = (userPickedModel && hasPrev)
      ? prev
      : (hasDef ? st.defaultModel : (hasPrev ? prev : (st.models[0]?.id || "")));
    const sig = st.models.map(m => `${m.id}\0${m.label || m.name || m.model || m.id}`).join("\n") + "\n=" + nextVal;
    if (sig === lastModelsSig && sel.value === nextVal) return;
    lastModelsSig = sig;
    sel.innerHTML = st.models.map(m => {
      const label = m.label || m.name || m.model || m.id;
      return `<option value="${esc(m.id)}"${m.id === nextVal ? " selected" : ""}>${esc(label)}</option>`;
    }).join("");
    if (nextVal) sel.value = nextVal;
  }

  function refreshModels() {
    if (modelsRefreshPromise) return modelsRefreshPromise;
    modelsRefreshPromise = api("/api/chat/models")
      .then((listing) => {
        if (listing && Array.isArray(listing.models)) {
          renderModels(listing.models, listing.default || "");
        }
      })
      .catch(() => {})
      .finally(() => { modelsRefreshPromise = null; });
    return modelsRefreshPromise;
  }
  PR.refreshModels = refreshModels;

  async function bootstrap() {
    const data = await api("/api/research/projects");
    st.token = data.token || "";
    st.projects = data.projects || [];
    st.playbooks = data.playbooks || [];
    st.browserAvailable = !!data.browser_available;

    renderModels(data.models || [], data.default_model || "");
    $("#arBrowserPill").textContent = st.browserAvailable ? PR.t("内置浏览器已连接") : "";
    renderPlaybooks();

    if (!st.projects.length) {
      const created = await api("/api/research/projects", {
        method: "POST",
        body: { name: PR.t("默认研究项目"), description: PR.t("文献调研、论文复现与消融实验工作区") },
      });
      st.projects = [created.project];
    }
    st.projectId = st.projects[0]?.id || "";
    await refreshProject();
  }

  async function sendMessage() {
    const input = $("#arInput");
    const text = (input.value || "").trim();
    if (!text || st.streaming || !st.projectId) return;
    let th = currentThread();
    if (!th) {
      th = { id: "", title: text.slice(0, 32), messages: [] };
      st.threads.unshift(th);
    }
    const modelId = $("#arModel").value;
    const selModel = st.models.find(x => x.id === modelId) || null;
    const userMsg = { role: "user", content: text, playbook: st.playbook };
    const aiMsg = {
      role: "assistant",
      content: "",
      model_id: modelId,
      model: $("#arModel").selectedOptions[0]?.textContent || "AI",
      provider: selModel ? (selModel.engine && selModel.engine !== "openai" ? selModel.engine : (selModel.preset || "")) : "",
      tool_steps: [],
    };
    th.messages.push(userMsg, aiMsg);
    input.value = "";
    const ctrl = new AbortController();
    st.streaming = { ctrl, msg: aiMsg };
    $("#arSendBtn").hidden = true;
    $("#arStopBtn").hidden = false;
    renderMessages();

    try {
      const res = await fetch(`/api/research/projects/${st.projectId}/chat`, {
        method: "POST",
        signal: ctrl.signal,
        headers: { "Content-Type": "application/json", "X-Token": st.token },
        body: JSON.stringify({
          thread: th.id || null,
          text,
          model: $("#arModel").value,
          playbook: st.playbook,
        }),
      });
      if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || `HTTP ${res.status}`);
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf("\n")) >= 0) {
          const line = buf.slice(0, idx); buf = buf.slice(idx + 1);
          if (!line.trim()) continue;
          const ev = JSON.parse(line);
          if (ev.thread && !th.id) { th.id = ev.thread; st.threadId = ev.thread; }
          if (ev.model) aiMsg.model = ev.model;
          if (ev.provider) aiMsg.provider = ev.provider;
          if (ev.tool) {
            const last = aiMsg.tool_steps[aiMsg.tool_steps.length - 1];
            if (last && last.name === ev.tool.name && last.status === "running" && ev.tool.status !== "running") {
              last.status = ev.tool.status;
              if (ev.tool.detail) last.detail = ev.tool.detail;
            } else {
              aiMsg.tool_steps.push({ name: ev.tool.name, status: ev.tool.status || "running", detail: ev.tool.detail || "" });
            }
            renderLiveMessage();
          }
          if (ev.t) { aiMsg.content += ev.t; renderLiveMessage(); }
          if (ev.tree) { st.tree = ev.tree; renderTree(); }
          if (ev.error) aiMsg.error = ev.error;
        }
      }
    } catch (err) {
      if (err.name === "AbortError") aiMsg.content += "\n\n" + PR.t("（已停止）");
      else aiMsg.error = err.message;
    } finally {
      st.streaming = null;
      $("#arSendBtn").hidden = false;
      $("#arStopBtn").hidden = true;
      st.playbook = "";
      renderPlaybooks();
      renderMessages();
      if (st.selectedRunId) void loadRunDetail(st.selectedRunId);
      const list = await api("/api/research/projects").catch(() => null);
      if (list?.projects) { st.projects = list.projects; renderProjects(); }
    }
  }

  function openProjectDialog(editing, targetProj = null) {
    const p = editing ? (targetProj || st.project) : null;
    st.editingProjectId = editing && p ? p.id : "";
    const dlg = $("#arProjectDialog");
    $("#arProjectDialogTitle").textContent = editing ? PR.t("项目配置") : PR.t("新建研究项目");
    $("#arProjName").value = p?.name || "";
    $("#arProjDesc").value = p?.description || "";
    $("#arProjRepo").value = p?.repo_path || "";
    $("#arProjSsh").value = p?.ssh_host || "";
    $("#arProjSshDir").value = p?.ssh_remote_dir || "";
    $("#arDeleteProjectBtn").hidden = !st.editingProjectId;
    dlg.showModal();
  }

  document.addEventListener("click", async (e) => {
    const editProjBtn = e.target.closest("[data-edit-proj]");
    if (editProjBtn) {
      e.stopPropagation();
      const pid = editProjBtn.dataset.editProj;
      const target = st.projects.find(p => p.id === pid) || (st.project?.id === pid ? st.project : null);
      if (target) openProjectDialog(true, target);
      return;
    }
    const projBtn = e.target.closest("[data-proj]");
    if (projBtn) {
      st.projectId = projBtn.dataset.proj;
      st.threadId = "";
      await refreshProject();
      return;
    }
    const delTh = e.target.closest("[data-del-thread]");
    if (delTh) {
      e.stopPropagation();
      const tid = delTh.dataset.delThread;
      await api(`/api/research/projects/${st.projectId}/threads/${tid}/delete`, { method: "POST", body: {} });
      if (st.threadId === tid) st.threadId = "";
      await refreshProject(true);
      return;
    }
    const thRow = e.target.closest("[data-thread]");
    if (thRow) {
      st.threadId = thRow.dataset.thread;
      renderThreads(); renderMessages();
      return;
    }
    const runNode = e.target.closest("[data-run]");
    if (runNode) {
      st.selectedRunId = runNode.dataset.run;
      renderTree();
      await loadRunDetail(st.selectedRunId);
      return;
    }
    const tabBtn = e.target.closest("[data-ar-tab]");
    if (tabBtn) {
      st.activeTab = tabBtn.dataset.arTab;
      renderInspector();
      return;
    }
    const closeBtn = e.target.closest("[data-close]");
    if (closeBtn) {
      closeBtn.closest("dialog")?.close();
    }
  });

  $("#arModel")?.addEventListener("change", () => {
    userPickedModel = true;
  });
  $("#arModel")?.addEventListener("mousedown", () => {
    void refreshModels();
  });
  window.addEventListener("storage", (e) => {
    if (e.key === "noetis-chat-models-changed") void refreshModels();
  });
  window.addEventListener("focus", () => {
    void refreshModels();
  });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) void refreshModels();
  });
  PR.on?.("settings-saved", () => {
    void refreshModels();
  });

  $("#arPlaybook")?.addEventListener("change", (e) => {
    st.playbook = e.target.value || "";
    e.target.classList.toggle("on", !!st.playbook);
    $("#arInput")?.focus();
  });

  $("#arNewProjectBtn").onclick = () => openProjectDialog(false);
  $("#arNewThreadBtn").onclick = () => {
    if (st.streaming) return;
    st.threadId = "";
    renderThreads(); renderMessages();
    $("#arInput").focus();
  };
  $("#arSendBtn").onclick = () => void sendMessage();
  $("#arStopBtn").onclick = () => st.streaming?.ctrl?.abort();
  $("#arInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      void sendMessage();
    }
  });

  $("#arProjectForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      name: $("#arProjName").value.trim(),
      description: $("#arProjDesc").value.trim(),
      repo_path: $("#arProjRepo").value.trim(),
      ssh_host: $("#arProjSsh").value.trim(),
      ssh_remote_dir: $("#arProjSshDir").value.trim(),
    };
    try {
      if (st.editingProjectId) {
        await api(`/api/research/projects/${st.editingProjectId}/update`, { method: "POST", body: payload });
      } else {
        const res = await api("/api/research/projects", { method: "POST", body: payload });
        st.projectId = res.project.id;
        st.threadId = "";
      }
      $("#arProjectDialog").close();
      const list = await api("/api/research/projects");
      st.projects = list.projects || [];
      await refreshProject();
    } catch (err) {
      toast(err.message);
    }
  });

  $("#arDeleteProjectBtn").onclick = async () => {
    const targetId = st.editingProjectId || st.projectId;
    if (!targetId) return;
    await api(`/api/research/projects/${targetId}/delete`, { method: "POST", body: {} });
    $("#arProjectDialog").close();
    const list = await api("/api/research/projects");
    st.projects = list.projects || [];
    if (st.projectId === targetId) {
      st.projectId = st.projects[0]?.id || "";
      st.threadId = "";
    }
    st.editingProjectId = "";
    await refreshProject();
  };

  $("#arNewRunBtn").onclick = () => {
    if (!st.projectId) return;
    const sel = $("#arNewRunParent");
    const nodes = st.tree?.nodes || [];
    sel.innerHTML = '<option value="">' + esc(PR.t("主分支 HEAD")) + '</option>' +
      nodes.map(n => '<option value="' + esc(n.id) + '"' + (n.id === st.selectedRunId ? " selected" : "") + '>' + esc(n.name) + ' (' + esc(n.id) + ')</option>').join("");
    $("#arNewRunName").value = "";
    $("#arNewRunHyp").value = "";
    $("#arRunDialog").showModal();
  };

  $("#arRunForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await api(`/api/research/projects/${st.projectId}/runs`, {
        method: "POST",
        body: {
          name: $("#arNewRunName").value.trim(),
          hypothesis: $("#arNewRunHyp").value.trim(),
          parent_run_id: $("#arNewRunParent").value,
        },
      });
      $("#arRunDialog").close();
      st.tree = res.tree;
      st.selectedRunId = res.run.id;
      renderTree();
      await loadRunDetail(st.selectedRunId);
    } catch (err) {
      toast(err.message);
    }
  });

  $("#arRunCmdForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!st.projectId || !st.selectedRunId) return;
    const cmd = $("#arRunCmdInput").value.trim();
    if (!cmd) return;
    try {
      const res = await api(`/api/research/projects/${st.projectId}/runs/${st.selectedRunId}/start`, {
        method: "POST",
        body: { command: cmd, target: $("#arRunTarget").value },
      });
      st.tree = res.tree;
      st.activeTab = "logs";
      renderTree();
      await loadRunDetail(st.selectedRunId);
    } catch (err) {
      toast(err.message);
    }
  });

  $("#arRunStopBtn").onclick = async () => {
    if (!st.projectId || !st.selectedRunId) return;
    await api(`/api/research/projects/${st.projectId}/runs/${st.selectedRunId}/stop`, { method: "POST", body: {} });
    await refreshProject(true);
  };

  function setupSplitters() {
    const shell = $("#arShell");
    const leftPane = $("#arLeft");
    if (!shell || !leftPane) return;

    const LAYOUT_KEY = "noetis-research-layout";
    const DEFAULTS = { leftW: 232, rightW: 300, projH: 152, threadH: 168 };
    const layout = { ...DEFAULTS };
    try {
      const saved = JSON.parse(localStorage.getItem(LAYOUT_KEY) || "{}");
      for (const k of Object.keys(DEFAULTS)) {
        if (typeof saved[k] === "number" && Number.isFinite(saved[k])) layout[k] = saved[k];
      }
    } catch {}

    const clamp = (v, lo, hi) => Math.max(lo, Math.min(Math.max(lo, hi), Math.round(v)));
    const saveLayout = () => {
      try { localStorage.setItem(LAYOUT_KEY, JSON.stringify(layout)); } catch {}
    };

    function applyLayout() {
      const shellW = shell.clientWidth || window.innerWidth || 1200;
      const rightVisible = getComputedStyle($("#arInspector")).display !== "none";
      const minCenter = 320;
      const rightW = rightVisible ? clamp(layout.rightW, 180, Math.min(620, shellW - 160 - minCenter)) : 0;
      const leftW = clamp(layout.leftW, 160, Math.min(480, shellW - rightW - minCenter));
      shell.style.setProperty("--ar-left-w", leftW + "px");
      if (rightVisible) shell.style.setProperty("--ar-right-w", rightW + "px");

      const leftH = leftPane.clientHeight || window.innerHeight || 720;
      const minSec = 72;
      const projH = clamp(layout.projH, minSec, Math.max(minSec, leftH - minSec * 2));
      const threadH = clamp(layout.threadH, minSec, Math.max(minSec, leftH - projH - minSec));
      leftPane.style.setProperty("--ar-proj-h", projH + "px");
      leftPane.style.setProperty("--ar-thread-h", threadH + "px");
    }

    function bindGrip(el, axis, getStart, onMove, onReset) {
      if (!el) return;
      el.addEventListener("pointerdown", (e) => {
        if (e.button !== 0) return;
        e.preventDefault();
        const origin = axis === "x" ? e.clientX : e.clientY;
        const startVal = getStart();
        const bodyCls = axis === "x" ? "ar-resizing-x" : "ar-resizing-y";
        el.classList.add("dragging");
        document.body.classList.add(bodyCls);
        if (el.setPointerCapture) {
          try { el.setPointerCapture(e.pointerId); } catch {}
        }
        const move = (ev) => {
          const cur = axis === "x" ? ev.clientX : ev.clientY;
          onMove(startVal, cur - origin);
          applyLayout();
        };
        const up = () => {
          el.classList.remove("dragging");
          document.body.classList.remove(bodyCls);
          window.removeEventListener("pointermove", move);
          window.removeEventListener("pointerup", up);
          window.removeEventListener("pointercancel", up);
          saveLayout();
        };
        window.addEventListener("pointermove", move);
        window.addEventListener("pointerup", up);
        window.addEventListener("pointercancel", up);
      });
      el.addEventListener("dblclick", () => {
        onReset();
        applyLayout();
        saveLayout();
      });
    }

    bindGrip(
      $("#arGripLeft"), "x",
      () => $("#arLeft").getBoundingClientRect().width,
      (start, delta) => {
        const shellW = shell.clientWidth || window.innerWidth || 1200;
        const rightW = getComputedStyle($("#arInspector")).display !== "none" ? $("#arInspector").getBoundingClientRect().width : 0;
        layout.leftW = clamp(start + delta, 160, Math.min(480, shellW - rightW - 320));
      },
      () => { layout.leftW = DEFAULTS.leftW; }
    );

    bindGrip(
      $("#arGripRight"), "x",
      () => $("#arInspector").getBoundingClientRect().width,
      (start, delta) => {
        const shellW = shell.clientWidth || window.innerWidth || 1200;
        const leftW = $("#arLeft").getBoundingClientRect().width;
        layout.rightW = clamp(start - delta, 180, Math.min(620, shellW - leftW - 320));
      },
      () => { layout.rightW = DEFAULTS.rightW; }
    );

    bindGrip(
      $("#arGripProj"), "y",
      () => $("#arSecProj").getBoundingClientRect().height,
      (start, delta) => {
        const leftH = leftPane.clientHeight || window.innerHeight || 720;
        layout.projH = clamp(start + delta, 72, leftH - 144);
      },
      () => { layout.projH = DEFAULTS.projH; }
    );

    bindGrip(
      $("#arGripThreads"), "y",
      () => $("#arSecThreads").getBoundingClientRect().height,
      (start, delta) => {
        const leftH = leftPane.clientHeight || window.innerHeight || 720;
        const projH = $("#arSecProj").getBoundingClientRect().height;
        layout.threadH = clamp(start + delta, 72, leftH - projH - 72);
      },
      () => { layout.threadH = DEFAULTS.threadH; }
    );

    window.addEventListener("resize", applyLayout);
    applyLayout();
  }

  setupSplitters();
  void bootstrap().catch(err => toast(err.message));
})(window.PR);
