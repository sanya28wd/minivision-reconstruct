import { drawContextShape, drawVehicle } from "./illustration";
import type { Box, Bundle, BundleIndex, CrashIdentity, CrashIdentityIndex, CrashIdentityState, DrawOptions, Ground, Hit, IncidentEvent, IncidentFocus, MapResult, MapTransform, Observation, Point, Scene, SceneShape, SteadyPoint, Tilt, View } from "./types";

const PALETTE: readonly string[] = ["#F4B942", "#EF6461", "#66B9CB", "#867AC6", "#F19972", "#71B58B", "#638DCE", "#D98AB4"];
export const DEFAULT_OPTIONS: DrawOptions = { paths: true, labels: true, features: false, markers: true, trailSeconds: 3, focusTrackIds: [], tilt: false, photo: false, incident: false, smoothed: false };
export const DEFAULT_VIEW: View = { zoom: 1, pan: [0, 0], bounds: null };
export function markedTrackIds(bundle: Bundle): readonly number[] {
  return [...new Set(bundle.markers.markers.flatMap(marker => marker.track_ids))].sort((a,b) => a-b);
}
export function initialDrawOptions(bundle: Bundle): DrawOptions {
  const ids = markedTrackIds(bundle);
  return {...DEFAULT_OPTIONS, focusTrackIds: ids, trailSeconds: ids.length ? 3 : 1};
}
export function displayIndex(index: BundleIndex, ids: readonly number[]): BundleIndex {
  if (!ids.length) return index;
  const included = new Set(ids);
  return {
    byFrame: new Map([...index.byFrame].map(([frame, items]) => [frame, items.filter(item => included.has(item.track_id))])),
    byTrack: new Map([...index.byTrack].filter(([id]) => included.has(id))),
    trackIds: index.trackIds.filter(id => included.has(id)), qualityFlags: index.qualityFlags,
    steady: new Map([...index.steady].filter(([id]) => included.has(id))),
    smoothed: new Map([...index.smoothed].filter(([id]) => included.has(id))),
  };
}
/** Opt-in display smoothing; the default index retains exact available source-frame positions and gaps. */
export function smoothedIndex(index: BundleIndex): BundleIndex {
  return { ...index, steady: index.smoothed };
}
export function trackColor(id: number): string { return PALETTE[((id - 1) % PALETTE.length + PALETTE.length) % PALETTE.length]; }
export function indexBundle(bundle: Bundle): BundleIndex {
  const frames = new Map<number, Observation[]>(); const tracks = new Map<number, Observation[]>();
  for (const item of bundle.observations) {
    frames.set(item.source_frame, [...(frames.get(item.source_frame) ?? []), item]);
    tracks.set(item.track_id, [...(tracks.get(item.track_id) ?? []), item]);
  }
  const qualityFlags = new Map((bundle.quality?.observation_flags ?? []).map(item => [`${item.source_frame}:${item.track_id}`, item.flags]));
  const [x1, y1, x2, y2] = bundle.scene.bounds;
  const times = new Map(bundle.source_frames.map(frame => [frame.source_frame, frame.source_time]));
  const smoothed = alignParked(new Map([...tracks].map(([id, records]) => [id, steadyTrack(records, times, Math.hypot(x2 - x1, y2 - y1), bundle.quality?.validation_max_error_m ?? 0)])));
  const steady = new Map([...tracks].map(([id, records]) => [id, new Map(records.flatMap(item => {
    const motion = smoothed.get(id)?.get(item.source_frame);
    return item.position === null || motion === undefined ? [] : [[item.source_frame, { ...motion, position: item.position, filled: item.state === "interpolated" || item.provenance === "review_interpolation" }] as const];
  }))]));
  return { byFrame: frames, byTrack: tracks, trackIds: [...tracks.keys()].sort((a: number, b: number): number => a - b), qualityFlags, steady, smoothed };
}
/**
 * A road user that never moves gets no direction of its own. For display it is aligned with the nearest observed
 * traffic flow, as an axis only (`axisOnly`), so no front or back is claimed.
 */
function alignParked(steady: ReadonlyMap<number, ReadonlyMap<number, SteadyPoint>>): ReadonlyMap<number, ReadonlyMap<number, SteadyPoint>> {
  const flow: { position: Point; heading: number }[] = [];
  for (const points of steady.values()) {
    let count = 0;
    for (const point of points.values()) if (point.moving && point.heading !== null && count++ % 5 === 0) flow.push({ position: point.position, heading: point.heading });
  }
  if (!flow.length) return steady;
  return new Map([...steady].map(([id, points]) => {
    const all = [...points.values()];
    if (all.some(point => point.heading !== null)) return [id, points];
    const cx = all.reduce((n, p) => n + p.position[0], 0) / all.length; const cy = all.reduce((n, p) => n + p.position[1], 0) / all.length;
    const nearest = flow.reduce((best, item) => (Math.hypot(item.position[0] - cx, item.position[1] - cy) < Math.hypot(best.position[0] - cx, best.position[1] - cy) ? item : best));
    return [id, new Map([...points].map(([frame, point]) => [frame, { ...point, heading: nearest.heading, axisOnly: true }]))];
  }));
}
/** Longest unobserved gap bridged for display, in source seconds. */
export const MAX_FILL_SECONDS = 0.5;
const SMOOTH_FRAMES = 3;
const HEADING_SECONDS = 0.5;
/** Movement over HEADING_SECONDS below this share of the scene diagonal counts as stopped. */
const STOPPED_FRACTION = 0.004;
/**
 * Display-only steadying of one track: bridge short gaps, average positions over a centred window, and
 * hold the last movement heading while the road user is stopped. Evidence observations are never changed.
 */
