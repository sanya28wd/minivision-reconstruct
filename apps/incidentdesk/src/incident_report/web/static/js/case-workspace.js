"use strict";

const workspace = document.querySelector("[data-case-workspace]");
let dirty = false;
document.querySelectorAll("form[method=post]:not([data-replay-form])").forEach(form => {
  form.addEventListener("input", () => { dirty = true; });
  form.addEventListener("submit", () => {
    form.querySelectorAll("button[type=submit], button:not([type])").forEach(button => {
      button.disabled = true;
      button.textContent = "Saving…";
    });
  });
});
async function pollCase() {
  if (workspace?.dataset.poll !== "yes") return;
  try {
    const response = await fetch(workspace.dataset.statusUrl, {credentials:"same-origin", headers:{Accept:"application/json"}});
    if (!response.ok) throw new Error(`Case status unavailable (${response.status}). Refresh to reconnect.`);
    const status = await response.json();
    for (const job of status.jobs) {
      const element = document.querySelector(`[data-job-id="${job.job_id}"]`);
      if (element) { element.querySelector(".job-status").textContent = job.status; element.querySelector(".job-phase").textContent = job.phase; }
    }
    const changed = String(status.revision) !== workspace.dataset.revision || status.stage !== workspace.dataset.stage || status.analysis !== workspace.dataset.analysis;
    if (changed && !dirty) { location.reload(); return; }
  } catch (error) {
    let notice = document.getElementById("case-connection-status");
    if (!notice) {
      notice = document.createElement("p"); notice.id = "case-connection-status"; notice.setAttribute("role", "status");
      workspace.prepend(notice);
    }
    notice.textContent = error.message;
  }
  window.setTimeout(pollCase, 2500);
}
if (workspace?.dataset.poll === "yes") window.setTimeout(pollCase, 2000);

const calibrationImage = document.getElementById("calibration-source");
calibrationImage?.addEventListener("click", event => {
  const rect = calibrationImage.getBoundingClientRect();
  const x = ((event.clientX - rect.left) * calibrationImage.naturalWidth / rect.width).toFixed(1);
  const y = ((event.clientY - rect.top) * calibrationImage.naturalHeight / rect.height).toFixed(1);
  const target = document.getElementById(document.getElementById("point-target").value);
  if (target === null) return; // "Quick setup corners" is handled by quick-calibration.js
  const coordinates = target.id === "feature-points" ? `${x},${y}` : `${x},${y},,`;
  target.value = `${target.value.trim()}${target.value.trim() ? "\n" : ""}${coordinates}`;
  target.dispatchEvent(new Event("input", {bubbles:true}));
  target.focus();
  document.getElementById("point-status").textContent = `Added source pixel (${x}, ${y}). Enter the corresponding road-plane coordinates.`;
});

const featureList = document.getElementById("road-feature-list");
const featureInput = document.getElementById("road-features-input");
let roadFeatures = featureList ? JSON.parse(featureList.dataset.features) : [];
function renderRoadFeatures() {
  featureList.replaceChildren();
  roadFeatures.forEach(feature => {
    const row = document.createElement("div"); row.className = "road-feature-row";
    const name = document.createElement("span"); name.textContent = `${feature.name} · ${feature.kind.replaceAll("_", " ")}`;
    const remove = document.createElement("button"); remove.type = "button"; remove.className = "text-button";
    remove.textContent = "Remove"; remove.setAttribute("aria-label", `Remove ${feature.name}`);
    remove.addEventListener("click", () => {
      roadFeatures = roadFeatures.filter(item => item.feature_id !== feature.feature_id);
      dirty = true; renderRoadFeatures();
    });
    row.append(name,remove); featureList.append(row);
  });
  featureInput.value = JSON.stringify(roadFeatures);
}
if (featureList) renderRoadFeatures();
document.getElementById("add-road-feature")?.addEventListener("click", () => {
  const name = document.getElementById("feature-name").value.trim();
  const kind = document.getElementById("feature-kind").value;
  const points = document.getElementById("feature-points").value.trim();
  const rows = points.split("\n").filter(Boolean);
  const expected = kind === "stop_line" ? 2 : 3;
  const valid = rows.length >= expected && rows.every(row => {
    const values = row.split(",").map(part => part.trim());
    return values.length === 2 && values.every(value => value !== "" && Number.isFinite(Number(value)));
  });
  if (!name || !valid) {
    document.getElementById("road-feature-status").textContent = `Enter a feature name and at least ${expected} valid image vertices.`;
    return;
  }
  roadFeatures = [...roadFeatures, {feature_id:`feature-${crypto.randomUUID()}`,name,kind,points}];
  dirty = true; renderRoadFeatures();
  document.getElementById("feature-name").value = "";
  document.getElementById("feature-points").value = "";
  document.getElementById("road-feature-status").textContent = "Feature added. Validate and save the calibration to record it.";
});
const mode = document.querySelector("select[name=mode]");
const units = document.querySelector("select[name=world_unit]");
mode?.addEventListener("change", () => {
  if (mode.value === "non_metric") units.value = "relative_units";
  else if (units.value === "relative_units") units.value = "m";
});

