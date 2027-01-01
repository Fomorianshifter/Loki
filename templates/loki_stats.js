/* Shared renderer for Loki's /stats page and the dashboard Stats/Tools panes.
   Every section tolerates a partial payload: missing pieces render neutral
   placeholders instead of throwing. */
(function (global) {
  'use strict';

  var STATES = ['RUN', 'FALLBACK', 'OPTIONAL', 'HW'];
  var STATE_CLASS = { RUN: 'state-run', FALLBACK: 'state-fallback', OPTIONAL: 'state-optional', HW: 'state-hw' };
  var RUN_RAW = { running: 1, ok: 1, idle: 1, waiting: 1, restarting: 1, pending: 1 };
  var HW_NAMES = { marauder: 1 };
  var OPTIONAL_NAMES = { wpa_sec: 1, onlinehashcrack: 1 };

  function asObject(value) { return value && typeof value === 'object' && !Array.isArray(value) ? value : {}; }
  function asArray(value) { return Array.isArray(value) ? value : []; }
  function num(value) {
    var n = typeof value === 'number' ? value : parseFloat(value);
    return typeof n === 'number' && isFinite(n) ? n : null;
  }
  function text(value, fallback) {
    if (value === null || value === undefined) return fallback;
    var s = String(value).trim();
    return s ? s : fallback;
  }
  function display(value, fallback) {
    if (value === null || value === undefined) return fallback;
    var s = String(value).trim();
    return s ? s : fallback;
  }
  function clampPct(value) { var n = num(value); return n === null ? 0 : Math.max(0, Math.min(100, n)); }
  function round1(value) { var n = num(value); return n === null ? 0 : Math.round(n * 10) / 10; }
  function fmtUptime(seconds) {
    var total = num(seconds);
    if (total === null) return '—';
    total = Math.max(0, Math.floor(total));
    var days = Math.floor(total / 86400), rem = total % 86400;
    var hours = Math.floor(rem / 3600); rem = rem % 3600;
    var minutes = Math.floor(rem / 60), secs = rem % 60;
    if (days) return days + 'd ' + hours + 'h';
    if (hours) return hours + 'h ' + minutes + 'm';
    if (minutes) return minutes + 'm ' + secs + 's';
    return secs + 's';
  }

  function cleanText(value, fallback) {
    var s = text(value, fallback);
    return s.replace(/\bmissing\b/gi, 'stand-in').replace(/\bunconfigured\b/gi, 'local');
  }

  function safeState(value) {
    var s = String(value || '').toUpperCase();
    return STATES.indexOf(s) >= 0 ? s : 'FALLBACK';
  }

  function normalizeToolRow(raw) {
    var row = asObject(raw);
    var state = safeState(row.state);
    var name = text(row.name, 'unknown');
    var reason = cleanText(row.reason, state === 'RUN' ? 'running' : 'built-in stand-in active');
    var fix = cleanText(row.fix, '');
    return {
      name: name,
      kind: text(row.kind, 'tool'),
      state: state,
      stateClass: STATE_CLASS[state],
      summary: text(row.summary, ''),
      reason: reason,
      fix: fix,
      mode: text(row.mode, '')
    };
  }

  function deriveEngineRow(name, engine) {
    var eng = asObject(engine);
    var raw = text(eng.status, '').toLowerCase();
    var detail = cleanText(eng.detail, '') || cleanText(eng.reason, '');
    if (!detail) {
      if (typeof eng.last_result === 'string') detail = cleanText(eng.last_result, '');
      else if (eng.last_result && typeof eng.last_result === 'object') detail = cleanText(eng.last_result.detail || eng.last_result.message, '');
    }
    if (!detail) detail = cleanText(eng.last_error, '');
    var summary = text(eng.summary, '');
    var install = text(eng.install, '');
    var fix;
    if (install) fix = /^apt /.test(install) ? 'sudo ' + install : (/^http/.test(install) ? 'git clone --depth 1 ' + install : install);
    else fix = 'sudo apt install ' + name;
    if (HW_NAMES[name] && !RUN_RAW[raw]) {
      return { name: name, kind: 'engine', state: 'HW', summary: summary, reason: detail || 'ESP32 Marauder board not attached (Flipper Zero WiFi devboard on /dev/ttyUSB0)', fix: fix || 'git clone --depth 1 https://github.com/justcallmekoko/ESP32Marauder', status: 'hardware' };
    }
    if (RUN_RAW[raw]) {
      return { name: name, kind: 'engine', state: 'RUN', summary: summary, reason: detail || (raw === 'running' ? 'running' : raw || 'active'), fix: fix, status: raw };
    }
    if (OPTIONAL_NAMES[name] && raw === 'unconfigured') {
      return { name: name, kind: 'engine', state: 'OPTIONAL', summary: summary, reason: detail || 'works locally — add a key/email to turn on cloud upload', fix: 'sudo systemctl restart loki  # after setting the key under [plugins.capture_engines.engines.' + name + ']', status: 'local' };
    }
    return { name: name, kind: 'engine', state: 'FALLBACK', summary: summary, reason: detail || 'built-in stand-in active', fix: fix, status: 'fallback' };
  }

  function engineRows(data) {
    var tools = asObject(data.tools);
    var rows = asArray(tools.engines);
    if (rows.length) return rows.map(normalizeToolRow);
    var engines = asObject(asObject(data.capture_engines).engines);
    return Object.keys(engines).sort().map(function (name) { return normalizeToolRow(deriveEngineRow(name, engines[name])); });
  }

  function derivePluginRow(item, loadedMap) {
    var p = asObject(item);
    var name = text(p.name, 'unknown');
    var loaded = loadedMap[name];
    var state = 'FALLBACK';
    var reason;
    var fix = 'sudo systemctl restart loki';
    if (loaded === 'active' || loaded === 'ok' || loaded === 'running' || loaded === 'idle') {
      state = 'RUN';
      reason = 'loaded · ' + loaded;
    } else if (loaded) {
      reason = 'loaded but reporting ' + loaded + ' — built-in fallback active';
    } else if (p.enabled === false) {
      reason = 'turned off in config — built-in plugin set covers this slot';
      fix = "curl -s -X POST /api/plugins/toggle -H 'Content-Type: application/json' -d '{\"plugin\": \"" + name + "\", \"enabled\": true}'";
    } else if (p.has_file === false) {
      reason = 'enabled in config but no plugin file on disk — built-in plugin set covers this slot';
      fix = 'cd /opt/loki && git pull --ff-only && sudo systemctl restart loki';
    } else {
      reason = 'enabled in config but not loaded by the running app — restart to load it';
    }
    return { name: name, kind: 'plugin', state: state, summary: 'plugin', reason: reason, fix: fix, status: loaded || 'off' };
  }

  function pluginRows(data) {
    var tools = asObject(data.tools);
    var rows = asArray(tools.plugins);
    if (rows.length) return rows.map(normalizeToolRow);
    var health = asArray(data.plugin_health);
    if (health.length) return health.map(normalizeToolRow);
    var loadedMap = {};
    asArray(data.plugins).forEach(function (item) {
      if (item && typeof item === 'object' && item.name) loadedMap[String(item.name)] = text(item.status, 'active');
    });
    var catalog = asArray(data.plugin_catalog);
    if (catalog.length) return catalog.map(function (item) { return normalizeToolRow(derivePluginRow(item, loadedMap)); });
    return Object.keys(loadedMap).map(function (name) {
      return normalizeToolRow({ name: name, kind: 'plugin', state: 'RUN', summary: 'plugin', reason: 'loaded · ' + loadedMap[name], fix: 'sudo systemctl restart loki', status: loadedMap[name] });
    });
  }

  function describe(raw) {
    var data = asObject(raw);

    var systemRaw = asObject(data.system);
    var cpuTemp = num(systemRaw.cpu_temp);
    var cpuLoad = num(systemRaw.cpu_load);
    var ramPct = num(systemRaw.ram_pct);
    var uptimeSeconds = num(systemRaw.uptime_seconds);
    if (uptimeSeconds === null) uptimeSeconds = num(data.uptime_seconds);
    var uptimeText = text(systemRaw.uptime, text(data.uptime, uptimeSeconds === null ? '—' : fmtUptime(uptimeSeconds)));
    var system = {
      cpu_temp: cpuTemp,
      cpu_temp_text: cpuTemp === null ? '—' : round1(cpuTemp) + ' °C',
      cpu_temp_pct: clampPct(cpuTemp),
      cpu_load: cpuLoad,
      cpu_load_text: cpuLoad === null ? '—' : round1(cpuLoad) + ' %',
      cpu_load_pct: clampPct(cpuLoad),
      ram_text: text(systemRaw.ram, '—'),
      ram_pct: clampPct(ramPct),
      uptime_text: uptimeText,
      uptime_seconds: uptimeSeconds
    };

    var compRaw = asObject(data.companion);
    var level = num(compRaw.level); if (level === null) level = num(data.level); if (level === null) level = 0;
    var xp = num(compRaw.xp); if (xp === null) xp = num(data.xp); if (xp === null) xp = 0;
    var xpNext = num(compRaw.xp_next); if (xpNext === null) xpNext = num(data.xp_next); if (xpNext === null || xpNext <= 0) xpNext = 100;
    var companion = {
      stage: text(compRaw.stage, text(data.stage, 'unknown')),
      level: String(level),
      mood: text(compRaw.mood, text(data.mood, 'unknown')),
      hunger: display(compRaw.hunger !== undefined ? compRaw.hunger : data.hunger, '0'),
      water: display(compRaw.water !== undefined ? compRaw.water : data.water, '0'),
      interactions: display(compRaw.interactions !== undefined ? compRaw.interactions : data.interactions, '0'),
      xp_text: xp + ' / ' + xpNext,
      xp_pct: clampPct((xp / xpNext) * 100)
    };

    var brain = asObject(data.a2c_brain);
    var probsObj = asObject(brain.action_probs);
    var probs = Object.keys(probsObj).map(function (key) {
      var value = num(probsObj[key]);
      return { name: key, value: value === null ? 0 : value };
    }).sort(function (a, b) { return b.value - a.value; }).map(function (p) {
      return { name: p.name, pct: Math.round(p.value * 100), width: clampPct(p.value * 100) };
    });
    var confidence = num(brain.confidence);
    var a2c = {
      action: text(brain.current_action, 'idle'),
      confidence_pct: confidence === null ? null : Math.round(confidence * 100),
      probs: probs,
      steps: display(brain.steps, '0'),
      source: text(brain.source, 'none'),
      learning: brain.learning === true,
      hint: text(brain.hint, ''),
      reward: num(brain.last_reward),
      value: num(brain.last_value)
    };

    var krawlRaw = asObject(data.krawl);
    var krawlPresent = Object.keys(krawlRaw).length > 0;
    var krawl = {
      present: krawlPresent,
      online: krawlRaw.online === true,
      online_text: krawlRaw.online === true ? 'online' : (krawlPresent ? 'offline' : 'not reported'),
      hits: display(krawlRaw.honeypot_triggers, '0'),
      creds: display(krawlRaw.credentials_captured, '0'),
      total_attacks: display(krawlRaw.total_attacks, '0'),
      attackers: display(krawlRaw.attackers, '0'),
      last_trigger: text(krawlRaw.last_trigger, '—')
    };

    var themesRaw = asObject(data.themes);
    var sceneRaw = asObject(data.scene);
    var available = asArray(themesRaw.available).map(function (name) { return String(name); });
    var themeActive = text(themesRaw.active, '');
    var themeLabel = text(themesRaw.label, themeActive || '—');
    var sceneOptions = asArray(sceneRaw.options);
    if (!sceneOptions.length) sceneOptions = asArray(themesRaw.scenes);
    sceneOptions = sceneOptions.map(function (name) { return String(name); });
    var sceneActive = text(sceneRaw.active, text(themesRaw.scene, ''));
    var theme = {
      active: themeActive,
      label: themeLabel,
      available: available.map(function (name) {
        return { name: name, label: name.replace(/_/g, ' '), active: name === themeActive };
      }),
      scene: sceneActive || '—',
      scene_label: sceneActive ? sceneActive.replace(/_/g, ' ') : '—',
      scenes: sceneOptions,
      renderer: text(sceneRaw.renderer, '')
    };

    var uiRaw = asObject(data.ui);
    var chipSource = uiRaw.chips !== undefined ? uiRaw.chips : data.chips;
    var chips = [];
    if (chipSource && typeof chipSource === 'object' && !Array.isArray(chipSource)) {
      Object.keys(chipSource).forEach(function (key) { chips.push({ name: key, text: cleanText(chipSource[key], '') }); });
    } else if (Array.isArray(chipSource)) {
      chipSource.forEach(function (item) {
        var chip = asObject(item);
        chips.push({ name: text(chip.name, 'chip'), text: cleanText(chip.text, '') });
      });
    }
    chips = chips.filter(function (chip) { return chip.text !== ''; });

    var uiScene = uiRaw.scene;
    if (uiScene && typeof uiScene === 'object') uiScene = uiScene.active || uiScene.name || '';
    var ui = {
      rendered: display(uiRaw.rendered, '0'),
      renderers: asArray(uiRaw.renderers).map(function (name) { return String(name); }),
      active_renderer: text(uiRaw.active_renderer, '—'),
      status: cleanText(uiRaw.status, ''),
      rotate_seconds: num(uiRaw.rotate_seconds) || 0,
      page: text(uiRaw.page, '—'),
      pages: asArray(uiRaw.pages).map(function (name) { return String(name); }),
      scene: text(uiRaw.active_scene, text(uiScene, '')),
      start_page: text(uiRaw.start_page, '')
    };

    var logs = asArray(data.logs).map(function (line) { return cleanText(String(line), ''); });

    var engines = engineRows(data);
    var plugins = pluginRows(data);
    var allRows = engines.concat(plugins);
    var counts = { RUN: 0, FALLBACK: 0, OPTIONAL: 0, HW: 0 };
    allRows.forEach(function (row) { if (counts[row.state] !== undefined) counts[row.state] += 1; });
    var summaryRaw = asObject(asObject(data.tools).summary);
    var summaryNum = function (key, fallback) { var value = num(summaryRaw[key]); return value === null ? fallback : value; };
    var toolsSummary = {
      total: summaryNum('total', allRows.length),
      run: summaryNum('run', counts.RUN),
      fallback: summaryNum('fallback', counts.FALLBACK),
      optional: summaryNum('optional', counts.OPTIONAL),
      hw: summaryNum('hw', counts.HW)
    };

    return {
      generated_at: text(data.generated_at, ''),
      uptime_text: uptimeText,
      system: system,
      companion: companion,
      a2c: a2c,
      krawl: krawl,
      theme: theme,
      chips: chips,
      ui: ui,
      engines: engines,
      plugins: plugins,
      tools_summary: toolsSummary,
      logs: logs
    };
  }

  function make(doc, tag, className, textValue) {
    var node = doc.createElement(tag);
    if (className) node.className = className;
    if (textValue !== undefined && textValue !== null) node.textContent = String(textValue);
    return node;
  }
  function clearNode(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }
  function slots(root, name) {
    if (!root || typeof root.querySelectorAll !== 'function') return [];
    return Array.prototype.slice.call(root.querySelectorAll('[data-stat="' + name + '"]'));
  }
  function fillSlot(root, name, builder) {
    var doc = root.ownerDocument || root;
    slots(root, name).forEach(function (node) {
      try {
        clearNode(node);
        builder(node, doc);
      } catch (err) {
        node.appendChild(make(doc, 'div', 'muted', 'Section unavailable'));
      }
    });
  }
  function kv(doc, label, value) {
    var row = make(doc, 'div', 'kv');
    row.appendChild(make(doc, 'span', 'kv-label', label));
    row.appendChild(make(doc, 'strong', 'kv-value', value));
    return row;
  }
  function bar(doc, pct) {
    var track = make(doc, 'div', 'bar');
    var fill = make(doc, 'div', 'bar-fill');
    if (!fill.style) fill.style = {};
    fill.style.width = clampPct(pct) + '%';
    track.appendChild(fill);
    return track;
  }
  function toolRow(doc, row) {
    var item = make(doc, 'div', 'tool-row');
    item.setAttribute('data-state', row.state);
    item.setAttribute('data-tool', row.name);
    item.appendChild(make(doc, 'span', 'state-badge ' + row.stateClass, row.state));
    var main = make(doc, 'div', 'tool-main');
    var head = make(doc, 'div', 'tool-head');
    head.appendChild(make(doc, 'span', 'tool-name', row.name));
    if (row.summary && row.summary !== row.name) head.appendChild(make(doc, 'span', 'tool-summary', row.summary));
    main.appendChild(head);
    main.appendChild(make(doc, 'div', 'tool-reason', row.reason));
    if (row.fix) {
      var fixRow = make(doc, 'div', 'tool-fix');
      fixRow.appendChild(make(doc, 'code', 'fix-cmd', row.fix));
      var button = make(doc, 'button', 'copy-btn', 'Copy');
      button.type = 'button';
      button.setAttribute('data-copy', row.fix);
      fixRow.appendChild(button);
      main.appendChild(fixRow);
    }
    item.appendChild(main);
    return item;
  }

  function renderAi(node, doc, view) {
    var a2c = view.a2c;
    node.appendChild(kv(doc, 'Action', a2c.action));
    node.appendChild(kv(doc, 'Confidence', a2c.confidence_pct === null ? '—' : a2c.confidence_pct + '%'));
    node.appendChild(kv(doc, 'Steps', a2c.steps));
    node.appendChild(kv(doc, 'Source', a2c.source));
    node.appendChild(kv(doc, 'Mode', a2c.learning ? 'learning' : 'inference'));
    node.appendChild(kv(doc, 'Reward', a2c.reward === null ? '—' : String(a2c.reward)));
    node.appendChild(kv(doc, 'Value', a2c.value === null ? '—' : String(a2c.value)));
    if (a2c.hint) node.appendChild(make(doc, 'div', 'muted', a2c.hint));
    if (!a2c.probs.length) {
      node.appendChild(make(doc, 'div', 'muted', 'No action probabilities yet'));
      return;
    }
    var list = make(doc, 'div', 'prob-list');
    a2c.probs.forEach(function (prob) {
      var row = make(doc, 'div', 'prob');
      row.appendChild(kv(doc, prob.name, prob.pct + '%'));
      row.appendChild(bar(doc, prob.width));
      list.appendChild(row);
    });
    node.appendChild(list);
  }

  function renderKrawl(node, doc, view) {
    var krawl = view.krawl;
    node.appendChild(kv(doc, 'Status', krawl.online_text));
    node.appendChild(kv(doc, 'Honeypot hits', krawl.hits));
    node.appendChild(kv(doc, 'Creds captured', krawl.creds));
    node.appendChild(kv(doc, 'Total attacks', krawl.total_attacks));
    node.appendChild(kv(doc, 'Attackers', krawl.attackers));
    node.appendChild(kv(doc, 'Last trigger', krawl.last_trigger));
    if (!krawl.present) node.appendChild(make(doc, 'div', 'muted', 'Krawl honeypot state not reported yet'));
  }

  function renderTheme(node, doc, view) {
    var theme = view.theme;
    node.appendChild(kv(doc, 'Active theme', theme.active ? (theme.label === theme.active ? theme.label : theme.label + ' (' + theme.active + ')') : '—'));
    node.appendChild(kv(doc, 'Scene', theme.scene_label));
    if (theme.renderer) node.appendChild(kv(doc, 'Renderer', theme.renderer));
    var wrap = make(doc, 'div', 'chip-row');
    if (!theme.available.length) wrap.appendChild(make(doc, 'span', 'muted', 'Theme list not reported yet'));
    theme.available.forEach(function (item) {
      wrap.appendChild(make(doc, 'span', 'theme-chip' + (item.active ? ' active' : ''), item.label));
    });
    node.appendChild(wrap);
  }

  function renderChips(node, doc, view) {
    if (!view.chips.length) {
      node.appendChild(make(doc, 'div', 'muted', 'No dock chips reported'));
      return;
    }
    view.chips.forEach(function (chip) {
      var row = make(doc, 'div', 'chip-line');
      row.appendChild(make(doc, 'span', 'chip-name', chip.name));
      row.appendChild(make(doc, 'span', 'chip-text', chip.text));
      node.appendChild(row);
    });
  }

  function renderUi(node, doc, view) {
    var ui = view.ui;
    node.appendChild(kv(doc, 'Active panel', ui.active_renderer));
    if (ui.page !== '—' || ui.pages.length) {
      node.appendChild(kv(doc, 'Screen page', ui.page + (ui.pages.length ? ' of ' + ui.pages.join(' · ') : '')));
    }
    if (ui.scene) node.appendChild(kv(doc, 'Scene', ui.scene));
    if (ui.start_page) node.appendChild(kv(doc, 'Start page', ui.start_page));
    node.appendChild(kv(doc, 'Renderers', ui.renderers.length ? ui.renderers.join(', ') : '—'));
    node.appendChild(kv(doc, 'Frames rendered', ui.rendered));
    node.appendChild(kv(doc, 'Rotation', ui.rotate_seconds > 0 ? ui.rotate_seconds + ' s' : 'off'));
    if (ui.status) node.appendChild(kv(doc, 'Status line', ui.status));
  }

  function appendGroup(node, doc, title, rows, emptyText) {
    node.appendChild(make(doc, 'h4', 'tools-group', title));
    if (!rows.length) {
      node.appendChild(make(doc, 'div', 'muted', emptyText));
      return;
    }
    rows.forEach(function (row) { node.appendChild(toolRow(doc, row)); });
  }

  function renderTools(node, doc, view) {
    var summary = make(doc, 'div', 'tools-summary');
    summary.appendChild(make(doc, 'span', 'state-badge state-run', 'RUN ' + view.tools_summary.run));
    summary.appendChild(make(doc, 'span', 'state-badge state-fallback', 'FALLBACK ' + view.tools_summary.fallback));
    summary.appendChild(make(doc, 'span', 'state-badge state-optional', 'OPTIONAL ' + view.tools_summary.optional));
    summary.appendChild(make(doc, 'span', 'state-badge state-hw', 'HW ' + view.tools_summary.hw));
    node.appendChild(summary);
    appendGroup(node, doc, 'Capture engines', view.engines, 'No capture engines reported yet');
    appendGroup(node, doc, 'Plugins', view.plugins, 'No plugins reported yet');
  }

  function renderLogs(node, doc, view) {
    var lines = view.logs.slice(-200);
    if (!lines.length) {
      node.appendChild(make(doc, 'div', 'muted', 'No logs yet'));
      return;
    }
    lines.forEach(function (line) { node.appendChild(make(doc, 'div', 'log-line', line)); });
  }

  function fillFields(root, view) {
    if (!root || typeof root.querySelectorAll !== 'function') return;
    function setAll(selector, value) {
      Array.prototype.slice.call(root.querySelectorAll(selector)).forEach(function (node) { node.textContent = value; });
    }
    function barAll(selector, value) {
      Array.prototype.slice.call(root.querySelectorAll(selector)).forEach(function (node) {
        if (!node.style) node.style = {};
        node.style.width = value;
      });
    }
    setAll('[data-field="cpu_temp"]', view.system.cpu_temp_text);
    setAll('[data-field="cpu_load"]', view.system.cpu_load_text);
    setAll('[data-field="ram"]', view.system.ram_text);
    setAll('[data-field="uptime"]', view.system.uptime_text);
    setAll('[data-field="stage"]', view.companion.stage);
    setAll('[data-field="level"]', view.companion.level);
    setAll('[data-field="mood"]', view.companion.mood);
    setAll('[data-field="hunger"]', view.companion.hunger);
    setAll('[data-field="water"]', view.companion.water);
    setAll('[data-field="xp_text"]', view.companion.xp_text);
    barAll('[data-bar="cpu_temp"]', view.system.cpu_temp_pct + '%');
    barAll('[data-bar="cpu_load"]', view.system.cpu_load_pct + '%');
    barAll('[data-bar="ram_pct"]', view.system.ram_pct + '%');
    barAll('[data-bar="xp"]', view.companion.xp_pct + '%');
  }

  function renderStats(root, raw) {
    var view = describe(raw);
    if (!root) return view;
    try { fillFields(root, view); } catch (err) { /* keep page usable */ }
    fillSlot(root, 'a2c', function (node, doc) { renderAi(node, doc, view); });
    fillSlot(root, 'krawl', function (node, doc) { renderKrawl(node, doc, view); });
    fillSlot(root, 'theme', function (node, doc) { renderTheme(node, doc, view); });
    fillSlot(root, 'chips', function (node, doc) { renderChips(node, doc, view); });
    fillSlot(root, 'ui', function (node, doc) { renderUi(node, doc, view); });
    fillSlot(root, 'engines', function (node, doc) {
      if (!view.engines.length) {
        node.appendChild(make(doc, 'div', 'muted', 'No capture engines reported yet'));
        return;
      }
      view.engines.forEach(function (row) { node.appendChild(toolRow(doc, row)); });
    });
    fillSlot(root, 'plugins', function (node, doc) {
      if (!view.plugins.length) {
        node.appendChild(make(doc, 'div', 'muted', 'No plugins reported yet'));
        return;
      }
      view.plugins.forEach(function (row) { node.appendChild(toolRow(doc, row)); });
    });
    fillSlot(root, 'tools', function (node, doc) { renderTools(node, doc, view); });
    fillSlot(root, 'logs', function (node, doc) { renderLogs(node, doc, view); });
    return view;
  }

  function copyText(win, doc, value) {
    var nav = win && win.navigator;
    if (nav && nav.clipboard && typeof nav.clipboard.writeText === 'function') {
      return nav.clipboard.writeText(value);
    }
    return new Promise(function (resolve, reject) {
      try {
        var area = doc.createElement('textarea');
        area.value = value;
        area.setAttribute('readonly', '');
        if (!area.style) area.style = {};
        area.style.position = 'fixed';
        area.style.opacity = '0';
        if (doc.body && doc.body.appendChild) doc.body.appendChild(area);
        if (typeof area.select === 'function') area.select();
        if (typeof doc.execCommand === 'function') doc.execCommand('copy');
        if (doc.body && doc.body.removeChild) doc.body.removeChild(area);
        resolve();
      } catch (err) {
        reject(err);
      }
    });
  }

  function bindCopy(doc) {
    if (!doc || typeof doc.addEventListener !== 'function' || doc.__lokiCopyBound) return;
    doc.__lokiCopyBound = true;
    doc.addEventListener('click', function (event) {
      var target = event && event.target;
      var button = target && typeof target.closest === 'function' ? target.closest('[data-copy]') : null;
      if (!button) return;
      var value = button.getAttribute('data-copy') || '';
      if (!value) return;
      var win = doc.defaultView || global;
      copyText(win, doc, value).then(function () {
        var label = button.textContent;
        button.textContent = 'Copied';
        setTimeout(function () { button.textContent = label || 'Copy'; }, 1200);
      }, function () {
        button.textContent = 'Select & copy';
      });
    });
  }

  var SCENE_LABELS = { theme: 'Theme only', dragon: 'Dragon only', both: 'Theme + dragon', rotate: 'Rotate (auto)' };
  function sceneLabel(name) {
    var key = String(name || '').trim();
    if (!key) return '';
    return SCENE_LABELS[key] || key.replace(/_/g, ' ');
  }

  function syncThemeSelect(select, view) {
    if (!select || !view) return;
    var themes = view.theme;
    if (!themes.available.length) return;
    var signature = themes.available.map(function (item) { return item.name; }).join('|');
    if (select.getAttribute('data-options') !== signature) {
      select.setAttribute('data-options', signature);
      while (select.firstChild) select.removeChild(select.firstChild);
      var doc = select.ownerDocument || select;
      themes.available.forEach(function (item) {
        var option = doc.createElement('option');
        option.value = item.name;
        option.textContent = item.label;
        select.appendChild(option);
      });
    }
    var doc2 = select.ownerDocument || select;
    if (doc2 && doc2.activeElement === select) return;
    if (themes.active) select.value = themes.active;
  }

  // Resolve a site path against the page origin without any credentials that
  // may sit in the address bar (http://user:pass@host/): fetch() rejects a
  // relative URL whose base carries credentials.
  function originPath(path, win) {
    var value = String(path == null ? '' : path);
    if (value.charAt(0) !== '/' || value.charAt(1) === '/') return value;
    var loc = win && win.location;
    if (!loc || !loc.protocol || !loc.host) return value;
    return loc.protocol + '//' + loc.host + value;
  }

  function poll(root, options) {
    var opts = asObject(options);
    var doc = root && root.ownerDocument ? root.ownerDocument : root;
    var win = (doc && doc.defaultView) || global;
    var url = originPath(text(opts.url, '/api/stats'), win);
    var interval = Math.max(500, num(opts.interval) || 2000);
    var stopped = false;
    function tick() {
      if (stopped) return;
      var fetcher = (win && typeof win.fetch === 'function') ? win.fetch : (typeof fetch === 'function' ? fetch : null);
      if (!fetcher) return;
      Promise.resolve()
        .then(function () { return fetcher(url, { cache: 'no-store' }); })
        .then(function (res) { return res && res.ok ? res.json() : {}; })
        .then(function (data) {
          if (stopped) return;
          var view = renderStats(root, data);
          if (typeof opts.onData === 'function') opts.onData(view, data);
        })
        .catch(function () { if (typeof opts.onError === 'function') opts.onError(); });
    }
    tick();
    var timer = setInterval(tick, interval);
    return { stop: function () { stopped = true; clearInterval(timer); } };
  }

  function startScreen(options) {
    var opts = asObject(options);
    var img = opts.img;
    var note = opts.note;
    if (!img) return { stop: function () {} };
    var interval = Math.max(250, num(opts.interval) || 700);
    var ImageCtor = (typeof Image !== 'undefined') ? Image : (global.Image || null);
    var win = (typeof window !== 'undefined' && window) ? window : global;
    var timer = null;
    var pending = false;
    var gotFrame = false;
    function refresh() {
      if (typeof document !== 'undefined' && document.hidden) return;
      if (!ImageCtor || pending) return;
      pending = true;
      var next = new ImageCtor();
      next.onload = function () {
        pending = false;
        gotFrame = true;
        img.src = next.src;
        if (note) note.textContent = '';
      };
      next.onerror = function () {
        pending = false;
        if (note && !gotFrame) note.textContent = 'Waiting for the first frame…';
      };
      next.src = originPath('/screen.png?t=' + Date.now(), win);
    }
    refresh();
    timer = setInterval(refresh, interval);
    return { stop: function () { clearInterval(timer); } };
  }

  global.LokiStats = {
    STATES: STATES,
    describe: describe,
    renderStats: renderStats,
    bindCopy: bindCopy,
    syncThemeSelect: syncThemeSelect,
    sceneLabel: sceneLabel,
    fmtUptime: fmtUptime,
    originPath: originPath,
    poll: poll,
    startScreen: startScreen
  };
})(typeof window !== 'undefined' ? window : globalThis);
