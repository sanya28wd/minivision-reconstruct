import {PendingWrite} from "/static/js/pending-write.js";

const section = document.querySelector("[data-case-replay]");
const base = section.dataset.base;
const form = document.getElementById("case-replay-write");
const selection = document.getElementById("case-replay-selection");
const status = document.getElementById("case-replay-status");
const retry = document.getElementById("case-replay-retry");
const downloads = document.getElementById("case-replay-downloads");
const host = document.getElementById("case-native-replay");
const shadow = host.attachShadow({mode:"open"});
const root = document.createElement("div");
root.className = "replay-root";
const stylesheet = document.createElement("link");
stylesheet.rel = "stylesheet";
stylesheet.href = `${base}/assets/workspace.css`;
const stylesReady = new Promise((resolve, reject) => {
  stylesheet.onload = resolve;
  stylesheet.onerror = () => reject(new Error("The reconstruction stylesheet could not be loaded. Reload to reconnect."));
});
shadow.append(stylesheet, root);
const pending = new PendingWrite();
let dispose = null;
let mount = null;
let data = null;
let busy = false;
let scene = section.dataset.scene;
let marker = section.dataset.marker;

function showError(error) { status.textContent = error.message; status.classList.add("replay-error"); }
function setRevision(name, value) {
  const select = selection.elements.namedItem(name);
  if (![...select.options].some(option => option.value === value)) select.add(new Option(value, value));
  select.value = value;
}
async function loadVersions() {
  const response = await fetch(base, {credentials:"same-origin", headers:{Accept:"application/json"}});
  if (!response.ok) throw new Error(`Replay revisions unavailable (HTTP ${response.status}). Reload to reconnect.`);
  const metadata = await response.json();
  for (const filename of metadata.snapshots) downloadLink(`Saved PNG · ${filename.split("-")[1]}`, `snapshot/${encodeURIComponent(filename)}`);
  for (const filename of metadata.exports) {
    downloadLink(`Comparison MP4 · ${filename.slice(-8)}`, `export/${encodeURIComponent(filename)}/comparison.mp4`);
    downloadLink(`Bird’s-eye MP4 · ${filename.slice(-8)}`, `export/${encodeURIComponent(filename)}/birds_eye.mp4`);
    downloadLink(`Export manifest · ${filename.slice(-8)}`, `export/${encodeURIComponent(filename)}/manifest.json`);
  }
  for (const [name, values] of [["scene_revision", metadata.scenes], ["marker_revision", metadata.markers]]) {
    const select = selection.elements.namedItem(name);
    const current = select.value;
    select.replaceChildren(...values.map(value => new Option(value, value)));
    setRevision(name, current);
  }
}
function open(seek, preserve) {
  if (dispose) dispose();
  if (!preserve) delete root.dataset.workspace;
  const params = new URLSearchParams({scene_revision:scene, marker_revision:marker});
  data = {bundle_url:`${base}/bundle?${params}`, video_url:`${base}/video`, frame_url:`${base}/frame/`,
    reviewer:form.elements.namedItem("reviewer").value, seek};
  dispose = mount({parentElement:shadow, data, setStateValue() {},
    setTriggerValue(action, value) { void save(action, value); }});
}
function downloadLink(label, resource) {
  const link = document.createElement("a");
  link.href = `${base}/${resource}`;
  link.textContent = label;
  link.className = "product-button secondary";
  link.setAttribute("download", "");
  downloads.append(link);
}
function updateCase(result) {
  document.querySelectorAll('input[name="revision"]').forEach(input => { input.value = String(result.case_revision); });
  const workspace = document.querySelector("[data-case-workspace]");
  workspace.dataset.revision = String(result.case_revision);
  workspace.dataset.stage = result.case_stage;
  const badge = document.querySelector(".case-heading > .status-tag");
  badge.textContent = result.case_stage === "package_pending" ? "Update evidence bundle" : "Ready for report";
  badge.className = `status-tag status-tag--${result.case_stage}`;
}
async function save(action, value) {
  if (busy) { status.textContent = "Wait for the current action to finish."; return; }
  if (pending.pending) { status.textContent = "Use Retry pending action before starting another write."; return; }
  if (section.dataset.editable !== "yes") { status.textContent = "Rebuild current evidence before saving replay edits or exports."; return; }
  if (root.dataset.sourceFrame === undefined) { status.textContent = "Wait for the replay to load a verified source frame before saving."; return; }
  if (!form.reportValidity()) return;
  const fields = new FormData(form);
  fields.set("scene_revision", scene);
  fields.set("marker_revision", marker);
  fields.set("action", action);
  fields.set("action_id", value.action_id || crypto.randomUUID());
  fields.set("source_frame", String(value.source_frame ?? root.dataset.sourceFrame));
  if (value.document) fields.set("document", JSON.stringify(value.document));
  await attempt(() => pending.start(base, fields));
}
async function attempt(send) {
  busy = true;
  host.inert = true;
  selection.inert = true;
  form.inert = true;
  status.classList.remove("replay-error");
  status.textContent = "Saving the selected source revisions… Video exports may take a few minutes.";
  try {
    const result = await send();
    if (!result.response.ok) throw new Error(result.message || result.data?.error || result.data?.detail || `Replay action failed (HTTP ${result.response.status}).`);
    const saved = result.data;
    updateCase(saved);
    if (saved.category === "scene") { scene = saved.revision; setRevision("scene_revision", scene); open(null, true); }
    if (saved.category === "marker") { marker = saved.revision; setRevision("marker_revision", marker); open(null, true); }
    if (saved.snapshot) downloadLink(`Download frame ${root.dataset.sourceFrame} PNG`, `snapshot/${encodeURIComponent(saved.snapshot)}`);
    if (saved.export) {
      downloadLink("Download camera + reconstruction MP4", `export/${encodeURIComponent(saved.export)}/comparison.mp4`);
      downloadLink("Download bird’s-eye MP4", `export/${encodeURIComponent(saved.export)}/birds_eye.mp4`);
      downloadLink("Download export manifest", `export/${encodeURIComponent(saved.export)}/manifest.json`);
    }
    status.textContent = saved.bundle ? "Report evidence updated and verified. Continue to the evidence report to review and approve this version."
      : saved.category ? `Saved ${saved.category} ${saved.revision}. Update report evidence to include it in the evidence package.`
      : "Export complete. Download the saved files below.";
  } catch (error) { showError(error); }
  finally {
    busy = false;
    host.inert = pending.pending;
    selection.inert = pending.pending;
    form.inert = pending.pending;
    retry.hidden = !pending.pending;
  }
}
form.addEventListener("submit", event => { event.preventDefault(); void save(event.submitter.value, {}); });
form.elements.namedItem("reviewer").addEventListener("input", event => { if (data) data.reviewer = event.target.value; });
retry.addEventListener("click", () => { if (!busy) void attempt(() => pending.retry()); });
document.getElementById("case-replay-load").addEventListener("click", () => {
  if (!mount || busy || pending.pending) return;
  scene = selection.elements.namedItem("scene_revision").value;
  marker = selection.elements.namedItem("marker_revision").value;
  open({source_frame:Number(section.dataset.frame),track_id:section.dataset.track ? Number(section.dataset.track) : null,action_id:crypto.randomUUID()}, false);
  status.textContent = "Inspecting the selected saved revisions. Update report evidence to select them for the report.";
});
document.querySelectorAll(".case-replay-seek").forEach(button => button.addEventListener("click", () => {
  if (mount && !busy && !pending.pending) open({source_frame:Number(button.dataset.frame),track_id:null,action_id:crypto.randomUUID()}, true);
}));
window.addEventListener("beforeunload", event => { if (busy || pending.pending) { event.preventDefault(); event.returnValue = ""; } });
try {
  [mount] = await Promise.all([import(`${base}/assets/workspace.js`).then(module => module.default), stylesReady, loadVersions()]);
  open({source_frame:Number(section.dataset.frame),track_id:section.dataset.track ? Number(section.dataset.track) : null,action_id:crypto.randomUUID()}, false);
  status.textContent = "Select road users in either view. Enter your reviewer name and note before saving edits or exports.";
} catch (error) { showError(error); }
