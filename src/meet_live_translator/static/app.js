const state = {
  running: false,
  config: {},
  entries: new Map(),
  largeText: false,
  ws: null,
};

const $ = (id) => document.getElementById(id);

function showAlert(msg) {
  const el = $("alert-banner");
  if (!msg) {
    el.classList.add("hidden");
    el.textContent = "";
    return;
  }
  el.textContent = msg;
  el.classList.remove("hidden");
}

async function api(path, method = "GET", body = null) {
  const opts = { method, headers: {} };
  if (body !== null) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || `请求失败 (${res.status})`);
  }
  return data;
}

function populateSelect(el, items, valueKey, labelFn, selected) {
  el.innerHTML = "";
  for (const item of items) {
    const opt = document.createElement("option");
    opt.value = item[valueKey];
    opt.textContent = labelFn(item);
    if (item[valueKey] === selected) opt.selected = true;
    el.appendChild(opt);
  }
}

function renderVirtualAudio(va) {
  const badge = $("va-badge");
  if (va && va.ready) {
    badge.className = "badge badge-ok";
    badge.textContent = "虚拟声卡就绪 (Speaker + Mic)";
  } else {
    badge.className = "badge badge-warn";
    badge.textContent = "虚拟声卡未初始化";
  }
}

function renderRunButton(running) {
  state.running = running;
  const btn = $("btn-toggle-run");
  const dot = $("global-dot");
  if (running) {
    btn.className = "btn btn-danger";
    btn.textContent = "⏹ 停止实时同传";
    dot.classList.add("live");
  } else {
    btn.className = "btn btn-primary";
    btn.textContent = "▶ 开始实时同传";
    dot.classList.remove("live");
  }
}

function renderConfig(cfg) {
  state.config = cfg;
  const keyBadge = $("apikey-badge");
  if (cfg.has_api_key) {
    keyBadge.className = "pill pill-ok";
    keyBadge.textContent = "已配置";
  } else {
    keyBadge.className = "pill pill-warn";
    keyBadge.textContent = "未配置";
  }

  $("listen-enabled").checked = Boolean(cfg.listen_enabled);
  if (cfg.listen_target_lang) $("listen-lang").value = cfg.listen_target_lang;
  if (cfg.speak_target_lang) $("speak-lang").value = cfg.speak_target_lang;
  if (cfg.headphone_sink) $("headphone-sink").value = cfg.headphone_sink;
  if (cfg.mic_source) $("mic-source").value = cfg.mic_source;

  const origPct = Math.round((cfg.listen_original_gain ?? 0.25) * 100);
  $("orig-gain").value = origPct;
  $("orig-gain-val").textContent = `${origPct}%`;

  const transPct = Math.round((cfg.listen_translated_gain ?? 1.0) * 100);
  $("trans-gain").value = transPct;
  $("trans-gain-val").textContent = `${transPct}%`;
  $("trans-muted").checked = Boolean(cfg.listen_translated_muted);

  const speakPct = Math.round((cfg.speak_gain ?? 1.0) * 100);
  $("speak-gain").value = speakPct;
  $("speak-gain-val").textContent = `${speakPct}%`;

  document.querySelectorAll("#speak-mode-group .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.mode === cfg.speak_mode);
  });

  if (document.activeElement !== $("context-note")) {
    $("context-note").value = cfg.context_note || "";
  }
  if (document.activeElement !== $("glossary")) {
    $("glossary").value = cfg.glossary || "";
  }
}

function renderChannelStatus(channel, message) {
  const el = $(`${channel}-status`);
  if (el) el.textContent = message || "";
}

function renderLevels(levels) {
  const rxPct = Math.min(100, Math.round((levels.listen || 0) * 100));
  const txPct = Math.min(100, Math.round((levels.speak || 0) * 100));
  $("listen-meter").style.width = `${rxPct}%`;
  $("speak-meter").style.width = `${txPct}%`;
}

