(() => {
  const $ = (id) => document.getElementById(id);

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtUs(val) {
    const n = Number(val || 0);
    return n >= 1000 ? `${n.toFixed(1)} us` : `${n.toFixed(2)} us`;
  }

  function renderWaveform(comp, activeScenario) {
    const container = $("waveform-container");
    const bug = comp?.fixed_priority_bug;
    const fix = comp?.native_inheritance_fix;
    if (!bug || !fix) {
      container.innerHTML = `<div class="panel-sub">No benchmark samples yet.</div>`;
      return;
    }

    const sBug = (bug.samples_us && bug.samples_us.length) ? bug.samples_us : [bug.latency_us.p50, bug.latency_us.p99];
    const sFix = (fix.samples_us && fix.samples_us.length) ? fix.samples_us : [fix.latency_us.p50, fix.latency_us.p99];
    const deadline = Number(bug.config?.deadline_us || 500);
    const maxY = Math.max(deadline * 1.2, ...sBug, ...sFix) * 1.08;

    const W = 720, H = 250, padL = 56, padR = 16, padT = 16, padB = 28;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const xOf = (i, len) => padL + (len <= 1 ? 0 : (i / (len - 1)) * plotW);
    const yOf = (v) => padT + plotH - (Math.min(v, maxY) / maxY) * plotH;

    const poly = (arr) => arr.map((v, i) => `${xOf(i, arr.length).toFixed(1)},${yOf(v).toFixed(1)}`).join(" ");

    const yTicks = [0, 500, 1000, 1500, Math.round(maxY / 100) * 100].filter((v, idx, a) => v <= maxY && a.indexOf(v) === idx);
    const gridLines = yTicks.map((v) => {
      const y = yOf(v).toFixed(1);
      return `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="#EAE8E2" stroke-width="1"/>
              <text x="${padL - 8}" y="${Number(y) + 4}" text-anchor="end" font-size="10" fill="#84837E" font-family="SF Mono, monospace">${v}</text>`;
    }).join("");

    const dlY = yOf(deadline).toFixed(1);
    const bugOpacity = activeScenario === "bench_inherit" ? "0.22" : "0.95";
    const fixOpacity = activeScenario === "bench_fixed" ? "0.25" : "0.98";

    container.innerHTML = `
      <svg id="wave-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="QNX 8.0 IPC latency waveform">
        ${gridLines}
        <line x1="${padL}" y1="${dlY}" x2="${W - padR}" y2="${dlY}" stroke="#9F2F2D" stroke-width="1.3" stroke-dasharray="5 4"/>
        <text x="${W - padR - 4}" y="${Number(dlY) - 5}" text-anchor="end" font-size="10" fill="#9F2F2D" font-family="SF Mono, monospace">DEADLINE ${deadline} us</text>
        <polyline class="wave-line" fill="none" stroke="#C63632" stroke-width="2" opacity="${bugOpacity}" points="${poly(sBug)}"/>
        <polyline class="wave-line" fill="none" stroke="#2E7D32" stroke-width="2.2" opacity="${fixOpacity}" points="${poly(sFix)}"/>
        <g id="probe-group" opacity="0">
          <line id="probe-vline" x1="${padL}" y1="${padT}" x2="${padL}" y2="${H - padB}" stroke="#5C5B57" stroke-width="1" stroke-dasharray="3 3"/>
          <circle id="probe-dot-bug" cx="${padL}" cy="${padT}" r="4" fill="#C63632" stroke="#FFFFFF" stroke-width="1.5"/>
          <circle id="probe-dot-fix" cx="${padL}" cy="${padT}" r="4" fill="#2E7D32" stroke="#FFFFFF" stroke-width="1.5"/>
        </g>
        <rect id="probe-hit" x="${padL}" y="${padT}" width="${plotW}" height="${plotH}" fill="transparent" style="cursor:crosshair"/>
        <text x="${padL}" y="${H - 6}" font-size="10" fill="#84837E" font-family="SF Mono, monospace">Sample #1</text>
        <text x="${W - padR}" y="${H - 6}" text-anchor="end" font-size="10" fill="#84837E" font-family="SF Mono, monospace">Sample #${Math.max(sBug.length, sFix.length)} (us)</text>
      </svg>
    `;

    const svgEl = $("wave-svg");
    const hitEl = $("probe-hit");
    const grp = $("probe-group");
    const vline = $("probe-vline");
    const dotBug = $("probe-dot-bug");
    const dotFix = $("probe-dot-fix");
    const readout = $("probe-readout");
    const maxN = Math.max(sBug.length, sFix.length);

    if (hitEl && svgEl && maxN > 1) {
      const updateProbe = (clientX) => {
        const rect = svgEl.getBoundingClientRect();
        const svgX = ((clientX - rect.left) / rect.width) * W;
        const ratio = Math.max(0, Math.min(1, (svgX - padL) / plotW));
        const idx = Math.round(ratio * (maxN - 1));
        const vb = sBug[Math.min(idx, sBug.length - 1)];
        const vf = sFix[Math.min(idx, sFix.length - 1)];
        const px = xOf(idx, maxN).toFixed(1);
        vline.setAttribute("x1", px);
        vline.setAttribute("x2", px);
        dotBug.setAttribute("cx", px);
        dotBug.setAttribute("cy", yOf(vb).toFixed(1));
        dotFix.setAttribute("cx", px);
        dotFix.setAttribute("cy", yOf(vf).toFixed(1));
        grp.setAttribute("opacity", "1");
        readout.textContent = `Sample #${idx + 1} · Fixed ${vb.toFixed(1)} us · Inherit ${vf.toFixed(1)} us · Delta -${(vb - vf).toFixed(1)} us`;
      };
      hitEl.addEventListener("mousemove", (ev) => updateProbe(ev.clientX));
      hitEl.addEventListener("mouseleave", () => {
        grp.setAttribute("opacity", "0");
        readout.textContent = "Hover waveform to inspect exact per-sample microsecond delta";
      });
    }

    $("quantile-strip").innerHTML = `
      <div class="q-box"><div class="mini-label">Fixed P50</div><div class="q-val" style="color:var(--red-ink)">${fmtUs(bug.latency_us.p50)}</div></div>
      <div class="q-box"><div class="mini-label">Fixed P99</div><div class="q-val" style="color:var(--red-ink)">${fmtUs(bug.latency_us.p99)}</div></div>
      <div class="q-box"><div class="mini-label">Inherit P50</div><div class="q-val" style="color:var(--green-ink)">${fmtUs(fix.latency_us.p50)}</div></div>
      <div class="q-box"><div class="mini-label">Inherit P99</div><div class="q-val" style="color:var(--green-ink)">${fmtUs(fix.latency_us.p99)}</div></div>
    `;
  }

  function renderDiagnosisAndGate(gate, diag) {
    const verdict = gate?.verdict || "--";
    const verdictEl = $("hero-verdict");
    verdictEl.textContent = verdict;
    verdictEl.className = `gate-verdict ${verdict === "PASS" ? "pass" : "fail"}`;

    const statusPill = $("diag-status-pill");
    const st = diag?.status || "INFO";
    statusPill.textContent = `${st} · ${diag?.health_score ?? "--"}/100`;
    statusPill.className = `pill ${st === "CRITICAL" ? "pill-red" : st === "DEGRADED" ? "pill-yellow" : "pill-green"}`;

    const checks = gate?.checks || [];
    $("gate-checks").innerHTML = `
      <div class="gate-row head"><span>Metric</span><span>Baseline</span><span>Current</span><span>Gate</span></div>
      ${checks.map((c) => `
        <div class="gate-row mono">
          <span>${esc(c.metric.replace("ipc_latency_", "").replace("_us", " (us)"))}</span>
          <span>${Number(c.baseline).toFixed(1)}</span>
          <span>${Number(c.current).toFixed(1)}</span>
          <span class="pill ${c.passed ? "pill-green" : "pill-red"}">${c.passed ? "PASS" : "FAIL"}</span>
        </div>
      `).join("")}
    `;

    const findings = diag?.findings || [];
    $("findings-list").innerHTML = findings.map((f) => `
      <div class="finding ${esc(f.severity)}">
        <div class="finding-top">
          <span class="finding-title">${esc(f.rule_id)} -- ${esc(f.title)}</span>
          <span class="pill ${f.severity === "CRITICAL" ? "pill-red" : f.severity === "WARN" ? "pill-yellow" : "pill-green"}">${esc(f.severity)}</span>
        </div>
        <p>${esc(f.evidence)}</p>
        <p><strong>Fix:</strong> ${esc(f.qnx_fix)}</p>
        ${f.code_hint ? `<pre class="code-box mono">${esc(f.code_hint)}</pre>` : ""}
      </div>
    `).join("");
  }

  function renderTrace(trace) {
    if (!trace) return;
    const sm = trace.summary || {};
    const dl = trace.dispatch_latency_us || {};
    $("trace-meta").textContent =
      `${sm.total_events || 0} events · ${sm.trace_duration_ms || 0} ms · INTR=${sm.interrupt_events || 0} · IPI=${sm.ipi_events || 0} · IPC=${sm.ipc_events || 0}`;
    $("trace-kev-size").textContent = trace.kev_bytes ? `${(trace.kev_bytes / 1024).toFixed(1)} KB .kev` : "parsed";

    const tl = (trace.timeline_preview || []).slice(0, 26);
    const maxRel = Math.max(1, ...tl.map((e) => Number(e.rel_us || 0)));
    const W = 700, H = 96, padL = 56, padR = 16;
    const colorOf = (ev) => {
      if (ev === "THRUNNING") return "#2E7D32";
      if (ev === "THREADY") return "#C78A00";
      if (ev === "THINTR" || ev === "SEND_IPI_64") return "#C63632";
      return "#1F6C9F";
    };
    const marks = tl.map((e) => {
      const x = padL + (Number(e.rel_us || 0) / maxRel) * (W - padL - padR);
      const y = e.cpu === "CPU:00" ? 28 : 66;
      return `<rect x="${x.toFixed(1)}" y="${y - 9}" width="6" height="18" rx="1.5" fill="${colorOf(e.event)}">
                <title>${esc(e.cpu)} ${esc(e.event)} ${esc(e.label)} @ +${e.rel_us} us</title>
              </rect>`;
    }).join("");

    $("trace-timeline").innerHTML = `
      <svg viewBox="0 0 ${W} ${H}" aria-label="CPU kernel event timeline">
        <text x="6" y="32" font-size="10.5" fill="#5C5B57" font-family="SF Mono, monospace">CPU:00</text>
        <line x1="${padL}" y1="28" x2="${W - padR}" y2="28" stroke="#E6E4DF" stroke-width="1"/>
        <text x="6" y="70" font-size="10.5" fill="#5C5B57" font-family="SF Mono, monospace">CPU:01</text>
        <line x1="${padL}" y1="66" x2="${W - padR}" y2="66" stroke="#E6E4DF" stroke-width="1"/>
        ${marks}
      </svg>
    `;

    const rows = (trace.top_dispatch_threads || []).slice(0, 6);
    $("trace-threads-body").innerHTML = rows.length
      ? rows.map((t) => `
          <tr>
            <td class="mono">${esc(t.proc_name)}/${esc(t.thread_name)}</td>
            <td class="mono">${t.pid}:${t.tid}</td>
            <td class="num">${t.samples}</td>
            <td class="num">${Number(t.p50_us).toFixed(2)}</td>
            <td class="num">${Number(t.p99_us).toFixed(2)}</td>
            <td class="num">${Number(t.max_us).toFixed(2)}</td>
          </tr>`).join("")
      : `<tr><td colspan="6" class="panel-sub">No paired THREADY->THRUNNING events in sample.</td></tr>`;

    $("kpi-dispatch").textContent = fmtUs(dl.p99);
    $("kpi-dispatch-sub").textContent = `Max ${fmtUs(dl.max)} · ${dl.samples || 0} dispatch pairs`;
  }

  function renderTargetTelemetry(status, resmgr) {
    const sys = status?.system || {};
    const qc = status?.qconn || {};
    $("target-uname").textContent = status?.uname || "QNX 8.0.0 x86_64";
    $("qconn-pill").textContent = qc.valid_qconn ? `qconn :${qc.port} · ${qc.rtt_ms}ms` : "qconn offline";
    $("qconn-pill").className = `pill ${qc.valid_qconn ? "pill-green" : "pill-red"}`;
    $("mem-pill").textContent = `${sys.free_mem_mb || 0}/${sys.total_mem_mb || 0} MB free`;
    $("sys-summary").textContent = `${sys.processes || 0} procs · ${sys.threads || 0} threads · ${sys.cpu_arch || "X86_64"} QNX ${sys.qnx_release || "8.0.0"}`;

    const hist = status?.threads?.state_histogram || {};
    const total = Object.values(hist).reduce((a, b) => a + b, 0) || 1;
    const palette = { RECEIVE: "#1F6C9F", SEM: "#7A7A75", SIGWAITINFO: "#9E9B93", INTR: "#C63632", READY: "#C78A00", RUNNING: "#2E7D32", CONDVAR: "#5C5B57" };
    const entries = Object.entries(hist).sort((a, b) => b[1] - a[1]);

    $("thread-state-bar").innerHTML = entries.map(([st, cnt]) => {
      const pct = ((cnt / total) * 100).toFixed(2);
      return `<div style="width:${pct}%;background:${palette[st] || "#B8B5AC"}" title="${esc(st)}: ${cnt}"></div>`;
    }).join("");

    $("thread-state-chips").innerHTML = entries.slice(0, 8)
      .map(([st, cnt]) => `<span class="state-chip">${esc(st)}: ${cnt}</span>`).join("");

    if (resmgr?.fixed && resmgr?.inherit) {
      $("resmgr-compare").innerHTML = `
        <div class="resmgr-card">
          <div class="mini-label">Fixed-Prio /dev/qpulse</div>
          <div class="rm-val" style="color:var(--red-ink)">${fmtUs(resmgr.fixed.p99_us)}</div>
          <div class="mini-sub">prio ${resmgr.fixed.server_base_prio}->${resmgr.fixed.server_observed_cur_prio_max} · miss ${resmgr.fixed.deadline_miss_rate_pct}%</div>
        </div>
        <div class="resmgr-card">
          <div class="mini-label">Inherited /dev/qpulse</div>
          <div class="rm-val" style="color:var(--green-ink)">${fmtUs(resmgr.inherit.p99_us)}</div>
          <div class="mini-sub">prio ${resmgr.inherit.server_base_prio}->${resmgr.inherit.server_observed_cur_prio_max} · miss ${resmgr.inherit.deadline_miss_rate_pct}%</div>
        </div>
      `;
    }

    const slog = status?.slog2 || {};
    const slogEl = $("slog-strip");
    if (slogEl) {
      if (slog.errors && slog.errors.length > 0) {
        slogEl.className = "slog-strip mono";
        slogEl.textContent = `slog2info [${slog.error_count} err]: ${slog.errors[0]}`;
      } else {
        slogEl.className = "slog-strip clean mono";
        slogEl.textContent = `slog2info: 0 errors (${slog.total_lines || 0} system log lines inspected)`;
      }
    }
  }

  function renderFeed(state) {
    const feedEl = $("activity-feed");
    const badgeEl = $("watch-badge");
    const wv = state.watch_view;
    if (badgeEl) {
      if (wv?.query?.proc_name) {
        badgeEl.textContent = `Watch: ${wv.query.proc_name} (${wv.thread_count || 0} threads)`;
      } else {
        badgeEl.textContent = "Scope: All Target Threads";
      }
    }
    const items = state.activity_log || [];
    if (feedEl) {
      feedEl.innerHTML = items.length
        ? items.map((it) => `
            <div class="feed-line">
              <span class="feed-ts">[${esc(it.ts)}]</span>
              <span class="feed-cmd">$ ${esc(it.cmd)}</span>
              <span class="${it.level === "err" ? "feed-res-err" : "feed-res-ok"}">-&gt; ${esc(it.result)}</span>
            </div>`).join("")
        : `<div class="feed-line"><span class="feed-ts">[ready]</span><span class="feed-cmd">$ qnxpulse serve</span><span class="feed-res-ok">-&gt; connected and awaiting action</span></div>`;
    }
  }

  function renderAll(state) {
    const modePill = $("mode-pill");
    const isLive = state.source_mode === "live_qnx";
    const isImported = state.source_mode === "imported_artifact";
    const modeLabel = isLive
      ? "LIVE QNX 8.0"
      : isImported
        ? "IMPORTED ARTIFACT"
        : "REPLAY · REAL QNX 8.0 CAPTURE";
    modePill.innerHTML = `<i class="live-dot" aria-hidden="true"></i>${modeLabel}`;
    modePill.className = `pill ${isLive ? "pill-green" : "pill-blue"}`;

    const ts = (state.updated_utc || "").replace("T", " ").slice(11, 19);
    $("updated-at").textContent = ts ? `${ts} UTC` : "--:--:-- UTC";

    const errBanner = $("error-banner");
    if (state.last_error) {
      errBanner.textContent = `Target notice: ${state.last_error}`;
      errBanner.classList.remove("hidden");
    } else {
      errBanner.classList.add("hidden");
    }

    const comp = state.comparison || {};
    const imp = comp.impact || {};
    const active = state.active_bench || comp.fixed_priority_bug;

    if (imp.p99_reduction_factor) {
      $("hero-impact").textContent = `P99 reduced ${imp.p99_reduction_factor}x via native inheritance`;
      $("kpi-factor").textContent = `${imp.p99_reduction_factor}x faster`;
      $("kpi-p99").textContent = `${Math.round(comp.fixed_priority_bug.latency_us.p99)} -> ${Math.round(comp.native_inheritance_fix.latency_us.p99)} us`;
      $("kpi-p99-sub").textContent = `Saved ${fmtUs(imp.p99_saved_us)} under prio 20 interference`;
      $("kpi-miss").textContent = `${imp.miss_rate_before_pct.toFixed(0)}% -> ${imp.miss_rate_after_pct.toFixed(0)}%`;
      $("kpi-miss-pill").textContent = active?.deadline_misses > 0 ? "BREACH" : "0 MISSES";
      $("kpi-miss-pill").className = `pill ${active?.deadline_misses > 0 ? "pill-red" : "pill-green"}`;
      $("kpi-prio").textContent = `12->${imp.server_prio_fixed} vs 12->${imp.server_prio_inherited}`;
      $("kpi-prio-sub").textContent = `Active mode: ${active?.mode || "compare"} (client prio 30)`;
    }

    const activeBtnMap = {
      compare: "btn-compare",
      bench_fixed: "btn-fixed",
      bench_inherit: "btn-inherit",
      resmgr: "btn-resmgr",
      trace: "btn-trace",
    };
    const activeBtnId = activeBtnMap[state.active_scenario] || "";
    ["btn-compare", "btn-fixed", "btn-inherit", "btn-resmgr", "btn-trace"].forEach((id) => {
      const el = $(id);
      if (!el) return;
      el.classList.toggle("btn-primary", id === activeBtnId);
      el.classList.toggle("btn-secondary", id !== activeBtnId);
      el.disabled = Boolean(state.busy);
    });
    const impBtn = $("btn-import");
    if (impBtn) {
      impBtn.disabled = Boolean(state.busy);
      impBtn.classList.toggle("btn-primary", state.active_scenario === "import");
      impBtn.classList.toggle("btn-ghost", state.active_scenario !== "import");
    }

    renderWaveform(comp, state.active_scenario);
    renderDiagnosisAndGate(state.regression_gate, state.diagnosis_bug);
    renderTrace(state.kernel_trace);
    renderTargetTelemetry(state.status, state.resmgr);
    renderFeed(state);
  }

  async function triggerAction(endpoint, body) {
    try {
      const resp = await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {}),
      });
      const data = await resp.json();
      if (data && data.error) {
        $("error-banner").textContent = `Action notice: ${data.error}`;
        $("error-banner").classList.remove("hidden");
      } else if (data) {
        renderAll(data);
      }
    } catch (err) {
      $("error-banner").textContent = `Request failed: ${err.message}`;
      $("error-banner").classList.remove("hidden");
    }
  }

  $("btn-compare").addEventListener("click", () => triggerAction("/api/action/compare"));
  $("btn-fixed").addEventListener("click", () => triggerAction("/api/action/bench", { mode: "fixed", interference: true }));
  $("btn-inherit").addEventListener("click", () => triggerAction("/api/action/bench", { mode: "inherit", interference: true }));
  $("btn-resmgr").addEventListener("click", () => triggerAction("/api/action/resmgr"));
  $("btn-trace").addEventListener("click", () => triggerAction("/api/action/trace"));
  $("btn-watch-iosock").addEventListener("click", () => triggerAction("/api/action/watch", { proc: "io-sock-diag" }));
  $("btn-watch-devb").addEventListener("click", () => triggerAction("/api/action/watch", { proc: "devb-eide" }));

  const fileInput = $("file-import");
  if ($("btn-import") && fileInput) {
    $("btn-import").addEventListener("click", () => fileInput.click());
    fileInput.addEventListener("change", async () => {
      const file = fileInput.files && fileInput.files[0];
      if (!file) return;
      if (file.size > 3.5 * 1024 * 1024) {
        $("error-banner").textContent = "Import limit exceeded: please select a file under 3.5 MB.";
        $("error-banner").classList.remove("hidden");
        fileInput.value = "";
        return;
      }
      try {
        const text = await file.text();
        await triggerAction("/api/action/import", { filename: file.name, content: text });
      } finally {
        fileInput.value = "";
      }
    });
  }

  $("btn-copy-mcp").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText($("mcp-snippet").textContent);
      $("btn-copy-mcp").textContent = "Copied";
      setTimeout(() => { $("btn-copy-mcp").textContent = "Copy config"; }, 1400);
    } catch {
      $("btn-copy-mcp").textContent = "Select to copy";
    }
  });

  // Initial fetch + live SSE stream
  fetch("/api/state").then((r) => r.json()).then(renderAll).catch(() => {});
  const es = new EventSource("/api/events");
  es.addEventListener("state", (ev) => {
    try { renderAll(JSON.parse(ev.data)); } catch {}
  });
})();
