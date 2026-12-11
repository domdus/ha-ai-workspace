/**
 * Unread dots in the chat list: the header badge and the row dots come from the same rows.
 * Regression (1.6.4b28): rows built by paintSessionList got the unread flag before their item was
 * attached, so the badge showed a dot but no row did (pinned or not).
 * Run: node tests/test_unread_marks.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { paintRowUnread, unreadRowIds } from "../custom_components/ai_workspace/www/unread_marks.js";

// --- A tiny DOM: enough for class selectors and `.session-row[data-unread='1']` ---
class El {
  constructor(tag) {
    this.tag = tag;
    this.className = "";
    this.dataset = {};
    this.attrs = {};
    this.children = [];
    this.parent = null;
    this.title = "";
  }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
  }
  append(...kids) {
    for (const kid of kids) {
      kid.parent = this;
      this.children.push(kid);
    }
  }
  prepend(kid) {
    kid.parent = this;
    this.children.unshift(kid);
  }
  after(kid) {
    const list = this.parent.children;
    kid.parent = this.parent;
    list.splice(list.indexOf(this) + 1, 0, kid);
  }
  remove() {
    if (!this.parent) return;
    const list = this.parent.children;
    list.splice(list.indexOf(this), 1);
    this.parent = null;
  }
  matches(sel) {
    const m = /^\.([\w-]+)(?:\[data-(\w+)='(\w+)'\])?$/.exec(sel);
    if (!m) throw new Error(`selector not supported: ${sel}`);
    if (!this.className.split(" ").includes(m[1])) return false;
    return !m[2] || this.dataset[m[2]] === m[3];
  }
  querySelectorAll(sel) {
    const out = [];
    const walk = (el) => {
      for (const kid of el.children) {
        if (kid.matches(sel)) out.push(kid);
        walk(kid);
      }
    };
    walk(this);
    return out;
  }
  querySelector(sel) {
    return this.querySelectorAll(sel)[0] || null;
  }
}
const doc = { createElement: (tag) => new El(tag) };

function row(id, { pinned = false, attachFirst = true, unread = false } = {}) {
  const r = new El("div");
  r.className = "session-row";
  r.dataset.sessionId = id;
  r.dataset.pinned = pinned ? "1" : "0";
  const item = new El("div");
  item.className = "session session-plain";
  const text = new El("span");
  text.className = "item-text";
  item.append(text);
  if (attachFirst) {
    r.append(item);
    paintRowUnread(r, unread, "unread reply", doc);
  } else {
    // The old order in sessionRow: flag first, item later.
    paintRowUnread(r, unread, "unread reply", doc);
    r.append(item);
  }
  return r;
}
const dotOf = (r) => r.querySelector(".unread-dot");

// The old bug: flagged before the item existed → flag without a dot. The badge source repairs it.
{
  const list = new El("div");
  const pinned = row("p1", { pinned: true, attachFirst: false, unread: true });
  const plain = row("c1", { attachFirst: false, unread: true });
  list.append(pinned, plain, row("c2"));
  assert.equal(pinned.dataset.unread, "1");
  assert.equal(dotOf(pinned), null, "reproduces the bug: flag set, no dot");
  assert.deepEqual(unreadRowIds(list, "unread reply", doc), ["p1", "c1"]);
  assert.ok(dotOf(pinned) && dotOf(plain), "pinned and normal rows get their dot");
  assert.equal(dotOf(pinned).attrs["aria-label"], "unread reply");
  const text = pinned.querySelector(".item-text");
  assert.equal(text.parent.children[text.parent.children.indexOf(text) + 1], dotOf(pinned), "dot right after the title");
}

// Badge ⇔ some row shows a dot, also for rows far down the list (all rows are in the DOM).
{
  const list = new El("div");
  for (let i = 0; i < 60; i++) list.append(row(`c${i}`, { unread: i === 57 }));
  assert.deepEqual(unreadRowIds(list, "", doc), ["c57"]);
  assert.ok(dotOf(list.children[57]));
  for (const r of list.children) assert.equal(Boolean(dotOf(r)), r.dataset.unread === "1");
}

// Live: a reply arrives (dot on), the chat is read (dot off, badge off); no duplicate dots.
{
  const list = new El("div");
  const r = row("a");
  list.append(r);
  assert.deepEqual(unreadRowIds(list, "", doc), []);
  paintRowUnread(r, true, "x", doc);
  paintRowUnread(r, true, "x", doc);
  assert.equal(r.querySelectorAll(".unread-dot").length, 1);
  assert.deepEqual(unreadRowIds(list, "", doc), ["a"]);
  paintRowUnread(r, false, "x", doc);
  assert.equal(dotOf(r), null);
  assert.equal(r.dataset.unread, "0");
  assert.deepEqual(unreadRowIds(list, "", doc), []);
  assert.deepEqual(unreadRowIds(null), []);
}

// --- chat.js uses this as its one source ---
const www = new URL("../custom_components/ai_workspace/www/", import.meta.url);
const chat = readFileSync(new URL("chat.js", www), "utf8");
const css = readFileSync(new URL("chat.css", www), "utf8");
assert.ok(chat.includes("await import(`./unread_marks.js${CACHE}`)"));
assert.ok(chat.includes('paintUnreadMark(row, on, t("unread_reply"))'));
assert.ok(chat.includes('unreadRowIds(sessionsEl, t("unread_reply"))'), "badge counts rows that show a dot");
const rowFn = chat.slice(chat.indexOf("function sessionRow(session)"), chat.indexOf("function paintSessionList("));
assert.ok(
  rowFn.indexOf("if (session.unread && !openHere) paintRowUnread(row, true);") > rowFn.indexOf("row.append(item);"),
  "the row's dot is painted after its item is attached",
);
assert.equal((rowFn.match(/paintRowUnread\(/g) || []).length, 1);
// Swipe order reads the same rows.
assert.ok(chat.includes('unread: row.dataset.unread === "1"'));
// Visible in light and dark theme: the HA primary colour, no theme rule hides it.
const dotCss = css.slice(css.indexOf(".unread-dot {"), css.indexOf("}", css.indexOf(".unread-dot {")));
assert.match(dotCss, /background: var\(--primary-color\);/);
assert.doesNotMatch(css, /\.unread-dot[^{]*\{[^}]*(display: none|visibility: hidden|opacity: 0)/);

console.log("unread marks ok");
