"use strict";
// Zev Bot control panel. Builds the DOM with textContent only (no innerHTML with data).
(function () {
  const CSRF = (document.querySelector('meta[name="csrf"]') || {}).content || "";
  const view = document.getElementById("view");
  const banner = document.getElementById("banner");
  const modal = document.getElementById("modal");

  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else if (k === "cls") el.className = v;
      else el.setAttribute(k, v === true ? "" : v);
    }
    for (const c of kids.flat()) if (c !== null && c !== undefined && c !== false)
      el.appendChild(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
    return el;
  }
  const pill = (txt, kind) => h("span", { cls: "pill " + kind }, txt);

  let lastUndoId = null;
  const FRIENDLY = {
    403: "Refused: this page is out of date, or the request did not come from the panel itself. Reload the page and try again.",
    404: "That page or action does not exist. The panel may have been updated: reload the page.",
    413: "That was too big for the panel to accept. Nothing was changed.",
    421: "Refused: the panel only answers on this PC's own address (127.0.0.1).",
    429: "Too many tries in a short time. Wait a minute and try again.",
    500: "The panel hit a problem and did nothing. Try again; if it repeats, look at logs\\panel.err.log.",
  };
  async function api(path, body, poll) {
    const opt = body === undefined ? { headers: poll ? { "X-Poll": "1" } : {} } :
      { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF }, body: JSON.stringify(body) };
    opt.credentials = "same-origin";
    let r;
    try { r = await fetch("/api/" + path, opt); }
    catch (e) { throw new Error("Cannot reach the panel. Is it still running on this PC? Nothing was changed."); }
    let data = {}, parsed = true;
    try { data = await r.json(); } catch (e) { parsed = false; }
    if (r.status === 401) { location.href = "/login"; throw new Error("Logged out. Please log in again."); }
    if (!r.ok) throw new Error((parsed && data.error) || FRIENDLY[r.status] || ("Something went wrong (" + r.status + "). Nothing was changed."));
    if (!parsed) throw new Error("The panel gave an answer this page cannot read. Reload the page.");
    showRestart(data.restart_needed);
    if (data.undo_id !== undefined) lastUndoId = data.undo_id;      // names the change an Undo toast may revert
    return data;
  }

  const toastBox = document.getElementById("toasts");
  function toast(msg, kind, action) {
    if (!toastBox) return;
    const ms = kind === "bad" ? 10000 : 8000;
    const t = h("div", { cls: "toast" + (kind === "bad" ? " bad" : "") + (action ? " withbar" : ""), role: kind === "bad" ? "alert" : "status" }, h("span", {}, msg));
    if (action) {
      t.appendChild(h("button", { cls: "btn small", type: "button", onclick: () => { t.remove(); action.run(); } }, action.label));
      t.appendChild(h("i", { cls: "bar", "aria-hidden": "true" }));          // the time left to undo
    }
    toastBox.appendChild(t);
    setTimeout(() => t.remove(), ms);
    while (toastBox.children.length > 4) toastBox.firstChild.remove();
  }
  const motionOff = () => document.documentElement.getAttribute("data-motion") === "off";
  const REDUCED = !!(window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches);
  const still = () => REDUCED || motionOff();
  // skeletons that match the final layout of each page
  const skel = (cls) => h("div", { cls: "skel " + (cls || "") });
  function skeleton(page) {
    if (page === "people") return h("div", {}, h("div", { cls: "skel line" }), h("div", { cls: "people" }, skel("tall"), skel("tall"), skel("tall")));
    if (page === "control") return h("div", {}, h("div", { cls: "skel line" }), skel("pill"), skel("tall"), skel("tall"));
    if (page === "brain") return h("div", {}, h("div", { cls: "skel line" }), skel("graph"), skel("tall"));
    return h("div", {}, skel("hero"), h("div", { cls: "grid" }, skel(), skel(), skel(), skel()));
  }
  function countUp(el, to) { el.textContent = to === undefined || to === null ? "-" : to; }
  function ago(ts, now) {
    if (ts === null || ts === undefined) return "no messages yet";
    const d = Math.max(0, (now || Date.now() / 1000) - ts);
    if (d < 45) return "just now";
    if (d < 3600) return Math.round(d / 60) + " min ago";
    if (d < 86400) return Math.round(d / 3600) + " h ago";
    const n = Math.round(d / 86400);
    return n === 1 ? "1 day ago" : n + " days ago";
  }
  const emptyCard = (ic, title, text) => h("div", { cls: "empty" }, h("strong", {}, title), h("div", {}, text));
  const stat = (n, l) => {
    const num = h("div", { cls: "n" }, "-");
    countUp(num, n);
    return h("div", { cls: "stat" }, num, h("div", { cls: "l" }, l));
  };

  function showRestart(needed) {
    banner.textContent = "";
    if (needed) banner.appendChild(h("div", { cls: "notice" },
      "Changes saved. Restart the bot to apply them (the bot reads its settings when it starts)."));
  }

  // ---------- modal helpers ----------
  let modalOpener = null;
  function closeModal() {
    modal.classList.add("hidden"); modal.textContent = "";
    document.querySelectorAll("#main, .side, .top").forEach(el => el.removeAttribute("inert"));
    if (modalOpener && modalOpener.isConnected) modalOpener.focus();
    modalOpener = null;
  }
  function trapTab(box, e) {                                  // keep Tab inside an open dialog
    if (e.key !== "Tab") return;
    const f = [...box.querySelectorAll("button, input, select, textarea, a[href], [tabindex]:not([tabindex='-1'])")].filter(x => !x.disabled && x.offsetParent !== null);
    if (!f.length) return;
    const first = f[0], last = f[f.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  }
  function openModal(title, bodyEls, onOk, okText, danger) {
    const err = h("p", { cls: "error", hidden: true });
    const ok = h("button", { cls: "btn " + (danger ? "danger" : "primary"), type: "submit" }, okText || "Save");
    const cancel = h("button", { cls: "btn", type: "button", onclick: closeModal }, "Cancel");
    const form = h("form", { cls: "card", onsubmit: async (e) => {
      e.preventDefault(); ok.disabled = true;
      try { await onOk(form); closeModal(); render(); }
      catch (x) { err.textContent = x.message; err.hidden = false; ok.disabled = false; }
    } }, h("h2", {}, title), bodyEls, err,
      h("div", { cls: "row" }, ok, cancel));
    modalOpener = document.activeElement;
    modal.textContent = ""; modal.appendChild(form); modal.classList.remove("hidden");
    document.querySelectorAll("#main, .side, .top").forEach(el => el.setAttribute("inert", ""));      // the page behind is not reachable
    // focus lands inside the dialog: the first field, else Cancel for a risky action, else the main button
    const first = form.querySelector("input,select,textarea") || (danger ? cancel : ok);
    first.focus();
  }
  const field = (label, name, attrs) => h("label", {}, label, h("input", Object.assign({ name }, attrs || {})));
  const select = (label, name, options, value) => h("label", {}, label,
    h("select", { name }, options.map(o => h("option", { value: o, selected: o === value }, o))));
  const val = (form, n) => (form.elements[n] ? form.elements[n].value : "");
  const confirmBox = (word, what) => field(`Type ${word} to confirm ${what}`, "confirm", { autocomplete: "off", required: true });

  // ---------- pages ----------
  const pages = {
    async dashboard() {
      const d = await api("dashboard");
      const b = d.bridge, c = d.counts;
      const unknownProc = d.processes === null, running = !unknownProc && d.bot_running;
      let tone = "", word = "Running", sub;
      if (d.stopped) { tone = "bad"; word = "Stopped"; sub = "A STOP_BOT file is present, so nothing is sent until you start it again."; }
      else if (unknownProc) { tone = "warn"; word = "Status unknown"; sub = "The panel cannot see the boot scripts here, so it cannot tell for sure."; }
      else if (!running) { tone = "bad"; word = "Not running"; sub = "Use Restart to bring it back (or run start_all)."; }
      else sub = d.send_live ? "Real messages are being sent." : "Test mode: replies are written to a file, nothing is really sent.";
      const wa = !b.reachable ? pill("WhatsApp bridge not reachable", "bad")
        : (b.connected && b.logged_in) ? pill("WhatsApp connected", "ok") : pill(b.logged_in ? "WhatsApp not connected" : "WhatsApp not logged in", "warn");
      const cl = !d.claude ? null : d.claude.state === "out" ? pill("Claude signed out", "bad")
        : d.claude.state === "ok" ? pill("Claude signed in", "ok") : pill("Claude login unknown", "warn");
      const stopBtn = h("button", { cls: "btn" + (d.stopped ? " primary" : ""), onclick: () => {
        const stop = !d.stopped;
        openModal(stop ? "Stop the bot?" : "Start the bot again?",
          [h("p", {}, stop ? "The bot will stop sending anything until you start it again. Messages that arrive meanwhile are not answered."
            : "The bot will be allowed to send replies again (the other safety switches still apply).")],
          () => api("bot/stop", { stop, confirm: true }), stop ? "Stop the bot" : "Start the bot", stop);
      } }, d.stopped ? "Start the bot" : "Stop the bot");
      const acts = h("div", { cls: "acts" }, stopBtn);
      if (d.restart_available) acts.appendChild(h("button", { cls: "btn", onclick: () => openModal("Restart the bot?",
        [h("p", {}, "Stops the bot and starts it again the safe way. It is offline for a short moment; saved changes take effect.")],
        () => api("bot/restart", { confirm: true }), "Restart") }, "Restart"));
      const meta = c ? "Last message " + ago(c.last_message_at, c.now) + "  \u00B7  " + (c.queued ? c.queued + " waiting to send" : "nothing waiting") : "";
      const kids = [h("h1", {}, "Dashboard"),
        h("div", { cls: "status" }, h("span", { cls: "dot " + tone, "aria-hidden": "true" }), h("span", { cls: "what" }, word),
          meta ? h("span", { cls: "meta" }, meta) : null, acts),
        h("p", { cls: "muted subline" }, h("span", {}, sub), wa, cl)];
      const needs = [];
      if (!b.reachable) needs.push(["The WhatsApp bridge is not reachable", "The bot cannot send or receive until it is back. Restart the bot, or check the bridge window."]);
      if (d.claude && d.claude.state === "out") needs.push(["Claude is signed out on this PC", "AI answers, mail sync, cover sheets from mail and smart photo reading are off. Run claude auth login in a terminal on this PC."]);
      if (c && c.queued) needs.push([c.queued + " repl" + (c.queued === 1 ? "y is" : "ies are") + " waiting to send", "They go out as the pacing and limits allow. If this number keeps growing, check the sending limits."]);
      if (c && c.unknown) needs.push([c.unknown + " deliver" + (c.unknown === 1 ? "y" : "ies") + " to check", "The bot is not sure these reached the phone. Check them on the phone; they are never resent by themselves."]);
      if (d.restart_needed && d.restart_available) needs.push(["Saved changes are waiting for a restart", "Some settings only apply after the bot restarts.", "Restart"]);
      if (needs.length) kids.push(h("div", { cls: "needs" }, h("h2", {}, "Needs you"), ...needs.map(([t, dsc, btn]) =>
        h("div", { cls: "need" }, h("div", { cls: "grow" }, h("strong", {}, t), h("div", { cls: "muted" }, dsc)),
          btn ? h("button", { cls: "btn small primary", onclick: () => openModal("Restart the bot?", [h("p", {}, "It is offline for a short moment; saved changes take effect.")],
            () => api("bot/restart", { confirm: true }), "Restart") }, btn) : null))));
      if (c) kids.push(h("div", { cls: "figures" }, [[c.messages_today, "Messages today"], [c.replies_today, "Replies sent"],
        [c.dry_run_today, "Test replies"], [c.unknown, "To check"]].map(([n, l]) => h("div", {}, h("div", { cls: "n" }, String(n)), h("div", { cls: "l" }, l)))));
      else kids.push(h("div", { cls: "empty" }, h("strong", {}, "No activity yet"), h("div", {}, "The bot has not run on this PC, so there is nothing to count. Start it and this page fills in.")));
      return kids;
    },

    // Live Brain tab: builds its layout once, then a 2.5 s poll updates it in place (new feed rows slide in).
    async brain() {
      const d0 = await api("brain");
      const NS = "http://www.w3.org/2000/svg";
      const svg = (tag, attrs) => { const el = document.createElementNS(NS, tag);
        for (const [k, v] of Object.entries(attrs || {})) el.setAttribute(k, v); return el; };
      const OUT = { answered: ["answered", "ok"], timed_out: ["timed out", "bad"], bad_json: ["bad JSON", "warn"],
        cooldown: ["cooling down", "off"] };
      const SITE = { router: "router", material: "material" };
      const t = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour12: false });
      const fmtMb = (mb) => mb >= 1024 ? (mb / 1024).toFixed(1) + " GB" : mb + " MB";
      const ms = (v) => v === null || v === undefined ? "-" : v + " ms";
      const bar = h("div", { cls: "bbar-fill" });
      const els = { chips: h("div", { cls: "row" }), models: h("div", {}), gpuText: h("div", { cls: "muted" }), feed: h("div", { cls: "bfeed", role: "log" }),
        counters: h("div", { cls: "bgrid" }), spark: svg("svg", { viewBox: "0 0 300 56", preserveAspectRatio: "none", class: "bspark", role: "img", "aria-label": "Latency of the latest calls" }),
        vault: h("div", {}), training: h("div", {}), util: h("span", { cls: "k" }) };
      const seen = new Set(); let first = true;
      const canvas = h("canvas", { cls: "bgraph", role: "img", tabindex: "0",
        "aria-label": "Live map of the bot's parts and the interactions flowing between them. Use the arrow keys to move between parts." });
      const tip = h("div", { cls: "btip", hidden: true });
      let graph = null;
      const ensureGraph = () => { if (!graph && canvas.isConnected && window.BrainGraph) graph = new window.BrainGraph.Graph(canvas, tip); return graph; };
      const stat = (n, l) => h("div", { cls: "stat" }, h("div", { cls: "n" }, n), h("div", { cls: "l" }, l));

      function sparkline(vals) {
        els.spark.textContent = "";
        if (vals.length < 2) return;
        const max = Math.max(...vals, 1), step = 300 / (vals.length - 1);
        const pts = vals.map((v, i) => (i * step).toFixed(1) + "," + (52 - (v / max) * 48).toFixed(1));
        els.spark.appendChild(svg("polyline", { points: pts.join(" "), class: "bline" }));
      }
      function lossChart(loss) {
        const c = svg("svg", { viewBox: "0 0 300 90", preserveAspectRatio: "none", class: "bspark tall", role: "img", "aria-label": "Training loss" });
        const max = Math.max(...loss), min = Math.min(...loss), span = (max - min) || 1, step = 300 / Math.max(1, loss.length - 1);
        c.appendChild(svg("polyline", { class: "bline", points: loss.map((v, i) => (i * step).toFixed(1) + "," + (84 - ((v - min) / span) * 78).toFixed(1)).join(" ") }));
        return c;
      }
      function update(d) {
        const cf = d.config, o = d.ollama;
        els.chips.textContent = "";
        els.chips.append(pill(cf.enabled ? "Local AI on" : "Local AI off", cf.enabled ? "ok" : "off"),
          pill(o.reachable ? "Ollama reachable" : "Ollama not reachable", o.reachable ? "ok" : "bad"),
          h("span", { cls: "muted" }, [cf.last_event ? "Last warm-up: " + cf.last_event.text + " at " + t(cf.last_event.ts) : "No warm-up seen yet",
            cf.timeout_s != null ? "timeout " + cf.timeout_s + " s" : null, cf.cooldown_s != null ? "cooldown " + cf.cooldown_s + " s" : null].filter(Boolean).join("  \u00B7  ")));
        els.models.textContent = "";
        if (!o.models.length) els.models.appendChild(h("p", { cls: "muted" }, o.reachable ? "No model loaded right now." : "Ollama is not answering on 127.0.0.1."));
        o.models.forEach(m => els.models.appendChild(h("div", { cls: "switch" },
          h("span", {}, h("strong", {}, m.name), " ", h("span", { cls: "muted" }, fmtMb(m.size_mb))),
          h("span", { cls: "muted" }, [m.gpu_pct == null ? "GPU ?" : "GPU " + m.gpu_pct + "%", m.unload_in_s == null ? "kept loaded" : "unloads in " + m.unload_in_s + " s"].join("  \u00B7  ")))));
        const g = d.gpu;
        els.gpuText.textContent = g ? fmtMb(g.used_mb) + " of " + fmtMb(g.total_mb) + " in use" : "nvidia-smi not available";
        els.util.textContent = g ? "utilisation " + g.util_pct + "%" : "";
        bar.style.width = g ? Math.min(100, Math.round(100 * g.used_mb / g.total_mb)) + "%" : "0%";
        const c = d.counters;
        els.counters.textContent = "";
        els.counters.append(stat(c.calls, "Calls (last 200)"), stat(ms(c.avg_ms), "Average latency"), stat(ms(c.p95_ms), "95th percentile"),
          stat(c.fallback_rate == null ? "-" : Math.round(c.fallback_rate * 100) + "%", "Fell back to Claude"));
        sparkline(d.spark);
        // feed: events arrive newest first; only rows not seen before animate in
        const keep = els.feed.scrollTop;
        els.feed.textContent = "";
        if (!d.events.length) els.feed.appendChild(h("p", { cls: "muted" }, "No local-AI calls recorded yet."));
        const gr = ensureGraph();
        if (gr && !first) d.events.filter(e => !seen.has(e.ts + e.site + e.outcome)).reverse().forEach(e => gr.fire(e));
        if (gr && d.vault.built) gr.setVault(d.vault.notes_by_type);
        d.events.forEach(e => {
          const key = e.ts + e.site + e.outcome, isNew = !first && !seen.has(key);
          seen.add(key);
          const [label, kind] = OUT[e.outcome] || [e.outcome, "off"];
          els.feed.appendChild(h("div", { cls: "brow" + (isNew ? " new" : "") }, h("span", { cls: "k muted" }, t(e.ts)),
            h("span", { cls: "bsite" }, SITE[e.site] || e.site), pill(label, kind), h("span", { cls: "k" }, ms(e.ms)),
            e.fallback ? h("span", { cls: "muted" }, "fell back to Claude") : h("span", {})));
        });
        els.feed.scrollTop = keep;
        first = false;
        const v = d.vault;
        els.vault.textContent = "";
        if (!v.built) els.vault.appendChild(h("p", { cls: "muted" }, "Vault not built yet"));
        else {
          els.vault.appendChild(h("div", { cls: "grid" }, stat(v.notes_total ?? "-", "Notes"),
            stat(v.recall_at_3 == null ? "-" : Math.round(v.recall_at_3 * 100) + "%", "Recall@3 (bench)"),
            stat(v.built_at ? v.built_at.slice(0, 16).replace("T", " ") : "-", "Built at")));
          const by = Object.entries(v.notes_by_type || {});
          if (by.length) els.vault.appendChild(h("p", { cls: "muted" }, by.map(([k, n]) => k + " " + n).join("  \u00B7  ")));
          const src = v.sources && typeof v.sources === "object" ? Object.entries(v.sources) : [];
          if (src.length) els.vault.appendChild(h("p", { cls: "muted" }, "Sources: " + src.map(([k, n]) => k + " " + n).join(", ")));
        }
        const tr = d.training;
        els.training.textContent = "";
        if (!tr.started) els.training.appendChild(h("p", { cls: "muted" }, "Training starts in phase 3 — not started"));
        else {
          els.training.appendChild(h("div", { cls: "row" }, pill(tr.phase || "running", "ok"),
            h("span", { cls: "muted" }, [tr.step != null ? "step " + tr.step + (tr.total_steps ? " of " + tr.total_steps : "") : null,
              tr.eval_score != null ? "eval " + tr.eval_score : null].filter(Boolean).join("  \u00B7  "))));
          if (tr.loss.length > 1) els.training.appendChild(lossChart(tr.loss));
        }
      }
      let alive = true;
      const root = [h("h1", {}, h("span", { cls: "livedot", "aria-hidden": "true" }), "Brain"),
        h("p", { cls: "lead" }, "The bot's mind, live. Every interaction lights its route; hover or tap a part for its numbers. Only timings and outcomes, never message text."),
        h("div", { cls: "card bgraphcard" }, canvas, tip,
          h("div", { cls: "gtools" },
            h("button", { type: "button", cls: "btn small", id: "gpause", "aria-pressed": "false", onclick: (e) => {
              const g = ensureGraph(); if (!g) return; g.setPaused(!g.paused);
              e.currentTarget.setAttribute("aria-pressed", g.paused ? "true" : "false"); e.currentTarget.textContent = g.paused ? "Resume" : "Pause"; } }, "Pause"),
            h("button", { type: "button", cls: "btn small", onclick: () => { const g = ensureGraph(); if (g) g.reshuffle(); } }, "Shake")),
          h("div", { cls: "legend", "aria-hidden": "true" }, [["core", "Core"], ["ext", "Claude"], ["lane", "Lanes"], ["people", "Admins"], ["vault", "Vault"], ["io", "In / out"]].map(([k, l]) =>
            h("span", {}, h("i", { cls: "lg-" + k }), l)))),
        h("div", { cls: "card" }, els.chips, els.models, els.gpuText, h("div", { cls: "bbar" }, bar), els.util, els.counters),
        h("div", { cls: "card" }, h("h2", {}, "Live activity"), els.feed),
        h("div", { cls: "card" }, h("h2", {}, "Knowledge vault"), els.vault),
        h("div", { cls: "card" }, h("h2", {}, "Training"), els.training)];
      update(d0);
      setTimeout(ensureGraph, 60);
      (function poll() {
        setTimeout(async () => {
          if (location.hash !== "#brain" || !els.feed.isConnected) return;      // left the tab: stop
          if (!document.hidden) { try { update(await api("brain", undefined, true)); } catch (x) { /* keep the last picture */ } }
          poll();
        }, 2500);
      })();
      return root;
    },

    // Lessons: corrections of the bot's answers (masked), newest first. The owner approves, rejects or deletes them.
    async lessons() {
      const d = await api("lessons");
      const FEATURE = { doc_control: "Document control", file_request: "File requests", cover_sheet: "Cover sheets" };
      const STATE = { proposed: ["Proposed", "warn"], approved: ["Approved", ""], rejected: ["Rejected", "bad"] };
      const total = (k) => Object.values(d.counts.by_feature[k] || {}).reduce((a, b) => a + b, 0);
      const waiting = Object.values(d.counts.by_feature).reduce((a, v) => a + (v.proposed || 0), 0);
      const button = (label, cls, onclick) => h("button", { type: "button", cls: "btn small" + cls, onclick }, label);
      const rows = d.lessons.map(l => {
        const [label, tone] = STATE[l.status];
        return h("div", { cls: "arow lrow", "data-k": l.feature },
          h("div", { cls: "grow" }, h("strong", {}, l.correction || "(no words kept)"),
            h("div", { cls: "muted" }, "Asked: " + (l.trigger || "-")),
            h("div", { cls: "muted" }, "Reply: " + (l.said || "-")),
            h("div", { cls: "muted" }, [FEATURE[l.feature], (l.refs || []).join(", "), "by " + l.by, ago(Date.parse(l.at) / 1000)].filter(Boolean).join("  ·  "))),
          h("div", { cls: "row" }, h("span", { cls: "dot " + tone, "aria-hidden": "true" }), h("span", {}, label),
            l.status === "approved" ? null : button("Approve", "", () => act("lesson/approve", { id: l.id })),
            l.status === "rejected" ? null : button("Reject", "", () => act("lesson/reject", { id: l.id })),
            button("Delete", " danger", () => openModal("Delete this lesson?", [h("p", {}, "It is removed for good. This cannot be undone.")],
              () => api("lesson/delete", { id: l.id, confirm: true }), "Delete", true))));
      });
      let f = "all";
      const show = () => rows.forEach(r => { r.hidden = !(f === "all" || r.dataset.k === f); });
      const chips = h("div", { cls: "chips", role: "group", "aria-label": "Filter by feature" },
        [["all", "All " + d.counts.count], ...Object.entries(FEATURE).map(([k, l]) => [k, l + " " + total(k)])].map(([k, l]) =>
          h("button", { type: "button", cls: "fchip", "aria-pressed": k === "all" ? "true" : "false", onclick: (e) => {
            f = k; chips.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", b === e.currentTarget ? "true" : "false")); show(); } }, l)));
      return [h("h1", {}, "Lessons"), h("p", { cls: "lead" }, "What owners and admins corrected. Only approved lessons are ever used as reference; names, numbers and plates are not kept."),
        d.enabled ? null : h("p", { cls: "muted" }, "Capture is off (brain.lessons.enabled)."),
        waiting ? h("p", { cls: "muted" }, waiting + (waiting === 1 ? " lesson is" : " lessons are") + " waiting for your approval.") : null,
        d.lessons.length ? h("div", {}, chips, h("div", { cls: "card alog" }, rows))
          : emptyCard("", "No lessons yet", "A lesson appears here when an owner or admin corrects an answer, a file or a cover sheet.")];
    },

    // Control board: every setting in plain words, grouped. Each change is validated, backed up, audited and undoable.
    async control() {
      const d = await api("control");
      const status = h("span", { cls: "muted" });
      const say = (msg) => { status.textContent = msg; };
      const save = async (row, value, confirm) => {
        try { await api("control/set", { key: row.key, value, confirm }); render(); }
        catch (x) { say(x.message); toast(x.message, "bad"); render(); }
      };
      const control = (row) => {
        if (row.kind === "bool") {
          const box = h("input", { type: "checkbox", checked: row.value === true, "aria-label": row.label, onchange: () => {
            const on = box.checked;
            if (row.guard && (row.guard_when === "off" ? !on : on)) {
              box.checked = !on;
              openModal((on ? "Turn on: " : "Turn off: ") + row.label + "?", [h("p", {}, row.note || "This is a guarded setting."), confirmBox(row.guard, "the change")],
                (f) => api("control/set", { key: row.key, value: on, confirm: val(f, "confirm") }), on ? "Turn on" : "Turn off", true);
            } else save(row, on);
          } });
          return h("label", { cls: "tog" }, box, h("span", {}, row.value === true ? "on" : "off"));
        }
        if (row.kind === "choice") {
          const sel = h("select", { "aria-label": row.label, onchange: () => save(row, sel.value) },
            (row.choices.includes(row.value) ? [] : [row.value]).concat(row.choices)        // a value outside the list still shows
              .map(c => h("option", { value: c, selected: c === row.value }, c)));
          return sel;
        }
        if (row.kind === "pair") {
          const a = h("input", { type: "number", step: "any", min: row.lo, max: row.hi, value: row.value[0], "aria-label": row.label + " min" });
          const b = h("input", { type: "number", step: "any", min: row.lo, max: row.hi, value: row.value[1], "aria-label": row.label + " max" });
          return h("div", { cls: "row" }, a, b, h("button", { cls: "btn small", onclick: () => save(row, [Number(a.value), Number(b.value)]) }, "Save"));
        }
        const inp = h("input", { type: "number", step: row.kind === "int" ? "1" : "any", min: row.lo, max: row.hi, value: row.value, "aria-label": row.label });
        return h("div", { cls: "row" }, inp, h("button", { cls: "btn small", onclick: () => save(row, Number(inp.value)) }, "Save"));
      };
      const group = (g) => h("div", { cls: "card gcard" }, h("h2", {}, g.title), h("p", { cls: "muted" }, g.blurb),
        g.rows.map(r => h("div", { cls: "ctl", "data-key": r.key, "data-q": (r.label + " " + (r.help || "") + " " + r.key + " " + g.title).toLowerCase() },
          h("div", { cls: "ctl-text" }, h("strong", {}, r.label), r.help ? h("div", { cls: "muted" }, r.help) : null,
            h("div", { cls: "muted small" }, [r.restart ? "Needs a restart" : "Applies at once", r.guard ? "Asks you to confirm" : null].filter(Boolean).join("  \u00B7  "))),
          control(r))));
      const undo = d.undo.available
        ? h("button", { cls: "btn", onclick: () => openModal("Undo the last change?", [h("p", {}, "Last change: " + d.undo.action + (d.undo.detail ? " (" + d.undo.detail + ")" : "") + "."),
            h("p", { cls: "muted" }, "Only what that change touched goes back; the rest stays. Pressing undo again redoes it."),
            d.undo.needs && d.undo.needs.length ? confirmBox(d.undo.needs.join(" "), "this undo (it turns something guarded back on)") : null],
            (f) => api("control/undo", { confirm: d.undo.needs && d.undo.needs.length ? val(f, "confirm") : true }), "Undo", true) }, "Undo last change")
        : h("button", { cls: "btn", disabled: true }, "Nothing to undo");
      const stop = h("button", { cls: "btn " + (d.stopped ? "primary" : "danger"), onclick: () => openModal(d.stopped ? "Start the bot again?" : "Stop the bot?",
        [h("p", {}, d.stopped ? "The bot will be allowed to send replies again." : "The bot stops sending anything until you start it again.")],
        () => api("bot/stop", { stop: !d.stopped, confirm: true }), d.stopped ? "Start the bot" : "Stop the bot", !d.stopped) }, d.stopped ? "Start the bot" : "Stop the bot");
      const restart = d.restart_available ? h("button", { cls: "btn", onclick: () => openModal("Restart the bot?",
        [h("p", {}, "Stops the bot and starts it again the safe way (the boot scripts). It is offline for a short moment, and saved changes take effect.")],
        () => api("bot/restart", { confirm: true }), "Restart") }, "Restart the bot") : h("span", { cls: "muted" }, "Restart: use the boot scripts here.");
      const empty = h("div", { cls: "empty", hidden: true }, h("strong", {}, "No setting matches that"), h("div", {}, "Try a shorter word, like voice, limit or approval."));
      const search = h("input", { type: "search", placeholder: "Search every setting", "aria-label": "Search settings", autocomplete: "off",
        oninput: () => {
          const q = search.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
          let any = false;
          document.querySelectorAll(".gcard").forEach(g => {
            let n = 0;
            g.querySelectorAll(".ctl").forEach(c => { const hit = q.every(w => c.dataset.q.includes(w)); c.hidden = !hit; if (hit) n++; });
            g.hidden = n === 0; if (n) any = true;
          });
          empty.hidden = any;
        } });
      const wanted = (() => { try { const k = sessionStorage.getItem("zevbotpanel_focus"); sessionStorage.removeItem("zevbotpanel_focus"); return k; } catch (e) { return null; } })();
      if (wanted) setTimeout(() => {
        const row = document.querySelector('.ctl[data-key="' + wanted.replace(/[^A-Za-z0-9_.]/g, "") + '"]');
        if (row) { row.scrollIntoView({ behavior: REDUCED ? "auto" : "smooth", block: "center" }); row.classList.add("flash"); setTimeout(() => row.classList.remove("flash"), 2200); }
      }, 120);
      return [h("h1", {}, "Control board"),
        h("p", { cls: "lead" }, "Every setting of the bot, in plain words. Each change is checked, backed up and written to the activity log, and you can undo the last one. People, roles and reply modes are on ",
          h("a", { href: "#people" }, "People"), "."),
        h("div", { cls: "card" }, h("div", { cls: "row" }, stop, restart, undo, status)),
        h("div", { cls: "searchbar" }, search), empty,
        ...d.groups.map(group)];
    },

    async people() {
      const d = await api("people");
      const form = (p) => {
        const els = [field("First name", "name", { value: p ? p.name : "", maxlength: 40, required: true }),
          field(p ? "New phone number (leave empty to keep the current one)" : "Phone number (for example +971 50 123 4567)", "number",
            { required: !p, autocomplete: "off", inputmode: "tel" }),
          select("Role", "role", d.roles, p ? p.role : "viewer"),
          select("Language", "language", p && !p.language ? ["", ...d.languages] : d.languages, p ? p.language : "English")];
        if (p && p.cm_and_re) els.push(field(`Type ${d.confirm_approver} to confirm a new number (this person is the CM and the RE)`, "confirm", { autocomplete: "off" }));
        return els;
      };
      const read = (f) => ({ name: val(f, "name"), number: val(f, "number"), role: val(f, "role"), language: val(f, "language"), confirm: val(f, "confirm") });
      const MODES = [["normal", "Normal", "The bot replies as usual."],
        ["commands_only", "Commands only", "The bot replies only to commands (/gp, /sync, approvals and sign orders, code requests) and to its own open questions."],
        ["silent", "Silent", "The bot keeps the messages but never replies. You answer yourself."]];
      const LABEL = Object.fromEntries(MODES.map(m => [m[0], m[1]]));
      const refs = new Map();           // person id -> {seg, note}
      const paint = (p) => {
        const r = refs.get(p.id);
        if (!r) return;
        r.seg.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", b.dataset.mode === p.reply_mode ? "true" : "false"));
        r.note.textContent = note(p) + (r.held ? "  \u00B7  Not sent to them so far: " + r.held : "");
        r.card.dataset.mode = p.reply_mode;
      };
      const lock = (p, on) => { const r = refs.get(p.id); if (r) r.seg.querySelectorAll("button").forEach(b => { b.disabled = on; }); };
      async function applyMode(p, mode, quiet) {
        if (p.busy) return;
        p.busy = true; lock(p, true);                          // no second click while this one is in flight
        const before = p.reply_mode;
        p.reply_mode = mode; paint(p);                        // optimistic: the control moves at once
        try {
          await api("person/reply_mode", { id: p.id, mode });
          const mine = lastUndoId;                            // this change's id
          if (!quiet) toast((p.name || p.card) + " is now: " + LABEL[mode] + ". It applies within seconds.", "ok",
            { label: "Undo", run: async () => {
              p.reply_mode = before; paint(p);
              try { await api("control/undo", { confirm: true, expect: mine }); toast("Back to: " + LABEL[before] + ".", "ok"); }
              catch (x) { toast(x.message, "bad"); }
              render();                                       // show what the server really has
            } });
        } catch (x) { p.reply_mode = before; paint(p); toast(x.message + " It was put back to: " + LABEL[before] + ".", "bad"); }   // rolled back
        finally { p.busy = false; lock(p, false); }
      }
      function setMode(p, mode) {
        if (mode === p.reply_mode) return;
        const boss = p.role === "owner" || p.role === "admin";
        if (mode === "silent" && boss) {
          openModal("Silence " + (p.name || p.card) + "?", [h("p", {}, MODES[2][2]),
            h("p", { cls: "notice" }, "Silent also ignores their sign and approve orders. Choose Commands only to keep those working."),
            h("p", { cls: "muted" }, "Applies within seconds, no restart needed. You can switch back any time.")],
            () => api("person/reply_mode", { id: p.id, mode }), "Yes, make it silent", true);
          return;
        }
        applyMode(p, mode);          // one tap: applied at once, with an Undo
      }
      const seg = (p) => h("div", { cls: "seg", role: "group", "aria-label": "Reply mode for " + p.card },
        MODES.map(([m, label, tip], i, all) => h("button", { type: "button", cls: "m-" + m, title: tip, "data-mode": m, "aria-pressed": p.reply_mode === m ? "true" : "false",
          onclick: () => setMode(p, m),
          onkeydown: (e) => {                                  // roving arrows inside the control
            const k = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
            if (!k) return;
            e.preventDefault();
            const bs = e.currentTarget.parentNode.querySelectorAll("button");
            bs[(i + k + all.length) % all.length].focus();
          } }, label)));
      const note = (p) => p.reply_mode === "commands_only" ? "Replies only to commands." : p.reply_mode === "silent" ? "Never replies. You answer." : "";
      const cards = d.people.map(p => {
        const sg = seg(p), nt = h("div", { cls: "state" }, note(p) + (p.held ? "  \u00B7  Not sent to them so far: " + p.held : ""));
        const card = h("div", { cls: "person" + (p.disabled ? " dis" : ""), "data-mode": p.reply_mode, "data-q": ((p.name || "") + " " + p.card + " " + p.role).toLowerCase() },
          h("div", { cls: "id" }, h("div", { cls: "name" }, p.name || "(no name)"),
            h("div", { cls: "sub2" }, [p.role, p.language, p.card, p.disabled ? "disabled" : !p.can_message ? "not allowed" : ""].filter(Boolean).join("  \u00B7  "))),
          sg,
          h("div", { cls: "tools" },
            h("button", { cls: "btn small", onclick: () => openModal("Change " + (p.name || p.card), form(p),
              (f) => api("person/edit", Object.assign({ id: p.id }, read(f)))) }, "Edit"),
            h("button", { cls: "btn small", onclick: () => openModal((p.disabled ? "Enable " : "Disable ") + (p.name || p.card) + "?",
              [h("p", {}, p.disabled ? "They will be able to message the bot again." : "They stay in the list but the bot will ignore them and never message them.")],
              () => api("person/disable", { id: p.id, disabled: !p.disabled }), p.disabled ? "Enable" : "Disable") }, p.disabled ? "Enable" : "Disable"),
            h("button", { cls: "btn small danger", onclick: () => openModal("Remove " + (p.name || p.card) + "?",
              [h("p", {}, "This removes the person, their role and their access completely.")],
              () => api("person/remove", { id: p.id }), "Remove", true) }, "Remove")),
          nt);
        refs.set(p.id, { seg: sg, note: nt, card, held: p.held });
        return card;
      });
      let fMode = "all", fText = "";
      const none = h("div", { cls: "empty", hidden: true }, h("strong", {}, "Nobody matches"), h("div", {}, "Clear the search or pick All."));
      const applyFilter = () => {
        cards.forEach(c => { c.hidden = !((fMode === "all" || c.dataset.mode === fMode) && (!fText || c.dataset.q.includes(fText))); });
        none.hidden = cards.some(c => !c.hidden);
      };
      const chips = h("div", { cls: "chips", role: "group", "aria-label": "Filter by reply mode" },
        [["all", "All"], ["normal", "Normal"], ["commands_only", "Commands only"], ["silent", "Silent"]].map(([m, l]) =>
          h("button", { type: "button", cls: "fchip", "aria-pressed": m === "all" ? "true" : "false", onclick: (e) => {
            fMode = m; chips.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", b === e.currentTarget ? "true" : "false")); applyFilter(); } }, l)));
      const find = h("input", { type: "search", placeholder: "Find a person", "aria-label": "Find a person", autocomplete: "off",
        oninput: () => { fText = find.value.trim().toLowerCase(); applyFilter(); } });
      const bosses = d.people.filter(p => (p.role === "owner" || p.role === "admin") && !p.disabled);
      const tip = bosses.length > 1 && bosses.some(p => p.reply_mode === "normal")
        ? h("p", { cls: "hint" }, "To stop the bot answering a second admin's everyday messages, set them to Commands only. Their sign and approve orders keep working.") : null;
      return [h("h1", {}, "People"),
        h("p", { cls: "lead" }, "Everyone the bot knows. Pick a mode to change how the bot treats a person; it applies within seconds and you can undo it. Phone numbers are never shown here."),
        tip,
        h("div", { cls: "row", }, h("button", { cls: "btn primary", onclick: () => openModal("Add a person", form(null),
          (f) => api("person/add", read(f)), "Add person") }, "Add a person")),
        cards.length > 3 ? h("div", { cls: "filters" }, find, chips) : null, none,
        h("div", { cls: "people" }, cards.length ? cards : h("div", { cls: "empty" }, h("strong", {}, "Nobody yet"), h("div", {}, "Add the first person with the button above.")))];
    },

    async approvals() {
      const d = await api("approvals");
      const c = d.config, s = d.store;
      const out = [h("h1", {}, "Approvals (gate passes)")];
      if (!c.configured) out.push(h("div", { cls: "card" }, h("p", {}, "There is no approvals section in the config yet.")));
      else {
        const change = (which) => openModal("Change the " + which.toUpperCase(),
          [field("New " + which.toUpperCase() + " phone number", "number", { required: true, inputmode: "tel", autocomplete: "off" }),
            confirmBox(d.confirm_approver, "the change")],
          (f) => api("approvals/approver", { which, number: val(f, "number"), confirm: val(f, "confirm") }), "Change", true);
        const toLive = c.mode !== "live";
        out.push(h("div", { cls: "card" },
          h("div", { cls: "switch" }, h("span", {}, "Approval flow"), c.enabled ? pill("on", "ok") : pill("off", "off")),
          h("div", { cls: "switch" }, h("span", {}, "Mode: ", c.mode === "live" ? pill("LIVE (real CM and RE)", "warn") : pill("test (owners act as CM / RE)", "ok")),
            h("button", { cls: "btn small" + (toLive ? " danger" : ""), onclick: () => openModal(toLive ? "Switch approvals to LIVE?" : "Switch approvals back to test?",
              toLive ? [h("p", {}, "Real gate passes will go to the real CM and RE."), confirmBox(d.confirm_live, "LIVE mode")] : [h("p", {}, "Only the owners' own numbers will act as CM and RE.")],
              (f) => api("approvals/mode", { mode: toLive ? "live" : "test", confirm: val(f, "confirm") }), toLive ? "Switch to LIVE" : "Switch to test", toLive) },
              toLive ? "Switch to LIVE" : "Switch to test")),
          h("div", { cls: "switch" }, h("span", {}, "CM: ", h("span", { cls: "k" }, c.cm)), h("button", { cls: "btn small", onclick: () => change("cm") }, "Change")),
          h("div", { cls: "switch" }, h("span", {}, "RE: ", h("span", { cls: "k" }, c.re)), h("button", { cls: "btn small", onclick: () => change("re") }, "Change")),
          c.unsigned.length ? h("p", { cls: "muted" }, `No signature image for ${c.unsigned.join(" and ")}: passes stop at that step until one is added to the config.`) : null,
          h("p", { cls: "muted" }, `Timers: reminder after ${c.timers.remind_after_h ?? "-"} h, owners told after ${c.timers.owners_after_h ?? "-"} h, expires after ${c.timers.expire_after_h ?? "-"} h.`)));
      }
      out.push(h("h2", {}, "Pending passes"));
      if (!s.installed) out.push(h("div", { cls: "card muted" }, "The approvals engine is not installed yet."));
      else if (!s.store) out.push(emptyCard("", "No gate pass approvals yet", "When someone asks for a gate pass and it goes for approval, it shows up here."));
      else if (s.error) out.push(h("p", { cls: "error" }, s.error));
      else out.push(h("div", { cls: "card" }, s.passes.length ? h("table", {},
        h("thead", {}, h("tr", {}, ["Pass", "Status", "Requested by", "Waiting", "Expires in"].map(t => h("th", {}, t)))),
        h("tbody", {}, s.passes.map(p => h("tr", {}, h("td", {}, p.id), h("td", {}, p.state), h("td", { cls: "k" }, p.requester),
          h("td", {}, p.waiting_h + " h"), h("td", {}, p.expires_in_h + " h"))))) : h("p", { cls: "muted" }, "Nothing waiting.")));
      return out;
    },

    async rules() {
      const d = await api("rules");
      const out = [h("h1", {}, "Rules and suggestions")];
      if (!d.enabled) { out.push(emptyCard("", "Rules are not set up yet", "The profiles folder is not configured (it must be outside the repo), so there is nothing to show.")); return out; }
      out.push(h("h2", {}, "Suggestions waiting for an owner"));
      out.push(h("div", { cls: "card" }, d.suggestions.length ? h("table", {}, h("tbody", {}, d.suggestions.map(s => h("tr", {},
        h("td", {}, s.date), h("td", {}, s.from, " ", h("span", { cls: "muted" }, "(" + s.role + ")")), h("td", {}, "“" + s.phrase + "”"),
        h("td", {}, h("div", { cls: "row" },
          h("button", { cls: "btn small primary", onclick: () => act("suggestion/approve", { id: s.id }) }, "Approve"),
          h("button", { cls: "btn small", onclick: () => act("suggestion/reject", { id: s.id }) }, "Reject"))))))) :
        h("p", { cls: "muted" }, "No suggestions.")));
      out.push(h("h2", {}, "Rules per person"));
      if (!d.key_ready) out.push(h("p", { cls: "muted" }, "The bot has not run yet on this PC, so no rules exist."));
      out.push(h("div", { cls: "card" }, d.people.map(p => h("div", { cls: "rule" }, h("strong", {}, p.name || p.masked), " ",
        h("span", { cls: "muted" }, p.role), p.rules.length ? h("ul", {}, p.rules.map(r => h("li", {}, r.date + ": " + r.phrase, " ",
          h("button", { cls: "btn link small", onclick: () => openModal("Remove this rule?", [h("p", {}, r.phrase)],
            () => api("rule/remove", { id: p.id, phrase: r.phrase }), "Remove", true) }, "remove")))) : h("span", { cls: "muted" }, " - no rules")))));
      out.push(h("h2", {}, "Banned phrases"));
      if (!d.banned_enabled) out.push(h("p", { cls: "muted" }, "The banned phrases file is not set up."));
      else {
        const ta = h("textarea", { name: "banned" }); ta.value = d.banned.join("\n");
        const msg = h("span", { cls: "muted" });
        out.push(h("div", { cls: "card" }, h("p", { cls: "muted" }, "One phrase per line. The bot removes these from every reply."), ta,
          h("div", { cls: "row" }, h("button", { cls: "btn primary", onclick: async () => {
            try { const r = await api("banned/save", { text: ta.value }); msg.textContent = "Saved " + r.count + " phrases."; }
            catch (x) { msg.textContent = x.message; }
          } }, "Save phrases"), msg)));
      }
      return out;
    },

    async settings() {
      const d = await api("settings");
      const send = h("input", { type: "checkbox", name: "send", checked: d.SEND_ENABLED });
      const dry = h("input", { type: "checkbox", name: "dry", checked: d.DRY_RUN });
      const saveFlags = () => {
        const opening = (send.checked && !d.SEND_ENABLED) || (!dry.checked && d.DRY_RUN);
        openModal(opening ? "Allow real sending?" : "Save the sending switches?",
          opening ? [h("p", {}, "With sending on and test mode off, the bot sends real WhatsApp messages."), confirmBox(d.confirm_send, "real sending")]
            : [h("p", {}, "Save the new switch positions.")],
          (f) => api("settings/flags", { SEND_ENABLED: send.checked, DRY_RUN: dry.checked, confirm: val(f, "confirm") }), "Save", opening);
      };
      const lim = h("form", { onsubmit: async (e) => {
        e.preventDefault();
        try { await api("settings/limits", { rate_max: val(lim, "rate_max"), rate_window_s: val(lim, "rate_window_s"), daily_cap: val(lim, "daily_cap") }); render(); }
        catch (x) { toast(x.message, "bad"); }
      } }, h("div", { cls: "grid" },
        field("Messages allowed per window", "rate_max", { type: "number", min: 1, max: 100, value: d.rate_max }),
        field("Window length (seconds)", "rate_window_s", { type: "number", min: 1, max: 86400, value: d.rate_window_s }),
        field("Daily cap (messages per 24 h)", "daily_cap", { type: "number", min: 1, max: 10000, value: d.daily_cap })),
        h("button", { cls: "btn primary", type: "submit" }, "Save limits"));
      return [h("h1", {}, "Settings"),
        h("div", { cls: "card" }, h("h2", {}, "Sending"),
          h("div", { cls: "switch" }, h("label", { cls: "tog" }, send, h("span", {}, "Sending enabled (SEND_ENABLED)"))),
          h("div", { cls: "switch" }, h("label", { cls: "tog" }, dry, h("span", {}, "Test mode: write replies to a file instead of sending (DRY_RUN)"))),
          h("p", { cls: "muted" }, "Real messages go out only when sending is enabled AND test mode is off."),
          h("button", { cls: "btn primary", onclick: saveFlags }, "Save switches")),
        h("div", { cls: "card" }, h("h2", {}, "Limits"), lim)];
    },

    async files() {
      const d = await api("files");
      const head = [h("h1", {}, "Files"), h("p", { cls: "lead" }, "What the file index knows about the server folders and mail attachments. Names are shown relative to their folder. This page only reads.")];
      if (!d.exists) return [...head, emptyCard("", "No file index yet", "The index is built by the crawler, which has not run on this PC. Once it has, this page fills in.")];
      if (d.readable === false) return [...head, emptyCard("", "The file index could not be read just now", "It may be busy. Reload the page in a moment.")];
      const k = d.health, num = (n) => Number(n || 0).toLocaleString();
      const when = (ts) => ts ? ago(ts, k.now) : "not yet";
      const mb = (b) => b >= 1073741824 ? (b / 1073741824).toFixed(1) + " GB" : Math.max(0, Math.round(b / 1048576)) + " MB";
      const line = (l, v) => h("div", { cls: "arow" }, h("div", { cls: "grow" }, l), h("div", { cls: "when" }, v));
      const figs = h("div", { cls: "figures" }, [[num(k.server_files), "Server files"], [num(k.hashed) + " / " + num(k.pending), "Hashed / waiting"],
        [num(k.mail_rows), "Mail attachment rows"], [num(k.downloaded), "Downloaded copies" + (k.downloaded ? " (" + mb(k.downloaded_bytes) + ")" : "")]]
        .map(([n, l]) => h("div", {}, h("div", { cls: "n" }, n), h("div", { cls: "l" }, l))));
      const errs = k.errors.length ? k.errors.map(e => line(e.label, num(e.count))) : [line("Errors", "none")];
      const health = h("div", { cls: "card alog" }, line("Last full crawl", when(k.last_full_at)), line("Last complete re-check", when(k.last_restat_at)),
        line("Server shares online", k.roots_total ? k.roots_online + " of " + k.roots_total : "none set up"), errs);
      // reference look-up
      const input = h("input", { type: "search", name: "ref", placeholder: "SD-MEC-0046", autocomplete: "off", maxlength: "40", "aria-label": "Reference" });
      const out = h("div", { cls: "flook", "aria-live": "polite" });
      const rowOf = (r) => h("div", { cls: "arow" },
        h("div", { cls: "grow" }, h("strong", { cls: "fname" }, r.name), r.folder ? h("div", { cls: "muted fname" }, r.folder) : null),
        h("div", { cls: "muted when" }, [pill(r.state === "stale" ? "stale" : "present", r.state === "stale" ? "warn" : "ok"),
          h("div", {}, [r.kind, r.code, r.source === "mail" ? "mail" : "server"].filter(Boolean).join("  ·  ")),
          h("div", {}, [r.pages ? r.pages + (r.pages === 1 ? " page" : " pages") : "", r.source === "mail" ? (r.local_copy ? "copy on E:" : "no copy on E:") : ""].filter(Boolean).join("  ·  "))]));
      const run = async (e) => {
        e.preventDefault();
        const q = input.value.trim();
        out.textContent = "";
        if (!q) return;
        try {
          const r = await api("files/lookup?ref=" + encodeURIComponent(q));
          if (!r.exists) { out.appendChild(h("p", { cls: "muted" }, "There is no file index yet, so there is nothing to look up.")); return; }
          if (r.readable === false) { out.appendChild(h("p", { cls: "muted" }, "The file index could not be read just now. Try again in a moment.")); return; }
          if (!r.count) { out.appendChild(h("p", { cls: "muted" }, "Nothing indexed for " + r.ref + " yet.")); return; }
          out.appendChild(h("h2", {}, r.ref));
          r.groups.forEach(g => out.appendChild(h("div", {}, h("h3", { cls: "frev" }, g.rev === null ? "Revision not stated" : "Revision " + g.rev), h("div", { cls: "card alog" }, g.rows.map(rowOf)))));
          if (r.truncated) out.appendChild(h("p", { cls: "muted" }, "More files exist than are shown."));
        } catch (x) { out.appendChild(h("p", { cls: "error", role: "alert" }, x.message)); }
      };
      const look = h("div", { cls: "card" }, h("h2", {}, "Look up a reference"),
        h("form", { cls: "row flookform", onsubmit: run }, h("div", { cls: "grow" }, input), h("button", { cls: "btn primary", type: "submit" }, "Look up")), out);
      const recent = d.recent.length ? h("div", { cls: "card alog" }, d.recent.map(r => h("div", { cls: "arow" },
        h("div", { cls: "grow" }, h("strong", { cls: "fname" }, r.name), h("div", { cls: "muted fname" }, [r.ref, r.rev !== null && r.rev !== undefined ? "Rev " + r.rev : "", r.kind, r.folder].filter(Boolean).join("  ·  "))),
        h("div", { cls: "muted when", title: r.seen || "" }, ago(r.seen_at, k.now), h("div", {}, r.source === "mail" ? "mail" : "server")))))
        : emptyCard("", "No arrivals yet", "New files show up here once the crawler has listed some.");
      return [...head, figs, health, look, h("h2", {}, "Recent arrivals"), recent];
    },

    async activity() {
      const d = await api("activity");
      const KIND = (e) => { const a = (e.action || "").toLowerCase();
        return /reply mode/.test(a) ? ["Reply mode", "reply"] : /person|number/.test(a) ? ["People", "people"] : /setting|limit|switch|approver|mode|undo/.test(a) ? ["Settings", "settings"]
          : /bot|restart|stop/.test(a) ? ["Bot", "bot"] : /login|logout|password/.test(a) ? ["Login", "login"] : ["Other", "other"]; };
      const when = (ts) => { const t = Date.parse(ts); if (!t) return ts; return ago(t / 1000); };
      let f = "all";
      const rows = d.entries.map(e => { const [label, k] = KIND(e);
        return h("div", { cls: "arow", "data-k": k },
          h("div", { cls: "grow" }, h("strong", {}, e.action), e.detail ? h("div", { cls: "muted" }, e.detail) : null),
          h("div", { cls: "muted when", title: e.ts.replace("T", " ").replace("+00:00", " UTC") }, when(e.ts), h("div", {}, label + "  \u00B7  " + e.who))); });
      const show = () => rows.forEach(r => { r.hidden = !(f === "all" || r.dataset.k === f); });
      const chips = h("div", { cls: "chips", role: "group", "aria-label": "Filter the log" },
        [["all", "Everything"], ["settings", "Settings"], ["people", "People"], ["reply", "Reply modes"], ["bot", "Stop / restart"], ["login", "Logins"]].map(([k, l]) =>
          h("button", { type: "button", cls: "fchip", "aria-pressed": k === "all" ? "true" : "false", onclick: (e) => {
            f = k; chips.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", b === e.currentTarget ? "true" : "false")); show(); } }, l)));
      return [h("h1", {}, "Activity log"), h("p", { cls: "lead" }, "Every change made in this panel, newest first. Numbers show only their last 4 digits."),
        d.entries.length ? h("div", {}, chips, h("div", { cls: "card alog" }, rows))
          : emptyCard("", "Nothing recorded yet", "Every change made in this panel will be listed here, newest first.")];
    },
  };

  async function act(path, body) {
    try { await api(path, body); render(); } catch (x) { toast(x.message, "bad"); }
  }

  async function render() {
    const name = (location.hash || "#dashboard").slice(1);
    const key = pages[name] ? name : "dashboard";
    const fn = pages[name] || pages.dashboard;
    document.querySelectorAll(".side a[data-page]").forEach(a => a.classList.toggle("on", a.dataset.page === key));
    if (!view.firstChild || view.querySelector(".skel")) { view.textContent = ""; view.appendChild(skeleton(key)); }
    let node;
    try {
      const kids = (await fn()).filter(Boolean);
      node = h("div", { cls: "page" }, kids);
    } catch (x) {
      node = h("div", { cls: "empty page" }, h("strong", {}, "That page could not load"),
        h("div", {}, x.message), h("p", {}, h("button", { cls: "btn", onclick: render }, "Try again")));
    }
    const swap = () => {
      view.textContent = ""; view.appendChild(node);
    };
    if (document.startViewTransition && !still() && view.dataset.shown && view.dataset.shown !== key) document.startViewTransition(swap);
    else swap();
    view.dataset.shown = key;
  }

  // ---------- theme ----------
  const root = document.documentElement;
  const currentTheme = () => root.getAttribute("data-theme") || "light";
  document.getElementById("theme").addEventListener("click", () => toggleTheme());
  function toggleTheme() {
    const t = currentTheme() === "dark" ? "light" : "dark";
    root.setAttribute("data-theme", t);
    try { localStorage.setItem("zevbotpanel_theme", t); } catch (e) { /* storage blocked */ }
    document.dispatchEvent(new Event("themechange"));
  }

  // ---------- the bot heartbeat in the header ----------
  const beat = document.getElementById("beat"), botline = document.getElementById("botline");
  async function heartbeat() {
    if (document.hidden) return;
    try {
      const d = await api("dashboard", undefined, true);     // a poll: does not keep an idle session alive
      const up = d.processes !== null && d.bot_running && !d.stopped;
      beat.className = d.stopped ? "off" : up ? "" : d.processes === null ? "warn" : "off";
      const c = d.counts;
      botline.textContent = (d.stopped ? "Stopped" : up ? "Running" : d.processes === null ? "Status unknown" : "Not running")
        + (c ? "  \u00B7  last message " + ago(c.last_message_at, c.now) + "  \u00B7  " + (c.queued ? c.queued + " waiting" : "nothing waiting") : "");
    } catch (x) { beat.className = "warn"; botline.textContent = "Cannot reach the panel"; }
  }

  // ---------- search / command palette ----------
  const pal = h("div", { cls: "modal palette hidden", role: "dialog", "aria-modal": "true", "aria-label": "Search the panel" });
  document.body.appendChild(pal);
  let palItems = [], palSel = 0;
  let palOpener = null;
  async function openPalette() {
    palOpener = document.activeElement;
    pal.textContent = ""; pal.classList.remove("hidden");
    document.querySelectorAll("#main, .side, .top").forEach(el => el.setAttribute("inert", ""));
    const input = h("input", { type: "search", placeholder: "Search pages, settings and people...", "aria-label": "Search", autocomplete: "off" });
    const list = h("ul", { role: "listbox", id: "pal-list" });
    input.setAttribute("role", "combobox"); input.setAttribute("aria-controls", "pal-list"); input.setAttribute("aria-expanded", "true");
    pal.appendChild(h("div", { cls: "box" }, input, list, h("div", { cls: "hint" }, "Up / Down to move, Enter to open, Esc to close")));
    input.focus();
    const items = [];
    document.querySelectorAll(".side a[data-page]").forEach(a => items.push({ ic: "", t: "Go to " + a.querySelector("span").textContent.trim(),
      d: "page", q: a.textContent.toLowerCase(), run: () => { location.hash = a.dataset.page; } }));
    items.push({ ic: "", t: "Switch light / dark theme", d: "appearance", q: "theme dark light mode night", run: toggleTheme });
    items.push({ ic: "", t: "Stop or start the bot", d: "opens the Dashboard", q: "stop start pause bot kill switch", run: () => { location.hash = "dashboard"; } });
    items.push({ ic: "", t: "Undo the last change", d: "opens the Control board", q: "undo revert last change", run: () => { location.hash = "control"; } });
    const render_ = () => {
      const q = input.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
      palItems = items.filter(i => q.every(w => (i.q || i.t.toLowerCase()).includes(w))).slice(0, 40);
      palSel = Math.min(palSel, Math.max(0, palItems.length - 1));
      list.textContent = "";
      input.setAttribute("aria-activedescendant", palItems.length ? "pal-o" + palSel : "");
      if (!palItems.length) list.appendChild(h("li", { cls: "d" }, "Nothing found. Try another word."));
      palItems.forEach((i, n) => list.appendChild(h("li", { role: "option", id: "pal-o" + n, "aria-selected": n === palSel ? "true" : "false",
        onclick: () => choose(i), onmousemove: () => { palSel = n; paintSel(); } },
        h("span", { cls: "ic" }, i.ic), h("div", {}, h("div", { cls: "t" }, i.t), h("div", { cls: "d" }, i.d)))));
    };
    const paintSel = () => {
      list.querySelectorAll("li[role=option]").forEach((li, n) => li.setAttribute("aria-selected", n === palSel ? "true" : "false"));
      input.setAttribute("aria-activedescendant", palItems.length ? "pal-o" + palSel : "");           // screen readers follow the highlight
    };
    const choose = (i) => { closePalette(); i.run(); };
    input.addEventListener("input", () => { palSel = 0; render_(); });
    input.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") { e.preventDefault(); palSel = Math.min(palItems.length - 1, palSel + 1); paintSel(); list.querySelector('[aria-selected="true"]') && list.querySelector('[aria-selected="true"]').scrollIntoView({ block: "nearest" }); }
      else if (e.key === "ArrowUp") { e.preventDefault(); palSel = Math.max(0, palSel - 1); paintSel(); list.querySelector('[aria-selected="true"]') && list.querySelector('[aria-selected="true"]').scrollIntoView({ block: "nearest" }); }
      else if (e.key === "Enter" && palItems[palSel]) { e.preventDefault(); choose(palItems[palSel]); }
    });
    render_();
    try {                                         // settings and people join the list once they arrive
      const [c, p] = await Promise.all([api("control", undefined, true), api("people", undefined, true)]);
      c.groups.forEach(g => g.rows.forEach(r => items.push({ ic: "", t: r.label, d: "setting \u00B7 " + g.title, q: (r.label + " " + (r.help || "") + " " + r.key + " " + g.title + " setting").toLowerCase(),
        run: () => { try { sessionStorage.setItem("zevbotpanel_focus", r.key); } catch (e) { /* ignore */ } if (location.hash === "#control") render(); else location.hash = "control"; } })));
      p.people.forEach(x => { x.name = x.name || ""; [["normal", "Normal"], ["commands_only", "Commands only"], ["silent", "Silent"]].forEach(([m, lab]) => {
        if (m !== x.reply_mode) items.push({ ic: "", t: "Set " + (x.name || x.card) + " to " + lab, d: "reply mode \u00B7 " + x.card, q: ("reply mode " + x.name + " " + x.card + " " + lab).toLowerCase(),
          run: () => { location.hash = "people"; if (m === "silent" && (x.role === "owner" || x.role === "admin")) toast("Open People and tap Silent: owners and admins need a confirmation.", "ok"); else window.__fallbackMode(x, m); } }); } ); });
      render_();
    } catch (x) { /* pages and actions still work */ }
  }
  window.__fallbackMode = async (x, m) => {                    // reply mode from the palette, same endpoint as the People page
    try {
      await api("person/reply_mode", { id: x.id, mode: m });
      const mine = lastUndoId;
      toast((x.name || x.card) + " is now: " + m.replace("_", " ") + ".", "ok",
        { label: "Undo", run: async () => { try { await api("control/undo", { confirm: true, expect: mine }); } catch (e) { toast(e.message, "bad"); } render(); } });
      render();
    } catch (e) { toast(e.message, "bad"); }
  };
  function closePalette() {
    if (pal.classList.contains("hidden")) return;
    pal.classList.add("hidden"); pal.textContent = "";
    if (modal.classList.contains("hidden")) document.querySelectorAll("#main, .side, .top").forEach(el => el.removeAttribute("inert"));
    if (palOpener && palOpener.isConnected) palOpener.focus();
    palOpener = null;
  }
  pal.addEventListener("keydown", (e) => trapTab(pal, e));
  pal.addEventListener("click", (e) => { if (e.target === pal) closePalette(); });
  document.getElementById("palette-btn").addEventListener("click", openPalette);
  document.getElementById("more").addEventListener("click", (e) => { e.preventDefault(); openPalette(); });
  document.addEventListener("keydown", (e) => {
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test((document.activeElement || {}).tagName || "");
    if ((e.key === "k" || e.key === "K") && (e.ctrlKey || e.metaKey)) { e.preventDefault(); openPalette(); }
    else if (e.key === "/" && !typing && modal.classList.contains("hidden") && pal.classList.contains("hidden")) { e.preventDefault(); openPalette(); }
    else if (e.key === "Escape") { closePalette(); closeModal(); }
  });

  // ---------- motion switch ----------
  const motionBtn = document.getElementById("motion");
  const paintMotion = () => { const off = motionOff(); motionBtn.setAttribute("aria-pressed", off ? "true" : "false"); motionBtn.setAttribute("aria-label", off ? "Turn motion on" : "Turn motion off"); };
  motionBtn.addEventListener("click", () => {
    const off = !motionOff();
    document.documentElement.setAttribute("data-motion", off ? "off" : "on");
    try { localStorage.setItem("zevbotpanel_motion", off ? "off" : "on"); } catch (e) { /* storage blocked */ }
    paintMotion(); toast(off ? "Motion is off. Everything still works, it just stays still." : "Motion is on.", "ok");
  });
  paintMotion();

  window.addEventListener("hashchange", render);
  modal.addEventListener("click", (e) => { if (e.target === modal) closeModal(); });
  modal.addEventListener("keydown", (e) => trapTab(modal, e));
  render();
  heartbeat();
  setInterval(heartbeat, 20000);
})();
