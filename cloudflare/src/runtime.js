// Only this singleton Durable Object owns mutable state. No process-local
// polling loops, filesystem database, or external packages are required.
const SCHEMA = [
  `CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id=1),
    active_chat_id INTEGER, enabled INTEGER NOT NULL DEFAULT 1,
    cooldown_seconds INTEGER NOT NULL DEFAULT 30, last_reply_at INTEGER)`,
  `INSERT OR IGNORE INTO settings(id) VALUES(1)`,
  `CREATE TABLE IF NOT EXISTS chats (chat_id INTEGER PRIMARY KEY, title TEXT NOT NULL,
    type TEXT NOT NULL, member_status TEXT NOT NULL, updated_at INTEGER NOT NULL)`,
  `CREATE TABLE IF NOT EXISTS targets (kind TEXT NOT NULL, user_id INTEGER NOT NULL,
    display_name TEXT NOT NULL, PRIMARY KEY(kind,user_id))`,
  `CREATE TABLE IF NOT EXISTS receipts (update_id INTEGER PRIMARY KEY, created_at INTEGER NOT NULL)`,
  `CREATE TABLE IF NOT EXISTS outbox (id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_key TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, chat_id INTEGER NOT NULL,
    method TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0, due_at INTEGER NOT NULL, lease_until INTEGER,
    error TEXT, created_at INTEGER NOT NULL, sent_at INTEGER)`,
  `CREATE INDEX IF NOT EXISTS outbox_due ON outbox(status,due_at)`,
  `CREATE UNIQUE INDEX IF NOT EXISTS one_pending_clown ON outbox(chat_id)
    WHERE kind='clown' AND status IN ('pending','sending')`,
];
const MEDIA = ["photo", "sticker", "video", "document", "voice", "audio", "animation",
  "video_note", "contact", "location", "venue", "poll", "dice", "paid_media", "story"];
const GROUPS = ["group", "supergroup"];

function validID(value) { return Number.isSafeInteger(value); }
function name(user) { return [user.first_name, user.last_name].filter(Boolean).join(" ") || user.username || "Unnamed user"; }

export class BotRuntime {
  constructor(storage, env, { fetcher = fetch, now = Date.now } = {}) {
    this.storage = storage;
    this.env = env;
    this.fetcher = fetcher;
    this.now = now;
    this.draining = false;
    for (const query of SCHEMA) this.rows(query);
  }

  rows(query, ...args) { return this.storage.sql.exec(query, ...args).toArray(); }
  one(query, ...args) { return this.rows(query, ...args)[0]; }
  tx(callback) { return this.storage.transactionSync(callback); }
  settings() { return this.one("SELECT * FROM settings WHERE id=1"); }

  enqueue(sourceKey, kind, method, payload) {
    this.rows(`INSERT OR IGNORE INTO outbox
      (source_key,kind,chat_id,method,payload,due_at,created_at) VALUES(?,?,?,?,?,?,?)`,
    sourceKey, kind, payload.chat_id, method, JSON.stringify(payload), this.now(), this.now());
  }

  commandReply(update, value) {
    const message = update.message;
    const payload = { chat_id: message.chat.id, text: String(value),
      reply_parameters: { message_id: message.message_id, allow_sending_without_reply: true } };
    if (message.message_thread_id) payload.message_thread_id = message.message_thread_id;
    this.enqueue(`command:${update.update_id}`, "command", "sendMessage", payload);
  }

  observe(chat, membership) {
    if (!chat || !validID(chat.id) || !GROUPS.includes(chat.type)) return;
    const previous = this.one("SELECT member_status FROM chats WHERE chat_id=?", chat.id);
    const status = membership?.status === "restricted" && membership.is_member === false
      ? "left" : membership?.status ?? previous?.member_status ?? "observed";
    this.rows(`INSERT INTO chats(chat_id,title,type,member_status,updated_at) VALUES(?,?,?,?,?)
      ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title,type=excluded.type,
      member_status=excluded.member_status,updated_at=excluded.updated_at`,
    chat.id, chat.title ?? String(chat.id), chat.type, status, this.now());
  }

