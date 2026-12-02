/**
 * Steered messages show where they went into the reply (steer_state.js paintPlan): the reply
 * splits there, part 1 above the message, the rest below; one turn, one row at the end.
 * Run: node tests/test_steer_inline.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { joinTurnText, paintPlan, steerAt, turnSegments } from "../custom_components/ai_workspace/www/steer_state.js";
import { replyRows } from "../custom_components/ai_workspace/www/reply_meta.js";

const tool = (name) => ({ name, phase: "end", text: name });
const ask = { role: "user", content: "Lights?", events: [], created_at: "t0" };
const reply = {
  role: "assistant",
  content: "Checking the kitchen.\n\nKitchen is on. Now the hall too.\n\nHall is on.",
  events: [tool("a"), tool("b"), tool("c")],
  created_at: "t3",
};

// Old turns (no position): unchanged order, nothing split.
{
  const old = { role: "user", content: "Also the hall", events: [{ type: "steer", id: "s1" }], created_at: "t1" };
  assert.equal(steerAt(old.events), null);
  const plan = paintPlan([ask, old, reply]);
  assert.deepEqual(plan.map((m) => [m.role, m.part]), [["user", false], ["user", false], ["assistant", false]]);
  assert.equal(plan[2].content, reply.content);
  assert.deepEqual(plan[2].events, reply.events);
}

// One steer: text and steps before it above, the rest below.
{
  const steer = {
    role: "user",
    content: "Also the hall",
    events: [{ type: "steer", id: "s1", at: { chars: 21, tools: 1, before: "Checking the kitchen." } }],
    created_at: "t1",
  };
  const plan = paintPlan([ask, steer, reply]);
  assert.deepEqual(
    plan.map((m) => [m.role, m.part, m.content]),
    [
      ["user", false, "Lights?"],
      ["assistant", true, "Checking the kitchen."],
      ["user", false, "Also the hall"],
      ["assistant", false, "Kitchen is on. Now the hall too.\n\nHall is on."],
    ],
  );
  assert.deepEqual(plan[1].events.map((e) => e.name), ["a"]);
  assert.deepEqual(plan[3].events.map((e) => e.name), ["b", "c"]);
  assert.equal(plan[1].createdAt, "", "a part has no time of its own");
  assert.equal(plan[3].createdAt, "t3");
  // Copy / read aloud: the whole reply, without the steered message.
  assert.equal(joinTurnText([plan[1].content, plan[3].content]), reply.content);
}

// Two steers: two splits, in order; the anchor wins over a drifted character count.
{
  const s1 = { role: "user", content: "Hall", events: [{ type: "steer", id: "s1", at: { chars: 5, tools: 1, before: "the kitchen." } }] };
  const s2 = { role: "user", content: "Porch", events: [{ type: "steer", id: "s2", at: { chars: 50, tools: 2, before: "the hall too." } }] };
  const error = { ...reply, events: [...reply.events, { type: "interrupted" }] };
  const plan = paintPlan([ask, s1, s2, error]);
  assert.deepEqual(
    plan.map((m) => [m.role, m.part, m.content]),
    [
      ["user", false, "Lights?"],
      ["assistant", true, "Checking the kitchen."],
      ["user", false, "Hall"],
      ["assistant", true, "Kitchen is on. Now the hall too."],
      ["user", false, "Porch"],
      ["assistant", false, "Hall is on."],
    ],
  );
  assert.deepEqual(plan[3].events.map((e) => e.name), ["b"]);
  assert.deepEqual(plan[5].events.map((e) => e.type || e.name), ["c", "interrupted"], "cut note stays at the end");
}

// A steer before any output: no empty part; a steer with no reply after it paints as is.
{
  const s0 = { role: "user", content: "Hall", events: [{ type: "steer", id: "s0", at: { chars: 0, tools: 0 } }] };
  assert.deepEqual(paintPlan([ask, s0, reply]).map((m) => m.part), [false, false, false]);
  assert.deepEqual(paintPlan([ask, s0]).map((m) => m.content), ["Lights?", "Hall"]);
  const parts = turnSegments("abc", [], [{ chars: 99, tools: 9, before: "" }]);
  assert.deepEqual(parts.map((p) => p.text), ["abc", ""]);
}

// One action row per turn: a part is not an entry, the reply's entry carries the whole text.
{
  const entries = [
    { role: "user", text: "Lights?" },
    { role: "user", text: "Also the hall" },
    { role: "assistant", text: joinTurnText(["Checking the kitchen.", "Hall is on."]) },
  ];
  const rows = replyRows(entries);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].index, 2);
  assert.equal(rows[0].text, "Checking the kitchen.\n\nHall is on.");
}

// The page: parts have no row, the live reply splits at the "injected" event (also replayed).
{
  const chat = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
  assert.match(chat, /filter\(\(bubble\) => !bubble\.classList\.contains\("reply-part"\)\)/);
  assert.match(chat, /function splitLiveReply\(live\)/);
  assert.match(chat, /data\?\.state === "injected" && data\.id\) paintSteered/);
  assert.match(chat, /paintPlan\(messages\.slice\(from, to\)\)/);
  assert.match(chat, /function replyTextOf\(bubble\) \{\n    return turnText\(bubble\)\.trim\(\);/);
}

console.log("steer inline ok");
