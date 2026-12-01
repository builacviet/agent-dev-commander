# Browser callback PoC

This proof of concept uses a Windows-host Python process and an unpacked Chromium Manifest V3 extension to show synthetic Commander status events. It polls `http://127.0.0.1:8765/v1/events`; the bridge binds only to IPv4 loopback, requires the exact loopback Host and bearer token, rejects any supplied Origin other than the configured extension origin (including an empty or null origin), and allows an absent Origin on authenticated GET because Chromium extension service-worker fetches can omit it. Preflight still requires the exact configured origin. The bridge serves bounded read-only `GET` requests. The extension stores a single explicitly bound existing ChatGPT conversation URL, keeps pending events and recent IDs locally, and shows a badge plus fixed text in its popup.

Event fields are treated as untrusted data and are never authority. The bridge accepts only version 1 status events for the exact `builacviet/agent-workflow` or `builacviet/agent-dev-commander` repositories, bounded task IDs (2–5 uppercase alphanumeric segments), bounded session/event IDs, one of `READY_FOR_TL_REVIEW` or `BLOCKED`, and optional numeric PR and exact lowercase commit SHA. Unknown fields, event-provided URLs, commands and message text are rejected. The fixed message states that Owner review is required and that the notice is not authorization.

The demo replays a synthetic event carrying PR number 200 with the actual identity `builacviet/agent-workflow` / `R2-CLEAN-07C3F2B`; it does not fetch PR #200 or contact GitHub. The other accepted repository is `builacviet/agent-dev-commander`, but there is no repository routing map and no user-entered task ID. There is no terminal watcher, automatic event reconciliation, ChatGPT page access, private API, account/session credential access, remote effect, automatic navigation, or automatic message submission. Opening/focusing the bound conversation, copying the text, and pasting/sending it are separate Owner actions. Pending-event poll, dismiss, and clear writes are serialized by the background worker; an in-flight poll has a five-second timeout, and user dismiss/clear actions run afterward rather than being overwritten by a stale poll snapshot.

## Windows setup

1. Install Python 3.11 or newer on the Windows host. Open PowerShell in the repository root. Do not run this bridge in the Commander container; no container-to-host connection is part of this PoC.
2. Open `chrome://extensions` in Chrome or `edge://extensions` in Edge, enable Developer mode, choose **Load unpacked**, and select the repository's `callback/extension` folder. No browser installation is performed by this project.
3. Copy the extension ID shown on that extensions page. It must be the 32-character ID made from letters `a` through `p`.
4. In the same PowerShell window, create an ephemeral local token and put it on the clipboard without printing it:

   ```powershell
   $bytes = New-Object byte[] 32
   $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
   $rng.GetBytes($bytes)
   $rng.Dispose()
   $env:CALLBACK_TOKEN = [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
   Set-Clipboard $env:CALLBACK_TOKEN
   ```

5. In the extension popup, paste the token into **Local bridge token** and choose **Save token**. It is kept in that extension's local storage. Do not share, screenshot, or commit it. Keep the PowerShell window open for the bridge lifetime.
6. Start the bridge, replacing `<EXTENSION_ID>` with the ID copied in step 3:

   ```powershell
   python -m callback.bridge --extension-id <EXTENSION_ID> --demo-status READY_FOR_TL_REVIEW
   ```

   The bridge reports only its loopback address. Stop it with Ctrl+C. The port is fixed at 8765 and the listener is IPv4 loopback only.
7. Open an existing ordinary conversation at `https://chatgpt.com/c/<UUID>` or a Project conversation at `https://chatgpt.com/g/g-p-<32 lowercase hex>[-lowercase-slug]/c/<UUID>`. The optional slug is lowercase alphanumeric words separated by single hyphens. Only the exact `https://chatgpt.com` origin, these path shapes, UUID conversation IDs, and no query or fragment are accepted. Click the extension action and choose **Bind this ChatGPT conversation**. Rebinding requires repeating this explicit action from another supported conversation.

The extension requests `alarms`, `clipboardWrite`, and `storage`, plus host access only to the fixed loopback endpoint and `https://chatgpt.com/*`. It does not inject scripts into ChatGPT or read page content. Polling uses the documented extension alarm API at 30-second intervals. Browser versions may show their normal local-network access prompt; allow the extension's loopback access only if the browser requests it for this local test.

## Manual smoke test

1. With the bridge running, wait up to 30 seconds or reopen the extension popup. Confirm the badge appears and the fixed `READY_FOR_TL_REVIEW` text includes task/repository/PR metadata and the no-authorization reminder.
2. Choose **Open or focus bound chat**. Confirm it activates the existing bound conversation (or opens that same URL if its tab was closed). No page content is read or changed.
3. Choose **Copy message**. Paste into a local text editor to inspect it. The extension never pastes or submits the message in ChatGPT; sending is always manual.
4. Choose **Dismiss event**, then restart the bridge with `--demo-status BLOCKED`. Confirm one fixed BLOCKED notice appears. Restart once more with the same status and confirm it is deduplicated while the same pending event remains.
5. Close the bound tab and reload the extension. Confirm the pending event remains, then open/focus it. Confirm the extension still targets only the saved URL.
6. Stop the bridge and choose **Clear local setup** in the popup. This clears the token, binding, and pending events from the extension's local storage. The environment token disappears when the PowerShell window closes.

Automated offline tests cover schema validation, bounded queue behavior, authentication, origin checks, fixed rendering, URL validation and deduplication. Browser-host end-to-end testing is manual and was not run in the Commander container. No real browser was installed or deployed for this change.