  command(update, command) {
    const message = update.message;
    const reply = value => this.commandReply(update, value);
    if (command === "myid") return reply(message.from?.id ?? 404);
    if (command === "chatid") return reply(message.chat.id);
    if (command === "clownhelp") return reply(107);
    if (!["addclown", "removeclown", "listclowns", "addllm", "removellm", "listllm"].includes(command)) return;
    const admins = new Set(String(this.env.ADMIN_USER_IDS ?? "").split(",").map(s => Number(s.trim())));
    if (message.sender_chat || !message.from || message.from.is_bot || !admins.has(message.from.id)) return reply(401);
    const settings = this.settings();
    if (!GROUPS.includes(message.chat.type) || message.chat.id !== settings.active_chat_id) return reply(403);
    const llm = command.endsWith("llm"), kind = llm ? "llm" : "clown";
    if (command.startsWith("list")) {
      const count = this.one("SELECT COUNT(*) AS n FROM targets WHERE kind=?", kind).n;
      return reply(count ? (llm ? 108 : 105) : (llm ? 109 : 106));
    }
    const original = message.reply_to_message;
    if (!original) return reply(400);
    const user = original.from;
    if (original.sender_chat || !user || !validID(user.id)) return reply(404);
    if (user.is_bot || String(user.id) === this.env.BOT_TOKEN?.split(":")[0]) return reply(422);
    const exists = this.one("SELECT user_id FROM targets WHERE kind=? AND user_id=?", kind, user.id);
    if (command.startsWith("remove")) {
      this.rows("DELETE FROM targets WHERE kind=? AND user_id=?", kind, user.id);
      return reply(exists ? (llm ? 205 : 202) : 404);
    }
    if (exists) return reply(llm ? 204 : 200);
    if (this.one("SELECT COUNT(*) AS n FROM targets WHERE kind=?", kind).n >= (llm ? 50 : 5)) return reply(409);
    this.rows("INSERT INTO targets(kind,user_id,display_name) VALUES(?,?,?)", kind, user.id, name(user));
    return reply(llm ? 203 : 201);
  }

  // Entire mutation, dedupe receipt, cooldown reservation and queued effects
  // commit atomically. No await/network may occur inside this transaction.
  accept(update) {
    if (!validID(update.update_id)) throw new TypeError("invalid_update_id");
    return this.tx(() => {
      if (this.one("SELECT update_id FROM receipts WHERE update_id=?", update.update_id)) return false;
      this.rows("INSERT INTO receipts(update_id,created_at) VALUES(?,?)", update.update_id, this.now());
      if (update.my_chat_member) {
        this.observe(update.my_chat_member.chat, update.my_chat_member.new_chat_member);
      }
      // Deliberately ignore edited_message/channel_post: an edit must not reply twice.
      const message = update.message;
      if (!message?.chat || !validID(message.chat.id) || !validID(message.message_id)) return true;
      this.observe(message.chat);
      const command = /^\/([a-z]+)(?:@([a-z0-9_]+))?(?:\s|$)/i.exec(message.text ?? "");
      if (command) {
        if (!command[2] || command[2].toLowerCase() === this.env.BOT_USERNAME.toLowerCase()) {
          this.command(update, command[1].toLowerCase());
        }
        return true;
      }
      const text = message.text ?? message.caption ?? "";
      if (text.startsWith("/") || (!text && !MEDIA.some(key => message[key]))) return true;
      const settings = this.settings(), user = message.from;
      if (!settings.enabled || message.chat.id !== settings.active_chat_id ||
        !GROUPS.includes(message.chat.type) || message.sender_chat || !user || user.is_bot ||
        !this.one("SELECT user_id FROM targets WHERE kind='clown' AND user_id=?", user.id)) return true;
      const key = `message:${message.chat.id}:${message.message_id}`;
      // Reactions are independent of the text cooldown.
      this.enqueue(`${key}:reaction`, "reaction", "setMessageReaction", {
        chat_id: message.chat.id, message_id: message.message_id,
        reaction: [{ type: "emoji", emoji: "🤡" }],
      });
      const pending = this.one("SELECT id FROM outbox WHERE kind='clown' AND status IN ('pending','sending') AND chat_id=?", message.chat.id);
      if (pending || (settings.last_reply_at !== null && this.now() - settings.last_reply_at < settings.cooldown_seconds * 1000)) return true;
      const payload = { chat_id: message.chat.id, text: "🤡",
        reply_parameters: { message_id: message.message_id, allow_sending_without_reply: true } };
      if (message.message_thread_id) payload.message_thread_id = message.message_thread_id;
      this.enqueue(`${key}:clown`, "clown", "sendMessage", payload);
      return true;
    });
  }

