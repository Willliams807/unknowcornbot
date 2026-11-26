import test from "node:test";
import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { BotRuntime } from "../src/runtime.js";
import { handleRequest, equalSecret, secureResponse } from "../src/routes.js";

const env = { BOT_TOKEN: "999:fake-token-for-tests", BOT_USERNAME: "UnknowCornbot", ADMIN_USER_IDS: "10",
  ADMIN_TOKEN: "a".repeat(48), WEBHOOK_SECRET: "b".repeat(48) };

function fixture() {
  const db = new DatabaseSync(":memory:");
  let alarmAt = null, clock = 100000;
  const requests = [];
  const storage = {
    sql: { exec(sql, ...args) { return { toArray: () => db.prepare(sql).all(...args) }; } },
    transactionSync(callback) {
      db.exec("BEGIN IMMEDIATE");
      try { const result = callback(); db.exec("COMMIT"); return result; }
      catch (error) { db.exec("ROLLBACK"); throw error; }
    },
    async setAlarm(time) { alarmAt = time; },
  };
  const options = { now: () => clock, fetcher: async (url, init) => {
    requests.push({ method: url.split("/").at(-1), payload: JSON.parse(init.body) });
    return Response.json({ ok: true, result: { message_id: 1 } });
  } };
  const bot = new BotRuntime(storage, env, options);
  const active = () => {
    bot.observe({ id: -100, type: "supergroup", title: "Test" });
    bot.updateSettings({ active_chat_id: -100, auto_reply_enabled: true, cooldown_seconds: 30 });
  };
  const target = id => bot.rows("INSERT INTO targets VALUES('clown',?,?)", id, "Target");
  const message = (id, changes = {}) => ({ update_id: id, message: { message_id: id,
    chat: { id: -100, type: "supergroup", title: "Test" }, from: { id: 20, first_name: "Target" },
    text: "hello", ...changes } });
  const api = (path, body) => bot.fetch(new Request(`https://bot.internal${path}`, {
    method: body === undefined ? "GET" : "POST", body: body === undefined ? undefined : JSON.stringify(body),
    headers: { "Content-Type": "application/json" },
  }));
  return { db, storage, options, bot, requests, active, target, message, api,
    advance(ms) { clock += ms; }, alarm: () => alarmAt };
}

test("webhook receipts, effects and wake-up persist before response; duplicates do not enqueue", async () => {
  const f = fixture(); f.active(); f.target(20);
  assert.equal((await f.api("/telegram/webhook", f.message(1))).status, 200);
  assert.ok(f.alarm()); assert.equal(f.bot.state().outbox.length, 2);
  const restarted = new BotRuntime(f.storage, env, f.options);
  restarted.accept(f.message(1)); assert.equal(restarted.state().outbox.length, 2);
  await restarted.alarm(); assert.equal(f.requests.length, 2);
  assert.equal(f.requests[0].method, "setMessageReaction");
  assert.equal(f.requests[1].payload.text, "🤡");
  assert.equal(restarted.settings().last_reply_at, 100000);
});

test("all reactions go through, text is reserved while pending then cooled down after success", async () => {
  const f = fixture(); f.active(); f.target(20);
  f.bot.accept(f.message(1)); f.bot.accept(f.message(2));
  assert.equal(f.bot.one("SELECT COUNT(*) AS n FROM outbox WHERE kind='clown'").n, 1);
  await f.bot.alarm(); f.bot.accept(f.message(3)); await f.bot.alarm();
  assert.equal(f.requests.filter(r => r.method === "setMessageReaction").length, 3);
  assert.equal(f.requests.filter(r => r.method === "sendMessage").length, 1);
  f.advance(30001); f.bot.accept(f.message(4)); await f.bot.alarm();
  assert.equal(f.requests.filter(r => r.method === "sendMessage").length, 2);
});

test("target commands preserve authorization, chat restrictions and stable response codes", async () => {
  const f = fixture(); f.active();
  const command = (id, text, from = { id: 10 }, original = { from: { id: 20, first_name: "Target" } }) =>
    f.bot.accept(f.message(id, { text, from, reply_to_message: original }));
  command(1, "/addclown", { id: 30 });
  command(2, "/addclown"); command(3, "/addclown");
  command(4, "/listclowns"); command(5, "/removeclown"); command(6, "/listclowns");
  command(7, "/addclown", { id: 10 }, null);
  command(8, "/addclown", { id: 10 }, { from: { id: 100, is_bot: true } });
  command(9, "/addllm"); command(10, "/listllm"); command(11, "/removellm");
  await f.bot.alarm();
  assert.deepEqual(f.requests.map(r => r.payload.text), ["401", "201", "200", "105", "202", "106", "400", "422", "203", "108", "205"]);
});

