# Cloudflare 云端版（第一阶段）

此目录是独立的 JavaScript Workers 应用；根目录 Python/Windows 版继续保留。
不能把原来的 `python bot.py` 或 Dockerfile 直接交给 Workers 执行。

## 架构与功能边界

`Telegram → HTTPS Webhook → Worker → 单个 SQLite-backed Durable Object → Telegram API`

选择 Durable Object 而不是这一阶段就迁移到 D1，是因为单个机器人需要串行、事务化地处理名单、全群冷却和发送去重。SQLite-backed Durable Objects 支持 Workers Free；数据是 Cloudflare 托管的持久状态，不是容器临时文件。无需 D1、Queues、Cron 或付费 Containers。实际免费额度、可用性以账户当前政策为准，免费层没有永续在线保证；不要为部署这个版本自动升级付费计划。

已迁移：

- 单个启用群，最多 5 个 🤡 目标，管理员验证及原数字回复码。
- `/myid`、`/chatid`、`/clownhelp`、`/addclown`、`/removeclown`、`/listclowns`。
- 🤡 reaction 独立于文字冷却；成功发送后计算文字冷却，已有待发送文字时不继续排队。
- 独立 LLM 名单及 `/addllm`、`/removellm`、`/listllm`，仅记录名单，**不触发 LLM**。
- Webhook secret 验证、原子更新去重、持久化发件箱、alarm 自动重试、重启后的租约恢复。
- 简化中文管理面板：启用群、开关、冷却、名单移除、队列状态、单条失败重试。
- 管理面板采用独立的高强度 ADMIN_TOKEN；不是 Telegram Token，不使用原来的密码/cookie 登录。

尚未迁移：Ollama、Workers AI/其他模型 API、Prompt 编辑、短期上下文、样本管理、LoRA 训练、旧网页四语、旧 SQLite 数据导入和完整数据库备份界面。
云端数据库初始为空，不会读取本机名单、密码、训练数据或 `.env`。选择模型服务需要另外确认费用以及群消息的传输目的地。

可靠发送为 **至少一次**，不是严格一次：Telegram 已接收但网络确认丢失时，重试仍可能重复发送。更新回执和发送副作用原子提交，避免常规 Webhook 重投导致重复排队。Webhook 只保存必要状态和回执，不持久保存原始群消息；收到编辑不会重复回复。
发送失败不会伪装成功；reaction 失败不阻塞文字。删除/禁用群只会取消未发出的自动回复，无法撤回已经发起的请求。回执目前保留以保证去重，需要后续结合真实流量规划归档。

## 1. 放到 GitHub（建议先用私有仓库）

1. 在 GitHub 创建空的 **Private** 仓库，不初始化 README/gitignore。
2. 在项目根目录运行 `node scripts/audit-publish.mjs`。
3. 检查 `git status --short`，不要提交 `.env`、`.dev.vars`、`data/` 的实际内容、私钥、模型、便携发布包或 `node_modules/`。
4. 正确配置本机 Git 提交姓名/邮箱后，再提交、添加该仓库远程地址并推送 `main`。

不要把 Bot Token 粘贴进 GitHub 文件编辑器或 Git 提交信息。`.github/workflows/cloudflare-check.yml` 只做审查和测试，不会替你部署、修改 Telegram Webhook 或使用任何云密钥。

## 2. 本地验证

需要 Node.js 22.13+（推荐 Node 24）以及 npm 或 pnpm：

```sh
cd cloudflare
pnpm install --frozen-lockfile
pnpm test
pnpm check
```

本地单元/SQLite 测试用 Node 自带 `node:sqlite`，不发送真实 Telegram 请求。`pnpm check` 是 Wrangler 打包检查，不部署资源。
安装命令允许执行 Wrangler/Cloudflare 的本地开发依赖，不要在无信任的依赖源下运行。

可将 `.dev.vars.example` 复制为 **本地** `.dev.vars`，填写测试机器人配置，再运行 `pnpm dev`。不要把生产 Token 配入公开演示。
Wrangler dev 的本地 Durable Object 数据与线上分开，不能用来判断生产名单已迁移。

## 3. 连接 Cloudflare Workers Builds

在 Cloudflare 控制台：Workers & Pages → 新建 Worker → Import repository（不同界面可能显示为导入 Git 仓库）。授权所需的那个私有仓库即可，不必授予全部仓库访问权。

设置：

