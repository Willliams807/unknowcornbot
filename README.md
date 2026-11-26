# @UnknowCornbot

> Cloudflare Workers 云端版（第一阶段）位于 [`cloudflare/`](cloudflare/README.md)。它使用 Telegram Webhook 和 SQLite-backed Durable Object，保留基础机器人功能和简化管理面板；Ollama/LoRA/原数据库尚未迁移。原 Python/Windows 版不受影响。发布到 GitHub 前请运行 `node scripts/audit-publish.mjs` 检查密钥和运行数据是否被排除。

本项目使用现有 BotFather 机器人 `@UnknowCornbot`，通过 `python-telegram-bot` 和官方 Bot API long polling 收取群消息。无需 Telethon、个人账号登录、Webhook 或个人账号 session。

目标名单最多 5 人。目标用户在当前启用群发送普通消息时，机器人会直接给原消息添加一个 🤡 reaction；这个 reaction 每条消息都尝试添加，不受冷却限制。同时机器人仍会发送一条 🤡 回复，但整个群共享冷却，默认成功回复后 30 秒内不再发送新的回复，期间消息不排队。运行设置、🤡目标名单、LLM 指定用户名单、已观测群和最后一次成功回复时间存于 SQLite。

## 1. Windows 一键 EXE（推荐）

项目可以构建为便携式 Windows 程序。构建完成后会生成：

```text
release\UnknowCornbot\UnknowCornbot.exe
release\UnknowCornbot-portable.zip
```

在已经按下文“源码方式准备”创建好 `.venv` 的项目电脑上，双击 `BUILD_EXE.bat` 即可构建；脚本会先安装固定版本的 PyInstaller、运行测试，再生成发布文件。构建过程只在开发/打包阶段需要 Python 和网络；生成的 `UnknowCornbot.exe` 已包含运行机器人所需的 Python 解释器和依赖，使用便携包的电脑不需要再安装 Python、创建虚拟环境或执行 `pip install`。

首次使用：

1. 解压 `UnknowCornbot-portable.zip`，不要直接在压缩包预览窗口中运行 EXE。
2. 双击 `UnknowCornbot.exe`。程序直接打开原生 Windows 控制中心，不再显示黑色终端或要求打开浏览器。
3. 首次配置也在桌面窗口中完成：填写 BotFather Token、管理员数字 ID 和本机控制密码；session secret 会自动生成，初始群 ID 可以留空。
4. 配置完整后机器人会在同一个窗口中启动；总览页用状态卡片显示 Telegram、Ollama、启用群和可靠发送状态。
5. `TARGET_CHAT_ID` 可在启动后通过群内 `/chatid` 获取，再到“机器人设置”选择启用群。不要把 `.env` 发给别人。
6. 窗口支持中文、English、Русский 和 فارسی，即时切换并记住选择。关闭主窗口会安全停止机器人。

