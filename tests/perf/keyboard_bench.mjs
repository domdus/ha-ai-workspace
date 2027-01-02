// Keyboard resize benchmark for the chat panel (real chat.js + chat.css in headless Chromium).
//
//   node tests/perf/keyboard_bench.mjs [--www DIR] [--turns 400] [--cpu 4] [--budget-p95 20] [--json out.json]
//
// A synthetic chat (markdown, tables, code blocks, tool chips, image placeholders) is served by a
// tiny mock of /api/ai_workspace and mounted like the HA panel does (narrow phone layout,
// 412x915 CSS px, DPR 2.6, touch). Two keyboard scenarios, each open + close:
//   a) "webview": the Android Companion app resizes the WebView per animation frame
//      (layout viewport 915 -> 600 -> 915 in 20 steps of 16 ms each way).
//   b) "visual":  only window.visualViewport shrinks (Chrome default, WebView without a host
//      resize, iOS). The layout viewport stays; visualViewport "resize" fires per frame.
// Each cycle: focus, open, settle, blur (or back button: focus stays), close, settle.
// --track (default; --no-track to skip): extra runs that read per frame where the composer and the last
// bubble are on screen and the chat's scrollTop, and count their moves per keyboard transition
// (first without a remembered keyboard, then remembered, then closed by the back button).
// --max-moves 1: exit 1 when in a keyboard transition the composer changes its position more than once, the
// chat text or the chat's scrollTop changes more than once, the composer is ever not fully visible (outside
// the visible area, opacity, visibility), anything around the chat scrolls (HA shell, page), or the bottom
// row of the visible area shows the app window (black) instead of the panel. One exception: the very first
// opening at a width (nothing remembered yet) may move the composer with the keyboard (it rides on top of
// it, visible); every later transition jumps once.
// The harness models Android's "scroll the focused field into view" after each resize (harness.html, imeScroll)
// and the page behind the panel is black. Cycles: first, remembered, back button, reading older messages,
// stutter (the keyboard animation stalls 120 ms halfway).
// Measured: frame intervals (rAF), long tasks, and from a DevTools trace the main-thread time in
// style recalc (UpdateLayoutTree), Layout, Paint and script per scenario.
// Exit code 1 when --budget-p95 is given and a scenario's p95 frame interval exceeds it.
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const here = path.dirname(fileURLToPath(import.meta.url));
const args = Object.fromEntries(
  process.argv.slice(2).reduce((acc, a, i, all) => {
    if (a.startsWith("--")) acc.push([a.slice(2), all[i + 1] && !all[i + 1].startsWith("--") ? all[i + 1] : "1"]);
    return acc;
  }, []),
);
const WWW = path.resolve(args.www || path.join(here, "../../custom_components/ai_workspace/www"));
const TURNS = Number(args.turns || 400);
const CPU = Number(args.cpu || 4);
const BUDGET = args["budget-p95"] ? Number(args["budget-p95"]) : 0;
const RUNS = Number(args.runs || 2);
const TRACK = !args["no-track"];
const MAX_MOVES = args["max-moves"] ? Number(args["max-moves"]) : 0;
const STEPS = 20;
const STEP_MS = 16;
const W = 412;
const H = 915;
const H_KB = 600;

// ---------- synthetic chat ----------
function assistantText(i) {
  const parts = [`## Schritt ${i}\n\nHier ist die Auswertung für **Raum ${i % 7}** mit \`sensor.temp_${i}\` und einem [Link](https://example.com/${i}).`];
  if (i % 2 === 0) {
    parts.push(
      "| Entität | Zustand | Seit | Bereich |\n|---|---|---|---|\n" +
        Array.from({ length: 6 }, (_, r) => `| light.lamp_${i}_${r} | ${r % 2 ? "an" : "aus"} | ${r + 1} min | Wohnzimmer ${r} |`).join("\n"),
    );
  }
  if (i % 3 === 0) {
    parts.push(
      "```yaml\n" +
        Array.from({ length: 14 }, (_, r) => `automation_${i}_${r}:\n  trigger: state\n  entity_id: binary_sensor.motion_${r}`).join("\n") +
        "\n```",
    );
  }
  parts.push(
    "- Punkt eins mit etwas längerem Text, der auf dem Handy umbricht und so mehrere Zeilen belegt.\n- Punkt zwei\n- Punkt drei mit `inline code`",
  );
  parts.push("Lorem ipsum dolor sit amet, consectetur adipiscing elit, sed do eiusmod tempor incididunt ut labore et dolore magna aliqua. ".repeat(1 + (i % 3)));
  return parts.join("\n\n");
}

