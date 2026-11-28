
/* PRO X API client — the SINGLE place for all server communication.
   ------------------------------------------------------------------
   Every fetch the dashboard makes goes through this file. UI files
   (01–05) must never call fetch('/api/...') or Firebase REST directly;
   they call window.__proxApi.<name>(...) instead.

   What lives here:
   - Token storage (localStorage keys prox_dashboard_token / prox_v3_tok),
     the Bearer auth header, the token prompt + verify flow.
   - raw()/rawNoAuth(): low-level fetch with / without the auth header.
   - api(): the generic wrapper (tries /api/, page-relative and
     directory-relative URLs; prompts for a token once on 401 and retries).
   - One named function per backend endpoint (all return the raw Response,
     exactly like fetch, unless noted). Behaviour is preserved from the
     call sites they replace — including the two no-auth quirks, which are
     marked QUIRK below and must not be "fixed" silently.
   - Firebase REST helpers (firebaseGet/Put/Delete, firebaseFetch,
     firebaseGetUrl/firebasePutUrl): the browser talks to Firebase
     directly; these replicate the exact logic that used to live in 01/02/03.

   Load order: this file MUST load before 01–05 (it is first in
   scripts/build_frontend.py). It depends on nothing but fetch/localStorage.
*/
(function () {
  'use strict';

  /* ---------------- token ---------------- */

  function getToken() {
    try {
      return localStorage.getItem('prox_dashboard_token') || localStorage.getItem('prox_v3_tok') || '';
    } catch (e) {
      return '';
    }
  }

  function setToken(token) {
    try {
      localStorage.setItem('prox_dashboard_token', token);
      localStorage.setItem('prox_v3_tok', token);
    } catch (e) {}
  }

  function clearToken() {
    try {
      localStorage.removeItem('prox_dashboard_token');
      localStorage.removeItem('prox_v3_tok');
    } catch (e) {}
  }

  /* Normalize a Firebase Realtime Database URL to "https://<host>".
     THE shared normalizer — every caller that sends accounts to the
     server (01 handleConnectAll, 04 sync, the Bulk modal via parseInputUrls
     which does the same) must use this instead of raw localStorage values,
     so one malformed URL can never poison a whole sync. Returns the
     normalized URL or "" when the value is not a Firebase RTDB URL. */
  function normalizeFirebaseUrl(raw) {
    var u = String(raw || '').trim();
    if (!u) return '';
    if (!/^https?:\/\//i.test(u)) u = 'https://' + u;
    if (/^http:\/\//i.test(u)) u = 'https://' + u.slice(7);
    try {
      var parsed = new URL(u);
      var host = parsed.hostname.toLowerCase();
      if (!/(?:firebaseio\.com|firebasedatabase\.app)$/i.test(host)) return '';
      return 'https://' + host;
    } catch (e) {
      return '';
    }
  }

  /* Pick up ?key= from the URL once (no login wall): save it to
     localStorage so all token-gated calls work, then strip it from the
     address bar so the token does not linger in the URL. */
  (function pickupTokenFromUrl() {
    try {
      var q = new URLSearchParams(window.location.search || '');
      var k = (q.get('key') || '').trim();
      if (k) {
        setToken(k);
        q.delete('key');
        var rest = q.toString();
        var clean = window.location.pathname + (rest ? '?' + rest : '') + (window.location.hash || '');
        window.history.replaceState(null, '', clean);
      }
    } catch (e) {}
  })();

  function dashboardToken(forcePrompt) {
    var token = getToken();
    if (!token && forcePrompt) {
      token = (window.prompt('Enter PRO X Dashboard Token (DASHBOARD_TOKEN)') || '').trim();
      if (token) setToken(token);
    }
    return token;
  }

  /* Auth header builder (was _proxAuthHdr in 02/03/04). The stored token
     always wins over an Authorization header passed in `extra`. */
  function authHeaders(extra) {
    try {
      var tk = getToken();
      return tk ? Object.assign({}, extra, { Authorization: 'Bearer ' + tk }) : (extra || {});
    } catch (e) {
      return extra || {};
    }
  }

  /* Small toast for immediate token feedback (no page reload needed). */
  function proxToast(msg, ok) {
    try {
      var el = document.getElementById('prox-token-toast');
      if (!el) {
        el = document.createElement('div');
        el.id = 'prox-token-toast';
        el.style.cssText = 'position:fixed;left:50%;bottom:24px;transform:translateX(-50%);z-index:9999;padding:10px 16px;border-radius:10px;font-size:13px;font-weight:700;color:#fff;box-shadow:0 8px 30px rgba(0,0,0,.5)';
        document.body.append(el);
      }
      el.style.background = ok ? '#15803d' : '#b91c1c';
      el.textContent = msg;
      el.style.display = 'block';
      clearTimeout(el.__t);
      el.__t = setTimeout(function () { el.style.display = 'none'; }, 4000);
    } catch (e) {}
  }

  /* /api/stats is protected: 200 means the token works, 401 means it does not. */
  async function verifyDashboardToken(token) {
    try {
      var r = await fetch('/api/stats', { headers: { Accept: 'application/json', Authorization: 'Bearer ' + token } });
      return r.ok;
    } catch (e) {
      return false;
    }
  }

  /* Prompt for a token, verify it immediately, and report success/failure.
     A wrong token is cleared again so a stale token never lingers. */
  async function promptDashboardToken() {
    var token = (window.prompt('Enter PRO X Dashboard Token (DASHBOARD_TOKEN)') || '').trim();
    if (!token) return '';
    setToken(token);
    var ok = await verifyDashboardToken(token);
    if (ok) {
      proxToast('Dashboard token accepted ✓', true);
      return token;
    }
    clearToken();
    proxToast('Token not accepted — check the token and try again.', false);
    return '';
  }

  /* ---------------- generic API wrapper (was api() in 03) ---------------- */

  function apiCandidates(path) {
    var current = String(location.pathname || '/');
    var page = current.replace(/\/+$/, '');
    var slash = current.lastIndexOf('/');
    var directory = slash >= 0 ? current.slice(0, slash + 1) : '/';
    return ['/api/' + path, page && page !== '/' ? page + '/api/' + path : null, (directory || '/') + 'api/' + path].filter(Boolean);
  }

  async function api(path, init, _retried) {
    init = init || {};
    var last = 'No API route responded';
    var urls = apiCandidates(path);
    for (var i = 0; i < urls.length; i++) {
      var url = urls[i];
      try {
        var token = dashboardToken();
        var headers = Object.assign({ Accept: 'application/json' }, token ? { Authorization: 'Bearer ' + token } : {}, init.headers || {});
        var response = await fetch(url, Object.assign({}, init, { headers: headers }));
        var rawText = await response.text();
        var data = {};
        try {
          data = rawText ? JSON.parse(rawText) : {};
        } catch (e) {
          data = { detail: rawText.slice(0, 300) };
        }
        if (response.ok) return data;
        /* 401: no (or wrong) token. Ask once, verify immediately, and retry
           the same call — success/failure is shown at once, no reload needed. */
        if (response.status === 401 && !_retried) {
          var fresh = await promptDashboardToken();
          if (fresh) return api(path, init, true);
          throw new Error('Dashboard token was not accepted (401). Check the token and try again.');
        }
        last = url + ' · HTTP ' + response.status + ' · ' + (data.detail || rawText || 'Request failed');
        if ([400, 404, 405].indexOf(response.status) === -1) break;
      } catch (error) {
        last = error.message || String(error);
      }
    }
    throw new Error(last);
  }

  /* ---------------- low-level fetch ---------------- */

  /* fetch() with the dashboard Bearer token merged UNDER the caller's
     headers (caller's own headers win, except Authorization, which the
     stored token always overrides — same rule as the old _proxAuthHdr). */
  function raw(path, init) {
    init = init || {};
    var headers = authHeaders(init.headers || {});
    var merged = {};
    for (var k in init) merged[k] = init[k];
    merged.headers = headers;
    return fetch(path, merged);
  }

  /* Plain fetch() with exactly the init given — no header is added.
     Used only where the original call site deliberately sent no auth
     (bootstrap, verified-numbers sync) or built its own Authorization. */
  function rawNoAuth(path, init) {
    return fetch(path, init || {});
  }

  function jsonHeaders(extra) {
    var h = { 'Content-Type': 'application/json' };
    if (extra) for (var k in extra) h[k] = extra[k];
    return h;
  }

  /* ---------------- named endpoints (all return the raw Response) ---------------- */
  /* Auth column: "token" = Bearer token is attached when one is saved;
     "none" = the call is sent exactly as written (see QUIRK notes). */

  /* GET /api/health — public. Server liveness + NexChecker counts. */
  function getHealth() {
    return raw('/api/health', { headers: { Accept: 'application/json' } });
  }

  /* GET /api/services — public. 25 NexChecker service labels + platforms. */
  function getServices() {
    return raw('/api/services', { headers: { Accept: 'application/json' } });
  }

  /* GET /api/nex/platforms — token. Platforms with live/needs_setup status. */
  function nexPlatforms() {
    return raw('/api/nex/platforms', { headers: { Accept: 'application/json' } });
  }

  /* POST /api/check {service, number, force?} — token. Single number check.
     `force` is only included when the caller passes it (the manual tab does
     not send it; the auto checker sends force:true/false). */
  function checkNumber(service, number, force) {
    var body = { service: service, number: number };
    if (force !== undefined) body.force = !!force;
    return raw('/api/check', {
      method: 'POST',
      headers: jsonHeaders({ Accept: 'application/json' }),
      body: JSON.stringify(body)
    });
  }

  /* POST /api/check/bulk {service, numbers} — token. Queue a bulk check.
     (Used by the retired v3 UI; the kept UI checks per-device instead.) */
  function bulkCheck(service, numbers) {
    return raw('/api/check/bulk', {
      method: 'POST',
      headers: jsonHeaders({ Accept: 'application/json' }),
      body: JSON.stringify({ service: service, numbers: numbers })
    });
  }

  /* POST /api/nex/check {platform|service, phone|number} — token. */
  function nexCheck(platform, number) {
    return raw('/api/nex/check', {
      method: 'POST',
      headers: jsonHeaders({ Accept: 'application/json' }),
      body: JSON.stringify({ platform: platform, service: platform, phone: number, number: number })
    });
  }

  /* POST /api/nex/check-all {phone|number, timeout?} — token. */
  function nexCheckAll(number, timeout) {
    var body = { phone: number, number: number };
    if (timeout !== undefined) body.timeout = timeout;
    return raw('/api/nex/check-all', {
      method: 'POST',
      headers: jsonHeaders({ Accept: 'application/json' }),
      body: JSON.stringify(body)
    });
  }

  /* GET /api/checker/saved — public. Permanently saved check results. */
  function getCheckerSaved() {
    return raw('/api/checker/saved', { headers: { Accept: 'application/json' } });
  }

  /* GET /api/stats — token. Dashboard stats; also the token probe. */
  function getStats() {
    return raw('/api/stats', { headers: { Accept: 'application/json' } });
  }

  /* GET /api/all-sms?otp_only=true&limit=50&per_device_limit=50&hide_ping=true
     — token (when saved). OTP overlay feed. */
  function getAllSmsOtp() {
    var tk = getToken();
    return rawNoAuth('/api/all-sms?otp_only=true&limit=50&per_device_limit=50&hide_ping=true', {
      headers: tk ? { Authorization: 'Bearer ' + tk } : {}
    });
  }

  /* GET /api/all-sms — token. Full server SMS feed. */
  function getAllSms(query) {
    var path = '/api/all-sms' + (query ? (query.charAt(0) === '?' ? query : '?' + query) : '');
    return raw(path, { headers: { Accept: 'application/json' } });
  }

  /* GET /api/all-numbers — token. All numbers known to the server. */
  function getAllNumbers(query) {
    var path = '/api/all-numbers' + (query ? (query.charAt(0) === '?' ? query : '?' + query) : '');
    return raw(path, { headers: { Accept: 'application/json' } });
  }

  /* GET /api/v3/accounts/favorites — token. Starred accounts from server. */
  function listFavorites() {
    var tk = getToken();
    return rawNoAuth('/api/v3/accounts/favorites', {
      headers: Object.assign({ Accept: 'application/json' }, tk ? { Authorization: 'Bearer ' + tk } : {})
    });
  }

  /* POST /api/v3/accounts/favorites/toggle {url} — token. Star/unstar. */
  function toggleFavorite(url) {
    var tk = getToken();
    return rawNoAuth('/api/v3/accounts/favorites/toggle', {
      method: 'POST',
      headers: Object.assign({ 'Content-Type': 'application/json' }, tk ? { Authorization: 'Bearer ' + tk } : {}),
      body: JSON.stringify({ url: url })
    });
  }

  /* GET /api/v3/providers/blocked — token. Globally blocked senders. */
  function getBlockedProviders() {
    var tk = getToken();
    return rawNoAuth('/api/v3/providers/blocked', {
      headers: tk ? { Authorization: 'Bearer ' + tk } : {}
    });
  }

  /* POST /api/v3/providers/blocked {sender} — token. Block a sender. */
  function blockProvider(sender) {
    var tk = getToken();
    return rawNoAuth('/api/v3/providers/blocked', {
      method: 'POST',
      headers: Object.assign({ 'Content-Type': 'application/json' }, tk ? { Authorization: 'Bearer ' + tk } : {}),
      body: JSON.stringify({ sender: sender })
    });
  }

  /* GET /api/v3/fleet/delta?since=&limit= — token. Live device/message delta. */
  function getFleetDelta(since, limit) {
    var tk = getToken();
    return rawNoAuth('/api/v3/fleet/delta?since=' + since + '&limit=' + limit, {
      headers: tk ? { Authorization: 'Bearer ' + tk } : {}
    });
  }

  /* POST /api/telegram/sms — token (QUIRK: the original call site read ONLY
     prox_dashboard_token, not prox_v3_tok — preserved exactly here). */
  function sendTelegramSms(payload) {
    var tk = '';
    try {
      tk = localStorage.getItem('prox_dashboard_token') || '';
    } catch (e) {}
    return rawNoAuth('/api/telegram/sms', {
      method: 'POST',
      headers: Object.assign({ 'Content-Type': 'application/json' }, tk ? { Authorization: 'Bearer ' + tk } : {}),
      body: JSON.stringify(payload)
    });
  }

  /* GET /api/telegram/status — token. Telegram bot/config status. */
  function getTelegramStatus() {
    return raw('/api/telegram/status', { headers: { Accept: 'application/json' } });
  }

  /* GET /api/devices/verified-numbers — token. Server-known verified numbers. */
  function getVerifiedNumbers() {
    return raw('/api/devices/verified-numbers', { headers: { Accept: 'application/json' } });
  }

  /* POST /api/devices/verified-numbers/sync {items} — QUIRK: the original
     call sent NO auth headers at all — preserved exactly here. */
  function syncVerifiedNumbers(items) {
    return rawNoAuth('/api/devices/verified-numbers/sync', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items: items })
    });
  }

  /* POST /api/devices/ping-dispatched {keys} — token. */
  function pingDispatched(keys) {
    return raw('/api/devices/ping-dispatched', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ keys: keys })
    });
  }

  /* GET /api/firebase/bootstrap — QUIRK: the original call sent NO auth
     header although the endpoint requires the dashboard token, so it
     always answered 401 and the hydration silently did nothing. Preserved
     exactly here (do not "fix" by adding auth without deciding it is a
     behaviour change). */
  function bootstrapFirebaseAccounts() {
    return rawNoAuth('/api/firebase/bootstrap', { headers: { Accept: 'application/json' } });
  }

  /* GET /api/firebase/accounts — token. Server-registered accounts. */
  function listFirebaseAccounts() {
    return raw('/api/firebase/accounts', { headers: { Accept: 'application/json' } });
  }

  /* POST /api/firebase/accounts {database_url, auth_key} — token. */
  function registerFirebaseAccount(databaseUrl, authKey) {
    return raw('/api/firebase/accounts', {
      method: 'POST',
      headers: jsonHeaders({ Accept: 'application/json' }),
      body: JSON.stringify({ database_url: databaseUrl, auth_key: authKey })
    });
  }

  /* PUT /api/firebase/accounts/sync {accounts:[{database_url, auth_key}]}
     — token. Falls back to POST /api/v1/accounts/bulk on a non-OK answer.
     (Moved verbatim from 04-firebase-backend-sync.js.)
     Defence in depth: accounts are normalized here (shared normalizer)
     before sending, so a malformed URL from any caller is dropped locally
     instead of failing the whole sync server-side. If nothing valid
     remains, a synthetic 422 response is returned so callers show the
     real error instead of silently doing nothing. */
  async function syncFirebaseAccounts(accounts) {
    var clean = [];
    var seen = new Set();
    if (Array.isArray(accounts)) {
      for (var i = 0; i < accounts.length; i++) {
        var x = accounts[i];
        if (!x || !x.database_url) continue;
        var normUrl = normalizeFirebaseUrl(x.database_url);
        if (!normUrl || seen.has(normUrl)) continue;
        seen.add(normUrl);
        clean.push({ database_url: normUrl, auth_key: String(x.auth_key || '123').trim() || '123' });
      }
    }
    if (clean.length === 0) {
      var skipped = (Array.isArray(accounts) ? accounts : []).map(function (a) {
        return { url: String((a && a.database_url) || '').slice(0, 200), reason: 'not a valid Firebase Realtime Database URL' };
      });
      return { ok: false, status: 422, json: async function () { return { ok: false, synced: 0, skipped: skipped }; } };
    }
    var accounts = clean;
    var headers = jsonHeaders({ Accept: 'application/json' });
    var token = getToken();
    if (token) headers.Authorization = 'Bearer ' + token;
    try {
      var response = await fetch('/api/firebase/accounts/sync', {
        method: 'PUT',
        headers: headers,
        body: JSON.stringify({ accounts: accounts })
      });
      if (!response.ok && accounts.length > 0) {
        /* Fallback: POST /api/v1/accounts/bulk takes {urls, auth_key} — one
           shared key for all URLs. (The primary PUT path above keeps
           per-account keys, so this is best-effort for older servers.
           Sending {accounts:[{url, key}]} here used to fail validation
           with 422 and the accounts never registered.) */
        response = await fetch('/api/v1/accounts/bulk', {
          method: 'POST',
          headers: authHeaders(jsonHeaders({ Accept: 'application/json' })),
          body: JSON.stringify({
            urls: accounts.map(function (c) { return c.database_url; }),
            auth_key: (accounts[0] && accounts[0].auth_key) ? accounts[0].auth_key : '123'
          })
        });
      }
      if (response.ok) {
        var result = await response.json();
        console.info('PRO X Firebase accounts synced:', result.synced !== undefined ? result.synced : (result.added !== undefined ? result.added : accounts.length));
      }
      return response;
    } catch (error) {
      // Re-thrown so the caller (04) logs the warning once, as before.
      throw error;
    }
  }

  /* PUT /api/firebase/favorites/sync {device_ids} — token. */
  async function syncFavorites(deviceIds) {
    var headers = jsonHeaders({ Accept: 'application/json' });
    var token = getToken();
    if (token) headers.Authorization = 'Bearer ' + token;
    try {
      return await fetch('/api/firebase/favorites/sync', {
        method: 'PUT',
        headers: headers,
        body: JSON.stringify({ device_ids: Array.isArray(deviceIds) ? deviceIds : [] })
      });
    } catch (error) {
      // Re-thrown so the caller (04) logs the warning once, as before.
      throw error;
    }
  }

  /* GET /api/firebase/worker-status — token. Server Firebase worker state. */
  function workerStatus() {
    return raw('/api/firebase/worker-status', { headers: { Accept: 'application/json' } });
  }

  /* POST /api/v1/firebase/probe {items} — token. "Test & Scan URLs". */
  function probeFirebase(items) {
    return raw('/api/v1/firebase/probe', {
      method: 'POST',
      headers: jsonHeaders({ Accept: 'application/json' }),
      body: JSON.stringify({ items: items })
    });
  }

  /* POST /api/v1/accounts/bulk {urls, auth_key} — token. Bulk Connect save.
     Accepts an optional AbortSignal (the modal uses a 6 s timeout). */
  function bulkAccounts(urls, authKey, signal) {
    var init = {
      method: 'POST',
      headers: jsonHeaders({ Accept: 'application/json' }),
      body: JSON.stringify({ urls: urls, auth_key: authKey })
    };
    if (signal) init.signal = signal;
    return raw('/api/v1/accounts/bulk', init);
  }

  /* POST /api/v1/firebase/upload — token. Cloud JSON upload to Firebase. */
  function uploadFirebase(payload) {
    return raw('/api/v1/firebase/upload', {
      method: 'POST',
      headers: jsonHeaders({ Accept: 'application/json' }),
      body: JSON.stringify(payload)
    });
  }

  /* ---------------- Firebase REST (browser talks to Firebase directly) ---------------- */
  /* These replicate, line for line in behaviour, the yn()/Zp()/Gp() helpers
     that used to live in 01 and the inline fetches in 02/03. */

  function stripAuthParam(url) {
    try {
      var u = new URL(url);
      u.searchParams.delete('auth');
      return u.toString();
    } catch (e) {
      return url;
    }
  }

  /* GET a Firebase node, with the auth key, retrying once WITHOUT the key on
     401/403 (same headers both times — replicates 02's scanFirebaseDevices). */
  async function firebaseFetch(url, opts) {
    opts = opts || {};
    var headers = authHeaders({ Accept: 'application/json' });
    var response = await fetch(url, { headers: headers, signal: opts.signal });
    if (response.status === 401 || response.status === 403) {
      response = await fetch(stripAuthParam(url), { headers: headers, signal: opts.signal });
    }
    return response;
  }

  /* GET {baseUrl}/{node}.json?auth={key} (+ extra query params).
     Replicates yn() from 01 exactly: 7.5 s timeout, retry without the key
     on 401/403, 404 returns null, PERMISSION_DENIED message on 401/403. */
  async function firebaseGet(baseUrl, key, node, extraParams) {
    var S = String(baseUrl || '').trim().replace(/\/$/, '');
    if (S.indexOf('http') !== 0) S = 'https://' + S;
    if (S.indexOf('firebaseio.com') === -1 && S.indexOf('firebasedatabase.app') === -1) {
      throw new Error('Invalid Firebase URL. Must contain firebaseio.com or firebasedatabase.app');
    }
    var params = { auth: String(key || '').trim() };
    if (extraParams) for (var k in extraParams) params[k] = extraParams[k];
    var qs = new URLSearchParams(params).toString();
    var url = S + '/' + node + '.json?' + qs;
    var p;
    try {
      var ctrl = new AbortController();
      var timer = setTimeout(function () { ctrl.abort(); }, 7500);
      p = await fetch(url, { method: 'GET', headers: { Accept: 'application/json' }, signal: ctrl.signal });
      clearTimeout(timer);
      if ((p.status === 401 || p.status === 403) && key && String(key).trim()) {
        var noAuthQs = new URLSearchParams(extraParams || {}).toString();
        var noAuthUrl = noAuthQs ? S + '/' + node + '.json?' + noAuthQs : S + '/' + node + '.json';
        var ctrl2 = new AbortController();
        var timer2 = setTimeout(function () { ctrl2.abort(); }, 7500);
        var p2 = await fetch(noAuthUrl, { method: 'GET', headers: { Accept: 'application/json' }, signal: ctrl2.signal });
        clearTimeout(timer2);
        if (p2.ok || p2.status === 404) p = p2;
      }
    } catch (netErr) {
      if (netErr.name === 'AbortError') throw new Error('Request timed out. Check your Firebase URL.');
      throw new Error('Network error: ' + netErr.message + '. Make sure the app is hosted on a server (not opened as a local file).');
    }
    if (!p.ok) {
      var h = '';
      try { h = await p.text(); } catch (e) {}
      var o;
      if (p.status === 401 || p.status === 403) {
        o = 'PERMISSION_DENIED: Firebase rejected your key. Use Database Secret key from Firebase Console → Project Settings → Service Accounts → Database Secrets.';
      } else if (p.status === 404) {
        return null;
      } else {
        o = 'HTTP ' + p.status + ': ' + h.slice(0, 300);
      }
      throw new Error(o);
    }
    return p.json();
  }

  /* PUT {baseUrl}/{node}.json?auth={key} — replicates Zp() from 01. */
  async function firebasePut(baseUrl, key, node, data) {
    var S = String(baseUrl || '').replace(/\/$/, '');
    var f = await fetch(S + '/' + node + '.json?auth=' + key, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data)
    });
    if (!f.ok) throw (f.status === 401 || f.status === 403) ? new Error('PERMISSION_DENIED: Cannot write to Firebase. Use Database Secret key, not API key.') : new Error('HTTP ' + f.status);
    return f.json();
  }

  /* DELETE {baseUrl}/{node}.json?auth={key} — replicates Gp() from 01. */
  async function firebaseDelete(baseUrl, key, node) {
    var d = String(baseUrl || '').replace(/\/$/, '');
    var S = await fetch(d + '/' + node + '.json?auth=' + key, { method: 'DELETE' });
    if (!S.ok && S.status === 403) throw new Error('PERMISSION_DENIED');
  }

  /* Plain fetch of a full Firebase REST URL (used by the Ping flow in 03,
     where the URL already carries ?auth=). No headers are added. */
  function firebaseGetUrl(url, init) {
    return fetch(url, init || {});
  }

  /* Plain fetch PUT of a full Firebase REST URL (Ping sendSms command). */
  function firebasePutUrl(url, body) {
    return fetch(url, {
      method: 'PUT',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify(body)
    });
  }

  /* ---------------- public API ---------------- */

  window.__proxApi = {
    /* token */
    getToken: getToken,
    setToken: setToken,
    clearToken: clearToken,
    dashboardToken: dashboardToken,
    verifyDashboardToken: verifyDashboardToken,
    promptDashboardToken: promptDashboardToken,
    proxToast: proxToast,
    authHeaders: authHeaders,
    normalizeFirebaseUrl: normalizeFirebaseUrl,
    /* generic */
    api: api,
    apiCandidates: apiCandidates,
    raw: raw,
    rawNoAuth: rawNoAuth,
    /* named endpoints (return the raw Response) */
    getHealth: getHealth,
    getServices: getServices,
    nexPlatforms: nexPlatforms,
    checkNumber: checkNumber,
    bulkCheck: bulkCheck,
    nexCheck: nexCheck,
    nexCheckAll: nexCheckAll,
    getCheckerSaved: getCheckerSaved,
    getStats: getStats,
    getAllSmsOtp: getAllSmsOtp,
    getAllSms: getAllSms,
    getAllNumbers: getAllNumbers,
    listFavorites: listFavorites,
    toggleFavorite: toggleFavorite,
    getBlockedProviders: getBlockedProviders,
    blockProvider: blockProvider,
    getFleetDelta: getFleetDelta,
    sendTelegramSms: sendTelegramSms,
    getTelegramStatus: getTelegramStatus,
    getVerifiedNumbers: getVerifiedNumbers,
    syncVerifiedNumbers: syncVerifiedNumbers,
    pingDispatched: pingDispatched,
    bootstrapFirebaseAccounts: bootstrapFirebaseAccounts,
    listFirebaseAccounts: listFirebaseAccounts,
    registerFirebaseAccount: registerFirebaseAccount,
    syncFirebaseAccounts: syncFirebaseAccounts,
    syncFavorites: syncFavorites,
    workerStatus: workerStatus,
    probeFirebase: probeFirebase,
    bulkAccounts: bulkAccounts,
    uploadFirebase: uploadFirebase,
    /* Firebase REST */
    firebaseFetch: firebaseFetch,
    firebaseGet: firebaseGet,
    firebasePut: firebasePut,
    firebaseDelete: firebaseDelete,
    firebaseGetUrl: firebaseGetUrl,
    firebasePutUrl: firebasePutUrl
  };
})();
