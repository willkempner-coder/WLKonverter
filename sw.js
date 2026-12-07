// Retire the legacy root-scoped ad worker. The converter's worker now lives
// under /xml-to-ableton/ so it cannot control the bAE workspace.
self.addEventListener("install", event => event.waitUntil(self.skipWaiting()));
self.addEventListener("activate", event => event.waitUntil(self.registration.unregister()));
