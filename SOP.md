# @UnknowCornbot 使用 SOP

## 1. 每次启动

Windows 最简单的启动方式是使用构建好的便携包：

1. 解压 `release\UnknowCornbot-portable.zip`，保持文件夹结构不变。
2. 第一次双击 `UnknowCornbot.exe` 时，程序会打开原生 Windows 首次配置窗口，不显示终端也不打开浏览器。
3. 填写 BotFather Token、管理员数字 ID 和本机控制密码；`DASHBOARD_SESSION_SECRET` 自动生成，初始群 ID 可以先留空。
4. 保存后机器人在同一个控制中心中启动。左侧可切换总览、机器人设置、目标名单、本地 AI、可靠发送、模型训练和日志。
5. 目标群聊 ID 可在机器人启动后通过群内 `/chatid` 获取，再到“机器人设置”选择启用群。
6. 右下角可选择中文、English、Русский 或 فارسی。关闭主窗口会安全停止机器人；重复双击只会唤醒已有窗口。

EXE 自带 Python 运行环境，不需要激活 `.venv`。重复双击只会唤醒当前控制中心，不会再启动一个 Bot API polling 实例。日志在 `data\launcher.log`，数据库、界面语言选择和 Prompt 也在 `data\` 目录。Ollama 和模型体积较大，不包含在 EXE 中；新电脑需要先安装 Ollama 并运行一次 `ollama pull llama3.2:3b`。没有 Ollama 时小丑功能和控制中心仍可用，但 LLM 不可用。

需要从源码重新生成便携包时，在项目根目录双击 `BUILD_EXE.bat`。输出位于 `release\UnknowCornbot\` 和 `release\UnknowCornbot-portable.zip`；打包脚本不会把真实 `.env`、Token、数据库或训练数据塞进发布包。

仍可双击项目根目录的 `START_BOT.bat` 按源码方式启动。它会检查虚拟环境和依赖、尝试启动本机 Ollama、启动 bot 与控制面板，并在面板就绪后打开浏览器。停止时关闭启动后出现的 `UnknowCornbot` 窗口。若需手动启动，也可在 PowerShell 执行：

```powershell
Set-Location "C:\Users\12154\OneDrive\文档\ChatGPT\unknowbot"
.\.venv\Scripts\Activate.ps1
python bot.py
```

同一个 Bot Token 只能运行一个实例。手动启动时保持窗口运行；默认面板地址为 `http://127.0.0.1:8000/`。

### EXE 发布前验收清单

