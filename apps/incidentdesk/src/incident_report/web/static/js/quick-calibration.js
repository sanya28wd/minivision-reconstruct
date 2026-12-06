"use strict";
// Quick road-plane setup: four clicked corners of a road rectangle + an assumed lane width fill the calibration form.
// Coordinates are expressed in lane widths (relative units): an assumed lane width cannot establish measured metres,
// so the result stays exploratory and report approval remains blocked by the existing quality checks.
(() => {
  const panel = document.getElementById("quick-calibration");
  const image = document.getElementById("calibration-source");
  if (!panel || !image) return;
  const target = document.getElementById("point-target");
  const status = document.getElementById("quick-status");
  const labels = ["Near left", "Near right", "Far right", "Far left"];
  let points = [];

  const frame = document.createElement("span");
  frame.className = "quick-frame";
  image.replaceWith(frame);
  frame.append(image);
  const layer = document.createElement("span");
  layer.className = "quick-layer";
  frame.append(layer);

  function draw() {
    layer.replaceChildren();
    points.forEach(([x, y], i) => {
      const dot = document.createElement("span");
      dot.className = "quick-dot";
      dot.textContent = String(i + 1);
      dot.title = labels[i];
      dot.style.left = `${(100 * x) / image.naturalWidth}%`;
      dot.style.top = `${(100 * y) / image.naturalHeight}%`;
      layer.append(dot);
    });
    const next = points.length < 4 ? `Click point ${points.length + 1}: ${labels[points.length].toLowerCase()} corner.` : "Four corners set. Enter the distances, then fill the form.";
    status.textContent = target.value === "quick" ? next : "Choose “Quick setup corners” above the image to start clicking.";
    document.getElementById("quick-fill").disabled = points.length !== 4;
  }

  image.addEventListener("click", (event) => {
    if (target.value !== "quick") return;
    if (points.length === 4) points = [];
    const rect = image.getBoundingClientRect();
    points.push([(event.clientX - rect.left) * image.naturalWidth / rect.width, (event.clientY - rect.top) * image.naturalHeight / rect.height]);
    draw();
  });
  target.addEventListener("change", draw);
  function clearFilled() {
    // Stale corners must never reach the form: a restart empties what an earlier fill wrote.
    const form = document.querySelector("form[action$='/calibration']");
    form.querySelector("#control_text").value = "";
    form.querySelector("#validation_text").value = "";
  }
  document.getElementById("quick-start").addEventListener("click", () => { target.value = "quick"; points = []; clearFilled(); draw(); image.scrollIntoView({ block: "center", behavior: "smooth" }); });
  document.getElementById("quick-reset").addEventListener("click", () => { points = []; clearFilled(); draw(); });

  function inOrder(corners) {
    // Near left → near right → far right → far left traces a convex outline without crossing.
    const turns = corners.map((a, i) => {
      const b = corners[(i + 1) % 4], c = corners[(i + 2) % 4];
      return (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]);
    });
    return turns.every(t => t > 0) || turns.every(t => t < 0);
  }

  function intersection(a, b, c, d) {
    // Where diagonal a–c meets diagonal b–d. A projective map keeps this point at the rectangle centre.
    const [x1, y1] = a, [x2, y2] = c, [x3, y3] = b, [x4, y4] = d;
    const den = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4);
    if (Math.abs(den) < 1e-9) return null;
    const t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / den;
    return [x1 + t * (x2 - x1), y1 + t * (y2 - y1)];
  }

  document.getElementById("quick-fill").addEventListener("click", () => {
    const laneWidth = Number(document.getElementById("quick-lane-width").value);
    const lanes = Number(document.getElementById("quick-lanes").value);
    const length = Number(document.getElementById("quick-length").value);
    if (!(laneWidth > 0) || !(lanes > 0) || !(length > 0)) { status.textContent = "Enter a lane width, the number of lanes between your lines, and the near-to-far distance."; return; }
    const centre = inOrder(points) ? intersection(...points) : null;
    if (centre === null || centre[0] < 0 || centre[1] < 0 || centre[0] > image.naturalWidth || centre[1] > image.naturalHeight) { status.textContent = "Those corners cross over or are out of order. Clear corners, then click near left, near right, far right, far left."; return; }
    const width = lanes; // lane widths
    const depth = length / laneWidth; // lane widths
    const world = [[0, 0], [width, 0], [width, depth], [0, depth]];
    const row = ([x, y], [u, v]) => `${x.toFixed(1)},${y.toFixed(1)},${u.toFixed(4)},${v.toFixed(4)}`;
    const form = document.querySelector("form[action$='/calibration']");
    form.querySelector("#control_text").value = points.map((p, i) => row(p, world[i])).join("\n");
    form.querySelector("#validation_text").value = row(centre, [width / 2, depth / 2]);
    form.querySelector("[name=validation_tolerance]").value = "0.05";
    form.querySelector("[name=mode]").value = "non_metric";
    form.querySelector("[name=world_unit]").value = "relative_units";
    form.querySelector("[name=scale_basis]").value = "assumed";
    form.querySelector("[name=measurement_reference]").value =
      `Quick setup: four clicked corners of a road rectangle. Width assumed as ${lanes} lane(s) of ${laneWidth} m; ` +
      `near-to-far distance estimated by the reviewer as ${length} m. Units are lane widths (relative), not measured metres. ` +
      "The validation point is the diagonal intersection, a geometric self-check only, not an independent measurement. Exploratory.";
    status.textContent = "Calibration form filled. Add your name and a note, tick the camera checks you verified, then Validate & save.";
    form.scrollIntoView({ block: "start", behavior: "smooth" });
  });
  image.complete ? draw() : image.addEventListener("load", draw);
})();
