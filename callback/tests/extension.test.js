"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
require("../extension/core.js");

const { isValidEvent, validConversationUrl, messageFor, mergePending, createSerialQueue } = globalThis.CallbackCore;
const ready = {
  version: 1,
  event_id: "synthetic-200-ready-for-tl-review",
  task_id: "R2-CLEAN-07C3F2B",
  session_id: "synthetic-200",
  repository: "builacviet/agent-workflow",
  status: "READY_FOR_TL_REVIEW",
  pr: 200
};

test("validates events and rejects event-supplied URLs or commands", () => {
  assert.equal(isValidEvent(ready), true);
  assert.equal(isValidEvent({ ...ready, url: "https://example.invalid" }), false);
  assert.equal(isValidEvent({ ...ready, status: "RUN_COMMAND" }), false);
  assert.equal(isValidEvent({ ...ready, repository: "builacviet/agent-dev-commander", task_id: "CALLBACK-01-ROUND-2" }), true);
  assert.equal(isValidEvent({ ...ready, repository: "builacviet/other" }), false);
  assert.equal(isValidEvent({ ...ready, task_id: "CALLBACK-01-ROUND-2-EXTRA-SEGMENT" }), false);
});

test("accepts strict ordinary and Project conversations only", () => {
  const url = "https://chatgpt.com/c/12345678-1234-1234-1234-123456789abc";
  assert.equal(validConversationUrl(url), true);
  assert.equal(validConversationUrl("https://chatgpt.com/g/g-p-0123456789abcdef0123456789abcdef-project-name/c/12345678-1234-1234-1234-123456789abc"), true);
  assert.equal(validConversationUrl("https://chatgpt.com/g/g-p-0123456789abcdef0123456789abcdef/c/12345678-1234-1234-1234-123456789abc"), true);
  assert.equal(validConversationUrl(`${url}?next=https://example.invalid`), false);
  assert.equal(validConversationUrl("https://example.invalid/c/12345678-1234-1234-1234-123456789abc"), false);
  assert.equal(validConversationUrl("https://chatgpt.com/g/g-p-not-a-project/c/12345678-1234-1234-1234-123456789abc"), false);
  assert.equal(validConversationUrl("https://chatgpt.com/g/g-p-0123456789abcdef0123456789abcdef/other/12345678-1234-1234-1234-123456789abc"), false);
});

test("renders fixed messages and deduplicates pending events", () => {
  const message = messageFor(ready);
  assert.match(message, /Owner review is required/);
  assert.match(message, /This notice is not authorization/);
  assert.match(message, /Repository: builacviet\/agent-workflow/);
  assert.doesNotMatch(message, /https?:/);
  const state = mergePending({}, [ready, ready]);
  assert.equal(state.pendingEvents.length, 1);
  assert.deepEqual(state.seenEventIds, [ready.event_id]);
  assert.equal(mergePending(state, [ready]).pendingEvents.length, 1);
});

test("serialized poll cannot restore a dismissed event or undo clear", async () => {
  const enqueue = createSerialQueue();
  const gate = () => {
    let release;
    const promise = new Promise((resolve) => { release = resolve; });
    return { promise, release };
  };

  for (const finalAction of ["dismiss", "clear"]) {
    let state = { pendingEvents: [], seenEventIds: [] };
    const started = gate();
    const continuePoll = gate();
    const poll = enqueue(async () => {
      started.release();
      await continuePoll.promise;
      state = mergePending(state, [ready]);
    });
    await started.promise;
    const action = enqueue(async () => {
      if (finalAction === "clear") state = { pendingEvents: [], seenEventIds: [] };
      else state = { ...state, pendingEvents: state.pendingEvents.slice(1) };
    });
    continuePoll.release();
    await Promise.all([poll, action]);
    assert.deepEqual(state.pendingEvents, [], `${finalAction} must win after the in-flight poll`);
    if (finalAction === "clear") assert.deepEqual(state.seenEventIds, []);
  }
});