- 在没有 `.env` 的全新测试文件夹首次运行，确认自动打开本机首次配置面板；配置不完整时 Telegram polling 和 Ollama 均不启动，且占位 Token 不会触发 Bot API 请求。
- 在面板中分次保存配置，确认空的 Token/密码输入保留已有值，状态不完整时仍可继续填写；确认 `DASHBOARD_SESSION_SECRET` 自动生成，而空 `TARGET_CHAT_ID` 有效。
- 保存完整配置后关闭并重启 EXE，确认才启动 Telegram polling、Ollama 和正式控制面板。
- 检查 `UnknowCornbot-portable.zip`，确认不含真实 `.env`、`data\bot.sqlite3`、Prompt、训练样本、日志、`.venv` 或源码缓存。
- 配置测试 Token 后运行，确认 `http://127.0.0.1:8000/healthz` 返回正常并自动打开面板。
- 连续双击两次，确认第二次只打开现有面板，Telegram 日志没有出现两个 polling 实例或 `getUpdates` 冲突。
- 在 Ollama 已安装但未运行时启动，确认启动器能拉起服务；在 Ollama 不存在时确认会明确提示，而 🤡 和面板仍可启动。
- 未下载 `llama3.2:3b` 时，面板的模型连接测试应失败且不会假装成功；下载后再次测试应成功。
- 添加一个测试目标和训练样本，停止后重启，确认 `data\` 中的名单、设置和样本仍然存在。
- 关闭浏览器，确认机器人仍在运行；关闭控制台或按 `Ctrl+C` 后，确认机器人停止且下次可正常启动。

## 2. 管理目标用户

1. 确认面板“目标群聊”为 `Miragine War Official`，且自动回复已启用。
2. 在群中回复目标用户的真实消息，发送 `/addclown`。
3. 收到 `201` 表示成功；`200` 表示已经存在。
4. 回到面板刷新，在“目标人物”中核对显示名称和数字 ID。
5. 移除时可回复其消息发送 `/removeclown`，也可在面板点击“移除”。

匿名管理员、频道身份、机器人消息或 Bot API 没有发送者信息的消息不能用来添加目标。

## 3. 指定用户触发 LLM

1. 在当前启用群中找到目标用户的一条真实消息，用 Telegram 的“回复”功能回复它。
2. 发送 `/addllm`。收到 `203` 表示成功，`204` 表示该数字用户 ID 已在 LLM 名单中。
3. 打开面板，在“本地 LLM 设置”中选择“仅指定用户”，或选择“提及 / 回复 / 指定用户”以保留普通提及/回复触发。
4. LLM 指定用户发送文字、图片、贴纸等普通消息时会进入 LLM 路径；该路径使用独立的 LLM 冷却，不会改变 🤡 reaction 或 🤡 文字回复。
5. 用 `/removellm`（回复该用户消息）或面板的移除按钮删除指定用户；`/listllm` 只返回数字状态码，完整名单在面板查看。

这份名单和“目标人物”🤡名单完全独立，同一用户可以同时存在于两份名单。添加过程只保存 Telegram 数字 user ID，因此用户改用户名后仍能匹配；面板不会根据显示名称猜 ID。匿名管理员、频道身份、机器人消息或 Bot API 没有提供可识别发送者的消息会返回 `404`，不会假装添加成功。

## 4. 三条自动行为

目标用户发送普通消息后：

1. 原消息添加 🤡 reaction，每条消息都尝试，不受冷却限制。
2. 机器人发送 🤡 文字回复，按全群冷却限制，默认 30 秒。
3. 如果面板启用了 LLM，机器人还会发送本地模型回复，使用独立的 LLM 冷却。

任一 LLM 故障不会关闭前两项小丑功能。

## 5. 管理训练样本与 prompt

1. 打开面板的“训练样本中心”。
2. “用户输入”填写模型将看到的示例消息。
3. “理想回复”填写希望模型学习的答案。
4. 点击“添加样本”。
5. 使用表格中的“编辑”或“删除”维护样本。
6. 勾选“用于导出”列，点击“保存样本选择”；选择状态保存在 SQLite，刷新和重启后仍保留。
   当前运行时最多取最新的 2 条已选样本作为 few-shot 示例；这是保守的上下文限制，并不表示更多示例必然导致乱码。修改选择后下一条群聊消息会使用新选择。
7. 点击“导出已选 JSONL”生成所选训练数据，或点击“导出全部 JSONL”备份完整样本库。
8. 在“本地 LLM 设置”中编辑系统提示词并保存；该 prompt 会直接用于 Ollama 的实时对话，也会被写入导出的 JSONL。
   也可以双击 `EDIT_PROMPT.bat` 用记事本打开 `data\llm_system_prompt.txt`。保存后先停止机器人，再双击 `START_BOT.bat` 重新启动；面板保存 Prompt 时会自动同步此文件。
9. 保持“旧版硬编码语气过滤”关闭，让 Prompt 直接决定输出；只有确实需要兼容旧格式时才启用。
10. 展开“用已保存 Prompt 实际生成一次”，输入测试语句。核对 Prompt SHA-256 回执、Ollama 原始回复和 Telegram 最终回复。
11. 建议准备 100–200 条，覆盖正常输入、短消息、长消息、玩笑和应拒绝的边界内容。

不要在样本中放入 Bot Token、密码、真实私密信息或他人的敏感资料。
导出训练集只是在准备数据，不代表模型已经训练。真实训练使用隔离的训练环境，并且必须从下节的任务快照显式启动。

## 6. 创建训练任务快照

1. 先在“训练样本中心”添加样本，勾选要使用的行，然后点击“保存样本选择”。
2. 先保存当前 LLM Prompt；任务会冻结创建时的 Prompt、基础模型名、样本和参数，之后修改运行时设置不会篡改旧任务。之前创建的 Qwen 任务快照仍保留原样。
3. 填写任务名、Hugging Face 基础模型、输出模型名和 LoRA 参数。若为当前 Llama 推理模型准备新的训练快照，基础模型应填写 `meta-llama/Llama-3.2-3B-Instruct`；Hugging Face 可能要求先登录并接受 Meta 的模型许可条款。
4. 点击“创建训练任务快照”。
5. 第一次训练前双击项目或便携目录中的 `SETUP_TRAINING.bat`。脚本会检查 NVIDIA 驱动和 Python 3.11，并在 `data\training-venv` 安装独立训练依赖；下载量可能达到数 GB。
6. 重启 UnknowCornbot，确认面板“训练运行时”显示可训练，再点击任务行的“开始训练”。
7. 用“查看状态”检查阶段和最近日志。训练会占用大量 GPU 显存和磁盘；只有 PEFT adapter 权重与配置成功写入后状态才会变为 `completed`。
8. 在任务表下载 ZIP 可备份冻结的数据、Prompt 和参数；训练产物位于 `data\training-jobs\<任务ID>\runs\<本次运行>\adapter`。

`prepared` 表示快照已准备，`queued` / `running` 表示真实训练进程已启动，`blocked` 表示环境预检未通过，`failed` 表示 worker 失败，`completed` 才表示 adapter 文件已验证。默认执行普通 LoRA；4-bit QLoRA 还需要安装 `requirements-train-4bit.txt` 并设置 `TRAINING_QUANTIZATION=4bit`。

Qwen 与 Llama 是不同基础模型，Qwen 任务产生的 LoRA adapter 不能直接挂到 Llama 上。为 Llama 3.2 推理准备 adapter 时必须基于对应的 Hugging Face Llama 基础模型重新训练。训练得到的是 PEFT adapter，不会自动替换 Ollama 模型；投入实时推理前仍需完成适配目标运行时的合并或转换。

## 7. 批量导入与备份

面板接受两种 JSONL，每行一个对象：

```json
{"user_text":"今天又输了","assistant_text":"看来胜利正在绕远路。"}
```

或标准 messages 格式：

```json
{"messages":[{"role":"system","content":"简短回复"},{"role":"user","content":"今天又输了"},{"role":"assistant","content":"看来胜利正在绕远路。"}]}
```

导出的 JSONL 会包含当时保存的系统提示词。备份机器人全部状态时，还应备份 `data/bot.sqlite3`；数据库运行期间同时复制可能不完整，推荐先停止机器人。

## 8. 启用本地模型

1. 安装并启动 Ollama。
2. 当前推理模型是 `llama3.2:3b`；在其他设备上先用 PowerShell 运行 `ollama pull llama3.2:3b`。这只下载模型，不会改动 SQLite 中已有的 Prompt、样本或训练任务快照。
3. 面板保持地址 `http://127.0.0.1:11434/api/chat`。
4. 点击“保存 LLM 设置”，再点击“测试本地模型服务”。
5. 连接成功后勾选“启用 LLM 回复”并保存。

