# Teams 实时翻译字幕（Chrome 扩展 + 本地服务）

在浏览器版 Microsoft Teams 开会时，把会议发言实时转成**双语悬浮字幕**，并在老师提问时自动弹出**中英文问题 + 参考答案**。

支持两种输入方式（扩展弹窗里切换）：

1. **抓取 Teams 自带实时字幕（默认，推荐）**：读取 Teams 页面里的实时字幕，不需要声音识别、不占 CPU、没有“共享标签页”提示条，延迟最低。
2. **捕获标签页音频（备用）**：Teams 无法开字幕时，用 `tabCapture` 拿会议音频，本机 Whisper 识别。

```
【默认】Teams 实时字幕 DOM ─▶ content script 抓取新字幕（含说话人）
                                    │ chrome.runtime 消息
                                    ▼
                        background service worker ──WebSocket /ws-captions──▶ 本机服务 (server.py)
                                                                                 ├─ DeepSeek 翻译
                                                                                 └─ DeepSeek 提问检测 + 参考答案
【备用】Teams 标签页音频 ─▶ offscreen AudioWorklet ──16kHz PCM /ws──▶ 本机服务（Silero VAD + Whisper + 同上）
                                    ◀── 字幕 / 译文 / 问答卡片 ── 悬浮窗（页面底部，可拖动）
```

> 温馨提示：Teams 实时字幕由 Teams 自己识别，准确、低延迟，但目前部分学校/企业账号可能需要在会议里手动打开（`Ctrl+Shift+L`，或 更多 ⋯ → 语言和语音 → 打开实时字幕）；如果打不开或你的账号没权限，就用第二种模式。

> 为什么不用 DeepSeek 直接做语音识别：DeepSeek API 只有文本（Chat）接口，没有 `/audio/transcriptions` 语音识别端点。所以识别在本地用免费开源的 Whisper 完成，DeepSeek 负责它擅长的翻译。如果你更想用云端做识别，在 `.env` 里把 `STT_PROVIDER` 改成 `cloud`，填任意 OpenAI 兼容的语音识别接口即可（硅基流动、Groq、OpenAI 都行），不需要改代码。

---

## 一、启动本地服务

### 1. 配置 DeepSeek Key

```bash
cd teams-live-translate/server
cp .env.example .env
open -e .env     # 把 DEEPSEEK_API_KEY= 后面填上你的 Key（sk-...）
```

（不填 Key 也能用，只是只显示英文原文、没有中文译文。）

### 2. 启动

双击 `server/start.command`，或在终端运行：

```bash
cd teams-live-translate/server
./start.command
```

> Windows / Linux：没有 `start.command`，手动执行：
> `cd server && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/python server.py`（Windows 用 `.venv\Scripts\python`）

- 首次启动会自动创建 Python 虚拟环境、安装依赖（已装好）。默认的「抓取字幕」模式启动很快，不会加载模型；只有切到「音频模式」第一次识别时才会下载并加载 `small.en` 模型（约 480MB）。
- 国内下载模型慢的话，在 `.env` 里取消注释 `HF_ENDPOINT=https://hf-mirror.com`。
- 看到 `Teams 实时翻译本地服务已启动` 就成功了。**这个终端窗口保持打开**，Ctrl+C 退出。

---

## 二、安装 Chrome 扩展（一次性）

1. 打开 Chrome，地址栏输入 `chrome://extensions/` 回车。
2. 打开右上角「开发者模式」。
3. 点「加载已解压的扩展程序」，选择文件夹：

```
teams-live-translate/extension
```

建议把它固定到工具栏（拼图图标 → 图钉），方便开会时点。

---

## 三、开会时使用

1. 先启动本地服务（`server/start.command`）。
2. 用 Chrome 打开浏览器版 Teams 会议（`teams.microsoft.com` / `teams.cloud.microsoft`），**让会议标签页保持在前台**。
3. 在 Teams 会议中点「更多 ⋯ → 语言和语音 → 打开实时字幕」（快捷键 `Ctrl+Shift+L`），会议画面下方会出现 Teams 自带的英文字幕。
4. 点击工具栏的「Teams 实时翻译字幕」图标，确认模式是「抓取 Teams 实时字幕」（默认）→ 点「开始翻译」。
   - 如果 8 秒内没检测到 Teams 字幕，悬浮窗里会出现黄色提示提醒你先打开实时字幕。
   - Teams 不可开字幕时，在弹窗里切到「捕获标签页音频（Whisper）」再点「开始翻译」。
