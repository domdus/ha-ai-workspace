# Keyboard benchmark – results

## 1.6.8b10: composer always visible (2027-01-02)

Feedback from the Android Companion app 2026.12.3 on 1.6.8b9: chat jumping while the keyboard opens, prompt
field gone and a black block while it closes. The bench now models what the device does and b9 did not see:

- after each resize (WebView or visual viewport) the focused field is scrolled into view when it is not fully
  visible (Android ImeAdapter, CenterIfNeeded; `harness.html` imeScroll, `?ime=0` off),
- the page behind the panel is black (the app window), the shell around `.content` is a scroll container and
  `.content` clips like panel.js,
- per frame: is the composer fully inside the visible area (and opacity 1, visible), did anything around the
  chat scroll, which color is painted in the bottom row,
- a fifth cycle "stutter": the keyboard animation stalls 120 ms halfway.

`node tests/perf/keyboard_bench.mjs --max-moves 1` (400 turns, CPU x4):

| Code | Scenario | composer moves | chat text / scrollTop | composer hidden (frames) | black bottom row (frames) | stutter |
|---|---|---|---|---|---|---|
| 1.6.8b9 | a) WebView resize | 1 | 1 / 1 | 15–25 per transition (first open, every close) | 14–18 (remembered open) | 3 / 3 / 3, hidden, black |
| 1.6.8b9 | b) visualViewport | 1 | 0 / 0 | 19–30 (first open, every close) | 0 | 3 composer moves |
| 1.6.8b10 | a) WebView resize | 1 (first open: rides, 20) | 1 / 1 | 0 | 0 | 1 / 1 / 1 |
| 1.6.8b10 | b) visualViewport | 1 (first open: rides, 20) | 0 / 0 | 0 | 0 | 1 |

Android focus scrolls triggered (field not visible after a resize): b9 49–51 per run, b10 0. Frame timing
unchanged (p95 16.7 ms both scenarios; a) style 302 ms / layout 32 ms, b) 91 / 4 ms).
The composer goes down ~180 ms after a closing keyboard stopped (end detection: 3 frames + 160 ms, 500 ms
while a known final height is not reached yet).

## 1.6.8b9: keyboard transition (2027-01-01)

`node tests/perf/keyboard_bench.mjs [--www DIR] [--max-moves 1]`, same setup as below (400 turns, CPU x4),
but each cycle is now focus -> open (20 x 16 ms) -> settle -> blur or back button -> close -> settle.
The tracked runs (fresh browser context, layout read every frame) count how often per keyboard
transition the prompt field (its top edge), the last bubble and the chat's scrollTop change.

| Code | Scenario | composer moves / transition | chat text moves / transition | when the composer moves |
|---|---|---|---|---|
| beta 1.6.8b8 | a) WebView resize | 20 | 20–36 | every keyboard frame |
| beta 1.6.8b8 | b) visualViewport only | 15–20 (open) | 0 | every resize event |
| 1.6.8b9 | a) WebView resize | 1 | 1 | first time: ~100 ms after the keyboard stopped; remembered: on the keyboard's first frame |
| 1.6.8b9 | b) visualViewport only | 1 | 0 | same; closing by blur: at the blur |

Frame timing (best of 2 runs): a) p95 33.3 -> 16.7 ms, style recalc 326 -> 288 ms, layout 46 -> 41 ms,
script 280 -> 210 ms; b) unchanged within noise (p95 16.7 ms). The ~5 ms UpdateLayoutTree per WebView
resize step described below is still there: it is the viewport change itself (3 elements, not the
chat), and the chat's layout no longer changes during the transition.

Back button (keyboard closes, focus stays) and reading older messages (not at the end) also give
1 move per transition. CI runs `--turns 120 --runs 1 --max-moves 1` (job keyboard-bench).

## 1.6.8b8 interim results (WIP, before the transition)


Setup: headless Chromium (Playwright chromium-headless-shell 1260), 412x915, DPR 2.6, touch,
CPU throttling x4, 400 turns (800 bubbles, tables, code blocks, 1-4 tool chips per reply, images),
20 steps x 16 ms each way (915 -> 600 -> 915). `node tests/perf/keyboard_bench.mjs [--www DIR]`.

| Code | Scenario | p50 ms | p95 ms | max ms | Style recalc ms (count / max) | Layout ms (count) | Script ms |
|---|---|---|---|---|---|---|---|
| beta HEAD (1.6.8b8) | a) WebView resize | 16.7 | 33.4 | 33–67 | 250–278 (142 / 12–25) | 42–47 (80) | 139–184 |
| beta HEAD (1.6.8b8) | b) visualViewport only | 16.7 | 16.8 | 17–33 | 92–114 (100 / 3–7) | 0 | 48–54 |
| beta + rejected_keyboard_frame.patch | a) | 16.7 | 33.4 | 33 | 263 (183 / 7) | 44 (80) | 157 |
| beta + rejected_keyboard_frame.patch | b) | 16.7 | 16.7 | 17 | 82 (180 / 3) | 0 | 123 |

Findings so far:
- a) every WebView resize step costs ~5 ms in UpdateLayoutTree although only ~3 elements get new
  styles; same with 40 turns as with 400 turns, and unchanged with all vh/dvh units removed
  -> not DOM-size and not viewport-unit bound in this harness. Layout is incremental (4 of 1385
  objects dirty). p95 33 ms = every other frame missed at x4.
- The headless run does NOT reproduce the ~0.2 FPS seen on the phone. Missing from the harness:
  GPU raster/compositing (headless = software), the real HA shell (home-assistant-main, sidebar,
  ha-top-app-bar-fixed), the real ha-markdown (Lit, adopted sheets, nested shadow roots),
  swipe-neighbour preview cards (.swipe-peek, prebuilt full chat views).
- rejected_keyboard_frame.patch (skip settleLayout/followBottom/ResizeObserver work while the
  focused prompt only changes height; one instant bottom pin per frame) gave no measurable gain.
Next: trace on the device (chrome://inspect -> Performance, remote WebView) to see whether the time
is main thread (style/layout) or raster/GPU; add swipe-peek neighbours and the real HA shell to
the harness.

Local setup without root (what this job used): Node tarball from nodejs.org, `npm i playwright`,
`npx playwright install chromium`, missing libs via `apt-get -o Dir::State::Lists=... download`
+ `dpkg-deb -x` into LD_LIBRARY_PATH, a fonts.conf pointing at DejaVu (FONTCONFIG_FILE).
Known harness nit: page error "items.filter is not a function" from a mocked endpoint returning {}.
