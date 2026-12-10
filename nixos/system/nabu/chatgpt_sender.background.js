"use strict";

// Chrome shares this MV3 worker across this profile's tabs. Persist claims before
// clicking, and keep bounded content-free diagnostic receipts for signed requests.
const CLAIMS = "nabu_consumed_nonces_v1";
const RECEIPTS = "nabu_send_receipts_v1";
const conversationPath = path => /^\/c\/[a-zA-Z0-9-]{8,100}\/?$/.test(path);
const STAGES = new Set([
  "validated", "login_required", "account_unconfirmed", "composer_missing",
  "composer_mismatch", "send_button_missing", "send_button_unavailable", "already_present",
  "claim_unconfirmed", "claim_denied", "composer_changed", "click_attempted",
  "message_sent", "message_verified", "conversation_verified", "response_verified", "verification_not_found", "verification_login_required",
  "verification_text_mismatch", "verification_no_user_messages", "send_unconfirmed", "expired", "timeout_login_required",
  "timeout_account_unconfirmed", "timeout_composer_missing",
  "timeout_composer_mismatch", "timeout_send_button_missing", "timeout_send_button_unavailable"
]);
// Forward only attempted or terminal outcomes, never the prompt, URL or account.
const nativeStages = new Set([...STAGES].filter(stage =>
  stage === "click_attempted" || stage === "message_sent" ||
  ["message_verified", "conversation_verified", "response_verified"].includes(stage) || stage === "send_unconfirmed" ||
  stage === "already_present" || stage === "claim_denied" ||
  stage === "claim_unconfirmed" || stage === "composer_changed" ||
  stage === "expired" || stage.startsWith("verification_") || stage.startsWith("timeout_")
));
const nowSeconds = () => Math.floor(Date.now() / 1000);
const validNonce = value => typeof value === "string" && /^[a-f0-9]{24}$/.test(value);

function recentClaims(previous, now) {
  const seen = {};
  for (const [nonce, stamp] of Object.entries(previous || {})) {
    if (validNonce(nonce) && Number.isSafeInteger(stamp) &&
        stamp >= now - 600 && stamp <= now + 15) seen[nonce] = stamp;
  }
  return seen;
}

async function claim(nonce, sender) {
  const now = nowSeconds();
  const seen = recentClaims((await chrome.storage.local.get(CLAIMS))[CLAIMS], now);
  if (Object.hasOwn(seen, nonce)) return {granted: false};
  seen[nonce] = now;
  await chrome.storage.local.set({[CLAIMS]: seen});
  // Browser-issued document identity is valid only for this signed send session.
  if (sender.documentId && Number.isInteger(sender.tab?.id)) {
    try {
      const owners = (await chrome.storage.session.get(CLAIMS))[CLAIMS] || {};
      const active = Object.fromEntries(Object.entries(owners).filter(([key]) => Object.hasOwn(seen, key)));
      active[nonce] = {document: sender.documentId, tab: sender.tab.id};
      await chrome.storage.session.set({[CLAIMS]: active});
    } catch {
      // The durable one-click claim still works without redirect verification.
    }
  }
  return {granted: true};
}

async function record(nonce, stage) {
  if (!STAGES.has(stage)) return {recorded: false};
  const now = nowSeconds();
  const old = (await chrome.storage.local.get(RECEIPTS))[RECEIPTS] || {};
  const records = Object.fromEntries(Object.entries(old)
    .filter(([key, value]) => validNonce(key) && STAGES.has(value?.stage) &&
      Number.isSafeInteger(value?.at) && value.at >= now - 3600 && value.at <= now + 15)
    .sort((a, b) => b[1].at - a[1].at).slice(0, 63));
  const before = records[nonce]?.stage;
  // A duplicate tab must not overwrite a completed or attempted send.
  const confirmed = ["message_sent", "message_verified", "conversation_verified", "response_verified"];
  const verification = ["verification_not_found", "verification_login_required",
    "verification_text_mismatch", "verification_no_user_messages"];
  const attempted = ["click_attempted", "send_unconfirmed", ...verification];
  if (["message_verified", ...verification].includes(stage) &&
      !attempted.includes(before) && !confirmed.includes(before)) return {recorded: false};
  if ((confirmed.includes(before) && !(stage === "response_verified" && before !== stage)) ||
      (attempted.includes(before) &&
       ![...confirmed, ...attempted].includes(stage))) return {recorded: true};
  records[nonce] = {stage, at: now};
  await chrome.storage.local.set({[RECEIPTS]: records});
  if (nativeStages.has(stage)) {
    // A local receipt transport failure is never a reason to click again.
    try {
      await chrome.runtime.sendNativeMessage("net.heimgewebe.nabu_receipt", {nonce, stage});
    } catch { /* Chrome-local receipt remains authoritative. */ }
  }
  return {recorded: true};
}

let queue = Promise.resolve();
chrome.runtime.onMessage.addListener((message, sender, reply) => {
  const type = message?.type;
  // A tab or a matching historical message cannot prove a new send.
  // Legacy unsigned continuation requests deliberately have no authority.
  if (!["nabu-signed-send-claim-v1", "nabu-send-status-v1"].includes(type))
    return false;
  if (!validNonce(message.nonce)) return false;
  let url;
  try {
    url = new URL(sender.url || "");
    if (url.origin !== "https://chatgpt.com" || sender.frameId !== 0) return false;
  } catch { return false; }
  const work = async () => {
    if (type === "nabu-signed-send-claim-v1") {
      if (url.pathname !== "/") return {granted: false};
      return claim(message.nonce, sender);
    }
    // Even an older content script must not turn a subsequent history route
    // into an immediate send receipt. Explicit signed verification is separate.
    if (["conversation_verified", "response_verified"].includes(message.stage)) {
      const owner = ((await chrome.storage.session.get(CLAIMS))[CLAIMS] || {})[message.nonce];
      if ((url.pathname !== "/" && !conversationPath(url.pathname)) || !owner || owner.document !== sender.documentId ||
          owner.tab !== sender.tab?.id) return {recorded: false};
    }
    if (message.stage === "message_sent" && url.pathname !== "/")
      return {recorded: false};
    if (message.stage === "message_verified" && !conversationPath(url.pathname))
      return {recorded: false};
    return record(message.nonce, message.stage);
  };
  const result = queue.then(work, work);
  queue = result.then(() => undefined, () => undefined);
  result.then(reply, () => reply({granted: false, recorded: false, available: false}));
  return true;
});

chrome.runtime.onInstalled.addListener(() => {
  chrome.storage.local.set({nabu_sender_loaded_version: chrome.runtime.getManifest().version});
});
