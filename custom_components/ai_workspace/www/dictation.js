// Browser dictation (Web Speech API) as sessions.
//
// Every start() opens a new session with its own generation. Events of a session that
// was stopped or cancelled are ignored, so a late `result` / `end` (Android delivers the
// final result *after* stop()) can never write into the composer again.
//
// - stop():   the user ends dictation with the mic button; a final result that is still
//             on its way is welcome (it completes the dictated text).
// - cancel(): the composer text was sent/consumed; the recognizer is aborted and any
//             result that is still on its way is dropped.

export function joinSpoken(base, finals, interim) {
  const parts = [base, finals, interim].filter((part) => String(part || "").trim());
  const spoken = parts.join(" ").replace(/\s+/g, " ").trim();
  return interim && String(interim).trim() ? `${spoken} ` : spoken;
}

export function createDictation({
  Recognition,
  getText,
  setText,
  language = () => "en",
  onState = () => {},
  onBlocked = () => {},
  onFail = () => {},
}) {
  let gen = 0;
  let rec = null;
  let listening = false;
  // Final words of the current session that are allowed to arrive after stop().
  let draining = false;
  let base = "";

  function detach(target) {
    if (!target) return;
    target.onresult = null;
    target.onerror = null;
    target.onend = null;
  }

  function setListening(active) {
    if (listening === active) return;
    listening = active;
    onState(active);
  }

  function start() {
    if (!Recognition) return false;
    // A previous session (also one still draining its final result) is over now.
    const old = rec;
    rec = null;
    detach(old);
    try {
      old?.abort();
    } catch (_err) {
      /* already ended */
    }
    const mine = ++gen;
    const target = new Recognition();
    rec = target;
    target.continuous = true;
    target.interimResults = true;
    target.lang = language();
    base = String(getText() || "").trim();
    draining = false;
    const live = () => mine === gen && rec === target;
    target.onresult = (event) => {
      if (!live() || (!listening && !draining)) return;
      let finals = "";
      let interim = "";
      const results = event.results || [];
      for (let i = 0; i < results.length; i += 1) {
        const chunk = results[i]?.[0]?.transcript || "";
        if (results[i].isFinal) finals += chunk;
        else interim += chunk;
      }
      // After stop() only the final words count; an interim tail is not what was said.
      if (draining) interim = "";
      setText(joinSpoken(base, finals, interim));
    };
    target.onerror = (event) => {
      if (!live()) return;
      if (event?.error === "not-allowed") onBlocked();
      if (event?.error !== "no-speech") end(false);
    };
    target.onend = () => {
      if (!live()) return;
      if (!listening) {
        draining = false;
        detach(target);
        if (rec === target) rec = null;
        return;
      }
      // Android ends continuous recognition on its own; go on where the text is now
      // (the new recognizer session starts with empty results).
      base = String(getText() || "").trim();
      try {
        target.start();
      } catch (_err) {
        end(false);
      }
    };
    setListening(true);
    try {
      target.start();
    } catch (_err) {
      end(false);
      onFail();
      return false;
    }
    return true;
  }

  function end(keepFinal) {
    const target = rec;
    setListening(false);
    if (!target) return;
    if (keepFinal) {
      draining = true;
      try {
        target.stop();
      } catch (_err) {
        draining = false;
      }
      return;
    }
    gen += 1;
    rec = null;
    draining = false;
    base = "";
    detach(target);
    try {
      target.abort();
    } catch (_err) {
      /* already ended */
    }
  }

  return {
    start,
    stop: () => end(true),
    cancel: () => end(false),
    get listening() {
      return listening;
    },
    get generation() {
      return gen;
    },
  };
}
