/* SWISS Dispatch mobile PWA service worker - Web Push notifications. */
const APP_VERSION = 'lx-mobile-v0.15.73';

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
    payload = { title: 'SWISS Dispatch', body: event.data ? event.data.text() : 'New flight notification' };
  }
  const title = payload.title || 'SWISS Dispatch';
  const scope = self.registration.scope;
  const icon = new URL('../assets/logo.png', scope).href;
  const isAlarm = payload.kind === 'tod';
  const options = {
    body: payload.body || '',
    icon,
    badge: icon,
    tag: payload.tag || 'lx-dispatch',
    renotify: true,
    requireInteraction: Boolean(payload.requireInteraction) || isAlarm,
    vibrate: isAlarm ? [500, 180, 500, 180, 750] : undefined,
    data: {
      url: payload.url || './',
      flightId: payload.flight_id != null ? payload.flight_id : null,
      alarm: isAlarm,
      payload,
    },
  };
  event.waitUntil((async () => {
    await self.registration.showNotification(title, options);
    if (isAlarm) {
      const clients = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
      for (const client of clients) {
        try { client.postMessage({ type: 'alarm', payload, flightId: options.data.flightId }); } catch { /* ignore */ }
      }
    }
  })());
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
          client.postMessage({ type: 'open-flight', flightId: data.flightId, url: targetUrl, alarm: Boolean(data.alarm), payload: data.payload });
          return;
        } catch { /* try openWindow below */ }
      }
    }
    try {
      let url = new URL(targetUrl, self.registration.scope);
      if (data.alarm) {
        url.searchParams.set('alarm', '1');
        if (data.flightId != null) url.searchParams.set('flight', String(data.flightId));
      }
      await self.clients.openWindow(url.href);
    } catch { /* ignore */ }
  })());
});

self.addEventListener('pushsubscriptionchange', (event) => {
  // The page re-syncs the subscription with Supabase whenever it is next opened.
  event.waitUntil(Promise.resolve());
});
