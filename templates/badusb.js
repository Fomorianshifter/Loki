/* Loki BadUSB page controller: polls /api/badusb and drives the safety
   switch, payload picker, editor and recent-runs list. Every dynamic string
   goes through textContent, never innerHTML. */
(function (global) {
  'use strict';

  function byId(doc, id) { return doc && doc.getElementById ? doc.getElementById(id) : null; }
  function asObject(value) { return value && typeof value === 'object' && !Array.isArray(value) ? value : {}; }
  function asArray(value) { return Array.isArray(value) ? value : []; }
  function text(value, fallback) {
    if (value === null || value === undefined) return fallback;
    var s = String(value).trim();
    return s ? s : fallback;
  }
  function clip(value, max) {
    var s = String(value || '');
    return s.length > max ? s.slice(0, max - 1) + '…' : s;
  }
  function clearNode(node) {
    if (!node) return;
    while (node.firstChild) node.removeChild(node.firstChild);
  }
  function el(doc, tag, className, content) {
    var node = doc.createElement(tag);
    if (className) node.className = className;
    if (content !== undefined && content !== null) node.textContent = String(content);
    return node;
  }

  function postJson(path, body) {
    if (typeof global.fetch !== 'function') return Promise.resolve({ status: 0, data: {} });
    return global.fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
      credentials: 'same-origin'
    }).then(function (res) {
      var status = res && typeof res.status === 'number' ? res.status : 0;
      var parse = res && typeof res.json === 'function'
        ? res.json().catch(function () { return {}; })
        : Promise.resolve({});
      return parse.then(function (data) { return { status: status, data: asObject(data) }; });
    }).catch(function () { return { status: 0, data: { ok: false, error: 'network error' } }; });
  }

  function getJson(path) {
    if (typeof global.fetch !== 'function') return Promise.resolve({});
    return global.fetch(path, { credentials: 'same-origin' })
      .then(function (res) { return res.json(); })
      .then(function (data) { return asObject(data); })
      .catch(function () { return {}; });
  }

  function renderSwitch(doc, state) {
    var s = asObject(state);
    var physical = asObject(s.physical);
    var button = byId(doc, 'arm-switch');
    var label = byId(doc, 'arm-label');
    var note = byId(doc, 'arm-note');
    var countdown = byId(doc, 'arm-countdown');
    var backend = byId(doc, 'backend-badge');
    var device = byId(doc, 'device-badge');
    var phys = byId(doc, 'physical-badge');
    var status = byId(doc, 'run-status');
    var stopBtn = byId(doc, 'stop-btn');
    var bar = byId(doc, 'progress-bar');
    var armed = s.armed === true;
    if (button) {
      button.setAttribute('aria-checked', armed ? 'true' : 'false');
      button.disabled = s.enabled === false;
    }
    if (label) label.textContent = armed ? 'ARMED' : 'SAFE';
    if (note) {
      if (s.error) note.textContent = text(s.error, 'BadUSB plugin is not running.');
      else if (armed) note.textContent = 'ARMED — pick a payload and run it. One run uses up the arm.';
      else note.textContent = 'OFF — arm the switch before a payload can run. It drops back to SAFE after one run or when the timer ends.';
    }
    if (countdown) {
      if (armed) countdown.textContent = 'Auto-disarms in ' + Math.max(0, Math.ceil(Number(s.arm_remaining) || 0)) + 's';
      else if (s.disarm_reason && s.disarm_reason !== 'manual') countdown.textContent = 'Last disarm: ' + s.disarm_reason;
      else countdown.textContent = '';
    }
    if (backend) {
      var mode = text(s.backend, 'unavailable');
      backend.textContent = mode === 'hid' ? 'HID gadget' : (mode === 'simulation' ? 'Simulation' : 'Unavailable');
      backend.className = 'badge ' + (mode === 'hid' ? 'hid' : (mode === 'simulation' ? 'sim' : 'warn'));
    }
    if (device) {
      device.textContent = text(s.device, 'no device') + (s.device_present ? ' ready' : ' not found');
      device.className = 'badge ' + (s.device_present ? 'hid' : 'sim');
    }
    if (phys) {
      if (physical.configured) {
        phys.textContent = 'GPIO ' + physical.pin + (physical.on ? ' switch ON' : ' switch OFF');
        phys.className = 'badge ' + (physical.on ? 'hid' : 'warn');
      } else {
        phys.textContent = 'no hardware switch';
        phys.className = 'badge';
      }
    }
    var progress = 0;
    if (status) {
      var current = asObject(s.current);
      var last = asObject(s.last_result);
      if (s.running && current.id) {
        var total = Number(current.total) || 0;
        var sent = Number(current.sent) || 0;
        progress = total > 0 ? Math.min(100, Math.round((sent / total) * 100)) : 0;
        status.textContent = 'Running ' + text(current.name, current.id) + ' — ' + sent + ' / ' + total + ' keys (' + text(current.backend, modeOf(s)) + ')';
      } else if (s.error) {
        status.textContent = text(s.error, 'Unavailable');
      } else if (last.id) {
        var tail = last.cancelled ? 'stopped' : (last.ok ? 'finished' : 'failed' + (last.error ? ': ' + last.error : ''));
        status.textContent = 'Last run: ' + text(last.name, last.id) + ' — ' + tail + ' (' + (Number(last.keys_sent) || 0) + ' / ' + (Number(last.keys_total) || 0) + ' keys)';
      } else {
        status.textContent = 'Idle.';
      }
    }
    if (stopBtn) stopBtn.disabled = !(s.running === true);
    if (bar) bar.style.width = progress + '%';
  }

  function modeOf(state) {
    return text(asObject(state).backend, 'simulation') === 'hid' ? 'HID' : 'simulation';
  }

  function payloadCard(doc, payload, state, handlers) {
    var item = asObject(payload);
    var card = el(doc, 'div', 'payload' + (item.valid === false ? ' invalid' : ''));
    var head = el(doc, 'div', 'payload-head');
    head.appendChild(el(doc, 'strong', '', text(item.name, item.id || 'Payload')));
    head.appendChild(el(doc, 'span', 'badge ' + (item.source === 'user' ? 'user' : 'bundled'), item.source === 'user' ? 'saved' : 'bundled'));
    card.appendChild(head);
    card.appendChild(el(doc, 'div', 'muted small', clip(text(item.description, 'No description'), 160)));
    var meta = (Number(item.keystrokes) || 0) + ' keystrokes · ' + (Number(item.lines) || 0) + ' lines';
    var category = text(item.category, '').toLowerCase();
    if (category) meta = category.toUpperCase() + ' · ' + meta;
    var risk = text(item.risk_level, '').toLowerCase();
    if (risk) meta = risk.toUpperCase() + ' · ' + meta;
    var osName = text(item.os, '');
    if (osName) meta += ' · ' + osName;
    var tagList = asArray(item.tags);
    if (tagList.length) meta += ' · ' + tagList.map(function (t) { return '#' + t; }).join(' ');
    if (item.valid === false) meta += ' · ' + text(item.error, 'invalid script');
    card.appendChild(el(doc, 'div', 'muted small', meta));

    var row = el(doc, 'div', 'row');
    var runningThis = state.running === true && asObject(state.current).id === item.id;
    var run = el(doc, 'button', 'btn run', runningThis ? 'Running…' : 'Run');
    run.type = 'button';
    run.disabled = !(state.armed === true && item.valid !== false && state.running !== true && asObject(state.physical).on !== false);
    run.title = state.armed === true ? '' : 'Arm the safety switch first';
    run.addEventListener('click', function () { if (handlers && handlers.run) handlers.run(item.id); });
    row.appendChild(run);

    var queued = el(doc, 'button', 'btn', '+ Queue');
    queued.type = 'button';
    queued.disabled = !(item.valid !== false && state.enabled !== false);
    queued.title = 'Add to the run queue';
    queued.addEventListener('click', function () { if (handlers && handlers.enqueue) handlers.enqueue(item.id); });
    row.appendChild(queued);

    var edit = el(doc, 'button', 'btn', 'Edit');
    edit.type = 'button';
    edit.addEventListener('click', function () {
      var nameInput = byId(doc, 'payload-name');
      var descInput = byId(doc, 'payload-description');
      var scriptInput = byId(doc, 'payload-script');
      if (nameInput) nameInput.value = item.id || '';
      if (descInput) descInput.value = item.description || '';
      if (scriptInput) scriptInput.value = item.script || '';
      setEditorNote(doc, 'Loaded ' + text(item.name, item.id) + ' into the editor — Save payload stores a copy you can edit.', false);
    });
    row.appendChild(edit);

    if (item.source === 'user') {
      var del = el(doc, 'button', 'btn', 'Delete');
      del.type = 'button';
      del.addEventListener('click', function () {
        if (handlers && handlers.remove) handlers.remove(item.id);
      });
      row.appendChild(del);
    }
    card.appendChild(row);
    return card;
  }

  function matchesFilter(item, filter) {
    var f = asObject(filter);
    var q = text(f.q, '').toLowerCase();
    var category = text(f.category, '').toLowerCase();
    var cat = text(item.category, '').toLowerCase();
    var isOther = !cat || cat === 'general';
    if (category) {
      if (category === '__other__') { if (!isOther) return false; }
      else if (cat !== category) return false;
    }
    if (!q) return true;
    var tags = asArray(item.tags).map(function (t) { return String(t).toLowerCase(); }).join(' ');
    var hay = [item.id, item.name, item.title, item.description, cat, item.os, item.risk, item.requires, item.usage, tags]
      .map(function (v) { return String(v || '').toLowerCase(); }).join(' ');
    return hay.indexOf(q) !== -1;
  }

  function renderPayloads(doc, state, handlers, filter) {
    var list = byId(doc, 'payload-list');
    if (!list) return;
    clearNode(list);
    var payloads = asArray(state.payloads);
    var shown = payloads.filter(function (item) { return matchesFilter(asObject(item), filter); });
    var count = byId(doc, 'payload-count');
    if (count) count.textContent = shown.length === payloads.length ? (payloads.length + ' payloads') : (shown.length + ' of ' + payloads.length + ' payloads');
    if (!payloads.length) {
      list.appendChild(el(doc, 'div', 'muted small', state.error ? text(state.error, 'Unavailable') : 'No payloads found — save one from the editor.'));
      return;
    }
    if (!shown.length) {
      list.appendChild(el(doc, 'div', 'muted small', 'No payloads match this filter.'));
      return;
    }
    shown.forEach(function (payload) {
      list.appendChild(payloadCard(doc, payload, state, handlers));
    });
  }

  function renderQueue(doc, state, handlers) {
    var list = byId(doc, 'queue-list');
    var runBtn = byId(doc, 'run-queue-btn');
    var clearBtn = byId(doc, 'clear-queue-btn');
    var note = byId(doc, 'queue-note');
    var queue = asArray(state.queue);
    if (list) {
      clearNode(list);
      if (!queue.length) {
        list.appendChild(el(doc, 'div', 'muted small', 'Queue is empty — press + Queue on a payload.'));
      }
      queue.forEach(function (entry, index) {
        var item = asObject(entry);
        var row = el(doc, 'div', 'queue-item');
        var label = el(doc, 'span', '', '');
        label.appendChild(el(doc, 'span', 'idx', (index + 1) + '.'));
        label.appendChild(el(doc, 'span', '', text(item.name, item.id || 'payload')));
        if (index === 0 && state.running === true && state.queue_active === true) {
          label.appendChild(el(doc, 'span', 'badge cat', 'running'));
        }
        row.appendChild(label);
        var remove = el(doc, 'button', 'btn', 'Remove');
        remove.type = 'button';
        remove.addEventListener('click', function () {
          if (handlers && handlers.dequeue) handlers.dequeue(index, item.id);
        });
        row.appendChild(remove);
        list.appendChild(row);
      });
    }
    if (runBtn) runBtn.disabled = !(queue.length > 0 && state.armed === true && state.running !== true && state.enabled !== false);
    if (clearBtn) clearBtn.disabled = !(queue.length > 0);
    if (note) {
      if (state.queue_active === true && queue.length) note.textContent = 'Queue running — ' + queue.length + ' left';
      else if (queue.length && state.armed !== true) note.textContent = queue.length + ' queued — arm the switch to run them';
      else if (queue.length) note.textContent = queue.length + ' queued';
      else note.textContent = '';
    }
  }

  function syncCategoryOptions(doc, state) {
    var select = byId(doc, 'payload-category');
    if (!select) return;
    var current = select.value || '';
    clearNode(select);
    var all = doc.createElement('option');
    all.value = '';
    all.textContent = 'All categories';
    select.appendChild(all);
    var seen = {};
    asArray(state.categories).forEach(function (entry) {
      var name = typeof entry === 'string' ? entry : asObject(entry).name;
      name = String(name || '').trim().toLowerCase();
      if (!name || name === 'general' || seen[name]) return;
      seen[name] = true;
      var opt = doc.createElement('option');
      var count = typeof entry === 'string' ? '' : ' (' + (Number(asObject(entry).count) || 0) + ')';
      opt.value = name;
      opt.textContent = name.toUpperCase() + count;
      select.appendChild(opt);
    });
    var hasOther = asArray(state.payloads).some(function (p) {
      var cat = text(asObject(p).category, '').toLowerCase();
      return !cat || cat === 'general';
    });
    if (hasOther) {
      var other = doc.createElement('option');
      other.value = '__other__';
      other.textContent = 'OTHER';
      select.appendChild(other);
    }
    var values = Array.prototype.map.call(select.options || [], function (o) { return o.value; });
    select.value = values.indexOf(current) !== -1 ? current : '';
  }

  function renderHistory(doc, state) {
    var list = byId(doc, 'history-list');
    if (!list) return;
    clearNode(list);
    var history = asArray(state.history);
    if (!history.length) {
      list.appendChild(el(doc, 'div', 'muted small', 'No runs yet.'));
      return;
    }
    history.forEach(function (entry) {
      var run = asObject(entry);
      var row = el(doc, 'div', 'history-row');
      row.appendChild(el(doc, 'span', '', text(run.name, run.id || 'payload')));
      var outcome = run.cancelled ? 'stopped' : (run.ok ? 'ok' : 'failed' + (run.error ? ': ' + run.error : ''));
      var info = outcome + ' · ' + (Number(run.keys_sent) || 0) + ' keys · ' + text(run.backend, 'simulation');
      row.appendChild(el(doc, 'span', run.ok ? 'ok' : 'fail', info));
      list.appendChild(row);
    });
  }

  function setEditorNote(doc, message, isError) {
    var note = byId(doc, 'editor-note');
    if (!note) return;
    note.textContent = String(message || '');
    note.className = 'small ' + (isError ? 'fail' : 'ok');
  }

  function render(doc, state, handlers, filter) {
    var s = asObject(state);
    renderSwitch(doc, s);
    renderPayloads(doc, s, handlers, filter);
    renderQueue(doc, s, handlers);
    renderHistory(doc, s);
  }

  function bind(doc, opts) {
    opts = opts || {};
    var url = opts.url || '/api/badusb';
    var interval = typeof opts.interval === 'number' ? opts.interval : 1000;
    var state = { armed: false, running: false, payloads: [], queue: [], categories: [], history: [] };
    var filter = { q: '', category: '' };
    var timer = null;

    function adopt(response) {
      var data = asObject(response && response.data);
      if (data.state) {
        state = asObject(data.state);
        syncCategoryOptions(doc, state);
        render(doc, state, handlers, filter);
      }
      if (data.ok === false && data.error) setEditorNote(doc, text(data.error, 'Request failed'), true);
      return data;
    }

    function refresh() {
      return getJson(url).then(function (snap) {
        state = asObject(snap);
        syncCategoryOptions(doc, state);
        render(doc, state, handlers, filter);
        return state;
      });
    }

    var handlers = {
      run: function (id) {
        if (!id) return Promise.resolve(null);
        if (state.armed !== true) {
          setEditorNote(doc, 'Safety switch is SAFE — arm it first.', true);
          return Promise.resolve(null);
        }
        return postJson(url + '/run', { id: id }).then(function (response) {
          adopt(response);
          if (response.data && response.data.ok) setEditorNote(doc, 'Started ' + text(response.data.name, id) + '.', false);
          return response;
        });
      },
      remove: function (id) {
        if (!id) return Promise.resolve(null);
        return postJson(url + '/payloads/delete', { id: id }).then(function (response) {
          adopt(response);
          if (response.data && response.data.ok) setEditorNote(doc, 'Deleted ' + id + '.', false);
          return response;
        });
      },
      enqueue: function (id) {
        if (!id) return Promise.resolve(null);
        return postJson(url + '/queue', { id: id }).then(function (response) {
          adopt(response);
          if (response.data && response.data.ok) setEditorNote(doc, 'Queued ' + text(asObject(response.data.queued).name, id) + '.', false);
          return response;
        });
      },
      dequeue: function (index, id) {
        return postJson(url + '/queue/remove', { index: index, id: id }).then(function (response) {
          adopt(response);
          return response;
        });
      }
    };

    var searchInput = byId(doc, 'payload-search');
    if (searchInput) {
      searchInput.addEventListener('input', function () {
        filter.q = searchInput.value || '';
        renderPayloads(doc, state, handlers, filter);
      });
    }
    var categorySelect = byId(doc, 'payload-category');
    if (categorySelect) {
      categorySelect.addEventListener('change', function () {
        filter.category = categorySelect.value || '';
        renderPayloads(doc, state, handlers, filter);
      });
    }
    var runQueueBtn = byId(doc, 'run-queue-btn');
    if (runQueueBtn) {
      runQueueBtn.addEventListener('click', function () {
        if (state.armed !== true) {
          setEditorNote(doc, 'Safety switch is SAFE — arm it first.', true);
          return;
        }
        postJson(url + '/run-queue', {}).then(function (response) {
          adopt(response);
          if (response.data && response.data.ok) setEditorNote(doc, 'Queue started.', false);
        });
      });
    }
    var clearQueueBtn = byId(doc, 'clear-queue-btn');
    if (clearQueueBtn) {
      clearQueueBtn.addEventListener('click', function () {
        postJson(url + '/queue/clear', {}).then(adopt);
      });
    }

    var armSwitch = byId(doc, 'arm-switch');
    if (armSwitch) {
      armSwitch.addEventListener('click', function () {
        var next = state.armed !== true;
        postJson(url + '/arm', { armed: next }).then(adopt);
      });
    }
    var stopBtn = byId(doc, 'stop-btn');
    if (stopBtn) {
      stopBtn.addEventListener('click', function () {
        postJson(url + '/stop', {}).then(adopt);
      });
    }
    var saveBtn = byId(doc, 'save-btn');
    if (saveBtn) {
      saveBtn.addEventListener('click', function () {
        var nameInput = byId(doc, 'payload-name');
        var descInput = byId(doc, 'payload-description');
        var scriptInput = byId(doc, 'payload-script');
        var body = {
          name: nameInput ? nameInput.value : '',
          description: descInput ? descInput.value : '',
          script: scriptInput ? scriptInput.value : ''
        };
        if (!text(body.name, '')) { setEditorNote(doc, 'Payload name is required.', true); return; }
        if (!text(body.script, '')) { setEditorNote(doc, 'Ducky Script is empty.', true); return; }
        postJson(url + '/payloads', body).then(function (response) {
          adopt(response);
          if (response.data && response.data.ok) {
            var saved = asObject(response.data.payload);
            setEditorNote(doc, 'Saved ' + text(saved.name, body.name) + ' (' + (Number(saved.keystrokes) || 0) + ' keystrokes).', false);
          }
        });
      });
    }
    var newBtn = byId(doc, 'new-btn');
    if (newBtn) {
      newBtn.addEventListener('click', function () {
        ['payload-name', 'payload-description', 'payload-script'].forEach(function (id) {
          var input = byId(doc, id);
          if (input) input.value = '';
        });
        setEditorNote(doc, 'Editor cleared.', false);
      });
    }

    function schedule() {
      if (timer) global.clearTimeout(timer);
      timer = global.setTimeout(function () {
        refresh().then(schedule);
      }, interval);
    }

    refresh().then(function () {
      if (opts.poll !== false) schedule();
    });
    return {
      refresh: refresh,
      getState: function () { return state; },
      stop: function () { if (timer) global.clearTimeout(timer); timer = null; }
    };
  }

  global.LokiBadusb = {
    bind: bind,
    render: render,
    payloadCard: payloadCard,
    renderSwitch: renderSwitch,
    renderPayloads: renderPayloads,
    renderQueue: renderQueue,
    renderHistory: renderHistory,
    matchesFilter: matchesFilter,
    syncCategoryOptions: syncCategoryOptions,
    postJson: postJson,
    getJson: getJson
  };

  if (typeof document !== 'undefined' && document.addEventListener) {
    document.addEventListener('DOMContentLoaded', function () {
      if (document.getElementById('arm-switch')) bind(document);
    });
  }
})(window);
