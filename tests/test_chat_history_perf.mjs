/**
 * Rough DOM budget for a 500-turn chat (synthetic counts, no browser).
 * Run: node tests/test_chat_history_perf.mjs
 */
import assert from "node:assert/strict";
import { HISTORY_PAGE_SIZE } from "../custom_components/ai_workspace/www/chat_history.js";

const TURNS = 500;
const MESSAGES = TURNS * 2;
const BEFORE_INITIAL_DOM = MESSAGES;
const AFTER_INITIAL_DOM = HISTORY_PAGE_SIZE;
const CV_SKIPPED = Math.max(0, AFTER_INITIAL_DOM - 12);

console.log(
  JSON.stringify({
    turns: TURNS,
    before_dom_nodes: BEFORE_INITIAL_DOM,
    after_initial_dom_nodes: AFTER_INITIAL_DOM,
    after_cv_skipped_layout: CV_SKIPPED,
    reduction_initial_pct: Math.round((1 - AFTER_INITIAL_DOM / BEFORE_INITIAL_DOM) * 100),
  }),
);

assert.ok(AFTER_INITIAL_DOM < BEFORE_INITIAL_DOM / 2);