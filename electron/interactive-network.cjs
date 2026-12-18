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

function isolateSession(session, source, offline = false) {
  // Keep Chromium's system proxy configuration (KDE/GNOME/macOS/Windows) for
  // public navigations without sharing cookies with the user's normal browser.
  if (typeof session.setProxy === 'function') {
    try { Promise.resolve(session.setProxy({ mode: 'system' })).catch(() => {}); } catch { /* Optional in tests. */ }
  }
  const resolving = new Map();
  function canResolve(url) {
    if (typeof session.resolveHost !== 'function') return Promise.resolve(true);
    const host = url.hostname;
    if (!resolving.has(host)) {
      const pending = session.resolveHost(host)
        .then(async ({ endpoints }) => {
          const addresses = endpoints.map(endpoint => endpoint.address);
          if (!addresses.length) return false;
          if (addresses.every(publicAddress)) return true;
          // 系统代理有时会合成 DNS 记录。仅当 Chromium 的所有连接都经过本地代理时，
          // 才接受这类记录使用的 IPv4 基准测试网段。
          const fake = /^198\.(18|19)\./;
          if (!addresses.some(address => fake.test(address)) ||
              !addresses.every(address => publicAddress(address) || fake.test(address) || /^fdfe:dcba:9876:/i.test(address))) return false;
          const routes = (await session.resolveProxy(url.href)).split(';').map(route => route.trim());
          return routes.every(route => /^(PROXY|HTTPS|SOCKS5) (127\.0\.0\.1|localhost|\[::1\]):\d+$/i.test(route));
        })
        .catch(() => false)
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
      if (!url || !['GET', 'HEAD', 'OPTIONS'].includes(details.method)) {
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