const IMG = "data:image/svg+xml;utf8," + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="320" height="200"><rect width="320" height="200" fill="#8ab"/></svg>');

function chatMessages(turns) {
  const out = [];
  let id = 1;
  const t0 = Date.parse("2026-12-01T10:00:00Z");
  for (let i = 0; i < turns; i++) {
    const at = new Date(t0 + i * 60000).toISOString();
    const userEvents = i % 25 === 0 ? [{ type: "image", src: IMG, name: "bild.png" }] : [];
    out.push({ id: id++, role: "user", content: `Frage ${i}: Wie ist der Zustand der Lichter im Bereich ${i % 5}? Bitte als Tabelle.`, events: userEvents, created_at: at });
    const events = [];
    for (let k = 0; k < 1 + (i % 4); k++) {
      events.push({ type: "tool", name: `ha_tool_${k}`, phase: "start", text: `Calling ha_tool_${k}...`, id: `c${i}_${k}` });
      events.push({ type: "tool", name: `ha_tool_${k}`, phase: "end", text: "done", id: `c${i}_${k}` });
    }
    out.push({ id: id++, role: "assistant", content: assistantText(i), events, created_at: at, provider: "claude", model: "claude-opus" });
  }
  return out;
}

// ---------- mock server ----------
const SESSION = "bench1";
const messages = chatMessages(TURNS);
const session = {
  id: SESSION,
  title: "Langer Benchmark-Chat",
  provider: "claude",
  model: "claude-opus",
  messages,
  messages_has_more: false,
  messages_before: null,
  has_activity: true,
  pending: false,
  approvals: [],
};

const HARNESS = fs.readFileSync(path.join(here, "harness.html"), "utf8");

function serve(req, res) {
  const url = new URL(req.url, "http://x");
  const send = (code, type, body) => {
    res.writeHead(code, { "Content-Type": type, "Cache-Control": "no-store" });
    res.end(body);
  };
  if (url.pathname === "/" || url.pathname.startsWith("/ai-workspace")) return send(200, "text/html", HARNESS);
  if (url.pathname.startsWith("/ai_workspace/static/")) {
    const file = path.join(WWW, path.basename(url.pathname));
    if (!fs.existsSync(file)) return send(404, "text/plain", "nf");
    const type = file.endsWith(".css") ? "text/css" : "text/javascript";
    return send(200, type, fs.readFileSync(file));
  }
  if (url.pathname === `/api/ai_workspace/sessions/${SESSION}`) return send(200, "application/json", JSON.stringify(session));
  if (url.pathname === "/api/ai_workspace/sessions")
    return send(200, "application/json", JSON.stringify({ sessions: [{ id: SESSION, title: session.title, updated_at: "2026-12-01T10:00:00Z" }] }));
  if (url.pathname === "/api/ai_workspace/ui") return send(200, "application/json", JSON.stringify({ ui_theme: "standard" }));
  if (url.pathname.startsWith("/api/")) return send(200, "application/json", "{}");
  return send(404, "text/plain", "nf");
}

const server = http.createServer(serve);
await new Promise((r) => server.listen(0, "127.0.0.1", r));
const base = `http://127.0.0.1:${server.address().port}`;
// --serve: only the mock server (for probes by hand), until killed.
if (args.serve) {
  console.log(`serving ${base}/ai-workspace/${SESSION}?mode=webview`);
  await new Promise(() => {});
}

// ---------- browser ----------
const browser = await chromium.launch({ args: ["--no-sandbox", "--disable-dev-shm-usage"] });

const pct = (arr, p) => {
  if (!arr.length) return 0;
  const s = [...arr].sort((a, b) => a - b);
  return s[Math.min(s.length - 1, Math.floor((p / 100) * s.length))];
};
const r1 = (x) => Math.round(x * 10) / 10;


const SETTLE_MS = 450;
const heightsOpen = Array.from({ length: STEPS }, (_, i) => Math.round(H - ((H - H_KB) * (i + 1)) / STEPS));
const heightsClose = Array.from({ length: STEPS }, (_, i) => Math.round(H_KB + ((H - H_KB) * (i + 1)) / STEPS));

/** The keyboard stalls halfway (a slow phone): must not end the transition early. */
const STALL_MS = 120;
const stutter = (heights) => [...heights.slice(0, 8), { pause: STALL_MS }, ...heights.slice(8)];