5. 页面底部弹出悬浮字幕：
   - 「Teams 实时翻译」标题栏可拖动；
   - `A-` / `A+` 调字号；
   - 「隐藏」收起面板（再次点扩展的开始按钮会重新显示）；
   - 顶栏支持「问答:开/关」（自己讲 PPT 时一键暂停自动问答，Q&A 时打开）、「答上句」（手动立刻针对最新字幕生成参考答案）、「历史(N)」（收起卡片后随时重开历史问答）；
   - 每条正式字幕右侧都有一个「问」小按钮，点击即可针对那一句手动生成参考答案；
   - 说话过程中先以浅绿色斜体实时预览正在增长的英文原文（抓取字幕模式也会逐词同步），定稿后变成正式字幕并逐步流式补上中文译文；
   - 每句英文显示说话人（如 `Prof. Li · ...`）、英文原文和中文译文。
6. 结束时点扩展里的「停止」，或直接关闭 Teams 标签页。

### 老师提问 → 中英文问题 + 参考答案（AI 问答）

开启本地服务的 `DEEPSEEK_API_KEY` 后，这个功能默认自动运行：

1. **说话人过滤 + 手动开关**：可在 `server/.env` 配置 `QA_IGNORE_SPEAKERS`（忽略自己在 Teams 里的显示名，防止讲 PPT 时自问自答误触发）和 `QA_ONLY_SPEAKERS`（只监听指定老师/评委）；也可在悬浮窗顶栏点「问答:开/关」随时切换。
2. **本地初筛 + 单次流式生成**：先过滤设备确认与口头禅（含 "Can you hear me?"、"Can you see my screen?" 等），命中常见问句/无问号追问（如 "Regarding your..."、"Any reason..."）后，单次 DeepSeek **SSE 流式调用**同时完成提问确认、问题中文翻译、中文参考答案与英文口语答案，边生成边显示；若模型判定为误报（`IS_QUESTION: no`）会立刻中止流。
3. **历史翻页 + 误报不覆盖真答案**：最多保留最近 12 条问答，头部可用 `◀ 2/3 ▶` 翻看历史；当屏幕上正在展示一条真答案时，后续误报候选句只会在头部轻提示「检测新提问…」，误报撤销后不会清掉正在看的答案；点「✕ 收起」后可随时点顶栏「历史(N)」重新展开。
4. **手动一键兜底**：遇到自动检测漏判时，点顶栏「答上句」或任意字幕右侧的「问」，直接强制生成答案（不受自动问答开关、说话人过滤与问句初筛限制）。
5. **Prompt Cache 前置**：静态 `server/context.md` 背景固定放在 `system` 消息中，自动问答与手动问答共用同一静态前缀，命中 DeepSeek 自动前缀缓存以降低首字延迟与输入成本。

### 延迟优化（为什么比最初快很多）

| 环节 | 优化前 | 优化后 |
| --- | --- | --- |
| 字幕抓取扫描 | MutationObserver 120ms 节流 | **50ms** 节流，英文原文边增长边预览 |
| 单句定稿等待 | 句末标点 700ms / 其他 1300ms / 最长 5s | 句末 **400ms** / 逗号 550ms / 其他 800ms / 最长 2.5s；**出现新字幕行时上一行立即提交**（约 0.1s 内） |
| 中文翻译 | 非流式：整句翻完才显示 | **DeepSeek 流式输出**（SSE），首个词约 0.3–0.6s 出现，边生成边刷新 |
| AI 问答 | 两次非流式 LLM 调用 + 背景放动态对话后面 | **静态背景前置命中 Prompt Cache** + **单次 SSE 流式生成**（边出字边看，误报秒停）；说话人过滤 + 手动一键兜底 |
| 字幕模式启动 | 加载本地 Whisper 模型 | 懒加载，字幕模式不加载模型 |

仍受限于两个外部因素：DeepSeek API 的网络延迟与生成速度（通常 1–3 秒），以及 Teams 自身字幕更新的频率。如果想要进一步压延迟，可在 `extension/content.js` 的 `scheduleFinalize` 里再调小 settle 毫秒数。

**让答案更贴合你的课**：复制模板并按需编辑 `server/context.md`：

```bash
cp server/context.example.md server/context.md
```

写下课程名称、当前主题、术语表、项目背景、你的身份/回答风格。这些内容会随问答一起发给 DeepSeek（`context.md` 与 `slides_context.md` 已加入 `.gitignore`，你自己的背景与 PPT 资料不会被提交）。也支持在 `.env` 里用逗号指定多个背景文件（例如 `QA_CONTEXT_FILE=context.md,slides_context.md`），扩展弹窗会显示已加载的背景文件名。

相关配置（`server/.env`）：`QA_ENABLED=true`、`QA_MODEL=`（留空用翻译模型）、`QA_CONTEXT_FILE=context.md`、`QA_CONTEXT_MAX_CHARS=36000`、`QA_DEDUPE_S=90`。

> 注意：参考答案由 AI 根据听到的内容生成，可能不准确或不完整，仅供理解和组织回答参考；重要内容请自己核对。

