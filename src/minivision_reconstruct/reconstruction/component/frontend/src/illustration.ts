import type { Observation, Point, SceneShape } from "./types";

export interface VehicleIllustration {
  readonly kind: Observation["class_name"];
  readonly color: string;
  readonly position: Point;
  readonly angle: number | null;
  readonly size: Point;
  readonly selected: boolean;
  readonly interpolated: boolean;
  readonly axisOnly: boolean;
}

function polygon(ctx: CanvasRenderingContext2D, points: readonly Point[]): void {
  ctx.beginPath();
  points.forEach((point, index): void => { if (index === 0) ctx.moveTo(...point); else ctx.lineTo(...point); });
  ctx.closePath();
}

/** Draw an explicitly placed tree; the second point establishes its canopy radius. */
export function drawTree(ctx: CanvasRenderingContext2D, center: Point, radius: number): void {
  ctx.save();
  ctx.shadowColor = "#223A2630"; ctx.shadowBlur = radius * 0.12; ctx.shadowOffsetX = radius * 0.12; ctx.shadowOffsetY = radius * 0.18;
  ctx.fillStyle = "#5F873F"; ctx.beginPath(); ctx.arc(...center, radius, 0, Math.PI * 2); ctx.fill();
  ctx.shadowColor = "transparent";
  for (let leaf = 0; leaf < 7; leaf += 1) {
    const angle = leaf * Math.PI * 2 / 7;
    ctx.fillStyle = leaf % 2 === 0 ? "#A6C75E" : "#8EB34D";
    ctx.beginPath(); ctx.arc(center[0] + Math.cos(angle) * radius * 0.4, center[1] + Math.sin(angle) * radius * 0.4, radius * 0.55, 0, Math.PI * 2); ctx.fill();
  }
  ctx.fillStyle = "#B4CF72"; ctx.beginPath(); ctx.arc(center[0] - radius * 0.15, center[1] - radius * 0.18, radius * 0.43, 0, Math.PI * 2); ctx.fill();
  ctx.restore();
}

/** Context is drawn only from saved scene shapes; no buildings, islands, or trees are inferred here. */
export function drawContextShape(ctx: CanvasRenderingContext2D, shape: SceneShape, points: readonly Point[]): void {
  if (shape.kind === "tree") { drawTree(ctx, points[0], Math.hypot(points[1][0] - points[0][0], points[1][1] - points[0][1])); return; }
  ctx.save(); polygon(ctx, points);
  ctx.lineJoin = "round"; ctx.lineWidth = shape.kind === "island" ? 7 : 3;
  ctx.strokeStyle = "#FAF8ED";
  ctx.fillStyle = shape.kind === "island" ? "#ADC66E" : shape.kind === "building" ? "#9A8071" : "#DDDCD2";
  if (shape.kind === "building") { ctx.shadowColor = "#25312A30"; ctx.shadowBlur = 4; ctx.shadowOffsetX = 5; ctx.shadowOffsetY = 6; }
  ctx.fill(); ctx.stroke(); ctx.shadowColor = "transparent"; ctx.clip();
  const left = Math.min(...points.map(point => point[0])); const right = Math.max(...points.map(point => point[0]));
  const top = Math.min(...points.map(point => point[1])); const bottom = Math.max(...points.map(point => point[1]));
  if (shape.kind === "sidewalk") {
    ctx.strokeStyle = "#C9C8BE"; ctx.lineWidth = 0.6;
    for (let y = top; y < bottom; y += 12) {
      ctx.beginPath(); ctx.moveTo(left, y); ctx.lineTo(right, y); ctx.stroke();
      for (let x = left + (Math.round((y - top) / 12) % 2) * 9; x < right; x += 18) { ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(x, y + 12); ctx.stroke(); }
    }
  } else if (shape.kind === "building") {
    ctx.strokeStyle = "#745E54"; ctx.lineWidth = 1;
    for (let y = top + 9; y < bottom; y += 9) { ctx.beginPath(); ctx.moveTo(left, y); ctx.lineTo(right, y); ctx.stroke(); }
    const center: Point = [(left + right) / 2, (top + bottom) / 2];
    ctx.strokeStyle = "#5B5048"; ctx.lineWidth = 2;
    for (const point of points) { ctx.beginPath(); ctx.moveTo(...point); ctx.lineTo(...center); ctx.stroke(); }
  }
  ctx.restore();
}

function rounded(ctx: CanvasRenderingContext2D, x: number, y: number, width: number, height: number, radius: number): void {
  ctx.beginPath(); ctx.roundRect(x, y, width, height, radius); ctx.fill();
}

