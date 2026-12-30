/**
 * Copy button on code blocks (code_copy.js): one button per fenced block, also after HA
 * re-renders or restores cached HTML (swipe preview, chat load), the copied text is exactly the
 * block's content, the button shows "copied" briefly, inline code and the rest stay untouched,
 * and chat.js wires it into every rendered reply.
 * Run: node tests/test_code_copy.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { codeBlockText, decorateCodeBlocks, watchCodeBlocks } from "../custom_components/ai_workspace/www/code_copy.js";
import { I18N } from "../custom_components/ai_workspace/www/i18n.js";

// --- minimal DOM -------------------------------------------------------------------------
class Node {
  constructor(name, doc) {
    this.localName = name;
    this.ownerDocument = doc;
    this.childNodes = [];
    this.parentElement = null;
    this.attrs = {};
    this._text = "";
    const set = new Set();
    this.classList = {
      contains: (c) => set.has(c),
      add: (c) => set.add(c),
      remove: (c) => set.delete(c),
      toggle: (c, on) => (on ? set.add(c) : set.delete(c)),
    };
    this._classes = set;
  }
  set className(v) {
    this._classes.clear();
    String(v).split(/\s+/).filter(Boolean).forEach((c) => this._classes.add(c));
  }
  get className() {
    return [...this._classes].join(" ");
  }
  get children() {
    return this.childNodes;
  }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
  }
  getAttribute(k) {
    return this.attrs[k] ?? null;
  }
  get textContent() {
    return this._text + this.childNodes.map((c) => c.textContent).join("");
  }
  set textContent(v) {
    this.childNodes = [];
    this._text = String(v);
  }
  appendChild(c) {
    c.remove();
    c.parentElement = this;
    this.childNodes.push(c);
    return c;
  }
  append(...cs) {
    cs.forEach((c) => this.appendChild(c));
  }
  insertBefore(c, ref) {
    c.remove();
    c.parentElement = this;
    this.childNodes.splice(this.childNodes.indexOf(ref), 0, c);
    return c;
  }
  before(c) {
    this.parentElement.insertBefore(c, this);
  }
  remove() {
    const p = this.parentElement;
    if (!p) return;
    p.childNodes.splice(p.childNodes.indexOf(this), 1);
    this.parentElement = null;
  }
  *walk() {
    for (const c of this.childNodes) {
      yield c;
      yield* c.walk();
    }
  }
  matches(sel) {
    if (sel.startsWith(".")) return this.classList.contains(sel.slice(1));
    return this.localName === sel;
  }
  querySelectorAll(sel) {
    return [...this.walk()].filter((n) => n.matches(sel));
  }
  querySelector(sel) {
    if (sel.startsWith(":scope > ")) return this.childNodes.find((n) => n.matches(sel.slice(9))) || null;
    return this.querySelectorAll(sel)[0] || null;
  }
}
const doc = { createElement: (name) => new Node(name, doc) };
const el = (name, cls, text) => {
  const n = doc.createElement(name);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
};
const block = (code) => {
  const pre = el("pre");
  pre.appendChild(el("code", "language-yaml", code));
  return pre;
};
const labels = { copy: "Code kopieren", copied: "Kopiert" };

// --- raw text ------------------------------------------------------------------------------
{
  const raw = "automation:\n  - alias: Test\n\n    trigger:  []\t";
  // marked renders `<pre><code class="language-yaml">…\n</code></pre>`: the label is a class only.
  assert.equal(codeBlockText(block(`${raw}\n`)), raw, "exact content, indentation, blank lines and tabs kept");
  assert.equal(codeBlockText(block("a\n\n")), "a\n", "only the one newline marked adds is dropped");
  assert.equal(codeBlockText(block("")), "");
}

// --- one button per block, idempotent ------------------------------------------------------
{
  const root = el("div");
  const p = el("p", "", "Text with ");
  p.appendChild(el("code", "", "inline"));
  const quote = el("blockquote", "", "quoted");
  const table = el("table");
  root.append(p, block("one\n"), quote, block("two\n"), table);
  assert.equal(decorateCodeBlocks(root, labels), 2);
  assert.equal(decorateCodeBlocks(root, labels), 0, "a second pass adds nothing");
  const buttons = root.querySelectorAll(".aiw-code-copy");
  assert.equal(buttons.length, 2, "no double buttons");
  assert.equal(root.querySelectorAll(".aiw-code-block").length, 2);
  // Inline code, blockquote, table untouched.
  assert.equal(p.querySelectorAll("button").length, 0);
  assert.equal(quote.parentElement, root);
  assert.equal(table.parentElement, root);
  assert.equal(root.childNodes[2], quote);
  const btn = buttons[0];
  assert.equal(btn.localName, "button");
  assert.equal(btn.attrs.type, "button");
  assert.equal(btn.attrs["aria-label"], "Code kopieren");
  assert.equal(btn.querySelector("ha-icon").attrs.icon, "mdi:content-copy");
  // The button is outside <pre>: the code's text has no label in it.
  assert.equal(codeBlockText(root.querySelectorAll("pre")[0]), "one");

  // HTML restored from HA's render cache with a "copied" button and a stray duplicate.
  const wrap = root.querySelectorAll(".aiw-code-block")[1];
  const stale = wrap.querySelector(".aiw-code-copy");
  stale.classList.add("copied");
  const dup = el("button", "aiw-code-copy");
  wrap.insertBefore(dup, wrap.querySelector("pre"));
  decorateCodeBlocks(root, labels);
  assert.equal(wrap.querySelectorAll(".aiw-code-copy").length, 1, "duplicate removed");
  assert.equal(stale.classList.contains("copied"), false, "cached 'copied' state reset");
}

// --- click copies, shows "copied", resets ---------------------------------------------------
{
  const shadow = el("#shadow");
  let listener;
  shadow.addEventListener = (type, fn) => {
    assert.equal(type, "click");
    listener = fn;
  };
  const inner = el("ha-markdown-element");
  shadow.appendChild(inner);
  inner.appendChild(block("  x = 1\n  y = 2\n"));
  const md = el("ha-markdown");
  md.shadowRoot = shadow;
  const copies = [];
  globalThis.MutationObserver = undefined;
  watchCodeBlocks(md, () => labels, async (text) => copies.push(text));
  watchCodeBlocks(md, () => labels, async (text) => copies.push(text));
  assert.equal(shadow.querySelectorAll(".aiw-code-copy").length, 1, "watching twice adds one button");
  const btn = shadow.querySelector(".aiw-code-copy");
  const icon = btn.querySelector("ha-icon");
  let stopped = false;
  await listener({ composedPath: () => [icon, btn, shadow], preventDefault() {}, stopPropagation() { stopped = true; } });
  assert.deepEqual(copies, ["  x = 1\n  y = 2"]);
  assert.ok(stopped);
  assert.ok(btn.classList.contains("copied"));
  assert.equal(btn.attrs["aria-label"], "Kopiert");
  assert.equal(icon.attrs.icon, "mdi:check");
  assert.equal(btn.querySelector(".aiw-code-copy-label").textContent, "Kopiert");
  await new Promise((r) => setTimeout(r, 1700));
  assert.equal(btn.classList.contains("copied"), false);
  assert.equal(icon.attrs.icon, "mdi:content-copy");
  // Clicks elsewhere (links, text) are left alone.
  let prevented = false;
  await listener({ composedPath: () => [el("a"), shadow], preventDefault() { prevented = true; }, stopPropagation() {} });
  assert.equal(prevented, false);
  assert.equal(copies.length, 1);
}

// --- wiring and strings -------------------------------------------------------------------
{
  const chat = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
  const setMd = chat.slice(chat.indexOf("function setMarkdown("), chat.indexOf("function fillHaMarkdown("));
  assert.match(setMd, /watchCodeBlocks\(el,/, "every rendered reply (stored chats, stream, preview, overlay) is watched");
  assert.match(chat, /codeCopy\.copy = \(text\) => copyText\(text\)/, "uses copyText with the execCommand fallback");
  assert.match(chat, /replyActionButton\("copy", "mdi:content-copy", t\("copy_reply"\)\)/, "whole-reply copy unchanged");
  for (const [lang, strings] of Object.entries(I18N)) {
    assert.ok(strings.copy_code, `${lang}: copy_code`);
    assert.ok(strings.copied, `${lang}: copied`);
  }
  assert.equal(I18N.de.copy_code, "Code kopieren");
}

console.log("code copy ok");