  async schedule() {
    const next = this.one(`SELECT MIN(CASE WHEN status='sending' THEN lease_until ELSE due_at END) AS at
      FROM outbox WHERE status IN ('pending','sending')`);
    if (next?.at !== null && next?.at !== undefined) {
      await this.storage.setAlarm(Math.max(this.now() + 1, next.at));
    }
  }

  state() {
    const settings = this.settings();
    return {
      settings: { active_chat_id: settings.active_chat_id, auto_reply_enabled: Boolean(settings.enabled),
        cooldown_seconds: settings.cooldown_seconds, last_reply_at: settings.last_reply_at },
      chats: this.rows("SELECT * FROM chats ORDER BY updated_at DESC"),
      targets: this.rows("SELECT user_id,display_name FROM targets WHERE kind='clown' ORDER BY user_id"),
      llm_targets: this.rows("SELECT user_id,display_name FROM targets WHERE kind='llm' ORDER BY user_id"),
      outbox_summary: this.rows("SELECT status,COUNT(*) AS count FROM outbox GROUP BY status"),
      // Payloads may contain user data, so only non-sensitive delivery metadata is returned.
      outbox: this.rows("SELECT id,kind,chat_id,status,attempts,error,created_at,sent_at FROM outbox ORDER BY id DESC LIMIT 30"),
      capabilities: { llm: false, training: false, persistence: "durable-object-sqlite" },
    };
  }

  updateSettings(body) {
    const id = body.active_chat_id === null || body.active_chat_id === "" ? null : body.active_chat_id;
    if ((id !== null && (!validID(id) || id >= 0)) || typeof body.auto_reply_enabled !== "boolean" ||
      !Number.isInteger(body.cooldown_seconds) || body.cooldown_seconds < 1 || body.cooldown_seconds > 86400) {
      throw new TypeError("invalid_settings");
    }
    if (id !== null) {
      const chat = this.one("SELECT * FROM chats WHERE chat_id=?", id);
      if (!chat || ["left", "kicked"].includes(chat.member_status)) throw new TypeError("unavailable_chat");
    }
    this.tx(() => {
      this.rows("UPDATE settings SET active_chat_id=?,enabled=?,cooldown_seconds=? WHERE id=1",
        id, Number(body.auto_reply_enabled), body.cooldown_seconds);
      // Cancel pending automated replies when an operator disables or switches groups.
      // An in-flight Telegram call cannot be recalled and may already have succeeded.
      this.rows(`UPDATE outbox SET status='cancelled',error='settings_changed'
        WHERE kind IN ('clown','reaction') AND status='pending' AND (?=0 OR chat_id IS NOT ?)`,
      Number(body.auto_reply_enabled), id);
    });
  }

  async fetch(request) {
    const path = new URL(request.url).pathname;
    if (path === "/api/state") return Response.json(this.state());
    const body = await request.json();
    try {
      if (path === "/telegram/webhook") {
        this.accept(body);
      } else if (path === "/api/settings") {
        this.updateSettings(body);
      } else if (path === "/api/targets/remove") {
        if (!["clown", "llm"].includes(body.kind) || !validID(body.user_id)) throw new TypeError("invalid_target");
        this.tx(() => {
          this.rows("DELETE FROM targets WHERE kind=? AND user_id=?", body.kind, body.user_id);
        });
      } else if (path === "/api/outbox/retry") {
        // Retry one explicit item, never blindly revive every failed automated reply.
        if (!validID(body.id)) throw new TypeError("invalid_outbox_id");
        const item = this.one("SELECT * FROM outbox WHERE id=? AND status='failed'", body.id);
        if (!item) throw new TypeError("not_failed");
        const settings = this.settings();
        if (item.kind !== "command" && (!settings.enabled || item.chat_id !== settings.active_chat_id)) {
          throw new TypeError("inactive_chat");
        }
        if (item.kind === "clown" && this.one("SELECT id FROM outbox WHERE kind='clown' AND chat_id=? AND status IN ('pending','sending')", item.chat_id)) {
          throw new TypeError("reply_already_pending");
        }
        this.rows("UPDATE outbox SET status='pending',due_at=?,lease_until=NULL,error=NULL WHERE id=?", this.now(), item.id);
      } else return new Response(null, { status: 404 });
    } catch (error) {
      if (error instanceof TypeError) return Response.json({ error: error.message }, { status: 400 });
      throw error;
    }
    // Acknowledge Telegram only once state AND the wake-up alarm are durable.
    // Duplicate updates still re-arm the alarm after an earlier setAlarm failure.
    await this.schedule();
    return Response.json({ ok: true });
  }

