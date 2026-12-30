const byId = (id) => document.getElementById(id);
const renderedLogs = new Map();
let activeJobId = null;

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.detail || `Erreur HTTP ${response.status}`);
  }
  return data;
}

function addLog(target, message, className = "") {
  const line = document.createElement("div");
  line.textContent = `[${new Date().toISOString()}] ${message}`;
  if (className) line.className = className;
  target.appendChild(line);
  target.scrollTop = target.scrollHeight;
}

function setStatus(element, text, className = "muted") {
  element.textContent = text;
  element.className = className;
}

async function loadKeys() {
  try {
    const data = await api("/api/keys");
    byId("key-summary").textContent = `${data.count} clé(s) enregistrée(s)`;
    byId("key-list").textContent = data.keys.length
      ? data.keys.map((item) => `${item.line}. ${item.masked}`).join("\n")
      : "Aucune clé enregistrée.";
  } catch (error) {
    setStatus(byId("key-summary"), error.message, "error");
  }
}

async function saveKeys() {
  const button = byId("save-keys");
  button.disabled = true;
  try {
    const data = await api("/api/keys", {
      method: "POST",
      body: JSON.stringify({ text: byId("keys-input").value }),
    });
    byId("key-summary").textContent = `${data.total_stored} clé(s) enregistrée(s) / ${data.provided} ligne(s) fournie(s), ${data.accepted} acceptée(s)`;
    if (data.warning) addLog(byId("execution-log"), `Hub : ${data.warning}`, "error");
    for (const rejected of data.rejected || []) {
      addLog(byId("execution-log"), `Ligne ${rejected.line} refusée (${rejected.masked}) : ${rejected.reason}`, "error");
    }
    byId("keys-input").value = "";
    await loadKeys();
    await refreshStatus();
  } catch (error) {
    setStatus(byId("key-summary"), error.message, "error");
  } finally {
    button.disabled = false;
  }
}

async function refreshStatus() {
  try {
    const data = await api("/api/status");
    const hub = data.hub || {};
    const harness = data.harness || {};
    setStatus(byId("hub-status"), hub.online ? "En ligne" : "Hors ligne", hub.online ? "online" : "offline");
    setStatus(byId("active-keys"), `${data.keys.active} / ${data.keys.stored}`);
    const harnessText = harness.serve_online ? "En ligne" : harness.cli_ready ? "Installé, serveur arrêté" : "Non prêt";
    setStatus(byId("harness-status"), harnessText, harness.serve_online ? "online" : "offline");
    const ports = data.ports || {};
    byId("ports-status").textContent = `hub ${ports.hub} · web ${ports.web} · AGH ${ports.harness}`;
  } catch (error) {
    setStatus(byId("hub-status"), error.message, "error");
  }
}

function renderJob(job) {
  const statusLabels = {
    queued: "En file d’attente",
    running: "En cours",
    completed: "Terminé",
    failed: "Échec",
  };
  setStatus(
    byId("workflow-status"),
    `${statusLabels[job.status] || job.status} — ${job.stages.map((stage) => `${stage.name}: ${stage.status}`).join(" · ")}`,
    job.status === "failed" ? "error" : job.status === "completed" ? "success" : "muted",
  );
  const previous = renderedLogs.get(job.id) || 0;
  const entries = job.logs || [];
  for (const entry of entries.slice(previous)) {
    addLog(byId("workflow-log"), `${entry.stage}/${entry.member}: ${entry.message}`);
    addLog(byId("execution-log"), `${job.id.slice(0, 8)} ${entry.stage}/${entry.member}: ${entry.message}`);
  }
  renderedLogs.set(job.id, entries.length);
}

async function pollJob(jobId) {
  try {
    const job = await api(`/api/workflow/${jobId}`);
    renderJob(job);
    if (job.status === "queued" || job.status === "running") {
      window.setTimeout(() => pollJob(jobId), 2000);
    }
  } catch (error) {
    setStatus(byId("workflow-status"), error.message, "error");
  }
}

async function runWorkflow() {
  const button = byId("run-workflow");
  button.disabled = true;
  try {
    const task = byId("task-input").value.trim();
    if (!task) throw new Error("Décris la tâche avant de lancer le workflow.");
    const data = await api("/api/workflow", {
      method: "POST",
      body: JSON.stringify({ task, agents: Number(byId("agent-count").value) }),
    });
    activeJobId = data.id;
    renderedLogs.set(activeJobId, 0);
    byId("workflow-log").textContent = "";
    setStatus(byId("workflow-status"), `Workflow ${activeJobId.slice(0, 8)} créé.`, "muted");
    addLog(byId("execution-log"), `Workflow ${activeJobId} créé avec ${byId("agent-count").value} codeur(s).`);
    await pollJob(activeJobId);
  } catch (error) {
    setStatus(byId("workflow-status"), error.message, "error");
  } finally {
    button.disabled = false;
  }
}

byId("save-keys").addEventListener("click", saveKeys);
byId("run-workflow").addEventListener("click", runWorkflow);
byId("refresh-status").addEventListener("click", refreshStatus);
window.setInterval(refreshStatus, 5000);
loadKeys();
refreshStatus();
