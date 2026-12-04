/* NUMBERS SECTION — env-configured Firebase number pool + OTP view.
   Additive only: creates its own overlay + launch button, touches nothing
   else on the dashboard. No Telegram bot involved. All data comes from
   /api/numbers/* (env-configured Firebase pool). If the server has no
   Firebase configured, the panel says so honestly and lists nothing.
   Uses window.__proxApi.api() (Bearer token, 401 prompt + retry) exactly
   like the rest of the dashboard. */
(function () {
  'use strict';

  var REFRESH_MS = 20000;
  var timer = null;
  var allNumbers = [];
  var filterText = '';

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  }

  function esc(s) { return String(s === undefined || s === null ? '' : s); }

  function api() { return window.__proxApi; }

  function setMsg(text, isError) {
    var m = document.getElementById('num-msg');
    if (!m) return;
    m.textContent = text || '';
    m.className = 'num-msg' + (isError ? ' error' : '');
  }

  function statusLine() {
    var box = document.getElementById('num-status');
    if (!box) return;
    box.innerHTML = '';
    var dot = el('span', 'num-dot');
    box.appendChild(dot);
    box.appendChild(document.createTextNode('Checking Firebase…'));
    api().api('numbers/status').then(function (data) {
      box.innerHTML = '';
      box.appendChild(el('span', 'num-dot'));
      if (data && data.configured) {
        box.classList.remove('not-configured');
        box.appendChild(document.createTextNode(
          'Firebase connected · ' + (data.db_host || '') + ' · node /' + (data.node || 'prox_numbers') +
          ' · ' + (data.total || 0) + ' numbers'
        ));
      } else {
        box.classList.add('not-configured');
        box.appendChild(document.createTextNode(
          'Firebase not configured — set FIREBASE_DB_URL and FIREBASE_SERVICE_ACCOUNT_JSON ' +
          'on the server (Render → Environment) to use the Numbers pool.'
        ));
      }
    }).catch(function (err) {
      box.innerHTML = '';
      box.classList.add('not-configured');
      box.appendChild(document.createTextNode('Could not reach the Numbers API: ' + (err && err.message ? err.message : err)));
    });
  }

  function renderTable() {
    var tbody = document.getElementById('num-tbody');
    var empty = document.getElementById('num-empty');
    var count = document.getElementById('num-count');
    if (!tbody) return;
    tbody.innerHTML = '';
    var q = filterText.trim();
    var rows = allNumbers.filter(function (it) {
      if (!q) return true;
      return (it.number || '').indexOf(q) !== -1 ||
        (it.last_otp_sender || '').toLowerCase().indexOf(q.toLowerCase()) !== -1;
    });
    count.textContent = rows.length + ' of ' + allNumbers.length + ' numbers';
    empty.style.display = rows.length ? 'none' : 'block';
    rows.forEach(function (it) {
      var tr = el('tr');
      var tdNum = el('td', 'num-number', '+91 ' + it.number);
      tr.appendChild(tdNum);
      var tdStatus = el('td');
      tdStatus.appendChild(el('span', 'num-status-tag', it.status || 'new'));
      tr.appendChild(tdStatus);
      var tdOtp = el('td');
      if (it.last_otp) {
        tdOtp.appendChild(el('span', 'num-otp', it.last_otp));
        if (it.otp_source) tdOtp.appendChild(el('span', 'num-src', it.otp_source === 'firebase' ? 'Firebase' : 'panel SMS'));
      } else {
        tdOtp.appendChild(el('span', 'num-otp none', '—'));
      }
      tr.appendChild(tdOtp);
      var tdSender = el('td', null, it.last_otp_sender || '—');
      if (it.last_otp_at) tdSender.title = it.last_otp_at;
      tr.appendChild(tdSender);
      var tdDel = el('td');
      var del = el('button', 'num-del', '×');
      del.type = 'button';
      del.title = 'Remove from pool';
      del.setAttribute('aria-label', 'Remove ' + it.number);
      del.addEventListener('click', function () { deleteNumber(it.number); });
      tdDel.appendChild(del);
      tr.appendChild(tdDel);
      tbody.appendChild(tr);
    });
  }

  function loadNumbers() {
    return api().api('numbers').then(function (data) {
      if (data && data.configured === false) {
        allNumbers = [];
        renderTable();
        return data;
      }
      allNumbers = (data && data.numbers) || [];
      renderTable();
      return data;
    }).catch(function (err) {
      setMsg('Could not load numbers: ' + (err && err.message ? err.message : err), true);
      throw err;
    });
  }

  function deleteNumber(number) {
    if (!window.confirm('Remove ' + number + ' from the pool?')) return;
    api().api('numbers/' + encodeURIComponent(number), { method: 'DELETE' }).then(function () {
      setMsg('Removed ' + number + '.');
      return loadNumbers();
    }).catch(function (err) {
      setMsg('Delete failed: ' + (err && err.message ? err.message : err), true);
    });
  }

  function uploadNumbers(list, sourceLabel) {
    var nums = (list || []).map(function (x) { return String(x || '').trim(); }).filter(Boolean);
    if (!nums.length) { setMsg('Nothing to upload — no numbers found.', true); return; }
    setMsg('Uploading ' + nums.length + ' numbers…');
    api().api('numbers/upload', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ numbers: nums })
    }).then(function (data) {
      var msg = 'Uploaded from ' + sourceLabel + ': ' + (data.added || 0) + ' added';
      if (data.already_present) msg += ', ' + data.already_present + ' already in pool';
      if (data.invalid && data.invalid.length) msg += ', ' + data.invalid.length + ' invalid skipped';
      setMsg(msg + '.');
      statusLine();
      return loadNumbers();
    }).catch(function (err) {
      setMsg('Upload failed: ' + (err && err.message ? err.message : err), true);
    });
  }

  function downloadTxt() {
    setMsg('Preparing download…');
    api().raw('/api/numbers/export?format=txt').then(function (resp) {
      if (!resp.ok) throw new Error('Download failed (HTTP ' + resp.status + ')');
      return resp.text();
    }).then(function (text) {
      var blob = new Blob([text], { type: 'text/plain' });
      var a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = 'numbers.txt';
      document.body.appendChild(a);
      a.click();
      setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 500);
      setMsg('Downloaded numbers.txt (' + text.split('\n').filter(Boolean).length + ' numbers).');
    }).catch(function (err) {
      setMsg('Download failed: ' + (err && err.message ? err.message : err), true);
    });
  }

  function buildOverlay() {
    if (document.getElementById('numbers-overlay')) return;

    var overlay = el('div');
    overlay.id = 'numbers-overlay';
    var panel = el('div');
    panel.id = 'numbers-panel';

    var close = el('button', 'num-close', '×');
    close.type = 'button';
    close.setAttribute('aria-label', 'Close');
    close.addEventListener('click', closeOverlay);
    panel.appendChild(close);

    panel.appendChild(el('h2', null, 'Numbers'));
    panel.appendChild(el('div', 'num-sub', 'Number pool + latest OTP — from the server-configured Firebase. No bot involved.'));

    var status = el('div', 'num-status');
    status.id = 'num-status';
    panel.appendChild(status);

    var actions = el('div', 'num-actions');
    var refreshBtn = el('button', 'num-btn', 'Refresh');
    refreshBtn.type = 'button';
    refreshBtn.addEventListener('click', function () { statusLine(); loadNumbers(); });
    actions.appendChild(refreshBtn);

    var uploadLabel = el('label', 'num-btn num-file-label', 'Upload TXT');
    var fileInput = document.createElement('input');
    fileInput.type = 'file';
    fileInput.accept = '.txt,text/plain';
    fileInput.style.display = 'none';
    fileInput.addEventListener('change', function () {
      var f = fileInput.files && fileInput.files[0];
      if (!f) return;
      var reader = new FileReader();
      reader.onload = function () { uploadNumbers(String(reader.result || '').split(/\r?\n/), 'TXT file'); };
      reader.onerror = function () { setMsg('Could not read the file.', true); };
      reader.readAsText(f);
      fileInput.value = '';
    });
    uploadLabel.appendChild(fileInput);
    actions.appendChild(uploadLabel);

    var dlBtn = el('button', 'num-btn', 'Download TXT');
    dlBtn.type = 'button';
    dlBtn.addEventListener('click', downloadTxt);
    actions.appendChild(dlBtn);

    var addBtn = el('button', 'num-btn primary', 'Add pasted numbers');
    addBtn.type = 'button';
    addBtn.addEventListener('click', function () {
      var ta = document.getElementById('num-paste');
      uploadNumbers((ta.value || '').split(/\r?\n/), 'pasted text');
      ta.value = '';
    });
    actions.appendChild(addBtn);
    panel.appendChild(actions);

    var paste = document.createElement('textarea');
    paste.id = 'num-paste';
    paste.className = 'num-paste';
    paste.placeholder = 'Paste numbers here — one per line (or comma-separated) — then “Add pasted numbers”.';
    panel.appendChild(paste);

    var search = document.createElement('input');
    search.id = 'num-search';
    search.className = 'num-search';
    search.type = 'search';
    search.placeholder = 'Search number or sender…';
    search.addEventListener('input', function () { filterText = search.value || ''; renderTable(); });
    panel.appendChild(search);

    var count = el('div', 'num-count', '');
    count.id = 'num-count';
    panel.appendChild(count);

    var table = el('table', 'num-table');
    var thead = document.createElement('thead');
    var hr = el('tr');
    ['Number', 'Status', 'Latest OTP', 'Sender', ''].forEach(function (h) {
      hr.appendChild(el('th', null, h));
    });
    thead.appendChild(hr);
    table.appendChild(thead);
    var tbody = document.createElement('tbody');
    tbody.id = 'num-tbody';
    table.appendChild(tbody);
    panel.appendChild(table);

    var empty = el('div', 'num-empty', 'No numbers in the pool yet. Upload a TXT file or paste numbers above.');
    empty.id = 'num-empty';
    panel.appendChild(empty);

    var msg = el('div', 'num-msg', '');
    msg.id = 'num-msg';
    panel.appendChild(msg);

    overlay.appendChild(panel);
    overlay.addEventListener('click', function (e) { if (e.target === overlay) closeOverlay(); });
    document.body.appendChild(overlay);
  }

  function openOverlay() {
    buildOverlay();
    document.getElementById('numbers-overlay').classList.add('open');
    setMsg('');
    statusLine();
    loadNumbers();
    if (timer) clearInterval(timer);
    timer = setInterval(function () {
      var ov = document.getElementById('numbers-overlay');
      if (ov && ov.classList.contains('open')) { loadNumbers(); }
    }, REFRESH_MS);
  }

  function closeOverlay() {
    var ov = document.getElementById('numbers-overlay');
    if (ov) ov.classList.remove('open');
    if (timer) { clearInterval(timer); timer = null; }
  }

  function init() {
    if (document.getElementById('numbers-launch')) return;
    var btn = el('button', null, 'Numbers');
    btn.id = 'numbers-launch';
    btn.type = 'button';
    btn.addEventListener('click', openOverlay);
    document.body.appendChild(btn);
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') closeOverlay();
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