  async deliver(item) {
    let result;
    try {
      const response = await this.fetcher(`https://api.telegram.org/bot${this.env.BOT_TOKEN}/${item.method}`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: item.payload, signal: AbortSignal.timeout(8000),
      });
      let data;
      try { data = await response.json(); } catch { data = {}; }
      if (response.ok && data.ok === true) result = { sent: true };
      else {
        const code = Number(data.error_code ?? response.status);
        result = { code, retry: code === 429 || code >= 500 || !response.ok && response.status >= 500,
          delay: Number(data.parameters?.retry_after) || 0 };
        if (validID(data.parameters?.migrate_to_chat_id)) result.migrateTo = data.parameters.migrate_to_chat_id;
      }
    } catch {
      // Do not persist exception strings: network errors may include the Bot Token.
      result = { retry: true, code: "network" };
    }
    this.tx(() => {
      if (result.sent) {
        this.rows("UPDATE outbox SET status='sent',lease_until=NULL,error=NULL,sent_at=? WHERE id=?", this.now(), item.id);
        if (item.kind === "clown") this.rows("UPDATE settings SET last_reply_at=? WHERE id=1", this.now());
      } else if (result.migrateTo) {
        // Record the destination and let the operator observe/select the new
        // supergroup. Never automatically send stale replies into another chat.
        this.rows("UPDATE outbox SET status='failed',lease_until=NULL,error=? WHERE id=?",
          `chat_migrated:${result.migrateTo}`, item.id);
      } else if (result.retry) {
        const delay = Math.max(1, result.delay || Math.min(3600, 2 ** Math.min(item.attempts, 12))) + 1;
        this.rows("UPDATE outbox SET status='pending',lease_until=NULL,due_at=?,error=? WHERE id=?",
          this.now() + delay * 1000, `telegram_${result.code}`, item.id);
      } else {
        this.rows("UPDATE outbox SET status='failed',lease_until=NULL,error=? WHERE id=?", `telegram_${result.code}`, item.id);
      }
    });
  }

  async alarm() {
    if (this.draining) { await this.schedule(); return; }
    this.draining = true;
    const start = this.now();
    try {
      for (let i = 0; i < 20 && this.now() - start < 20000; i++) {
        const item = this.tx(() => {
          const settings = this.settings();
          this.rows(`UPDATE outbox SET status='cancelled',error='settings_changed'
            WHERE kind IN ('clown','reaction') AND status='pending' AND (?=0 OR chat_id IS NOT ?)`,
          settings.enabled, settings.active_chat_id);
          const row = this.one(`SELECT * FROM outbox WHERE (status='pending' AND due_at<=?)
            OR (status='sending' AND lease_until<=?) ORDER BY id LIMIT 1`, this.now(), this.now());
          if (!row) return null;
          this.rows("UPDATE outbox SET status='sending',attempts=attempts+1,lease_until=? WHERE id=?", this.now() + 30000, row.id);
          return { ...row, attempts: row.attempts + 1 };
        });
        if (!item) break;
        await this.deliver(item);
      }
      // Keep recent successful delivery metadata; never remove unsent items.
      this.rows(`DELETE FROM outbox WHERE id IN (SELECT id FROM outbox WHERE status IN ('sent','cancelled')
        AND id NOT IN (SELECT id FROM outbox ORDER BY id DESC LIMIT 1000) LIMIT 200)`);
    } finally {
      this.draining = false;
      await this.schedule();
    }
  }
}