async function steps(page, cdp, kind, heights) {
  if (kind === "webview") {
    let t0 = Date.now();
    let i = 0;
    for (const h of heights) {
      if (typeof h === "object") {
        await new Promise((r) => setTimeout(r, h.pause));
        t0 += h.pause;
        continue;
      }
      await cdp.send("Emulation.setDeviceMetricsOverride", { width: W, height: h, deviceScaleFactor: 2.6, mobile: true });
      i += 1;
      const wait = t0 + i * STEP_MS - Date.now();
      if (wait > 0) await new Promise((r) => setTimeout(r, wait));
    }
  } else {
    await page.evaluate(({ heights, step }) => window.__benchVisual(heights, step), { heights, step: STEP_MS });
  }
}

/** Open the keyboard (focus, then the animation), let it settle, close it (blur or back button), settle. */
async function keyboardCycle(page, cdp, kind, closeBy = "blur", shape = "smooth") {
  const shaped = (h) => (shape === "stutter" ? stutter(h) : h);
  await page.evaluate(() => window.__benchPhase("open"));
  await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
  await page.evaluate(() => window.__benchFocus());
  await page.waitForTimeout(40);
  await steps(page, cdp, kind, shaped(heightsOpen));
  await page.waitForTimeout(SETTLE_MS);
  await page.evaluate(() => window.__benchPhase("close"));
  await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
  if (closeBy === "blur") await page.evaluate(() => window.__benchBlur());
  await page.waitForTimeout(40);
  await steps(page, cdp, kind, shaped(heightsClose));
  await page.waitForTimeout(SETTLE_MS);
  await page.evaluate(() => window.__benchPhase("rest"));
}

/** Per transition: how often the composer, the last bubble and the chat's scrollTop moved. */
function transitionMoves(track) {
  const out = {};
  for (const name of ["open", "close"]) {
    const frames = track.filter((f) => f.phase === name);
    const moves = { frames: frames.length, composer: 0, text: 0, scroll: 0, outer: 0, hidden: 0, black: 0 };
    for (let i = 1; i < frames.length; i++) {
      for (const key of ["composer", "text", "scroll", "outer"]) {
        if (Math.abs(frames[i][key] - frames[i - 1][key]) > 0.5) moves[key] += 1;
      }
    }
    for (const f of frames) {
      if (!f.visible) moves.hidden += 1;
      if (f.floor === "rgb(0, 0, 0)") moves.black += 1;
    }
    if (frames.length) {
      moves.composerFrom = frames[0].composer;
      moves.composerTo = frames[frames.length - 1].composer;
      // When the composer moved, in ms after the keyboard's first frame (negative: before it, on focus/blur).
      const kbStart = frames.findIndex((f, i) => i > 0 && (f.h !== frames[i - 1].h || f.vh !== frames[i - 1].vh));
      const kbEnd = frames.findLastIndex((f, i) => i > 0 && (f.h !== frames[i - 1].h || f.vh !== frames[i - 1].vh));
      const moved = frames.findIndex((f, i) => i > 0 && Math.abs(f.composer - frames[i - 1].composer) > 0.5);
      if (kbStart > 0 && moved > 0) {
        moves.composerAt = Math.round(frames[moved].t - frames[kbStart].t);
        moves.keyboardMs = Math.round(frames[kbEnd].t - frames[kbStart].t);
      }
    }
    out[name] = moves;
  }
  return out;
}

async function trackedCycle(page, cdp, kind, closeBy, shape = "smooth") {
  await page.evaluate(() => window.__benchTrackStart());
  await keyboardCycle(page, cdp, kind, closeBy, shape);
  const track = await page.evaluate(() => window.__benchTrackStop());
  if (args.dump && args.dump === `${kind}:${closeBy}`) {
    for (const f of track) if (f.phase !== "rest") console.log(JSON.stringify(f));
  }
  return transitionMoves(track);
}

async function openPage(kind) {
  const context = await browser.newContext({ viewport: { width: W, height: H }, deviceScaleFactor: 2.6, isMobile: true, hasTouch: true });
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  const cdp = await context.newCDPSession(page);
  await page.goto(`${base}/ai-workspace/${SESSION}?mode=${kind}${args.query ? `&${args.query}` : ""}`);
  await page.waitForFunction(() => window.__benchReady === true, null, { timeout: 60000 });
  // Whole chat painted, settled at the bottom.
  await page.waitForFunction((n) => (window.__benchBubbles?.() || 0) >= Math.min(100, 2 * n), TURNS, { timeout: 60000 });
  await page.waitForTimeout(1500);
  return { context, page, cdp, errors };
}

