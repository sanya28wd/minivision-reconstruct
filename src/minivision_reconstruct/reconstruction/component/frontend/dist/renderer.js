function ye(e, o) {
  e.beginPath(), o.forEach((n, t) => {
    t === 0 ? e.moveTo(...n) : e.lineTo(...n);
  }), e.closePath();
}
function pe(e, o, n) {
  e.save(), e.shadowColor = "#223A2630", e.shadowBlur = n * 0.12, e.shadowOffsetX = n * 0.12, e.shadowOffsetY = n * 0.18, e.fillStyle = "#5F873F", e.beginPath(), e.arc(...o, n, 0, Math.PI * 2), e.fill(), e.shadowColor = "transparent";
  for (let t = 0; t < 7; t += 1) {
    const r = t * Math.PI * 2 / 7;
    e.fillStyle = t % 2 === 0 ? "#A6C75E" : "#8EB34D", e.beginPath(), e.arc(o[0] + Math.cos(r) * n * 0.4, o[1] + Math.sin(r) * n * 0.4, n * 0.55, 0, Math.PI * 2), e.fill();
  }
  e.fillStyle = "#B4CF72", e.beginPath(), e.arc(o[0] - n * 0.15, o[1] - n * 0.18, n * 0.43, 0, Math.PI * 2), e.fill(), e.restore();
}
function ge(e, o, n) {
  if (o.kind === "tree") {
    pe(e, n[0], Math.hypot(n[1][0] - n[0][0], n[1][1] - n[0][1]));
    return;
  }
  e.save(), ye(e, n), e.lineJoin = "round", e.lineWidth = o.kind === "island" ? 7 : 3, e.strokeStyle = "#FAF8ED", e.fillStyle = o.kind === "island" ? "#ADC66E" : o.kind === "building" ? "#9A8071" : "#DDDCD2", o.kind === "building" && (e.shadowColor = "#25312A30", e.shadowBlur = 4, e.shadowOffsetX = 5, e.shadowOffsetY = 6), e.fill(), e.stroke(), e.shadowColor = "transparent", e.clip();
  const t = Math.min(...n.map((l) => l[0])), r = Math.max(...n.map((l) => l[0])), h = Math.min(...n.map((l) => l[1])), f = Math.max(...n.map((l) => l[1]));
  if (o.kind === "sidewalk") {
    e.strokeStyle = "#C9C8BE", e.lineWidth = 0.6;
    for (let l = h; l < f; l += 12) {
      e.beginPath(), e.moveTo(t, l), e.lineTo(r, l), e.stroke();
      for (let s = t + Math.round((l - h) / 12) % 2 * 9; s < r; s += 18)
        e.beginPath(), e.moveTo(s, l), e.lineTo(s, l + 12), e.stroke();
    }
  } else if (o.kind === "building") {
    e.strokeStyle = "#745E54", e.lineWidth = 1;
    for (let s = h + 9; s < f; s += 9)
      e.beginPath(), e.moveTo(t, s), e.lineTo(r, s), e.stroke();
    const l = [(t + r) / 2, (h + f) / 2];
    e.strokeStyle = "#5B5048", e.lineWidth = 2;
    for (const s of n)
      e.beginPath(), e.moveTo(...s), e.lineTo(...l), e.stroke();
  }
  e.restore();
}
function W(e, o, n, t, r, h) {
  e.beginPath(), e.roundRect(o, n, t, r, h), e.fill();
}
function Me(e, o) {
  const { kind: n, color: t, position: r, angle: h, size: f, selected: l, interpolated: s, axisOnly: u } = o, [i, a] = f;
  if (e.save(), e.translate(...r), e.rotate(h ?? 0), l && (e.fillStyle = `${t}25`, W(e, -i * 0.7, -a * 0.95, i * 1.4, a * 1.9, a * 0.6), e.strokeStyle = t, e.lineWidth = 1.5, e.stroke()), n === "person") {
    e.scale(a / 12, a / 12), e.strokeStyle = "#263C35", e.lineCap = "round", e.lineWidth = 3, e.beginPath(), e.moveTo(-4, -4), e.lineTo(1, -3), e.lineTo(4, -6), e.moveTo(-4, 4), e.lineTo(1, 3), e.lineTo(4, 6), e.stroke(), e.fillStyle = s ? "#FFFDF8" : t, W(e, -4, -4, 8, 8, 3), e.fillStyle = "#F3D9B5", e.beginPath(), e.arc(1, 0, 3.3, 0, Math.PI * 2), e.fill(), s && (e.setLineDash([2, 2]), e.strokeStyle = t, e.stroke()), e.restore();
    return;
  }
  if (n === "motorcycle" || n === "bicycle") {
    e.strokeStyle = "#263B3E", e.lineWidth = Math.max(2, a * 0.32), e.lineCap = "round", e.beginPath(), e.moveTo(-i * 0.4, 0), e.lineTo(i * 0.4, 0), e.stroke(), e.fillStyle = s ? "#FFFDF8" : t, W(e, -i * 0.27, -a * 0.36, i * 0.55, a * 0.72, a * 0.3), e.fillStyle = "#344A50", W(e, -i * 0.12, -a * 0.28, i * 0.3, a * 0.56, a * 0.2), e.strokeStyle = "#DDE6DE", e.lineWidth = 1.5, e.beginPath(), e.moveTo(i * 0.22, -a * 0.6), e.lineTo(i * 0.22, a * 0.6), e.stroke(), e.restore();
    return;
  }
  e.fillStyle = "#162A332C", W(e, -i / 2 + 2, -a / 2 + 3, i, a, a * 0.3), e.fillStyle = "#263139";
  for (const y of [-0.32, 0.29]) for (const g of [-0.55, 0.38]) W(e, i * y - i * 0.07, a * g, i * 0.14, a * 0.17, 1.2);
  const d = e.createLinearGradient(0, -a / 2, 0, a / 2);
  if (d.addColorStop(0, "#F5F6EC"), d.addColorStop(0.18, t), d.addColorStop(0.52, t), d.addColorStop(1, "#BAC6C2"), e.fillStyle = s ? "#FFFDF8E8" : d, e.strokeStyle = l ? "#243C40" : "#344B50", e.lineWidth = l ? 1.7 : 0.9, e.setLineDash(s ? [3, 3] : []), W(e, -i / 2, -a / 2, i, a, a * 0.3), e.stroke(), e.setLineDash([]), s) {
    e.restore();
    return;
  }
  const m = e.createLinearGradient(0, -a * 0.36, 0, a * 0.36);
  if (m.addColorStop(0, "#A9CBD0"), m.addColorStop(0.35, "#3F606D"), m.addColorStop(1, "#203D4C"), n === "car")
    e.fillStyle = m, W(e, -i * 0.29, -a * 0.4, i * 0.57, a * 0.8, a * 0.18), e.fillStyle = t, W(e, -i * 0.17, -a * 0.34, i * 0.32, a * 0.68, a * 0.12), e.strokeStyle = "#FFFFFF75", e.lineWidth = 0.8, e.stroke(), e.fillStyle = "#F8FAED80", W(e, -i * 0.12, -a * 0.26, i * 0.22, a * 0.13, 1), e.strokeStyle = "#F4F4E8A0", e.beginPath(), e.moveTo(i * 0.34, -a * 0.3), e.lineTo(i * 0.4, 0), e.lineTo(i * 0.34, a * 0.3), e.stroke();
  else if (n === "truck")
    e.fillStyle = "#F0EEE3", W(e, -i * 0.46, -a * 0.44, i * 0.66, a * 0.88, 2), e.strokeStyle = "#B5BDB9", e.lineWidth = 0.7, e.stroke(), e.fillStyle = m, W(e, i * 0.3, -a * 0.35, i * 0.09, a * 0.7, 1.5), e.strokeStyle = "#526566", e.beginPath(), e.moveTo(i * 0.24, -a / 2), e.lineTo(i * 0.24, a / 2), e.stroke();
  else {
    e.fillStyle = m, W(e, i * 0.36, -a * 0.38, i * 0.08, a * 0.76, 2);
    for (let y = -i * 0.37; y < i * 0.3; y += i * 0.12) for (const g of [-a * 0.45, a * 0.31]) W(e, y, g, i * 0.08, a * 0.14, 1);
    e.fillStyle = "#F4F2E4", W(e, -i * 0.15, -a * 0.2, i * 0.3, a * 0.4, 2);
  }
  h !== null && !u && (e.fillStyle = "#FFF5BC", W(e, i * 0.43, -a * 0.39, i * 0.045, a * 0.2, 1), W(e, i * 0.43, a * 0.19, i * 0.045, a * 0.2, 1), e.fillStyle = "#C45B51", W(e, -i * 0.48, -a * 0.39, i * 0.04, a * 0.18, 1), W(e, -i * 0.48, a * 0.21, i * 0.04, a * 0.18, 1)), e.restore();
}
const Q = ["#F4B942", "#EF6461", "#66B9CB", "#867AC6", "#F19972", "#71B58B", "#638DCE", "#D98AB4"], ce = { paths: !0, labels: !0, features: !1, markers: !0, trailSeconds: 3, focusTrackIds: [], tilt: !1, photo: !1, incident: !1, smoothed: !1 }, Ve = { zoom: 1, pan: [0, 0], bounds: null };
function be(e) {
  return [...new Set(e.markers.markers.flatMap((o) => o.track_ids))].sort((o, n) => o - n);
}
function Ge(e) {
  const o = be(e);
  return { ...ce, focusTrackIds: o, trailSeconds: o.length ? 3 : 1 };
}
function ke(e, o) {
  if (!o.length) return e;
  const n = new Set(o);
  return {
    byFrame: new Map([...e.byFrame].map(([t, r]) => [t, r.filter((h) => n.has(h.track_id))])),
    byTrack: new Map([...e.byTrack].filter(([t]) => n.has(t))),
    trackIds: e.trackIds.filter((t) => n.has(t)),
    qualityFlags: e.qualityFlags,
    steady: new Map([...e.steady].filter(([t]) => n.has(t))),
    smoothed: new Map([...e.smoothed].filter(([t]) => n.has(t)))
  };
}
function Je(e) {
  return { ...e, steady: e.smoothed };
}
function Y(e) {
  return Q[((e - 1) % Q.length + Q.length) % Q.length];
}
function je(e) {
  var a;
  const o = /* @__PURE__ */ new Map(), n = /* @__PURE__ */ new Map();
  for (const d of e.observations)
    o.set(d.source_frame, [...o.get(d.source_frame) ?? [], d]), n.set(d.track_id, [...n.get(d.track_id) ?? [], d]);
  const t = new Map((((a = e.quality) == null ? void 0 : a.observation_flags) ?? []).map((d) => [`${d.source_frame}:${d.track_id}`, d.flags])), [r, h, f, l] = e.scene.bounds, s = new Map(e.source_frames.map((d) => [d.source_frame, d.source_time])), u = Se(new Map([...n].map(([d, m]) => {
    var y;
    return [d, Fe(m, s, Math.hypot(f - r, l - h), ((y = e.quality) == null ? void 0 : y.validation_max_error_m) ?? 0)];
  }))), i = new Map([...n].map(([d, m]) => [d, new Map(m.flatMap((y) => {
    var p;
    const g = (p = u.get(d)) == null ? void 0 : p.get(y.source_frame);
    return y.position === null || g === void 0 ? [] : [[y.source_frame, { ...g, position: y.position, filled: y.state === "interpolated" || y.provenance === "review_interpolation" }]];
  }))]));
  return { byFrame: o, byTrack: n, trackIds: [...n.keys()].sort((d, m) => d - m), qualityFlags: t, steady: i, smoothed: u };
}
function Se(e) {
  const o = [];
  for (const n of e.values()) {
    let t = 0;
    for (const r of n.values()) r.moving && r.heading !== null && t++ % 5 === 0 && o.push({ position: r.position, heading: r.heading });
  }
  return o.length ? new Map([...e].map(([n, t]) => {
    const r = [...t.values()];
    if (r.some((s) => s.heading !== null)) return [n, t];
    const h = r.reduce((s, u) => s + u.position[0], 0) / r.length, f = r.reduce((s, u) => s + u.position[1], 0) / r.length, l = o.reduce((s, u) => Math.hypot(u.position[0] - h, u.position[1] - f) < Math.hypot(s.position[0] - h, s.position[1] - f) ? u : s);
    return [n, new Map([...t].map(([s, u]) => [s, { ...u, heading: l.heading, axisOnly: !0 }]))];
  })) : e;
}
const _e = 0.5, oe = 3, ne = 0.5, Te = 4e-3;
function Fe(e, o, n, t) {
  const r = e.filter((c) => c.position !== null).sort((c, S) => c.source_frame - S.source_frame), h = [];
  let f = 0;
  r.forEach((c, S) => {
    const _ = r[S - 1];
    if (_ !== void 0 && c.source_frame > _.source_frame + 1)
      if (c.source_time - _.source_time <= _e)
        for (let b = _.source_frame + 1; b < c.source_frame; b += 1) {
          const w = (b - _.source_frame) / (c.source_frame - _.source_frame);
          h.push({
            frame: b,
            time: o.get(b) ?? _.source_time + w * (c.source_time - _.source_time),
            filled: !0,
            run: f,
            position: [_.position[0] + w * (c.position[0] - _.position[0]), _.position[1] + w * (c.position[1] - _.position[1])]
          });
        }
      else f += 1;
    h.push({ frame: c.source_frame, time: c.source_time, position: c.position, filled: !1, run: f });
  });
  const l = h.map((c, S) => {
    let _ = 0, b = 0, w = 0;
    for (let v = Math.max(0, S - oe); v <= Math.min(h.length - 1, S + oe); v += 1)
      h[v].run === c.run && (_ += h[v].position[0], b += h[v].position[1], w += 1);
    return { ...c, position: [_ / w, b / w] };
  }), s = Math.max(t, n * Te), u = [], i = [];
  let a = 0;
  l.forEach((c, S) => {
    for (; a < S && (l[a].run !== c.run || c.time - l[a].time > ne); ) a += 1;
    const _ = l[a], b = c.position[0] - _.position[0], w = c.position[1] - _.position[1], v = c.time - _.time >= ne * 0.6 && Math.hypot(b, w) > s;
    i.push(v), u.push(v ? Math.atan2(w, b) : null);
  });
  let d = null, m = -1;
  const y = u.map((c, S) => (l[S].run !== m && (d = null), m = l[S].run, d = c ?? d, d));
  let g = null, p = -1;
  const E = [...u].reverse().map((c, S) => {
    const _ = u.length - S - 1;
    return l[_].run !== p && (g = null), p = l[_].run, g = c ?? g, g;
  }).reverse(), A = y.map((c, S) => c ?? E[S]);
  return new Map(l.map((c, S) => [c.frame, { position: c.position, heading: A[S], moving: i[S], filled: c.filled }]));
}
function Ee(e, o) {
  if (e.length === 0) throw new Error("No located observations are available to focus.");
  const n = e.map((s) => s[0]), t = e.map((s) => s[1]), r = (Math.min(...n) + Math.max(...n)) / 2, h = (Math.min(...t) + Math.max(...t)) / 2, f = Math.max(o, (Math.max(...n) - Math.min(...n)) * 1.4) / 2, l = Math.max(o, (Math.max(...t) - Math.min(...t)) * 1.4) / 2;
  return [r - f, h - l, r + f, h + l];
}
function we(e, o, n, t) {
  const [r, h, f, l] = t.bounds ?? e.bounds, s = e.rotation_degrees * Math.PI / 180, u = Math.abs(Math.cos(s)) * (f - r) + Math.abs(Math.sin(s)) * (l - h), i = Math.abs(Math.sin(s)) * (f - r) + Math.abs(Math.cos(s)) * (l - h);
  return { scale: Math.min(Math.max(1, o - 64) / u, Math.max(1, n - 92) / i) * t.zoom, angle: s, center: [(r + f) / 2, (h + l) / 2], screenCenter: [o / 2 + t.pan[0], n / 2 + t.pan[1]] };
}
function C(e, o) {
  const n = e[0] - o.center[0], t = (e[1] - o.center[1]) * (o.flipY === !0 ? -1 : 1);
  return [o.screenCenter[0] + o.scale * (n * Math.cos(o.angle) - t * Math.sin(o.angle)), o.screenCenter[1] - o.scale * (n * Math.sin(o.angle) + t * Math.cos(o.angle))];
}
function De(e, o) {
  const n = (e[0] - o.screenCenter[0]) / o.scale, t = -(e[1] - o.screenCenter[1]) / o.scale, r = -n * Math.sin(o.angle) + t * Math.cos(o.angle);
  return [o.center[0] + n * Math.cos(o.angle) + t * Math.sin(o.angle), o.center[1] + r * (o.flipY === !0 ? -1 : 1)];
}
function J(e, o, n) {
  e.beginPath(), o.forEach((t, r) => {
    const h = C(t, n);
    r === 0 ? e.moveTo(...h) : e.lineTo(...h);
  });
}
function x(e, o, n) {
  if (o.kind === "label") {
    const t = C(o.points[0], n);
    e.fillStyle = "#52605C", e.font = "600 13px system-ui", e.fillText(o.label, ...t);
    return;
  }
  if (o.kind === "crossing") {
    fe(e, o.points.map((t) => C(t, n)));
    return;
  }
  if (o.kind === "arrow") {
    const t = o.points.map((s) => C(s, n)), r = t[t.length - 1], h = t[t.length - 2], f = Math.atan2(r[1] - h[1], r[0] - h[0]), l = Math.min(14, Math.max(5, Math.hypot(r[0] - h[0], r[1] - h[1]) * 0.4));
    J(e, o.points, n), e.strokeStyle = "#FAF7E9", e.lineWidth = l * 0.4, e.lineJoin = "round", e.stroke(), e.beginPath(), e.moveTo(...r), e.lineTo(r[0] - l * Math.cos(f - 0.55), r[1] - l * Math.sin(f - 0.55)), e.lineTo(r[0] - l * Math.cos(f + 0.55), r[1] - l * Math.sin(f + 0.55)), e.closePath(), e.fillStyle = "#FAF7E9", e.fill();
    return;
  }
  if (["island", "sidewalk", "tree", "building"].includes(o.kind)) {
    ge(e, o, o.points.map((t) => C(t, n)));
    return;
  }
  J(e, o.points, n), o.kind === "surface" ? (e.closePath(), e.fillStyle = "#484B54", e.fill()) : (e.strokeStyle = "#F4F1E5", e.lineWidth = 2, e.setLineDash(o.kind === "marking" ? [12, 10] : []), e.stroke(), e.setLineDash([]));
}
function ve(e, o) {
  return [e.map((n) => n.toFixed(4)).join(","), o.map((n) => n.toFixed(4)).join(",")].sort().join("/");
}
function fe(e, o) {
  if (o.length < 4) return;
  const n = (i, a) => Math.hypot(i[0] - a[0], i[1] - a[1]), t = n(o[0], o[1]) + n(o[2], o[3]) >= n(o[1], o[2]) + n(o[3], o[0]) ? 0 : 1, r = o[t], h = o[(t + 1) % 4], f = o[(t + 2) % 4], l = o[(t + 3) % 4], s = Math.max(2, Math.round((n(r, h) + n(l, f)) / 24)), u = (i, a, d) => [i[0] + (a[0] - i[0]) * d, i[1] + (a[1] - i[1]) * d];
  e.fillStyle = "#FAF7E9";
  for (let i = 0; i < s; i += 1) {
    const a = (i + 0.12) / s, d = (i + 0.68) / s;
    e.beginPath(), e.moveTo(...u(r, h, a)), e.lineTo(...u(r, h, d)), e.lineTo(...u(l, f, d)), e.lineTo(...u(l, f, a)), e.closePath(), e.fill();
  }
}
function Ae(e, o, n, t) {
  var f;
  const r = o.shapes.filter((l) => l.kind === "surface");
  for (const l of o.shapes.filter((s) => s.kind === "sidewalk")) x(e, l, n);
  const h = /* @__PURE__ */ new Map();
  for (const l of r) for (let s = 0; s < l.points.length; s += 1) {
    const u = l.points[s], i = l.points[(s + 1) % l.points.length], a = ve(u, i);
    h.set(a, { points: [u, i], count: (((f = h.get(a)) == null ? void 0 : f.count) ?? 0) + 1 });
  }
  e.save(), e.lineJoin = "round", e.lineCap = "round";
  for (const l of h.values())
    l.count === 1 && (J(e, l.points, n), e.strokeStyle = "#B9BDA9", e.lineWidth = 14, e.stroke(), e.strokeStyle = "#EEEEDB", e.lineWidth = 10, e.stroke());
  e.beginPath();
  for (const l of r)
    l.points.forEach((s, u) => {
      const i = C(s, n);
      u === 0 ? e.moveTo(...i) : e.lineTo(...i);
    }), e.closePath();
  e.fillStyle = "#484B54", e.fill(), e.restore();
  for (const l of o.references)
    if (l.kind !== "road_surface") {
      if (l.kind === "crossing") {
        fe(e, l.points.map((s) => C(s, n)));
        continue;
      }
      if (l.kind === "stop_line") {
        J(e, l.points, n), e.strokeStyle = "#FFF8E8", e.lineWidth = 4, e.stroke();
        continue;
      }
      t && (J(e, l.points, n), e.closePath(), e.strokeStyle = l.kind === "validity_zone" ? "#D69532" : "#167E9A", e.lineWidth = 1.5, e.setLineDash([4, 5]), e.stroke(), e.setLineDash([]));
    }
  for (const l of o.shapes.filter((s) => s.kind !== "surface" && s.kind !== "sidewalk" && s.kind !== "tree" && s.kind !== "label")) x(e, l, n);
  for (const l of o.shapes.filter((s) => s.kind === "tree" || s.kind === "label")) x(e, l, n);
}
function te(e, o, n, t, r, h, f) {
  var l;
  for (const [s, u] of o.steady) {
    const a = (o.byTrack.get(s) ?? []).find((m) => m.source_frame <= n && (f === null || m.source_time >= t - f));
    if (a === void 0) continue;
    e.globalAlpha = h === null || h === s ? 0.7 : 0.14, e.strokeStyle = Y(s), e.lineWidth = h === s ? 4 : 2.5, e.lineCap = "round";
    let d = null;
    for (let m = a.source_frame; m <= n; m += 1) {
      const y = u.get(m);
      if (y === void 0) {
        d = null;
        continue;
      }
      d !== null && d.frame === m - 1 && !((l = o.qualityFlags.get(`${m}:${s}`)) != null && l.includes("abrupt_box_change")) && (e.setLineDash(y.filled || d.point.filled ? [4, 6] : []), J(e, [d.point.position, y.position], r), e.stroke()), d = { frame: m, point: y };
    }
  }
  e.setLineDash([]), e.globalAlpha = 1, e.lineCap = "butt";
}
function ze(e, o, n, t) {
  const r = e.find((m) => m.source_frame === o);
  if (!r || r.position === null) return { angle: null, moving: !1 };
  const h = [];
  for (let m = e.indexOf(r); m >= 0; m -= 1) {
    const y = e[m];
    if (y.position === null || r.source_time - y.source_time > 0.6 || h.length > 0 && h[h.length - 1].source_frame !== y.source_frame + 1) break;
    h.push(y);
  }
  if (h.length < 4) return { angle: null, moving: !1 };
  const f = Math.floor(h.length / 2), l = (m) => [m.reduce((y, g) => y + g.position[0], 0) / m.length, m.reduce((y, g) => y + g.position[1], 0) / m.length], s = l(h.slice(0, f)), u = l(h.slice(-f)), i = Math.sqrt(h.slice(0, f).reduce((m, y) => m + (y.position[0] - s[0]) ** 2 + (y.position[1] - s[1]) ** 2, 0) / f);
  if (Math.hypot(s[0] - u[0], s[1] - u[1]) <= Math.max(t, i)) return { angle: null, moving: !1 };
  const a = C(u, n), d = C(s, n);
  return { angle: Math.atan2(d[1] - a[1], d[0] - a[0]), moving: !0 };
}
const le = {
  car: [1.8, 4.5],
  truck: [2.5, 8],
  bus: [2.5, 12],
  motorcycle: [0.8, 2.2],
  bicycle: [0.6, 1.8],
  person: [0.6, 0.6]
}, Pe = {
  car: [38, 18],
  truck: [62, 21],
  bus: [72, 22],
  motorcycle: [22, 9],
  bicycle: [20, 8],
  person: [12, 12]
};
function V(e, o) {
  const n = parseInt(e.slice(1, 7), 16), t = (r) => Math.max(0, Math.min(255, Math.round((n >> r & 255) * (1 + o))));
  return `rgb(${t(16)},${t(8)},${t(0)})`;
}
function se(e, o, n) {
  if (o === null) return null;
  const t = C(e, n), r = 1 / n.scale, h = C([e[0] + Math.cos(o) * r, e[1] + Math.sin(o) * r], n);
  return Math.atan2(h[1] - t[1], h[0] - t[0]);
}
function Ce(e, o, n, t, r, h, f, l, s) {
  Me(e, { kind: o, color: Y(n), position: t, angle: r, size: h, selected: f, interpolated: l, axisOnly: s });
}
function Ie(e, o, n, t, r, h) {
  e.font = "600 12px system-ui";
  const f = e.measureText(o).width + 14, s = [
    [n[0] + 17, n[1] - 14],
    [n[0] - f - 17, n[1] - 14],
    [n[0] + 17, n[1] + 14],
    ...[42, 70, 98, 126, 154].flatMap((i) => [
      [n[0] - f / 2, n[1] - i],
      [n[0] - f / 2, n[1] + i],
      [n[0] + i, n[1] - 14],
      [n[0] - f - i, n[1] - 14],
      [n[0] + i, n[1] - i],
      [n[0] - f - i, n[1] - i],
      [n[0] + i, n[1] + i],
      [n[0] - f - i, n[1] + i]
    ])
  ].map((i) => [Math.max(5, Math.min(r - f - 5, i[0])), Math.max(5, Math.min(h - 25, i[1])), f, 23]), u = s.find((i) => t.every((a) => i[0] + i[2] < a[0] || i[0] > a[0] + a[2] || i[1] + i[3] < a[1] || i[1] > a[1] + a[3])) ?? s[0];
  return Math.hypot(u[0] + f / 2 - n[0], u[1] + 11 - n[1]) > 42 && (e.strokeStyle = "#65716C", e.lineWidth = 1, e.beginPath(), e.moveTo(...n), e.lineTo(u[0] + f / 2, u[1] + 11), e.stroke()), e.fillStyle = "#FFFDF3ED", e.beginPath(), e.roundRect(...u, 6), e.fill(), e.fillStyle = "#233A43", e.fillText(o, u[0] + 7, u[1] + 16), u;
}
function Re(e, o, n) {
  const t = new Path2D();
  for (const s of o.shapes.filter((u) => u.kind === "surface"))
    s.points.forEach((u, i) => {
      const a = C(u, n);
      i === 0 ? t.moveTo(...a) : t.lineTo(...a);
    }), t.closePath();
  const [r, h, f, l] = o.bounds;
  e.save(), e.lineWidth = 42;
  for (let s = r + 3; s < f; s += 5.5) for (let u = h + 3; u < l; u += 5.5) {
    const i = C([s + Math.sin(s * 2 + u) * 1.4, u + Math.cos(u * 2 + s) * 1.4], n);
    if (e.isPointInPath(t, ...i) || e.isPointInStroke(t, ...i)) continue;
    const a = Math.min(25, (2.5 + Math.sin(s + u) * 0.4) * n.scale);
    e.shadowColor = "#29372245", e.shadowBlur = 3, e.shadowOffsetX = 4, e.shadowOffsetY = 6, e.fillStyle = "#678B37", e.beginPath(), e.arc(...i, a, 0, Math.PI * 2), e.fill(), e.shadowBlur = 0, e.shadowOffsetX = 0, e.shadowOffsetY = 0;
    for (let d = 0; d < 5; d += 1) {
      const m = d * Math.PI * 2 / 5;
      e.fillStyle = d % 2 === 0 ? "#BCD655" : "#9EBE45", e.beginPath(), e.arc(i[0] + Math.cos(m) * a * 0.4, i[1] + Math.sin(m) * a * 0.4, a * 0.57, 0, Math.PI * 2), e.fill();
    }
  }
  e.restore();
}
const ie = -30 * Math.PI / 180, ae = 0.58, Oe = { car: 0.62, truck: 1.1, bus: 1.1, motorcycle: 0.75, bicycle: 0.7, person: 1.6 }, re = { car: [2.5, 1], truck: [4.4, 1.4], bus: [6.6, 1.4], motorcycle: [1.2, 0.44], bicycle: [1, 0.33], person: [0.55, 0.55] };
function We(e, o) {
  const n = Math.cos(ie), t = Math.sin(ie);
  return { center: [e / 2, o / 2], matrix: [n, -t, ae * t, ae * n] };
}
function z(e, o) {
  if (o === null) return e;
  const [n, t, r, h] = o.matrix, f = e[0] - o.center[0], l = e[1] - o.center[1];
  return [o.center[0] + n * f + t * l, o.center[1] + r * f + h * l];
}
function Le(e, o) {
  if (o === null) return e;
  const [n, t, r, h] = o.matrix, f = n * h - t * r, l = e[0] - o.center[0], s = e[1] - o.center[1];
  return [o.center[0] + (h * l - t * s) / f, o.center[1] + (-r * l + n * s) / f];
}
function Xe(e, o) {
  if (o === null) return e;
  const [n, t, r, h] = o.matrix, f = n * h - t * r;
  return [(h * e[0] - t * e[1]) / f, (-r * e[0] + n * e[1]) / f];
}
function Qe(e, o) {
  return z(C(e, o.transform), o.tilt);
}
function Ze(e, o) {
  return De(Le(e, o.tilt), o.transform);
}
function Be(e, o, n) {
  const [t, r, h, f] = o.bounds, l = C([t, r], n), s = C([h, r], n), u = C([t, f], n);
  e.save(), e.transform((s[0] - l[0]) / o.width, (s[1] - l[1]) / o.width, (u[0] - l[0]) / o.height, (u[1] - l[1]) / o.height, l[0], l[1]), e.globalAlpha = 0.92, e.imageSmoothingQuality = "high", e.drawImage(o.image, 0, 0), e.restore();
}
function Ne(e, o, n, t, r, h, f, l, s) {
  const u = Y(n), i = Math.max(5, Oe[o] * h[1] * (o === "person" ? 3 : 1)), a = z(t, s);
  if (o === "person")
    return e.strokeStyle = V(u, -0.4), e.lineWidth = 3, e.beginPath(), e.moveTo(...a), e.lineTo(a[0], a[1] - i), e.stroke(), e.fillStyle = l ? "#FFFDF7" : u, e.beginPath(), e.arc(a[0], a[1] - i, 4, 0, Math.PI * 2), e.fill(), e.stroke(), [a[0], a[1] - i - 4];
  const d = r ?? 0, m = Math.cos(d), y = Math.sin(d), g = (b, w, v) => [[1, 1], [1, -1], [-1, -1], [-1, 1]].map(([$, N]) => z([t[0] + ($ * b / 2 + v) * m - N * w / 2 * y, t[1] + ($ * b / 2 + v) * y + N * w / 2 * m], s)), p = (b, w) => b.map((v) => [v[0], v[1] - w]), E = (b) => {
    e.beginPath(), b.forEach((w, v) => v === 0 ? e.moveTo(...w) : e.lineTo(...w)), e.closePath();
  }, A = (b, w, v, $, N) => {
    const U = p(b, w), H = p(b, v), D = [0, 1, 2, 3].map((I) => {
      const T = (I + 1) % 4;
      return { quad: [U[I], U[T], H[T], H[I]], depth: (U[I][1] + U[T][1]) / 2 };
    }).sort((I, T) => I.depth - T.depth);
    for (const I of D)
      E(I.quad), e.fillStyle = $, e.fill(), e.stroke();
    E(H), e.fillStyle = N, e.fill(), e.stroke();
  }, [c, S] = h, _ = g(c, S, 0);
  if (f && (e.fillStyle = `${u}55`, E(g(c * 1.5, S * 2.2, 0)), e.fill()), l)
    return e.setLineDash([3, 3]), e.strokeStyle = V(u, -0.3), e.lineWidth = 1.2, e.fillStyle = "#FFFDF780", A(_, 0, i * 0.6, "#FFFDF760", "#FFFDF7A0"), e.setLineDash([]), [a[0], a[1] - i];
  if (e.fillStyle = "#14202640", E(_.map((b) => [b[0] + 3, b[1] + 2])), e.fill(), e.strokeStyle = f ? "#0F2A35" : V(u, -0.5), e.lineWidth = f ? 1.6 : 0.8, e.lineJoin = "round", o === "car" || o === "motorcycle" || o === "bicycle")
    A(_, 0, i * 0.55, V(u, -0.25), u), o === "car" && A(g(c * 0.5, S * 0.82, -c * 0.04), i * 0.55, i, "#2A4652", V(u, 0.18));
  else {
    const b = c * 0.22;
    A(g(c - b, S, -b / 2), 0, i, V(u, -0.25), u), A(g(b * 0.9, S * 0.95, c / 2 - b / 2), 0, i * (o === "bus" ? 1 : 0.75), "#2A4652", V(u, 0.15));
  }
  if (r !== null) {
    const b = g(c, S, 0), w = p([b[0], b[1]], i * 0.3);
    e.fillStyle = "#FFF3B0";
    for (const v of w)
      e.beginPath(), e.arc(...v, 1.6, 0, Math.PI * 2), e.fill();
  }
  return [a[0], a[1] - i];
}
const $e = { collision_candidate: "Possible collision", near_miss_candidate: "Possible near miss" };
function he(e) {
  return $e[e.event_type] ?? e.event_type.replaceAll("_", " ");
}
function Ke(e, o, n, t) {
  const r = o.track_ids.flatMap((f) => {
    var s;
    const l = (s = e.steady.get(f)) == null ? void 0 : s.get(n);
    return l === void 0 ? [] : [l.position];
  });
  o.location !== null && r.push(o.location);
  const h = /* @__PURE__ */ new Set();
  for (const [f, l] of e.steady) {
    if (o.track_ids.includes(f)) continue;
    const s = l.get(n);
    s !== void 0 && r.some((u) => Math.hypot(u[0] - s.position[0], u[1] - s.position[1]) <= t) && h.add(f);
  }
  return h;
}
function ue(e, o) {
  const n = e.source_frames[o.start_frame], t = e.source_frames[o.end_frame];
  if (n === void 0 || t === void 0) throw new Error(`Incident ${o.event_id} references frames outside this source video.`);
  return [n.source_time - 1, t.source_time + 1];
}
function xe(e, o, n, t) {
  const [r, h] = ue(e, n), f = n.track_ids.flatMap((l) => [...o.steady.get(l) ?? /* @__PURE__ */ new Map()].filter(([s]) => e.source_frames[s].source_time >= r && e.source_frames[s].source_time <= h).map(([, s]) => s.position));
  return n.location !== null && f.push(n.location), Ee(f, t);
}
function eo(e, o, n, t) {
  const [r, h] = ue(e, n), f = n.track_ids.flatMap((E) => (o.byTrack.get(E) ?? []).filter((A) => A.bbox !== null && A.source_time >= r && A.source_time <= h).map((A) => A.bbox));
  if (f.length === 0) return null;
  const l = e.manifest.source_width, s = e.manifest.source_height, u = Math.min(...f.map((E) => E[0])), i = Math.min(...f.map((E) => E[1])), a = Math.max(...f.map((E) => E[2])), d = Math.max(...f.map((E) => E[3]));
  let m = Math.max((a - u) * 1.8, l * 0.3), y = Math.max((d - i) * 1.8, s * 0.3);
  m / y > t ? y = m / t : m = y * t, m = Math.min(m, l), y = Math.min(y, s);
  const g = Math.min(l - m / 2, Math.max(m / 2, (u + a) / 2)), p = Math.min(s - y / 2, Math.max(y / 2, (i + d) / 2));
  return [g - m / 2, p - y / 2, g + m / 2, p + y / 2];
}
function Ue(e, o, n, t) {
  if (o.location === null) return;
  const r = C(o.location, t), h = n >= o.start_frame && n <= o.end_frame;
  if (e.strokeStyle = "#C2412D", e.fillStyle = h ? "#C2412D33" : "#C2412D14", e.lineWidth = h ? 3 : 2, e.setLineDash(h ? [] : [5, 4]), e.beginPath(), e.arc(...r, h ? 26 : 20, 0, Math.PI * 2), e.fill(), e.stroke(), e.setLineDash([]), h) for (let f = 0; f < 8; f += 1) {
    const l = f * Math.PI / 4;
    e.beginPath(), e.moveTo(r[0] + Math.cos(l) * 30, r[1] + Math.sin(l) * 30), e.lineTo(r[0] + Math.cos(l) * 40, r[1] + Math.sin(l) * 40), e.stroke();
  }
}
function oo(e, o, n, t, r, h, f, l, s = null, u = null) {
  var N, U, H, D, I, T, R, P, L, O;
  const i = e.getTransform().a, a = e.canvas.width / i, d = e.canvas.height / i, m = ((N = o.presentation) == null ? void 0 : N.coordinate_space) === "image_plane", y = { ...we(r, a, d, h), flipY: m }, g = f.tilt && !m ? We(a, d) : null, p = g === null ? y : { ...y, scale: y.scale * 1.3 }, E = f.photo && s !== null && (g === null || s.rectified) ? s : null;
  if (e.clearRect(0, 0, a, d), e.fillStyle = o.manifest.case_id.startsWith("demo-") ? "#ABC661" : m ? "#ECEEE9" : "#DDE6CA", e.fillRect(0, 0, a, d), e.save(), g !== null) {
    const [M, k, F, B] = g.matrix;
    e.transform(M, F, k, B, g.center[0] - M * g.center[0] - k * g.center[1], g.center[1] - F * g.center[0] - B * g.center[1]);
  }
  o.manifest.case_id.startsWith("demo-") && Re(e, r, p), E !== null ? Be(e, E, p) : Ae(e, r, p, f.features);
  const A = o.source_frames[t].source_time;
  if (u !== null ? (Ue(e, u.event, t, p), f.paths && te(e, ke(n, u.event.track_ids), t, A, p, l, f.trailSeconds)) : f.paths && te(e, n, t, A, p, l, f.trailSeconds), f.markers) for (const M of o.markers.markers) {
    if (M.position === null || M.source_frame > t) continue;
    const k = C(M.position, p);
    e.fillStyle = "#B34E3E", e.beginPath(), e.arc(...k, 7, 0, Math.PI * 2), e.fill(), e.strokeStyle = "#FFF", e.lineWidth = 2, e.stroke();
  }
  e.restore();
  const c = [], S = [], _ = new Map((n.byFrame.get(t) ?? []).map((M) => [M.track_id, M])), b = [...n.steady].flatMap(([M, k]) => {
    const F = k.get(t);
    return F === void 0 ? [] : [{ id: M, point: F, screen: z(C(F.position, p), g) }];
  }).sort((M, k) => g !== null ? M.screen[1] - k.screen[1] : +(M.id === l) - +(k.id === l) || M.point.position[1] - k.point.position[1]);
  for (const { id: M, point: k, screen: F } of b) {
    const B = ((U = _.get(M)) == null ? void 0 : U.class_name) ?? ((D = (H = n.byTrack.get(M)) == null ? void 0 : H[0]) == null ? void 0 : D.class_name) ?? "car", q = n.qualityFlags.get(`${t}:${M}`), j = F[0] < 0 || F[0] > a || F[1] < 0 || F[1] > d;
    if (j) continue;
    const G = F;
    e.globalAlpha = u != null && u.faded.has(M) ? 0.35 : l === null || M === l ? 1 : 0.22;
    const de = ((I = o.quality) == null ? void 0 : I.scale_verified) === !0 && !(q != null && q.some((X) => X === "outside_validity_area" || X === "validity_area_unassessed")), Z = ((T = o.presentation) == null ? void 0 : T.vehicle_width) ?? null, K = de ? [le[B][1] * p.scale, le[B][0] * p.scale] : Z !== null ? [re[B][0] * Z * p.scale, re[B][1] * Z * p.scale] : Pe[B], me = C(k.position, p);
    let ee = G;
    j ? (e.fillStyle = Y(M), e.beginPath(), e.arc(...G, 6, 0, Math.PI * 2), e.fill()) : g !== null ? ee = Ne(e, B, M, me, k.heading === null ? null : se(k.position, k.heading, p), K, M === l, k.filled, g) : Ce(e, B, M, G, se(k.position, k.heading, p), K, M === l, k.filled, k.axisOnly === !0), q != null && q.some((X) => ["abrupt_box_change", "low_detection_confidence", "short_track"].includes(X)) && (e.strokeStyle = "#B87813", e.lineWidth = 1.5, e.setLineDash([2, 3]), e.beginPath(), e.arc(...G, K[0] * 0.6, 0, Math.PI * 2), e.stroke(), e.setLineDash([])), (((R = _.get(M)) == null ? void 0 : R.provenance) === "reviewer" || ((P = _.get(M)) == null ? void 0 : P.state) === "manual") && (e.fillStyle = Y(M), e.font = "bold 9px system-ui", e.fillText("R", G[0] + 10, G[1] + 12)), c.push({ trackId: M, point: ee });
  }
  if (f.labels) for (const M of c) {
    if (u != null && u.faded.has(M.trackId)) continue;
    e.globalAlpha = l === null || M.trackId === l ? 1 : 0.22;
    const k = M.point[0] === 20 || M.point[0] === a - 20 || M.point[1] === 25 || M.point[1] === d - 55;
    S.push(Ie(e, `#${M.trackId}${k ? " ↗" : ""}`, M.point, S, a, d));
  }
  if (e.globalAlpha = 1, u !== null && u.event.location !== null) {
    const M = z(C(u.event.location, p), g), k = t >= u.event.start_frame && t <= u.event.end_frame, F = `${he(u.event)} · frame ${u.event.peak_frame} · proposal`;
    e.font = "600 12px system-ui";
    const B = e.measureText(F).width + 16, q = Math.max(8, Math.min(a - B - 8, M[0] - B / 2)), j = Math.min(d - 80, M[1] + (k ? 46 : 30));
    e.fillStyle = k ? "#C2412D" : "#FFFFFFE8", e.beginPath(), e.roundRect(q, j, B, 22, 6), e.fill(), e.fillStyle = k ? "#FFF" : "#9A3324", e.fillText(F, q + 8, j + 15);
  }
  e.fillStyle = "#596461", e.font = "12px system-ui";
  const w = m ? "IMAGE COORDINATES · ROAD LAYOUT REQUIRED" : ((L = o.quality) == null ? void 0 : L.scale_verified) === !0 ? "MEASURED ROAD PLANE · ILLUSTRATIVE VEHICLES" : "INFERRED ROAD PLANE · UNMEASURED", v = [u === null ? null : "INCIDENT FOCUS", E === null ? null : E.rectified ? "ROAD PHOTO, INFERRED TOP-DOWN" : "CAMERA IMAGE PLANE, NOT TOP-DOWN", g === null ? null : "TILTED VIEW", f.smoothed ? "SMOOTHED DISPLAY" : "SOURCE-FRAME POSITIONS"].filter(Boolean).join(" · "), $ = w;
  if (e.fillStyle = "#FCFDF3ED", e.beginPath(), e.roundRect(10, 9, Math.min(a - 20, e.measureText($).width + 22), 26, 8), e.fill(), e.fillStyle = "#46544A", e.fillText($, 20, 25, Math.max(1, a - 40)), e.fillStyle = "#526453", e.font = "10px system-ui", e.fillText(v, 20, d - 12, Math.max(1, a - 40)), r.mode === "metric" && ((O = o.quality) == null ? void 0 : O.scale_verified) === !0 && g === null) {
    const M = 100 / p.scale, k = 10 ** Math.floor(Math.log10(M)), F = Math.max(k, Math.floor(M / k) * k);
    e.strokeStyle = "#596461", e.lineWidth = 2, e.beginPath(), e.moveTo(22, d - 25), e.lineTo(22 + F * p.scale, d - 25), e.stroke(), e.fillText(`${Number(F.toPrecision(2))} m`, 22, d - 34);
  }
  return { transform: p, hits: c, tilt: g };
}
function He(e) {
  if ("videoWidth" in e) return [e.videoWidth, e.videoHeight];
  if ("naturalWidth" in e) return [e.naturalWidth, e.naturalHeight];
  if ("displayWidth" in e) return [e.displayWidth, e.displayHeight];
  if ("width" in e && typeof e.width == "number" && typeof e.height == "number") return [e.width, e.height];
  throw new Error("The evidence image does not expose numeric pixel dimensions.");
}
function no(e, o, n, t, r, h, f = null, l = null, s = null) {
  const u = e.getTransform().a, i = e.canvas.width / u, a = e.canvas.height / u, [d, m] = f === null ? [0, 0] : [f[0], f[1]], y = f === null ? n.manifest.source_width : f[2] - f[0], g = f === null ? n.manifest.source_height : f[3] - f[1], p = Math.min(i / y, a / g), E = (i - y * p) / 2 - d * p, A = (a - g * p) / 2 - m * p, c = E + d * p, S = A + m * p, [_, b] = He(o), w = _ / n.manifest.source_width, v = b / n.manifest.source_height;
  e.fillStyle = "#17232D", e.fillRect(0, 0, i, a), e.drawImage(o, d * w, m * v, y * w, g * v, c, S, y * p, g * p), e.save(), e.beginPath(), e.rect(c, S, y * p, g * p), e.clip();
  const $ = new Set((l == null ? void 0 : l.event.track_ids) ?? []), N = (D, I) => [E + D * p, A + I * p];
  if (l !== null) {
    e.beginPath(), e.rect(c, S, y * p, g * p);
    for (const T of t.byFrame.get(r) ?? []) {
      if (T.bbox === null || !$.has(T.track_id)) continue;
      const [R, P] = N(T.bbox[0], T.bbox[1]), [L, O] = N(T.bbox[2], T.bbox[3]), M = 14;
      e.roundRect(R - M, P - M, L - R + 2 * M, O - P + 2 * M, 10);
    }
    e.fillStyle = "rgba(12, 20, 28, 0.5)", e.fill("evenodd"), e.lineCap = "round", e.lineJoin = "round";
    for (const T of $) {
      const R = (t.byTrack.get(T) ?? []).filter((P) => P.bbox !== null && P.source_frame <= r && P.source_time >= n.source_frames[r].source_time - 3);
      for (let P = 1; P < R.length; P += 1) {
        const L = R[P - 1], O = R[P];
        if (O.source_frame !== L.source_frame + 1) continue;
        const M = N((L.bbox[0] + L.bbox[2]) / 2, L.bbox[3]), k = N((O.bbox[0] + O.bbox[2]) / 2, O.bbox[3]);
        e.setLineDash(L.state === "interpolated" || O.state === "interpolated" ? [4, 5] : []), e.beginPath(), e.moveTo(...M), e.lineTo(...k), e.strokeStyle = "#FFFFFF90", e.lineWidth = 5, e.stroke(), e.strokeStyle = Y(T), e.lineWidth = 2.5, e.stroke();
      }
    }
    e.setLineDash([]), e.globalAlpha = 1, e.lineCap = "butt", e.lineJoin = "miter";
    const D = l.event, I = (t.byTrack.get(D.track_ids[0]) ?? []).length ? D.track_ids.map((T) => (t.byTrack.get(T) ?? []).find((R) => R.source_frame === D.peak_frame && R.bbox !== null)) : [];
    if (I.length > 1 && I.every((T) => T !== void 0)) {
      const T = I.map((F) => N((F.bbox[0] + F.bbox[2]) / 2, F.bbox[3])), R = [T.reduce((F, B) => F + B[0], 0) / T.length, Math.max(...T.map((F) => F[1]))], P = r >= D.start_frame && r <= D.end_frame;
      e.strokeStyle = "#FF5A43", e.lineWidth = P ? 3.5 : 2.5, e.setLineDash([6, 5]), e.beginPath(), T.forEach((F, B) => {
        B === 0 ? e.moveTo(...F) : e.lineTo(...F);
      }), e.stroke(), e.setLineDash([]), e.fillStyle = "#FF5A43";
      for (const F of T)
        e.beginPath(), e.arc(...F, P ? 6 : 4.5, 0, Math.PI * 2), e.fill();
      const L = `${he(D)} · closest at frame ${D.peak_frame} · proposal`;
      e.font = "600 12px system-ui";
      const O = e.measureText(L).width + 16, M = Math.max(c + 6, Math.min(c + y * p - O - 6, R[0] - O / 2)), k = Math.min(S + g * p - 60, R[1] + 16);
      e.fillStyle = P ? "#C2412D" : "#FFFFFFEE", e.beginPath(), e.roundRect(M, k, O, 22, 6), e.fill(), e.fillStyle = P ? "#FFF" : "#9A3324", e.fillText(L, M + 8, k + 15);
    }
  }
  const U = [];
  for (const D of t.byFrame.get(r) ?? []) {
    if (D.bbox === null || l !== null && !$.has(D.track_id)) continue;
    const [I, T, R, P] = D.bbox, L = E + I * p, O = A + T * p;
    e.globalAlpha = l != null && l.faded.has(D.track_id) ? 0.3 : h === null || h === D.track_id ? 1 : 0.25, e.strokeStyle = Y(D.track_id), e.lineWidth = h === D.track_id ? 3 : 2, e.setLineDash(D.state === "interpolated" ? [5, 5] : []), e.strokeRect(L, O, (R - I) * p, (P - T) * p), e.setLineDash([]), e.fillStyle = Y(D.track_id), e.fillRect(L, Math.max(A, O - 22), 58, 22), e.fillStyle = "#FFF", e.font = "bold 12px system-ui", e.fillText(`#${D.track_id}${D.provenance === "reviewer" ? " · R" : ""}`, L + 5, Math.max(A, O - 22) + 16), U.push({ trackId: D.track_id, point: [E + (I + R) * p / 2, A + (T + P) * p / 2], bounds: [L, O, E + R * p, A + P * p] });
  }
  s !== null && Ye(e, s, r, N, c, S), e.restore(), e.globalAlpha = 1;
  const H = `SOURCE FRAME ${r} · ${n.source_frames[r].source_time.toFixed(3)} s${f === null ? "" : " · ZOOMED TO INCIDENT AREA"}`;
  return e.font = "12px system-ui", e.fillStyle = "#101A27C0", e.fillRect(10, a - 36, e.measureText(H).width + 16, 26), e.fillStyle = "#FFF", e.fillText(H, 18, a - 18), U;
}
const qe = {
  kept: { color: "#1F8A5B", label: "kept" },
  relinked: { color: "#2F6FB5", label: "re-linked" },
  estimated: { color: "#B7791F", label: "estimated" },
  uncertain: { color: "#C2412D", label: "uncertain · gap" }
};
function to(e) {
  if (!e.available || e.crash_frame === void 0 || e.boxes === void 0 || e.states === void 0) return null;
  const o = new Map(Object.entries(e.states).map(([h, f]) => [Number(h), f])), n = /* @__PURE__ */ new Map(), t = (h, f) => {
    const l = n.get(h);
    l === void 0 ? n.set(h, [f]) : l.push(f);
  };
  for (const [h, f, l, s, u, i, a] of e.boxes) t(h, { id: f, box: [l, s, u, i], estimated: !1, interpolated: a });
  for (const [h, f, l, s, u, i] of e.estimates ?? []) t(h, { id: f, box: [l, s, u, i], estimated: !0, interpolated: !1 });
  const r = [...n.keys()];
  return r.length === 0 ? null : { runId: e.run_id ?? "", crashFrame: e.crash_frame, first: Math.min(...r), last: Math.max(...r), states: o, byFrame: n };
}
function Ye(e, o, n, t, r, h) {
  if (n < o.first || n > o.last) return;
  e.globalAlpha = 1, e.font = "600 11px system-ui";
  for (const s of o.byFrame.get(n) ?? []) {
    const u = o.states.get(s.id);
    if (u === void 0) continue;
    const i = qe[u], [a, d] = t(s.box[0], s.box[1]), [m, y] = t(s.box[2], s.box[3]);
    e.strokeStyle = i.color, e.lineWidth = 2, e.setLineDash(s.estimated || s.interpolated ? [4, 4] : []), e.strokeRect(a - 3, d - 3, m - a + 6, y - d + 6), e.setLineDash([]);
    const g = `C${s.id} · ${i.label}${s.estimated ? " · estimate, not observed" : ""}`, p = e.measureText(g).width + 10;
    e.fillStyle = i.color, e.fillRect(a - 3, y + 3, p, 17), e.fillStyle = "#FFF", e.fillText(g, a + 2, y + 15);
  }
  const l = `${n === o.crashFrame ? "IMPACT FRAME · " : n < o.crashFrame ? "BEFORE IMPACT · " : "AFTER IMPACT · "}crash-window identities (proposals; C-numbers are not replay track numbers)`;
  e.font = "600 12px system-ui", e.fillStyle = "#101A27D0", e.fillRect(r + 8, h + 8, e.measureText(l).width + 16, 24), e.fillStyle = n === o.crashFrame ? "#FFB4A6" : "#FFF", e.fillText(l, r + 16, h + 25);
}
function lo(e, o, n, t, r) {
  var h, f;
  e.fillStyle = "#F8F6EF", e.fillRect(0, 0, 1920, 1080), e.fillStyle = "#17333E", e.font = "600 30px system-ui", e.fillText("MINIVISION / INCIDENT RECONSTRUCTION", 48, 62), e.font = "18px system-ui", e.fillStyle = "#687773", e.fillText(`${t.manifest.case_id} · frame ${r} · source ${t.source_frames[r].source_time.toFixed(3)} s`, 48, 99), e.fillText("CAMERA EVIDENCE", 48, 151), e.fillText(((h = t.presentation) == null ? void 0 : h.coordinate_space) === "image_plane" ? "IMAGE-SPACE TRAJECTORIES · UNMEASURED" : ((f = t.quality) == null ? void 0 : f.scale_verified) === !0 ? "BIRD’S-EYE ROAD PLANE" : "INFERRED ROAD LAYOUT · UNMEASURED", 812, 151), e.drawImage(n, 48, 175, 720, 790), e.drawImage(o, 812, 175, 1060, 790), e.font = "18px system-ui", e.fillText("Positions smoothed for display   •   Hollow: gap up to 0.5 s bridged   •   R: reviewer   •   Gaps: unavailable   •   Icons are symbolic", 48, 1028);
}
export {
  qe as CRASH_STATE_STYLE,
  ce as DEFAULT_OPTIONS,
  Ve as DEFAULT_VIEW,
  _e as MAX_FILL_SECONDS,
  ke as displayIndex,
  he as eventName,
  Ee as fittedBounds,
  ze as heading,
  xe as incidentBounds,
  eo as incidentCrop,
  Ke as incidentNeighbours,
  je as indexBundle,
  to as indexCrashIdentity,
  Ge as initialDrawOptions,
  we as mapTransform,
  be as markedTrackIds,
  no as renderCamera,
  lo as renderComparison,
  oo as renderMap,
  Ze as screenToWorld,
  Je as smoothedIndex,
  Fe as steadyTrack,
  z as tiltPoint,
  C as toScreen,
  De as toWorld,
  Y as trackColor,
  Le as untiltPoint,
  Xe as untiltVector,
  Qe as worldToScreen
};
