"use strict";

importScripts("core.js");

const pollAlarm = "commander-callback-poll";
const endpoint = "http://127.0.0.1:8765/v1/events";
const serialize = CallbackCore.createSerialQueue();

async function updateBadge(events) {
  if (!events.length) {
    await chrome.action.setBadgeText({ text: "" });
    await chrome.action.setTitle({ title: "Commander callback" });
    return;
  }
  const newest = events.at(-1);
  await chrome.action.setBadgeText({ text: events.length > 9 ? "9+" : String(events.length) });
  await chrome.action.setBadgeBackgroundColor({ color: newest.status === "BLOCKED" ? "#b42318" : "#176b3a" });
  await chrome.action.setTitle({ title: `Commander callback: ${newest.status}` });
}

async function poll() {
  return serialize(async () => {
    const stored = await chrome.storage.local.get(["bridgeToken"]);
    if (typeof stored.bridgeToken !== "string" || stored.bridgeToken.length < 32) return;
    try {
      const response = await fetch(endpoint, {
        method: "GET",
        headers: { Authorization: `Bearer ${stored.bridgeToken}` },
        cache: "no-store",
        credentials: "omit",
        redirect: "error",
        signal: AbortSignal.timeout(5000)
      });
      if (!response.ok) return;
      const payload = await response.json();
      if (payload === null || typeof payload !== "object" || !Array.isArray(payload.events)) return;
      const current = await chrome.storage.local.get(["pendingEvents", "seenEventIds"]);
      const updated = CallbackCore.mergePending(current, payload.events);
      await chrome.storage.local.set(updated);
      await updateBadge(updated.pendingEvents);
    } catch {
      return;
    }
  });
}

async function handleMessage(message) {
  if (!message || typeof message !== "object") return false;
  if (message.action === "saveToken" && typeof message.token === "string" && /^[A-Za-z0-9_-]{32,128}$/.test(message.token)) {
    await chrome.storage.local.set({ bridgeToken: message.token });
    return true;
  }
  if (message.action === "bindChat" && CallbackCore.validConversationUrl(message.url)) {
    await chrome.storage.local.set({ boundChatUrl: message.url });
    return true;
  }
  if (message.action === "dismissEvent") {
    const stored = await chrome.storage.local.get(["pendingEvents"]);
    const pending = Array.isArray(stored.pendingEvents) ? stored.pendingEvents.filter(CallbackCore.isValidEvent).slice(1) : [];
    await chrome.storage.local.set({ pendingEvents: pending });
    await updateBadge(pending);
    return true;
  }
  if (message.action === "clearSetup") {
    await chrome.storage.local.clear();
    await updateBadge([]);
    return true;
  }
  return false;
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (sender.id !== chrome.runtime.id) return false;
  void serialize(() => handleMessage(message)).then(sendResponse, () => sendResponse(false));
  return true;
});

async function startPolling() {
  await chrome.alarms.create(pollAlarm, { periodInMinutes: 0.5 });
  await poll();
}

chrome.runtime.onInstalled.addListener(startPolling);
chrome.runtime.onStartup.addListener(startPolling);
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === pollAlarm) void poll();
});