function upsertTranscript(entry) {
  const list = $("transcript-list");
  const empty = list.querySelector(".empty-state");
  if (empty) empty.remove();

  state.entries.set(entry.id, entry);
  let card = document.getElementById(`entry-${entry.id}`);
  if (!card) {
    card = document.createElement("article");
    card.id = `entry-${entry.id}`;
    card.className = `entry-card ${entry.channel}`;
    card.innerHTML = `
      <div class="entry-meta">
        <span class="entry-role"></span>
        <span class="entry-time"></span>
      </div>
      <div class="entry-source"></div>
      <div class="entry-translated"></div>
    `;
    list.appendChild(card);
  }

  const roleText =
    entry.channel === "listen"
      ? `🎧 参会者 → ${entry.target_lang}`
      : `🎙️ 我 → ${entry.target_lang}`;
  card.querySelector(".entry-role").textContent = roleText;
  card.querySelector(".entry-time").textContent = entry.timestamp;
  card.querySelector(".entry-source").textContent = entry.source_text || "";
  card.querySelector(".entry-translated").textContent =
    entry.translated_text || (entry.finalized ? "" : "正在同传...");

  $("entry-count").textContent = `${state.entries.size} 条`;
  list.scrollTop = list.scrollHeight;
}

function applyFullState(snap) {
  renderRunButton(snap.running);
  renderVirtualAudio(snap.virtual_audio);
  renderConfig(snap.config || {});
  if (snap.channel_status) {
    renderChannelStatus("listen", snap.channel_status.listen?.message);
    renderChannelStatus("speak", snap.channel_status.speak?.message);
  }
  if (snap.levels) renderLevels(snap.levels);
  if (Array.isArray(snap.transcripts) && snap.transcripts.length > 0) {
    for (const entry of snap.transcripts) upsertTranscript(entry);
  }
}

async function patchConfig(patch) {
  try {
    showAlert("");
    const snap = await api("/api/config", "POST", patch);
    applyFullState(snap);
  } catch (err) {
    showAlert(err.message);
  }
}

