/* Point 5 verification: voice interface after tab switching.
 *
 * The user's acceptance check: record voice -> get answer -> switch to menu ->
 * back to voice -> record again. Must NOT reset SESSION_ID and PTT must NOT
 * double up event handlers after switching.
 *
 * Strategy:
 *  - Launch Edge with fake-media flags so getUserMedia + MediaRecorder work
 *    headlessly (fake device emits a beeping tone -> volume above the app's
 *    silence threshold of 18).
 *  - Wrap getUserMedia to COUNT calls. If tab switching duplicated the
 *    mousedown/mouseup listeners, one press would invoke startRecording twice
 *    -> getUserMedia would be called 2x, not 1x, for that recording cycle.
 *  - Intercept POST /api/voice and fulfill immediately (so we don't depend on
 *    a real LLM round-trip); parse session_id out of the multipart body.
 *  - Element identity: stamp a marker on #ptt and #voice-panel; after the
 *    switch the same nodes must still carry it (no re-created DOM -> no
 *    re-bound handlers).
 *  - Assert total /api/voice requests == 2, session_id equal, marker intact,
 *    getUserMedia count == 1 per cycle, no page reload.
 */
const { chromium } = require("playwright");

const BASE = "http://127.0.0.1:8001/";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const browser = await chromium.launch({
    channel: "msedge",
    headless: true,
    args: [
      "--use-fake-ui-for-media-stream",
      "--use-fake-device-for-media-stream",
      "--autoplay-policy=no-user-gesture-required",
    ],
  });
  const page = await browser.newPage();

  // --- instrument getUserMedia BEFORE page scripts run ----------------------
  await page.addInitScript(() => {
    window.__gumCalls = 0;
    const orig = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
    navigator.mediaDevices.getUserMedia = function (opts) {
      window.__gumCalls++;
      return orig(opts);
    };
  });

  // --- intercept /api/voice: capture session_id, count, fulfill instantly ---
  const voiceRequests = []; // {sessionId, ts}
  await page.route("**/api/voice", async (route) => {
    const req = route.request();
    const body = req.postData() || "";
    // multipart: Content-Disposition: form-data; name="session_id"\r\n\r\n<uuid>
    const m = body.match(/name="session_id"[\s\S]*?\r\n\r\n([^\r\n]+)/);
    voiceRequests.push({ sessionId: m ? m[1] : "(parse-fail)", at: Date.now() });
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        session_id: "echo", transcript: "тест", answer: "тестовый ответ",
        speech: null, detail: null, audio_b64: null, audio_format: null,
        tool_calls: [], tool_results: [],
        similar_situations_images: [], chart_b64: null,
        pending_confirmation: false, error: null,
      }),
    });
  });

  const reloads = [];
  page.on("load", () => reloads.push(Date.now()));

  const consoleLogs = [];
  page.on("console", (msg) => consoleLogs.push(`${msg.type()}: ${msg.text()}`));

  await page.goto(BASE, { waitUntil: "networkidle" });
  await page.waitForSelector("#ptt");
  // initial page load already fired a 'load' event — start counting from now
  reloads.length = 0;

  // stamp identity markers
  await page.evaluate(() => {
    document.getElementById("ptt").dataset.voiceMarker = "node-1";
    document.getElementById("voice-panel").dataset.voiceMarker = "panel-1";
    window.__switches = 0;
  });

  // --- record cycle #1: mousedown, hold >3s (short taps are discarded), up ---
  const btn = await page.locator("#ptt").boundingBox();
  const cx = btn.x + btn.width / 2, cy = btn.y + btn.height / 2;
  await page.mouse.move(cx, cy);
  await page.mouse.down();
  await sleep(3500);
  await page.mouse.up();

  // wait for the /api/voice request to land
  for (let i = 0; i < 50 && voiceRequests.length < 1; i++) await sleep(200);
  const gum1 = await page.evaluate(() => window.__gumCalls);

  // --- switch to menu, back to voice -----------------------------------------
  await page.click('.tab[data-tab="menu"]');
  await page.waitForSelector('#menu-panel:not([style*="display: none"])');
  const menuVisible = await page.evaluate(() =>
    document.getElementById("menu-panel").offsetParent !== null
  );
  const voiceHidden = await page.evaluate(() =>
    document.getElementById("voice-panel").offsetParent === null
  );
  await page.click('.tab[data-tab="voice"]');
  await page.waitForSelector('#voice-panel:not([style*="display: none"])');
  const voiceVisible2 = await page.evaluate(() =>
    document.getElementById("voice-panel").offsetParent !== null
  );

  // --- record cycle #2 -------------------------------------------------------
  // Tab clicks moved the pointer off the PTT button — move it back so the
  // mousedown actually lands on #ptt.
  const btn2 = await page.locator("#ptt").boundingBox();
  await page.mouse.move(btn2.x + btn2.width / 2, btn2.y + btn2.height / 2);
  await page.mouse.down();
  await sleep(3500);
  await page.mouse.up();

  for (let i = 0; i < 50 && voiceRequests.length < 2; i++) await sleep(200);
  const gum2 = await page.evaluate(() => window.__gumCalls);

  // --- verify identity preserved (same DOM node => no re-bound handlers) -----
  const identity = await page.evaluate(() => ({
    pttMarker: document.getElementById("ptt").dataset.voiceMarker,
    panelMarker: document.getElementById("voice-panel").dataset.voiceMarker,
    pttInDom: !!document.getElementById("ptt"),
    panelInDom: !!document.getElementById("voice-panel"),
  }));

  await browser.close();

  // --- assertions -------------------------------------------------------------
  const checks = [
    ["cycle1 voice request arrived", voiceRequests.length >= 1],
    ["cycle2 voice request arrived", voiceRequests.length >= 2],
    ["exactly 2 /api/voice requests (1 per press)", voiceRequests.length === 2],
    ["SESSION_ID stable across tab switch",
      voiceRequests.length === 2 && voiceRequests[0].sessionId === voiceRequests[1].sessionId],
    ["cycle1: getUserMedia called exactly once", gum1 === 1],
    ["cycle2: getUserMedia called exactly once (no duplicated handlers)", gum2 === 2 && gum2 - gum1 === 1],
    ["menu panel visible after switch", menuVisible],
    ["voice panel hidden while menu active", voiceHidden],
    ["voice panel visible after switching back", voiceVisible2],
    ["#ptt same node (marker intact)", identity.pttMarker === "node-1"],
    ["#voice-panel same node (marker intact)", identity.panelMarker === "panel-1"],
    ["#ptt still in DOM", identity.pttInDom],
    ["#voice-panel still in DOM", identity.panelInDom],
    ["no page reload during the test", reloads.length === 0],
  ];

  let failed = 0;
  for (const [name, ok] of checks) {
    console.log(`${ok ? "PASS" : "FAIL"}: ${name}`);
    if (!ok) failed++;
  }

  if (voiceRequests.length) {
    console.log("session_ids:", voiceRequests.map((r) => r.sessionId).join(" -> "));
  }
  const relevant = consoleLogs.filter((l) => /silence-detect|discard|error/i.test(l));
  if (relevant.length) {
    console.log("relevant console:", JSON.stringify(relevant, null, 2));
  }

  if (failed) {
    console.log(`\n${failed} check(s) FAILED`);
    process.exit(1);
  }
  console.log("\nALL CHECKS PASSED");
})();
