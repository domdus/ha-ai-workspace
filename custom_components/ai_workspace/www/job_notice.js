// Automatic notices of background worker jobs (job_followup.py, 1.6.4b7).
// Home Assistant starts a turn in the chat with a short notice ("Worker-Job 115cc5e5 abgeschlossen: ...")
// when a background job of that chat ends or waits for a new approval. The notice is stored as a
// message with a "job_notice" event; the page draws it as a small system chip, never as a user bubble.
// No DOM here, so tests run it in Node.

export const JOB_NOTICE = "job_notice";

// The notice event of a stored message (or a live event), or null.
export function noticeOf(events) {
  if (!Array.isArray(events)) return null;
  const found = events.find((event) => event && event.type === JOB_NOTICE && Array.isArray(event.jobs));
  return found || null;
}

export function isNoticeEvent(event) {
  return Boolean(event && event.type === JOB_NOTICE);
}

const LABELS = {
  completed: "job_notice_done",
  failed: "job_notice_failed",
  cancelled: "job_notice_cancelled",
  input_required: "job_notice_approval",
};

export function noticeLabelKey(state) {
  return LABELS[String(state || "")] || "job_notice_auto";
}

// One row per job: { label (i18n key), job (8 chars), detail, title }.
export function noticeRows(notice) {
  const rows = [];
  for (const job of notice?.jobs || []) {
    if (!job) continue;
    const text = String(job.text || "").trim();
    const colon = text.indexOf(": ");
    rows.push({
      label: noticeLabelKey(job.state),
      job: String(job.job_id || "").slice(0, 8),
      detail: colon >= 0 ? text.slice(colon + 2).trim() : "",
      title: text,
      state: String(job.state || ""),
    });
  }
  return rows;
}

// Same notice twice (live event, then the stored message)? Compared by its jobs and states.
export function noticeSignature(notice) {
  return (notice?.jobs || []).map((job) => `${job?.job_id || ""}:${job?.state || ""}`).join(",");
}

// Chats with a running reply, from the pending approvals poll (header X-AI-Workspace-Busy).
export function busyIds(header) {
  return new Set(
    String(header || "")
      .split(",")
      .map((part) => part.trim())
      .filter(Boolean),
  );
}

// An idle open chat follows a reply Home Assistant started by itself.
export function shouldFollow({ busy, sessionId, streaming, liveStream }) {
  if (!sessionId || streaming || liveStream) return false;
  return busy instanceof Set ? busy.has(sessionId) : false;
}