/** Resolution-independent top-down vehicle artwork; dimensions remain illustrative. Front points along +x. */
export function drawVehicle(ctx: CanvasRenderingContext2D, vehicle: VehicleIllustration): void {
  const { kind, color, position, angle, size, selected, interpolated, axisOnly } = vehicle;
  const [length, width] = size;
  ctx.save(); ctx.translate(...position); ctx.rotate(angle ?? 0);
  if (selected) {
    ctx.fillStyle = `${color}25`; rounded(ctx, -length * 0.7, -width * 0.95, length * 1.4, width * 1.9, width * 0.6);
    ctx.strokeStyle = color; ctx.lineWidth = 1.5; ctx.stroke();
  }
  if (kind === "person") {
    ctx.scale(width / 12, width / 12); ctx.strokeStyle = "#263C35"; ctx.lineCap = "round"; ctx.lineWidth = 3;
    ctx.beginPath(); ctx.moveTo(-4, -4); ctx.lineTo(1, -3); ctx.lineTo(4, -6); ctx.moveTo(-4, 4); ctx.lineTo(1, 3); ctx.lineTo(4, 6); ctx.stroke();
    ctx.fillStyle = interpolated ? "#FFFDF8" : color; rounded(ctx, -4, -4, 8, 8, 3);
    ctx.fillStyle = "#F3D9B5"; ctx.beginPath(); ctx.arc(1, 0, 3.3, 0, Math.PI * 2); ctx.fill();
    if (interpolated) { ctx.setLineDash([2, 2]); ctx.strokeStyle = color; ctx.stroke(); }
    ctx.restore(); return;
  }
  if (kind === "motorcycle" || kind === "bicycle") {
    ctx.strokeStyle = "#263B3E"; ctx.lineWidth = Math.max(2, width * 0.32); ctx.lineCap = "round";
    ctx.beginPath(); ctx.moveTo(-length * 0.4, 0); ctx.lineTo(length * 0.4, 0); ctx.stroke();
    ctx.fillStyle = interpolated ? "#FFFDF8" : color; rounded(ctx, -length * 0.27, -width * 0.36, length * 0.55, width * 0.72, width * 0.3);
    ctx.fillStyle = "#344A50"; rounded(ctx, -length * 0.12, -width * 0.28, length * 0.3, width * 0.56, width * 0.2);
    ctx.strokeStyle = "#DDE6DE"; ctx.lineWidth = 1.5; ctx.beginPath(); ctx.moveTo(length * 0.22, -width * 0.6); ctx.lineTo(length * 0.22, width * 0.6); ctx.stroke();
    ctx.restore(); return;
  }
  ctx.fillStyle = "#162A332C"; rounded(ctx, -length / 2 + 2, -width / 2 + 3, length, width, width * 0.3);
  ctx.fillStyle = "#263139";
  for (const x of [-0.32, 0.29]) for (const y of [-0.55, 0.38]) rounded(ctx, length * x - length * 0.07, width * y, length * 0.14, width * 0.17, 1.2);
  const body = ctx.createLinearGradient(0, -width / 2, 0, width / 2);
  body.addColorStop(0, "#F5F6EC"); body.addColorStop(0.18, color); body.addColorStop(0.52, color); body.addColorStop(1, "#BAC6C2");
  ctx.fillStyle = interpolated ? "#FFFDF8E8" : body;
  ctx.strokeStyle = selected ? "#243C40" : "#344B50"; ctx.lineWidth = selected ? 1.7 : 0.9; ctx.setLineDash(interpolated ? [3, 3] : []);
  rounded(ctx, -length / 2, -width / 2, length, width, width * 0.3); ctx.stroke(); ctx.setLineDash([]);
  if (interpolated) { ctx.restore(); return; }
  const glass = ctx.createLinearGradient(0, -width * 0.36, 0, width * 0.36);
  glass.addColorStop(0, "#A9CBD0"); glass.addColorStop(0.35, "#3F606D"); glass.addColorStop(1, "#203D4C");
  if (kind === "car") {
    ctx.fillStyle = glass; rounded(ctx, -length * 0.29, -width * 0.4, length * 0.57, width * 0.8, width * 0.18);
    ctx.fillStyle = color; rounded(ctx, -length * 0.17, -width * 0.34, length * 0.32, width * 0.68, width * 0.12);
    ctx.strokeStyle = "#FFFFFF75"; ctx.lineWidth = 0.8; ctx.stroke();
    ctx.fillStyle = "#F8FAED80"; rounded(ctx, -length * 0.12, -width * 0.26, length * 0.22, width * 0.13, 1);
    ctx.strokeStyle = "#F4F4E8A0"; ctx.beginPath(); ctx.moveTo(length * 0.34, -width * 0.3); ctx.lineTo(length * 0.4, 0); ctx.lineTo(length * 0.34, width * 0.3); ctx.stroke();
  } else if (kind === "truck") {
    ctx.fillStyle = "#F0EEE3"; rounded(ctx, -length * 0.46, -width * 0.44, length * 0.66, width * 0.88, 2);
    ctx.strokeStyle = "#B5BDB9"; ctx.lineWidth = 0.7; ctx.stroke();
    ctx.fillStyle = glass; rounded(ctx, length * 0.3, -width * 0.35, length * 0.09, width * 0.7, 1.5);
    ctx.strokeStyle = "#526566"; ctx.beginPath(); ctx.moveTo(length * 0.24, -width / 2); ctx.lineTo(length * 0.24, width / 2); ctx.stroke();
  } else {
    ctx.fillStyle = glass; rounded(ctx, length * 0.36, -width * 0.38, length * 0.08, width * 0.76, 2);
    for (let x = -length * 0.37; x < length * 0.3; x += length * 0.12) for (const y of [-width * 0.45, width * 0.31]) rounded(ctx, x, y, length * 0.08, width * 0.14, 1);
    ctx.fillStyle = "#F4F2E4"; rounded(ctx, -length * 0.15, -width * 0.2, length * 0.3, width * 0.4, 2);
  }
  if (angle !== null && !axisOnly) {
    ctx.fillStyle = "#FFF5BC"; rounded(ctx, length * 0.43, -width * 0.39, length * 0.045, width * 0.2, 1); rounded(ctx, length * 0.43, width * 0.19, length * 0.045, width * 0.2, 1);
    ctx.fillStyle = "#C45B51"; rounded(ctx, -length * 0.48, -width * 0.39, length * 0.04, width * 0.18, 1); rounded(ctx, -length * 0.48, width * 0.21, length * 0.04, width * 0.18, 1);
  }
  ctx.restore();
}
