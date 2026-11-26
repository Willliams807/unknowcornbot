import { DurableObject } from "cloudflare:workers";
import { BotRuntime } from "./runtime.js";
import { handleRequest, secureResponse } from "./routes.js";

export class BotState extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.runtime = new BotRuntime(ctx.storage, env);
  }
  async fetch(request) {
    try {
      return await this.runtime.fetch(request);
    } catch (error) {
      console.error("Bot state request failed", error.name);
      return Response.json({ error: "internal_error" }, { status: 500 });
    }
  }
  alarm() { return this.runtime.alarm(); }
}

export default {
  async fetch(request, env) {
    try {
      return secureResponse(await handleRequest(request, env));
    } catch (error) {
      // Fetch exceptions may contain the Telegram URL/token: never log messages.
      console.error("Worker request failed", error.name);
      return secureResponse(Response.json({ error: "internal_error" }, { status: 500 }));
    }
  },
};