- 项目根目录（Root directory）：`cloudflare`
- 生产分支：`main`
- 构建命令：`pnpm test`（不要将敏感数据写进命令）
- 部署命令：`pnpm exec wrangler deploy`
- 若询问非生产分支部署命令，清空并禁用预览部署；本阶段只部署 main。
- 使用独立 Worker 名称 `unknowcornbot`，不要覆盖你已有的不相关 Worker。

`wrangler.toml` 会建立 `BOT` 绑定和 SQLite Durable Object 类。不要删除已部署的 migration，不要随意更改 Worker 名称、对象类名或 `primary` 单例名称，否则会指向一份新的空数据。

不同 Cloudflare 页面可能先要求首次部署再配置 secrets，这是正常的：缺少 secrets 时 Webhook 和私有 API 返回 503，不会自动启动机器人。
若自动安装不识别 pnpm，使用 Cloudflare 的包管理配置选择 pnpm，或先在本机通过 `pnpm exec wrangler login`、`pnpm deploy` 完成首次部署。

在 Worker 的 Settings → Variables and Secrets 添加下面 **Secret**（运行时 secrets；不要作为构建日志输出）。每个值独立设置：

| 名称 | 内容 |
| --- | --- |
| BOT_TOKEN | 现有 BotFather Token |
| ADMIN_USER_IDS | 管理员 Telegram 数字 ID，多个用逗号隔开 |
| WEBHOOK_SECRET | 32–256 位字母/数字/下划线/连字符随机串 |
| ADMIN_TOKEN | 另一份至少 32 位的高强度随机串，仅用于网页登录 |

`BOT_USERNAME` 在 wrangler vars 中默认是 `UnknowCornbot`；如使用测试机器人，请修改它，且不要包含 `@`。
可在你自己的终端用 `node -e "console.log(require('node:crypto').randomBytes(32).toString('hex'))"` **分别生成**后两份随机串。不要将生成值发到聊天、GitHub 或公开日志。
CLI 设置 secrets 的等价方式是 `pnpm exec wrangler secret put BOT_TOKEN` 等，按提示交互输入，值不要出现在命令参数里。

配置后再部署，检查 `https://你的Worker.workers.dev/healthz` 返回 `status: configured`。这只说明配置格式齐全，**不证明 Telegram Token 可用或 Webhook 已生效**。

## 4. 最后再切换 Telegram（会影响当前运行的机器人）

必须先停止本机/其他服务器上这个 Token 的所有 polling 实例。
不要在部署脚本、CI 或每次推送时自动调用 `setWebhook`。

提供了显式操作脚本（从 `cloudflare` 目录运行，Node 的 `--env-file` 从忽略的本地文件读取密钥）：

```sh
# 只检查机器人身份和当前 webhook；没有 --apply 不改 Telegram
node --env-file=.dev.vars scripts/webhook.mjs https://你的Worker.workers.dev

# 确认旧实例已停、地址正确、Worker secrets 一致之后才执行
node --env-file=.dev.vars scripts/webhook.mjs https://你的Worker.workers.dev --apply
```

脚本会先检查 Worker 配置状态，再使用 `max_connections: 1`、`drop_pending_updates: false` 设置 Webhook，不清空积压更新；如果已有另一个 Webhook，会拒绝覆盖，除非你明确使用 `--replace`。
随后读取 `getWebhookInfo` 验证地址。真实端到端验证仍需发送消息并检查发送结果。

进入 Worker 首页，用 ADMIN_TOKEN 登录。将机器人加入群，发送 `/chatid`，点击刷新，选择启用群并保存；管理员回复真实消息发送 `/addclown`。确认原消息 reaction、文字回复以及冷却均符合预期。

## 回退和维护

- 回退本机 polling 前，需显式调用 Telegram `deleteWebhook`，不要设置 `drop_pending_updates: true`，然后再启动本机版。本机版仍使用原来的 SQLite，云端新增数据不会自动同步回本机。
- 仅部署新代码不会清空 Durable Object；不要删除 Worker、绑定或对象迁移来“重启”。
- 失败重试在低流量下由 alarm 唤醒，不靠网页保活。受免费层配额或故障影响时可能延迟，不能承诺 24/7 服务等级。
- 不要暴露管理令牌或 Telegram Token。如果怀疑泄露，轮换对应 Secret；Telegram Token 应通过 BotFather 撤销重发。
- 支持源码存 GitHub，并不代表把 Token、群消息或训练数据放在 GitHub。与 GitHub 集成需要你授权仓库权限；首次真实 Webhook 切换和群消息进入 Cloudflare 需要你确认。
