const $ = (id) => document.getElementById(id);
const api = async (url, options = {}) => {
  const response = await fetch(url, options);
  const text = await response.text();
  let data;
  try { data = JSON.parse(text); } catch { data = { detail: text }; }
  if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`);
  return data;
};
const post = (url, body) => api(url, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});
const show = (id, message, bad = false) => {
  const el = $(id);
  if (!el) return;
  el.textContent = message;
  el.classList.toggle("bad", bad);
};
let bundle = null;

const renderFacts = (draft) => {
  const counts = draft.counts || (draft.hard_facts && draft.hard_facts.counts);
  if ($("kpi-items")) $("kpi-items").textContent = `${counts.items_total} / ${counts.items_abnormal}`;
  if ($("kpi-readable")) $("kpi-readable").textContent = `${counts.items_readable} / ${counts.items_unreadable}`;
  if ($("kpi-patterns")) $("kpi-patterns").textContent = String(counts.patterns_hit);
  const table = $("facts");
  if (table) {
    const rows = [
      ["项目总数", counts.items_total],
      ["异常项", counts.items_abnormal],
      ["无法判读", counts.items_unreadable],
      ["异常类别", counts.categories_abnormal],
      ["命中组合", counts.patterns_hit],
      ["上下文提示", counts.context_flags],
    ];
    const body = table.querySelector("tbody");
    body.innerHTML = "";
    rows.forEach(([label, value]) => {
      const row = document.createElement("tr");
      row.innerHTML = `<td data-label="指标">${label}</td><td data-label="数值">${value}</td>`;
      body.appendChild(row);
    });
  }
  if ($("facts-json")) {
    $("facts-json").textContent = JSON.stringify(draft.hard_facts, null, 2);
  }
};

const renderCandidates = (draft) => {
  const table = $("candidates");
  if (!table) return;
  const body = table.querySelector("tbody");
  body.innerHTML = "";
  draft.candidates.forEach((item) => {
    const row = document.createElement("tr");
    row.innerHTML = `<td data-label="候选"><code>${item.candidate_id}</code> ${item.label}</td>` +
      `<td data-label="分档">${item.band}</td>` +
      `<td data-label="重点">${item.critical ? "关键" : "常规"}</td>`;
    body.appendChild(row);
  });
};

const renderPlan = (data) => {
  const box = $("plan-box");
  if (!box) return;
  box.innerHTML = "";
  const head = document.createElement("p");
  head.className = "muted";
  head.textContent = `工具 v${data.plan.summary.tool_version} · ${data.plan.summary.step_count} 步 · 成功调用 ${data.plan.summary.tool_calls} 次`;
  box.appendChild(head);
  data.plan.trace.forEach((step) => {
    const line = document.createElement("p");
    line.className = "refs";
    line.textContent = `第 ${step.step} 步 ${step.action}${step.tool ? " · " + step.tool : ""} · ${step.ok ? "成功" : "失败"} · ${step.reason || ""}`;
    box.appendChild(line);
  });
  if ($("memo-box")) {
    $("memo-box").innerHTML = `<p>${data.review.summary}</p>` +
      `<p class="muted">异常 ${data.review.plain_language.length} 项 · 组合 ${data.review.combination_notes.length} 组 · 问题 ${data.review.questions.length} 条</p>`;
  }
};

const loadSample = async () => {
  const sample = await api("/api/sample");
  $("case-json").value = JSON.stringify(sample, null, 2);
  return sample;
};

const runAgent = async () => {
  const button = $("run-agent");
  button.disabled = true;
  show("status", "规则层重算判读与组合，运行时模型开始逐轮查证据…");
  try {
    if (!$("case-json").value.trim()) await loadSample();
    bundle = await post("/api/agent", JSON.parse($("case-json").value));
    if ($("bundle-panel")) $("bundle-panel").hidden = false;
    if ($("bundle-json")) $("bundle-json").textContent = JSON.stringify(bundle, null, 2);
    renderPlan(bundle);
    show("status", `完成：${bundle.plan.summary.step_count} 步、${bundle.plan.summary.tool_calls} 次工具调用，已通过分档、覆盖、数字与措辞门禁。`);
  } catch (error) {
    show("status", `运行失败：${error.message}`, true);
  } finally {
    button.disabled = false;
  }
};

const confirmBundle = async () => {
  if (!bundle) return;
  show("status", "确认中：重算硬事实、规划轨迹与三段 SHA…");
  try {
    const record = await post("/api/confirm", { bundle, question_edits: {} });
    $("download-json").href = `/api/reviews/${record.review_id}/export.json`;
    $("download-md").href = `/api/reviews/${record.review_id}/export.md`;
    $("download-json").hidden = false;
    $("download-md").hidden = false;
    show("status", `已保存，正式问题单 ${record.review_id}。`);
  } catch (error) {
    show("status", `确认失败：${error.message}`, true);
  }
};

const refresh = async () => {
  if (!$("case-json") || $("case-json").value.trim()) return;
  try {
    const sample = await api("/api/sample");
    $("case-json").value = JSON.stringify(sample, null, 2);
    const draft = await post("/api/intake", sample);
    renderFacts(draft);
    renderCandidates(draft);
    show("status", "已载入样例，可直接运行模型。");
  } catch (error) {
    show("status", `载入样例失败：${error.message}`, true);
  }
};

document.addEventListener("DOMContentLoaded", () => {
  if ($("load-sample")) $("load-sample").addEventListener("click", async () => {
    try {
      const sample = await loadSample();
      const draft = await post("/api/intake", sample);
      renderFacts(draft); renderCandidates(draft);
      show("status", "样例已载入。");
    } catch (error) { show("status", `载入失败：${error.message}`, true); }
  });
  if ($("run-agent")) $("run-agent").addEventListener("click", runAgent);
  if ($("confirm")) $("confirm").addEventListener("click", confirmBundle);
  if ($("case-json")) refresh();
  const model = $("kpi-model");
  if (model) {
    api("/api/model-status").then((data) => {
      model.textContent = data.configured ? data.model : "未配置";
    }).catch(() => { model.textContent = "未配置"; });
  }
});
