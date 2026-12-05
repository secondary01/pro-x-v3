/* Sync the website's saved Firebase accounts to the server-side worker & Developer API.
   Automatically syncs without blocking prompts so /api/all-numbers and /api/all-sms always work.
   All server calls go through window.__proxApi (00-api-client.js); this file only
   normalizes URLs, listens for account events, and syncs on load.
   AUTH REMOVED by explicit user decision (2026-12-05): the panel is public,
   sync needs no dashboard token. (The Firebase per-account `auth_key`,
   default "123", is a Firebase database secret, NOT the dashboard token
   — it is kept.) */
(() => {

  /* Shared normalizer from 00-api-client.js (single source of truth);
     local copy kept only as a fallback if 00 failed to load. */
  const normalizeFirebaseUrl = (window.__proxApi && window.__proxApi.normalizeFirebaseUrl) || ((raw) => {
    let u = String(raw || "").trim();
    if (!u) return "";
    if (!/^https?:\/\//i.test(u)) u = "https://" + u;
    if (/^http:\/\//i.test(u)) u = "https://" + u.slice(7);
    try {
      const parsed = new URL(u);
      const host = parsed.hostname.toLowerCase();
      if (!/(?:firebaseio\.com|firebasedatabase\.app)$/i.test(host)) return "";
      return "https://" + host;
    } catch {
      return "";
    }
  });

  /* Sync-loop guard (HAR 2026-12-06: the dashboard PUT
     /api/firebase/accounts/sync ~16x in 90s — the hydration effect
     re-dispatches prox:firebase-accounts-updated and every dispatch
     re-synced the full 965-account list, saturating the single-worker
     Render server and slowing every other call). Sync ONLY when the
     account list actually changed (order-insensitive signature) and at
     most once per SYNC_MIN_INTERVAL_MS; a change inside the throttle
     window is coalesced into one deferred sync so it still lands. */
  const SYNC_MIN_INTERVAL_MS = 3 * 60 * 1000;
  let lastSyncedSig = "";
  let lastSyncAt = 0;
  let pendingTimer = null;
  let pendingClean = null;

  const doSyncAccounts = async (clean) => {
    const toast = window.__proxApi && window.__proxApi.proxToast;
    const api = window.__proxApi || {};
    try {
      if (typeof api.syncFirebaseAccountsBatched === "function") {
        const result = await api.syncFirebaseAccountsBatched(clean, (p) => {
          console.info(`PRO X Firebase sync: batch ${p.batch}/${p.batches} done — ${p.done}/${p.total} accounts (${p.synced} synced)`);
        });
        if (result && result.ok) {
          const serverTxt = (result.server_total !== null && result.server_total !== undefined)
            ? `server total: ${result.server_total}`
            : "server count unverified";
          console.info(`PRO X Firebase accounts synced: ${result.synced} (${serverTxt})`);
          if (typeof toast === "function") toast(`Synced ${result.synced} Firebase account(s) to server ✓ (${serverTxt})`, true);
          return true;
        } else {
          // Real state only — never claim success when it failed. The
          // helper resumes from the last good batch, so the next sync
          // attempt picks up where this one stopped.
          const failedAt = result ? result.failedBatch : -1;
          const syncedN = result ? result.synced : 0;
          const errTxt = result && result.error ? result.error : "unknown error";
          console.warn(`PRO X Firebase server sync stopped at batch ${failedAt + 1}: ${syncedN}/${clean.length} accounts synced (${errTxt}). Will resume on next try.`);
          if (typeof toast === "function") toast(`Server sync incomplete: ${syncedN}/${clean.length} accounts synced — stopped at batch ${failedAt + 1} (${errTxt}). Will resume on next try; accounts are saved in this browser.`, false);
          return false;
        }
      }
      // Fallback if 00-api-client.js did not load or has no batched helper.
      const resp = await api.syncFirebaseAccounts(clean);
      if (resp && !resp.ok) {
        if (typeof toast === "function") toast("Server sync failed (HTTP " + resp.status + ") — accounts are saved in this browser only.", false);
        return false;
      } else if (resp && resp.ok) {
        if (typeof toast === "function") toast("Synced Firebase accounts to server ✓", true);
        return true;
      }
      return false;
    } catch (error) {
      console.warn("PRO X Firebase server sync unavailable:", error);
      if (typeof toast === "function") toast("Server sync failed (network) — accounts are saved in this browser only. Reload to retry.", false);
      return false;
    }
  };

  const syncAccounts = async (accounts) => {
    const clean = [];
    const seen = new Set();
    if (Array.isArray(accounts)) {
      for (const x of accounts) {
        if (!x || !x.url) continue;
        const normUrl = normalizeFirebaseUrl(x.url);
        if (!normUrl || seen.has(normUrl)) continue;
        seen.add(normUrl);
        x.url = normUrl;
        x.key = String(x.key || "123").trim() || "123";
        clean.push({
          database_url: String(x.url).trim(),
          auth_key: String(x.key).trim()
        });
      }
    }
    if (!clean.length) return;
    const sig = clean.map((x) => x.database_url + "|" + x.auth_key).sort().join("\n");
    if (sig === lastSyncedSig) return; // unchanged list — never re-sync the same accounts
    const now = Date.now();
    if (now - lastSyncAt < SYNC_MIN_INTERVAL_MS) {
      // Changed inside the throttle window: coalesce into one deferred sync.
      pendingClean = clean;
      if (!pendingTimer) {
        const wait = SYNC_MIN_INTERVAL_MS - (now - lastSyncAt);
        pendingTimer = setTimeout(() => {
          pendingTimer = null;
          const next = pendingClean;
          pendingClean = null;
          if (next) syncAccounts(next);
        }, wait);
      }
      return;
    }
    lastSyncAt = now;
    const ok = await doSyncAccounts(clean);
    if (ok) lastSyncedSig = sig;
  };

  const syncFavorites = async (deviceIds) => {
    try {
      await window.__proxApi.syncFavorites(deviceIds);
    } catch (error) {
      console.warn("PRO X starred-device sync unavailable:", error);
    }
  };

  window.addEventListener("prox:firebase-accounts-updated", event => {
    syncAccounts(event.detail);
  });
  window.addEventListener("prox:starred-devices-updated", event => {
    syncFavorites(event.detail);
  });

  try {
    const existing = JSON.parse(localStorage.getItem("flixy_accounts") || "[]");
    if (Array.isArray(existing) && existing.length) syncAccounts(existing);
    const starred = JSON.parse(localStorage.getItem("flixy_starred_devices") || "[]");
    if (Array.isArray(starred) && starred.length) syncFavorites(starred);
  } catch {}
})();
