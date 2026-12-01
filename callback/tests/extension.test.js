"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
require("../extension/core.js");

const { isValidEvent, validConversationUrl, messageFor, mergePending } = globalThis.CallbackCore;
const ready = {
  version: 1,
  event_id: "synthetic-200-ready-for-tl-review",
  task_id: "CALLBACK-01",
  session_id: "synthetic-200",
  repository: "builacviet/agent-dev-commander",
  status: "READY_FOR_TL_REVIEW",
  pr: 200
};

test("validates events and rejects event-supplied URLs or commands", () => {
  assert.equal(isValidEvent(ready), true);
  assert.equal(isValidEvent({ ...ready, url: "https://example.invalid" }), false);
  assert.equal(isValidEvent({ ...ready, status: "RUN_COMMAND" }), false);
});

test("accepts only one strict existing ChatGPT conversation URL", () => {
  const url = "https://chatgpt.com/c/12345678-1234-1234-1234-123456789abc";
  assert.equal(validConversationUrl(url), true);
  assert.equal(validConversationUrl(`${url}?next=https://example.invalid`), false);
  assert.equal(validConversationUrl("https://example.invalid/c/12345678-1234-1234-1234-123456789abc"), false);
});

test("renders fixed messages and deduplicates pending events", () => {
  const message = messageFor(ready);
  assert.match(message, /Owner review is required/);
  assert.match(message, /This notice is not authorization/);
  assert.doesNotMatch(message, /https?:/);
  const state = mergePending({}, [ready, ready]);
  assert.equal(state.pendingEvents.length, 1);
  assert.deepEqual(state.seenEventIds, [ready.event_id]);
  assert.equal(mergePending(state, [ready]).pendingEvents.length, 1);
});
