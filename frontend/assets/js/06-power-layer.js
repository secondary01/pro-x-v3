
/* ===== PRO X · POWER LAYER v1 (additive only — panel internals untouched) ===== */
(function () {
  'use strict';
  if (window.__proxPowerLayer) { return; }
  window.__proxPowerLayer = true;

  var TKEYS = ['prox_dashboard_token', 'prox_v3_tok'];

  var CSS = [
    '#pxp-wrap{position:fixed;inset:0;z-index:2147483000;display:flex;align-items:flex-start;justify-content:center;padding:9vh 14px 16px;background:rgba(3,6,12,.74);backdrop-filter:blur(6px);-webkit-backdrop-filter:blur(6px)}',
    '#pxp-wrap.pxp-hide{display:none}',
    '#pxp-box{width:100%;max-width:700px;background:#0b1220;border:1px solid rgba(56,189,248,.28);border-radius:16px;box-shadow:0 26px 70px rgba(0,0,0,.66);overflow:hidden;color:#e6edf7;font-family:Inter,system-ui,-apple-system,sans-serif;display:flex;flex-direction:column;max-height:78vh}',
    '#pxp-head{display:flex;align-items:center;gap:10px;padding:12px 14px;border-bottom:1px solid rgba(255,255,255,.07)}',
    '#pxp-input{flex:1;min-width:0;background:transparent;border:0;outline:0;color:#e6edf7;font-size:15px;font-family:inherit}',
    '#pxp-input::placeholder{color:#61708a}',
    '#pxp-badge{font-size:11px;color:#7dd3fc;border:1px solid rgba(56,189,248,.35);background:rgba(56,189,248,.08);padding:2px 8px;border-radius:999px;white-space:nowrap}',
    '#pxp-list{overflow:auto;padding:6px;min-height:80px}',
    '.pxp-sec{font-size:10px;letter-spacing:.1em;text-transform:uppercase;color:#55657f;padding:9px 12px 4px}',
    '.pxp-row{display:flex;gap:10px;align-items:center;padding:9px 10px;border-radius:10px;cursor:pointer;border:1px solid transparent}',
    '.pxp-row:hover{background:rgba(255,255,255,.04)}',
    '.pxp-row.sel{background:rgba(56,189,248,.14);border-color:rgba(56,189,248,.4)}',
    '.pxp-ic{width:26px;height:26px;border-radius:8px;display:flex;align-items:center;justify-content:center;font-size:13px;background:rgba(255,255,255,.06);flex:0 0 auto}',
    '.pxp-main{flex:1;min-width:0}',
    '.pxp-t{font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
    '.pxp-s{font-size:11px;color:#7c8aa5;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:2px}',
    '.pxp-tag{font-size:10px;padding:2px 8px;border-radius:999px;border:1px solid rgba(56,189,248,.35);color:#7dd3fc;background:rgba(56,189,248,.08);white-space:nowrap;flex:0 0 auto}',
    '#pxp-foot{display:flex;gap:12px;padding:8px 12px;border-top:1px solid rgba(255,255,255,.07);font-size:11px;color:#64748b;flex-wrap:wrap}',
    '#pxp-foot b{color:#93a4bf;font-weight:600}',
    '.pxp-empty{padding:26px 12px;text-align:center;color:#64748b;font-size:12.5px}',
    '#pxp-fab{position:fixed;left:14px;bottom:14px;z-index:2147482000;display:flex;align-items:center;gap:7px;padding:8px 12px;border-radius:999px;background:rgba(11,18,32,.94);border:1px solid rgba(56,189,248,.3);color:#cfe6ff;font:600 12px Inter,system-ui,sans-serif;cursor:pointer;box-shadow:0 10px 26px rgba(0,0,0,.45)}',
    '#pxp-fab:hover{background:rgba(56,189,248,.18)}',
    '#pxp-toast{position:fixed;left:50%;bottom:28px;transform:translateX(-50%) translateY(18px);z-index:2147483600;background:#0e1a2c;border:1px solid rgba(56,189,248,.35);color:#e6f4ff;padding:10px 16px;border-radius:12px;font:500 12.5px Inter,system-ui,sans-serif;opacity:0;pointer-events:none;transition:opacity .2s,transform .2s;max-width:88vw;text-align:center}',
    '#pxp-toast.on{opacity:1;transform:translateX(-50%) translateY(0)}',
    '.pxp-btn{border:1px solid rgba(56,189,248,.35);background:rgba(56,189,248,.12);color:#cdefff;border-radius:9px;padding:8px 14px;font:600 12px Inter,system-ui;cursor:pointer}',
    '.pxp-btn.ghost{background:transparent;border-color:rgba(255,255,255,.14);color:#93a4bf}'
  ].join('');

  function tok() {
    for (var i = 0; i < TKEYS.length; i++) {
      try { var v = localStorage.getItem(TKEYS[i]); if (v) { return v; } } catch (e) {}
    }
    return '';
  }
  function hdr() {
    var h = { 'Accept': 'application/json' };
    var t = tok();
    if (t) { h['Authorization'] = 'Bearer ' + t; }
    return h;
  }
  function getJSON(url) {
    return fetch(url, { headers: hdr(), cache: 'no-store' }).then(function (r) {
      if (r.status === 401) { var a = new Error('auth'); a.code = 'AUTH'; throw a; }
      if (!r.ok) { var b = new Error('http'); b.code = 'HTTP'; b.status = r.status; throw b; }
      return r.json();
    });
  }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function copy(text) {
    var s = String(text || '');
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) { navigator.clipboard.writeText(s); return true; }
    } catch (e) {}
    try {
      var ta = document.createElement('textarea');
      ta.value = s; ta.style.position = 'fixed'; ta.style.opacity = '0';
      document.body.appendChild(ta); ta.select(); document.execCommand('copy');
      document.body.removeChild(ta); return true;
    } catch (e2) { return false; }
  }

  /* ---------- shell ---------- */
  var style = document.createElement('style');
  style.id = 'pxp-css';
  style.textContent = CSS;
  document.head.appendChild(style);

  var wrap = document.createElement('div');
  wrap.id = 'pxp-wrap';
  wrap.className = 'pxp-hide';
  wrap.innerHTML =
    '<div id="pxp-box" role="dialog" aria-modal="true" aria-label="PRO X Pro Search">' +
      '<div id="pxp-head">' +
        '<span class="pxp-ic" style="background:rgba(56,189,248,.16);color:#67e8f9">⌘</span>' +
        '<input id="pxp-input" type="text" autocomplete="off" spellcheck="false" placeholder="Device, number, OTP, SMS ya action search karo…" />' +
        '<span id="pxp-badge"></span>' +
      '</div>' +
      '<div id="pxp-list"></div>' +
      '<div id="pxp-foot"><span><b>↑↓</b> select</span><span><b>↵</b> open / copy</span><span><b>⌥↵</b> device</span><span><b>esc</b> close</span><span style="margin-left:auto"><b>⌘K</b> toggle</span></div>' +
    '</div>';
  document.body.appendChild(wrap);

  var fab = document.createElement('button');
  fab.id = 'pxp-fab';
  fab.type = 'button';
  fab.innerHTML = '<span style="opacity:.7">⌘K</span> Pro Search';
  document.body.appendChild(fab);

  var toastEl = document.createElement('div');
  toastEl.id = 'pxp-toast';
  document.body.appendChild(toastEl);

  var input = document.getElementById('pxp-input');
  var list = document.getElementById('pxp-list');
  var badge = document.getElementById('pxp-badge');

  var isOpen = false, mode = 'search', q = '', rows = [], sel = 0, loading = false, errMsg = '', timer = null;
  var numbers = [], numbersAt = 0, msgCache = {};

  function showToast(msg) {
    toastEl.textContent = msg;
    toastEl.className = 'on';
    clearTimeout(showToast._t);
    showToast._t = setTimeout(function () { toastEl.className = ''; }, 2000);
  }

  /* ---------- live actions from the real panel ---------- */
  function collectActions() {
    var out = [], seen = {}, roots = [], i;
    var head = document.querySelector('header');
    if (head) { roots.push(head); }
    var btns = document.querySelectorAll('button');
    for (i = 0; i < btns.length; i++) {
      if (/^refresh$/i.test((btns[i].textContent || '').trim())) {
        var p = btns[i].parentElement;
        if (p && p.parentElement) { roots.push(p.parentElement); }
        break;
      }
    }
    roots.forEach(function (root) {
      var els = root.querySelectorAll('button,a,[role="button"],[role="tab"]');
      for (var j = 0; j < els.length; j++) {
        var el = els[j];
        if (el.id === 'pxp-fab' || el.closest('#pxp-wrap')) { continue; }
        var label = (el.getAttribute('aria-label') || el.textContent || '').trim().replace(/\s+/g, ' ');
        if (!label || label.length > 30 || seen[label]) { continue; }
        if (/^log\s*out$/i.test(label)) { continue; }
        seen[label] = 1;
        out.push({ label: label });
      }
    });
    return out;
  }
  function clickLabel(label) {
    var els = document.querySelectorAll('button,a,[role="button"],[role="tab"],[role="option"]');
    for (var i = 0; i < els.length; i++) {
      var el = els[i];
      if (el.closest('#pxp-wrap') || el.id === 'pxp-fab') { continue; }
      var t = (el.getAttribute('aria-label') || el.textContent || '').trim().replace(/\s+/g, ' ');
      if (t === label) {
        try { el.scrollIntoView({ block: 'nearest' }); } catch (e) {}
        el.click();
        return true;
      }
    }
    showToast('"' + label + '" abhi screen par nahi mila');
    return false;
  }

  /* ---------- data ---------- */
  function loadNumbers(force) {
    if (!force && numbers.length && Date.now() - numbersAt < 60000) { return Promise.resolve(numbers); }
    return getJSON('/api/all-numbers?limit=600').then(function (d) {
      numbers = (d.items || []).map(function (x) {
        return {
          number: String(x.number || ''),
          number91: String(x.number_91 || ''),
          dev: String(x.device_id || ''),
          online: x.online === true || x.online === 'True' || x.online === 'true',
          network: String(x.network || ''),
          verified: x.verified === true || x.verified === 'True',
          slot: String(x.account_slot || '1'),
          sim: String(x.sim_slot || '')
        };
      });
      numbersAt = Date.now();
      return numbers;
    });
  }
  function loadMessages(query) {
    if (msgCache[query]) { return Promise.resolve(msgCache[query]); }
    var url = '/api/all-sms?limit=30&per_device_limit=30&hide_ping=true' +
      (query ? '&q=' + encodeURIComponent(query) : '&otp_only=true');
    return getJSON(url).then(function (d) {
      msgCache[query] = (d.messages || []).map(function (m) {
        return {
          otp: String(m.otp || ''),
          sender: String(m.sender || ''),
          body: String(m.body || '').replace(/\s+/g, ' ').slice(0, 150),
          phone: String(m.device_phone || m.phone_in_sms || ''),
          dev: String(m.device_id || ''),
          slot: String(m.account_slot || '1'),
          net: String(m.network || ''),
          at: String(m.timestamp || ''),
          isOtp: !!m.is_otp,
          online: m.online === true
        };
      });
      return msgCache[query];
    });
  }

  /* ---------- rows ---------- */
  function devicesFromNumbers(query) {
    var seen = {}, out = [];
    numbers.forEach(function (n) {
      if (!n.dev || seen[n.dev]) { return; }
      seen[n.dev] = 1;
      out.push(n);
    });
    var ql = query.toLowerCase();
    if (ql) {
      out = out.filter(function (n) {
        return (n.number + ' ' + n.number91 + ' ' + n.dev + ' ' + n.network).toLowerCase().indexOf(ql) >= 0;
      });
    }
    out.sort(function (a, b) { return (b.online ? 1 : 0) - (a.online ? 1 : 0); });
    return out;
  }

  function buildRows() {
    rows = [];
    if (mode === 'help') {
      rows.push({ sec: 'Keyboard & shortcuts' });
      rows.push({ k: 'info', title: '⌘K / Ctrl+K', sub: 'Pro Search palette kholo / band karo' });
      rows.push({ k: 'info', title: '/', sub: 'Kahin bhi slash dabao → palette' });
      rows.push({ k: 'info', title: '?', sub: 'Ye help' });
      rows.push({ k: 'info', title: '↑ ↓ / Enter', sub: 'Choose karo aur open / copy' });
      rows.push({ k: 'info', title: '⌥ + Enter', sub: 'SMS result se seedha device page' });
      rows.push({ sec: 'Palette me search' });
      rows.push({ k: 'info', title: 'Number ya device id', sub: 'Poore database me device dhundo' });
      rows.push({ k: 'info', title: 'OTP / sender / text', sub: 'Sabhi accounts ke SMS ek jagah' });
      rows.push({ k: 'info', title: 'Action ka naam', sub: 'Jaise "checker", "all sms", "refresh"' });
      return;
    }

    var ql = q.toLowerCase();

    var acts = collectActions().filter(function (a) {
      return !ql || a.label.toLowerCase().indexOf(ql) >= 0;
    });
    if (acts.length) {
      rows.push({ sec: 'Panel actions' });
      acts.slice(0, 10).forEach(function (a) { rows.push({ k: 'action', title: a.label, tag: 'action' }); });
    }
    rows.push({ sec: 'Settings' });
    if ('setup token dashboard token'.indexOf(ql) >= 0 || !ql) {
      rows.push({ k: 'token', title: 'Dashboard token set / clear', sub: 'DASHBOARD_TOKEN save karo (browser me)', tag: 'token' });
    }

    var devs = devicesFromNumbers(q);
    if (devs.length) {
      rows.push({ sec: 'Devices & numbers' });
      devs.slice(0, ql ? 6 : 4).forEach(function (n) {
        rows.push({
          k: 'device',
          title: (n.number91 || n.number || n.dev) + (n.online ? '  ●' : '  ○'),
          sub: 'device ' + n.dev + (n.network ? ' · ' + n.network : '') + (n.sim ? ' · SIM ' + n.sim : ''),
          slot: n.slot,
          dev: n.dev,
          tag: n.verified ? 'verified' : (n.online ? 'online' : '')
        });
      });
    }

    var msgs = msgCache[q] || [];
    if (msgs.length) {
      rows.push({ sec: q ? 'SMS matches — ' + msgs.length : 'Recent OTP (sabhi devices)' });
      msgs.slice(0, q ? 14 : 8).forEach(function (m) {
        rows.push({
          k: m.otp ? 'otp' : 'msg',
          title: (m.otp ? '🔑 ' + m.otp + '  ·  ' : '') + (m.sender || 'SMS'),
          sub: m.body + (m.phone ? ' — ' + m.phone : '') + (m.at ? ' · ' + m.at : ''),
          otp: m.otp,
          slot: m.slot,
          dev: m.dev,
          tag: m.network || ''
        });
      });
    }
    if (errMsg) {
      rows.push({ sec: 'Problem' });
      rows.push({ k: 'token', title: errMsg, sub: 'Token set karke dobara try karo', tag: '!' });
    }
  }

  function flat() { return rows.filter(function (r) { return !r.sec; }); }

  function render() {
    if (mode === 'token') { renderToken(); return; }
    buildRows();
    var f = flat();
    if (sel >= f.length) { sel = f.length ? f.length - 1 : 0; }
    var html = '', idx = 0;
    rows.forEach(function (r) {
      if (r.sec) { html += '<div class="pxp-sec">' + esc(r.sec) + '</div>'; return; }
      var i = idx++;
      var icon = r.k === 'action' ? '⚡' : r.k === 'device' ? '📱' : r.k === 'otp' ? '🔑' : r.k === 'info' ? 'ℹ' : r.k === 'token' ? '⚙' : '✉';
      html += '<div class="pxp-row' + (i === sel ? ' sel' : '') + '" data-i="' + i + '">' +
        '<span class="pxp-ic">' + icon + '</span>' +
        '<div class="pxp-main"><div class="pxp-t">' + esc(r.title) + '</div>' +
        (r.sub ? '<div class="pxp-s">' + esc(r.sub) + '</div>' : '') + '</div>' +
        (r.tag ? '<span class="pxp-tag">' + esc(r.tag) + '</span>' : '') + '</div>';
    });
    if (!f.length) {
      html = '<div class="pxp-empty">' + (loading ? 'Search ho raha hai…' : (q ? 'Kuch nahi mila — number, device id ya OTP text try karo' : 'Type karo ya page par koi action choose karo')) + '</div>';
    }
    list.innerHTML = html;
    badge.textContent = loading ? '…' : String(f.length);
    var selEl = list.querySelector('.pxp-row.sel');
    if (selEl && selEl.scrollIntoView) { try { selEl.scrollIntoView({ block: 'nearest' }); } catch (e) {} }
  }

  function renderToken() {
    var cur = tok();
    list.innerHTML =
      '<div style="padding:16px">' +
        '<div style="font-size:12px;color:#93a4bf;margin-bottom:10px;line-height:1.6">' +
          'Backend ke <b style="color:#cdefff">.env</b> me jo <b style="color:#cdefff">DASHBOARD_TOKEN</b> hai wo yahan daalo. ' +
          'Ye sirf is browser me save hota hai, kahin bhejta nahi.' +
        '</div>' +
        '<input id="pxp-tok" type="password" autocomplete="off" placeholder="Dashboard token…" value="' + esc(cur) + '" ' +
          'style="width:100%;box-sizing:border-box;padding:10px 12px;border-radius:10px;border:1px solid rgba(56,189,248,.3);background:#0a1220;color:#e6edf7;font:13px Inter,system-ui;outline:none" />' +
        '<div style="display:flex;gap:8px;margin-top:12px">' +
          '<button id="pxp-tok-save" type="button" class="pxp-btn">Save</button>' +
          '<button id="pxp-tok-clear" type="button" class="pxp-btn ghost">Clear</button>' +
          '<button id="pxp-tok-back" type="button" class="pxp-btn ghost">Back</button>' +
        '</div>' +
      '</div>';
    var ti = document.getElementById('pxp-tok');
    if (ti) { ti.focus(); }
    document.getElementById('pxp-tok-save').onclick = function () {
      var v = (document.getElementById('pxp-tok').value || '').trim();
      if (!v) { showToast('Token khali hai'); return; }
      try {
        localStorage.setItem('prox_dashboard_token', v);
        localStorage.setItem('prox_v3_tok', v);
      } catch (e) {}
      mode = 'search'; errMsg = ''; numbersAt = 0; msgCache = {}; numbers = [];
      showToast('Token save ho gaya');
      render(); refreshData();
    };
    document.getElementById('pxp-tok-clear').onclick = function () {
      TKEYS.forEach(function (k) { try { localStorage.removeItem(k); } catch (e) {} });
      numbers = []; numbersAt = 0; msgCache = {};
      showToast('Token hata diya');
      renderToken();
    };
    document.getElementById('pxp-tok-back').onclick = function () { mode = 'search'; render(); };
  }

  /* ---------- search ---------- */
  function refreshData() {
    loading = true;
    var query = q;
    var jobs = [];
    jobs.push(loadNumbers(false).catch(function (e) { if (e.code === 'AUTH') { errMsg = 'Token chahiye ya galat hai'; } }));
    jobs.push(loadMessages(query).catch(function (e) {
      if (e.code === 'AUTH') { errMsg = 'Token chahiye ya galat hai'; }
      else { errMsg = 'Backend se baat nahi ho payi'; }
      msgCache[query] = msgCache[query] || [];
    }));
    Promise.all(jobs).then(function () {
      loading = false;
      render();
    });
  }

  /* ---------- open / close / run ---------- */
  function openPalette() {
    if (isOpen) { return; }
    isOpen = true;
    mode = 'search';
    q = '';
    sel = 0;
    errMsg = '';
    input.value = '';
    wrap.className = '';
    render();
    try { input.focus(); } catch (e) {}
    refreshData();
  }
  function close() {
    isOpen = false;
    wrap.className = 'pxp-hide';
  }

  function goDevice(slot, dev) {
    if (!dev) { showToast('Device id nahi mila'); return; }
    location.assign('/' + (slot || '1') + '/device/' + dev);
  }

  function run(alt) {
    var f = flat();
    var r = f[sel];
    if (!r) { return; }
    if (r.k === 'action') { close(); setTimeout(function () { clickLabel(r.title); }, 60); return; }
    if (r.k === 'token') { mode = 'token'; render(); return; }
    if (r.k === 'info') { close(); return; }
    if (r.k === 'device') { close(); goDevice(r.slot, r.dev); return; }
    if (r.k === 'otp' || r.k === 'msg') {
      if (alt || !r.otp) { close(); goDevice(r.slot, r.dev); return; }
      copy(r.otp);
      close();
      showToast('OTP ' + r.otp + ' copy ho gaya');
    }
  }

  function move(d) {
    var n = flat().length;
    if (!n) { return; }
    sel = (sel + d + n) % n;
    render();
  }

  /* ---------- events ---------- */
  input.addEventListener('input', function () {
    q = (input.value || '').trim();
    sel = 0;
    render();
    clearTimeout(timer);
    timer = setTimeout(function () { if (q !== '') { refreshData(); } else { render(); } }, 260);
  });
  input.addEventListener('keydown', function (e) {
    if (e.key === 'ArrowDown') { e.preventDefault(); move(1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); move(-1); }
    else if (e.key === 'Enter') { e.preventDefault(); run(e.altKey); }
    else if (e.key === 'Escape') { e.preventDefault(); close(); }
  });
  list.addEventListener('click', function (e) {
    var row = e.target.closest ? e.target.closest('.pxp-row') : null;
    if (!row) { return; }
    sel = parseInt(row.getAttribute('data-i'), 10) || 0;
    run(false);
  });
  wrap.addEventListener('mousedown', function (e) { if (e.target === wrap) { close(); } });
  fab.addEventListener('click', function () { isOpen ? close() : openPalette(); });

  document.addEventListener('keydown', function (e) {
    var k = e.key;
    if ((e.metaKey || e.ctrlKey) && (k === 'k' || k === 'K')) {
      e.preventDefault(); e.stopPropagation();
      isOpen ? close() : openPalette();
      return;
    }
    if (!isOpen) {
      var t = e.target;
      var typing = t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable);
      if (!typing && k === '/') { e.preventDefault(); openPalette(); return; }
      if (!typing && k === '?') { e.preventDefault(); openPalette(); mode = 'help'; sel = 0; render(); input.blur(); return; }
      return;
    }
    if (k === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); }
  }, true);

  window.addEventListener('online', function () { numbers = []; numbersAt = 0; });
})();

