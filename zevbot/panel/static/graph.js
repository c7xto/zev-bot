"use strict";
// Living brain: a force-directed knowledge graph on a canvas. Metadata only: it draws parts of the bot, never text.
// Pure helpers (NODES, EDGES, pathFor) are exported for tests; the drawing needs a browser.
(function (root) {
  const NODES = [
    ["inbox", "Messages", "io"], ["router", "Router", "core"], ["local", "Local brain", "core"], ["claude", "Claude fallback", "ext"],
    ["reply", "Reply", "io"], ["gatepass", "Gate pass", "lane"], ["approvals", "Approvals", "lane"], ["dc", "DC / submittals", "lane"],
    ["voice", "Voice", "lane"], ["codes", "Codes", "lane"], ["mail", "Mail", "lane"], ["admins", "Admins", "people"],
    ["vault", "Vault", "vault"]];
  const EDGES = [["inbox", "router"], ["router", "local"], ["local", "claude"], ["router", "claude"], ["local", "reply"],
    ["claude", "reply"], ["router", "gatepass"], ["router", "dc"], ["router", "voice"], ["router", "codes"], ["router", "mail"],
    ["gatepass", "local"], ["gatepass", "approvals"], ["approvals", "admins"], ["admins", "router"], ["vault", "local"],
    ["vault", "router"], ["vault", "dc"], ["gatepass", "reply"], ["dc", "reply"]];

  // The route one logged local-AI call took through the bot.
  function pathFor(e) {
    const fb = e.fallback;
    if (e.site === "material") {
      const head = ["inbox", "router", "gatepass", "local"];
      if (e.outcome === "answered") return head.concat(["gatepass", "reply"]);
      return head.concat(["claude", "reply"]);
    }
    if (e.site === "router") {
      if (e.outcome === "cooldown") return ["inbox", "router", "claude", "reply"];
      if (e.outcome === "answered" && !fb) return ["inbox", "router", "local", "reply"];
      return ["inbox", "router", "local", "claude", "reply"];
    }
    return [];
  }

  function Graph(canvas, tip, opts) {
    opts = opts || {};
    const ctx = canvas.getContext("2d");
    const mq = root.matchMedia && root.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const motionOff = () => document.documentElement.getAttribute("data-motion") === "off";   // the panel's own motion switch
    const reduced = !!mq;
    const still_ = () => reduced || motionOff();
    let paused = false;
    const C = {}, KIND = {};
    function readColors() {                       // from the page's theme variables; called again when the theme changes
      const css = getComputedStyle(document.documentElement);
      const col = (n, d) => (css.getPropertyValue(n) || d).trim() || d;
      Object.assign(C, { line: col("--line2", "#d6d9dd"), accent: col("--accent", "#2f5bea"), ink: col("--ink", "#16181d"),
        muted: col("--muted", "#6c717b"), red: col("--bad", "#c2312b"), surface: col("--surface", "#ffffff") });
      // neutral by default; the accent appears only on what is active right now
      Object.assign(KIND, { core: C.ink, ext: C.muted, lane: C.muted, people: C.muted, vault: C.muted, io: C.line });
    }
    readColors();
    document.addEventListener("themechange", readColors);
    const onResize = () => { if (canvas.isConnected) resize(); };
    let W = 0, H = 0, dpr = 1, SC = 1;      // SC: parts grow with a big canvas
    const nodes = new Map(), edges = [], pulses = [];
    const add = (id, label, kind, extra) => {
      const n = Object.assign({ id, label, kind, x: W / 2 + (Math.random() - .5) * 200, y: H / 2 + (Math.random() - .5) * 200,
        vx: 0, vy: 0, r: kind === "core" ? 17 : kind === "vault" ? 15 : 12, act: 0, uses: 0, ms: null, fb: 0, born: reduced ? 1 : 0 }, extra || {});
      nodes.set(id, n); return n;
    };
    NODES.forEach(([id, l, k]) => add(id, l, k));
    EDGES.forEach(([a, b]) => edges.push({ a, b, w: 0 }));
    const edgeOf = (a, b) => edges.find(e => (e.a === a && e.b === b) || (e.a === b && e.b === a));

    function resize() {
      const r = canvas.getBoundingClientRect();
      dpr = Math.min(2, root.devicePixelRatio || 1);
      W = Math.max(200, r.width); H = Math.max(200, r.height);
      SC = Math.max(1, Math.min(1.6, Math.min(W, H) / 330));
      canvas.width = W * dpr; canvas.height = H * dpr; ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    }
    resize();
    nodes.forEach(n => { n.x = W / 2 + (Math.random() - .5) * W * .6; n.y = H / 2 + (Math.random() - .5) * H * .6; });

    function layout(drift) {                 // repulsion + springs + gentle centring (+ slow drift)
      const list = [...nodes.values()];
      for (let i = 0; i < list.length; i++) for (let j = i + 1; j < list.length; j++) {
        const a = list[i], b = list[j];
        let dx = a.x - b.x, dy = a.y - b.y, d2 = dx * dx + dy * dy + 40;
        const f = 2600 * SC / d2, d = Math.sqrt(d2);
        dx = dx / d * f; dy = dy / d * f; a.vx += dx; a.vy += dy; b.vx -= dx; b.vy -= dy;
      }
      const rest = Math.min(W, H) * .25;
      edges.forEach(e => {
        const a = nodes.get(e.a), b = nodes.get(e.b);
        if (!a || !b) return;
        const dx = b.x - a.x, dy = b.y - a.y, d = Math.sqrt(dx * dx + dy * dy) || 1, f = (d - rest) * .012;
        a.vx += dx / d * f; a.vy += dy / d * f; b.vx -= dx / d * f; b.vy -= dy / d * f;
      });
      const t = Date.now() / 4000;
      list.forEach((n, i) => {
        n.vx += (W / 2 - n.x) * .004 + (drift ? Math.sin(t + i * 1.7) * .05 : 0);
        n.vy += (H / 2 - n.y) * .004 + (drift ? Math.cos(t * .9 + i * 2.3) * .05 : 0);
        n.vx *= .82; n.vy *= .82;
        n.x = Math.max(n.r * SC + 40, Math.min(W - n.r * SC - 40, n.x + n.vx));
        n.y = Math.max(n.r * SC + 40, Math.min(H - n.r * SC - 34, n.y + n.vy));
      });
    }

    function pulse(path, kind) {
      const hops = [];
      for (let i = 0; i + 1 < path.length; i++) if (nodes.has(path[i]) && nodes.has(path[i + 1])) hops.push([path[i], path[i + 1]]);
      if (!hops.length) return;
      if (pulses.length > 40) pulses.shift();
      pulses.push({ hops, i: 0, t: 0, kind });
    }
    function touch(id, ms, fb) {
      const n = nodes.get(id); if (!n) return;
      n.uses++; n.act = 1; if (ms != null) n.ms = ms; if (fb) n.fb++;
    }
    // One real interaction: pulse along its route, bump the stats of the nodes and edges it used.
    function fire(e) {
      const path = pathFor(e);
      path.forEach(id => touch(id, id === "local" ? e.ms : null, id === "claude" && e.fallback));
      for (let i = 0; i + 1 < path.length; i++) { const ed = edgeOf(path[i], path[i + 1]); if (ed) ed.w++; }
      if (still_()) { path.forEach(id => { const n = nodes.get(id); if (n) n.act = 1; }); return; }
      pulse(path, e.outcome === "answered" && !e.fallback ? "ok" : e.outcome === "timed_out" ? "bad" : "warn");
    }
    // Learning: a vault node appears (grows in) for each note type; a satellite pops up when a type grows.
    const GROUPS = { rule: "Rules", step: "Steps", example: "Examples", lesson: "Lessons", term: "Terms", submittal: "Submittals", letter: "Letters",
      subcontractor: "Subcontractors", decision: "Decisions", person: "People" };            // display names only; the data keeps its own keys
    const groupName = k => GROUPS[k] || (String(k).charAt(0).toUpperCase() + String(k).slice(1) + "s");
    function setVault(byType) {
      Object.entries(byType || {}).slice(0, 10).forEach(([k, n]) => {
        const id = "v:" + k;
        let node = nodes.get(id);
        if (!node) {
          node = add(id, groupName(k), "vault", { r: 8, count: n, x: nodes.get("vault").x + Math.cos(nodes.size * 2.4) * 24, y: nodes.get("vault").y + Math.sin(nodes.size * 2.4) * 24 });   // spread at birth: identical spots would never push apart
          edges.push({ a: "vault", b: id, w: 0 }); node.act = 1;
        } else if (n > node.count) { node.count = n; node.act = 1; node.pop = 1; }
        node.uses = n; node.r = 7 + Math.min(7, Math.log2(1 + n));
      });
    }
    function setStats(id, uses) { const n = nodes.get(id); if (n && uses != null) n.uses = uses; }

    function draw() {
      ctx.clearRect(0, 0, W, H);
      ctx.lineCap = "round";
      edges.forEach(e => {
        const a = nodes.get(e.a), b = nodes.get(e.b);
        if (!a || !b) return;
        ctx.strokeStyle = C.line; ctx.lineWidth = 1 + Math.min(1.5, Math.log2(1 + e.w) * .3);       // thin grey edges; use thickens them a little
        ctx.globalAlpha = (a.born || 0) * (b.born || 0) * (e.w ? .9 : .55);
        ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
      });
      ctx.globalAlpha = 1;
      const list = [...nodes.values()];
      list.forEach(n => {                                    // nodes first, so every label can steer clear of every node
        if (n.born < 1) n.born = Math.min(1, n.born + dt / 400);
        const base = KIND[n.kind] || C.muted, r = n.r * .5 * SC * (n.born < 1 ? n.born : 1) * (1 + (n.pop || 0) * .4);
        n._r = r;
        ctx.fillStyle = base; ctx.globalAlpha = n.born < 1 ? n.born : 1;
        ctx.beginPath(); ctx.arc(n.x, n.y, r, 0, 6.3); ctx.fill();
        ctx.globalAlpha = 1;
        const live = Math.max(n.act, hover === n ? 1 : 0);
        n._live = live;
        if (live > .03) {                                  // the accent: a thin ring on what is active, no glow
          ctx.strokeStyle = C.accent; ctx.globalAlpha = Math.min(1, live); ctx.lineWidth = 1.5;
          ctx.beginPath(); ctx.arc(n.x, n.y, r + 4 + (1 - Math.min(1, live)) * 4, 0, 6.3); ctx.stroke(); ctx.globalAlpha = 1;
        }
        n.act *= Math.pow(.95, k33); if (n.pop) n.pop = Math.max(0, n.pop - .03 * k33);
      });
      // labels: every node has one. Try below, above, right, left and keep the first spot that overlaps no other label,
      // no node and stays inside the canvas; a soft halo keeps the text readable where an edge passes behind it.
      const fs = Math.round(11 * SC), placed = [];
      ctx.font = fs + "px Inter, Segoe UI, system-ui, sans-serif"; ctx.textAlign = "left"; ctx.textBaseline = "top";
      const hit = (x, y, w, h, self) => placed.some(p => x < p[0] + p[2] + 3 && x + w + 3 > p[0] && y < p[1] + p[3] + 1 && y + h + 1 > p[1])
        || list.some(o => o !== self && o.x + o._r + 9 > x && o.x - o._r - 9 < x + w && o.y + o._r + 9 > y && o.y - o._r - 9 < y + h);
      list.forEach(n => {
        const w = ctx.measureText(n.label).width, h = fs + 2, r = n._r, gap = 5;
        const spots = [[n.x - w / 2, n.y + r + gap], [n.x - w / 2, n.y - r - gap - h], [n.x + r + gap, n.y - h / 2], [n.x - r - gap - w, n.y - h / 2]];
        let at = spots.find(([x, y]) => x >= 4 && x + w <= W - 4 && y >= 4 && y + h <= H - 4 && !hit(x, y, w, h, n));
        if (!at) at = [Math.min(W - w - 4, Math.max(4, spots[0][0])), Math.min(H - h - 4, Math.max(4, spots[0][1]))];
        placed.push([at[0], at[1], w, h]);
        ctx.globalAlpha = n.born < 1 ? n.born : 1;
        ctx.lineWidth = 3; ctx.strokeStyle = C.surface; ctx.lineJoin = "round"; ctx.strokeText(n.label, at[0], at[1]);
        ctx.fillStyle = n._live > .3 ? C.ink : C.muted; ctx.fillText(n.label, at[0], at[1]);
        ctx.globalAlpha = 1;
      });
      ctx.textBaseline = "alphabetic";
      for (let k = pulses.length - 1; k >= 0; k--) {
        const p = pulses[k], hop = p.hops[p.i];
        const a = nodes.get(hop[0]), b = nodes.get(hop[1]);
        p.t += dt / 550;
        const x = a.x + (b.x - a.x) * Math.min(1, p.t), y = a.y + (b.y - a.y) * Math.min(1, p.t);
        ctx.fillStyle = p.kind === "bad" ? C.red : p.kind === "warn" ? C.muted : C.accent;
        ctx.beginPath(); ctx.arc(x, y, 2.5, 0, 6.3); ctx.fill();                              // a small travelling dot, no glow
        if (p.t >= 1) { b.act = Math.max(b.act, .9); p.t = 0; p.i++; if (p.i >= p.hops.length) pulses.splice(k, 1); }
      }
    }

    let hover = null, raf = 0, last = 0, still = 0, dt = 33, k33 = 1;
    const FRAME = 1000 / 30;                 // capped at 30 fps
    function frame(ts) {
      raf = requestAnimationFrame(frame);
      if (!canvas.isConnected) { stop(); return; }
      if (document.hidden || paused || ts - last < FRAME) return;
      dt = Math.min(250, ts - (last || ts - 33)); k33 = dt / 33; last = ts;      // time-based, so a slow pane still animates at speed
      for (let i = 0, n = Math.min(6, Math.round(k33)) || 1; i < n; i++) { if (still_()) { if (still++ < 200) layout(false); } else layout(true); }
      draw();
    }
    function start() { if (!raf) raf = requestAnimationFrame(frame); }
    function stop() {
      if (raf) cancelAnimationFrame(raf);
      raf = 0;
      document.removeEventListener("themechange", readColors);    // nothing keeps a left-behind graph alive
      root.removeEventListener("resize", onResize);
    }

    function pick(ev) {
      const r = canvas.getBoundingClientRect(), p = ev.touches ? ev.touches[0] : ev;
      const x = p.clientX - r.left, y = p.clientY - r.top;
      let best = null, bd = 1e9;
      nodes.forEach(n => { const d = Math.hypot(n.x - x, n.y - y); if (d < n.r + 8 && d < bd) { best = n; bd = d; } });
      hover = best;
      if (!best) { tip.hidden = true; return; }
      tip.hidden = false; tip.textContent = "";
      const line = (t, cls) => { const d = document.createElement("div"); if (cls) d.className = cls; d.textContent = t; tip.appendChild(d); };
      line(best.label, "tt");
      line(best.uses + (best.kind === "vault" && best.id !== "vault" ? " notes" : " interactions"));
      if (best.ms != null) line("last " + best.ms + " ms");
      if (best.fb) line(best.fb + " fell back");
      tip.style.left = Math.min(W - 140, x + 14) + "px"; tip.style.top = Math.max(0, y - 10) + "px";
    }
    canvas.addEventListener("mousemove", pick); canvas.addEventListener("touchstart", pick, { passive: true });
    canvas.addEventListener("mouseleave", () => { hover = null; tip.hidden = true; });
    root.addEventListener("resize", onResize);
    start();
    // keyboard access: arrow keys move through the parts and show the same numbers a hover shows
    let kfocus = -1;
    function focusStep(dir) {
      const list = [...nodes.values()];
      kfocus = (kfocus + dir + list.length) % list.length;
      const n = list[kfocus];
      hover = n;
      tip.hidden = false; tip.textContent = "";
      const line = (t, cls) => { const d = document.createElement("div"); if (cls) d.className = cls; d.textContent = t; tip.appendChild(d); };
      line(n.label, "tt"); line(n.uses + " interactions");
      if (n.ms != null) line("last " + n.ms + " ms");
      tip.style.left = Math.min(W - 140, n.x + 14) + "px"; tip.style.top = Math.max(0, n.y - 10) + "px";
      return n.label;
    }
    canvas.addEventListener("keydown", (e) => {
      if (e.key === "ArrowRight" || e.key === "ArrowDown") { e.preventDefault(); focusStep(1); }
      else if (e.key === "ArrowLeft" || e.key === "ArrowUp") { e.preventDefault(); focusStep(-1); }
      else if (e.key === "Escape") { hover = null; tip.hidden = true; }
    });
    canvas.addEventListener("blur", () => { hover = null; tip.hidden = true; });
    function setPaused(p) { paused = !!p; }
    function reshuffle() { nodes.forEach(n => { n.x = W / 2 + (Math.random() - .5) * W * .6; n.y = H / 2 + (Math.random() - .5) * H * .6; }); still = 0; }
    return { fire, setVault, setStats, stop, nodes, pulses, setPaused, reshuffle, focusStep, get paused() { return paused; } };
  }

  const api = { NODES, EDGES, pathFor, Graph };
  root.BrainGraph = api;
  if (typeof module !== "undefined") module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
