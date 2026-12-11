/**
 * Automatic notices of background worker jobs (1.6.4b7): drawn as a small system chip, and an idle
 * open chat follows a reply Home Assistant started by itself.
 * Run: node tests/test_job_notice.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  JOB_NOTICE,
  noticeOf,
  noticeRows,
  noticeLabelKey,
  noticeSignature,
  busyIds,
  shouldFollow,
  isNoticeEvent,
} from "../custom_components/ai_workspace/www/job_notice.js";
import { I18N } from "../custom_components/ai_workspace/www/i18n.js";

const notice = {
  type: JOB_NOTICE,
  jobs: [
    { job_id: "115cc5e5b7f14cba", state: "completed", text: "Worker-Job 115cc5e5 abgeschlossen: domain set up" },
    { job_id: "115cc5e5b7f14cba", state: "input_required", text: "Worker-Job 115cc5e5 wartet auf Freigabe: ssh root@router sh -s" },
  ],
};

// Found in a stored message's events; plain user messages have none.
assert.equal(noticeOf([{ type: "image" }, notice]), notice);
assert.equal(noticeOf([{ type: "image" }]), null);
assert.equal(noticeOf(null), null);
assert.equal(noticeOf([{ type: JOB_NOTICE }]), null);
assert.ok(isNoticeEvent(notice) && !isNoticeEvent({ type: "tool" }));

// One chip row per job, with the translated label key, the short job id and the detail.
assert.deepEqual(noticeRows(notice), [
  { label: "job_notice_done", job: "115cc5e5", detail: "domain set up", title: notice.jobs[0].text, state: "completed" },
  {
    label: "job_notice_approval",
    job: "115cc5e5",
    detail: "ssh root@router sh -s",
    title: notice.jobs[1].text,
    state: "input_required",
  },
]);
assert.equal(noticeLabelKey("failed"), "job_notice_failed");
assert.equal(noticeLabelKey("cancelled"), "job_notice_cancelled");
assert.equal(noticeLabelKey("whatever"), "job_notice_auto");
assert.equal(noticeSignature(notice), "115cc5e5b7f14cba:completed,115cc5e5b7f14cba:input_required");

// Labels exist and are translated (German: "Worker-Job fertig").
assert.equal(I18N.de.job_notice_done, "Worker-Job fertig");
assert.equal(I18N.en.job_notice_done, "Worker job finished");
assert.equal(I18N.de.job_notice_approval, "Worker-Job wartet auf Freigabe");

// The pending poll says which chats run a reply; an idle open chat follows its own.
const busy = busyIds(" chat-1, chat-2 ,,");
assert.deepEqual([...busy], ["chat-1", "chat-2"]);
assert.equal(busyIds(null).size, 0);
assert.ok(shouldFollow({ busy, sessionId: "chat-1", streaming: false, liveStream: false }));
assert.ok(!shouldFollow({ busy, sessionId: "chat-3", streaming: false, liveStream: false }));
assert.ok(!shouldFollow({ busy, sessionId: "chat-1", streaming: true, liveStream: false }));
assert.ok(!shouldFollow({ busy, sessionId: "chat-1", streaming: false, liveStream: true }));
assert.ok(!shouldFollow({ busy, sessionId: "", streaming: false, liveStream: false }));

// chat.js draws the notice as a chip, never as a user bubble, and follows a reply it did not send.
const chat = readFileSync(new URL("../custom_components/ai_workspace/www/chat.js", import.meta.url), "utf8");
assert.match(chat, /bubble user job-notice/);
assert.match(chat, /const notice = role === "user" \? noticeOf\(events\) : null;/);
assert.match(chat, /name === "job_notice"/);
assert.match(chat, /X-AI-Workspace-Busy/);
const css = readFileSync(new URL("../custom_components/ai_workspace/www/chat.css", import.meta.url), "utf8");
assert.match(css, /\.bubble\.user\.job-notice::before/);

console.log("job notice: ok");
