import { indexBundle as Ne, DEFAULT_VIEW as se, initialDrawOptions as qe, DEFAULT_OPTIONS as Fe, indexCrashIdentity as De, smoothedIndex as Pe, displayIndex as ie, incidentNeighbours as Le, incidentCrop as Oe, renderCamera as Ie, renderMap as Ae, worldToScreen as oe, markedTrackIds as Ce, trackColor as Ve, eventName as Ee, fittedBounds as le, screenToWorld as $e, untiltVector as Be, incidentBounds as Ue } from "./renderer.js";
const je = `
<div class="workspace">
 <header class="replay-heading"><div><p class="eyebrow">MINIVISION / EVIDENCE REPLAY</p><h2>Incident reconstruction</h2></div><span class="badge">Evidence-linked replay</span></header>
 <div class="panes"><section class="panel"><div class="panel-header"><span>CAMERA EVIDENCE</span><span class="camera-frame"></span></div><canvas class="camera" aria-label="Camera evidence with selectable road users"></canvas></section><section class="panel map"><div class="panel-header"><span>BIRD’S-EYE RECONSTRUCTION</span><span class="map-description">Illustrated plan · drag to explore</span></div><canvas class="road" aria-label="Bird's-eye scene with selectable road users"></canvas></section></div>
 <div class="marker-rail" aria-label="Reviewer markers on source timeline"></div><div class="controls"><button class="play primary">▶ Play</button><button class="previous" aria-label="Previous source frame">←</button><button class="next" aria-label="Next source frame">→</button><button class="snapshot" title="Export saved scene at the current source frame">PNG</button><select class="rate" aria-label="Playback rate"><option value="0.25">0.25×</option><option value="0.5">0.5×</option><option value="1" selected>1×</option><option value="2">2×</option></select><div class="timeline"><input class="scrub" type="range" min="0" step="1" value="0" aria-label="Replay timeline"><span class="timestamp"></span></div></div>
 <div class="incident-bar" hidden><label class="view-toggle"><input class="incident-toggle" type="checkbox" checked>Incident focus</label><select class="incident-select" aria-label="Incident proposal"></select><button class="incident-jump">Go to proposed contact</button><span class="incident-note muted"></span></div>
 <div class="tools"><label><input class="focus-marked" type="checkbox">Focus marked road users</label><button class="focus">Focus current activity</button><button class="fit">Fit road</button><button class="reset">Reset view</button><button class="zoom-out" aria-label="Zoom out">−</button><button class="zoom-in" aria-label="Zoom in">+</button><label class="view-toggle"><input class="smoothed-toggle" type="checkbox">Smooth animation</label><label><input class="paths-toggle" type="checkbox" checked>Paths</label><label><input class="labels-toggle" type="checkbox" checked>Labels</label><label><input class="features-toggle" type="checkbox">Calibration overlays</label><label><input class="markers-toggle" type="checkbox" checked>Markers</label><select class="trail" aria-label="Trajectory history"><option value="1" selected>1 second</option><option value="3">3 seconds</option><option value="all">Complete past path</option></select><select class="track-select" aria-label="Selected road user"><option value="">All road users</option></select></div>
 <div class="legend"><span><i></i>Observed / recovered</span><span><i class="dashed"></i>Interpolated</span><span>R · Reviewer observation</span><span>Gaps · Unavailable</span><span>Vehicle sizes are illustrative · orientation follows motion, not body pose</span><span>Hollow: interpolated · amber ring: tracking needs review</span></div>
 <div class="layout-notice" hidden><strong>Road layout needed</strong><span>Annotate the road surface in this camera’s coordinates to create an illustrated scene.</span><button class="edit-layout">Draw road layout</button></div><details class="quality-details"><summary>Reconstruction quality and limitations</summary><div class="quality-notice" role="status"></div></details><div class="inspector"></div><div class="markers"></div>
 <details class="scene-editor"><summary>Edit visual road scene</summary><div class="editor"><div class="editor-section"><p>Draw only details supported by the footage. Trees use two clicks: centre, then canopy edge. Calibrated references stay locked; visual edits never move vehicle tracks. Save a revision to retain changes.</p><label>Draw on<select class="drawing-target"><option value="camera">Camera evidence</option><option value="plan">Illustrated plan</option></select></label><div class="editor-row"><button data-draw="surface">Add road surface</button><button data-draw="marking">Dashed marking</button><button data-draw="solid_marking">Solid marking</button><button data-draw="crossing">Crossing</button><button data-draw="arrow">Direction arrow</button><button data-draw="island">Median / island</button><button data-draw="sidewalk">Sidewalk</button><button data-draw="tree">Tree</button><button data-draw="building">Building</button><button data-draw="label">Add label</button><button class="finish-shape">Finish shape</button><button class="cancel-shape">Cancel</button></div><label>Label text<input class="shape-label" placeholder="Road name or visual label" maxlength="120"></label><select class="shape-select" aria-label="Editable shape"></select><div class="editor-row"><button class="delete-shape">Delete shape</button><button class="add-vertex">Insert vertex</button><button class="delete-vertex">Delete selected vertex</button></div></div><div class="editor-section"><label>Display rotation (degrees)<input class="rotation" type="number" min="-360" max="360" step="1" value="0"></label><div class="editor-row"><button class="undo">Undo</button><button class="redo">Redo</button></div><button class="save-scene primary">Save scene revision</button><p>Scene edits are stored separately from the Week 5 calibration.</p></div></div></details>
 <details><summary>Reviewer event markers</summary><div class="editor"><div class="editor-section"><p>Pause at the exact source frame before adding a marker. These are reviewer annotations.</p><label>Marker label<input class="marker-label" placeholder="Important moment" maxlength="120"></label><label>Reviewer note<textarea class="marker-note" rows="2" maxlength="2000"></textarea></label><label>Linked road users<input class="marker-tracks" placeholder="Track IDs, comma separated"></label></div><div class="editor-section"><button class="locate-marker">Choose optional map location</button><button class="add-marker">Add marker at current frame</button><select class="marker-select" aria-label="Reviewer marker"></select><div class="editor-row"><button class="jump-marker">Jump to marker</button><button class="delete-marker">Delete marker</button></div><button class="save-markers primary">Save marker revision</button></div></div></details>
 <div class="status" role="status">Loading verified replay…</div><video muted playsinline preload="auto" crossorigin="anonymous"></video>
</div>`;
function r(c, n) {
  const v = c.querySelector(n);
  if (v === null) throw new Error(`Workspace element '${n}' is missing.`);
  return v;
}
function ce(c) {
  const n = c.getContext("2d");
  if (n === null) throw new Error("Canvas 2D is unavailable.");
  return n;
}
async function X(c) {
  let n = new Error(`Request not started: ${c}`);
  for (let v = 1; v <= 3; v += 1)
    try {
      const k = await fetch(c);
      if (!k.ok) throw new Error(`HTTP ${k.status}, URL=${c}, response=${await k.text()}`);
      return k;
    } catch (k) {
      n = k instanceof Error ? k : new Error(String(k)), v < 3 && (console.warn("Replay request retry", { url: c, attempt: v, error: n.message }), await new Promise((l) => {
        window.setTimeout(l, v * 200);
      }));
    }
  throw n;
}
function de(c, n) {
  const v = n.getBoundingClientRect();
  return [c.clientX - v.left, c.clientY - v.top];
}
function Se(c, n, v) {
  const k = c.map((l) => [l.trackId, Math.hypot(l.point[0] - n[0], l.point[1] - n[1])]).sort((l, g) => l[1] - g[1]);
  return k.length > 0 && k[0][1] <= v ? k[0][0] : null;
}
function Te(c, n) {
  const k = [...c.filter((l) => l.bounds !== void 0 && n[0] >= l.bounds[0] && n[0] <= l.bounds[2] && n[1] >= l.bounds[1] && n[1] <= l.bounds[3])].sort((l, g) => (l.bounds[2] - l.bounds[0]) * (l.bounds[3] - l.bounds[1]) - (g.bounds[2] - g.bounds[0]) * (g.bounds[3] - g.bounds[1]));
  return k.length === 0 ? null : k[0].trackId;
}
function ue(c, n) {
  if (n.length !== 3) throw new Error("The calibration projection must have three rows.");
  const v = n[2][0] * c[0] + n[2][1] * c[1] + n[2][2];
  if (!Number.isFinite(v) || Math.abs(v) < 1e-9) throw new Error("This point is too close to the projection horizon. Choose a point inside the calibrated road area.");
  return [(n[0][0] * c[0] + n[0][1] * c[1] + n[0][2]) / v, (n[1][0] * c[0] + n[1][1] * c[1] + n[1][2]) / v];
}
function ze(c, n) {
  return { ...c, scene: n, undo: [...c.undo, c.scene], redo: [] };
}
function He(c) {
  const n = r(c.parentElement, ".replay-root");
  let v = n.dataset.presentationVersion !== "illustrated-plan-1" || n.dataset.workspace === void 0 ? null : JSON.parse(n.dataset.workspace);
  n.dataset.presentationVersion = "illustrated-plan-1", n.dataset.reviewer = c.data.reviewer, n.innerHTML = je;
  const k = r(n, ".status"), l = r(n, "video"), g = r(n, ".camera"), M = r(n, ".road"), E = ce(g), _ = ce(M), A = r(n, ".scrub");
  let P = !1, F = null, I = null, Q = 0, S = [], V = 0, Y = null, e = null, i = null, w = null, $ = null, H = [], y = null;
  const pe = [];
  function d(t, a, s) {
    t.addEventListener(a, s), pe.push(() => t.removeEventListener(a, s));
  }
  function x(t) {
    l.pause(), k.className = "status error", k.textContent = t instanceof Error ? t.message : String(t);
  }
  function T(t) {
    t.catch(x);
  }
  function R(t) {
    k.className = "status", k.textContent = t;
  }
  function me() {
    const t = Math.min(window.devicePixelRatio, 3);
    for (const a of [g, M]) {
      const s = a.getBoundingClientRect();
      a.width = Math.round(s.width * t), a.height = Math.round(s.height * t), ce(a).setTransform(t, 0, 0, t, 0, 0);
    }
    m();
  }
  function fe() {
    const t = (e == null ? void 0 : e.scene.bounds) ?? [0, 0, 1, 1];
    return Math.max(t[2] - t[0], t[3] - t[1]);
  }
  function Z() {
    return e != null && e.options.incident && S.length > 0 ? S[Math.min(V, S.length - 1)] : null;
  }
  function Me() {
    var s;
    const t = Z();
    if (t === null || i === null || w === null) return null;
    const a = ((s = i.presentation) == null ? void 0 : s.vehicle_width) != null ? 14 * i.presentation.vehicle_width : fe() / 3;
    return { zoom: 1, pan: [0, 0], bounds: Ue(i, w, t, a) };
  }
  function m() {
    var ge, we;
    if (e === null || i === null || w === null) return;
    const t = { ...i, scene: e.scene, markers: e.markers }, a = Z();
    let s = null, o = null;
    const p = e.options.smoothed ? Pe(w) : w;
    let u = ie(p, e.options.focusTrackIds);
    if (e.drawing === null && a !== null && a.track_ids.length > 0) {
      const f = ((ge = i.presentation) == null ? void 0 : ge.vehicle_width) != null ? 5 * i.presentation.vehicle_width : fe() / 15;
      s = { event: a, faded: Le(p, a, e.frame, f) }, u = ie(p, [...a.track_ids, ...s.faded]);
      const b = g.getBoundingClientRect();
      o = Oe(t, w, a, b.width / Math.max(1, b.height));
    }
    if (I !== null ? H = Ie(E, I, t, u, e.frame, e.selected, o, s, Y) : l.readyState >= 2 && (H = Ie(E, l, t, u, e.frame, e.selected, o, s, Y)), $ = Ae(_, t, u, e.frame, e.scene, e.view, e.options, e.selected, null, s), r(n, ".layout-notice").hidden = e.scene.shapes.some((f) => f.kind === "surface"), e.draft.length > 0 && i.presentation != null) {
      const f = g.getBoundingClientRect(), b = Math.min(f.width / i.manifest.source_width, f.height / i.manifest.source_height), q = (f.width - i.manifest.source_width * b) / 2, z = (f.height - i.manifest.source_height * b) / 2;
      E.strokeStyle = "#F4CF63", E.fillStyle = "#F4CF63", E.lineWidth = 2, E.beginPath();
      for (const [re, J] of e.draft.entries()) {
        const ye = ue(J, i.presentation.scene_to_image), _e = q + ye[0] * b, xe = z + ye[1] * b;
        re === 0 ? E.moveTo(_e, xe) : E.lineTo(_e, xe);
      }
      E.stroke();
      for (const re of e.draft) {
        const J = ue(re, i.presentation.scene_to_image);
        E.beginPath(), E.arc(q + J[0] * b, z + J[1] * b, 4, 0, Math.PI * 2), E.fill();
      }
    }
    e.draft.length > 0 && (_.strokeStyle = "#B66542", _.setLineDash([4, 4]), _.beginPath(), e.draft.forEach((f, b) => {
      const q = oe(f, $);
      b === 0 ? _.moveTo(...q) : _.lineTo(...q);
    }), _.stroke(), _.setLineDash([]));
    const C = e.scene.shapes.find((f) => f.shape_id === e.shapeId);
    if (C !== void 0) for (let f = 0; f < C.points.length; f += 1) {
      const b = oe(C.points[f], $);
      _.fillStyle = f === e.vertex ? "#B66542" : "#FFF", _.strokeStyle = "#B66542", _.beginPath(), _.arc(...b, 5, 0, Math.PI * 2), _.fill(), _.stroke();
    }
    r(n, ".eyebrow").textContent = "MINIVISION / EVIDENCE REPLAY";
    const O = i.source_frames[e.frame];
    n.dataset.sourceFrame = String(e.frame), n.dataset.selectedTrack = e.selected === null ? "" : String(e.selected), r(n, ".camera-frame").textContent = `Frame ${e.frame}`, r(n, ".timestamp").textContent = `${O.source_time.toFixed(3)} s · ${e.frame}`, r(n, ".play").textContent = l.paused ? "▶ Play" : "Ⅱ Pause", r(n, ".previous").disabled = e.frame === 0, r(n, ".next").disabled = e.frame >= i.source_frames.length - 1, r(n, ".track-select").value = e.selected === null ? "" : String(e.selected);
    const U = r(n, ".focus-marked");
    U.checked = e.options.focusTrackIds.length > 0, U.disabled = !Ce(t).length;
    const h = r(n, ".inspector");
    h.replaceChildren();
    const j = document.createElement("strong");
    j.textContent = e.selected === null ? e.options.focusTrackIds.length ? `${u.trackIds.length} marked road users · ${w.trackIds.length} total track identities` : `${w.trackIds.length} track identities` : `Road user #${e.selected}`, j.style.color = e.selected === null ? "#203941" : Ve(e.selected), h.append(j);
    const ae = document.createElement("span"), D = (we = w.byFrame.get(e.frame)) == null ? void 0 : we.find((f) => f.track_id === e.selected), G = w.qualityFlags.get(`${e.frame}:${e.selected}`);
    if (ae.className = "muted", ae.textContent = e.selected === null ? "Select a road user in either view to inspect its evidence." : D === void 0 || D.position === null ? "Unavailable in this source frame · no position inferred" : `${D.class_name} · ${D.state} · ${D.provenance} · detection confidence ${D.detection_confidence === null ? "unavailable" : D.detection_confidence.toFixed(2)}`, h.append(ae), G != null && G.length) {
      const f = document.createElement("span");
      f.className = "quality-warning", f.textContent = G.map((b) => b.replaceAll("_", " ")).join(" · "), h.append(f);
    }
    for (const f of e.markers.markers.filter((b) => b.source_frame === e.frame)) {
      const b = document.createElement("details");
      b.className = "marker-evidence", b.open = !0;
      const q = document.createElement("summary");
      q.textContent = `${f.label} · ${f.reviewer}`;
      const z = document.createElement("p");
      z.textContent = f.note, b.append(q, z), h.append(b);
    }
  }
  async function N(t) {
    if (i === null || e === null) return;
    l.pause(), F !== null && (l.cancelVideoFrameCallback(F), F = null);
    const a = ++Q, s = await X(`${c.data.frame_url}${t}`), o = await createImageBitmap(await s.blob());
    if (P || a !== Q) {
      o.close();
      return;
    }
    I == null || I.close(), I = o, e = { ...e, frame: t }, A.value = String(t), m();
  }
  function he(t) {
    var s;
    if (e === null || w === null || t === null) return "Select a road user · drag empty map space to pan";
    const a = (s = w.byFrame.get(e.frame)) == null ? void 0 : s.find((o) => o.track_id === t);
    return a === void 0 ? `Road user #${t} unavailable` : `#${t} · ${a.class_name} · frame ${a.source_frame} · ${a.source_time.toFixed(3)} s · ${a.state} · ${a.provenance} · detection confidence ${a.detection_confidence ?? "unavailable"}`;
  }
  function K(t) {
    if (e === null) return;
    const a = t !== null && e.options.focusTrackIds.length && !e.options.focusTrackIds.includes(t) ? { ...e.options, focusTrackIds: [] } : e.options;
    e = { ...e, selected: t, options: a }, m();
  }
  function ve(t, a) {
    if (P || i === null || e === null) return;
    const s = i.replay_frames[Math.min(i.replay_frames.length - 1, Math.floor(a.mediaTime * i.manifest.replay_fps + 1e-3))];
    e = { ...e, frame: s.source_frame }, A.value = String(e.frame), m(), l.paused || (F = l.requestVideoFrameCallback(ve));
  }
  async function Re() {
    if (e === null || i === null) return;
    if (!l.paused) {
      l.pause(), T(N(e.frame));
      return;
    }
    const t = i.source_frames[e.frame].source_time - i.source_frames[0].source_time;
    Math.abs(l.currentTime - t) > 1e-3 && await new Promise((a, s) => {
      const o = () => {
        l.removeEventListener("error", p), a();
      }, p = () => {
        l.removeEventListener("seeked", o), s(new Error(`Video seek failed at source frame ${e == null ? void 0 : e.frame}.`));
      };
      l.addEventListener("seeked", o, { once: !0 }), l.addEventListener("error", p, { once: !0 }), l.currentTime = Math.min(t, Math.max(0, l.duration - 1 / 30));
    }), I == null || I.close(), I = null, await l.play(), F = l.requestVideoFrameCallback(ve), m();
  }
  function L(t) {
    e !== null && (e = ze(e, t), B(), m());
  }
  function B() {
    if (e === null) return;
    const t = r(n, ".shape-select");
    t.replaceChildren(new Option("Select visual shape", ""));
    for (const a of e.scene.shapes) t.add(new Option(`${a.kind} · ${a.label || a.shape_id}`, a.shape_id));
    t.value = e.shapeId ?? "", r(n, ".rotation").value = String(e.scene.rotation_degrees);
  }
  function ee() {
    if (e === null) return;
    const t = r(n, ".marker-select"), a = r(n, ".markers"), s = r(n, ".marker-rail");
    s.replaceChildren(), t.replaceChildren(new Option("Select reviewer marker", "")), a.replaceChildren();
    for (const o of e.markers.markers) {
      t.add(new Option(`${o.source_time.toFixed(2)} s · ${o.label}`, o.marker_id));
      const p = document.createElement("button");
      p.className = "marker-chip", p.textContent = `◇ ${o.source_time.toFixed(2)} s · ${o.label}`, p.title = `${o.reviewer}: ${o.note}`, p.onclick = () => {
        T(N(o.source_frame));
      }, a.append(p);
      const u = document.createElement("button");
      u.className = "timeline-pin", u.textContent = "◆", u.title = `${o.source_time.toFixed(3)} s · ${o.label} · reviewer: ${o.reviewer}`, u.style.left = `${100 * o.source_frame / Math.max(1, ((i == null ? void 0 : i.source_frames.length) ?? 1) - 1)}%`, u.onclick = () => {
        T(N(o.source_frame));
      }, s.append(u);
    }
  }
  d(r(n, ".edit-layout"), "click", () => {
    r(n, ".scene-editor").open = !0, r(n, ".scene-editor").scrollIntoView({ block: "nearest", behavior: "smooth" });
  }), d(r(n, ".play"), "click", () => T(Re())), d(r(n, ".snapshot"), "click", () => {
    e !== null && c.setTriggerValue("snapshot_request", { source_frame: e.frame, action_id: crypto.randomUUID() });
  }), d(r(n, ".previous"), "click", () => {
    e !== null && T(N(Math.max(0, e.frame - 1)));
  }), d(r(n, ".next"), "click", () => {
    e !== null && i !== null && T(N(Math.min(i.source_frames.length - 1, e.frame + 1)));
  }), d(A, "input", () => T(N(Number(A.value)))), d(r(n, ".rate"), "change", () => {
    l.playbackRate = Number(r(n, ".rate").value);
  }), d(r(n, ".track-select"), "change", () => {
    const t = r(n, ".track-select").value;
    K(t === "" ? null : Number(t));
  }), d(r(n, ".focus-marked"), "change", () => {
    if (e === null || i === null) return;
    const t = r(n, ".focus-marked").checked ? Ce({ ...i, markers: e.markers }) : [];
    e = { ...e, selected: null, options: { ...e.options, focusTrackIds: t } }, m();
  });
  for (const t of ["paths", "labels", "features", "markers", "smoothed"]) d(r(n, `.${t}-toggle`), "change", () => {
    e !== null && (e = { ...e, options: { ...e.options, [t]: r(n, `.${t}-toggle`).checked } }, m());
  });
  d(r(n, ".trail"), "change", () => {
    if (e !== null) {
      const t = r(n, ".trail").value;
      e = { ...e, options: { ...e.options, trailSeconds: t === "all" ? null : Number(t) } }, m();
    }
  });
  function te() {
    const t = r(n, ".incident-bar");
    if (t.hidden = S.length === 0, e === null || S.length === 0) return;
    const a = r(n, ".incident-select");
    a.replaceChildren(...S.map((o, p) => new Option(`${Ee(o)} · tracks ${o.track_ids.map((u) => `#${u}`).join(" & ")} · frame ${o.peak_frame}`, String(p)))), a.value = String(V), a.hidden = S.length < 2, r(n, ".incident-toggle").checked = e.options.incident;
    const s = S[V];
    r(n, ".incident-note").textContent = `${Ee(s)} between ${s.track_ids.map((o) => `#${o}`).join(" and ")} · ${s.confidence} confidence · ${s.status === "PROPOSED_BY_SYSTEM" ? "system proposal, not reviewed" : s.status.replaceAll("_", " ").toLowerCase()}`;
  }
  function W(t) {
    if (e === null) return;
    const a = Me(), s = Z();
    e = { ...e, selected: null, options: { ...e.options, focusTrackIds: [], photo: !1 }, view: a ?? e.view }, te(), t && s !== null ? T(N(s.peak_frame)) : m();
  }
  d(r(n, ".incident-toggle"), "change", () => {
    if (e === null) return;
    const t = r(n, ".incident-toggle").checked;
    e = { ...e, options: { ...e.options, incident: t, photo: !1 }, view: t ? e.view : se }, t ? W(!1) : (te(), m());
  }), d(r(n, ".incident-select"), "change", () => {
    V = Number(r(n, ".incident-select").value), W(!0);
  }), d(r(n, ".incident-jump"), "click", () => {
    e !== null && !e.options.incident && (e = { ...e, options: { ...e.options, incident: !0 } }), W(!0);
  }), d(r(n, ".reset"), "click", () => {
    e !== null && (e = { ...e, view: se }, m());
  });
  function be() {
    if (e === null || w === null) return;
    const t = (ie(w, e.options.focusTrackIds).byFrame.get(e.frame) ?? []).filter((s) => s.position !== null && (e.selected === null || s.track_id === e.selected)).map((s) => s.position);
    if (t.length === 0) {
      R("No located observations are available in this source frame.");
      return;
    }
    const a = e.scene.mode === "metric" ? 20 : Math.max(e.scene.bounds[2] - e.scene.bounds[0], e.scene.bounds[3] - e.scene.bounds[1]) / 4;
    e = { ...e, view: { zoom: 1, pan: [0, 0], bounds: le(t, a) } }, m();
  }
  d(r(n, ".focus"), "click", be), d(r(n, ".fit"), "click", () => {
    if (e === null) return;
    const t = [...e.scene.references.flatMap((a) => a.points), ...e.scene.shapes.flatMap((a) => a.points)];
    e = { ...e, view: { zoom: 1, pan: [0, 0], bounds: t.length ? le(t, 1) : e.scene.bounds } }, m();
  });
  function ke(t) {
    e !== null && (e = { ...e, view: { ...e.view, zoom: Math.max(0.4, Math.min(5, e.view.zoom * t)) } }, m());
  }
  d(r(n, ".zoom-in"), "click", () => ke(1.2)), d(r(n, ".zoom-out"), "click", () => ke(1 / 1.2)), d(g, "click", (t) => {
    if (e !== null && e.drawing !== null) {
      if (r(n, ".drawing-target").value !== "camera") return;
      if ((i == null ? void 0 : i.presentation) == null) {
        x(new Error("Source-bound calibration is unavailable. Reload the replay before drawing on the camera."));
        return;
      }
      const o = g.getBoundingClientRect(), p = Math.min(o.width / i.manifest.source_width, o.height / i.manifest.source_height), u = (t.clientX - o.left - (o.width - i.manifest.source_width * p) / 2) / p, C = (t.clientY - o.top - (o.height - i.manifest.source_height * p) / 2) / p;
      if (u < 0 || C < 0 || u > i.manifest.source_width || C > i.manifest.source_height) {
        x(new Error("Click inside the source image, away from its letterbox border."));
        return;
      }
      try {
        e = { ...e, draft: [...e.draft, ue([u, C], i.presentation.image_to_scene)] }, m();
      } catch (O) {
        x(O);
      }
      return;
    }
    const a = g.getBoundingClientRect(), s = [t.clientX - a.left, t.clientY - a.top];
    K(Te(H, s));
  }), d(g, "pointermove", (t) => {
    g.title = he(Te(H, de(t, g)));
  }), d(M, "pointerdown", (t) => {
    if (e === null || $ === null) return;
    const a = de(t, M), s = $e(a, $);
    if (e.locatingMarker) {
      e = { ...e, markerLocation: s, locatingMarker: !1 }, R("Marker location selected.");
      return;
    }
    if (e.drawing !== null) {
      if (r(n, ".drawing-target").value !== "plan") return;
      e = { ...e, draft: [...e.draft, s] }, m();
      return;
    }
    const o = e.scene.shapes.find((u) => u.shape_id === e.shapeId), p = (o == null ? void 0 : o.points.findIndex((u) => {
      const C = oe(u, $);
      return Math.hypot(C[0] - a[0], C[1] - a[1]) < 12;
    })) ?? -1;
    if (p >= 0)
      e = { ...e, vertex: p }, y = { start: a, view: e.view, original: e.scene, vertex: p, shapeId: e.shapeId };
    else {
      const u = Se($.hits, a, 24);
      if (u !== null) {
        K(u);
        return;
      }
      y = { start: a, view: e.view, original: e.scene, vertex: null, shapeId: null };
    }
    M.setPointerCapture(t.pointerId);
  }), d(M, "pointermove", (t) => {
    if (e === null || $ === null) return;
    const a = de(t, M);
    if (y === null) {
      M.title = he(Se($.hits, a, 24));
      return;
    }
    if (y.vertex !== null && y.shapeId !== null) {
      const s = $e(a, $);
      e = { ...e, scene: { ...e.scene, shapes: e.scene.shapes.map((o) => o.shape_id === y.shapeId ? { ...o, points: o.points.map((p, u) => u === y.vertex ? s : p) } : o) } };
    } else {
      const s = Be([a[0] - y.start[0], a[1] - y.start[1]], $.tilt);
      e = { ...e, view: { ...y.view, pan: [y.view.pan[0] + s[0], y.view.pan[1] + s[1]] } };
    }
    m();
  }), d(M, "pointerup", () => {
    e !== null && y !== null && y.vertex !== null && (e = { ...e, undo: [...e.undo, y.original], redo: [] }), y = null;
  });
  for (const t of n.querySelectorAll("[data-draw]")) d(t, "click", () => {
    e !== null && (l.pause(), e = { ...e, drawing: t.dataset.draw, draft: [], shapeId: null }, R(`Click the ${r(n, ".drawing-target").value === "camera" ? "camera evidence" : "illustrated plan"} to place vertices, then finish the shape.`), m());
  });
  d(r(n, ".finish-shape"), "click", () => {
    if (e === null || e.drawing === null) return;
    const t = { surface: 3, marking: 2, solid_marking: 2, crossing: 4, arrow: 2, label: 1, island: 3, sidewalk: 3, tree: 2, building: 3 }[e.drawing], a = r(n, ".shape-label").value.trim();
    if (e.draft.length < t || e.drawing === "crossing" && e.draft.length !== 4 || e.drawing === "tree" && (e.draft.length !== 2 || Math.hypot(e.draft[1][0] - e.draft[0][0], e.draft[1][1] - e.draft[0][1]) === 0) || e.drawing === "label" && (e.draft.length !== 1 || !a)) {
      x(new Error(`A ${e.drawing} requires ${t} points${e.drawing === "label" ? " and text" : ""}.`));
      return;
    }
    const s = { shape_id: crypto.randomUUID(), kind: e.drawing, points: e.draft, label: a };
    if (L({ ...e.scene, shapes: [...e.scene.shapes, s] }), e = { ...e, drawing: null, draft: [], shapeId: s.shape_id }, B(), $ !== null) {
      const o = [...e.scene.shapes.flatMap((p) => p.points), ...e.scene.references.flatMap((p) => p.points)];
      e = { ...e, view: { zoom: 1, pan: [0, 0], bounds: le(o, 1) } };
    }
    R("Visual shape added; save a revision to retain it."), m();
  }), d(r(n, ".cancel-shape"), "click", () => {
    e !== null && (e = { ...e, drawing: null, draft: [] }, m());
  }), d(r(n, ".shape-select"), "change", () => {
    if (e !== null) {
      e = { ...e, shapeId: r(n, ".shape-select").value || null, vertex: null };
      const t = e.scene.shapes.find((a) => a.shape_id === e.shapeId);
      r(n, ".shape-label").value = (t == null ? void 0 : t.label) ?? "", m();
    }
  }), d(r(n, ".shape-label"), "change", () => {
    if (e === null || e.shapeId === null) return;
    const t = r(n, ".shape-label").value.trim(), a = e.scene.shapes.find((s) => s.shape_id === e.shapeId);
    if ((a == null ? void 0 : a.kind) === "label" && !t) {
      x(new Error("A visual label requires text."));
      return;
    }
    L({ ...e.scene, shapes: e.scene.shapes.map((s) => s.shape_id === e.shapeId ? { ...s, label: t } : s) });
  }), d(r(n, ".delete-shape"), "click", () => {
    e !== null && e.shapeId !== null && (L({ ...e.scene, shapes: e.scene.shapes.filter((t) => t.shape_id !== e.shapeId) }), e = { ...e, shapeId: null, vertex: null }, m());
  }), d(r(n, ".add-vertex"), "click", () => {
    if (e === null) return;
    const t = e.scene.shapes.find((u) => u.shape_id === e.shapeId);
    if (t === void 0 || t.kind === "label") return;
    const a = e.vertex ?? 0, s = t.points[a], o = t.points[(a + 1) % t.points.length], p = [...t.points.slice(0, a + 1), [(s[0] + o[0]) / 2, (s[1] + o[1]) / 2], ...t.points.slice(a + 1)];
    L({ ...e.scene, shapes: e.scene.shapes.map((u) => u.shape_id === t.shape_id ? { ...u, points: p } : u) });
  }), d(r(n, ".delete-vertex"), "click", () => {
    if (e === null || e.vertex === null) return;
    const t = e.scene.shapes.find((a) => a.shape_id === e.shapeId);
    if (t === void 0 || t.points.length <= (t.kind === "surface" ? 3 : t.kind === "marking" ? 2 : 1)) {
      R("Minimum vertex count reached; delete the whole shape instead.");
      return;
    }
    L({ ...e.scene, shapes: e.scene.shapes.map((a) => a.shape_id === t.shape_id ? { ...a, points: a.points.filter((s, o) => o !== e.vertex) } : a) }), e = { ...e, vertex: null }, m();
  }), d(r(n, ".rotation"), "change", () => {
    if (e !== null) {
      const t = Number(r(n, ".rotation").value);
      if (!Number.isFinite(t)) {
        x(new Error("Rotation must be finite."));
        return;
      }
      L({ ...e.scene, rotation_degrees: t });
    }
  }), d(r(n, ".undo"), "click", () => {
    e === null || e.undo.length === 0 || (e = { ...e, scene: e.undo[e.undo.length - 1], undo: e.undo.slice(0, -1), redo: [...e.redo, e.scene] }, B(), m());
  }), d(r(n, ".redo"), "click", () => {
    e === null || e.redo.length === 0 || (e = { ...e, scene: e.redo[e.redo.length - 1], redo: e.redo.slice(0, -1), undo: [...e.undo, e.scene] }, B(), m());
  }), d(r(n, ".save-scene"), "click", () => {
    if (e !== null) {
      if (!c.data.reviewer.trim()) {
        x(new Error("Enter a reviewer name in the application before saving."));
        return;
      }
      c.setTriggerValue("scene_save", { document: e.scene, reviewer: c.data.reviewer, action_id: crypto.randomUUID() }), R("Saving scene revision…");
    }
  }), d(r(n, ".locate-marker"), "click", () => {
    e !== null && (l.pause(), e = { ...e, locatingMarker: !0 }, R("Click the map to choose the marker location."));
  }), d(r(n, ".add-marker"), "click", () => {
    if (e === null || i === null || w === null) return;
    if (!l.paused) {
      x(new Error("Pause before annotating a source frame."));
      return;
    }
    const t = r(n, ".marker-label").value.trim(), a = c.data.reviewer.trim(), s = r(n, ".marker-tracks").value.trim(), o = s ? s.split(",").map((u) => Number(u.trim())) : e.selected === null ? [] : [e.selected];
    if (!t || !a || o.some((u) => !Number.isInteger(u) || !w.trackIds.includes(u))) {
      x(new Error("Enter a label, reviewer, and valid track IDs."));
      return;
    }
    const p = { marker_id: crypto.randomUUID(), source_frame: e.frame, source_time: i.source_frames[e.frame].source_time, position: e.markerLocation, track_ids: o, label: t, note: r(n, ".marker-note").value, reviewer: a, created_at: (/* @__PURE__ */ new Date()).toISOString() };
    e = { ...e, markers: { ...e.markers, markers: [...e.markers.markers, p] }, markerLocation: null }, ee(), m(), R("Reviewer marker added; save a revision to retain it.");
  }), d(r(n, ".jump-marker"), "click", () => {
    const t = r(n, ".marker-select").value, a = e == null ? void 0 : e.markers.markers.find((s) => s.marker_id === t);
    a !== void 0 && T(N(a.source_frame));
  }), d(r(n, ".delete-marker"), "click", () => {
    if (e !== null) {
      const t = r(n, ".marker-select").value;
      e = { ...e, markers: { ...e.markers, markers: e.markers.markers.filter((a) => a.marker_id !== t) } }, ee(), m();
    }
  }), d(r(n, ".save-markers"), "click", () => {
    if (e === null || !c.data.reviewer.trim()) {
      x(new Error("Enter a reviewer name before saving."));
      return;
    }
    c.setTriggerValue("marker_save", { document: e.markers, reviewer: c.data.reviewer, action_id: crypto.randomUUID() }), R("Saving marker revision…");
  }), d(l, "error", () => {
    var t;
    return x(new Error(`Replay video failed: URL=${c.data.video_url}, media error=${(t = l.error) == null ? void 0 : t.code}`));
  }), d(l, "ended", () => {
    e !== null && T(N(e.frame));
  });
  const ne = new ResizeObserver(me);
  return ne.observe(M), ne.observe(g), T((async () => {
    var u, C, O, U;
    if (!("requestVideoFrameCallback" in l)) throw new Error("This browser requires requestVideoFrameCallback; use a current Chrome, Edge, or Safari.");
    if (i = await (await X(c.data.bundle_url)).json(), P) return;
    (n.dataset.caseId !== i.manifest.case_id || n.dataset.runId !== i.manifest.run_id) && (v = null), n.dataset.caseId = i.manifest.case_id, n.dataset.runId = i.manifest.run_id, w = Ne(i), e = v ?? { frame: 0, selected: null, view: se, options: qe(i), scene: i.scene, markers: i.markers, undo: [], redo: [], drawing: null, draft: [], shapeId: null, vertex: null, markerLocation: null, locatingMarker: !1 }, e = { ...e, options: { ...Fe, ...e.options, photo: !1, tilt: !1 } };
    for (const h of ["paths", "labels", "features", "markers", "smoothed"]) r(n, `.${h}-toggle`).checked = e.options[h];
    const t = c.data.frame_url.replace(/frame\/$/, ""), a = c.data.seek;
    (async () => {
      try {
        const h = await (await X(`${t}incident.json`)).json();
        if (P || e === null) return;
        S = h.events.filter((j) => j.track_ids.length > 0), V = 0, S.length > 0 && e.options.incident && v === null && a == null ? W(!0) : (te(), m());
      } catch (h) {
        S = [], x(h);
      }
    })(), (async () => {
      try {
        const h = await (await X(`${t}crash-identity.json`)).json();
        if (P) return;
        Y = De(h), m();
      } catch (h) {
        Y = null, x(h);
      }
    })(), r(n, ".trail").value = e.options.trailSeconds === null ? "all" : String(e.options.trailSeconds), a != null && n.dataset.seekAction !== a.action_id && (n.dataset.seekAction = a.action_id, e = { ...e, frame: Math.min(Math.max(0, a.source_frame), i.source_frames.length - 1), selected: a.track_id ?? e.selected }), r(n, ".replay-heading h2").textContent = "Illustrated reconstruction";
    const s = ((u = i.presentation) == null ? void 0 : u.coordinate_space) === "image_plane";
    r(n, ".badge").textContent = s ? "Image coordinates · layout required" : ((C = i.quality) == null ? void 0 : C.scale_verified) === !0 ? "Measured road plane" : "Inferred layout · unmeasured", r(n, ".panel.map .panel-header span:first-child").textContent = s ? "IMAGE-SPACE TRAJECTORIES" : "BIRD’S-EYE RECONSTRUCTION", r(n, ".map-description").textContent = s ? "Source coordinates · drag to explore" : "Illustrated plan · drag to explore", r(n, ".layout-notice").hidden = i.scene.shapes.some((h) => h.kind === "surface"), s && (r(n, ".layout-notice span").textContent = "This case uses image coordinates. Calibrate the road plane before treating the diagram as a top-down reconstruction."), A.max = String(i.source_frames.length - 1);
    const o = r(n, ".track-select");
    for (const h of w.trackIds) o.add(new Option(`Road user #${h}`, String(h)));
    const p = r(n, ".quality-notice");
    r(n, ".quality-details summary").textContent = ((O = i.quality) == null ? void 0 : O.ready_for_review) === !0 ? "Reconstruction quality · checks passed for review" : "Reconstruction quality · review required", p.textContent = i.quality == null ? "Quality unassessed for this saved run. Rebuild to assess geometry and tracking. Scale is unverified." : i.quality.ready_for_review ? "Quality checks passed for review. Dimensions are illustrative; reviewer approval is still required." : i.quality.issues.filter((h) => h.severity === "blocker").map((h) => h.message).join(" "), p.classList.toggle("quality-warning", ((U = i.quality) == null ? void 0 : U.ready_for_review) !== !0), l.src = c.data.video_url, B(), ee(), me(), await N(e.frame), (a == null ? void 0 : a.track_id) != null && be(), R(`Tracks: ${i.manifest.track_revision} · calibration: ${i.manifest.calibration_revision} · reviewer annotations`);
  })()), () => {
    e !== null && (n.dataset.workspace = JSON.stringify(e)), P = !0, Q += 1, F !== null && l.cancelVideoFrameCallback(F), l.pause(), l.removeAttribute("src"), l.load(), I == null || I.close(), ne.disconnect();
    for (const t of pe) t();
  };
}
export {
  He as default
};