重复双击 EXE 不会启动第二个 polling 实例，而会唤醒已经运行的控制中心。运行日志和数据库放在 EXE 旁边的 `data\` 目录；移动程序时应移动整个 `UnknowCornbot` 文件夹，升级前先备份 `data\` 和 `.env`。

Ollama 和 `llama3.2:3b` 模型没有打进 EXE：模型本身通常占用数 GB，强行捆绑会让下载、升级和分发都很笨重。新电脑先从 [Ollama 官方 Windows 下载页](https://ollama.com/download/windows)安装 Ollama，并至少执行一次：

```powershell
ollama pull llama3.2:3b
```

启动器会自动启动已经安装的 Ollama 服务，但不会在未确认时自动下载大模型。没有安装 Ollama 或模型时，🤡 reaction、🤡 文字回复和管理面板仍可运行，只有 LLM 回复不可用；原因会显示在启动提示并写入 `data\launcher.log`。

干净发布包不会包含项目根目录现有的 `.env`、Token、SQLite 数据库或训练数据。每个解压目录在 EXE 旁边独立创建自己的 `.env`；不同文件夹/磁盘中的配置不会自动互相复制。请勿将配置后的便携文件夹公开上传。未签名的本地构建 EXE 可能触发 Windows SmartScreen 提示；应从本项目源码自行构建或仅使用可信来源的包，不要为了绕过提示而关闭系统安全功能。

## 2. 源码方式准备

需要 Python 3.10 或更高版本。Windows PowerShell：

```powershell
Set-Location "C:\path\to\unknowbot"
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env
```

在 `.env` 中设置现有 BotFather Token、管理员 ID，以及面板的独立长密码和随机 session secret。不要将 Token 或密码贴到聊天或提交仓库；`.env`、数据库和目标 JSON 已被 Git 忽略。可用以下命令生成 session secret，并将其结果粘贴到 `.env`，不要把密钥放入命令历史以外的共享位置：

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

管理员数字 ID 可以通过机器人命令 `/myid` 查询。`ADMIN_USER_IDS` 支持逗号分隔的多个 ID。

## 3. 添加机器人并设置群聊

把 `@UnknowCornbot` 加入群聊并允许它读取/发送消息。通常不需要管理员身份；群本身禁止普通成员发言时，需给机器人相应发送权限。

本项目还会调用 Bot API 的 `setMessageReaction` 给目标消息添加 🤡。如果群组限制成员添加 reaction，请把机器人设为管理员并授予允许添加 reaction 的权限；Bot API 返回 `Forbidden` 时，reaction 不会假装成功，具体错误只写入本地运行日志。该失败不会影响独立的文字回复路径。

在 `@BotFather` 使用 `/setprivacy`，选择 `@UnknowCornbot` 并设为 `Disable`，否则它可能收不到普通群消息。修改隐私设置后，将机器人从群中移除并重新加入。

启动机器人后，在群里发送 `/chatid`，机器人只回复数字群聊 ID。新观测的群会出现在面板中。机器人只会在面板唯一选定的启用群中处理目标用户消息和管理名单。Telegram Bot API 没有列出所有历史群的接口，因此群列表由入群事件和机器人后续收到的更新逐步建立。

## 4. 管理目标和回复码

管理员回复目标用户之前的一条消息，发送 `/addclown` 添加。回复同一用户的消息并发送 `/removeclown` 移除。目标用户无需公开用户名，按数字用户 ID 识别。

LLM 指定用户使用另一份独立名单：管理员在群里回复目标用户的一条真实消息并发送 `/addllm`；收到 `203` 表示添加成功，`204` 表示已经存在。用 `/removellm` 移除，用 `/listllm` 查看名单是否为空（详情和数字 ID 在面板查看）。这份名单与 🤡 目标名单互不影响，同一个用户可以同时出现在两份名单中。面板的 LLM 触发方式选择“仅指定用户”后，名单用户无需提及机器人也会触发 LLM；“提及 / 回复 / 指定用户”则保留提及/回复触发并额外响应名单用户。指定用户的 LLM 回复仍受独立 LLM 冷却限制。

Telegram 命令回复只包含数字：

| Code | 含义 |
| --- | --- |
| 105 | 名单非空，详情查看面板 |
| 106 | 名单为空 |
| 107 | 帮助见本 README 和面板 |
| 200 | 目标已存在 |
| 201 | 添加成功 |
| 202 | 移除成功 |
| 400 | 请回复一条用户消息后再执行 |
| 401 | 当前账号没有管理员权限 |
| 403 | 命令只能在当前启用群使用 |
| 404 | 目标不存在，或回复消息无可识别发送者 |
| 203 | LLM 指定用户添加成功 |
| 204 | LLM 指定用户已存在 |
| 205 | LLM 指定用户移除成功 |
| 108 | LLM 指定用户名单非空，详情查看面板 |
| 109 | LLM 指定用户名单为空 |
| 409 | 名单达到上限（🤡 名单 5 人；LLM 指定名单 50 人） |
| 422 | 不允许将机器人加入目标名单 |
| 500 | 存储操作失败 |

`/myid` 和 `/chatid` 是例外，分别只返回执行者或当前群的原始数字 ID。匿名管理员、频道或 Bot API 未提供发送者的消息会返回 `404`，不会假装添加成功。

## 5. 原生桌面控制中心

便携 EXE 默认使用原生 Windows 窗口，不需要浏览器或本地网页登录。控制中心可以：

- 查看已观测群聊和目标名单。
- 选择唯一启用群，启停自动回复。
- 设置群共享冷却秒数（1 到 86400 秒，默认 30 秒）；该冷却只限制发送式 🤡 回复，不限制原消息 reaction。
- 从面板移除目标；添加仍通过群内回复消息发送 `/addclown`。
- 查看和移除独立的 LLM 指定用户名单；添加仍必须在 Telegram 中回复真实消息发送 `/addllm`，面板不会根据显示名称猜 ID。
- 选择 LLM 触发方式：提及/回复、仅指定用户、提及/回复/指定用户，或所有普通消息；LLM 冷却与 🤡 reaction/文字回复分开。
- 查阅 Telegram 数字回复码表。

此外还提供可靠发送队列、可读运行日志、训练样本/任务管理和四语界面。Docker 与源码服务器模式仍保留原网页接口，供无桌面环境使用。

登录采用签名会话 Cookie、CSRF Token 和每 IP 登录失败限速。公开部署时必须设置强密码、随机 `DASHBOARD_SESSION_SECRET`、`DASHBOARD_COOKIE_SECURE=true`，并由云平台 HTTPS/TLS 入口代理。不要直接通过明文 HTTP 暴露登录页。

## 6. 扩展接口

`extensions.py` 定义 provider-neutral 的 `AsyncReplyProvider` 和 `ReplyContext` 异步接口。小丑文字回复继续使用独立 provider；可选的 `LocalOllamaProvider` 只连接本机 Ollama，不需要外部模型 API 密钥。

控制面板现已提供本地 LLM 与训练样本管理。LLM 是第三条独立路径：🤡 reaction 无冷却、🤡 文字回复按原冷却运行、本地 LLM 使用自己的启停和冷却设置。LLM 默认关闭；未启动 Ollama 或模型调用失败时，小丑功能不受影响。

LLM 群聊默认触发方式是任何普通成员提及 `@UnknowCornbot` 或回复机器人的消息；面板也可以切换为仅响应 LLM 指定用户、同时响应提及/回复和指定用户，或响应启用群中的所有普通消息。机器人在内存中保留最近 4 轮 LLM 对话作为短期上下文，进程重启后自动清空。🤡 目标名单和 LLM 指定名单完全独立。匿名管理员、频道身份、机器人消息和 Bot API 无法识别发送者的消息不会被加入 LLM 名单；匹配始终使用数字 Telegram user ID，而不是显示名称或用户名。

面板支持查看 SQLite 样本、自行添加/编辑/删除、批量导入、逐条选择本次训练集，并分别导出已选或全部 JSONL。样本选择也保存在 SQLite。“训练任务”页面可从已选样本创建不可变快照，冻结当时的 Prompt、基础模型名和 LoRA 参数，并下载包含 `dataset.jsonl`、`prompt.txt`和 `manifest.json` 的 ZIP 训练包。

LLM 设置中的系统提示词会作为第一条 `system` 消息直接发送给本地 Ollama。你可以在控制面板的“本地 LLM 设置”里编辑，也可以直接用记事本修改 `data\llm_system_prompt.txt`，或双击 `EDIT_PROMPT.bat`；程序首次启动时会从数据库生成该文件，面板保存时也会同步更新。直接编辑文本文件后，重启 bot 才会载入；已有面板自定义内容会先写入文件，不会被默认值覆盖。当前推理模型为 `llama3.2:3b`；最多取最近 2 条已选样本作为实时 few-shot 示例。面板会显示已保存 Prompt 的 SHA-256 回执，并提供真实生成测试，同时展示 Ollama 原始输出和 Telegram 最终输出。provider 会对重复或非英文字符等异常输出重试一次，仍异常时使用中性短句兜底；最终格式化还会按现有规则规范标点、大小写和 `n't`，并最多发送两段。旧版硬编码语气过滤默认关闭；启用它会进一步改写回复。导出 JSONL 时同一提示词会写入每条样本。建议准备 100–200 条高质量“用户输入 → 理想回复”样本。

