import type { FrontendRendererArgs } from "@streamlit/component-v2-lib";
import { DEFAULT_OPTIONS, DEFAULT_VIEW, displayIndex, indexCrashIdentity, eventName, fittedBounds, incidentBounds, incidentCrop, incidentNeighbours, indexBundle, initialDrawOptions, markedTrackIds, renderCamera, renderMap, screenToWorld, smoothedIndex, trackColor, untiltVector, worldToScreen } from "./renderer";
import type { Bundle, BundleIndex, ComponentData, CrashIdentity, CrashIdentityIndex, DrawOptions, Hit, IncidentEvent, IncidentFocus, MapResult, Marker, MarkerDocument, Point, ProjectionMatrix, SaveState, Scene, SceneShape, ShapeKind, View } from "./types";
import "./workspace.css";

interface WorkspaceState {
  readonly frame: number; readonly selected: number | null; readonly view: View; readonly options: DrawOptions;
  readonly scene: Scene; readonly markers: MarkerDocument; readonly undo: readonly Scene[]; readonly redo: readonly Scene[];
  readonly drawing: ShapeKind | null; readonly draft: readonly Point[]; readonly shapeId: string | null; readonly vertex: number | null;
  readonly markerLocation: Point | null; readonly locatingMarker: boolean;
}
const TEMPLATE: string = `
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
function element<T extends Element>(root: HTMLElement | ShadowRoot, selector: string): T {
  const result = root.querySelector<T>(selector); if (result === null) throw new Error(`Workspace element '${selector}' is missing.`); return result;
}
function context(canvas: HTMLCanvasElement): CanvasRenderingContext2D { const result = canvas.getContext("2d"); if (result === null) throw new Error("Canvas 2D is unavailable."); return result; }
async function fetchChecked(url: string): Promise<Response> {
  let lastError: Error = new Error(`Request not started: ${url}`);
  for (let attempt = 1; attempt <= 3; attempt += 1) {
    try { const response = await fetch(url); if (!response.ok) throw new Error(`HTTP ${response.status}, URL=${url}, response=${await response.text()}`); return response; }
    catch (error: unknown) { lastError = error instanceof Error ? error : new Error(String(error)); if (attempt < 3) { console.warn("Replay request retry", { url, attempt, error: lastError.message }); await new Promise<void>((resolve): void => { window.setTimeout(resolve, attempt * 200); }); } }
  }
  throw lastError;
}
function pointOn(event: PointerEvent, canvas: HTMLCanvasElement): Point { const rect = canvas.getBoundingClientRect(); return [event.clientX - rect.left, event.clientY - rect.top]; }
function closestHit(hits: readonly Hit[], point: Point, tolerance: number): number | null {
  const ordered = hits.map((hit: Hit): readonly [number, number] => [hit.trackId, Math.hypot(hit.point[0] - point[0], hit.point[1] - point[1])]).sort((a, b): number => a[1] - b[1]);
  return ordered.length > 0 && ordered[0][1] <= tolerance ? ordered[0][0] : null;
}
function cameraSelection(hits: readonly Hit[], point: Point): number | null {
  const contained = hits.filter((hit: Hit): boolean => hit.bounds !== undefined && point[0] >= hit.bounds[0] && point[0] <= hit.bounds[2] && point[1] >= hit.bounds[1] && point[1] <= hit.bounds[3]);
  const ordered = [...contained].sort((a: Hit, b: Hit): number => (a.bounds![2] - a.bounds![0]) * (a.bounds![3] - a.bounds![1]) - (b.bounds![2] - b.bounds![0]) * (b.bounds![3] - b.bounds![1]));
  return ordered.length === 0 ? null : ordered[0].trackId;
}
function projectPoint(point: Point, matrix: ProjectionMatrix): Point {
  if (matrix.length !== 3) throw new Error("The calibration projection must have three rows.");
  const w = matrix[2][0] * point[0] + matrix[2][1] * point[1] + matrix[2][2];
  if (!Number.isFinite(w) || Math.abs(w) < 1e-9) throw new Error("This point is too close to the projection horizon. Choose a point inside the calibrated road area.");
  return [(matrix[0][0] * point[0] + matrix[0][1] * point[1] + matrix[0][2]) / w, (matrix[1][0] * point[0] + matrix[1][1] * point[1] + matrix[1][2]) / w];
}
function changedScene(state: WorkspaceState, scene: Scene): WorkspaceState { return { ...state, scene, undo: [...state.undo, state.scene], redo: [] }; }

export default function mount(args: FrontendRendererArgs<SaveState, ComponentData>): () => void {
  const root = element<HTMLElement>(args.parentElement, ".replay-root");
  let restored: WorkspaceState | null = root.dataset.presentationVersion !== "illustrated-plan-1" || root.dataset.workspace === undefined ? null : JSON.parse(root.dataset.workspace) as WorkspaceState;
  root.dataset.presentationVersion = "illustrated-plan-1";
  root.dataset.reviewer = args.data.reviewer; root.innerHTML = TEMPLATE;
  const status = element<HTMLElement>(root, ".status"); const video = element<HTMLVideoElement>(root, "video");
  const camera = element<HTMLCanvasElement>(root, ".camera"); const road = element<HTMLCanvasElement>(root, ".road");
  const cameraCtx = context(camera); const roadCtx = context(road); const scrub = element<HTMLInputElement>(root, ".scrub");
  let disposed: boolean = false; let animation: number | null = null; let snapshot: ImageBitmap | null = null; let frameRequest: number = 0;
  let incidents: readonly IncidentEvent[] = []; let incidentChoice: number = 0;
  let crashIdentity: CrashIdentityIndex | null = null;
  let state: WorkspaceState | null = null; let bundle: Bundle | null = null; let index: BundleIndex | null = null;
  let mapResult: MapResult | null = null; let cameraHits: readonly Hit[] = []; let drag: { readonly start: Point; readonly view: View; readonly original: Scene; readonly vertex: number | null; readonly shapeId: string | null } | null = null;
  const removers: (() => void)[] = [];
  function listen<T extends keyof HTMLElementEventMap>(target: HTMLElement, event: T, handler: (event: HTMLElementEventMap[T]) => void): void { target.addEventListener(event, handler); removers.push((): void => target.removeEventListener(event, handler)); }
  function report(error: unknown): void { video.pause(); status.className = "status error"; status.textContent = error instanceof Error ? error.message : String(error); }
  function run(task: Promise<void>): void { void task.catch(report); }
  function info(text: string): void { status.className = "status"; status.textContent = text; }
  function resize(): void {
    const ratio = Math.min(window.devicePixelRatio, 3);
    for (const canvas of [camera, road]) { const rect = canvas.getBoundingClientRect(); canvas.width = Math.round(rect.width * ratio); canvas.height = Math.round(rect.height * ratio); context(canvas).setTransform(ratio,0,0,ratio,0,0); }
    draw();
  }
  function sceneSpan(): number { const b = state?.scene.bounds ?? [0, 0, 1, 1]; return Math.max(b[2] - b[0], b[3] - b[1]); }
  function activeIncident(): IncidentEvent | null { return state?.options.incident && incidents.length > 0 ? incidents[Math.min(incidentChoice, incidents.length - 1)] : null; }
  function incidentView(): View | null {
    const event = activeIncident(); if (event === null || bundle === null || index === null) return null;
    const minimum = bundle.presentation?.vehicle_width != null ? 14 * bundle.presentation.vehicle_width : sceneSpan() / 3;
    return { zoom: 1, pan: [0, 0], bounds: incidentBounds(bundle, index, event, minimum) };
  }
  function draw(): void {
    if (state === null || bundle === null || index === null) return;
    const live: Bundle = { ...bundle, scene: state.scene, markers: state.markers };
    const event = activeIncident();
    let focus: IncidentFocus | null = null; let crop = null;
    const motionIndex = state.options.smoothed ? smoothedIndex(index) : index;
    let visibleIndex = displayIndex(motionIndex, state.options.focusTrackIds);
    if (state.drawing === null && event !== null && event.track_ids.length > 0) {
      // Incident focus: the proposal's road users, plus faded unlabelled neighbours; everything else is hidden.
      const radius = bundle.presentation?.vehicle_width != null ? 5 * bundle.presentation.vehicle_width : sceneSpan() / 15;
      focus = { event, faded: incidentNeighbours(motionIndex, event, state.frame, radius) };
      visibleIndex = displayIndex(motionIndex, [...event.track_ids, ...focus.faded]);
      const rect = camera.getBoundingClientRect(); crop = incidentCrop(live, index, event, rect.width / Math.max(1, rect.height));
    }
    if (snapshot !== null) cameraHits = renderCamera(cameraCtx, snapshot, live, visibleIndex, state.frame, state.selected, crop, focus, crashIdentity);
    else if (video.readyState >= 2) cameraHits = renderCamera(cameraCtx, video, live, visibleIndex, state.frame, state.selected, crop, focus, crashIdentity);
    mapResult = renderMap(roadCtx, live, visibleIndex, state.frame, state.scene, state.view, state.options, state.selected, null, focus);
    element<HTMLElement>(root, ".layout-notice").hidden = state.scene.shapes.some(shape => shape.kind === "surface");
    if (state.draft.length > 0 && bundle.presentation != null) {
      const rect = camera.getBoundingClientRect(); const scale = Math.min(rect.width / bundle.manifest.source_width, rect.height / bundle.manifest.source_height);
      const left = (rect.width - bundle.manifest.source_width * scale) / 2; const top = (rect.height - bundle.manifest.source_height * scale) / 2;
      cameraCtx.strokeStyle = "#F4CF63"; cameraCtx.fillStyle = "#F4CF63"; cameraCtx.lineWidth = 2; cameraCtx.beginPath();
      for (const [offset, point] of state.draft.entries()) { const pixel = projectPoint(point, bundle.presentation.scene_to_image); const x = left + pixel[0] * scale; const y = top + pixel[1] * scale; if (offset === 0) cameraCtx.moveTo(x, y); else cameraCtx.lineTo(x, y); }
      cameraCtx.stroke();
      for (const point of state.draft) { const pixel = projectPoint(point, bundle.presentation.scene_to_image); cameraCtx.beginPath(); cameraCtx.arc(left + pixel[0] * scale, top + pixel[1] * scale, 4, 0, Math.PI * 2); cameraCtx.fill(); }
    }
    if (state.draft.length > 0) { roadCtx.strokeStyle = "#B66542"; roadCtx.setLineDash([4, 4]); roadCtx.beginPath(); state.draft.forEach((p: Point, i: number): void => { const s = worldToScreen(p, mapResult!); if (i === 0) roadCtx.moveTo(...s); else roadCtx.lineTo(...s); }); roadCtx.stroke(); roadCtx.setLineDash([]); }
    const selectedShape = state.scene.shapes.find((shape: SceneShape): boolean => shape.shape_id === state!.shapeId);
    if (selectedShape !== undefined) for (let offset = 0; offset < selectedShape.points.length; offset += 1) { const p = worldToScreen(selectedShape.points[offset], mapResult); roadCtx.fillStyle = offset === state.vertex ? "#B66542" : "#FFF"; roadCtx.strokeStyle = "#B66542"; roadCtx.beginPath(); roadCtx.arc(...p, 5, 0, Math.PI * 2); roadCtx.fill(); roadCtx.stroke(); }
    element<HTMLElement>(root, ".eyebrow").textContent = "MINIVISION / EVIDENCE REPLAY";
    const frame = bundle.source_frames[state.frame];
    root.dataset.sourceFrame = String(state.frame); root.dataset.selectedTrack = state.selected === null ? "" : String(state.selected);
    element<HTMLElement>(root, ".camera-frame").textContent = `Frame ${state.frame}`;
    element<HTMLElement>(root, ".timestamp").textContent = `${frame.source_time.toFixed(3)} s · ${state.frame}`;
    element<HTMLButtonElement>(root, ".play").textContent = video.paused ? "▶ Play" : "Ⅱ Pause";
    element<HTMLButtonElement>(root, ".previous").disabled = state.frame === 0; element<HTMLButtonElement>(root, ".next").disabled = state.frame >= bundle.source_frames.length - 1;
    element<HTMLSelectElement>(root, ".track-select").value = state.selected === null ? "" : String(state.selected);
    const focusToggle = element<HTMLInputElement>(root, ".focus-marked");
    focusToggle.checked = state.options.focusTrackIds.length > 0; focusToggle.disabled = !markedTrackIds(live).length;
    const inspector = element<HTMLElement>(root, ".inspector"); inspector.replaceChildren();
    const title = document.createElement("strong"); title.textContent = state.selected === null ? state.options.focusTrackIds.length ? `${visibleIndex.trackIds.length} marked road users · ${index.trackIds.length} total track identities` : `${index.trackIds.length} track identities` : `Road user #${state.selected}`; title.style.color = state.selected === null ? "#203941" : trackColor(state.selected); inspector.append(title);
    const detail = document.createElement("span"); const item = index.byFrame.get(state.frame)?.find((value): boolean => value.track_id === state!.selected);
    const flags = index.qualityFlags.get(`${state.frame}:${state.selected}`);
    detail.className = "muted"; detail.textContent = state.selected === null ? "Select a road user in either view to inspect its evidence." : item === undefined || item.position === null ? "Unavailable in this source frame · no position inferred" : `${item.class_name} · ${item.state} · ${item.provenance} · detection confidence ${item.detection_confidence === null ? "unavailable" : item.detection_confidence.toFixed(2)}`; inspector.append(detail);
    if (flags?.length) { const warning = document.createElement("span"); warning.className = "quality-warning"; warning.textContent = flags.map(flag => flag.replaceAll("_", " ")).join(" · "); inspector.append(warning); }
    for (const marker of state.markers.markers.filter((value: Marker): boolean => value.source_frame === state!.frame)) {
      const evidence = document.createElement("details"); evidence.className = "marker-evidence"; evidence.open = true;
      const heading = document.createElement("summary"); heading.textContent = `${marker.label} · ${marker.reviewer}`;
      const note = document.createElement("p"); note.textContent = marker.note;
      evidence.append(heading, note); inspector.append(evidence);
    }
  }
  async function exactFrame(frame: number): Promise<void> {
    if (bundle === null || state === null) return;
    video.pause(); if (animation !== null) { video.cancelVideoFrameCallback(animation); animation = null; } const request = ++frameRequest;
    const response = await fetchChecked(`${args.data.frame_url}${frame}`); const image = await createImageBitmap(await response.blob());
    if (disposed || request !== frameRequest) { image.close(); return; }
    snapshot?.close(); snapshot = image; state = { ...state, frame }; scrub.value = String(frame); draw();
  }
  function hoverText(id: number | null): string {
    if (state === null || index === null || id === null) return "Select a road user · drag empty map space to pan";
    const item = index.byFrame.get(state.frame)?.find((value): boolean => value.track_id === id);
    return item === undefined ? `Road user #${id} unavailable` : `#${id} · ${item.class_name} · frame ${item.source_frame} · ${item.source_time.toFixed(3)} s · ${item.state} · ${item.provenance} · detection confidence ${item.detection_confidence ?? "unavailable"}`;
  }
  function selectTrack(id: number | null): void { if (state === null) return; const options = id !== null && state.options.focusTrackIds.length && !state.options.focusTrackIds.includes(id) ? {...state.options, focusTrackIds: []} : state.options; state = { ...state, selected: id, options }; draw(); }
  function tick(_now: number, metadata: VideoFrameCallbackMetadata): void {
    if (disposed || bundle === null || state === null) return;
    const replay = bundle.replay_frames[Math.min(bundle.replay_frames.length - 1, Math.floor(metadata.mediaTime * bundle.manifest.replay_fps + 0.001))];
    state = { ...state, frame: replay.source_frame }; scrub.value = String(state.frame); draw();
    if (!video.paused) animation = video.requestVideoFrameCallback(tick);
  }
  async function play(): Promise<void> {
    if (state === null || bundle === null) return;
    if (!video.paused) { video.pause(); run(exactFrame(state.frame)); return; }
    const target = bundle.source_frames[state.frame].source_time - bundle.source_frames[0].source_time;
    if (Math.abs(video.currentTime - target) > 0.001) await new Promise<void>((resolve, reject): void => {
      const ready = (): void => { video.removeEventListener("error", failure); resolve(); };
      const failure = (): void => { video.removeEventListener("seeked", ready); reject(new Error(`Video seek failed at source frame ${state?.frame}.`)); };
      video.addEventListener("seeked", ready, { once: true }); video.addEventListener("error", failure, { once: true }); video.currentTime = Math.min(target, Math.max(0, video.duration - 1 / 30));
    });
    snapshot?.close(); snapshot = null; await video.play(); animation = video.requestVideoFrameCallback(tick); draw();
  }
  function updateScene(scene: Scene): void { if (state === null) return; state = changedScene(state, scene); updateShapeList(); draw(); }
  function updateShapeList(): void {
    if (state === null) return; const list = element<HTMLSelectElement>(root, ".shape-select"); list.replaceChildren(new Option("Select visual shape", ""));
    for (const shape of state.scene.shapes) list.add(new Option(`${shape.kind} · ${shape.label || shape.shape_id}`, shape.shape_id)); list.value = state.shapeId ?? "";
    element<HTMLInputElement>(root, ".rotation").value = String(state.scene.rotation_degrees);
  }
  function updateMarkers(): void {
    if (state === null) return; const list = element<HTMLSelectElement>(root, ".marker-select"); const chips = element<HTMLElement>(root, ".markers"); const rail = element<HTMLElement>(root, ".marker-rail"); rail.replaceChildren(); list.replaceChildren(new Option("Select reviewer marker", "")); chips.replaceChildren();
    for (const marker of state.markers.markers) {
      list.add(new Option(`${marker.source_time.toFixed(2)} s · ${marker.label}`, marker.marker_id));
      const button = document.createElement("button"); button.className = "marker-chip"; button.textContent = `◇ ${marker.source_time.toFixed(2)} s · ${marker.label}`; button.title = `${marker.reviewer}: ${marker.note}`;
      button.onclick = (): void => { run(exactFrame(marker.source_frame)); }; chips.append(button);
      const pin = document.createElement("button"); pin.className = "timeline-pin"; pin.textContent = "◆"; pin.title = `${marker.source_time.toFixed(3)} s · ${marker.label} · reviewer: ${marker.reviewer}`;
      pin.style.left = `${100 * marker.source_frame / Math.max(1, (bundle?.source_frames.length ?? 1) - 1)}%`; pin.onclick = (): void => { run(exactFrame(marker.source_frame)); }; rail.append(pin);
    }
  }
  listen(element(root, ".edit-layout"), "click", (): void => { element<HTMLDetailsElement>(root, ".scene-editor").open = true; element<HTMLElement>(root, ".scene-editor").scrollIntoView({ block: "nearest", behavior: "smooth" }); });
  listen(element(root, ".play"), "click", (): void => run(play()));
  listen(element(root, ".snapshot"), "click", (): void => { if (state !== null) args.setTriggerValue("snapshot_request", { source_frame: state.frame, action_id: crypto.randomUUID() }); });
  listen(element(root, ".previous"), "click", (): void => { if (state !== null) run(exactFrame(Math.max(0, state.frame - 1))); });
  listen(element(root, ".next"), "click", (): void => { if (state !== null && bundle !== null) run(exactFrame(Math.min(bundle.source_frames.length - 1, state.frame + 1))); });
  listen(scrub, "input", (): void => run(exactFrame(Number(scrub.value))));
  listen(element(root, ".rate"), "change", (): void => { video.playbackRate = Number(element<HTMLSelectElement>(root, ".rate").value); });
  listen(element(root, ".track-select"), "change", (): void => { const value = element<HTMLSelectElement>(root, ".track-select").value; selectTrack(value === "" ? null : Number(value)); });
  listen(element(root, ".focus-marked"), "change", (): void => { if (state === null || bundle === null) return; const ids = element<HTMLInputElement>(root, ".focus-marked").checked ? markedTrackIds({...bundle, markers:state.markers}) : []; state = {...state, selected:null, options:{...state.options, focusTrackIds:ids}}; draw(); });
  for (const name of ["paths", "labels", "features", "markers", "smoothed"] as const) listen(element(root, `.${name}-toggle`), "change", (): void => { if (state !== null) { state = { ...state, options: { ...state.options, [name]: element<HTMLInputElement>(root, `.${name}-toggle`).checked } }; draw(); } });
  listen(element(root, ".trail"), "change", (): void => { if (state !== null) { const value = element<HTMLSelectElement>(root, ".trail").value; state = { ...state, options: { ...state.options, trailSeconds: value === "all" ? null : Number(value) } }; draw(); } });
  function updateIncidentBar(): void {
    const bar = element<HTMLElement>(root, ".incident-bar"); bar.hidden = incidents.length === 0; if (state === null || incidents.length === 0) return;
    const list = element<HTMLSelectElement>(root, ".incident-select"); list.replaceChildren(...incidents.map((event, i) => new Option(`${eventName(event)} · tracks ${event.track_ids.map(id => `#${id}`).join(" & ")} · frame ${event.peak_frame}`, String(i))));
    list.value = String(incidentChoice); list.hidden = incidents.length < 2;
    element<HTMLInputElement>(root, ".incident-toggle").checked = state.options.incident;
    const event = incidents[incidentChoice];
    element<HTMLElement>(root, ".incident-note").textContent = `${eventName(event)} between ${event.track_ids.map(id => `#${id}`).join(" and ")} · ${event.confidence} confidence · ${event.status === "PROPOSED_BY_SYSTEM" ? "system proposal, not reviewed" : event.status.replaceAll("_", " ").toLowerCase()}`;
  }
  function enterIncident(jump: boolean): void {
    if (state === null) return; const view = incidentView(); const event = activeIncident();
    // Incident focus changes the viewport, never the scene geometry or evidence positions.
    state = { ...state, selected: null, options: { ...state.options, focusTrackIds: [], photo: false }, view: view ?? state.view };
    updateIncidentBar(); if (jump && event !== null) run(exactFrame(event.peak_frame)); else draw();
  }
  listen(element(root, ".incident-toggle"), "change", (): void => {
    if (state === null) return; const on = element<HTMLInputElement>(root, ".incident-toggle").checked;
    state = { ...state, options: { ...state.options, incident: on, photo: false }, view: on ? state.view : DEFAULT_VIEW };
    if (on) enterIncident(false); else { updateIncidentBar(); draw(); }
  });
  listen(element(root, ".incident-select"), "change", (): void => { incidentChoice = Number(element<HTMLSelectElement>(root, ".incident-select").value); enterIncident(true); });
  listen(element(root, ".incident-jump"), "click", (): void => { if (state !== null && !state.options.incident) state = { ...state, options: { ...state.options, incident: true } }; enterIncident(true); });
  listen(element(root, ".reset"), "click", (): void => { if (state !== null) { state = { ...state, view: DEFAULT_VIEW }; draw(); } });
  function focusCurrent(): void {
    if (state === null || index === null) return;
    const points = (displayIndex(index, state.options.focusTrackIds).byFrame.get(state.frame) ?? []).filter(item => item.position !== null && (state!.selected === null || item.track_id === state!.selected)).map(item => item.position!);
    if (points.length === 0) { info("No located observations are available in this source frame."); return; }
    const minimumSpan = state.scene.mode === "metric" ? 20 : Math.max(state.scene.bounds[2] - state.scene.bounds[0],state.scene.bounds[3] - state.scene.bounds[1]) / 4;
    state = { ...state, view:{zoom:1,pan:[0,0],bounds:fittedBounds(points,minimumSpan)} }; draw();
  }
  listen(element(root, ".focus"), "click", focusCurrent);
  listen(element(root, ".fit"), "click", (): void => {
    if (state === null) return;
    const points = [...state.scene.references.flatMap(feature => feature.points), ...state.scene.shapes.flatMap(shape => shape.points)];
    state = { ...state, view:{zoom:1,pan:[0,0],bounds:points.length ? fittedBounds(points,1) : state.scene.bounds} }; draw();
  });
  function zoom(factor: number): void { if (state !== null) { state = { ...state, view: { ...state.view, zoom: Math.max(0.4, Math.min(5, state.view.zoom * factor)) } }; draw(); } }
  listen(element(root, ".zoom-in"), "click", (): void => zoom(1.2)); listen(element(root, ".zoom-out"), "click", (): void => zoom(1 / 1.2));
  listen(camera, "click", (event: MouseEvent): void => {
    if (state !== null && state.drawing !== null) {
      if (element<HTMLSelectElement>(root, ".drawing-target").value !== "camera") return;
      if (bundle?.presentation == null) { report(new Error("Source-bound calibration is unavailable. Reload the replay before drawing on the camera.")); return; }
      const rect = camera.getBoundingClientRect(); const scale = Math.min(rect.width / bundle.manifest.source_width, rect.height / bundle.manifest.source_height);
      const x = (event.clientX - rect.left - (rect.width - bundle.manifest.source_width * scale) / 2) / scale;
      const y = (event.clientY - rect.top - (rect.height - bundle.manifest.source_height * scale) / 2) / scale;
      if (x < 0 || y < 0 || x > bundle.manifest.source_width || y > bundle.manifest.source_height) { report(new Error("Click inside the source image, away from its letterbox border.")); return; }
      try { state = { ...state, draft: [...state.draft, projectPoint([x, y], bundle.presentation.image_to_scene)] }; draw(); }
      catch (error: unknown) { report(error); }
      return;
    }
    const rect = camera.getBoundingClientRect(); const p: Point = [event.clientX - rect.left, event.clientY - rect.top]; selectTrack(cameraSelection(cameraHits, p)); });
  listen(camera, "pointermove", (event: PointerEvent): void => { camera.title = hoverText(cameraSelection(cameraHits, pointOn(event, camera))); });
  listen(road, "pointerdown", (event: PointerEvent): void => {
    if (state === null || mapResult === null) return; const p = pointOn(event, road); const world = screenToWorld(p, mapResult);
    if (state.locatingMarker) { state = { ...state, markerLocation: world, locatingMarker: false }; info("Marker location selected."); return; }
    if (state.drawing !== null) { if (element<HTMLSelectElement>(root, ".drawing-target").value !== "plan") return; state = { ...state, draft: [...state.draft, world] }; draw(); return; }
    const shape = state.scene.shapes.find((value): boolean => value.shape_id === state!.shapeId);
    const vertex = shape?.points.findIndex((point: Point): boolean => { const s = worldToScreen(point, mapResult!); return Math.hypot(s[0] - p[0], s[1] - p[1]) < 12; }) ?? -1;
    if (vertex >= 0) { state = { ...state, vertex }; drag = { start: p, view: state.view, original: state.scene, vertex, shapeId: state.shapeId }; }
    else { const id = closestHit(mapResult.hits, p, 24); if (id !== null) { selectTrack(id); return; } drag = { start: p, view: state.view, original: state.scene, vertex: null, shapeId: null }; }
    road.setPointerCapture(event.pointerId);
  });
  listen(road, "pointermove", (event: PointerEvent): void => {
    if (state === null || mapResult === null) return; const p = pointOn(event, road); if (drag === null) { road.title = hoverText(closestHit(mapResult.hits, p, 24)); return; }
    if (drag.vertex !== null && drag.shapeId !== null) { const moved = screenToWorld(p, mapResult); state = { ...state, scene: { ...state.scene, shapes: state.scene.shapes.map((shape): SceneShape => shape.shape_id === drag!.shapeId ? { ...shape, points: shape.points.map((point: Point, offset: number): Point => offset === drag!.vertex ? moved : point) } : shape) } }; }
    else { const delta = untiltVector([p[0] - drag.start[0], p[1] - drag.start[1]], mapResult.tilt); state = { ...state, view: { ...drag.view, pan: [drag.view.pan[0] + delta[0], drag.view.pan[1] + delta[1]] } }; } draw();
  });
  listen(road, "pointerup", (): void => { if (state !== null && drag !== null && drag.vertex !== null) state = { ...state, undo: [...state.undo, drag.original], redo: [] }; drag = null; });
  for (const button of root.querySelectorAll<HTMLButtonElement>("[data-draw]")) listen(button, "click", (): void => { if (state !== null) { video.pause(); state = { ...state, drawing: button.dataset.draw as ShapeKind, draft: [], shapeId: null }; info(`Click the ${element<HTMLSelectElement>(root, ".drawing-target").value === "camera" ? "camera evidence" : "illustrated plan"} to place vertices, then finish the shape.`); draw(); } });
  listen(element(root, ".finish-shape"), "click", (): void => {
    if (state === null || state.drawing === null) return; const minimum = { surface: 3, marking: 2, solid_marking: 2, crossing: 4, arrow: 2, label: 1, island: 3, sidewalk: 3, tree: 2, building: 3 }[state.drawing]; const text = element<HTMLInputElement>(root, ".shape-label").value.trim();
    if (state.draft.length < minimum || (state.drawing === "crossing" && state.draft.length !== 4) || (state.drawing === "tree" && (state.draft.length !== 2 || Math.hypot(state.draft[1][0] - state.draft[0][0], state.draft[1][1] - state.draft[0][1]) === 0)) || (state.drawing === "label" && (state.draft.length !== 1 || !text))) { report(new Error(`A ${state.drawing} requires ${minimum} points${state.drawing === "label" ? " and text" : ""}.`)); return; }
    const shape: SceneShape = { shape_id: crypto.randomUUID(), kind: state.drawing, points: state.draft, label: text };
    updateScene({ ...state.scene, shapes: [...state.scene.shapes, shape] }); state = { ...state, drawing: null, draft: [], shapeId: shape.shape_id }; updateShapeList(); if (mapResult !== null) { const points = [...state.scene.shapes.flatMap(item => item.points), ...state.scene.references.flatMap(item => item.points)]; state = {...state, view:{zoom:1,pan:[0,0],bounds:fittedBounds(points,1)}}; } info("Visual shape added; save a revision to retain it."); draw();
  });
  listen(element(root, ".cancel-shape"), "click", (): void => { if (state !== null) { state = { ...state, drawing: null, draft: [] }; draw(); } });
  listen(element(root, ".shape-select"), "change", (): void => { if (state !== null) { state = { ...state, shapeId: element<HTMLSelectElement>(root, ".shape-select").value || null, vertex: null }; const shape = state.scene.shapes.find((value): boolean => value.shape_id === state!.shapeId); element<HTMLInputElement>(root, ".shape-label").value = shape?.label ?? ""; draw(); } });
  listen(element(root, ".shape-label"), "change", (): void => { if (state === null || state.shapeId === null) return; const text = element<HTMLInputElement>(root, ".shape-label").value.trim(); const shape = state.scene.shapes.find((value): boolean => value.shape_id === state!.shapeId); if (shape?.kind === "label" && !text) { report(new Error("A visual label requires text.")); return; } updateScene({ ...state.scene, shapes: state.scene.shapes.map((value): SceneShape => value.shape_id === state!.shapeId ? { ...value, label: text } : value) }); });
  listen(element(root, ".delete-shape"), "click", (): void => { if (state !== null && state.shapeId !== null) { updateScene({ ...state.scene, shapes: state.scene.shapes.filter((shape): boolean => shape.shape_id !== state!.shapeId) }); state = { ...state, shapeId: null, vertex: null }; draw(); } });
  listen(element(root, ".add-vertex"), "click", (): void => { if (state === null) return; const shape = state.scene.shapes.find((value): boolean => value.shape_id === state!.shapeId); if (shape === undefined || shape.kind === "label") return; const offset = state.vertex ?? 0; const a = shape.points[offset]; const b = shape.points[(offset + 1) % shape.points.length]; const points = [...shape.points.slice(0, offset + 1), [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2] as Point, ...shape.points.slice(offset + 1)]; updateScene({ ...state.scene, shapes: state.scene.shapes.map((value): SceneShape => value.shape_id === shape.shape_id ? { ...value, points } : value) }); });
  listen(element(root, ".delete-vertex"), "click", (): void => { if (state === null || state.vertex === null) return; const shape = state.scene.shapes.find((value): boolean => value.shape_id === state!.shapeId); if (shape === undefined || shape.points.length <= (shape.kind === "surface" ? 3 : shape.kind === "marking" ? 2 : 1)) { info("Minimum vertex count reached; delete the whole shape instead."); return; } updateScene({ ...state.scene, shapes: state.scene.shapes.map((value): SceneShape => value.shape_id === shape.shape_id ? { ...value, points: value.points.filter((_point: Point, offset: number): boolean => offset !== state!.vertex) } : value) }); state = { ...state, vertex: null }; draw(); });
  listen(element(root, ".rotation"), "change", (): void => { if (state !== null) { const rotation = Number(element<HTMLInputElement>(root, ".rotation").value); if (!Number.isFinite(rotation)) { report(new Error("Rotation must be finite.")); return; } updateScene({ ...state.scene, rotation_degrees: rotation }); } });
  listen(element(root, ".undo"), "click", (): void => { if (state === null || state.undo.length === 0) return; state = { ...state, scene: state.undo[state.undo.length - 1], undo: state.undo.slice(0, -1), redo: [...state.redo, state.scene] }; updateShapeList(); draw(); });
  listen(element(root, ".redo"), "click", (): void => { if (state === null || state.redo.length === 0) return; state = { ...state, scene: state.redo[state.redo.length - 1], redo: state.redo.slice(0, -1), undo: [...state.undo, state.scene] }; updateShapeList(); draw(); });
  listen(element(root, ".save-scene"), "click", (): void => { if (state === null) return; if (!args.data.reviewer.trim()) { report(new Error("Enter a reviewer name in the application before saving.")); return; } args.setTriggerValue("scene_save", { document: state.scene, reviewer: args.data.reviewer, action_id: crypto.randomUUID() }); info("Saving scene revision…"); });
  listen(element(root, ".locate-marker"), "click", (): void => { if (state !== null) { video.pause(); state = { ...state, locatingMarker: true }; info("Click the map to choose the marker location."); } });
  listen(element(root, ".add-marker"), "click", (): void => {
    if (state === null || bundle === null || index === null) return; if (!video.paused) { report(new Error("Pause before annotating a source frame.")); return; }
    const text = element<HTMLInputElement>(root, ".marker-label").value.trim(); const reviewer = args.data.reviewer.trim(); const linked = element<HTMLInputElement>(root, ".marker-tracks").value.trim();
    const ids: readonly number[] = linked ? linked.split(",").map((value: string): number => Number(value.trim())) : state.selected === null ? [] : [state.selected];
    if (!text || !reviewer || ids.some((id: number): boolean => !Number.isInteger(id) || !index!.trackIds.includes(id))) { report(new Error("Enter a label, reviewer, and valid track IDs.")); return; }
    const marker: Marker = { marker_id: crypto.randomUUID(), source_frame: state.frame, source_time: bundle.source_frames[state.frame].source_time, position: state.markerLocation, track_ids: ids, label: text, note: element<HTMLTextAreaElement>(root, ".marker-note").value, reviewer, created_at: new Date().toISOString() };
    state = { ...state, markers: { ...state.markers, markers: [...state.markers.markers, marker] }, markerLocation: null }; updateMarkers(); draw(); info("Reviewer marker added; save a revision to retain it.");
  });
  listen(element(root, ".jump-marker"), "click", (): void => { const id = element<HTMLSelectElement>(root, ".marker-select").value; const marker = state?.markers.markers.find((value): boolean => value.marker_id === id); if (marker !== undefined) run(exactFrame(marker.source_frame)); });
  listen(element(root, ".delete-marker"), "click", (): void => { if (state !== null) { const id = element<HTMLSelectElement>(root, ".marker-select").value; state = { ...state, markers: { ...state.markers, markers: state.markers.markers.filter((value): boolean => value.marker_id !== id) } }; updateMarkers(); draw(); } });
  listen(element(root, ".save-markers"), "click", (): void => { if (state === null || !args.data.reviewer.trim()) { report(new Error("Enter a reviewer name before saving.")); return; } args.setTriggerValue("marker_save", { document: state.markers, reviewer: args.data.reviewer, action_id: crypto.randomUUID() }); info("Saving marker revision…"); });
  listen(video, "error", (): void => report(new Error(`Replay video failed: URL=${args.data.video_url}, media error=${video.error?.code}`)));
  listen(video, "ended", (): void => { if (state !== null) run(exactFrame(state.frame)); });
  const observer = new ResizeObserver(resize); observer.observe(road); observer.observe(camera);
  run((async (): Promise<void> => {
    if (!("requestVideoFrameCallback" in video)) throw new Error("This browser requires requestVideoFrameCallback; use a current Chrome, Edge, or Safari.");
    bundle = await (await fetchChecked(args.data.bundle_url)).json() as Bundle; if (disposed) return;
    if (root.dataset.caseId !== bundle.manifest.case_id || root.dataset.runId !== bundle.manifest.run_id) restored = null;
    root.dataset.caseId = bundle.manifest.case_id;
    root.dataset.runId = bundle.manifest.run_id;
    index = indexBundle(bundle); state = restored ?? { frame: 0, selected: null, view: DEFAULT_VIEW, options: initialDrawOptions(bundle), scene: bundle.scene, markers: bundle.markers, undo: [], redo: [], drawing: null, draft: [], shapeId: null, vertex: null, markerLocation: null, locatingMarker: false };
    state = {...state, options:{...DEFAULT_OPTIONS, ...state.options, photo: false, tilt: false}};
    for (const name of ["paths", "labels", "features", "markers", "smoothed"] as const) element<HTMLInputElement>(root, `.${name}-toggle`).checked = state.options[name];
    const groundBase = args.data.frame_url.replace(/frame\/$/, ""); const seek = args.data.seek;
    void (async (): Promise<void> => {
      // Incident proposals are optional; without them the replay shows every road user as before.
      try {
        const data = await (await fetchChecked(`${groundBase}incident.json`)).json() as { events: IncidentEvent[] };
        if (disposed || state === null) return;
        incidents = data.events.filter(event => event.track_ids.length > 0); incidentChoice = 0;
        if (incidents.length > 0 && state.options.incident && restored === null && (seek === null || seek === undefined)) enterIncident(true); else { updateIncidentBar(); draw(); }
      } catch (error: unknown) { incidents = []; report(error); }
    })();
    void (async (): Promise<void> => {
      // Crash-window identity states are optional; without a crash-window run the camera view is unchanged.
      try {
        const data = await (await fetchChecked(`${groundBase}crash-identity.json`)).json() as CrashIdentity;
        if (disposed) return;
        crashIdentity = indexCrashIdentity(data); draw();
      } catch (error: unknown) { crashIdentity = null; report(error); }
    })();
    element<HTMLSelectElement>(root, ".trail").value = state.options.trailSeconds === null ? "all" : String(state.options.trailSeconds);
    if (seek !== null && seek !== undefined && root.dataset.seekAction !== seek.action_id) {
      root.dataset.seekAction = seek.action_id;
      state = { ...state, frame: Math.min(Math.max(0, seek.source_frame), bundle.source_frames.length - 1), selected: seek.track_id ?? state.selected };
    }
    element<HTMLElement>(root, ".replay-heading h2").textContent = "Illustrated reconstruction";
    const imagePlane = bundle.presentation?.coordinate_space === "image_plane";
    element<HTMLElement>(root, ".badge").textContent = imagePlane ? "Image coordinates · layout required" : bundle.quality?.scale_verified === true ? "Measured road plane" : "Inferred layout · unmeasured";
    element<HTMLElement>(root, ".panel.map .panel-header span:first-child").textContent = imagePlane ? "IMAGE-SPACE TRAJECTORIES" : "BIRD’S-EYE RECONSTRUCTION";
    element<HTMLElement>(root, ".map-description").textContent = imagePlane ? "Source coordinates · drag to explore" : "Illustrated plan · drag to explore";
    element<HTMLElement>(root, ".layout-notice").hidden = bundle.scene.shapes.some(shape => shape.kind === "surface");
    if (imagePlane) element<HTMLElement>(root, ".layout-notice span").textContent = "This case uses image coordinates. Calibrate the road plane before treating the diagram as a top-down reconstruction.";
    scrub.max = String(bundle.source_frames.length - 1); const trackList = element<HTMLSelectElement>(root, ".track-select"); for (const id of index.trackIds) trackList.add(new Option(`Road user #${id}`, String(id)));
    const qualityNotice = element<HTMLElement>(root,".quality-notice");
    element<HTMLElement>(root, ".quality-details summary").textContent = bundle.quality?.ready_for_review === true ? "Reconstruction quality · checks passed for review" : "Reconstruction quality · review required";
    qualityNotice.textContent = bundle.quality == null ? "Quality unassessed for this saved run. Rebuild to assess geometry and tracking. Scale is unverified." : bundle.quality.ready_for_review ? "Quality checks passed for review. Dimensions are illustrative; reviewer approval is still required." : bundle.quality.issues.filter(issue => issue.severity === "blocker").map(issue => issue.message).join(" ");
    qualityNotice.classList.toggle("quality-warning",bundle.quality?.ready_for_review !== true);
    video.src = args.data.video_url; updateShapeList(); updateMarkers(); resize(); await exactFrame(state.frame); if (seek?.track_id != null) focusCurrent(); info(`Tracks: ${bundle.manifest.track_revision} · calibration: ${bundle.manifest.calibration_revision} · reviewer annotations`);
  })());
  return (): void => { if (state !== null) root.dataset.workspace = JSON.stringify(state); disposed = true; frameRequest += 1; if (animation !== null) video.cancelVideoFrameCallback(animation); video.pause(); video.removeAttribute("src"); video.load(); snapshot?.close(); observer.disconnect(); for (const remove of removers) remove(); };
}
