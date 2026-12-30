(function () {
    'use strict';
    const card = document.getElementById('kmap-card');
    if (!card) return;
    const view = document.getElementById('kmap-view');
    const canvas = document.getElementById('kmap-canvas');
    const ctx = canvas.getContext('2d');
    const tip = document.getElementById('kmap-tip');
    const empty = document.getElementById('kmap-empty');
    const meta = document.getElementById('kmap-meta');
    const dot = document.getElementById('kmap-dot');
    const list = document.getElementById('kmap-list');
    const localBox = document.getElementById('kmap-local');
    const localList = document.getElementById('kmap-local-list');
    const credit = document.getElementById('kmap-credit');

    // Same-origin API path without credentials from the address bar: fetch()
    // rejects a relative URL when the page opened as http://user:pass@host/.
    function apiUrl(path) {
        if (window.LokiStats && typeof window.LokiStats.originPath === 'function') {
            return window.LokiStats.originPath(path, window);
        }
        return window.location.protocol + '//' + window.location.host + path;
    }

    const TILE_URL = 'https://services.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/';
    const PULSE_MS = 20000;
    const COLORS = { attacker: '#ff5c52', bad_crawler: '#f2a63b', local: '#60a5fa' };
    const reduceMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    let width = 0, height = 0, dpr = 1;
    let zoom = 1, cx = 0.5, cy = 0.42;
    let target = null;
    let entries = [], located = [];
    let pulses = new Map();
    let land = [];
    let tiles = new Map();
    let tilesOk = false, tilesFailed = 0;
    let frame = 0;
    let hover = null, selected = null;
    let listKey = '';
    let wheelReady = false;
    let started = false;
    let hits = [];
    let visible = true;

    function colorOf(e) {
        if (e.local) return COLORS.local;
        return COLORS[e.category] || COLORS.attacker;
    }
    function mercX(lon) { return (lon + 180) / 360; }
    function mercY(lat) {
        const r = Math.max(-85, Math.min(85, lat)) * Math.PI / 180;
        return (1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2;
    }
    function worldSize() { return 256 * Math.pow(2, zoom); }
    function minZoom() { return Math.max(0, Math.log2(Math.max(width, height * 0.9) / 256) - 0.15); }
    function clampView() {
        zoom = Math.max(minZoom(), Math.min(10, zoom));
        const size = worldSize();
        const halfH = height / 2 / size;
        cy = halfH >= 0.5 ? 0.5 : Math.max(halfH, Math.min(1 - halfH, cy));
        cx = ((cx % 1) + 1) % 1;
    }
    function toScreen(x, y) {
        const size = worldSize();
        let dx = x - cx;
        if (dx > 0.5) dx -= 1;
        if (dx < -0.5) dx += 1;
        return [width / 2 + dx * size, height / 2 + (y - cy) * size];
    }
    function age(seconds) {
        if (seconds === null || seconds === undefined) return '';
        if (seconds < 10) return 'just now';
        if (seconds < 60) return seconds + 's ago';
        if (seconds < 3600) return Math.floor(seconds / 60) + 'm ago';
        if (seconds < 86400) return Math.floor(seconds / 3600) + 'h ago';
        return Math.floor(seconds / 86400) + 'd ago';
    }
    function el(tag, cls, text) {
        const node = document.createElement(tag);
        if (cls) node.className = cls;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function resize() {
        const rect = view.getBoundingClientRect();
        if (!rect.width) return;
        const first = !width;
        width = rect.width;
        height = rect.height;
        dpr = Math.min(2, window.devicePixelRatio || 1);
        canvas.width = Math.round(width * dpr);
        canvas.height = Math.round(height * dpr);
        if (first) resetView(false);
        clampView();
        requestDraw();
    }
    function resetView(animate) {
        const z = Math.max(0, Math.log2(width / 256));
        goTo(0.5, 0.43, Math.max(z, minZoom()), animate);
    }
    function goTo(x, y, z, animate) {
        if (!animate || reduceMotion) {
            cx = x; cy = y; zoom = z; target = null;
            clampView();
            requestDraw();
            return;
        }
        const tz = Math.max(minZoom(), Math.min(10, z));
        const halfH = height / 2 / (256 * Math.pow(2, tz));
        const ty = halfH >= 0.5 ? 0.5 : Math.max(halfH, Math.min(1 - halfH, y));
        target = { x, y: ty, z: tz, steps: 0 };
        requestDraw();
    }
    function requestDraw() {
        if (!frame) frame = requestAnimationFrame(draw);
    }

    function tile(z, x, y) {
        const key = z + '/' + x + '/' + y;
        let t = tiles.get(key);
        if (t) return t;
        if (!tilesOk && tilesFailed > 4) return null;
        t = new Image();
        t.decoding = 'async';
        t.referrerPolicy = 'no-referrer';
        t.onload = function () { t.ready = true; tilesOk = true; requestDraw(); };
        t.onerror = function () {
            tilesFailed++;
            if (!tilesOk && tilesFailed > 4) credit.textContent = 'Offline map · Natural Earth';
        };
        t.src = TILE_URL + z + '/' + y + '/' + x;
        tiles.set(key, t);
        if (tiles.size > 160) tiles.delete(tiles.keys().next().value);
        return t;
    }

    function drawBase() {
        ctx.fillStyle = '#222327';
        ctx.fillRect(0, 0, width, height);
        const size = worldSize();
        const left = cx * size - width / 2;
        const top = cy * size - height / 2;
        const startWrap = Math.floor(left / size);
        const endWrap = Math.floor((left + width) / size);
        if (land.length) {
            ctx.fillStyle = '#3f3f41';
            ctx.strokeStyle = '#55575c';
            ctx.lineWidth = 0.8;
            for (let w = startWrap; w <= endWrap; w++) {
                const ox = w * size - left;
                ctx.beginPath();
                for (const ring of land) {
                    for (let i = 0; i < ring.length; i += 2) {
                        const px = ox + ring[i] * size;
                        const py = ring[i + 1] * size - top;
                        if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
                    }
                    ctx.closePath();
                }
                ctx.fill();
                ctx.stroke();
            }
        }
        const z = Math.max(0, Math.min(12, Math.round(zoom + (dpr > 1.5 ? 0.4 : 0))));
        const n = Math.pow(2, z);
        const ts = size / n;
        const x0 = Math.floor(left / ts), x1 = Math.floor((left + width) / ts);
        const y0 = Math.max(0, Math.floor(top / ts)), y1 = Math.min(n - 1, Math.floor((top + height) / ts));
        for (let ty = y0; ty <= y1; ty++) {
            for (let tx = x0; tx <= x1; tx++) {
                const t = tile(z, ((tx % n) + n) % n, ty);
                if (t && t.ready) {
                    const px = Math.floor(tx * ts - left);
                    const py = Math.floor(ty * ts - top);
                    ctx.drawImage(t, px, py, Math.ceil(ts) + 1, Math.ceil(ts) + 1);
                }
            }
        }
    }

    function clusters() {
        const out = [];
        const radius = zoom >= 7 ? 8 : 26;
        for (const e of located) {
            const p = toScreen(e.mx, e.my);
            if (p[0] < -30 || p[1] < -30 || p[0] > width + 30 || p[1] > height + 30) continue;
            let group = null;
            for (const c of out) {
                if (Math.hypot(c.x - p[0], c.y - p[1]) < radius) { group = c; break; }
            }
            if (group) group.items.push(e);
            else out.push({ x: p[0], y: p[1], items: [e] });
        }
        return out;
    }

    function drawMarkers(now) {
        let animating = false;
        hits = clusters();
        const labels = [];
        for (let i = hits.length - 1; i >= 0; i--) {
            const c = hits[i];
            const lead = c.items[0];
            const color = colorOf(lead);
            const count = c.items.length;
            const r = count > 1 ? Math.min(15, 8 + Math.log2(count) * 2) : 5;
            let pulseAt = null;
            for (const e of c.items) {
                const at = pulses.get(e.ip);
                if (at !== undefined && now - at < PULSE_MS && (pulseAt === null || at > pulseAt)) pulseAt = at;
            }
            if (pulseAt !== null) {
                animating = true;
                const elapsed = now - pulseAt;
                const fade = 1 - elapsed / PULSE_MS;
                for (let k = 0; k < 2; k++) {
                    const phase = reduceMotion ? 0.4 : ((elapsed / 1800) + k * 0.5) % 1;
                    ctx.beginPath();
                    ctx.arc(c.x, c.y, r + 2 + phase * 22, 0, Math.PI * 2);
                    ctx.globalAlpha = (1 - phase) * 0.7 * fade;
                    ctx.strokeStyle = color;
                    ctx.lineWidth = 2;
                    ctx.stroke();
                }
                ctx.globalAlpha = 1;
            }
            ctx.beginPath();
            ctx.arc(c.x, c.y, r + 5, 0, Math.PI * 2);
            ctx.globalAlpha = 0.18;
            ctx.fillStyle = color;
            ctx.fill();
            ctx.globalAlpha = 1;
            ctx.beginPath();
            ctx.arc(c.x, c.y, r, 0, Math.PI * 2);
            ctx.fillStyle = count > 1 ? '#1b1c20' : color;
            ctx.fill();
            ctx.lineWidth = count > 1 ? 2.5 : 1.5;
            ctx.strokeStyle = count > 1 ? color : 'rgba(255,255,255,.85)';
            ctx.stroke();
            if (count > 1) {
                ctx.fillStyle = '#fafafa';
                ctx.font = '600 11px system-ui, sans-serif';
                ctx.textAlign = 'center';
                ctx.textBaseline = 'middle';
                ctx.fillText(String(count), c.x, c.y + 0.5);
            }
            if (selected && c.items.some(function (e) { return e.ip === selected; })) {
                ctx.beginPath();
                ctx.arc(c.x, c.y, r + 4, 0, Math.PI * 2);
                ctx.strokeStyle = '#fafafa';
                ctx.lineWidth = 1.5;
                ctx.stroke();
            }
            c.r = r;
            if (i < 5 || pulseAt !== null) labels.push(c);
        }
        drawLabels(labels.reverse());
        return animating && !reduceMotion;
    }

    function drawLabels(items) {
        const placed = [];
        ctx.font = '500 11px system-ui, sans-serif';
        ctx.textAlign = 'left';
        ctx.textBaseline = 'middle';
        for (const c of items) {
            const lead = c.items[0];
            let text = String(lead.label || '');
            if (text.length > 26) text = text.slice(0, 25) + '…';
            const w = ctx.measureText(text).width + 12;
            const h = 18;
            let x = c.x + c.r + 8;
            if (x + w > width - 4) x = c.x - c.r - 8 - w;
            const y = c.y - h / 2;
            const box = { x: x, y: y, w: w, h: h };
            if (x < 4 || y < 4 || y + h > height - 4) continue;
            if (placed.some(function (b) { return x < b.x + b.w && x + w > b.x && y < b.y + b.h + 2 && y + h + 2 > b.y; })) continue;
            placed.push(box);
            ctx.fillStyle = 'rgba(16,17,20,.86)';
            ctx.strokeStyle = 'rgba(255,255,255,.14)';
            ctx.lineWidth = 1;
            ctx.beginPath();
            if (ctx.roundRect) ctx.roundRect(x, y, w, h, 4); else ctx.rect(x, y, w, h);
            ctx.fill();
            ctx.stroke();
            ctx.fillStyle = '#f4f4f5';
            ctx.fillText(text, x + 6, y + h / 2 + 0.5);
        }
    }

    function draw(now) {
        frame = 0;
        if (!width) return;
        let moving = false;
        if (target) {
            let dx = target.x - cx;
            if (dx > 0.5) dx -= 1;
            if (dx < -0.5) dx += 1;
            const dy = target.y - cy, dz = target.z - zoom;
            cx += dx * 0.18; cy += dy * 0.18; zoom += dz * 0.18;
            clampView();
            if ((Math.abs(dx) < 1e-5 && Math.abs(dy) < 1e-5 && Math.abs(dz) < 0.005) || ++target.steps > 90) target = null;
            else moving = true;
        }
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        drawBase();
        const animating = drawMarkers(performance.now());
        if (moving || (animating && visible && !document.hidden)) requestDraw();
    }

    function showTip(c) {
        if (!c) { tip.hidden = true; return; }
        const e = c.items[0];
        tip.textContent = '';
        tip.appendChild(el('strong', '', e.label));
        tip.appendChild(el('div', 'kmap-ip', e.ip));
        const bits = [e.requests + (e.requests === 1 ? ' request' : ' requests')];
        if (e.age !== null && e.age !== undefined) bits.push(age(e.age));
        tip.appendChild(el('div', '', bits.join(' · ')));
        if (c.items.length > 1) tip.appendChild(el('div', '', '+' + (c.items.length - 1) + ' more nearby'));
        tip.hidden = false;
        const tw = tip.offsetWidth, th = tip.offsetHeight;
        let x = c.x + 14, y = c.y - th - 10;
        if (x + tw > width - 6) x = c.x - tw - 14;
        if (y < 6) y = c.y + 14;
        tip.style.left = Math.max(6, x) + 'px';
        tip.style.top = Math.max(6, Math.min(height - th - 6, y)) + 'px';
    }

    function hitAt(px, py) {
        let best = null, dist = 1e9;
        for (const c of hits) {
            const d = Math.hypot(c.x - px, c.y - py);
            if (d <= (c.r || 5) + 8 && d < dist) { best = c; dist = d; }
        }
        return best;
    }

    function select(e) {
        selected = e ? e.ip : null;
        for (const row of card.querySelectorAll('.kmap-row')) row.classList.toggle('active', row.dataset.ip === selected);
        requestDraw();
    }

    function row(e) {
        const li = el('li', 'kmap-row');
        li.dataset.ip = e.ip;
        if (pulses.has(e.ip) && e.pulse !== null && e.pulse < 8) li.classList.add('fresh');
        if (e.ip === selected) li.classList.add('active');
        const pin = el('span', 'kmap-pin');
        pin.style.background = colorOf(e);
        const text = el('div');
        text.appendChild(el('div', 'kmap-place', e.local ? e.ip : e.label));
        const sub = (e.local ? '' : e.ip + ' · ') + e.requests + (e.requests === 1 ? ' req' : ' reqs');
        text.appendChild(el('div', 'kmap-ip', sub));
        li.appendChild(pin);
        li.appendChild(text);
        li.appendChild(el('span', 'kmap-age', age(e.age)));
        if (e.lat !== null && e.lat !== undefined) {
            li.tabIndex = 0;
            const focus = function () {
                select(e);
                goTo(e.mx, e.my, Math.max(zoom, 4), true);
            };
            li.addEventListener('click', focus);
            li.addEventListener('keydown', function (ev) { if (ev.key === 'Enter') focus(); });
        }
        return li;
    }

    function renderList(data) {
        const key = [data.version, data.online, data.error, Math.floor(Date.now() / 15000)].join('|');
        if (key === listKey) return;
        listKey = key;
        const scroll = list.scrollTop;
        list.textContent = '';
        localList.textContent = '';
        const remote = entries.filter(function (e) { return !e.local; });
        const local = entries.filter(function (e) { return e.local; });
        if (!remote.length) {
            const msg = data.online ? (local.length ? 'No public attacker locations yet' : 'All quiet. No attackers seen yet.') : (data.error || 'Waiting for Krawl…');
            list.appendChild(el('li', 'kmap-none', msg));
        }
        for (const e of remote.slice(0, 25)) list.appendChild(row(e));
        localBox.hidden = !local.length;
        for (const e of local.slice(0, 10)) localList.appendChild(row(e));
        list.scrollTop = scroll;
    }

    function apply(data) {
        if (!data || data.enabled === false) { card.hidden = true; return; }
        if (card.hidden) { card.hidden = false; start(); }
        const now = performance.now();
        entries = Array.isArray(data.entries) ? data.entries : [];
        located = [];
        pulses = new Map();
        for (const e of entries) {
            if (typeof e.pulse === 'number') pulses.set(e.ip, now - e.pulse * 1000);
            if (!e.local && typeof e.lat === 'number' && typeof e.lon === 'number') {
                e.mx = mercX(e.lon);
                e.my = mercY(e.lat);
                located.push(e);
            }
        }
        dot.classList.toggle('on', !!data.online);
        if (data.online) meta.textContent = entries.length + (entries.length === 1 ? ' recent attacker' : ' recent attackers');
        else meta.textContent = (data.error || 'Connecting to Krawl…') + (entries.length ? ' · showing last known data' : '');
        empty.hidden = located.length > 0;
        empty.textContent = data.online ? 'No located attackers yet' : (data.error || 'Connecting to Krawl…');
        renderList(data);
        requestDraw();
    }

    async function poll() {
        if (document.hidden) return;
        try {
            const res = await fetch(apiUrl('/api/krawl/map'), { cache: 'no-store' });
            if (!res.ok) return;
            apply(await res.json());
        } catch (err) {
            console.error(err);
        }
    }

    async function loadLand() {
        try {
            const res = await fetch(apiUrl('/api/krawl/land'));
            if (!res.ok) return;
            const data = await res.json();
            land = data.rings.map(function (ring) {
                const out = new Float32Array(ring.length);
                for (let i = 0; i < ring.length; i += 2) {
                    out[i] = mercX(ring[i] / data.scale);
                    out[i + 1] = mercY(ring[i + 1] / data.scale);
                }
                return out;
            });
            requestDraw();
        } catch (err) {
            console.error(err);
        }
    }

    function zoomAt(px, py, delta) {
        const before = worldSize();
        const wx = cx + (px - width / 2) / before;
        const wy = cy + (py - height / 2) / before;
        zoom += delta;
        clampView();
        const after = worldSize();
        cx = wx - (px - width / 2) / after;
        cy = wy - (py - height / 2) / after;
        target = null;
        clampView();
        requestDraw();
    }

    function bindInput() {
        const pointers = new Map();
        let moved = 0, pinch = 0;
        view.addEventListener('pointerdown', function (ev) {
            if (ev.target.closest('.kmap-zoom')) return;
            wheelReady = true;
            view.setPointerCapture(ev.pointerId);
            pointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
            moved = 0;
            if (pointers.size === 2) {
                const p = Array.from(pointers.values());
                pinch = Math.hypot(p[0].x - p[1].x, p[0].y - p[1].y);
            }
        });
        view.addEventListener('pointermove', function (ev) {
            const rect = view.getBoundingClientRect();
            const prev = pointers.get(ev.pointerId);
            if (!prev) {
                hover = hitAt(ev.clientX - rect.left, ev.clientY - rect.top);
                showTip(hover);
                return;
            }
            const dx = ev.clientX - prev.x, dy = ev.clientY - prev.y;
            pointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
            moved += Math.abs(dx) + Math.abs(dy);
            if (pointers.size === 2) {
                const p = Array.from(pointers.values());
                const d = Math.hypot(p[0].x - p[1].x, p[0].y - p[1].y);
                if (pinch > 0 && d > 0) zoomAt((p[0].x + p[1].x) / 2 - rect.left, (p[0].y + p[1].y) / 2 - rect.top, Math.log2(d / pinch));
                pinch = d;
                return;
            }
            if (moved > 3) {
                view.classList.add('dragging');
                showTip(null);
                const size = worldSize();
                cx -= dx / size;
                cy -= dy / size;
                target = null;
                clampView();
                requestDraw();
            }
        });
        const release = function (ev) {
            if (!pointers.has(ev.pointerId)) return;
            pointers.delete(ev.pointerId);
            view.classList.remove('dragging');
            if (moved <= 3 && ev.type === 'pointerup') {
                const rect = view.getBoundingClientRect();
                const c = hitAt(ev.clientX - rect.left, ev.clientY - rect.top);
                select(c ? c.items[0] : null);
                showTip(c);
                if (c && c.items.length > 1 && zoom < 7) goTo(c.items[0].mx, c.items[0].my, zoom + 2, true);
            }
        };
        view.addEventListener('pointerup', release);
        view.addEventListener('pointercancel', release);
        view.addEventListener('pointerleave', function () { wheelReady = false; if (!pointers.size) showTip(null); });
        view.addEventListener('wheel', function (ev) {
            if (!wheelReady && !ev.ctrlKey && !ev.metaKey) return;
            ev.preventDefault();
            const rect = view.getBoundingClientRect();
            zoomAt(ev.clientX - rect.left, ev.clientY - rect.top, -Math.sign(ev.deltaY) * 0.35);
        }, { passive: false });
        view.addEventListener('dblclick', function (ev) {
            const rect = view.getBoundingClientRect();
            zoomAt(ev.clientX - rect.left, ev.clientY - rect.top, 1);
        });
        const step = function (d) { goTo(cx, cy, (target ? target.z : zoom) + d, true); };
        document.getElementById('kmap-in').addEventListener('click', function () { step(1); });
        document.getElementById('kmap-out').addEventListener('click', function () { step(-1); });
        document.getElementById('kmap-reset').addEventListener('click', function () { select(null); showTip(null); resetView(true); });
    }

    function start() {
        if (started) return;
        started = true;
        resize();
        bindInput();
        loadLand();
        if (window.ResizeObserver) new ResizeObserver(resize).observe(view);
        else window.addEventListener('resize', resize);
        if (window.IntersectionObserver) {
            new IntersectionObserver(function (items) {
                visible = items[0].isIntersecting;
                if (visible) requestDraw();
            }).observe(view);
        }
    }

    document.addEventListener('visibilitychange', function () { if (!document.hidden) { poll(); requestDraw(); } });
    poll();
    setInterval(poll, 5000);
})();