export function steadyTrack(records: readonly Observation[], times: ReadonlyMap<number, number>, diagonal: number, noise: number): ReadonlyMap<number, SteadyPoint> {
  const located = records.filter(item => item.position !== null).sort((a, b) => a.source_frame - b.source_frame);
  const raw: { frame: number; time: number; position: Point; filled: boolean; run: number }[] = [];
  let run = 0;
  located.forEach((item, offset) => {
    const before = located[offset - 1];
    if (before !== undefined && item.source_frame > before.source_frame + 1) {
      if (item.source_time - before.source_time <= MAX_FILL_SECONDS) {
        for (let frame = before.source_frame + 1; frame < item.source_frame; frame += 1) {
          const share = (frame - before.source_frame) / (item.source_frame - before.source_frame);
          raw.push({ frame, time: times.get(frame) ?? before.source_time + share * (item.source_time - before.source_time), filled: true, run,
            position: [before.position![0] + share * (item.position![0] - before.position![0]), before.position![1] + share * (item.position![1] - before.position![1])] });
        }
      } else run += 1;
    }
    raw.push({ frame: item.source_frame, time: item.source_time, position: item.position!, filled: false, run });
  });
  const smooth = raw.map((item, offset) => {
    let sx = 0; let sy = 0; let n = 0;
    for (let k = Math.max(0, offset - SMOOTH_FRAMES); k <= Math.min(raw.length - 1, offset + SMOOTH_FRAMES); k += 1) {
      if (raw[k].run !== item.run) continue;
      sx += raw[k].position[0]; sy += raw[k].position[1]; n += 1;
    }
    return { ...item, position: [sx / n, sy / n] as Point };
  });
  const threshold = Math.max(noise, diagonal * STOPPED_FRACTION);
  const headings: (number | null)[] = []; const moving: boolean[] = [];
  let start = 0;
  smooth.forEach((item, offset) => {
    while (start < offset && (smooth[start].run !== item.run || item.time - smooth[start].time > HEADING_SECONDS)) start += 1;
    const from = smooth[start];
    const dx = item.position[0] - from.position[0]; const dy = item.position[1] - from.position[1];
    const isMoving = item.time - from.time >= HEADING_SECONDS * 0.6 && Math.hypot(dx, dy) > threshold;
    moving.push(isMoving); headings.push(isMoving ? Math.atan2(dy, dx) : null);
  });
  // Hold headings only within the same uninterrupted run, in two linear passes.
  let previous: number | null = null; let previousRun = -1;
  const forward = headings.map((value, offset): number | null => {
    if (smooth[offset].run !== previousRun) previous = null;
    previousRun = smooth[offset].run; previous = value ?? previous; return previous;
  });
  let next: number | null = null; let nextRun = -1;
  const backward = [...headings].reverse().map((value, reverseOffset): number | null => {
    const offset = headings.length - reverseOffset - 1;
    if (smooth[offset].run !== nextRun) next = null;
    nextRun = smooth[offset].run; next = value ?? next; return next;
  }).reverse();
  const held = forward.map((value, offset): number | null => value ?? backward[offset]);
  return new Map(smooth.map((item, offset) => [item.frame, { position: item.position, heading: held[offset], moving: moving[offset], filled: item.filled }]));
}
export function fittedBounds(points: readonly Point[], minimumSpan: number): Box {
  if (points.length === 0) throw new Error("No located observations are available to focus.");
  const xs = points.map(point => point[0]); const ys = points.map(point => point[1]);
  const cx = (Math.min(...xs) + Math.max(...xs)) / 2; const cy = (Math.min(...ys) + Math.max(...ys)) / 2;
  const dx = Math.max(minimumSpan, (Math.max(...xs) - Math.min(...xs)) * 1.4) / 2;
  const dy = Math.max(minimumSpan, (Math.max(...ys) - Math.min(...ys)) * 1.4) / 2;
  return [cx - dx, cy - dy, cx + dx, cy + dy];
}
export function mapTransform(scene: Scene, width: number, height: number, view: View): MapTransform {
  const [x1, y1, x2, y2] = view.bounds ?? scene.bounds; const angle = scene.rotation_degrees * Math.PI / 180;
  const rotatedWidth = Math.abs(Math.cos(angle)) * (x2 - x1) + Math.abs(Math.sin(angle)) * (y2 - y1);
  const rotatedHeight = Math.abs(Math.sin(angle)) * (x2 - x1) + Math.abs(Math.cos(angle)) * (y2 - y1);
  return { scale: Math.min(Math.max(1, width - 64) / rotatedWidth, Math.max(1, height - 92) / rotatedHeight) * view.zoom, angle, center: [(x1 + x2) / 2, (y1 + y2) / 2], screenCenter: [width / 2 + view.pan[0], height / 2 + view.pan[1]] };
}
export function toScreen(point: Point, transform: MapTransform): Point {
  const x = point[0] - transform.center[0]; const y = (point[1] - transform.center[1]) * (transform.flipY === true ? -1 : 1);
  return [transform.screenCenter[0] + transform.scale * (x * Math.cos(transform.angle) - y * Math.sin(transform.angle)), transform.screenCenter[1] - transform.scale * (x * Math.sin(transform.angle) + y * Math.cos(transform.angle))];
}
export function toWorld(point: Point, transform: MapTransform): Point {
  const x = (point[0] - transform.screenCenter[0]) / transform.scale; const y = -(point[1] - transform.screenCenter[1]) / transform.scale;
  const wy = -x * Math.sin(transform.angle) + y * Math.cos(transform.angle);
  return [transform.center[0] + x * Math.cos(transform.angle) + y * Math.sin(transform.angle), transform.center[1] + wy * (transform.flipY === true ? -1 : 1)];
}
function path(ctx: CanvasRenderingContext2D, points: readonly Point[], transform: MapTransform): void {
  ctx.beginPath(); points.forEach((point: Point, index: number): void => { const p = toScreen(point, transform); if (index === 0) ctx.moveTo(...p); else ctx.lineTo(...p); });
}
function drawShape(ctx: CanvasRenderingContext2D, shape: SceneShape, transform: MapTransform): void {
  if (shape.kind === "label") { const point = toScreen(shape.points[0], transform); ctx.fillStyle = "#52605C"; ctx.font = "600 13px system-ui"; ctx.fillText(shape.label, ...point); return; }
  if (shape.kind === "crossing") { drawCrossing(ctx, shape.points.map(point => toScreen(point, transform))); return; }
  if (shape.kind === "arrow") {
    const points = shape.points.map(point => toScreen(point, transform)); const end = points[points.length - 1]; const before = points[points.length - 2]; const angle = Math.atan2(end[1] - before[1], end[0] - before[0]); const size = Math.min(14, Math.max(5, Math.hypot(end[0] - before[0], end[1] - before[1]) * 0.4));
    path(ctx, shape.points, transform); ctx.strokeStyle = "#FAF7E9"; ctx.lineWidth = size * 0.4; ctx.lineJoin = "round"; ctx.stroke();
    ctx.beginPath(); ctx.moveTo(...end); ctx.lineTo(end[0] - size * Math.cos(angle - 0.55), end[1] - size * Math.sin(angle - 0.55)); ctx.lineTo(end[0] - size * Math.cos(angle + 0.55), end[1] - size * Math.sin(angle + 0.55)); ctx.closePath(); ctx.fillStyle = "#FAF7E9"; ctx.fill(); return;
  }
  if (["island", "sidewalk", "tree", "building"].includes(shape.kind)) { drawContextShape(ctx, shape, shape.points.map(point => toScreen(point, transform))); return; }
  path(ctx, shape.points, transform);
  if (shape.kind === "surface") { ctx.closePath(); ctx.fillStyle = "#484B54"; ctx.fill(); }
  else { ctx.strokeStyle = "#F4F1E5"; ctx.lineWidth = 2; ctx.setLineDash(shape.kind === "marking" ? [12, 10] : []); ctx.stroke(); ctx.setLineDash([]); }
}
function edgeKey(a: Point, b: Point): string {
  return [a.map(value => value.toFixed(4)).join(","), b.map(value => value.toFixed(4)).join(",")].sort().join("/");
}
/** Crossing stripes follow the annotated quadrilateral, including after a scene rotation. */
function drawCrossing(ctx: CanvasRenderingContext2D, points: readonly Point[]): void {
  if (points.length < 4) return;
  const edgeLength = (a: Point, b: Point): number => Math.hypot(a[0] - b[0], a[1] - b[1]);
  const offset = edgeLength(points[0], points[1]) + edgeLength(points[2], points[3]) >= edgeLength(points[1], points[2]) + edgeLength(points[3], points[0]) ? 0 : 1;
  const a = points[offset]; const b = points[(offset + 1) % 4]; const c = points[(offset + 2) % 4]; const d = points[(offset + 3) % 4];
  const count = Math.max(2, Math.round((edgeLength(a, b) + edgeLength(d, c)) / 24));
  const mix = (start: Point, end: Point, t: number): Point => [start[0] + (end[0] - start[0]) * t, start[1] + (end[1] - start[1]) * t];
  ctx.fillStyle = "#FAF7E9";
  for (let stripe = 0; stripe < count; stripe += 1) {
    const left = (stripe + 0.12) / count; const right = (stripe + 0.68) / count;
    ctx.beginPath(); ctx.moveTo(...mix(a, b, left)); ctx.lineTo(...mix(a, b, right)); ctx.lineTo(...mix(d, c, right)); ctx.lineTo(...mix(d, c, left)); ctx.closePath(); ctx.fill();
  }
}
function drawRoad(ctx: CanvasRenderingContext2D, scene: Scene, transform: MapTransform, features: boolean): void {
  const surfaces = scene.shapes.filter(shape => shape.kind === "surface");
  for (const shape of scene.shapes.filter(shape => shape.kind === "sidewalk")) drawShape(ctx, shape, transform);
  // Shared polygon edges are construction seams, not physical curbs.
  const edges = new Map<string, { readonly points: readonly [Point, Point]; readonly count: number }>();
  for (const shape of surfaces) for (let index = 0; index < shape.points.length; index += 1) {
    const a = shape.points[index]; const b = shape.points[(index + 1) % shape.points.length]; const key = edgeKey(a, b);
    edges.set(key, { points: [a, b], count: (edges.get(key)?.count ?? 0) + 1 });
  }
  ctx.save(); ctx.lineJoin = "round"; ctx.lineCap = "round";
  for (const edge of edges.values()) {
    if (edge.count !== 1) continue;
    path(ctx, edge.points, transform); ctx.strokeStyle = "#B9BDA9"; ctx.lineWidth = 14; ctx.stroke();
    ctx.strokeStyle = "#EEEEDB"; ctx.lineWidth = 10; ctx.stroke();
  }
  ctx.beginPath();
  for (const shape of surfaces) {
    shape.points.forEach((point, index): void => { const p = toScreen(point, transform); if (index === 0) ctx.moveTo(...p); else ctx.lineTo(...p); }); ctx.closePath();
  }
  ctx.fillStyle = "#484B54"; ctx.fill(); ctx.restore();
  for (const feature of scene.references) {
    if (feature.kind === "road_surface") continue;
    if (feature.kind === "crossing") { drawCrossing(ctx, feature.points.map(point => toScreen(point, transform))); continue; }
    if (feature.kind === "stop_line") { path(ctx, feature.points, transform); ctx.strokeStyle = "#FFF8E8"; ctx.lineWidth = 4; ctx.stroke(); continue; }
    if (!features) continue;
    path(ctx, feature.points, transform); ctx.closePath(); ctx.strokeStyle = feature.kind === "validity_zone" ? "#D69532" : "#167E9A"; ctx.lineWidth = 1.5; ctx.setLineDash([4, 5]); ctx.stroke(); ctx.setLineDash([]);
  }
  for (const shape of scene.shapes.filter(shape => shape.kind !== "surface" && shape.kind !== "sidewalk" && shape.kind !== "tree" && shape.kind !== "label")) drawShape(ctx, shape, transform);
  for (const shape of scene.shapes.filter(shape => shape.kind === "tree" || shape.kind === "label")) drawShape(ctx, shape, transform);
}
function drawTrails(ctx: CanvasRenderingContext2D, index: BundleIndex, frame: number, time: number, transform: MapTransform, selected: number | null, trail: number | null): void {
  for (const [id, points] of index.steady) {
    const records = index.byTrack.get(id) ?? [];
    const first = records.find(item => item.source_frame <= frame && (trail === null || item.source_time >= time - trail));
    if (first === undefined) continue;
    ctx.globalAlpha = selected === null || selected === id ? 0.7 : 0.14; ctx.strokeStyle = trackColor(id); ctx.lineWidth = selected === id ? 4 : 2.5; ctx.lineCap = "round";
    let previous: { frame: number; point: SteadyPoint } | null = null;
    for (let at = first.source_frame; at <= frame; at += 1) {
      const point = points.get(at);
      if (point === undefined) { previous = null; continue; }
      if (previous !== null && previous.frame === at - 1 && !index.qualityFlags.get(`${at}:${id}`)?.includes("abrupt_box_change")) {
        ctx.setLineDash(point.filled || previous.point.filled ? [4, 6] : []);
        path(ctx, [previous.point.position, point.position], transform); ctx.stroke();
      }
      previous = { frame: at, point };
    }
  }
  ctx.setLineDash([]); ctx.globalAlpha = 1; ctx.lineCap = "butt";
}
interface Direction { readonly angle: number | null; readonly moving: boolean; }
export function heading(records: readonly Observation[], frame: number, transform: MapTransform, noise: number): Direction {
  const current = records.find(item => item.source_frame === frame);
  if (!current || current.position === null) return {angle:null, moving:false};
  const recent: Observation[] = [];
  for (let i = records.indexOf(current); i >= 0; i -= 1) {
    const item = records[i];
    if (item.position === null || current.source_time - item.source_time > 0.6 || (recent.length > 0 && recent[recent.length - 1].source_frame !== item.source_frame + 1)) break;
    recent.push(item);
  }
  if (recent.length < 4) return {angle:null, moving:false};
  const half = Math.floor(recent.length / 2);
  const mean = (items: readonly Observation[]): Point => [items.reduce((n, item) => n + item.position![0], 0) / items.length, items.reduce((n, item) => n + item.position![1], 0) / items.length];
  const end = mean(recent.slice(0, half)); const start = mean(recent.slice(-half));
  const residual = Math.sqrt(recent.slice(0, half).reduce((sum, item) => sum + (item.position![0] - end[0]) ** 2 + (item.position![1] - end[1]) ** 2, 0) / half);
  if (Math.hypot(end[0] - start[0], end[1] - start[1]) <= Math.max(noise, residual)) return {angle:null, moving:false};
  const a = toScreen(start, transform); const b = toScreen(end, transform);
  return {angle:Math.atan2(b[1] - a[1], b[0] - a[0]), moving:true};
}
const CLASS_DIMENSIONS: Readonly<Record<Observation["class_name"], Point>> = {
  car:[1.8,4.5], truck:[2.5,8], bus:[2.5,12], motorcycle:[0.8,2.2], bicycle:[0.6,1.8], person:[0.6,0.6],
};
/** Symbolic screen sizes (length, width in px) used when the scene scale is not verified. */
const SYMBOL_SIZE: Readonly<Record<Observation["class_name"], Point>> = {
  car:[38,18], truck:[62,21], bus:[72,22], motorcycle:[22,9], bicycle:[20,8], person:[12,12],
};
function shade(hex: string, amount: number): string {
  const value = parseInt(hex.slice(1, 7), 16);
  const channel = (shift: number): number => Math.max(0, Math.min(255, Math.round(((value >> shift) & 255) * (1 + amount))));
  return `rgb(${channel(16)},${channel(8)},${channel(0)})`;
}
function screenHeading(point: Point, heading: number | null, transform: MapTransform): number | null {
  if (heading === null) return null;
  const a = toScreen(point, transform); const step = 1 / transform.scale;
  const b = toScreen([point[0] + Math.cos(heading) * step, point[1] + Math.sin(heading) * step], transform);
  return Math.atan2(b[1] - a[1], b[0] - a[0]);
}
/** Draw the same vector symbols in interactive replay and exported images. */
function roadUser(ctx: CanvasRenderingContext2D, kind: Observation["class_name"], id: number, at: Point, angle: number | null, size: Point, selected: boolean, filled: boolean, axisOnly: boolean): void {
  drawVehicle(ctx, { kind, color: trackColor(id), position: at, angle, size, selected, interpolated: filled, axisOnly });
}
function label(ctx: CanvasRenderingContext2D, text: string, point: Point, used: readonly (readonly [number, number, number, number])[], width: number, height: number): readonly [number, number, number, number] {
  ctx.font = "600 12px system-ui"; const w = ctx.measureText(text).width + 14;
  const candidates: readonly Point[] = [
    [point[0] + 17, point[1] - 14], [point[0] - w - 17, point[1] - 14], [point[0] + 17, point[1] + 14],
    ...[42, 70, 98, 126, 154].flatMap((distance: number): readonly Point[] => [
      [point[0] - w / 2, point[1] - distance], [point[0] - w / 2, point[1] + distance],
      [point[0] + distance, point[1] - 14], [point[0] - w - distance, point[1] - 14],
      [point[0] + distance, point[1] - distance], [point[0] - w - distance, point[1] - distance],
      [point[0] + distance, point[1] + distance], [point[0] - w - distance, point[1] + distance],
    ]),
  ];
  const rectangles = candidates.map((p: Point): readonly [number, number, number, number] => [Math.max(5, Math.min(width - w - 5, p[0])), Math.max(5, Math.min(height - 25, p[1])), w, 23]);
  const chosen = rectangles.find((r): boolean => used.every((u): boolean => r[0] + r[2] < u[0] || r[0] > u[0] + u[2] || r[1] + r[3] < u[1] || r[1] > u[1] + u[3])) ?? rectangles[0];
  if (Math.hypot(chosen[0] + w / 2 - point[0], chosen[1] + 11 - point[1]) > 42) {
    ctx.strokeStyle = "#65716C"; ctx.lineWidth = 1; ctx.beginPath(); ctx.moveTo(...point); ctx.lineTo(chosen[0] + w / 2, chosen[1] + 11); ctx.stroke();
  }
  ctx.fillStyle = "#FFFDF3ED"; ctx.beginPath(); ctx.roundRect(...chosen, 6); ctx.fill(); ctx.fillStyle = "#233A43"; ctx.fillText(text, chosen[0] + 7, chosen[1] + 16); return chosen;
}
function drawDemoLandscape(ctx: CanvasRenderingContext2D, scene: Scene, transform: MapTransform): void {
  const road = new Path2D();
  for (const shape of scene.shapes.filter((shape: SceneShape): boolean => shape.kind === "surface")) {
    shape.points.forEach((point: Point, index: number): void => { const p = toScreen(point, transform); if (index === 0) road.moveTo(...p); else road.lineTo(...p); }); road.closePath();
  }
  const [x1, y1, x2, y2] = scene.bounds;
  ctx.save(); ctx.lineWidth = 42;
  for (let x = x1 + 3; x < x2; x += 5.5) for (let y = y1 + 3; y < y2; y += 5.5) {
    const p = toScreen([x + Math.sin(x * 2 + y) * 1.4, y + Math.cos(y * 2 + x) * 1.4], transform);
    if (ctx.isPointInPath(road, ...p) || ctx.isPointInStroke(road, ...p)) continue;
    const radius = Math.min(25, (2.5 + Math.sin(x + y) * 0.4) * transform.scale);
    ctx.shadowColor = "#29372245"; ctx.shadowBlur = 3; ctx.shadowOffsetX = 4; ctx.shadowOffsetY = 6;
    ctx.fillStyle = "#678B37"; ctx.beginPath(); ctx.arc(...p, radius, 0, Math.PI * 2); ctx.fill();
    ctx.shadowBlur = 0; ctx.shadowOffsetX = 0; ctx.shadowOffsetY = 0;
    for (let leaf = 0; leaf < 5; leaf += 1) {
      const angle = leaf * Math.PI * 2 / 5; ctx.fillStyle = leaf % 2 === 0 ? "#BCD655" : "#9EBE45";
      ctx.beginPath(); ctx.arc(p[0] + Math.cos(angle) * radius * 0.4, p[1] + Math.sin(angle) * radius * 0.4, radius * 0.57, 0, Math.PI * 2); ctx.fill();
    }
  }
  ctx.restore();
}
const TILT_ROTATION = -30 * Math.PI / 180;
const TILT_SQUASH = 0.58;
/** Symbolic block heights in px for the tilted view. */
const BLOCK_HEIGHT: Readonly<Record<Observation["class_name"], number>> = { car: 0.62, truck: 1.1, bus: 1.1, motorcycle: 0.75, bicycle: 0.7, person: 1.6 };
/** Symbol length and width relative to the scene's typical car box width (display only). */
const RELATIVE_SIZE: Readonly<Record<Observation["class_name"], Point>> = { car: [2.5, 1], truck: [4.4, 1.4], bus: [6.6, 1.4], motorcycle: [1.2, 0.44], bicycle: [1, 0.33], person: [0.55, 0.55] };
function makeTilt(width: number, height: number): Tilt {
  const c = Math.cos(TILT_ROTATION); const s = Math.sin(TILT_ROTATION);
  return { center: [width / 2, height / 2], matrix: [c, -s, TILT_SQUASH * s, TILT_SQUASH * c] };
}
export function tiltPoint(point: Point, tilt: Tilt | null): Point {
  if (tilt === null) return point;
  const [a, b, c, d] = tilt.matrix; const x = point[0] - tilt.center[0]; const y = point[1] - tilt.center[1];
  return [tilt.center[0] + a * x + b * y, tilt.center[1] + c * x + d * y];
}
export function untiltPoint(point: Point, tilt: Tilt | null): Point {
  if (tilt === null) return point;
  const [a, b, c, d] = tilt.matrix; const det = a * d - b * c; const x = point[0] - tilt.center[0]; const y = point[1] - tilt.center[1];
  return [tilt.center[0] + (d * x - b * y) / det, tilt.center[1] + (-c * x + a * y) / det];
}
/** Pan offsets are applied in flat map space; convert a screen drag into that space. */
export function untiltVector(vector: Point, tilt: Tilt | null): Point {
  if (tilt === null) return vector;
  const [a, b, c, d] = tilt.matrix; const det = a * d - b * c;
  return [(d * vector[0] - b * vector[1]) / det, (-c * vector[0] + a * vector[1]) / det];
}
export function worldToScreen(point: Point, result: MapResult): Point { return tiltPoint(toScreen(point, result.transform), result.tilt); }
export function screenToWorld(point: Point, result: MapResult): Point { return toWorld(untiltPoint(point, result.tilt), result.transform); }
function drawGround(ctx: CanvasRenderingContext2D, ground: Ground, transform: MapTransform): void {
  const [x1, y1, x2, y2] = ground.bounds;
  const origin = toScreen([x1, y1], transform); const across = toScreen([x2, y1], transform); const down = toScreen([x1, y2], transform);
  ctx.save();
  ctx.transform((across[0] - origin[0]) / ground.width, (across[1] - origin[1]) / ground.width, (down[0] - origin[0]) / ground.height, (down[1] - origin[1]) / ground.height, origin[0], origin[1]);
  ctx.globalAlpha = 0.92; ctx.imageSmoothingQuality = "high"; ctx.drawImage(ground.image, 0, 0); ctx.restore();
}
/** A road user as a raised block in the tilted view; symbolic size, hollow for a bridged gap. */
function roadBlock(ctx: CanvasRenderingContext2D, kind: Observation["class_name"], id: number, flat: Point, angle: number | null, size: Point, selected: boolean, filled: boolean, tilt: Tilt): Point {
  const color = trackColor(id); const lift = Math.max(5, BLOCK_HEIGHT[kind] * size[1] * (kind === "person" ? 3 : 1));
  const base = tiltPoint(flat, tilt);
  if (kind === "person") {
    ctx.strokeStyle = shade(color, -0.4); ctx.lineWidth = 3; ctx.beginPath(); ctx.moveTo(...base); ctx.lineTo(base[0], base[1] - lift); ctx.stroke();
    ctx.fillStyle = filled ? "#FFFDF7" : color; ctx.beginPath(); ctx.arc(base[0], base[1] - lift, 4, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
    return [base[0], base[1] - lift - 4];
  }
  const heading = angle ?? 0; const cos = Math.cos(heading); const sin = Math.sin(heading);
  const footprint = (length: number, width: number, shift: number): Point[] => [[1, 1], [1, -1], [-1, -1], [-1, 1]].map(([u, v]): Point =>
    tiltPoint([flat[0] + (u * length / 2 + shift) * cos - v * width / 2 * sin, flat[1] + (u * length / 2 + shift) * sin + v * width / 2 * cos], tilt));
  const raise = (points: readonly Point[], by: number): Point[] => points.map((p): Point => [p[0], p[1] - by]);
  const polygon = (points: readonly Point[]): void => { ctx.beginPath(); points.forEach((p, i) => (i === 0 ? ctx.moveTo(...p) : ctx.lineTo(...p))); ctx.closePath(); };
  const prism = (floor: readonly Point[], bottom: number, top: number, side: string, roof: string): void => {
    const low = raise(floor, bottom); const high = raise(floor, top);
    const faces = [0, 1, 2, 3].map(i => { const j = (i + 1) % 4; return { quad: [low[i], low[j], high[j], high[i]], depth: (low[i][1] + low[j][1]) / 2 }; }).sort((a, b) => a.depth - b.depth);
    for (const face of faces) { polygon(face.quad); ctx.fillStyle = side; ctx.fill(); ctx.stroke(); }
    polygon(high); ctx.fillStyle = roof; ctx.fill(); ctx.stroke();
  };
  const [length, width] = size;
  const floor = footprint(length, width, 0);
  if (selected) { ctx.fillStyle = `${color}55`; polygon(footprint(length * 1.5, width * 2.2, 0)); ctx.fill(); }
  if (filled) {
    ctx.setLineDash([3, 3]); ctx.strokeStyle = shade(color, -0.3); ctx.lineWidth = 1.2; ctx.fillStyle = "#FFFDF780";
    prism(floor, 0, lift * 0.6, "#FFFDF760", "#FFFDF7A0"); ctx.setLineDash([]);
    return [base[0], base[1] - lift];
  }
  ctx.fillStyle = "#14202640"; polygon(floor.map((p): Point => [p[0] + 3, p[1] + 2])); ctx.fill();
  ctx.strokeStyle = selected ? "#0F2A35" : shade(color, -0.5); ctx.lineWidth = selected ? 1.6 : 0.8; ctx.lineJoin = "round";
  if (kind === "car" || kind === "motorcycle" || kind === "bicycle") {
    prism(floor, 0, lift * 0.55, shade(color, -0.25), color);
    if (kind === "car") prism(footprint(length * 0.5, width * 0.82, -length * 0.04), lift * 0.55, lift, "#2A4652", shade(color, 0.18));
  } else {
    const cab = length * 0.22;
    prism(footprint(length - cab, width, -cab / 2), 0, lift, shade(color, -0.25), color);
    prism(footprint(cab * 0.9, width * 0.95, length / 2 - cab / 2), 0, lift * (kind === "bus" ? 1 : 0.75), "#2A4652", shade(color, 0.15));
  }
  if (angle !== null) {
    const front = footprint(length, width, 0); const lights = raise([front[0], front[1]], lift * 0.3);
    ctx.fillStyle = "#FFF3B0"; for (const light of lights) { ctx.beginPath(); ctx.arc(...light, 1.6, 0, Math.PI * 2); ctx.fill(); }
  }
  return [base[0], base[1] - lift];
}
const EVENT_NAMES: Readonly<Record<string, string>> = { collision_candidate: "Possible collision", near_miss_candidate: "Possible near miss" };
export function eventName(event: IncidentEvent): string { return EVENT_NAMES[event.event_type] ?? event.event_type.replaceAll("_", " "); }
/** Road users drawn in incident focus: the proposal's tracks plus any within `radius` scene units of them at `frame`. */
export function incidentNeighbours(index: BundleIndex, event: IncidentEvent, frame: number, radius: number): ReadonlySet<number> {
  const involved = event.track_ids.flatMap(id => { const point = index.steady.get(id)?.get(frame); return point === undefined ? [] : [point.position]; });
  if (event.location !== null) involved.push(event.location);
  const near = new Set<number>();
  for (const [id, points] of index.steady) {
    if (event.track_ids.includes(id)) continue;
    const point = points.get(frame);
    if (point !== undefined && involved.some(p => Math.hypot(p[0] - point.position[0], p[1] - point.position[1]) <= radius)) near.add(id);
  }
  return near;
}
function incidentWindow(bundle: Bundle, event: IncidentEvent): readonly [number, number] {
  const start = bundle.source_frames[event.start_frame]; const end = bundle.source_frames[event.end_frame];
  if (start === undefined || end === undefined) throw new Error(`Incident ${event.event_id} references frames outside this source video.`);
  return [start.source_time - 1, end.source_time + 1];
}
/** Scene-unit box around the involved road users, using actual source timestamps around the proposal. */
export function incidentBounds(bundle: Bundle, index: BundleIndex, event: IncidentEvent, minimumSpan: number): Box {
  const [from, to] = incidentWindow(bundle, event);
  const points = event.track_ids.flatMap(id => [...(index.steady.get(id) ?? new Map<number, SteadyPoint>())].filter(([frame]) => bundle.source_frames[frame].source_time >= from && bundle.source_frames[frame].source_time <= to).map(([, point]) => point.position));
  if (event.location !== null) points.push(event.location);
  return fittedBounds(points, minimumSpan);
}
/** Source-pixel crop around the involved road users over the same source-time window. */
export function incidentCrop(bundle: Bundle, index: BundleIndex, event: IncidentEvent, aspect: number): Box | null {
  const [from, to] = incidentWindow(bundle, event);
  const boxes = event.track_ids.flatMap(id => (index.byTrack.get(id) ?? []).filter(item => item.bbox !== null && item.source_time >= from && item.source_time <= to).map(item => item.bbox!));
  if (boxes.length === 0) return null;
  const W = bundle.manifest.source_width; const H = bundle.manifest.source_height;
  const x1 = Math.min(...boxes.map(b => b[0])); const y1 = Math.min(...boxes.map(b => b[1])); const x2 = Math.max(...boxes.map(b => b[2])); const y2 = Math.max(...boxes.map(b => b[3]));
  let w = Math.max((x2 - x1) * 1.8, W * 0.3); let h = Math.max((y2 - y1) * 1.8, H * 0.3);
  if (w / h > aspect) h = w / aspect; else w = h * aspect;
  w = Math.min(w, W); h = Math.min(h, H);
  const cx = Math.min(W - w / 2, Math.max(w / 2, (x1 + x2) / 2)); const cy = Math.min(H - h / 2, Math.max(h / 2, (y1 + y2) / 2));
  return [cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2];
}
function drawContact(ctx: CanvasRenderingContext2D, event: IncidentEvent, frame: number, transform: MapTransform): void {
  if (event.location === null) return;
  const p = toScreen(event.location, transform); const active = frame >= event.start_frame && frame <= event.end_frame;
  ctx.strokeStyle = "#C2412D"; ctx.fillStyle = active ? "#C2412D33" : "#C2412D14"; ctx.lineWidth = active ? 3 : 2; ctx.setLineDash(active ? [] : [5, 4]);
  ctx.beginPath(); ctx.arc(...p, active ? 26 : 20, 0, Math.PI * 2); ctx.fill(); ctx.stroke(); ctx.setLineDash([]);
  if (active) for (let i = 0; i < 8; i += 1) { const a = i * Math.PI / 4; ctx.beginPath(); ctx.moveTo(p[0] + Math.cos(a) * 30, p[1] + Math.sin(a) * 30); ctx.lineTo(p[0] + Math.cos(a) * 40, p[1] + Math.sin(a) * 40); ctx.stroke(); }
}
export function renderMap(ctx: CanvasRenderingContext2D, bundle: Bundle, index: BundleIndex, sourceFrame: number, scene: Scene, view: View, options: DrawOptions, selected: number | null, ground: Ground | null = null, incident: IncidentFocus | null = null): MapResult {
  const ratio = ctx.getTransform().a; const width = ctx.canvas.width / ratio; const height = ctx.canvas.height / ratio;
  // Without a perspective calibration the scene is the camera image plane: keep its y axis pointing down.
  const imagePlane = bundle.presentation?.coordinate_space === "image_plane";
  const flatTransform: MapTransform = { ...mapTransform(scene, width, height, view), flipY: imagePlane };
  const tilt = options.tilt && !imagePlane ? makeTilt(width, height) : null;
  const transform: MapTransform = tilt === null ? flatTransform : { ...flatTransform, scale: flatTransform.scale * 1.3 };
  // Tilting a camera image is not a top-down view, so only a rectified photo is shown in the tilted view.
  const photo = options.photo && ground !== null && (tilt === null || ground.rectified) ? ground : null;
  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = bundle.manifest.case_id.startsWith("demo-") ? "#ABC661" : imagePlane ? "#ECEEE9" : "#DDE6CA"; ctx.fillRect(0, 0, width, height);
  ctx.save();
  if (tilt !== null) { const [a, b, c, d] = tilt.matrix; ctx.transform(a, c, b, d, tilt.center[0] - a * tilt.center[0] - b * tilt.center[1], tilt.center[1] - c * tilt.center[0] - d * tilt.center[1]); }
  if (bundle.manifest.case_id.startsWith("demo-")) drawDemoLandscape(ctx, scene, transform);
  if (photo !== null) drawGround(ctx, photo, transform);
  else drawRoad(ctx, scene, transform, options.features);
  const sourceTime = bundle.source_frames[sourceFrame].source_time;
  if (incident !== null) { drawContact(ctx, incident.event, sourceFrame, transform); if (options.paths) drawTrails(ctx, displayIndex(index, incident.event.track_ids), sourceFrame, sourceTime, transform, selected, options.trailSeconds); }
  else if (options.paths) drawTrails(ctx, index, sourceFrame, sourceTime, transform, selected, options.trailSeconds);
  if (options.markers) for (const marker of bundle.markers.markers) {
    if (marker.position === null || marker.source_frame > sourceFrame) continue;
    const p = toScreen(marker.position, transform); ctx.fillStyle = "#B34E3E"; ctx.beginPath(); ctx.arc(...p, 7, 0, Math.PI * 2); ctx.fill(); ctx.strokeStyle = "#FFF"; ctx.lineWidth = 2; ctx.stroke();
  }
  ctx.restore();
  const hits: Hit[] = []; const labels: (readonly [number, number, number, number])[] = [];
  const kinds = new Map((index.byFrame.get(sourceFrame) ?? []).map(item => [item.track_id, item]));
  const present = [...index.steady].flatMap(([id, points]) => { const point = points.get(sourceFrame); return point === undefined ? [] : [{ id, point, screen: tiltPoint(toScreen(point.position, transform), tilt) }]; })
    .sort((a, b) => (tilt !== null ? a.screen[1] - b.screen[1] : Number(a.id === selected) - Number(b.id === selected) || a.point.position[1] - b.point.position[1]));
  for (const { id, point, screen } of present) {
    const kind = kinds.get(id)?.class_name ?? index.byTrack.get(id)?.[0]?.class_name ?? "car";
    const flags = index.qualityFlags.get(`${sourceFrame}:${id}`);
    const edge = screen[0] < 0 || screen[0] > width || screen[1] < 0 || screen[1] > height;
    if (edge) continue;
    const displayed: Point = screen;
    ctx.globalAlpha = incident?.faded.has(id) ? 0.35 : selected === null || id === selected ? 1 : 0.22;
    const verifiedScale = bundle.quality?.scale_verified === true && !flags?.some(flag => flag === "outside_validity_area" || flag === "validity_area_unassessed");
    const typical = bundle.presentation?.vehicle_width ?? null;
    const size: Point = verifiedScale ? [CLASS_DIMENSIONS[kind][1] * transform.scale, CLASS_DIMENSIONS[kind][0] * transform.scale]
      : typical !== null ? [RELATIVE_SIZE[kind][0] * typical * transform.scale, RELATIVE_SIZE[kind][1] * typical * transform.scale] : SYMBOL_SIZE[kind];
    const flat = toScreen(point.position, transform);
    let anchor = displayed;
    if (edge) { ctx.fillStyle = trackColor(id); ctx.beginPath(); ctx.arc(...displayed, 6, 0, Math.PI * 2); ctx.fill(); }
    else if (tilt !== null) anchor = roadBlock(ctx, kind, id, flat, point.heading === null ? null : screenHeading(point.position, point.heading, transform), size, id === selected, point.filled, tilt);
    else roadUser(ctx, kind, id, displayed, screenHeading(point.position, point.heading, transform), size, id === selected, point.filled, point.axisOnly === true);
    if (flags?.some(flag => ["abrupt_box_change", "low_detection_confidence", "short_track"].includes(flag))) { ctx.strokeStyle = "#B87813"; ctx.lineWidth = 1.5; ctx.setLineDash([2,3]); ctx.beginPath(); ctx.arc(...displayed, size[0] * 0.6, 0, Math.PI * 2); ctx.stroke(); ctx.setLineDash([]); }
    if (kinds.get(id)?.provenance === "reviewer" || kinds.get(id)?.state === "manual") { ctx.fillStyle = trackColor(id); ctx.font = "bold 9px system-ui"; ctx.fillText("R", displayed[0] + 10, displayed[1] + 12); }
    hits.push({ trackId: id, point: anchor });
  }
  if (options.labels) for (const hit of hits) {
    if (incident?.faded.has(hit.trackId)) continue;
    ctx.globalAlpha = selected === null || hit.trackId === selected ? 1 : 0.22;
    const edge = hit.point[0] === 20 || hit.point[0] === width - 20 || hit.point[1] === 25 || hit.point[1] === height - 55;
    labels.push(label(ctx, `#${hit.trackId}${edge ? " ↗" : ""}`, hit.point, labels, width, height));
  }
  ctx.globalAlpha = 1;
  if (incident !== null && incident.event.location !== null) {
    const p = tiltPoint(toScreen(incident.event.location, transform), tilt); const active = sourceFrame >= incident.event.start_frame && sourceFrame <= incident.event.end_frame;
    const text = `${eventName(incident.event)} · frame ${incident.event.peak_frame} · proposal`;
    ctx.font = "600 12px system-ui"; const w = ctx.measureText(text).width + 16; const x = Math.max(8, Math.min(width - w - 8, p[0] - w / 2)); const y = Math.min(height - 80, p[1] + (active ? 46 : 30));
    ctx.fillStyle = active ? "#C2412D" : "#FFFFFFE8"; ctx.beginPath(); ctx.roundRect(x, y, w, 22, 6); ctx.fill(); ctx.fillStyle = active ? "#FFF" : "#9A3324"; ctx.fillText(text, x + 8, y + 15);
  }
  ctx.fillStyle = "#596461"; ctx.font = "12px system-ui";
  const geometry = imagePlane ? "IMAGE COORDINATES · ROAD LAYOUT REQUIRED" : bundle.quality?.scale_verified === true ? "MEASURED ROAD PLANE · ILLUSTRATIVE VEHICLES" : "INFERRED ROAD PLANE · UNMEASURED";
  const extras = [incident === null ? null : "INCIDENT FOCUS", photo === null ? null : photo.rectified ? "ROAD PHOTO, INFERRED TOP-DOWN" : "CAMERA IMAGE PLANE, NOT TOP-DOWN", tilt === null ? null : "TILTED VIEW", options.smoothed ? "SMOOTHED DISPLAY" : "SOURCE-FRAME POSITIONS"].filter(Boolean).join(" · ");
  const caption = geometry;
  ctx.fillStyle = "#FCFDF3ED"; ctx.beginPath(); ctx.roundRect(10, 9, Math.min(width - 20, ctx.measureText(caption).width + 22), 26, 8); ctx.fill(); ctx.fillStyle = "#46544A";
  ctx.fillText(caption, 20, 25, Math.max(1, width - 40));
  ctx.fillStyle = "#526453"; ctx.font = "10px system-ui"; ctx.fillText(extras, 20, height - 12, Math.max(1, width - 40));
  if (scene.mode === "metric" && bundle.quality?.scale_verified === true && tilt === null) {
    const length = 100 / transform.scale; const power = 10 ** Math.floor(Math.log10(length)); const nice = Math.max(power, Math.floor(length / power) * power);
    ctx.strokeStyle = "#596461"; ctx.lineWidth = 2; ctx.beginPath(); ctx.moveTo(22, height - 25); ctx.lineTo(22 + nice * transform.scale, height - 25); ctx.stroke(); ctx.fillText(`${Number(nice.toPrecision(2))} m`, 22, height - 34);
  }
  return { transform, hits, tilt };
}
function imageSize(image: CanvasImageSource): Point {
  if ("videoWidth" in image) return [image.videoWidth, image.videoHeight];
  if ("naturalWidth" in image) return [image.naturalWidth, image.naturalHeight];
  if ("displayWidth" in image) return [image.displayWidth, image.displayHeight];
  if ("width" in image && typeof image.width === "number" && typeof image.height === "number") return [image.width, image.height];
  throw new Error("The evidence image does not expose numeric pixel dimensions.");
}
export function renderCamera(ctx: CanvasRenderingContext2D, image: CanvasImageSource, bundle: Bundle, index: BundleIndex, sourceFrame: number, selected: number | null, crop: Box | null = null, incident: IncidentFocus | null = null, crash: CrashIdentityIndex | null = null): readonly Hit[] {
  const ratio = ctx.getTransform().a; const width = ctx.canvas.width / ratio; const height = ctx.canvas.height / ratio;
  // With a crop the panel shows that source-pixel region enlarged; boxes and hits use the same mapping.
  const [cx, cy] = crop === null ? [0, 0] : [crop[0], crop[1]];
  const sourceWidth = crop === null ? bundle.manifest.source_width : crop[2] - crop[0]; const sourceHeight = crop === null ? bundle.manifest.source_height : crop[3] - crop[1];
  const scale = Math.min(width / sourceWidth, height / sourceHeight); const left = (width - sourceWidth * scale) / 2 - cx * scale; const top = (height - sourceHeight * scale) / 2 - cy * scale;
  const frameLeft = left + cx * scale; const frameTop = top + cy * scale;
  const [imageWidth, imageHeight] = imageSize(image);
  const pixelX = imageWidth / bundle.manifest.source_width; const pixelY = imageHeight / bundle.manifest.source_height;
  ctx.fillStyle = "#17232D"; ctx.fillRect(0, 0, width, height); ctx.drawImage(image, cx * pixelX, cy * pixelY, sourceWidth * pixelX, sourceHeight * pixelY, frameLeft, frameTop, sourceWidth * scale, sourceHeight * scale);
  ctx.save(); ctx.beginPath(); ctx.rect(frameLeft, frameTop, sourceWidth * scale, sourceHeight * scale); ctx.clip();
  const involved = new Set(incident?.event.track_ids ?? []);
  const toCanvas = (x: number, y: number): Point => [left + x * scale, top + y * scale];
  if (incident !== null) {
    // Spotlight: dim the footage except around the proposal's road users in this frame.
    ctx.beginPath(); ctx.rect(frameLeft, frameTop, sourceWidth * scale, sourceHeight * scale);
    for (const item of index.byFrame.get(sourceFrame) ?? []) {
      if (item.bbox === null || !involved.has(item.track_id)) continue;
      const [a, b] = toCanvas(item.bbox[0], item.bbox[1]); const [c, d] = toCanvas(item.bbox[2], item.bbox[3]); const pad = 14;
      ctx.roundRect(a - pad, b - pad, c - a + 2 * pad, d - b + 2 * pad, 10);
    }
    ctx.fillStyle = "rgba(12, 20, 28, 0.5)"; ctx.fill("evenodd");
    // Draw only source-observed history and break the path at every unavailable frame.
    ctx.lineCap = "round"; ctx.lineJoin = "round";
    for (const id of involved) {
      const records = (index.byTrack.get(id) ?? []).filter(item => item.bbox !== null && item.source_frame <= sourceFrame && item.source_time >= bundle.source_frames[sourceFrame].source_time - 3);
      for (let at = 1; at < records.length; at += 1) {
        const before = records[at - 1]; const after = records[at];
        if (after.source_frame !== before.source_frame + 1) continue;
        const start = toCanvas((before.bbox![0] + before.bbox![2]) / 2, before.bbox![3]); const end = toCanvas((after.bbox![0] + after.bbox![2]) / 2, after.bbox![3]);
        ctx.setLineDash(before.state === "interpolated" || after.state === "interpolated" ? [4, 5] : []);
        ctx.beginPath(); ctx.moveTo(...start); ctx.lineTo(...end); ctx.strokeStyle = "#FFFFFF90"; ctx.lineWidth = 5; ctx.stroke(); ctx.strokeStyle = trackColor(id); ctx.lineWidth = 2.5; ctx.stroke();
      }
    }
    ctx.setLineDash([]); ctx.globalAlpha = 1; ctx.lineCap = "butt"; ctx.lineJoin = "miter";
    // Closest approach in the image: a line between the proposal's road users' footpoints at its peak frame.
    const event = incident.event;
    const atPeak = (index.byTrack.get(event.track_ids[0]) ?? []).length ? event.track_ids.map(id => (index.byTrack.get(id) ?? []).find(item => item.source_frame === event.peak_frame && item.bbox !== null)) : [];
    if (atPeak.length > 1 && atPeak.every(item => item !== undefined)) {
      const ends = atPeak.map(item => toCanvas((item!.bbox![0] + item!.bbox![2]) / 2, item!.bbox![3]));
      const q: Point = [ends.reduce((a, e) => a + e[0], 0) / ends.length, Math.max(...ends.map(e => e[1]))];
      const active = sourceFrame >= event.start_frame && sourceFrame <= event.end_frame;
      ctx.strokeStyle = "#FF5A43"; ctx.lineWidth = active ? 3.5 : 2.5; ctx.setLineDash([6, 5]); ctx.beginPath(); ends.forEach((e, i) => { if (i === 0) ctx.moveTo(...e); else ctx.lineTo(...e); }); ctx.stroke(); ctx.setLineDash([]);
      ctx.fillStyle = "#FF5A43"; for (const e of ends) { ctx.beginPath(); ctx.arc(...e, active ? 6 : 4.5, 0, Math.PI * 2); ctx.fill(); }
      const text = `${eventName(event)} · closest at frame ${event.peak_frame} · proposal`; ctx.font = "600 12px system-ui"; const w = ctx.measureText(text).width + 16;
      const bx = Math.max(frameLeft + 6, Math.min(frameLeft + sourceWidth * scale - w - 6, q[0] - w / 2)); const by = Math.min(frameTop + sourceHeight * scale - 60, q[1] + 16);
      ctx.fillStyle = active ? "#C2412D" : "#FFFFFFEE"; ctx.beginPath(); ctx.roundRect(bx, by, w, 22, 6); ctx.fill(); ctx.fillStyle = active ? "#FFF" : "#9A3324"; ctx.fillText(text, bx + 8, by + 15);
    }
  }
  const hits: Hit[] = [];
  for (const item of index.byFrame.get(sourceFrame) ?? []) {
    if (item.bbox === null) continue;
    if (incident !== null && !involved.has(item.track_id)) continue;
    const [x1, y1, x2, y2] = item.bbox; const x = left + x1 * scale; const y = top + y1 * scale;
    ctx.globalAlpha = incident?.faded.has(item.track_id) ? 0.3 : selected === null || selected === item.track_id ? 1 : 0.25; ctx.strokeStyle = trackColor(item.track_id); ctx.lineWidth = selected === item.track_id ? 3 : 2; ctx.setLineDash(item.state === "interpolated" ? [5, 5] : []);
    ctx.strokeRect(x, y, (x2 - x1) * scale, (y2 - y1) * scale); ctx.setLineDash([]); ctx.fillStyle = trackColor(item.track_id); ctx.fillRect(x, Math.max(top, y - 22), 58, 22); ctx.fillStyle = "#FFF"; ctx.font = "bold 12px system-ui"; ctx.fillText(`#${item.track_id}${item.provenance === "reviewer" ? " · R" : ""}`, x + 5, Math.max(top, y - 22) + 16);
    hits.push({ trackId: item.track_id, point: [left + (x1 + x2) * scale / 2, top + (y1 + y2) * scale / 2], bounds: [x, y, left + x2 * scale, top + y2 * scale] });
  }
  if (crash !== null) drawCrashIdentity(ctx, crash, sourceFrame, toCanvas, frameLeft, frameTop);
  ctx.restore(); ctx.globalAlpha = 1;
  const footer = `SOURCE FRAME ${sourceFrame} · ${bundle.source_frames[sourceFrame].source_time.toFixed(3)} s${crop === null ? "" : " · ZOOMED TO INCIDENT AREA"}`;
  ctx.font = "12px system-ui"; ctx.fillStyle = "#101A27C0"; ctx.fillRect(10, height - 36, ctx.measureText(footer).width + 16, 26); ctx.fillStyle = "#FFF"; ctx.fillText(footer, 18, height - 18);
  return hits;
}
export const CRASH_STATE_STYLE: Readonly<Record<CrashIdentityState, { readonly color: string; readonly label: string }>> = {
  kept: { color: "#1F8A5B", label: "kept" }, relinked: { color: "#2F6FB5", label: "re-linked" },
  estimated: { color: "#B7791F", label: "estimated" }, uncertain: { color: "#C2412D", label: "uncertain · gap" },
};
export function indexCrashIdentity(data: CrashIdentity): CrashIdentityIndex | null {
  if (!data.available || data.crash_frame === undefined || data.boxes === undefined || data.states === undefined) return null;
  const states = new Map<number, CrashIdentityState>(Object.entries(data.states).map(([id, state]) => [Number(id), state]));
  const byFrame = new Map<number, { id: number; box: Box; estimated: boolean; interpolated: boolean }[]>();
  const add = (frame: number, item: { id: number; box: Box; estimated: boolean; interpolated: boolean }): void => { const list = byFrame.get(frame); if (list === undefined) byFrame.set(frame, [item]); else list.push(item); };
  for (const [frame, id, x1, y1, x2, y2, interpolated] of data.boxes) add(frame, { id, box: [x1, y1, x2, y2], estimated: false, interpolated });
  for (const [frame, id, x1, y1, x2, y2] of data.estimates ?? []) add(frame, { id, box: [x1, y1, x2, y2], estimated: true, interpolated: false });
  const frames = [...byFrame.keys()];
  if (frames.length === 0) return null;
  return { runId: data.run_id ?? "", crashFrame: data.crash_frame, first: Math.min(...frames), last: Math.max(...frames), states, byFrame };
}
/** Crash-window identities over the camera frame: state-coloured outlines and labels; estimates dashed and marked as not observed. */
function drawCrashIdentity(ctx: CanvasRenderingContext2D, crash: CrashIdentityIndex, sourceFrame: number, toCanvas: (x: number, y: number) => Point, frameLeft: number, frameTop: number): void {
  if (sourceFrame < crash.first || sourceFrame > crash.last) return;
  ctx.globalAlpha = 1; ctx.font = "600 11px system-ui";
  for (const item of crash.byFrame.get(sourceFrame) ?? []) {
    const state = crash.states.get(item.id); if (state === undefined) continue;
    const style = CRASH_STATE_STYLE[state];
    const [a, b] = toCanvas(item.box[0], item.box[1]); const [c, d] = toCanvas(item.box[2], item.box[3]);
    ctx.strokeStyle = style.color; ctx.lineWidth = 2; ctx.setLineDash(item.estimated || item.interpolated ? [4, 4] : []);
    ctx.strokeRect(a - 3, b - 3, c - a + 6, d - b + 6); ctx.setLineDash([]);
    const text = `C${item.id} · ${style.label}${item.estimated ? " · estimate, not observed" : ""}`; const w = ctx.measureText(text).width + 10;
    ctx.fillStyle = style.color; ctx.fillRect(a - 3, d + 3, w, 17); ctx.fillStyle = "#FFF"; ctx.fillText(text, a + 2, d + 15);
  }
  const at = sourceFrame === crash.crashFrame ? "IMPACT FRAME · " : sourceFrame < crash.crashFrame ? "BEFORE IMPACT · " : "AFTER IMPACT · ";
  const banner = `${at}crash-window identities (proposals; C-numbers are not replay track numbers)`;
  ctx.font = "600 12px system-ui"; ctx.fillStyle = "#101A27D0"; ctx.fillRect(frameLeft + 8, frameTop + 8, ctx.measureText(banner).width + 16, 24);
  ctx.fillStyle = sourceFrame === crash.crashFrame ? "#FFB4A6" : "#FFF"; ctx.fillText(banner, frameLeft + 16, frameTop + 25);
}
export function renderComparison(ctx: CanvasRenderingContext2D, map: HTMLCanvasElement, camera: HTMLCanvasElement, bundle: Bundle, frame: number): void {
  ctx.fillStyle = "#F8F6EF"; ctx.fillRect(0, 0, 1920, 1080); ctx.fillStyle = "#17333E"; ctx.font = "600 30px system-ui"; ctx.fillText("MINIVISION / INCIDENT RECONSTRUCTION", 48, 62);
  ctx.font = "18px system-ui"; ctx.fillStyle = "#687773"; ctx.fillText(`${bundle.manifest.case_id} · frame ${frame} · source ${bundle.source_frames[frame].source_time.toFixed(3)} s`, 48, 99);
  ctx.fillText("CAMERA EVIDENCE", 48, 151); ctx.fillText(bundle.presentation?.coordinate_space === "image_plane" ? "IMAGE-SPACE TRAJECTORIES · UNMEASURED" : bundle.quality?.scale_verified === true ? "BIRD’S-EYE ROAD PLANE" : "INFERRED ROAD LAYOUT · UNMEASURED", 812, 151);
  ctx.drawImage(camera, 48, 175, 720, 790); ctx.drawImage(map, 812, 175, 1060, 790);
  ctx.font = "18px system-ui"; ctx.fillText("Positions smoothed for display   •   Hollow: gap up to 0.5 s bridged   •   R: reviewer   •   Gaps: unavailable   •   Icons are symbolic", 48, 1028);
}
