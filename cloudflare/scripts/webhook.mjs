// Explicit operator action only. Never invoked by deployment or CI.
// Load secrets using Node's --env-file=.dev.vars, not command-line arguments.
const [origin, ...flags] = process.argv.slice(2);
const token = process.env.BOT_TOKEN;
const secret = process.env.WEBHOOK_SECRET;
if (!token || !origin) {
  console.error("Usage: node --env-file=.dev.vars scripts/webhook.mjs https://NAME.workers.dev [--apply] [--replace]");
  process.exit(1);
}
let url;
try { url = new URL(origin); } catch { console.error("Invalid Worker URL"); process.exit(1); }
if (url.protocol !== "https:" || url.username || url.password || url.search || url.hash || url.pathname !== "/") {
  console.error("Provide the HTTPS origin only (without path, credentials, query or fragment)."); process.exit(1);
}
async function call(method, payload = {}) {
  try {
    const response = await fetch(`https://api.telegram.org/bot${token}/${method}`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload), signal: AbortSignal.timeout(15000),
    });
    const data = await response.json();
    if (!response.ok || !data.ok) throw new Error();
    return data.result;
  } catch {
    // Never print the caught exception: it can contain a URL with the token.
    throw new Error(`Telegram ${method} failed. Check credentials, connectivity and API permissions.`);
  }
}
try {
  const bot = await call("getMe");
  const current = await call("getWebhookInfo");
  const destination = `${url.origin}/telegram/webhook`;
  console.log(`Bot: @${bot.username}; current webhook: ${current.url ? "configured" : "none"}; pending updates: ${current.pending_update_count}`);
  if (!flags.includes("--apply")) {
    console.log("Read-only check completed. Stop local polling, check Worker secrets, then rerun with --apply to switch delivery.");
  } else {
    if (!/^[A-Za-z0-9_-]{32,256}$/.test(secret ?? "")) throw new Error("WEBHOOK_SECRET must be 32–256 letters, digits, underscores or hyphens.");
    if (current.url && current.url !== destination && !flags.includes("--replace")) {
      throw new Error("Another webhook exists. Confirm the bot owner and use --replace only if replacing it is intended.");
    }
    const healthResponse = await fetch(`${url.origin}/healthz`, { signal: AbortSignal.timeout(15000) });
    const health = await healthResponse.json();
    if (!healthResponse.ok || health.status !== "configured" || health.service !== "unknowcornbot-cloudflare") {
      throw new Error("Worker is not configured. Set all secrets and deploy before switching Telegram delivery.");
    }
    await call("setWebhook", { url: destination, secret_token: secret,
      allowed_updates: ["message", "my_chat_member"], max_connections: 1, drop_pending_updates: false });
    const verified = await call("getWebhookInfo");
    if (verified.url !== destination) throw new Error("Webhook verification failed.");
    console.log("Webhook destination verified. Pending updates were preserved. Send /chatid in the group and inspect the dashboard.");
  }
} catch (error) {
  // Only our sanitized errors are printed. Runtime exceptions use a fixed message.
  const safe = /^(Telegram |WEBHOOK_SECRET |Another webhook |Worker is not |Webhook verification)/.test(error.message);
  console.error(safe ? error.message : "Setup failed. Verify the HTTPS endpoint and network connectivity.");
  process.exitCode = 1;
}
