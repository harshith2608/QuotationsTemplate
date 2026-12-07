// Cabinet designer (Workshop, app/workshop.py): a front view drawn to scale. Ported from the One Furniture app.
// The box can be split into sections (a divider between each); every section has its own doors, shelves,
// drawers and hanging rod. Tap a section to change it, drag a divider to resize, flip doors open / closed.
// Every size inside is mm (cfg.u = 1); cfg.fmt / cfg.parseW show and read them in the business's size unit.
// Drawer heights are kept as mm text ("250, auto") and shown in the business's unit.
//
//   const d = CabDesign(el, {editable, onChange(), onHover(key|null)})
//   d.set(cfg, design)   cfg: {W, H (mm), type, style {top, drawers, legs}, cut, back, fmt(mm), parseW(txt), parseH(txt), u, snap}
//                        design: {layout} or {shutters, drawers, shelves, drawer_heights}
//   d.value()  d.summary()  d.highlight(keys)  d.view("open"|"closed")  d.idea(i)
//   CabDesign.partKeys("Shelf – sections 1, 3") → ["shelf:0", "shelf:2"]  (cut list row → boards in the drawing)
window.CabDesign = function (root, opts) {
  opts = opts || {};
  const edit = !!opts.editable;
  const NS = "http://www.w3.org/2000/svg";
  const esc = (t) => String(t ?? "").replace(/[&<>"]/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
  const FIN = CabDesign.FINISHES;
  let cfg = null, secs = [], sel = 0, closed = opts.open ? false : !edit, drag = null, finish = "Frosty white", lit = null;
  const uid = Math.random().toString(36).slice(2, 8);

  root.classList.add("cabd");
  root.innerHTML = (edit ? `<div class="cabd-top">
      <div class="cabd-step"><span>Sections</span><button type="button" data-a="sec-" aria-label="Fewer sections">−</button><b data-v="nsec">1</b><button type="button" data-a="sec+" aria-label="More sections">+</button></div>
      <div class="cabd-fin" role="group" aria-label="Shutter finish">${Object.keys(FIN).map((f) => `<button type="button" data-fin="${esc(f)}" title="${esc(f)}" aria-label="${esc(f)}" style="--sw:${FIN[f].door};--sw2:${FIN[f].door2}"></button>`).join("")}</div>
      <div class="cabd-view"><button type="button" data-a="open" class="on">Doors open</button><button type="button" data-a="closed">Closed</button></div>
    </div>
    <div class="cabd-ideas"></div>` : "") +
    `<div class="cabd-pic"></div>` +
    (edit ? `<div class="cabd-sec"></div>` : "");
  const pic = root.querySelector(".cabd-pic");

  // ------------------------------------------------------------------ geometry (mm)
  function geo() {
    const c = cfg.cut || {}, T = +c.carcass_thk || 18, W = cfg.W, H = cfg.H, n = secs.length;
    const room = W - 2 * T - (n - 1) * T;
    const fixed = secs.reduce((a, s) => a + (s.w || 0), 0), free = secs.filter((s) => !s.w).length;
    const rest = free ? (room - fixed) / free : 0;
    const ws = secs.map((s) => (s.w ? s.w : rest));
    if (!free) ws[n - 1] += room - fixed;
    const xs = [];
    let x = T;
    ws.forEach((w) => { xs.push(x); x += w + T; });
    const inset = c.shutter_fit === "inset", front = (cfg.style || {}).drawers === "Front";
    // the part of the front each section's doors / drawer fronts cover
    const fr = ws.map((w, i) => inset ? [xs[i], w] : [i === 0 ? 0 : xs[i] - T / 2, w + (i === 0 ? T : T / 2) + (i === n - 1 ? T : T / 2)]);
    return {T, W, H, n, ws, xs, fr, inset, front};
  }
  function drawerSlots(s, g) {
    const k = s.drawers;
    if (!k) return [];
    const typed = String(s.drawer_heights || "").split(/[,;/+]+/).map((t) => t.trim()).filter(Boolean)
      .map((t) => (/^auto$/i.test(t) ? null : Number(t)));
    const hs = typed.length === 1 ? Array(k).fill(typed[0]) : typed.slice(0, k);
    const openH = g.inset ? g.H - 2 * g.T : g.H;
    while (hs.length < k) hs.push(null);
    let def;
    if (g.front) {
      const given = hs.filter((h) => h > 0);
      def = s.doors ? (+cfg.cut.top_drawer_h || 150) : (openH - given.reduce((a, b) => a + b, 0)) / Math.max(1, k - given.length);
    } else def = +cfg.cut.inner_front_h || 160;
    return hs.map((h) => (h > 0 ? h : def));
  }
  // Where everything in a section sits. y is measured down (mm); saved positions are heights above the cabinet floor.
  function inner(s, g) {
    const T = g.T, H = g.H, floorY = H - T, ceilY = T, innerH = floorY - ceilY;
    const slots = drawerSlots(s, g), sum = slots.reduce((a, b) => a + b, 0);
    const faceOnly = !!(g.front && !s.doors && s.drawers), faceTop = s.faceAt !== "bottom";
    let lo = ceilY, hi = floorY, dTop = null, dBot = null;
    if (g.front && s.doors && slots.length) {
      if (faceTop) lo = Math.max(ceilY, (g.inset ? T : 0) + sum);
      else hi = Math.min(floorY, (g.inset ? H - T : H) - sum);
    }
    if (!g.front && slots.length) {
      const at = Math.max(0, Math.min(innerH - sum, s.drawerAt || 0));
      dBot = floorY - at; dTop = dBot - sum;
    }
    const k = faceOnly ? 0 : s.shelves;
    let ys = [];
    if (k && s.shelfAt && s.shelfAt.length === k) ys = s.shelfAt.map((p) => floorY - p + T / 2);
    else if (k) {
      const a = lo, b = dTop !== null ? dTop : hi, region = b - a;   // free space above the drawers
      if (s.rod) { const gap = Math.min(400, region / (k + 3)); for (let j = 1; j <= k; j++) ys.push(a + gap * j); }
      else for (let j = 1; j <= k; j++) ys.push(a + (region * j) / (k + 1));
    }
    ys.sort((a, b) => a - b);
    let rodY = null;
    if (s.rod && !faceOnly) {
      if (s.rodAt != null) rodY = floorY - s.rodAt;
      else { const above = ys.filter((y) => y < (dTop ?? hi) - 400); rodY = (above.length ? above[above.length - 1] + T / 2 : lo) + 80; }
    }
    return {slots, sum, faceOnly, faceTop, lo, hi, dTop, dBot, ys, rodY, floorY, ceilY, innerH};
  }
  const posOf = (y, g) => g.H - g.T - y + g.T / 2;   // a shelf's centre y → height of its top above the floor

  // ------------------------------------------------------------------ drawing
  function el(tag, a, parent) {
    const e = document.createElementNS(NS, tag);
    for (const k in a) if (a[k] !== undefined && a[k] !== null) e.setAttribute(k, a[k]);
    if (parent) parent.appendChild(e);
    return e;
  }

  function draw() {
    const g = geo(), {T, W, H} = g, F = FIN[finish] || FIN["Frosty white"];
    const name = (cfg.type || "").toLowerCase(), style = cfg.style || {};
    const counter = style.top === "Rails" ? (/vanity/.test(name) ? "#ece8e1" : "#3a3b40") : null;
    const legs = +style.legs > 0 ? 110 : 0;
    const fs = Math.max(W, H, 900) / 24, pad = fs * 2.7, cTop = counter ? 40 : 0;
    pic.innerHTML = "";
    const vb = [-pad, -pad - cTop, W + pad * 1.5, H + pad * (edit ? 2.6 : 2.1) + cTop + legs];
    const svg = el("svg", {viewBox: vb.join(" "), class: "cabd-svg" + (closed ? " closed" : "") + (g.inset ? " inset" : ""),
                           role: "img", "aria-label": `Drawing of the ${cfg.type || "cabinet"}`}, pic);
    svg.style.setProperty("--handle", F.handle);
    const defs = el("defs", {}, svg);
    const grad = (id, a, b, x2, y2) => { const lg = el("linearGradient", {id: id + uid, x1: 0, y1: 0, x2: x2 ?? 0, y2: y2 ?? 1}, defs);
      el("stop", {offset: "0", "stop-color": a}, lg); el("stop", {offset: "1", "stop-color": b}, lg); };
    grad("in", "#f1e6d3", "#e2d0b3");
    grad("door", F.door, F.door2, 1, 1);
    grad("rod", "#e3e6ea", "#8d949c");
    const shadow = el("filter", {id: "sh" + uid, x: "-10%", y: "-10%", width: "120%", height: "130%"}, defs);
    el("feDropShadow", {dx: 0, dy: fs * .25, stdDeviation: fs * .35, "flood-color": "#3d3346", "flood-opacity": .18}, shadow);

    const lbl = (x, y, t, a, parent) => { const e = el("text", Object.assign({x, y, "font-size": fs, "text-anchor": "middle"}, a || {}), parent || svg); e.textContent = t; return e; };
    const dim = (x1, y1, x2, y2, t, cls) => {
      const gd = el("g", {class: "dimg" + (cls ? " " + cls : "")}, svg);
      el("line", {x1, y1, x2, y2, class: "dim"}, gd);
      const tk = fs * .3;
      if (y1 === y2) {
        el("line", {x1, y1: y1 - tk, x2: x1, y2: y1 + tk, class: "dim"}, gd); el("line", {x1: x2, y1: y2 - tk, x2, y2: y2 + tk, class: "dim"}, gd);
        lbl((x1 + x2) / 2, y1 - fs * .35, t, {}, gd);
      } else {
        el("line", {x1: x1 - tk, y1, x2: x1 + tk, y2: y1, class: "dim"}, gd); el("line", {x1: x2 - tk, y1: y2, x2: x2 + tk, y2, class: "dim"}, gd);
        const cx = x1 - fs * .45, cy = (y1 + y2) / 2; lbl(cx, cy, t, {transform: `rotate(-90 ${cx} ${cy})`}, gd);
      }
    };
    // floor + overall sizes
    el("line", {x1: -pad * .6, y1: H + legs, x2: W + pad * .4, y2: H + legs, class: "floor"}, svg);
    dim(0, -pad * .45 - cTop, W, -pad * .45 - cTop, cfg.fmt(W));
    dim(-pad * .45, 0, -pad * .45, H, cfg.fmt(H));

    const body = el("g", {filter: `url(#sh${uid})`}, svg);
    if (legs) [T * 2, W - T * 2 - 44].forEach((x) => el("rect", {x, y: H, width: 44, height: legs, rx: 8, class: "leg"}, body));
    // the box: back panel (or the wall), sides, top / rails, bottom, dividers
    el("rect", {x: 0, y: 0, width: W, height: H, fill: `url(#in${uid})`, class: "inside", "data-key": cfg.back === false ? null : "back"}, body);
    if (cfg.back === false) el("rect", {x: T, y: T, width: W - 2 * T, height: H - 2 * T, class: "wall"}, body);
    const over = (cfg.cut || {}).joint === "over";
    const part = (a, key, parent) => el("rect", Object.assign({class: "board", "data-key": key}, a), parent || body);
    part({x: 0, y: over ? T : 0, width: T, height: over ? H - 2 * T : H}, "side");
    part({x: W - T, y: over ? T : 0, width: T, height: over ? H - 2 * T : H}, "side");
    part({x: over ? 0 : T, y: H - T, width: over ? W : W - 2 * T, height: T}, "bottom");
    if (style.top === "Rails") part({x: over ? 0 : T, y: 0, width: over ? W : W - 2 * T, height: T, class: "board rail"}, "rail");
    else part({x: over ? 0 : T, y: 0, width: over ? W : W - 2 * T, height: T}, "top");
    if (counter) el("rect", {x: -20, y: -cTop, width: W + 40, height: cTop, rx: 6, fill: counter, class: "counter"}, body);
    for (let i = 0; i < g.n - 1; i++) part({x: g.xs[i] + g.ws[i], y: T, width: T, height: H - 2 * T}, "divider");

    const doorsLayer = el("g", {class: "doors"}, svg);
    secs.forEach((s, i) => {
      const x = g.xs[i], w = g.ws[i], yTop = T, yBot = H - T;
      const grp = el("g", {class: "sec" + (edit && i === sel ? " sel" : ""), "data-i": i}, body);
      el("rect", {x, y: yTop, width: Math.max(0, w), height: yBot - yTop, class: "hit"}, grp);
      const L = inner(s, g), slots = L.slots, slotSum = L.sum;
      // drawers behind the doors – a stack that can sit anywhere (drag it)
      if (!g.front && slots.length) {
        const st = el("g", {"data-drag": `drawer:${i}`, class: "drag"}, grp);
        let y = L.dBot;
        slots.forEach((h) => {
          y -= h;
          const dg = el("g", {"data-key": `drawer:${i}`, class: "drw"}, st);
          el("rect", {x: x + 8, y: y + 4, width: Math.max(0, w - 16), height: h - 8, rx: 6, class: "drawer"}, dg);
          el("rect", {x: x + w / 2 - Math.min(90, w * .18), y: y + h / 2 - 5, width: Math.min(180, w * .36), height: 10, rx: 5, class: "pull"}, dg);
        });
      }
      L.ys.forEach((y, j) => {
        const sg = el("g", {"data-drag": `shelf:${i}:${j}`, class: "drag"}, grp);
        part({x, y: y - T / 2, width: Math.max(0, w), height: T, class: "board shelf"}, `shelf:${i}`, sg);
        if (edit) el("rect", {x, y: y - T / 2 - 25, width: Math.max(0, w), height: T + 50, class: "grab"}, sg);
      });
      if (L.rodY !== null) {
        const rg = el("g", {"data-key": `rod:${i}`, "data-drag": `rod:${i}`, class: "drag"}, grp);
        el("rect", {x: x + 12, y: L.rodY, width: Math.max(0, w - 24), height: 18, rx: 9, fill: `url(#rod${uid})`, class: "rod"}, rg);
        if (edit) el("rect", {x: x + 12, y: L.rodY - 30, width: Math.max(0, w - 24), height: 78, class: "grab"}, rg);
      }
      // clear heights between the shelves / drawers of the selected section (what the carpenter marks out)
      if (edit && i === sel) {
        const solid = L.ys.map((y) => [y - T / 2, y + T / 2]);
        if (L.dTop !== null) solid.push([L.dTop, L.dBot]);
        solid.sort((a, b) => a[0] - b[0]);
        let top = L.lo;
        solid.concat([[L.hi, L.hi]]).forEach(([a, b]) => {
          const gap = a - top;
          if (gap > fs * 1.6) {
            const gx = x + w - fs * .5;
            el("line", {x1: gx, y1: top + 6, x2: gx, y2: a - 6, class: "gapline"}, grp);
            const t = lbl(gx - fs * .35, (top + a) / 2 + fs * .3, cfg.fmt(gap), {class: "gap", "text-anchor": "end", "font-size": fs * .75}, grp);
            t.style.pointerEvents = "none";
          }
          top = Math.max(top, b);
        });
      }
      // drawer fronts on the face (kitchen base, vanity) – at the top or the bottom
      const [fx, fw] = g.fr[i], fy0 = g.inset ? T : 0, fyEnd = g.inset ? H - T : H;
      if (g.front && slots.length) {
        let y = L.faceTop || L.faceOnly ? fy0 : fyEnd - slotSum;
        slots.forEach((h) => {
          const dg = el("g", {"data-key": `drawer:${i}`, class: "face"}, body);
          el("rect", {x: fx + 2, y: y + 2, width: fw - 4, height: h - 4, rx: 4, fill: `url(#door${uid})`, class: "front"}, dg);
          el("rect", {x: fx + fw / 2 - Math.min(110, fw * .2), y: y + Math.min(40, h * .3), width: Math.min(220, fw * .4), height: 12, rx: 6, class: "handle"}, dg);
          y += h;
        });
      }
      // doors: swing open on their hinges
      if (s.doors) {
        const faceH = g.front ? slotSum : 0, fy = fy0 + (L.faceTop ? faceH : 0), fh = (fyEnd - fy0) - faceH, dw = fw / s.doors;
        for (let d = 0; d < s.doors; d++) {
          const dx = fx + d * dw, left = s.doors === 1 ? (g.n === 1 || i < g.n / 2) : d % 2 === 0;
          const dg = el("g", {class: "door-g " + (left ? "hl" : "hr"), "data-key": `door:${i}`}, doorsLayer);
          el("rect", {x: dx + 2, y: fy + 2, width: dw - 4, height: fh - 4, rx: 4, fill: `url(#door${uid})`, class: "door"}, dg);
          el("rect", {x: dx + 2, y: fy + 2, width: (dw - 4) * .35, height: fh - 4, rx: 4, class: "sheen"}, dg);
          const hh = Math.min(380, fh * .35), hx = left ? dx + dw - 34 : dx + 22;
          el("rect", {x: hx, y: fy + (fh > 1200 ? fh * .42 : fh * .2), width: 12, height: hh, rx: 6, class: "handle"}, dg);
          const nh = fh - 3 > 2100 ? 5 : fh - 3 > 1500 ? 4 : fh - 3 > 900 ? 3 : 2;
          for (let q = 0; q < nh; q++)
            el("circle", {cx: left ? dx + 20 : dx + dw - 20, cy: fy + 90 + ((fh - 180) * q) / Math.max(1, nh - 1), r: 12, class: "hinge"}, dg);
        }
      }
      if (g.n > 1 || edit) dim(x, H + legs + pad * .6, x + w, H + legs + pad * .6, cfg.fmt(w), edit && i === sel && g.n > 1 ? "on" : "");
      if (edit && g.n > 1) lbl(x + w / 2, H + legs + pad * 1.35, `Section ${i + 1}`, {class: "sn" + (i === sel ? " on" : "")});
    });
    if (edit) for (let i = 0; i < g.n - 1; i++) {
      const x = g.xs[i] + g.ws[i];
      el("rect", {x: x - fs * .7, y: T, width: T + fs * 1.4, height: H - 2 * T, class: "grip", "data-div": i}, svg);
    }
    if (drag && drag.guide) {          // dotted line: this part is exactly in line with section k
      const y = drag.guide.y;
      el("line", {x1: -fs * .3, y1: y, x2: W + fs * .3, y2: y, class: "guide"}, svg);
      [g.xs[drag.i] + g.ws[drag.i] / 2, g.xs[drag.guide.k] + g.ws[drag.guide.k] / 2].forEach((cx) => el("circle", {cx, cy: y, r: fs * .16, class: "guide-dot"}, svg));
      lbl(g.xs[drag.guide.k] + g.ws[drag.guide.k] / 2, y - fs * .35, `in line with section ${drag.guide.k + 1}`, {class: "guide-t", "font-size": fs * .62});
    }
    wire(svg);
    applyLit(svg);
  }

  // ------------------------------------------------------------------ highlighting (drawing ↔ cut list)
  function match(key, keys) {
    if (!key) return false;
    const kind = key.split(":")[0];
    return keys.some((k) => k === key || k === kind + ":*" || k === kind);
  }
  function applyLit(svg) {
    svg.classList.toggle("lighting", !!lit);
    svg.querySelectorAll("[data-key]").forEach((e) => e.classList.toggle("lit", !!lit && match(e.dataset.key, lit)));
  }

  // ------------------------------------------------------------------ interaction
  function wire(svg) {
    svg.querySelectorAll("[data-key]").forEach((e) => {
      e.addEventListener("mouseenter", () => opts.onHover && opts.onHover(e.dataset.key));
      e.addEventListener("mouseleave", () => opts.onHover && opts.onHover(null));
    });
    if (!edit) {   // a small read-only drawing: tap to open / close the doors
      svg.style.cursor = "pointer";
      svg.addEventListener("click", () => setView(closed ? "open" : "closed"));
      return;
    }
    svg.querySelectorAll(".sec").forEach((s) => s.addEventListener("click", () => { sel = +s.dataset.i; refresh(); }));
    svg.querySelectorAll(".door-g").forEach((d) => d.addEventListener("click", () => {
      const i = +d.dataset.key.split(":")[1]; if (sel !== i) { sel = i; refresh(); }
    }));
    svg.querySelectorAll(".grip").forEach((h) => h.addEventListener("pointerdown", (e) => {
      const i = +h.dataset.div, gg = geo();
      startDrag(e, {kind: "div", i, left: gg.xs[i], both: gg.ws[i] + gg.ws[i + 1]});
    }));
    svg.querySelectorAll("[data-drag]").forEach((d) => d.addEventListener("pointerdown", (e) => {
      const [kind, i, j] = d.dataset.drag.split(":"), g = geo(), L = inner(secs[+i], g), y = pointY(e);
      startDrag(e, {kind, i: +i, j: +j, off: kind === "drawer" ? L.dBot - y : 0, y0: y});
    }));
  }
  function pointY(e) { return svgPoint(e).y; }
  function svgPoint(e) {
    const svg = pic.querySelector("svg"), pt = svg.createSVGPoint();
    pt.x = e.clientX; pt.y = e.clientY;
    return pt.matrixTransform(svg.getScreenCTM().inverse());
  }
  const snapTo = (v) => { const sn = cfg.snap || 5; return Math.round(v / sn) * sn; };
  // Horizontal lines in the other sections a dragged part can line up with:
  // tops and bottoms of shelves, top and bottom of the drawer stack, the rod.
  function otherLines(i, g) {
    const out = [];
    secs.forEach((o, k) => {
      if (k === i) return;
      const L = inner(o, g);
      L.ys.forEach((y) => { out.push({y: y - g.T / 2, k, t: "top"}); out.push({y: y + g.T / 2, k, t: "bot"}); });
      if (L.dTop !== null) { out.push({y: L.dTop, k, t: "top"}); out.push({y: L.dBot, k, t: "bot"}); }
      if (L.rodY !== null) out.push({y: L.rodY, k, t: "rod"});
    });
    return out;
  }
  // the smallest shift (mm, y down) that puts one of `own` exactly on a line of another section, or null
  // own: [top y, bottom y] of the dragged part (or [rod y]); tops line up with tops, bottoms with bottoms
  function lineUp(own, i, g, rodOnly) {
    const tol = Math.max(15, g.H * .012), kinds = rodOnly ? ["rod"] : ["top", "bot"];
    let best = null;
    for (const t of otherLines(i, g)) {
      const q = kinds.indexOf(t.t);
      if (q < 0) continue;
      {
        const y = own[q], d = t.y - y;
        if (Math.abs(d) <= tol && (!best || Math.abs(d) < Math.abs(best.d))) best = {d, y: t.y, k: t.k};
      }
    }
    return best;
  }
  function startDrag(e, d) {
    e.preventDefault(); e.stopPropagation();
    drag = Object.assign(d, {moved: false});
    const move = (ev) => {
      const p = svgPoint(ev), g = geo(), s = secs[drag.i];
      if (!drag.moved && Math.abs(p.y - (drag.y0 ?? p.y)) < 4 && drag.kind !== "div") return;
      drag.moved = true; sel = drag.i;
      if (drag.kind === "div") {
        const w = Math.max(150, Math.min(drag.both - 150, snapTo(p.x - drag.left)));
        secs[drag.i].w = w; secs[drag.i + 1].w = drag.both - w;
      } else {
        const L = inner(s, g);
        if (drag.kind === "shelf") {
          if (!s.shelfAt || s.shelfAt.length !== L.ys.length) s.shelfAt = L.ys.map((y) => posOf(y, g));
          const at = s.shelfAt, j = drag.j, T = g.T, gapMin = 60 + T;
          const upper = j > 0 ? at[j - 1] - gapMin : L.innerH - 30;     // shelves above have larger heights
          const lower = j < at.length - 1 ? at[j + 1] + gapMin : T + 30;
          let v = Math.max(lower, Math.min(upper, snapTo(posOf(p.y, g))));
          if (L.dTop !== null) {          // not through the drawers
            const dLo = L.floorY - L.dBot, dHi = L.floorY - L.dTop;
            if (v > dLo && v - T < dHi) v = v - dLo < dHi + T - v ? dLo : dHi + T;
          }
          // line up with a shelf / drawers in another section
          const yc = L.floorY - v + T / 2, m = lineUp([yc - T / 2, yc + T / 2], drag.i, g);
          drag.guide = null;
          if (m) { const v2 = v - m.d; if (v2 >= lower && v2 <= upper) { v = v2; drag.guide = m; } }
          at[j] = v;
        } else if (drag.kind === "drawer") {
          // the stack moves within the space between the placed shelves around it
          if (drag.lo === undefined) {
            const at0 = L.floorY - L.dBot, sh = s.shelfAt || [];
            drag.lo = Math.max(0, ...sh.filter((v) => v <= at0 + 1));
            drag.hi = Math.min(L.innerH, ...sh.map((v) => v - g.T).filter((v) => v >= at0 + L.sum - 1)) - L.sum;
          }
          let a = Math.max(drag.lo, Math.min(drag.hi, snapTo(L.floorY - (p.y + drag.off))));
          const bot = L.floorY - a, m = lineUp([bot - L.sum, bot], drag.i, g);
          drag.guide = null;
          if (m) { const a2 = a - m.d; if (a2 >= drag.lo && a2 <= drag.hi) { a = a2; drag.guide = m; } }
          s.drawerAt = a < 1 ? null : a;
        } else if (drag.kind === "rod") {
          let r = Math.max(300, Math.min(L.innerH - 40, snapTo(L.floorY - p.y)));
          const m = lineUp([L.floorY - r], drag.i, g, true);   // rods line up with rods
          drag.guide = null;
          if (m) { r -= m.d; drag.guide = m; }
          s.rodAt = r;
        }
      }
      draw(); panel();
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      const was = drag; drag = null;
      if (was.moved) { draw(); changed(); } else { sel = was.i; refresh(); }
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up, {once: true});
  }
  function stepper(label, key, s, max) {
    return `<div class="cabd-step"><span>${label}</span><button type="button" data-k="${key}" data-d="-1" ${s[key] <= 0 ? "disabled" : ""} aria-label="Fewer ${label.toLowerCase()}">−</button><b>${s[key]}</b>` +
           `<button type="button" data-k="${key}" data-d="1" ${s[key] >= max ? "disabled" : ""} aria-label="More ${label.toLowerCase()}">+</button></div>`;
  }
  function panel() {
    if (!edit) return;
    root.querySelector('[data-v="nsec"]').textContent = secs.length;
    root.querySelector('[data-a="sec-"]').disabled = secs.length <= 1;
    root.querySelector('[data-a="sec+"]').disabled = secs.length >= 8;
    root.querySelectorAll("[data-fin]").forEach((b) => b.classList.toggle("on", b.dataset.fin === finish));
    const s = secs[sel], g = geo();
    root.querySelector(".cabd-sec").innerHTML = `<div class="cabd-sh"><b>${secs.length > 1 ? `Section ${sel + 1} of ${secs.length}` : "Inside"}</b>` +
      `<span class="muted small">${secs.length > 1 ? "tap a section in the drawing to change it · drag a divider to resize" : "press + next to Sections to split it with a divider"}</span></div>
      <div class="cabd-row">
        <div class="cabd-doors"><span>Doors</span>${[0, 1, 2, 3].map((d) => `<button type="button" data-door="${d}" class="${s.doors === d ? "on" : ""}">${d === 0 ? "None" : d}</button>`).join("")}</div>
        ${stepper("Shelves", "shelves", s, 20)}
        ${stepper("Drawers", "drawers", s, 10)}
        <label class="cabd-rod"><input type="checkbox" data-rod ${s.rod ? "checked" : ""}> Hanging rod</label>
      </div>
      <div class="cabd-row">
        ${secs.length > 1 ? `<div class="cabd-w"><label>Width</label><input data-w value="${s.w ? esc(cfg.fmt(s.w)) : ""}" placeholder="auto · ${esc(cfg.fmt(g.ws[sel]))}">
          ${s.w ? `<button type="button" class="linkish" data-auto>back to auto</button>` : ""}</div>` : ""}
        ${s.drawers ? `<div class="cabd-w"><label>Drawer heights, top → bottom</label><input data-dh value="${esc(dhShow(s.drawer_heights))}" placeholder="auto"></div>` : ""}
      </div>
      ${posRow(s, g)}`;
  }
  // where the shelves, drawers and rod sit – typed, or dragged in the drawing
  function posRow(s, g) {
    const L = inner(s, g), list = (a) => a.slice().sort((x, y) => x - y).map((v) => cfg.fmt(v)).join(", ");
    const bits = [];
    if (L.ys.length) bits.push(`<div class="cabd-w"><label>Shelves at (from the floor of the cabinet)</label>
      <input data-sa class="wide" value="${s.shelfAt ? esc(list(s.shelfAt)) : ""}" placeholder="${esc("evenly spaced · " + list(L.ys.map((y) => posOf(y, g))))}">
      ${s.shelfAt ? `<button type="button" class="linkish" data-even>space evenly</button>` : ""}</div>`);
    const others = secs.map((o, k) => [o, k]).filter(([o, k]) => k !== sel && inner(o, g).ys.length);
    if (others.length && !L.faceOnly) bits.push(`<div class="cabd-match"><span class="muted small">Same shelf heights as</span>
      ${others.map(([o, k]) => `<button type="button" class="chip" data-match="${k}">Section ${k + 1}</button>`).join("")}</div>`);
    if (!g.front && s.drawers) bits.push(`<div class="cabd-w"><label>Drawers start at</label>
      <input data-da value="${s.drawerAt ? esc(cfg.fmt(s.drawerAt)) : ""}" placeholder="the floor"></div>`);
    if (g.front && s.drawers && s.doors) bits.push(`<div class="cabd-doors"><span>Drawers</span>
      <button type="button" data-face="top" class="${L.faceTop ? "on" : ""}">At the top</button>
      <button type="button" data-face="bottom" class="${L.faceTop ? "" : "on"}">At the bottom</button></div>`);
    if (L.rodY !== null) bits.push(`<div class="cabd-w"><label>Rod at</label>
      <input data-ra value="${s.rodAt ? esc(cfg.fmt(s.rodAt)) : ""}" placeholder="${esc("auto · " + cfg.fmt(L.floorY - L.rodY))}"></div>`);
    if (!bits.length) return "";
    // anything running through the drawers?
    let warn = "";
    if (L.dTop !== null) {
      const hit = L.ys.some((y) => y + g.T / 2 > L.dTop + 1 && y - g.T / 2 < L.dBot - 1);
      const rodHit = L.rodY !== null && L.rodY + 18 > L.dTop && L.rodY < L.dBot;
      if (hit || rodHit) warn = `<div class="warn small">${hit ? "A shelf" : "The rod"} runs through the drawers – move ${hit ? "the shelf" : "the rod"} or the drawers.</div>`;
    }
    return `<div class="cabd-row cabd-pos">${bits.join("")}</div>${warn}
      <p class="muted small cabd-hint">Drag a shelf${!g.front && s.drawers ? ", the drawers" : ""}${s.rod ? " or the rod" : ""} up or down in the drawing to move it. The orange figures are the clear gaps.</p>`;
  }
  // drawer heights: kept in mm ("250, auto"), typed and shown in the business's unit
  function dhShow(t) {
    return String(t || "").split(/[,;]+/).map((x) => x.trim()).filter(Boolean)
      .map((x) => (/^auto$/i.test(x) ? "auto" : cfg.fmt(Number(x)))).join(", ");
  }
  function dhRead(t) {
    return String(t || "").split(/[,;]+/).map((x) => x.trim()).filter(Boolean)
      .map((x) => { if (/^(auto|a|-)$/i.test(x)) return "auto"; const v = cfg.parseW(x); return v > 0 ? String(Math.round(v * 10) / 10) : "auto"; })
      .join(", ");
  }
  function changed() { panel(); if (opts.onChange) opts.onChange(); }
  function refresh() { draw(); panel(); }
  function setView(v) {
    closed = v === "closed";
    const svg = pic.querySelector("svg");
    if (svg) svg.classList.toggle("closed", closed);
    root.querySelectorAll(".cabd-view button").forEach((x) => x.classList.toggle("on", x.dataset.a === v));
  }

  if (edit) {
    root.addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (!b || !root.contains(b) || b.closest(".cabd-pic")) return;
      const s = secs[sel];
      if (b.dataset.a === "sec+") {
        const g = geo(), w = g.ws[sel], half = (w - g.T) / 2;
        const neu = {w: s.w ? half : null, doors: s.doors > 1 ? 1 : s.doors, shelves: 0, drawers: 0, rod: false, drawer_heights: ""};
        if (s.w) s.w = half;
        neu.faceAt = null;
        if (s.doors > 1) s.doors -= 1;
        secs.splice(sel + 1, 0, neu); sel += 1;
      } else if (b.dataset.a === "sec-") {
        const i = sel === secs.length - 1 ? sel - 1 : sel, a = secs[i], c = secs[i + 1];
        a.doors = Math.min(3, a.doors + c.doors); a.shelves += c.shelves; a.drawers += c.drawers; a.rod = a.rod || c.rod;
        a.w = a.w && c.w ? a.w + c.w + geo().T : null; secs.splice(i + 1, 1); sel = i;
        if (secs.length === 1) secs[0].w = null;
      } else if (b.dataset.a === "open" || b.dataset.a === "closed") { setView(b.dataset.a); return; }
      else if (b.dataset.fin) { finish = b.dataset.fin; refresh(); if (opts.onChange) opts.onChange(); return; }
      else if (b.dataset.idea !== undefined) { secs = CabDesign.ideas(cfg.type, cfg.W, cfg.style || {})[+b.dataset.idea].make(); sel = 0; setView("open"); }
      else if (b.dataset.door !== undefined) s.doors = +b.dataset.door;
      else if (b.dataset.k) {
        s[b.dataset.k] = Math.max(0, s[b.dataset.k] + +b.dataset.d);
        if (b.dataset.k === "shelves" && s.shelfAt) {   // keep the placed shelves; a new one goes in the biggest gap
          const g = geo(), L0 = inner(Object.assign({}, s, {shelfAt: null}), g);
          if (+b.dataset.d > 0) {
            const pts = [L0.innerH, ...s.shelfAt, 0].sort((a, c) => c - a);
            let best = 0; for (let q = 0; q < pts.length - 1; q++) if (pts[q] - pts[q + 1] > pts[best] - pts[best + 1]) best = q;
            s.shelfAt = [...s.shelfAt, snapTo((pts[best] + pts[best + 1]) / 2)].sort((a, c) => c - a);
          } else s.shelfAt = s.shelfAt.slice(0, -1);
          if (!s.shelfAt.length) s.shelfAt = null;
        }
        if (b.dataset.k === "drawers" && !s.drawers) { s.drawerAt = null; s.faceAt = null; }
      }
      else if (b.dataset.even !== undefined) s.shelfAt = null;
      else if (b.dataset.match !== undefined) {
        const g = geo(), L = inner(secs[+b.dataset.match], g);
        s.shelfAt = L.ys.map((y) => posOf(y, g));
        s.shelves = s.shelfAt.length;
      }
      else if (b.dataset.face) s.faceAt = b.dataset.face === "bottom" ? "bottom" : null;
      else if (b.dataset.auto !== undefined) s.w = null;
      else return;
      draw(); changed();
    });
    root.addEventListener("change", (e) => {
      const s = secs[sel];
      if (e.target.dataset.rod !== undefined) s.rod = e.target.checked;
      else if (e.target.dataset.w !== undefined) { const v = cfg.parseW(e.target.value); s.w = v > 0 ? v : null; }
      else if (e.target.dataset.dh !== undefined) s.drawer_heights = dhRead(e.target.value);
      else if (e.target.dataset.sa !== undefined) {
        const v = e.target.value.split(/[,;]+/).map((t) => cfg.parseW(t.trim())).filter((x) => x > 0).sort((a, c) => c - a);
        s.shelfAt = v.length ? v : null;
        if (v.length) s.shelves = v.length;           // typing 3 heights means 3 shelves
      } else if (e.target.dataset.da !== undefined) { const v = cfg.parseW(e.target.value); s.drawerAt = v > 0 ? v : null; }
      else if (e.target.dataset.ra !== undefined) { const v = cfg.parseW(e.target.value); s.rodAt = v > 0 ? v : null; }
      else return;
      draw(); changed();
    });
  }
  function ideaBar() {
    if (!edit) return;
    root.querySelector(".cabd-ideas").innerHTML = `<span class="muted small">Start from</span>` +
      CabDesign.ideas(cfg.type, cfg.W, cfg.style || {}).map((x, i) => `<button type="button" class="chip idea" data-idea="${i}">${esc(x.name)}</button>`).join("");
  }

  // ------------------------------------------------------------------ public
  return {
    set(c, design) {
      const typeChanged = !cfg || cfg.type !== c.type;
      cfg = c;
      if (design) {
        const lay = design.layout && design.layout.sections && design.layout.sections.length ? design.layout : null;
        const U = c.u || 1;
        secs = lay ? lay.sections.map((s) => ({w: s.w ? s.w * U : null, doors: s.doors || 0, shelves: s.shelves || 0,
                                               drawers: s.drawers || 0, rod: !!s.rod, drawer_heights: s.drawer_heights || "",
                                               shelfAt: s.shelf_at ? s.shelf_at.map((v) => v * U) : null,
                                               drawerAt: s.drawer_at ? s.drawer_at * U : null, rodAt: s.rod_at ? s.rod_at * U : null,
                                               faceAt: s.face_at || null}))
                   : [{w: null, doors: +design.shutters || 0, shelves: +design.shelves || 0, drawers: +design.drawers || 0,
                       rod: false, drawer_heights: design.drawer_heights || ""}];
        finish = (design.layout && FIN[design.layout.finish]) ? design.layout.finish : "Frosty white";
        sel = Math.min(sel, secs.length - 1);
      }
      if (!(cfg.W > 0 && cfg.H > 0)) { pic.innerHTML = `<p class="muted small" style="padding:1rem">Type the width and height to see the drawing.</p>`; return; }
      if (typeChanged || design) ideaBar();
      refresh();
    },
    idea(i) { secs = CabDesign.ideas(cfg.type, cfg.W, cfg.style || {})[i || 0].make(); sel = 0; refresh(); },
    // what to save: the plain counts for one simple section, else the sections
    value() {
      const plain = (s) => !s.rod && !s.w && !s.shelfAt && !s.drawerAt && !s.rodAt && !s.faceAt;
      const one = secs.length === 1 && plain(secs[0]) && finish === "Frosty white" ? secs[0] : null;
      if (one) return {shutters: one.doors, drawers: one.drawers, shelves: one.shelves, drawer_heights: one.drawer_heights, layout: null};
      const u = cfg.u || 1;
      const r4 = (v) => (v ? Math.round((v / u) * 10000) / 10000 : null);
      return {layout: {finish, sections: secs.map((s) => ({w: r4(s.w), doors: s.doors, shelves: s.shelves, drawers: s.drawers, rod: s.rod,
                                                            drawer_heights: s.drawer_heights,
                                                            shelf_at: s.shelfAt && s.shelfAt.length === s.shelves ? s.shelfAt.map(r4) : null,
                                                            drawer_at: s.drawers ? r4(s.drawerAt) : null, rod_at: s.rod ? r4(s.rodAt) : null,
                                                            face_at: s.drawers ? s.faceAt : null}))},
              shutters: secs.reduce((a, s) => a + s.doors, 0), drawers: secs.reduce((a, s) => a + s.drawers, 0),
              shelves: secs.reduce((a, s) => a + s.shelves, 0)};
    },
    summary() {
      const v = this.value(), bits = [];
      if (secs.length > 1) bits.push(`${secs.length} sections`);
      [[v.shutters, "door", "doors"], [v.drawers, "drawer", "drawers"], [v.shelves, "shelf", "shelves"]].forEach(([n, a, b]) => n && bits.push(`${n} ${n === 1 ? a : b}`));
      const rods = secs.filter((s) => s.rod).length;
      if (rods) bits.push(`${rods} hanging rod${rods > 1 ? "s" : ""}`);
      return bits.join(" · ");
    },
    highlight(keys) { lit = keys && keys.length ? keys : null; const svg = pic.querySelector("svg"); if (svg) applyLit(svg); },
    view: setView,
  };
};