async function runScenario(kind) {
  const { context, page, cdp, errors } = await openPage(kind);
  const bubbles = await page.evaluate(() => window.__benchBubbles());
  await cdp.send("Emulation.setCPUThrottlingRate", { rate: CPU });
  await page.waitForTimeout(300);

  const results = [];
  for (let run = 0; run < RUNS; run++) {
    await cdp.send("Tracing.start", {
      categories: "devtools.timeline,disabled-by-default-devtools.timeline.stack,disabled-by-default-devtools.timeline,blink.user_timing",
      transferMode: "ReturnAsStream",
    });
    await page.evaluate(() => window.__benchStart());
    const t0 = Date.now();
    await keyboardCycle(page, cdp, kind, run % 2 ? "back" : "blur");
    // Let the last frames land.
    await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(r, 300)))));
    const frames = await page.evaluate(() => window.__benchStop());
    const traceDone = new Promise((resolve) => cdp.once("Tracing.tracingComplete", resolve));
    await cdp.send("Tracing.end");
    const { stream } = await traceDone;
    let raw = "";
    for (;;) {
      const chunk = await cdp.send("IO.read", { handle: stream });
      raw += chunk.base64Encoded ? Buffer.from(chunk.data, "base64").toString() : chunk.data;
      if (chunk.eof) break;
    }
    await cdp.send("IO.close", { handle: stream });
    const trace = JSON.parse(raw);
    const events = Array.isArray(trace) ? trace : trace.traceEvents;
    const detail = [];
    const sum = { style: 0, layout: 0, paint: 0, script: 0, layoutCount: 0, styleCount: 0, maxLayout: 0, maxStyle: 0 };
    for (const ev of events) {
      if (ev.ph !== "X" || !ev.dur) continue;
      const ms = ev.dur / 1000;
      if (args.detail && (ev.name === "UpdateLayoutTree" || ev.name === "Layout") && ms > 1) {
        const bd = ev.args?.beginData || {};
        const st = (bd.stackTrace || []).slice(0, 3).map((f) => `${f.functionName}@${String(f.url).split("/").pop()}:${f.lineNumber}`).join(" < ");
        detail.push(`${ev.name} ${ms.toFixed(1)}ms elems=${ev.args?.elementCount ?? bd.elementCount ?? ""} dirty=${bd.dirtyObjects ?? ""}/${bd.totalObjects ?? ""} ${st}`);
      }
      if (ev.name === "UpdateLayoutTree") {
        sum.style += ms;
        sum.styleCount++;
        sum.maxStyle = Math.max(sum.maxStyle, ms);
      } else if (ev.name === "Layout") {
        sum.layout += ms;
        sum.layoutCount++;
        sum.maxLayout = Math.max(sum.maxLayout, ms);
      } else if (ev.name === "Paint" || ev.name === "PrePaint") sum.paint += ms;
      else if (ev.name === "FunctionCall" || ev.name === "EventDispatch" || ev.name === "FireAnimationFrame") sum.script += ms;
    }
    results.push({
      wallMs: Date.now() - t0,
      frames: frames.intervals.length,
      p50: pct(frames.intervals, 50),
      p95: pct(frames.intervals, 95),
      max: Math.max(0, ...frames.intervals),
      longTasks: frames.longTasks.length,
      longTaskMs: frames.longTasks.reduce((a, b) => a + b, 0),
      handlerMs: frames.handlerMs,
      ...sum,
    });
    if (args.detail) console.log(`--- ${kind} run ${run}\n` + detail.slice(0, Number(args.detail) > 1 ? Number(args.detail) : 40).join("\n"));
  }
  // Transition behaviour (layout reads per frame, so separate from the timing runs): first without
  // a remembered keyboard, then with it, then closed by the back button (focus stays).
  await context.close();
  let tracked = [];
  if (TRACK) {
    // A fresh browser context: nothing remembered about the keyboard yet.
    const fresh = await openPage(kind);
    await fresh.cdp.send("Emulation.setCPUThrottlingRate", { rate: CPU });
    tracked = [
      { name: "first", moves: await trackedCycle(fresh.page, fresh.cdp, kind, "blur") },
      { name: "remembered", moves: await trackedCycle(fresh.page, fresh.cdp, kind, "blur") },
      { name: "back button", moves: await trackedCycle(fresh.page, fresh.cdp, kind, "back") },
    ];
    // Reading older messages (not at the end): the visible text keeps its place relative to the end.
    await fresh.page.evaluate(() => window.__benchReadUp(1500));
    await fresh.page.waitForTimeout(300);
    tracked.push({ name: "reading", moves: await trackedCycle(fresh.page, fresh.cdp, kind, "blur") });
    tracked.push({ name: "stutter", moves: await trackedCycle(fresh.page, fresh.cdp, kind, "blur", "stutter") });
    tracked.imeScrolls = await fresh.page.evaluate(() => window.__imeScrolls);
    errors.push(...fresh.errors);
    await fresh.context.close();
  }
  const best = results.reduce((a, b) => (b.p95 < a.p95 ? b : a));
  return { kind, bubbles, errors: errors.slice(0, 5), runs: results, best, tracked };
}

