const { isIP } = require('node:net');

function publicAddress(address) {
  if (isIP(address) === 6) return /^[23][0-9a-f]{3}:/i.test(address) && !address.startsWith('2001:db8:');
  if (isIP(address) !== 4) return false;
  const [a, b, c] = address.split('.').map(Number);
  return !(a === 0 || a === 10 || a === 127 || a >= 224 ||
    (a === 100 && b >= 64 && b < 128) || (a === 169 && b === 254) ||
    (a === 172 && b >= 16 && b < 32) || (a === 192 && [0, 168].includes(b)) ||
    (a === 198 && ([18, 19].includes(b) || (b === 51 && c === 100))) ||
    (a === 203 && b === 0 && c === 113));
}

function publicHost(hostname) {
  const host = String(hostname || '').toLowerCase().replace(/^\[|\]$/g, '').replace(/\.$/, '');
  if (!host || host === 'localhost' || host.endsWith('.localhost') || host.endsWith('.local') ||
      host.endsWith('.internal') || host.endsWith('.onion')) return false;
  if (isIP(host)) return publicAddress(host);
  return host.includes('.');
}

function webUrl(value) {
  try {
    const url = new URL(value);
    if (!['http:', 'https:'].includes(url.protocol)) return null;
    if (url.username || url.password) return null;
    if (!publicHost(url.hostname)) return null;
    return url;
  } catch { /* 地址无法解析。 */ }
  return null;
}

function isolateSession(session, source, offline = false, options = {}) {
  const allowWrite = !!(options && options.allowWrite) && !offline;
  const allowedMethods = allowWrite
    ? ['GET', 'HEAD', 'OPTIONS', 'POST', 'PUT', 'PATCH', 'DELETE']
    : ['GET', 'HEAD', 'OPTIONS'];
  // Keep Chromium's system proxy configuration (KDE/GNOME/macOS/Windows) for
  // public navigations without sharing cookies with the user's normal browser.
  if (typeof session.setProxy === 'function') {
    try { Promise.resolve(session.setProxy({ mode: 'system' })).catch(() => {}); } catch { /* Optional in tests. */ }
  }
  const resolving = new Map();
  const hostCache = new Map();
  const CACHE_TTL_OK = 60_000;
  const CACHE_TTL_FAIL = 5_000;
  const CACHE_MAX = 512;

  function cacheSet(host, allowed) {
    if (hostCache.size >= CACHE_MAX) hostCache.delete(hostCache.keys().next().value);
    hostCache.set(host, { allowed, expires: Date.now() + (allowed ? CACHE_TTL_OK : CACHE_TTL_FAIL) });
    return allowed;
  }

  function isProxyRoute(raw) {
    const first = String(raw || '').split(';').map(r => r.trim()).find(Boolean) || '';
    return /^(PROXY|HTTPS|HTTP|SOCKS|SOCKS4|SOCKS5)\s+\S+:\d+$/i.test(first);
  }

  function canResolve(url) {
    if (typeof session.resolveHost !== 'function') return Promise.resolve(true);
    const host = url.hostname;
    const cached = hostCache.get(host);
    if (cached && cached.expires > Date.now()) return Promise.resolve(cached.allowed);
    if (!resolving.has(host)) {
      const pending = Promise.resolve()
        .then(async () => {
          // 已经通过 publicHost() 排除了本机与私网地址；若系统代理接管该域名，
          // 直接交给代理远端解析，避免每个视频切片/图片都被慢速或污染的本机 DNS 卡住。
          if (typeof session.resolveProxy === 'function') {
            try {
              const route = await session.resolveProxy(url.href);
              if (isProxyRoute(route)) return cacheSet(host, true);
            } catch { /* fall through to direct host check */ }
          }
          const { endpoints } = await session.resolveHost(host);
          const addresses = (endpoints || []).map(endpoint => endpoint.address);
          if (!addresses.length) return cacheSet(host, false);
          if (addresses.every(publicAddress)) return cacheSet(host, true);
          return cacheSet(host, false);
        })
        .catch(() => cacheSet(host, false))
        .finally(() => resolving.delete(host));
      resolving.set(host, pending);
    }
    return resolving.get(host);
  }
  if (typeof session.setPermissionRequestHandler === 'function') {
    session.setPermissionRequestHandler((_contents, _permission, done) => done(false));
  }
  if (typeof session.setPermissionCheckHandler === 'function') {
    session.setPermissionCheckHandler(() => false);
  }
  if (typeof session.on === 'function') session.on('will-download', event => event.preventDefault());
  if (session.webRequest && typeof session.webRequest.onBeforeRequest === 'function') {
    session.webRequest.onBeforeRequest((details, done) => {
      const isMain = details.resourceType === 'mainFrame';
      if (!isMain && /^(data:|blob:https:)/i.test(details.url)) return done({ cancel: false });
      const url = webUrl(details.url);
      if (!url || !allowedMethods.includes(details.method)) {
        return done({ cancel: true });
      }
      if (offline) {
        url.hash = '';
        const redirect = offline.files[url.href]?.redirect;
        if (redirect && webUrl(redirect) && offline.files[redirect]) return done({redirectURL:redirect});
        // HTTPS misses still reach the offline protocol handler so it can report
        // missing resources; plain HTTP cannot be served by the offline archive.
        return done({ cancel: url.protocol !== 'https:' });
      }
      canResolve(url).then(allowed => done({ cancel: !allowed }));
    });
  }
}

module.exports = { webUrl, publicAddress, publicHost, isolateSession };