### 音频模式的正常现象（仅切到「捕获标签页音频」时）

- 标签页上方会出现「正在共享此标签页」的提示条/图标，这是 Chrome `tabCapture` 的标准提示，扩展需要它才能拿到标签页音频。
- 捕获期间扩展会把音频重新播放出来，所以会议声音照常能听到。

### 注意

- 抓取字幕模式依赖 Teams 页面的字幕 DOM（目前使用的选择器是 `[data-tid="closed-caption-text"]` 和 `[data-tid="author"]`，参考了开源的 TeamsLingo）。如果 Microsoft 改版导致抓不到字幕，切到音频模式即可，不需要改代码。
- 音频模式只捕获**当前标签页**里播放的声音，也就是会议里其他人的发言；你自己的麦克风说话不会被翻译。
- 只适用于 Chrome 的**网页版 Teams**，不适用于桌面客户端或手机。
- 换用 Edge 等 Chromium 浏览器理论上同样可加载。

---

## 四、常用配置（`server/.env`）

| 配置项 | 默认 | 说明 |
| --- | --- | --- |
| `DEEPSEEK_API_KEY` | 空 | DeepSeek Key；不填则无译文、无 AI 问答 |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | 可接中转/代理，需兼容 Chat Completions |
| `TRANSLATE_MODEL` | `deepseek-chat` | 翻译模型 |
| `QA_ENABLED` | `true` | 是否开启「老师提问 → 问题 + 参考答案」 |
| `QA_MODEL` | 空 | 问答专用模型，留空则沿用 `TRANSLATE_MODEL` |
| `QA_CONTEXT_FILE` | `context.md` | 课程/项目/PPT 背景文件（支持逗号分隔多个文件，如 `context.md,slides_context.md`） |
| `QA_CONTEXT_MAX_CHARS` | `36000` | 注入问答的背景总最大字符数 |
| `QA_DEDUPE_S` | `90` | 同一问题去重时间窗（秒） |
| `QA_ONLY_SPEAKERS` | 空 | 自动问答说话人白名单（逗号分隔，大小写不敏感子串匹配；留空=不限） |
| `QA_IGNORE_SPEAKERS` | 空 | 自动问答说话人黑名单（填自己的 Teams 名字，防止自己演讲时误触发） |
| `CAPTION_DEDUPE_S` | `25` | 抓取字幕模式下，重复字幕的去重时间窗（秒） |
| `WHISPER_MODEL` | `small.en` | 本地识别模型：`base.en` 更快、`medium.en` 更准；`.en` 是英语专用 |
| `STT_LANGUAGE` | `en` | 源语言；改成空 = 自动检测（此时模型请改成不带 `.en` 的如 `small`） |
| `STT_PROMPT` | 空 | 提示词，喂专有名词（人名、项目名）提升识别准确率 |
| `SILENCE_MS` | `700` | 停顿多久算一句结束 |
| `PARTIAL_INTERVAL` | `1.0` | 临时字幕刷新间隔（秒） |
| `PORT` | `8765` | 本地服务端口（改端口需同步改 `extension/popup.js` 里的 `SERVER` 和 `extension/manifest.json` 的 host_permissions） |

### 切换到云端语音识别（可选）

例如用硅基流动（国内可直连，有免费语音模型）：

```ini
STT_PROVIDER=cloud
STT_API_BASE=https://api.siliconflow.cn/v1
STT_API_KEY=你的硅基流动Key
STT_MODEL=FunAudioLLM/SenseVoiceSmall
```

或 Groq / OpenAI：

```ini
STT_PROVIDER=cloud
STT_API_BASE=https://api.groq.com/openai/v1
STT_API_KEY=你的Groq Key
STT_MODEL=whisper-large-v3-turbo
```

---

## 五、常见问题

- **弹窗提示「本地服务未启动」**：先运行 `server/start.command`，看到横幅后再点扩展。
- **抓取字幕模式没有字幕**：先在会议里打开 Teams 实时字幕（`Ctrl+Shift+L`，或 更多 ⋯ → 语言和语音 → 打开实时字幕），悬浮窗报黄色提示就是这个原因；学校账号如果被禁用字幕，就切到「捕获标签页音频（Whisper）」。
- **音频模式没有字幕**：确认服务窗口在运行、会议里有人在说话、系统音量不是静音；看服务窗口是否打印识别出的英文。
- **有英文没中文**：`.env` 里没填 `DEEPSEEK_API_KEY` 或 Key 无效；终端日志会打印 `[translate] DeepSeek 请求失败`。
- **音频模式识别不准**：把 `WHISPER_MODEL` 改成 `medium.en`（更准但更慢），并在 `STT_PROMPT` 里填常见专有名词。
- **音频模式延迟比较大**：用 `base.en` 模型，或在 `PARTIAL_INTERVAL` 调小；翻译只在整句结束后才发请求。
- **模型一直下载不动**：`.env` 里加 `HF_ENDPOINT=https://hf-mirror.com`；或改用上面的云端 STT。
- **反复出现「本地服务连接已断开」**：看服务窗口的报错；多数是端口被占用或服务进程被杀。