test("unknown group, anonymous users, bots, edits and commands for another bot are ignored", () => {
  const f = fixture(); f.target(20);
  f.bot.accept(f.message(1)); assert.equal(f.bot.state().outbox.length, 0);
  f.active();
  f.bot.accept(f.message(2, { sender_chat: { id: -100 } }));
  f.bot.accept(f.message(3, { from: { id: 20, is_bot: true } }));
  f.bot.accept(f.message(4, { text: "/myid@AnotherBot" }));
  f.bot.accept({ update_id: 5, edited_message: f.message(5).message });
  assert.equal(f.bot.state().outbox.length, 0);
});

test("service messages ignored, media and forum topic replies supported", async () => {
  const f = fixture(); f.active(); f.target(20);
  f.bot.accept(f.message(1, { text: undefined, new_chat_members: [{ id: 3 }] }));
  assert.equal(f.bot.state().outbox.length, 0);
  f.bot.accept(f.message(2, { text: undefined, sticker: { file_id: "fake" }, message_thread_id: 9 }));
  await f.bot.alarm(); assert.equal(f.requests[1].payload.message_thread_id, 9);
});

test("sixth clown target refused, duplicate returns 200, anonymous target refused", async () => {
  const f = fixture(); f.active();
  for (let id = 1; id <= 5; id++) f.target(id);
  f.bot.accept(f.message(1, { text: "/addclown", from: { id: 10 }, reply_to_message: { from: { id: 6 } } }));
  f.bot.accept(f.message(2, { text: "/addclown", from: { id: 10 }, reply_to_message: { from: { id: 1 } } }));
  f.bot.accept(f.message(3, { text: "/addclown", from: { id: 10 }, reply_to_message: { sender_chat: { id: -100 }, from: { id: 1 } } }));
  f.bot.accept(f.message(4, { text: "/addclown", from: { id: 10 }, reply_to_message: null }));
  await f.bot.alarm(); assert.deepEqual(f.requests.map(r => r.payload.text), ["409", "200", "404", "400"]);
});

test("429 retries persist and resume after restart without duplicating reaction", async () => {
  const f = fixture(); f.active(); f.target(20); f.bot.accept(f.message(1));
  f.bot.fetcher = async (url, init) => url.endsWith("/sendMessage")
    ? Response.json({ ok: false, error_code: 429, parameters: { retry_after: 10 } }, { status: 429 })
    : f.options.fetcher(url, init);
  await f.bot.alarm();
  assert.equal(f.bot.settings().last_reply_at, null);
  assert.equal(f.bot.one("SELECT status FROM outbox WHERE kind='clown'").status, "pending");
  const recovered = new BotRuntime(f.storage, env, f.options);
  await recovered.alarm(); assert.equal(f.requests.length, 1);
  f.advance(11001); await recovered.alarm(); assert.equal(f.requests.length, 2);
  assert.equal(recovered.one("SELECT status FROM outbox WHERE kind='clown'").status, "sent");
});

test("expired in-flight lease recovered after process loss; live lease is not sent twice", async () => {
  const f = fixture(); f.active(); f.target(20); f.bot.accept(f.message(1));
  f.bot.rows("UPDATE outbox SET status='sending',lease_until=? WHERE kind='clown'", 130000);
  const restarted = new BotRuntime(f.storage, env, f.options);
  await restarted.alarm(); assert.equal(f.requests.length, 1);
  f.advance(30001); await restarted.alarm(); assert.equal(f.requests.length, 2);
});

test("permanent reaction failure does not block text", async () => {
  const f = fixture(); f.active(); f.target(20); f.bot.accept(f.message(1));
  f.bot.fetcher = async (url, init) => url.endsWith("/setMessageReaction")
    ? Response.json({ ok: false, error_code: 403 }, { status: 403 }) : f.options.fetcher(url, init);
  await f.bot.alarm(); assert.equal(f.bot.one("SELECT status FROM outbox WHERE kind='reaction'").status, "failed");
  assert.equal(f.requests[0].payload.text, "🤡");
});

test("failed transport never logs or stores error strings containing secrets", async () => {
  const f = fixture(); f.active(); f.target(20); f.bot.accept(f.message(1));
  f.bot.fetcher = async () => { throw new Error(`fetch failed https://api.telegram.org/bot${env.BOT_TOKEN}`); };
  await f.bot.alarm(); assert.ok(!JSON.stringify(f.bot.state()).includes(env.BOT_TOKEN));
  assert.ok(f.bot.state().outbox.every(row => row.error === "telegram_network"));
});

test("disabling auto reply cancels pending automation, not command replies", async () => {
  const f = fixture(); f.active(); f.target(20); f.bot.accept(f.message(1));
  f.bot.accept(f.message(2, { text: "/myid" }));
  await f.api("/api/settings", { active_chat_id: -100, auto_reply_enabled: false, cooldown_seconds: 30 });
  await f.bot.alarm(); assert.deepEqual(f.requests.map(r => r.payload.text), ["20"]);
});

