const LIMIT = 128 * 1024;

export async function equalSecret(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || !a || !b) return false;
  const encode = new TextEncoder();
  const [left, right] = await Promise.all([a, b].map(value =>
    crypto.subtle.digest("SHA-256", encode.encode(value))));
  const x = new Uint8Array(left), y = new Uint8Array(right);
  let diff = 0;
  for (let i = 0; i < x.length; i++) diff |= x[i] ^ y[i];
  return diff === 0;
}

export async function readJSON(request) {
  if (!request.headers.get("content-type")?.includes("application/json")) {
    throw Object.assign(new Error("invalid_content_type"), { status: 415 });
  }
  if (Number(request.headers.get("content-length")) > LIMIT) {
    throw Object.assign(new Error("body_too_large"), { status: 413 });
  }
  const reader = request.body?.getReader();
  if (!reader) throw Object.assign(new Error("invalid_json"), { status: 400 });
  const chunks = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.length;
    if (size > LIMIT) {
      await reader.cancel();
      throw Object.assign(new Error("body_too_large"), { status: 413 });
    }
    chunks.push(value);
  }
  const all = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) { all.set(chunk, offset); offset += chunk.length; }
  try { return JSON.parse(new TextDecoder().decode(all)); }
  catch { throw Object.assign(new Error("invalid_json"), { status: 400 }); }
}

export function secureResponse(response) {
  const result = new Response(response.body, response);
  result.headers.set("Cache-Control", "no-store");
  result.headers.set("X-Content-Type-Options", "nosniff");
  result.headers.set("X-Frame-Options", "DENY");
  result.headers.set("Referrer-Policy", "no-referrer");
  result.headers.set("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'");
  return result;
}

function configured(env) {
  return /^\d+:[A-Za-z0-9_-]+$/.test(env.BOT_TOKEN ?? "") &&
    /^[A-Za-z0-9_-]{32,256}$/.test(env.WEBHOOK_SECRET ?? "") &&
    typeof env.ADMIN_TOKEN === "string" && env.ADMIN_TOKEN.length >= 32 &&
    /^\d+(\s*,\s*\d+)*$/.test(env.ADMIN_USER_IDS ?? "") &&
    /^[A-Za-z0-9_]{5,32}$/.test(env.BOT_USERNAME ?? "");
}

export async function handleRequest(request, env) {
  const url = new URL(request.url);
  const path = url.pathname;
  if (path === "/healthz") {
    return Response.json({ status: configured(env) ? "configured" : "setup_required",
      service: "unknowcornbot-cloudflare", llm: "not_migrated" });
  }
  if (path !== "/telegram/webhook" && !path.startsWith("/api/")) {
    if (!["GET", "HEAD"].includes(request.method)) return new Response(null, { status: 405 });
    return env.ASSETS.fetch(request);
  }
  if (!configured(env)) return Response.json({ error: "setup_required" }, { status: 503 });
  if (path === "/telegram/webhook") {
    if (request.method !== "POST") return new Response(null, { status: 405 });
    if (!await equalSecret(request.headers.get("x-telegram-bot-api-secret-token"), env.WEBHOOK_SECRET)) {
      return new Response(null, { status: 403 });
    }
  } else {
    const allowed = { "/api/state": "GET", "/api/settings": "POST", "/api/targets/remove": "POST",
      "/api/outbox/retry": "POST" };
    if (!(path in allowed)) return new Response(null, { status: 404 });
    if (request.method !== allowed[path]) return new Response(null, { status: 405 });
    const auth = request.headers.get("authorization") ?? "";
    if (!await equalSecret(auth.startsWith("Bearer ") ? auth.slice(7) : "", env.ADMIN_TOKEN)) {
      return Response.json({ error: "unauthorized" }, { status: 401 });
    }
    // No cookies or permissive CORS. An additional Origin check protects writes.
    const origin = request.headers.get("origin");
    if (request.method === "POST" && origin && origin !== url.origin) {
      return new Response(null, { status: 403 });
    }
  }
  let body;
  if (request.method === "POST") {
    try { body = await readJSON(request); }
    catch (error) { return Response.json({ error: error.message }, { status: error.status }); }
    if (!body || Array.isArray(body) || typeof body !== "object") {
      return Response.json({ error: "invalid_body" }, { status: 400 });
    }
  }
  const stub = env.BOT.get(env.BOT.idFromName("primary"));
  return stub.fetch(new Request(`https://bot.internal${path}`, {
    method: request.method,
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  }));
}