function connectWS() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws`);
  state.ws = ws;

  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === "state") {
      applyFullState(msg.data);
    } else if (msg.type === "status") {
      renderChannelStatus(msg.channel, msg.message);
    } else if (msg.type === "levels") {
      renderLevels(msg.levels);
    } else if (msg.type === "transcript") {
      upsertTranscript(msg.entry);
    } else if (msg.type === "transcripts_cleared") {
      state.entries.clear();
      $("entry-count").textContent = "0 条";
      $("transcript-list").innerHTML = `
        <div class="empty-state">
          <p>字幕记录已清空。</p>
        </div>
      `;
    }
  };

  ws.onclose = () => {
    setTimeout(connectWS, 2000);
  };
}

async function init() {
  try {
    const [meta, snap] = await Promise.all([api("/api/meta"), api("/api/state")]);
    populateSelect(
      $("listen-lang"),
      meta.languages,
      "code",
      (l) => `${l.native_name} (${l.code})`,
      snap.config.listen_target_lang
    );
    populateSelect(
      $("speak-lang"),
      meta.languages,
      "code",
      (l) => `${l.native_name} (${l.code})`,
      snap.config.speak_target_lang
    );
    populateSelect(
      $("headphone-sink"),
      meta.sinks,
      "name",
      (d) => `${d.description}${d.is_default ? " [默认]" : ""}`,
      snap.config.headphone_sink
    );
    populateSelect(
      $("mic-source"),
      meta.mics,
      "name",
      (d) => `${d.description}${d.is_default ? " [默认]" : ""}`,
      snap.config.mic_source
    );
    applyFullState(snap);
  } catch (err) {
    showAlert(`初始化失败: ${err.message}`);
  }

  connectWS();

  // Event bindings
  $("btn-toggle-run").addEventListener("click", async () => {
    showAlert("");
    try {
      const snap = await api(state.running ? "/api/stop" : "/api/start", "POST");
      applyFullState(snap);
    } catch (err) {
      showAlert(err.message);
    }
  });

  $("btn-setup-va").addEventListener("click", async () => {
    try {
      showAlert("");
      const va = await api("/api/virtual-audio/setup", "POST");
      renderVirtualAudio(va);
    } catch (err) {
      showAlert(err.message);
    }
  });

  $("btn-teardown-va").addEventListener("click", async () => {
    try {
      showAlert("");
      const res = await api("/api/virtual-audio/teardown", "POST");
      renderVirtualAudio(res.status);
      renderRunButton(false);
    } catch (err) {
      showAlert(err.message);
    }
  });

  $("btn-save-key").addEventListener("click", async () => {
    const key = $("api-key-input").value.trim();
    if (!key) return;
    await patchConfig({ api_key: key });
    $("api-key-input").value = "";
  });

  $("listen-enabled").addEventListener("change", (e) => {
    patchConfig({ listen_enabled: e.target.checked });
  });
  $("listen-lang").addEventListener("change", (e) => {
    patchConfig({ listen_target_lang: e.target.value });
  });
  $("headphone-sink").addEventListener("change", (e) => {
    patchConfig({ headphone_sink: e.target.value });
  });

  $("preset-dub").addEventListener("click", () => {
    patchConfig({
      listen_original_gain: 0.2,
      listen_translated_gain: 1.0,
      listen_translated_muted: false,
    });
  });

  $("preset-sub").addEventListener("click", () => {
    patchConfig({
      listen_original_gain: 1.0,
      listen_translated_muted: true,
    });
  });

  $("orig-gain").addEventListener("input", (e) => {
    $("orig-gain-val").textContent = `${e.target.value}%`;
  });
  $("orig-gain").addEventListener("change", (e) => {
    patchConfig({ listen_original_gain: Number(e.target.value) / 100 });
  });

  $("trans-gain").addEventListener("input", (e) => {
    $("trans-gain-val").textContent = `${e.target.value}%`;
  });
  $("trans-gain").addEventListener("change", (e) => {
    patchConfig({ listen_translated_gain: Number(e.target.value) / 100 });
  });

  $("trans-muted").addEventListener("change", (e) => {
    patchConfig({ listen_translated_muted: e.target.checked });
  });

  document.querySelectorAll("#speak-mode-group .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      patchConfig({ speak_mode: btn.dataset.mode });
    });
  });

  $("speak-lang").addEventListener("change", (e) => {
    patchConfig({ speak_target_lang: e.target.value });
  });
  $("mic-source").addEventListener("change", (e) => {
    patchConfig({ mic_source: e.target.value });
  });

  $("speak-gain").addEventListener("input", (e) => {
    $("speak-gain-val").textContent = `${e.target.value}%`;
  });
  $("speak-gain").addEventListener("change", (e) => {
    patchConfig({ speak_gain: Number(e.target.value) / 100 });
  });

  $("btn-apply-glossary").addEventListener("click", () => {
    patchConfig({
      context_note: $("context-note").value,
      glossary: $("glossary").value,
    });
  });

  $("btn-font-size").addEventListener("click", () => {
    state.largeText = !state.largeText;
    $("transcript-list").classList.toggle("large-text", state.largeText);
    $("btn-font-size").textContent = state.largeText ? "字号：大号" : "字号：标准";
  });

  $("btn-clear").addEventListener("click", async () => {
    await api("/api/transcripts/clear", "POST");
  });

  $("btn-summary").addEventListener("click", async () => {
    const btn = $("btn-summary");
    btn.disabled = true;
    btn.textContent = "生成中...";
    try {
      showAlert("");
      const res = await api("/api/summary", "POST");
      $("summary-content").textContent = res.summary;
      $("summary-modal").classList.remove("hidden");
    } catch (err) {
      showAlert(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "✨ AI 会议纪要";
    }
  });

  $("btn-close-modal").addEventListener("click", () => {
    $("summary-modal").classList.add("hidden");
  });

  $("btn-copy-summary").addEventListener("click", async () => {
    await navigator.clipboard.writeText($("summary-content").textContent);
    $("btn-copy-summary").textContent = "已复制 ✓";
    setTimeout(() => ($("btn-copy-summary").textContent = "复制纪要"), 1500);
  });
}

init();