test("disable during in-flight failure prevents subsequent automatic retry", async () => {
  const f = fixture(); f.active(); f.target(20); f.bot.accept(f.message(1));
  f.bot.fetcher = async () => {
    f.bot.updateSettings({ active_chat_id: -100, auto_reply_enabled: false, cooldown_seconds: 30 });
    throw new Error("offline");
  };
  await f.bot.alarm(); f.advance(10000); await f.bot.alarm();
  assert.ok(f.bot.state().outbox.every(row => row.status === "cancelled"));
});

test("invalid settings and inactive retry rejected; actor transaction rolls back on failure", async () => {
  const f = fixture(); f.active();
  assert.equal((await f.api("/api/settings", { active_chat_id: -999, auto_reply_enabled: true, cooldown_seconds: 30 })).status, 400);
  assert.equal((await f.api("/api/settings", { active_chat_id: -100, auto_reply_enabled: true, cooldown_seconds: 0 })).status, 400);
  assert.equal(f.bot.settings().cooldown_seconds, 30);
  const old = f.bot.observe;
  f.bot.observe = () => { throw new Error("storage failure"); };
  assert.throws(() => f.bot.accept(f.message(100)));
  f.bot.observe = old;
  assert.equal(f.bot.one("SELECT COUNT(*) AS n FROM receipts").n, 0);
});

test("duplicate webhook rearms alarm if first acknowledgement failed", async () => {
  const f = fixture(); f.active(); f.target(20);
  const old = f.storage.setAlarm; f.storage.setAlarm = async () => { throw new Error("alarm failure"); };
  await assert.rejects(f.api("/telegram/webhook", f.message(1)));
  f.storage.setAlarm = old;
  assert.equal((await f.api("/telegram/webhook", f.message(1))).status, 200);
  assert.equal(f.bot.state().outbox.length, 2); assert.ok(f.alarm());
});

function routingEnv() {
  const calls = [];
  return { ...env, calls,
    BOT: { idFromName: name => name, get: () => ({ fetch: async request => {
      calls.push(request); return Response.json({ ok: true });
    } }) },
    ASSETS: { fetch: async () => new Response("static") },
  };
}
function req(path, { body, token, webhook, origin, method } = {}) {
  return new Request(`https://test.workers.dev${path}`, { method: method ?? (body === undefined ? "GET" : "POST"),
    headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(webhook ? { "X-Telegram-Bot-Api-Secret-Token": webhook } : {}), ...(origin ? { Origin: origin } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

test("webhook auth, method and payload checked before actor access", async () => {
  const e = routingEnv();
  assert.equal((await handleRequest(req("/telegram/webhook", { body: {} }), e)).status, 403);
  assert.equal((await handleRequest(req("/telegram/webhook"), e)).status, 405);
  assert.equal(e.calls.length, 0);
  assert.equal((await handleRequest(req("/telegram/webhook", { body: { update_id: 1 }, webhook: env.WEBHOOK_SECRET }), e)).status, 200);
  assert.equal(e.calls.length, 1);
  assert.equal(e.calls[0].headers.get("authorization"), null);
});

test("admin routes require strong configured token and reject cross-origin writes", async () => {
  const e = routingEnv();
  assert.equal((await handleRequest(req("/api/state"), e)).status, 401);
  assert.equal((await handleRequest(req("/api/state", { token: env.ADMIN_TOKEN }), e)).status, 200);
  assert.equal((await handleRequest(req("/api/settings", { body: {}, token: env.ADMIN_TOKEN, origin: "https://evil.test" }), e)).status, 403);
  assert.equal((await handleRequest(req("/api/state", { token: env.ADMIN_TOKEN }), { ...e, ADMIN_TOKEN: "weak" })).status, 503);
  assert.equal((await handleRequest(req("/api/unknown", { token: env.ADMIN_TOKEN }), e)).status, 404);
});

test("bad JSON, oversized payloads, arrays and wrong content types rejected", async () => {
  const e = routingEnv(), url = "https://test.workers.dev/telegram/webhook";
  const headers = { "Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": env.WEBHOOK_SECRET };
  assert.equal((await handleRequest(new Request(url, { method: "POST", headers, body: "{" }), e)).status, 400);
  assert.equal((await handleRequest(req("/telegram/webhook", { body: [], webhook: env.WEBHOOK_SECRET }), e)).status, 400);
  assert.equal((await handleRequest(req("/telegram/webhook", { body: { data: "x".repeat(140000) }, webhook: env.WEBHOOK_SECRET }), e)).status, 413);
  assert.equal((await handleRequest(new Request(url, { method: "POST", headers: { ...headers, "Content-Type": "text/plain" }, body: "{}" }), e)).status, 415);
});

test("response security headers apply and state cannot be cached", async () => {
  assert.equal(await equalSecret("abc", "abc"), true);
  assert.equal(await equalSecret("abc", "abd"), false);
  assert.equal(await equalSecret(null, "abd"), false);
  const response = secureResponse(Response.json({ ok: true }));
  assert.equal(response.headers.get("cache-control"), "no-store");
  assert.equal(response.headers.get("x-frame-options"), "DENY");
  assert.match(response.headers.get("content-security-policy"), /script-src 'self'/);
});