训练任务状态 `prepared` 只代表训练数据快照已准备，不代表微调已执行。项目已接入独立进程的真实 PEFT LoRA 执行器：Windows 上先双击 `SETUP_TRAINING.bat` 安装隔离的 `data\training-venv`，重启程序后再从面板启动训练。预检会验证独立 Python、`torch`、`transformers`、`peft`、`accelerate` 和 CUDA；只有 adapter 配置与权重成功写入后任务才显示 `completed`。缺少环境或 GPU 时会显示 `blocked`，不会伪造训练成功。训练会下载基础模型并占用大量磁盘、内存和显存；默认拒绝意外的 CPU 训练。

每次训练使用创建任务时冻结的 Prompt、样本和参数，日志及产物保存在 `data\training-jobs\<任务ID>\runs\`。默认执行普通 LoRA；可选 4-bit QLoRA 需要另行安装 `requirements-train-4bit.txt` 并设置 `TRAINING_QUANTIZATION=4bit`。生成的是 Hugging Face PEFT adapter，不会自动替换当前 Ollama 模型；部署前仍需按目标推理运行时完成合并或转换。

本地推理接口采用 Ollama `/api/chat`，当前模型设为 `llama3.2:3b`。切换保留 SQLite 中的 Prompt、训练样本、任务快照和群设置；只更改实时推理使用的模型标签。Llama 3.2 3B 需要比 0.5B 更多的内存；实际速度取决于设备。面板只接受回环地址，避免把群消息误传到外部服务。完整操作顺序见 `SOP.md`。

如需在其他电脑重新安装该模型，先在 PowerShell 运行 `ollama pull llama3.2:3b`；面板的模型名项要与 Ollama 标签完全一致。“测试本地模型连接”会检查这个具体模型是否已安装，而不是只检查 Ollama 服务器有响应。切换推理模型不会自动转换或修改训练任务快照。已有 Qwen 训练快照仍记录其创建时的基础模型与参数；基于 Qwen 的 LoRA adapter 不能直接用于 Llama。为当前 Llama 推理模型创建新训练任务时，基础模型应使用 `meta-llama/Llama-3.2-3B-Instruct`；首次下载前可能需要在 Hugging Face 接受 Meta 许可条款并完成登录。

## 7. 启动和测试

本地运行：

```powershell
python bot.py
```

Windows 也可以双击项目根目录的 `START_BOT.bat`。它会检查虚拟环境和依赖、尝试启动本机已安装的 Ollama、启动 bot 与控制面板，并在服务就绪后打开浏览器；重复双击会复用已运行的面板，不会再启动第二个 polling 实例。首次使用仍需先编辑 `.env` 填入现有 Token、管理员 ID 和面板密码。关闭启动后出现的 `UnknowCornbot` 窗口即可停止本地 bot。

运行本地测试：

```powershell
python -m unittest discover -s tests -v
```

目标名单从旧版 `data/targets.json` 自动迁移到 SQLite 数据库。迁移不会删除原 JSON 文件；后续 SQLite 数据位于 `data/bot.sqlite3`。备份时保留整个 `data/` 目录。

## 8. Docker 与云部署

本机构建和运行示例：

```powershell
docker build -t unknowcornbot .
docker run --name unknowcornbot --restart unless-stopped -p 8000:8000 `
  -e BOT_TOKEN="从安全配置中注入" `
  -e ADMIN_USER_IDS="你的数字ID" `
  -e DASHBOARD_PASSWORD="设置强密码" `
  -e DASHBOARD_SESSION_SECRET="设置随机密钥" `
  -e DASHBOARD_COOKIE_SECURE=true `
  -v unknowcornbot-data:/app/data `
  unknowcornbot
```

