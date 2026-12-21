/* SWISS Dispatch mobile PWA service worker - Web Push notifications. */
const APP_VERSION = 'lx-mobile-v0.12.1';

self.addEventListener('install', () => self.skipWaiting());

self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    if (self.registration.navigationPreload) {
      try { await self.registration.navigationPreload.disable(); } catch { /* ignore */ }
    }
    await self.clients.claim();
  })());
});

self.addEventListener('push', (event) => {
  let payload = {};
  try {
    payload = event.data ? event.data.json() : {};
  } catch {
    payload = { title: 'LX Dispatch', body: event.data ? event.data.text() : 'New flight notification' };
  }
  const title = payload.title || 'LX Dispatch';
  const scope = self.registration.scope;
  const icon = new URL('../assets/logo.png', scope).href;
  const options = {
    body: payload.body || '',
    icon,
    badge: icon,
    tag: payload.tag || 'lx-dispatch',
    renotify: true,
    requireInteraction: Boolean(payload.requireInteraction),
    data: {
      url: payload.url || './',
      flightId: payload.flight_id != null ? payload.flight_id : null,
    },
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const data = event.notification.data || {};
  const targetUrl = data.url || './';
  event.waitUntil((async () => {
    const all = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    for (const client of all) {
      if (String(client.url).includes('/mobile/')) {
        try {
          await client.focus();
          client.postMessage({ type: 'open-flight', flightId: data.flightId, url: targetUrl });
          return;
        } catch { /* try openWindow below */ }
      }
    }
    try {
      const url = new URL(targetUrl, self.registration.scope).href;
      await self.clients.openWindow(url);
    } catch { /* ignore */ }
  })());
});

self.addEventListener('pushsubscriptionchange', (event) => {
  // The page re-syncs the subscription with Supabase whenever it is next opened.
  event.waitUntil(Promise.resolve());
});
