/**
 * Sidebar chat search (1.6.5b17): a hidden search box never leaves the list filtered.
 * Closing the box (icon, Escape, sidebar closed / collapsed), emptying it or its ✕ show all chats
 * at once; a late search answer cannot filter again; reopening starts empty; the swipe carousel
 * and the session cache only ever see the full list.
 * Run: node tests/test_chat_search.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  createSearchState,
  clearSearchFilter,
  searchQuery,
} from "../custom_components/ai_workspace/www/chat_search.js";

const WWW = new URL("../custom_components/ai_workspace/www/", import.meta.url);
const chat = readFileSync(new URL("chat.js", WWW), "utf8");
const css = readFileSync(new URL("chat.css", WWW), "utf8");
const i18n = readFileSync(new URL("i18n.js", WWW), "utf8");

function fn(name) {
  const start = chat.indexOf(`function ${name}(`);
  assert.ok(start >= 0, `${name} missing`);
  const open = chat.indexOf("{", chat.indexOf(")", start));
  let depth = 0;
  for (let i = open; i < chat.length; i += 1) {
    if (chat[i] === "{") depth += 1;
    else if (chat[i] === "}" && --depth === 0) return chat.slice(start, i + 1);
  }
  throw new Error(`${name} unbalanced`);
}

const ALL = [
  { id: "a", title: "Sicherheits-Audit Heimnetz", pinned: true },
  { id: "b", title: "Startup phase blocked" },
  { id: "c", title: "Licht Wohnzimmer" },
  { id: "d", title: "Heizung" },
];
const HITS = ALL.slice(0, 2);

// --- query
assert.equal(searchQuery("  NC "), "NC");
assert.equal(searchQuery(null), "");

// --- state: newest request wins, an aborted one never paints
{
  const s = createSearchState();
  const first = s.begin("N");
  const second = s.begin("NC");
  assert.equal(first.signal.aborted, true, "an older request is aborted");
  assert.equal(s.current(first), false);
  assert.equal(s.current(second), true);
  assert.equal(s.busy, true);
  s.done(first);
  assert.equal(s.busy, true, "an old answer does not end the newest request");
  s.done(second);
  assert.equal(s.busy, false);
}

// --- the bug: "NC" typed, two hits shown, box closed -> all chats at once
{
  const s = createSearchState();
  const t = s.begin("NC");
  s.done(t);
  s.painted("NC");
  assert.equal(s.filtered, true);
  const next = clearSearchFilter(s, { cached: ALL });
  assert.deepEqual(next.paint, ALL, "the cached full list is painted right away");
  assert.equal(next.reload, true, "and a fresh full list is loaded");
  assert.equal(s.filtered, false);
}

// --- closed while the search is still on its way: the late answer is ignored
{
  const s = createSearchState();
  const t = s.begin("NC");
  const next = clearSearchFilter(s, { cached: ALL });
  assert.equal(t.signal.aborted, true, "the request is aborted");
  assert.equal(s.current(t), false, "a late answer cannot re-apply the filter");
  assert.equal(next.reload, true);
  assert.equal(next.paint, null, "nothing filtered on screen yet");
}

// --- closed with only the debounce timer pending
{
  const s = createSearchState();
  const next = clearSearchFilter(s, { pending: true, cached: ALL });
  assert.equal(next.reload, true);
}

// --- nothing to undo: no extra request
{
  const s = createSearchState();
  s.painted("");
  assert.deepEqual(clearSearchFilter(s, { cached: ALL }), { paint: null, reload: false });
}

// --- no cached list yet: reload only, the filtered rows stay until the full list arrives
{
  const s = createSearchState();
  s.painted("NC");
  const next = clearSearchFilter(s, { cached: [] });
  assert.equal(next.paint, null);
  assert.equal(next.reload, true);
}

// --- a simulated run: type, results, close, late answer
{
  const s = createSearchState();
  let shown = ALL;
  const paint = (list, q = "") => {
    shown = list;
    s.painted(q);
  };
  const t1 = s.begin("NC");
  const next = clearSearchFilter(s, { cached: ALL });
  if (next.paint) paint(next.paint);
  const t2 = s.begin("");
  if (s.current(t1)) paint(HITS, "NC"); // late search answer
  if (s.current(t2)) paint(ALL, "");
  assert.deepEqual(shown, ALL);
  assert.equal(s.filtered, false);
}

// --- chat.js wiring
assert.match(chat, /await import\(`\.\/chat_search\.js\$\{CACHE\}`\)/);
assert.doesNotMatch(chat, /function hideSearch\(/, "no way to hide the box but keep the filter");
assert.doesNotMatch(chat, /sessionsLoad/, "requests run through the search state");

const setOpen = fn("setSearchOpen");
assert.match(setOpen, /searchInput\.value = ""/, "closing empties the field (reopen starts empty)");
assert.match(setOpen, /dropSearchFilter\(\)/, "closing drops the filter");

const drop = fn("dropSearchFilter");
assert.match(drop, /clearSearchFilter\(searchState/);
assert.match(drop, /paintSessionList\(next\.paint\)/, "full list at once");
assert.match(drop, /clearTimeout\(searchTimer\)/, "a pending debounce cannot search afterwards");

const lost = fn("searchLostFocus");
assert.match(lost, /if \(searchQuery\(searchInput\.value\)\) return;/, "a box with a query stays visible on blur");
assert.match(lost, /setSearchOpen\(false\)/, "an empty box closes for real");

const load = fn("loadSessions");
assert.match(load, /searchBox && !searchBox\.hidden \? searchQuery/, "a hidden box never sends ?q=");
assert.match(load, /searchState\.begin\(query\)/);
assert.match(load, /signal: ticket\.signal/, "the request can be aborted");
assert.ok((load.match(/searchState\.current\(ticket\)/g) || []).length >= 2, "checked after fetch and after json");
assert.match(load, /if \(!query\) \{\s*cachedSessions = sessions;\s*writeSessionCache\(sessions\);/, "only full lists reach the cache");

assert.match(fn("paintSessionList"), /searchState\.painted\(query\)/);
assert.match(fn("setNavOpen"), /if \(!open && wrap\.classList\.contains\("nav-open"\)\) setSearchOpen\(false\)/, "closing the sidebar clears the search");
assert.match(fn("toggleNav"), /if \(collapsed\) setSearchOpen\(false\)/, "collapsing the sidebar clears the search");
assert.match(fn("swipeChatsList"), /!searchState\.filtered/, "carousel uses the full list while rows are filtered");
assert.match(fn("refreshSessions"), /searchActive\(\)/);
assert.match(fn("syncSearchIcon"), /searchState\.filtered/);

// The search state must exist before setNavOpen can run at start-up (no TDZ).
assert.ok(chat.indexOf("const searchState = createSearchState()") < chat.indexOf("setNarrow(options.narrow);"));
assert.ok(chat.indexOf("const MIN_CHATS_FOR_SEARCH") < chat.indexOf("setNarrow(options.narrow);"));
assert.ok(chat.indexOf("let searchTimer") < chat.indexOf("setNarrow(options.narrow);"));

// Input emptied (typed away or the field's ✕): no 200 ms wait.
const onInput = chat.slice(chat.indexOf('searchInput?.addEventListener("input"'));
assert.match(onInput.slice(0, 500), /if \(!searchQuery\(searchInput\.value\)\) \{\s*dropSearchFilter\(\);/);

// Own ✕ inside the field
assert.match(chat, /class="nav-search-clear" aria-label="\$\{t\("clear_search"\)\}"/);
assert.match(chat, /searchClear\?\.addEventListener\("click"/);
assert.match(css, /\.nav-search-clear\[hidden\]/);
assert.match(css, /::-webkit-search-cancel-button/);
assert.equal((i18n.match(/^\s+clear_search: "/gm) || []).length, (i18n.match(/^\s+search_chats: "/gm) || []).length);

console.log("chat search: ok");
