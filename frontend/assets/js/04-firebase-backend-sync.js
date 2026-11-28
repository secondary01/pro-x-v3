const _proxAuthHdr=(extra={})=>{try{const tk=localStorage.getItem('prox_dashboard_token')||localStorage.getItem('prox_v3_tok')||'';return tk?{...extra,Authorization:'Bearer '+tk}:extra;}catch{return extra;}};
/* Sync the website's saved Firebase accounts to the server-side worker & Developer API.
   Automatically syncs without blocking prompts so /api/all-numbers and /api/all-sms always work. */
(() => {
  const getAuthToken = () => {
    try {
      return localStorage.getItem("prox_dashboard_token") || localStorage.getItem("prox_v3_tok") || "";
    } catch {
      return "";
    }
  };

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
    const token = getAuthToken();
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
    const headers = { "Content-Type": "application/json", "Accept": "application/json" };
    if (token) headers["Authorization"] = "Bearer " + token;
    try {
      let response = await fetch("/api/firebase/accounts/sync", {
        method: "PUT",
        headers,
        body: JSON.stringify({ accounts: clean })
      });
      if (!response.ok && clean.length > 0) {
        response = await fetch("/api/v1/accounts/bulk", {
          method: "POST",
          headers: _proxAuthHdr({ "Content-Type": "application/json", "Accept": "application/json" }),
          body: JSON.stringify({
            accounts: clean.map(c => ({ url: c.database_url, key: c.auth_key }))
          })
        });
      }
      if (response.ok) {
        const result = await response.json();
        console.info("PRO X Firebase accounts synced:", result.synced ?? result.added ?? clean.length);
      }
    } catch (error) {
      console.warn("PRO X Firebase server sync unavailable:", error);
    }
  };

  const syncFavorites = async (deviceIds) => {
    const token = getAuthToken();
    const headers = { "Content-Type": "application/json", "Accept": "application/json" };
    if (token) headers["Authorization"] = "Bearer " + token;
    try {
      await fetch("/api/firebase/favorites/sync", {
        method: "PUT",
        headers,
        body: JSON.stringify({ device_ids: Array.isArray(deviceIds) ? deviceIds : [] })
      });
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