默认“提及机器人或回复机器人”模式下，任何群成员都可以发送 `@UnknowCornbot hello` 开始对话，无需加入目标名单。继续回复机器人的消息即可进行多轮对话。若在面板切换为“所有普通消息”，机器人会尝试参与启用群中的每段普通文字，因此建议同时设置适当的 LLM 冷却。

收到模型输出后，程序会检查重复字符、非英文文字等明显异常并最多重试一次；仍然异常时使用内置短句兜底。发送前还会进行现有格式规范化（包括大小写、部分标点及 `n't` 处理），并最多拆成两条消息。若要检查模型原文与实际发送内容，可用面板里的 Prompt 实测。

当前环境未安装或未启动 Ollama 时，不要启用 LLM。训练依赖检测不等于模型已经训练完成。

## 9. 验收

让一名已加入目标名单的用户发送两条普通文字消息：

- 两条消息都应出现 🤡 reaction。
- 30 秒内最多出现一次 🤡 文字回复。
- 启用并连接本地模型后，按 LLM 冷却出现模型回复。
- 非目标用户、机器人消息和命令消息不触发以上行为。

## 10. 常见错误

- `401`：当前账号不在 `ADMIN_USER_IDS`。
- `403`：命令不在当前启用群中执行。
- `400`：`/addclown` 或 `/removeclown` 没有回复消息。
- `404`：回复消息没有可识别发送者，或移除目标不存在。
- `203` / `204`：LLM 指定用户添加成功 / 已存在。
- `205`：LLM 指定用户移除成功；`108` / `109` 表示该名单非空 / 为空。
- reaction 不出现：检查群 reaction 设置与机器人权限。
- 普通消息完全无反应：在 BotFather 关闭 privacy，并移除后重新加入机器人。
- `getUpdates` 冲突：停止其他使用同一 Token 的本地或云端实例。
- LLM 检测失败：确认 Ollama 正在监听 11434，模型已下载且名称一致。
- EXE 启动失败：查看 EXE 同目录的 `data\launcher.log`；若端口被其他程序占用，修改 `.env` 的 `PORT` 后重启。
- Windows SmartScreen：本地构建的 EXE 没有代码签名时可能出现提示。只运行从本项目源码自行构建或可信来源取得的包，不要关闭系统安全功能。
