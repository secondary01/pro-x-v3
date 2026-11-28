
/* Sync the website's saved Firebase accounts to the server-side worker & Developer API.
   Automatically syncs without blocking prompts so /api/all-numbers and /api/all-sms always work.
   All server calls go through window.__proxApi (00-api-client.js); this file only
   normalizes URLs, listens for account events, and syncs on load. */
(() => {

  const normalizeFirebaseUrl = (raw) => {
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
    try {
      await window.__proxApi.syncFirebaseAccounts(clean);
    } catch (error) {
      console.warn("PRO X Firebase server sync unavailable:", error);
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
