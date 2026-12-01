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

async function command(message) {
  return chrome.runtime.sendMessage(message);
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
  if (!await command({ action: "saveToken", token })) return;
  statusBox.textContent = "Token saved locally. Polling runs every 30 seconds.";
});

document.getElementById("clear-setup").addEventListener("click", async () => {
  await command({ action: "clearSetup" });
  tokenInput.value = "";
  statusBox.textContent = "Token, binding, and pending events cleared from this extension.";
  render(await state());
});

document.getElementById("bind-chat").addEventListener("click", async () => {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !CallbackCore.validConversationUrl(tab.url)) {
    statusBox.textContent = "Open an existing supported chatgpt.com conversation first.";
    return;
  }
  if (!await command({ action: "bindChat", url: tab.url })) return;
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
  await command({ action: "dismissEvent" });
  statusBox.textContent = "Event dismissed locally; no message was sent.";
  render(await state());
});

void state().then(render);
