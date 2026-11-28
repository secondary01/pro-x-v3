
/* Sync the website's saved Firebase accounts to the server-side worker & Developer API.
   Automatically syncs without blocking prompts so /api/all-numbers and /api/all-sms always work.
   All server calls go through window.__proxApi (00-api-client.js); this file only
   normalizes URLs, listens for account events, and syncs on load. */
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
    try {
      const resp = await window.__proxApi.syncFirebaseAccounts(clean);
      if (resp && !resp.ok) {
        const toast = window.__proxApi && window.__proxApi.proxToast;
        if (resp.status === 401) {
          if (typeof toast === "function") toast("Server sync needs the dashboard token (401) — open this site once with ?key=YOUR_TOKEN in the address bar, then reload. Accounts are saved in this browser only until then.", false);
          else console.warn("PRO X Firebase server sync needs the dashboard token (401).");
        } else if (typeof toast === "function") {
          toast("Server sync failed (HTTP " + resp.status + ") — accounts are saved in this browser only.", false);
        }
      }
    } catch (error) {
      console.warn("PRO X Firebase server sync unavailable:", error);
      const toast = window.__proxApi && window.__proxApi.proxToast;
      if (typeof toast === "function") toast("Server sync failed (network) — accounts are saved in this browser only. Reload to retry.", false);
    }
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
