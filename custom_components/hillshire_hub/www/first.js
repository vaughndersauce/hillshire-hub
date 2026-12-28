// Shows the dashboard's own last outside picture while Home Assistant is still starting.
// The picture and its place on screen were saved on this device by the dashboard. Nothing is downloaded here.
(() => {
  const KEY = 'hillshire-first', path = location.pathname; let all, s;
  try { all = JSON.parse(localStorage.getItem(KEY) || 'null'); s = all?.s?.[`${innerWidth}x${innerHeight}`]; if (!s || !(localStorage.getItem('hassTokens') || /external_auth=1/.test(location.search))) return; } catch { return; }
  // Only at an address that opened this dashboard last time, and only for a screen this size.
  const here = (p) => p === all.to || p.startsWith(all.to + '/'); if (!(here(path) || (path === '/' && all.root)) || Date.now() - s.at > 30 * 864e5) return;
  const flip = Date.now() > s.until, day = (k) => k.replace(/_night(_x)?$/, '_day'), keys = flip ? (s.night ? [...new Set(s.keys.filter((k) => /_night(_x)?$/.test(k)).map(day))] : null) : s.keys; if (!keys) return;
  const box = document.createElement('div'); box.id = 'hillshire-first'; box.setAttribute('aria-hidden', 'true');
  const [ax, ay, aw, ah] = s.app, [x, y, w, h] = s.pic; box.style.cssText = `position:fixed;left:${ax}px;top:${ay}px;width:${aw}px;height:${ah}px;overflow:hidden;background:#0d1613;z-index:1000;pointer-events:none`;
  let over = false; const urls = [], end = () => { if (over) return; over = true; clearInterval(t); box.remove(); setTimeout(() => urls.forEach((u) => URL.revokeObjectURL(u)), 1000); };
  // The start page led somewhere else this time: step aside at once, and do not try there again.
  const t = setInterval(() => { const p = location.pathname; if (p === path || here(p)) return; end(); if (path === '/') try { localStorage.setItem(KEY, JSON.stringify({ ...all, root: false })); } catch { /* fine */ } }, 50); setTimeout(end, 6000);
  window.addEventListener('hillshire-painted', end, { once: true }); window.addEventListener('pointerdown', end, { once: true, capture: true });
  const r = indexedDB.open('hillshire'); r.onupgradeneeded = () => r.transaction.abort(); r.onerror = end;
  r.onsuccess = async () => { const db = r.result; try {
    const get = (k) => new Promise((ok) => { const q = db.transaction('pics').objectStore('pics').get(k); q.onsuccess = () => ok(q.result?.b); q.onerror = () => ok(null); }), l = await Promise.all(keys.map(get)); db.close(); if (!l[0] || over) return end();
    const imgs = l.map((b, i) => { if (!b) return null; const m = new Image(), u = URL.createObjectURL(b); urls.push(u); m.alt = ''; m.src = u; m.style.cssText = `position:absolute;left:${x}px;top:${y}px;width:${w}px;height:${h}px;object-fit:fill;max-width:none;z-index:${i ? 2 : 0}`; return m; }).filter(Boolean);
    await Promise.all(imgs.map((m) => m.decode().catch(() => {}))); if (over) return; box.append(...imgs); document.body.append(box); window.__hillshireFirst = performance.now();
  } catch { end(); } };
})();
