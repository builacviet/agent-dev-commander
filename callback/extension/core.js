"use strict";

globalThis.CallbackCore = Object.freeze((() => {
  const repositories = new Set(["builacviet/agent-dev-commander", "builacviet/agent-workflow"]);
  const allowedStatuses = new Set(["READY_FOR_TL_REVIEW", "BLOCKED"]);
  const requiredKeys = ["version", "event_id", "task_id", "session_id", "repository", "status"];
  const optionalKeys = ["pr", "sha"];
  const conversationPath = /^(?:\/c\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|\/g\/g-p-[0-9a-f]{32}(?:-[a-z0-9]+(?:-[a-z0-9]+)*)?\/c\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$/;

  function isValidEvent(event) {
    if (event === null || typeof event !== "object" || Array.isArray(event)) return false;
    const keys = Object.keys(event);
    if (requiredKeys.some((key) => !keys.includes(key))) return false;
    if (keys.some((key) => !requiredKeys.includes(key) && !optionalKeys.includes(key))) return false;
    if (event.version !== 1 || typeof event.event_id !== "string" || !/^[a-z0-9][a-z0-9-]{0,63}$/.test(event.event_id)) return false;
    if (typeof event.task_id !== "string" || event.task_id.length > 64 || !/^[A-Z][A-Z0-9]{0,15}(?:-[A-Z0-9]{1,16}){1,4}$/.test(event.task_id)) return false;
    if (typeof event.session_id !== "string" || !/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(event.session_id)) return false;
    if (!repositories.has(event.repository) || !allowedStatuses.has(event.status)) return false;
    if ("pr" in event && (!Number.isInteger(event.pr) || event.pr < 1 || event.pr > 9999999)) return false;
    if ("sha" in event && (typeof event.sha !== "string" || !/^[0-9a-f]{40}$/.test(event.sha))) return false;
    return true;
  }

  function validConversationUrl(value) {
    try {
      const parsed = new URL(value);
      return parsed.protocol === "https:" && parsed.hostname === "chatgpt.com" &&
        parsed.port === "" && parsed.username === "" && parsed.password === "" &&
        parsed.search === "" && parsed.hash === "" && conversationPath.test(parsed.pathname) &&
        parsed.href === value;
    } catch {
      return false;
    }
  }

  function messageFor(event) {
    if (!isValidEvent(event)) throw new TypeError("invalid event");
    const details = [`Commander callback: ${event.status}`, `Task: ${event.task_id}`, `Repository: ${event.repository}`];
    if ("pr" in event) details.push(`PR: #${event.pr}`);
    if ("sha" in event) details.push(`Commit: ${event.sha}`);
    details.push("Owner review is required. This notice is not authorization.");
    return details.join("\n");
  }

  function mergePending(state, incoming) {
    const pending = Array.isArray(state.pendingEvents) ? state.pendingEvents.filter(isValidEvent) : [];
    const seen = Array.isArray(state.seenEventIds) ? state.seenEventIds.filter((id) => typeof id === "string") : [];
    const seenSet = new Set(seen);
    for (const event of incoming) {
      if (!isValidEvent(event) || seenSet.has(event.event_id)) continue;
      seenSet.add(event.event_id);
      seen.push(event.event_id);
      pending.push(event);
    }
    return { pendingEvents: pending.slice(-32), seenEventIds: seen.slice(-256) };
  }

  function createSerialQueue() {
    let tail = Promise.resolve();
    return (operation) => {
      const result = tail.then(operation, operation);
      tail = result.catch(() => {});
      return result;
    };
  }

  return { isValidEvent, validConversationUrl, messageFor, mergePending, createSerialQueue };
})());
