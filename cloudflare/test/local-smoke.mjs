// Run manually against the local fake-credential Wrangler service only.
import assert from "node:assert/strict";
const base = "http://127.0.0.1:8787";
const admin = { Authorization: `Bearer ${"a".repeat(48)}` };
const webhook = { "Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": "b".repeat(48) };
const health = await (await fetch(`${base}/healthz`)).json();
assert.equal(health.status, "configured");
assert.equal((await fetch(`${base}/api/state`)).status, 401);
assert.equal((await fetch(`${base}/telegram/webhook`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" })).status, 403);
const html = await fetch(base);
assert.equal(html.status, 200); assert.match(await html.text(), /UnknowCornbot/);
assert.equal(html.headers.get("x-frame-options"), "DENY");
const first = await (await fetch(`${base}/api/state`, { headers: admin })).json();
const update = { update_id: Date.now(), my_chat_member: {
  chat: { id: -1009876543210, title: "LOCAL SMOKE TEST ONLY", type: "supergroup" },
  new_chat_member: { status: "member" },
} };
// Membership alone never sends any Telegram API requests.
for (let n = 0; n < 2; n++) {
  const response = await fetch(`${base}/telegram/webhook`, { method: "POST", headers: webhook, body: JSON.stringify(update) });
  assert.equal(response.status, 200);
}
let state = await (await fetch(`${base}/api/state`, { headers: admin })).json();
assert.equal(state.chats.filter(chat => chat.chat_id === -1009876543210).length, 1);
try {
  const saved = await fetch(`${base}/api/settings`, { method: "POST", headers: { ...admin, "Content-Type": "application/json" },
    body: JSON.stringify({ active_chat_id: -1009876543210, auto_reply_enabled: false, cooldown_seconds: 17 }) });
  assert.equal(saved.status, 200);
  state = await (await fetch(`${base}/api/state`, { headers: admin })).json();
  assert.equal(state.settings.cooldown_seconds, 17);
  assert.equal(state.settings.auto_reply_enabled, false);
  assert.equal(state.outbox.length, 0);
} finally {
  await fetch(`${base}/api/settings`, { method: "POST", headers: { ...admin, "Content-Type": "application/json" }, body: JSON.stringify(first.settings) });
}
console.log("Local workerd smoke passed: static assets, auth, real Durable Object SQLite, duplicate webhook and settings. No Telegram messages sent.");