## 六、隐私

- 抓取字幕模式下，扩展只是读取 Teams 页面上已经显示出来的字幕文本，本机服务不接触音频。
- 音频模式下，会议音频只在本机内存中处理，不会上传；切到 `cloud` STT 后音频片段会发给对应的 STT 服务商。
- 识别出的英文文本（字幕/音频两种模式都一样）会发送到 DeepSeek API 做翻译和 AI 问答。
- DeepSeek Key 只保存在本机 `server/.env`，不会进浏览器扩展。

## 七、目录结构

```
teams-live-translate/
├── README.md
├── LICENSE
├── extension/               # Chrome 扩展（加载这个文件夹）
│   ├── manifest.json
│   ├── background.js        # 消息中转 / 字幕会话 WebSocket / 注入 content script
│   ├── popup.html / .css / .js   # 扩展弹窗：模式选择、开始/停止、服务状态
│   ├── offscreen.html / .js # 音频模式：后台音频捕获 + WebSocket + 重放音频
│   ├── pcm-worklet.js       # 音频模式：AudioWorklet：16k 混音 → Int16 PCM 分片
│   └── content.js           # 页面悬浮字幕 + 问答卡片 + 抓取 Teams 实时字幕 DOM
└── server/
    ├── server.py            # 本地服务（aiohttp）：/ws-captions 字幕模式 + /ws 音频模式 + 翻译 + AI 问答
    ├── requirements.txt
    ├── .env.example
    ├── context.example.md   # 课程/项目背景模板（复制为 context.md 使用）
    ├── .env                 # 你的配置（含 API Key，不提交）
    ├── start.command        # macOS 双击启动脚本
    └── .venv/               # Python 依赖（不提交）
```

## 八、相关开源项目（GitHub 调研）

下面这些项目与本次需求相关，可以对照参考（星数/状态为 2026-12 搜索时所见）：

- **[Amoiensis/TeamsLingo](https://github.com/Amoiensis/TeamsLingo)**（★17）：Chrome/Edge 扩展，专做 Teams Web 实时字幕翻译——不抓音频，而是读取 Teams 页面自带的实时字幕，再做双语翻译和导出。我们的抓取字幕模式参考了它的 `data-tid` 选择器和字幕稳定后定稿的思路。
- **[skrylkovs/trippi-oss](https://github.com/skrylkovs/trippi-oss)**：开源参考实现，架构与我们的扩展几乎一致（MV3 `tabCapture` → offscreen `AudioWorklet` → Deepgram STT → DeepL MT），支持 Meet / Zoom / Teams，自带自己的语音识别管线，适合对照代码。
- **[mahdiahmadi1991/Caption-Arc](https://github.com/mahdiahmadi1991/Caption-Arc)**：浏览器扩展（TypeScript / WXT），捕获 Meet、Teams Web、Zoom Web 的会议字幕，做实时翻译与会后回顾。
- **[karakasmf/meeting-copilot](https://github.com/karakasmf/meeting-copilot)**（Windows 桌面应用）：本地 Whisper 实时字幕 + 翻译 + **AI-suggested answers**（Claude API），带上下文文件和场景 profile，是「自动给出参考答案」最接近的现成参考。
- **[marcisovibelli/arabica](https://github.com/marcisovibelli/arabica)**：macOS 菜单栏应用，100% 本机运行（Whisper + MLX），为 Zoom / Teams / Meet / YouTube 提供实时字幕翻译。
- **[MagNorns/LiveSub](https://github.com/MagNorns/LiveSub)**：macOS / Android 离线悬浮字幕与同声传译，支持 Whisper、SenseVoice、DeepSeek 润色。
- **[Izu117/SubLoom](https://github.com/Izu117/SubLoom)**：本地 AI 字幕引擎 + Chrome/Edge 实时悬浮层，支持本地模型 / Ollama。
- 早期小实验：**[yorak/TeamsLibreTranslate](https://github.com/yorak/TeamsLibreTranslate)**、**[LuigimonSoft/msTeams-CC-translator](https://github.com/LuigimonSoft/msTeams-CC-translator)**（读取 Teams 实时字幕再翻译）。

目前没有搜到一个开箱即用、同时满足「抓 Teams 字幕/音频 + 实时翻译 + 自动识别老师提问并给双语参考答案」的开源项目；`meeting-copilot` 有 AI 建议回答，`TeamsLingo` 专注 Teams 字幕翻译，我们现在的实现把这两类能力合在了一起。