const out = { www: WWW, turns: TURNS, cpu: CPU, scenarios: [] };
for (const kind of ["webview", "visual"]) out.scenarios.push(await runScenario(kind));
await browser.close();
server.close();

console.log(`\nKeyboard benchmark: ${TURNS} turns, CPU x${CPU}, ${W}x${H} DPR 2.6, ${STEPS} steps x ${STEP_MS} ms each way`);
console.log(`www: ${WWW}`);
console.log("scenario  bubbles frames  p50ms  p95ms  maxms  longT  longMs  styleMs(n/max)      layoutMs(n/max)      paintMs scriptMs");
let fail = false;
for (const s of out.scenarios) {
  const b = s.best;
  console.log(
    `${s.kind.padEnd(9)} ${String(s.bubbles).padStart(7)} ${String(b.frames).padStart(6)} ${String(r1(b.p50)).padStart(6)} ${String(r1(b.p95)).padStart(6)} ${String(r1(b.max)).padStart(6)} ${String(b.longTasks).padStart(6)} ${String(r1(b.longTaskMs)).padStart(7)}  ${`${r1(b.style)}(${b.styleCount}/${r1(b.maxStyle)})`.padEnd(19)} ${`${r1(b.layout)}(${b.layoutCount}/${r1(b.maxLayout)})`.padEnd(20)} ${String(r1(b.paint)).padStart(7)} ${String(r1(b.script)).padStart(8)}`,
  );
  if (s.errors.length) console.log("  page errors:", s.errors.join(" | "));
  if (BUDGET && b.p95 > BUDGET) fail = true;
}
if (TRACK) {
  console.log("\nTransitions (changes per keyboard transition; composer = its top edge on screen, text = last bubble,");
  console.log("scroll = chat scrollTop, outer = HA shell / page scroll, hidden = frames the composer was not fully visible,");
  console.log("black = frames the bottom row showed the app window instead of the panel)");
  console.log("scenario  cycle        phase  frames composer text scroll outer hidden black  composer px            moved at (keyboard anim)");
  for (const s of out.scenarios) {
    for (const { name, moves } of s.tracked) {
      for (const phase of ["open", "close"]) {
        const m = moves[phase];
        // The first opening at a width has no remembered target: the composer rides on the keyboard.
        const follows = name === "first" && phase === "open";
        const bad = [];
        if (MAX_MOVES) {
          if (!follows && m.composer > MAX_MOVES) bad.push("composer");
          if (m.text > MAX_MOVES) bad.push("text");
          if (m.scroll > MAX_MOVES) bad.push("scroll");
          if (m.outer > 0) bad.push("outer");
          if (m.hidden > 0) bad.push("hidden");
          if (m.black > 0) bad.push("black");
        }
        if (bad.length) fail = true;
        console.log(
          `${s.kind.padEnd(9)} ${name.padEnd(12)} ${phase.padEnd(6)} ${String(m.frames).padStart(6)} ${`${m.composer}${follows ? "*" : ""}`.padStart(8)} ${String(m.text).padStart(4)} ${String(m.scroll).padStart(6)} ${String(m.outer).padStart(5)} ${String(m.hidden).padStart(6)} ${String(m.black).padStart(5)}  ${`${m.composerFrom} -> ${m.composerTo}`.padEnd(22)} ${m.composerAt ?? "-"} ms (${m.keyboardMs ?? "-"} ms)${bad.length ? `  FAIL: ${bad.join(", ")}` : ""}`,
        );
      }
    }
    console.log(`${s.kind.padEnd(9)} Android focus scrolls (field not fully visible after a resize): ${s.tracked.imeScrolls ?? 0}`);
  }
  console.log("* first opening at this width: nothing remembered, the composer rides on the keyboard (not limited)");
  if (MAX_MOVES)
    console.log(
      fail
        ? `FAIL: a transition moved something more than ${MAX_MOVES}x, hid the composer, scrolled the shell or showed the window`
        : `OK: at most ${MAX_MOVES} move(s) per transition, composer always visible, shell still, no window below the panel`,
    );
}
if (args.json) fs.writeFileSync(args.json, JSON.stringify(out, null, 2));
if (BUDGET) console.log(fail ? `FAIL: p95 frame interval above ${BUDGET} ms` : `OK: p95 frame interval within ${BUDGET} ms`);
process.exit(fail ? 1 : 0);