不要把真实 Secret 写入 Dockerfile、镜像层、仓库或共享命令记录。云平台应使用 Secret/Environment Variables 管理 `BOT_TOKEN`、`ADMIN_USER_IDS`、`DASHBOARD_PASSWORD`、`DASHBOARD_SESSION_SECRET`；设置持久卷挂载到 `/app/data`，并将 HTTPS 入口代理到容器端口。只运行一个实例：同一 Bot Token 的多个 polling 实例会产生 `getUpdates` 冲突，SQLite/WAL 的单机卷也不适合多机并发共享。

可使用支持 Docker 常驻服务的 VPS 或容器平台。部分平台有免费额度，但可能休眠、限制运行时长或月度资源，因此不能保证免费 24 小时在线。部署前确认当前平台支持常驻进程、持久卷、出站 Telegram API 连接和 HTTPS 代理；免费政策可能变化。本项目提供部署包，不会替你创建云账户或开通服务器。

## 常见问题

- `401`：核对 `/myid` 输出是否和 `ADMIN_USER_IDS` 一致，并重启机器人进程使环境配置重新加载。
- `getUpdates` 冲突：同一 Bot Token 只能有一个 polling 实例；先停止其他本地或云端副本。
- 看不到群普通消息：检查 BotFather privacy 已关闭，并在设置更改后重新添加机器人。
- `403` 或发送失败：确认机器人仍在启用群且群权限允许它发送消息。
- 面板没有某个已加入群：Bot API 不提供完整群目录；需要机器人收到该群后续更新或入群状态事件才会记录。
# 回复去重与缩写（2026-11-25）

- 窗口版与网页版均只允许发件箱 worker 发送生成回复，处理器不再直接发送；即使 worker 未注册也只排队。这修复了窗口版“直接发送 + 后台再次发送”的双通路问题。
- 相同 Telegram 群组 + 消息 ID 只生成一次 LLM 回复；SQLite 持久化回执使重启后仍能识别已处理消息。
- 普通轮次只发送一条。每第 10 个有效生成轮次允许追加一条；大小写、标点和常见缩写归一化后相同的内容不会作为第二条发送。
- `wdym` 与 `what do you mean` 按同一种口头禅计算：最近 10 条回复最多出现一次；再出现会重新生成，而不只是展开缩写。最近回复取自 SQLite 发件箱，重启后仍生效。
- 常见英文网络缩写在最终输出阶段展开约一半；自定义 Prompt 仍保留，运行时风格提示也要求降低缩写密度。
- 多条回复及其处理回执在同一事务中写入发件箱，历史队列不会因升级而删除。
- Telegram Bot API 没有幂等发送键：服务端已接收但客户端丢失确认时，可靠重试仍可能重复投递。这是“至少一次投递”的边界，不是正常的第二条回复。

