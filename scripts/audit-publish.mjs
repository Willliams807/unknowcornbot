import { execFileSync } from "node:child_process";
import { readFileSync, existsSync } from "node:fs";
import { resolve, relative } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(fileURLToPath(new URL("..", import.meta.url)));
const output = execFileSync("git", ["ls-files", "-z", "--cached", "--others", "--exclude-standard"], { cwd: root, encoding: "utf8" });
const files = [...new Set(output.split("\0").filter(Boolean))];
const secrets = [];
for (const path of [".env", "cloudflare/.dev.vars"]) {
  if (!existsSync(resolve(root, path))) continue;
  for (const line of readFileSync(resolve(root, path), "utf8").split(/\r?\n/)) {
    const match = /^\s*(BOT_TOKEN|DASHBOARD_PASSWORD|DASHBOARD_SESSION_SECRET|ADMIN_TOKEN|WEBHOOK_SECRET)\s*=\s*(.*)\s*$/.exec(line);
    if (!match) continue;
    const value = match[2].trim().replace(/^(['"])(.*)\1$/, "$2");
    if (value.length >= 8 && !/^(PASTE_|REPLACE_)/.test(value)) secrets.push(value);
  }
}
let failures = 0;
for (const path of files) {
  const local = resolve(root, path);
  if (relative(root, local).startsWith("..")) throw new Error("Path outside repository");
  const forbidden = /(^|\/)(node_modules|\.wrangler|\.venv|build|dist|release)\//.test(path) ||
    /^data\/(?!\.keep$)/.test(path) ||
    /(^|\/)(\.env|\.dev\.vars)(\.|$)/.test(path) && !path.endsWith(".example") ||
    /\.(sqlite3?(?:-[a-z]+)?|db|pem|key|p12|pfx|zip|log)$/i.test(path);
  if (forbidden) { console.error(`BLOCKED: ${path} (private/runtime artifact)`); failures++; continue; }
  const text = readFileSync(local, "utf8");
  // Narrow allowlist for the existing deliberately synthetic format-validation
  // fixture; never exempt an entire test directory or any actual local secret.
  const knownFixtures = ["abcdefghijklmnopqrstuvwxyz_ABCDE", "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi"]
    .map(suffix => "123456789:" + suffix);
  const suspiciousTokens = [...text.matchAll(/\b\d{6,}:[A-Za-z0-9_-]{30,}\b/g)]
    .some(match => !(path.startsWith("tests/") && knownFixtures.includes(match[0])));
  if (secrets.some(secret => text.includes(secret)) || suspiciousTokens ||
    /-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----/.test(text)) {
    console.error(`BLOCKED: ${path} (possible embedded secret; value not shown)`); failures++;
  }
}
if (failures) { console.error(`Publish audit failed: ${failures} finding(s).`); process.exitCode = 1; }
else console.log(`Publish audit passed for ${files.length} candidate files. This is a guardrail, not a full secret scanner.`);
