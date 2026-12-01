"use strict";

const tokenInput = document.getElementById("token");
const boundChat = document.getElementById("bound-chat");
const messageBox = document.getElementById("message");
const statusBox = document.getElementById("status");
const openButton = document.getElementById("open-chat");
const copyButton = document.getElementById("copy-message");
const dismissButton = document.getElementById("dismiss-event");

async function state() {
  return chrome.storage.local.get(["boundChatUrl", "pendingEvents", "bridgeToken"]);
}

function render(stored) {
  tokenInput.value = typeof stored.bridgeToken === "string" ? stored.bridgeToken : "";
  boundChat.textContent = CallbackCore.validConversationUrl(stored.boundChatUrl)
    ? `Bound conversation: ${stored.boundChatUrl}`
    : "No conversation is bound.";
  const pending = Array.isArray(stored.pendingEvents) ? stored.pendingEvents.filter(CallbackCore.isValidEvent) : [];
  const current = pending[0];
  messageBox.textContent = current ? CallbackCore.messageFor(current) : "No pending event.";
  openButton.disabled = !current || !CallbackCore.validConversationUrl(stored.boundChatUrl);
  copyButton.disabled = !current;
  dismissButton.disabled = !current;
  return current;
}

document.getElementById("save-token").addEventListener("click", async () => {
  const token = tokenInput.value.trim();
  if (!/^[A-Za-z0-9_-]{32,128}$/.test(token)) {
    statusBox.textContent = "Token must be 32–128 URL-safe characters.";
    return;
  }
  await chrome.storage.local.set({ bridgeToken: token });
  statusBox.textContent = "Token saved locally. Polling runs every 30 seconds.";
});

document.getElementById("clear-setup").addEventListener("click", async () => {
  await chrome.storage.local.clear();
  await chrome.action.setBadgeText({ text: "" });
  tokenInput.value = "";
  statusBox.textContent = "Token, binding, and pending events cleared from this extension.";
  render(await state());
});

document.getElementById("bind-chat").addEventListener("click", async () => {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !CallbackCore.validConversationUrl(tab.url)) {
    statusBox.textContent = "Open an existing chatgpt.com /c/<UUID> conversation first.";
    return;
  }
  await chrome.storage.local.set({ boundChatUrl: tab.url });
  statusBox.textContent = "Conversation bound. Rebind explicitly from another conversation.";
  render(await state());
});

openButton.addEventListener("click", async () => {
  const stored = await state();
  if (!CallbackCore.validConversationUrl(stored.boundChatUrl)) return;
  const matches = await chrome.tabs.query({ url: stored.boundChatUrl });
  if (matches.length) {
    const tab = matches[0];
    await chrome.tabs.update(tab.id, { active: true });
    await chrome.windows.update(tab.windowId, { focused: true });
  } else {
    await chrome.tabs.create({ url: stored.boundChatUrl, active: true });
  }
});

copyButton.addEventListener("click", async () => {
  const stored = await state();
  const current = render(stored);
  if (!current) return;
  await navigator.clipboard.writeText(CallbackCore.messageFor(current));
  statusBox.textContent = "Copied. Review the text, then paste and send it yourself.";
});

dismissButton.addEventListener("click", async () => {
  const stored = await state();
  const pending = Array.isArray(stored.pendingEvents)
    ? stored.pendingEvents.filter(CallbackCore.isValidEvent).slice(1)
    : [];
  await chrome.storage.local.set({ pendingEvents: pending });
  if (pending.length) {
    const badge = pending.length > 9 ? "9+" : String(pending.length);
    await chrome.action.setBadgeText({ text: badge });
    await chrome.action.setBadgeBackgroundColor({ color: pending[0].status === "BLOCKED" ? "#b42318" : "#176b3a" });
    await chrome.action.setTitle({ title: `Commander callback: ${pending[0].status}` });
  } else {
    await chrome.action.setBadgeText({ text: "" });
    await chrome.action.setTitle({ title: "Commander callback" });
  }
  statusBox.textContent = "Event dismissed locally; no message was sent.";
  render(await state());
});

void state().then(render);