CabDesign.FINISHES = {
  "Frosty white": {door: "#f7f5f0", door2: "#e4dfd3", handle: "#4b4b4f"},
  "Light oak": {door: "#e6cba2", door2: "#c49c69", handle: "#3b3027"},
  "Walnut": {door: "#8f5f40", door2: "#5a3824", handle: "#ecdfca"},
  "Sage": {door: "#bac7b0", door2: "#8fa183", handle: "#2f3a2a"},
  "Lavender": {door: "#d9cae9", door2: "#ae94ca", handle: "#3d2f52"},
  "Graphite": {door: "#62666d", door2: "#383b41", handle: "#ececee"},
};

// Ready-made layouts for each kind of cabinet, sized to its width.
CabDesign.ideas = function (type, W, style) {
  const name = (type || "").toLowerCase();
  const S = (o) => Object.assign({w: null, doors: 0, shelves: 0, drawers: 0, rod: false, drawer_heights: ""}, o);
  const doors = Math.min(8, Math.max(2, Math.round(W / 480)));
  const pairs = (fn) => { const n = Math.ceil(doors / 2), out = []; for (let i = 0; i < n; i++) out.push(fn(i, n, doors % 2 && i === 0 ? 1 : 2)); return out; };
  if ((style || {}).drawers === "Front") return [
    {name: "Drawer over doors", make: () => [S({doors: W > 650 ? 2 : 1, drawers: 1, shelves: 1})]},
    {name: "Three drawers", make: () => [S({drawers: 3})]},
    {name: "Drawers beside a door", make: () => [S({drawers: 3}), S({doors: 1, shelves: 1})]},
    {name: "Doors only", make: () => [S({doors: W > 650 ? 2 : 1, shelves: 1})]},
  ];
  if (/tv|open/.test(name)) return [
    {name: "Open middle, doors each side", make: () => [S({doors: 1, shelves: 2}), S({shelves: 1}), S({doors: 1, shelves: 2})]},
    {name: "Drawers each side", make: () => [S({drawers: 3}), S({shelves: 2}), S({drawers: 3})]},
    {name: "Open shelves", make: () => [S({shelves: 3}), S({shelves: 3})]},
    {name: "Doors in the middle", make: () => [S({shelves: 3}), S({doors: 2, shelves: 3}), S({shelves: 3})]},
  ];
  if (/wardrobe|tall/.test(name)) return [
    {name: "Hanging + shelves", make: () => pairs((i, n, d) => i % 2 ? S({doors: d, shelves: 5}) : S({doors: d, rod: true, shelves: 1}))},
    {name: "Hanging + shelves & drawers", make: () => pairs((i, n, d) => i % 2 ? S({doors: d, shelves: 3, drawers: 2}) : S({doors: d, rod: true, shelves: 1}))},
    {name: "Long + short hanging", make: () => pairs((i, n, d) => i % 2 ? S({doors: d, rod: true, shelves: 3}) : S({doors: d, rod: true, shelves: 1}))},
    {name: "All shelves", make: () => pairs((i, n, d) => S({doors: d, shelves: 5}))},
  ];
  if (/loft|wall/.test(name)) return [
    {name: "Doors + one shelf", make: () => pairs((i, n, d) => S({doors: d, shelves: 1}))},
    {name: "Doors, no shelf", make: () => pairs((i, n, d) => S({doors: d}))},
    {name: "Open in the middle", make: () => [S({doors: 1, shelves: 1}), S({shelves: 1}), S({doors: 1, shelves: 1})]},
  ];
  return [
    {name: "Doors + shelves", make: () => pairs((i, n, d) => S({doors: d, shelves: 3}))},
    {name: "Shelves + drawers", make: () => pairs((i, n, d) => i % 2 ? S({drawers: 3, shelves: 1}) : S({doors: d, shelves: 3}))},
    {name: "Open top, doors below", make: () => [S({shelves: 2}), S({doors: Math.min(3, doors), shelves: 2})]},
  ];
};

// A cut list row's part name → the keys of its boards in the drawing
CabDesign.partKeys = function (part) {
  const t = String(part || "").toLowerCase();
  const m = t.match(/sections? ([\d, ]+)\s*$/);
  const idx = m ? m[1].split(",").map((x) => +x.trim() - 1) : ["*"];
  const base = /^side/.test(t) ? "side" : /^top rail/.test(t) ? "rail" : /^top/.test(t) ? "top" : /^bottom/.test(t) ? "bottom"
    : /^divider/.test(t) ? "divider" : /^back/.test(t) ? "back" : /drawer/.test(t) ? "drawer" : /^shelf/.test(t) ? "shelf"
    : /shutter/.test(t) ? "door" : null;
  if (!base) return [];
  return ["side", "rail", "top", "bottom", "divider", "back"].includes(base) ? [base] : idx.map((i) => `${base}:${i}`);
};
