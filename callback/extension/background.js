"use strict";

importScripts("core.js");

const pollAlarm = "commander-callback-poll";
const endpoint = "http://127.0.0.1:8765/v1/events";

async function poll() {
  const stored = await chrome.storage.local.get(["bridgeToken", "pendingEvents", "seenEventIds"]);
  if (typeof stored.bridgeToken !== "string" || stored.bridgeToken.length < 32) return;
  try {
    const response = await fetch(endpoint, {
      method: "GET",
      headers: { Authorization: `Bearer ${stored.bridgeToken}` },
      cache: "no-store",
      credentials: "omit",
      redirect: "error"
    });
    if (!response.ok) return;
    const payload = await response.json();
    if (payload === null || typeof payload !== "object" || !Array.isArray(payload.events)) return;
    const updated = CallbackCore.mergePending(stored, payload.events);
    await chrome.storage.local.set(updated);
    const newCount = updated.pendingEvents.length;
    if (newCount > (Array.isArray(stored.pendingEvents) ? stored.pendingEvents.length : 0)) {
      const newest = updated.pendingEvents.at(-1);
      const badge = newCount > 9 ? "9+" : String(newCount);
      await chrome.action.setBadgeText({ text: badge });
      await chrome.action.setBadgeBackgroundColor({ color: newest.status === "BLOCKED" ? "#b42318" : "#176b3a" });
      await chrome.action.setTitle({ title: `Commander callback: ${newest.status}` });
    }
  } catch {
    return;
  }
}

async function startPolling() {
  await chrome.alarms.create(pollAlarm, { periodInMinutes: 0.5 });
  await poll();
}

chrome.runtime.onInstalled.addListener(startPolling);
chrome.runtime.onStartup.addListener(startPolling);
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === pollAlarm) void poll();
});
