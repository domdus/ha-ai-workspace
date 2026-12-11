/**
 * Bare URLs in replies follow GFM autolink rules: trailing `**`, `_`, `.`, `,`, unbalanced `)`
 * are not part of the URL, code stays untouched, HA-internal links are still rewritten.
 * Run: node tests/test_autolink_trailing.mjs
 */
import { readFileSync } from "node:fs";

const src = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
const grab = (name) => {
  const start = src.indexOf(name);
  if (start < 0) throw new Error(`missing ${name}`);
  let depth = 0;
  for (let i = src.indexOf("{", start); i < src.length; i++) {
    if (src[i] === "{") depth++;
    if (src[i] === "}" && --depth === 0) return src.slice(start, i + 1);
  }
  throw new Error(`missing ${name}`);
};
const line = (name) => {
  const start = src.indexOf(name);
  if (start < 0) throw new Error(`missing ${name}`);
  return src.slice(start, src.indexOf(";\n", start) + 1);
};
const window = { location: { origin: "https://ha.example.com" } };
const api = new Function(
  "window",
  [
    line("const URL_TRAILING ="),
    line("const HOST_LABEL ="),
    line("const VALID_HOST ="),
    grab("function splitBareUrl("),
    grab("function validUrlHost("),
    grab("function cleanAutolink("),
    // HA path rewriting stubbed to identity except one known redirect.
    "function rewriteHaPath(p) { return p === '/config/entities/light.x' ? '/config/devices/device/abc' : p; }",
    grab("function haAppPath("),
    grab("function rewriteHaHref("),
    grab("function rewriteBareUrls("),
    "return { splitBareUrl, validUrlHost, rewriteHaHref, rewriteBareUrls, cleanAutolink };",
  ].join("\n"),
)(window);

let failed = 0;
const eq = (got, want, label) => {
  const pass = got === want;
  if (!pass) failed++;
  console.log(`${pass ? "ok" : "FAIL"} ${label}${pass ? "" : `\n   got:  ${JSON.stringify(got)}\n   want: ${JSON.stringify(want)}`}`);
};
const md = api.rewriteBareUrls;

eq(md("**https://a.b**"), "**https://a.b**", "bold bare URL keeps clean URL");
eq(md("**https://agent-worker.dmzn.de**/"), "**https://agent-worker.dmzn.de**/", "bold URL followed by /");
eq(md("**https://a.b/x**,"), "**https://a.b/x**,", "bold URL with path and comma");
eq(md("see https://a.b."), "see https://a.b.", "trailing period");
eq(md("(https://a.b)"), "(https://a.b)", "parenthesised");
eq(md("_https://a.b_"), "_https://a.b_", "italic underscore");
eq(md("<https://a.b>"), "<https://a.b>", "angle autolink");
eq(md("`https://a.b**`"), "`https://a.b**`", "code span untouched");
eq(md("```\ncurl https://ha.example.com/config/entities/light.x\n```"), "```\ncurl https://ha.example.com/config/entities/light.x\n```", "fenced code untouched");
eq(md("https://en.wikipedia.org/wiki/Foo_(bar)"), "https://en.wikipedia.org/wiki/Foo_(bar)", "balanced paren kept");
eq(md("open https://ha.example.com/config/entities/light.x now"), "open /config/devices/device/abc now", "HA-internal bare link rewritten");
eq(md("**https://ha.example.com/lovelace/0**"), "**/lovelace/0**", "HA-internal bold link rewritten, delimiters kept outside");
eq(md("[Light](https://ha.example.com/config/entities/light.x)"), "[Light](/config/devices/device/abc)", "HA-internal markdown link rewritten");
eq(md("[Site](https://a.b)"), "[Site](https://a.b)", "external markdown link unchanged");
eq(md("go https://a**b.c"), "go https://a**b.c", "invalid host left as written");
eq(api.rewriteHaHref("https://a.b**"), "https://a.b**", "invalid host never encoded");
eq(api.validUrlHost("https://a.b**"), false, "host with * invalid");
eq(api.validUrlHost("https://xn--bcher-kva.de:8123/x"), true, "normal host valid");
eq(JSON.stringify(api.splitBareUrl("https://a.b/x**,")), JSON.stringify({ url: "https://a.b/x", tail: "**,", invalid: false }), "split tail");

// Rendered anchor safety net.
class Node {
  constructor(text) {
    this.textContent = text;
    this.parentNode = { };
    this.ownerDocument = { createTextNode: (t) => ({ text: t }) };
    this.after_ = [];
  }
}
const anchor = (href, text) => {
  const a = new Node(text);
  a.attrs = { href };
  a.getAttribute = (k) => a.attrs[k];
  a.setAttribute = (k, v) => (a.attrs[k] = v);
  a.after = (n) => a.after_.push(n.text);
  a.replaceWith = (n) => (a.replaced = n.text);
  return a;
};
let a = anchor("https://agent-worker.dmzn.de%2A%2A/", "https://agent-worker.dmzn.de**");
eq(api.cleanAutolink(a), true, "anchor kept");
eq(a.attrs.href, "https://agent-worker.dmzn.de", "anchor href cleaned");
eq(a.textContent, "https://agent-worker.dmzn.de", "anchor text cleaned");
eq(a.after_.join(""), "**", "delimiters moved behind the link");
a = anchor("https://a**b.c/", "https://a**b.c");
eq(api.cleanAutolink(a), false, "invalid host unlinked");
eq(a.replaced, "https://a**b.c", "original text kept");
a = anchor("https://a.b/x", "Site");
api.cleanAutolink(a);
eq(a.attrs.href, "https://a.b/x", "normal link untouched");

if (failed) {
  console.error(`${failed} failed`);
  process.exit(1);
}
