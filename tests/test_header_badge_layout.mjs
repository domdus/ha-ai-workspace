/**
 * Pending-approvals badge in the chat header (1.6.5b6): showing or hiding the "⚠ N" pill must not
 * change the header height (no layout shift, no jumping chat) – in both composer themes, light and
 * dark, desktop and narrow phone, and in the swipe preview header (a clone of the real one).
 * The pill has a fixed height and negative block margins, so its margin box is 0px tall and the
 * flex row is exactly as tall as the title / icon buttons with or without it.
 * Run: node tests/test_header_badge_layout.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const www = new URL("../custom_components/ai_workspace/www/", import.meta.url);
const read = (name) => readFileSync(new URL(name, www), "utf8");
const chat = read("chat.js");
const noComments = (s) => s.replace(/\/\*[\s\S]*?\*\//g, "");
const css = noComments(read("chat.css"));
const haCss = noComments(read("chat-ha-composer.css"));

function rule(source, selector) {
  const at = source.indexOf(`\n${selector} {`);
  assert.ok(at >= 0, `rule ${selector}`);
  return source.slice(at, source.indexOf("}", at) + 1);
}
function decl(block, prop) {
  const m = block.match(new RegExp(`(?:^|[;{\\s])${prop}:\\s*([^;]+);`));
  return m ? m[1].trim() : null;
}
const px = (value, vars = {}) => {
  if (value == null) return 0;
  const v = value.replace(/var\((--[\w-]+)(?:,\s*([^)]+))?\)/g, (_, name, fb) => vars[name] ?? fb ?? "0px");
  const calc = v.match(/^calc\((.+)\)$/);
  if (calc) return Function(`return (${calc[1].replace(/px/g, "")})`)();
  const n = parseFloat(v);
  assert.ok(Number.isFinite(n), `px value ${value}`);
  return n;
};

// --- Markup: the badge sits in the title row, the usage line below it -------------------------
const header = chat.match(/<header>([\s\S]*?)<\/header>/)[1];
assert.match(header, /<h1 class="title">[\s\S]*?<button type="button" class="pending-open" hidden/);
assert.ok(header.indexOf('class="pending-open"') < header.indexOf('class="chat-usage"'), "badge is in the row, not under it");
assert.ok(header.indexOf('class="pending-open"') < header.indexOf("</div>"), "badge is inside .header-row");

// --- Badge: fixed height, margin box 0px tall ----------------------------------------------------
const badge = rule(css, ".pending-open");
const vars = { "--ai-pending-badge-h": decl(badge, "--ai-pending-badge-h") };
const h = px(decl(badge, "height"), vars);
assert.equal(h, 24, "badge is a fixed 24px pill");
assert.equal(px(decl(badge, "max-height"), vars), h);
assert.equal(decl(badge, "box-sizing"), "border-box", "border is inside the 24px");
assert.equal(decl(badge, "align-self"), "center");
assert.equal(decl(badge, "line-height"), "1");
assert.ok(badge.indexOf("line-height: 1;") > badge.indexOf("font: inherit;"), "the font shorthand does not reset line-height");
const padding = decl(badge, "padding").split(/\s+/);
assert.equal(px(padding[0]), 0, "no block padding");
const marginBlock = px(decl(badge, "margin-block"), vars);
assert.equal(h + 2 * marginBlock, 0, "margin box adds no height to the row");
assert.match(decl(badge, "margin-inline"), /^auto 0$/, "pushed to the right, no extra margins");
assert.doesNotMatch(badge, /\bmargin(-top|-bottom)?:/);
const icon = rule(css, ".pending-open ha-icon");
assert.ok(px(decl(icon, "height")) <= h - 2, "icon fits inside the pill");

// --- Row: title keeps ellipsis (only horizontal effect), min-height covers the pill --------------
const row = rule(css, ".header-row");
assert.equal(decl(row, "align-items"), "center");
assert.ok(px(decl(row, "min-height")) >= h, "row has room for the pill even with an empty title");
const title = rule(css, ".header-row .title");
assert.equal(decl(title, "min-width"), "0");
assert.equal(decl(title, "text-overflow"), "ellipsis");
assert.equal(decl(title, "white-space"), "nowrap");

// --- Flex model: header height identical with and without badge ---------------------------------
// Row cross size = max(min-height, margin-box heights of the visible items).
const rowMin = px(decl(row, "min-height"));
const badgeBox = h + 2 * marginBlock;
const titleHeights = [20 * 1.2, 20 * 1.45, 24 * 1.5, 0]; // font sizes / line heights, empty title
const buttons = [[], [40], [40, 40, 40]]; // desktop (no buttons), narrow phone, app bar / compact
for (const t of titleHeights) {
  for (const b of buttons) {
    const without = Math.max(rowMin, t, ...b);
    const withBadge = Math.max(rowMin, t, ...b, badgeBox);
    assert.equal(withBadge, without, `title ${t}px, buttons ${b}`);
  }
}

// --- No theme / mode / preview override reintroduces height ----------------------------------------
for (const [name, source] of [["chat.css", css], ["chat-ha-composer.css", haCss]]) {
  const others = [...source.matchAll(/([^{}]*\.pending-open[^{}]*)\{([^}]*)\}/g)]
    .filter((m) => ![".pending-open", ".pending-open ha-icon"].includes(m[1].trim()));
  for (const [, sel, body] of others) {
    assert.doesNotMatch(body, /\b(padding|margin|height|min-height|font-size|line-height|border(-width)?)\s*:/, `${name}: ${sel.trim()} changes the badge box`);
  }
  const rows = [...source.matchAll(/([^{}]*\.header-row[^{}]*)\{([^}]*)\}/g)];
  for (const [, sel, body] of rows) {
    if (/^\s*\.header-row\s*$/.test(sel) || /\.title\s*$/.test(sel.trim())) continue;
    assert.doesNotMatch(body, /\b(height|min-height|max-height|padding-block|align-items)\s*:/, `${name}: ${sel.trim()} changes the row height`);
  }
}
assert.doesNotMatch(css, /prefers-color-scheme[^{]*\{[^}]*pending-open/, "no dark-only badge box");

// Swipe preview: the header is a clone of the real one, so the same rules apply.
assert.match(chat, /const head = headerEl \? stripPreviewIds\(headerEl\.cloneNode\(true\)\)/);
assert.doesNotMatch(css, /swipe-peek[^{]*(pending-open|header-row)/);

console.log("header badge layout ok");
