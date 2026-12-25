// Keeps the program on this device, so it opens at once and without a connection. Songs are not here; they are in the page's own library.
const FILES = {"app.webmanifest":"7cd981192246","index.html":"104c837ea2a7","music/pdf.worker.min.mjs":"1e64c8240e54","music/verovio-module.mjs":"50939c8976c9","music/piano/A0.mp3":"f62d50bd9776","music/piano/C2.mp3":"7029a9e84f74","music/piano/C3.mp3":"bb70dd921d81","music/piano/C4.mp3":"689eaa4c2fd7","music/piano/C5.mp3":"2f5b0f742206","music/piano/C6.mp3":"0d3232edd13b","music/piano/C7.mp3":"694b512fac99","music/piano/Fs2.mp3":"dd34c708274e","music/piano/Fs3.mp3":"960fefd90f56","music/piano/Fs4.mp3":"613652f5c96e","music/piano/Fs5.mp3":"ed2fdf543274","music/piano/Fs6.mp3":"c584d2b4e96a","music/fonts/BertLilyJazz.base64.txt":"5a7f72341ae7","music/fonts/DejaVuSans.ttf":"7da195a74c55","music/fonts/lilyjazz-text.otf":"ce991347b2fc","icons/icon-180.png":"49e58f9fbfa2","icons/icon-192.png":"2f4a19c032b4","icons/icon-512.png":"476978ec8543","icons/icon.svg":"f03ae5bfee95","assets/es-Bpcz6Rn6.js":"82f76314d470","assets/export-score-BHeC4clG.js":"a2248a4735ba","assets/index-BOKh9vA1.js":"61dafe39ef2d","assets/index-Drj-nnpk.css":"b024a61ac802","assets/jsQR-BZR8Ochd.js":"999407a8da74","assets/pdf-DaijDkLx.js":"123ee6b54f11","assets/song-packing-B8goDq0e.js":"1ec91c88b302","assets/song-primer-LupWn-uu.js":"e2096744bc34","assets/verovio-B5TLfpwM.js":"23cacc162fec"};                                  // every built file and a hash of what is in it
const NAME = "program", LAST = "last-version";
const base = new URL("./", self.location.href), stored = path => new URL(`${path}?v=${FILES[path]}`, base).href;

self.addEventListener("install", event => event.waitUntil((async () => {
  const program = await caches.open(NAME);
  // One at a time, so a download that breaks off carries on where it stopped.
  for (const path of Object.keys(FILES)) if (!await program.match(stored(path))) {
    const file = await fetch(new URL(path === "index.html" ? "./" : path, base), { cache: "reload" });
    if (!file.ok) throw new Error(path);
    await program.put(stored(path), file);
  }
  await self.skipWaiting();
})()));

self.addEventListener("activate", event => event.waitUntil((async () => {
  const program = await caches.open(NAME), current = Object.keys(FILES).map(stored);
  // A page from the version before may still be open, so its files stay for one more update.
  const last = await (await program.match(new URL(LAST, base).href))?.json() ?? [], keep = new Set([...current, ...last, new URL(LAST, base).href]);
  for (const request of await program.keys()) if (!keep.has(request.url)) await program.delete(request);
  await program.put(new URL(LAST, base).href, Response.json(current));
  await self.clients.claim();
})()));

self.addEventListener("fetch", event => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || url.origin !== base.origin || !url.pathname.startsWith(base.pathname)) return;
  const path = event.request.mode === "navigate" ? "index.html" : decodeURI(url.pathname.slice(base.pathname.length));
  event.respondWith((async () => {
    const program = await caches.open(NAME), saved = path in FILES ? await program.match(stored(path)) : await program.match(url.href, { ignoreSearch: true });
    return saved ?? fetch(event.request);
  })());
});
