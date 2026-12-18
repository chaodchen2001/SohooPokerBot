# SohooPokerBot

SohooPokerBot 是一个运行在 macOS 上的本地自动化工具：通过 **iPhone Mirroring** 捕获真实 iPhone 上的《竞技联盟德州扑克》画面，使用 **Apple Vision + OpenCV** 识别牌桌状态和手牌，调用 **DeepSeek / 通义千问（Qwen）** 做决策，再通过模拟点击在游戏的 play-money 常规桌中自动游戏。

> **使用前请阅读**：本项目仅用于学习、个人自动化测试和 play-money 对局。它能模拟真实用户操作 iOS 游戏，可能违反游戏服务条款并导致账号限制；请自行确认并承担风险。项目与游戏厂商、Apple 均无关联，也不提供任何收益保证。

当前版本：`v0.4.3`

---

## 功能

- 从游戏大厅自动选桌、入座、调整盲注级别并开始游戏。
- 固定窗口布局下的手牌/公共牌识别（Apple Vision OCR + OpenCV 模板匹配）。
- DeepSeek / Qwen 决策，可通过 Web 设置切换厂商、模型、超时、Token 上限、思考深度和系统提示词。
- 自动执行 fold / check / call / raise / ALL IN，并按筹码风险控制行动延迟。
- 每手牌完整记录：所有玩家动作路径、Hero 手牌/公共牌、底池、盈亏、AI 决策理由、Token 和估算费用。
- 本地 Web 中控台：资金曲线、Hero 数据、AI 用量、实时日志、历史对局筛选与详情、模型设置。
- 首页显示 Bot 运行状态（运行中 / 已停止），支持心跳超时检测。
- 同一数据库下防止两个 Bot 同时启动，避免争抢同一个 iPhone 镜像窗口。
- 自动切桌、随机闲聊/表情、随机空闲点击等稳定性功能。

## 界面展示

以下截图使用合成演示数据，用来展示首页、历史对局和设置页；不是真实账号数据。

### 首页

![首页：资金曲线、Hero 数据、AI 用量、Bot 状态和实时日志](docs/images/dashboard-home.jpg)

### 历史对局

![历史对局：游戏级别、牌面图、行动/盈亏和筛选](docs/images/dashboard-history.jpg)

### 设置

![设置：DeepSeek/Qwen、模型、API Key 和系统提示词](docs/images/dashboard-settings.jpg)

## 环境要求

### 必需

| 项目 | 要求 |
|---|---|
| 操作系统 | macOS 15 Sequoia 或更高版本；本项目在 macOS 15.7.3 上验证 |
| 硬件 | 支持 iPhone Mirroring 的 Mac（Apple Silicon 或带 T2 芯片的 Mac）；8GB 内存可运行，已在 M1 8GB 上验证 |
| iPhone | 已安装《竞技联盟德州扑克》，并登录账号；系统需支持 iPhone Mirroring |
| Python | 3.9 或更高；本项目在 Python 3.9.6 上验证 |
| 依赖 | `requirements.txt` 中的 NumPy、SciPy、OpenCV、PyObjC 框架 |
| 网络 | 能访问 DeepSeek 或 DashScope API |
| API Key | DeepSeek 或通义千问 API Key（可在 Web 设置中保存，或使用环境变量） |

### 权限

运行 Bot 的终端/应用（例如 Terminal、iTerm2、VS Code 的内置终端）需要开启：

- **屏幕录制**：System Settings → Privacy & Security → Screen Recording
- **辅助功能**：System Settings → Privacy & Security → Accessibility
- 如果使用 `osascript` 回退点击，可能还需要 **自动化 / System Events** 权限

授权后请退出并重新打开终端/IDE，否则权限可能不生效。

### 游戏与 iPhone Mirroring 准备

1. 在 Mac 上登录与 iPhone 相同的 Apple ID，并打开 iPhone Mirroring，确认能正常看到并操作 iPhone。
2. iPhone 保持解锁状态；Mirroring 窗口不要最小化、不要关闭。
3. 游戏界面使用**繁体中文**；准备一个 6 人常规桌，停留在游戏大厅或等待入座界面。
4. 关闭可能遮挡牌桌的系统弹窗、聊天窗口、玩家资料遮罩等。
5. 不建议使用真实货币或重要账号；建议使用备用设备/账号测试。

## 安装

```bash
# 1. 获取代码
git clone https://github.com/chaodchen2001/SohooPokerBot.git
cd SohooPokerBot

# 2. 创建 Python 虚拟环境
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip

# 3. 安装依赖（如 pyobjc/OpenCV 安装失败，先安装 Xcode Command Line Tools）
xcode-select --install   # 已安装可跳过
pip install -r requirements.txt
```

`bin/sohoo` 可以直接从仓库根目录运行，不强制要求 `pip install -e .`。如果需要全局命令，可以执行：

```bash
pip install -e .
# 或建立软链接
mkdir -p ~/.local/bin
ln -sf "$PWD/bin/sohoo" ~/.local/bin/sohoo
```

检查环境：

```bash
python -c "import cv2, numpy, Quartz, Vision; print('deps ok')"
./bin/sohoo --help
```

## 配置

### 方式 A：Web 设置（推荐）

```bash
./bin/sohoo web
```

打开 `http://127.0.0.1:8765/`，进入「设置」：

1. 选择厂商：DeepSeek 或 Qwen。
2. 输入 API Key，点击「刷新模型」获取该厂商当前可用模型。
3. 选择模型，设置超时、输出 Token 上限、思考深度。
4. 保存模型设置。
5. 在「系统提示词」中编辑并保存策略提示词。

说明：

- DeepSeek 思考深度开启后使用 `deepseek-reasoner`；关闭时使用所选模型。
- Qwen 思考深度通过请求体的 `enable_thinking` 控制。
- Qwen 兼容接口没有返回模型列表时，会使用内置候选列表并提示来源。
- 模型、API Key、超时等设置保存在本地 `data/sohoo.db`，**下一次启动 Bot 时生效**。
- 系统提示词在 Bot 启动时快照；运行中修改不会影响当前 Bot，下一次启动生效。
- 设置页显示的是脱敏后的 API Key；留空保存不会覆盖已保存的 Key。

### 方式 B：环境变量

```bash
export MY_DS_APIKEY="你的 DeepSeek API Key"
export DASHSCOPE_API_KEY="你的通义千问 API Key"
```

如果 Web 设置中已经保存了某厂商的 API Key，会优先使用数据库中的 Key；环境变量作为兜底。可用 `--ai-api-key-env NAME` 指定其他环境变量名。

## 运行

先把 iPhone Mirroring 打开并停留在游戏大厅，然后执行：

```bash
# 示例：盲注 60k/120k，玩 20 手
caffeinate -dimsu ./bin/sohoo -l 60k/120k -h 20

# 或只写大盲级别
./bin/sohoo -l 120k -h 20

# 只读侦察，不发送点击
./bin/sohoo -l 20k -h 5 --dry-run
```

`-l` 表示桌面级别：`60k/120k` 表示小盲 60k、大盲 120k；也可以直接写大盲 `120k`。`-h` 是计划手数。程序从大厅开始，自动寻找目标级别并坐下；打满手数后通过菜单返回大厅。

运行期间：

- 不要操作 iPhone Mirroring 窗口，不要移动 Mac 鼠标到游戏区域，也不要切换桌面/最小化窗口。
- 不要把 Mac 置为睡眠；建议使用 `caffeinate`。
- 可以同时在另一个终端运行 Web 中控台，查看状态和日志；Web 与 Bot 共享同一个 SQLite 数据库。
- 不要同时启动两个 Bot；同一数据库下第二个 Bot 会检测到心跳并拒绝启动。

## 命令行参数

```text
./bin/sohoo -l LEVEL -h HANDS [options]
```

| 参数 | 说明 |
|---|---|
| `-l, --level` | 桌面级别或大盲，例如 `20k`、`60k/120k`、`120k` |
| `-h, --hands` | 目标手数 |
| `--db` | SQLite 数据库路径，默认 `./data/sohoo.db` |
| `--debug` | 保存关键帧到 `logs/debug_<时间>/` |
| `--dry-run` | 不发送点击，只做识别和决策（侦察用） |
| `--no-social` | 关闭随机聊天/表情 |
| `--no-entropy` | 关闭随机空闲点击 |
| `--seed N` | 固定随机种子，便于复现 |
| `--max-minutes` | 全局超时保护，默认 30 分钟 |
| `--ai-provider` | `deepseek` 或 `qwen`；覆盖 Web 设置 |
| `--ai-model` | 覆盖 Web 设置中的模型 |
| `--ai-base-url` | 覆盖厂商默认 base URL |
| `--ai-api-key-env` | 指定 API Key 环境变量名 |
| `--ai-prompt` | 覆盖系统提示词文件路径 |
| `--ai-timeout` | 请求超时（秒） |
| `--ai-temperature` | 采样温度，默认 0.2 |
| `--ai-max-tokens` | 最大输出 Token，默认 128 |
| `--ai-cache-seconds` | 相同状态复用 AI 决策的秒数，默认 8 |

其他子命令：

```bash
./bin/sohoo web [--host 127.0.0.1] [--port 8765] [--db PATH] [--logs-dir PATH]
./bin/sohoo migrate [--db PATH] [--logs-dir PATH] [--delete]
```

`migrate` 用于把 v0.3 及更早版本的 CSV/Markdown 对局历史导入 SQLite；新安装不需要执行。`--delete` 会在导入后删除旧 CSV/Markdown 对局文件（README 和提示词文件不受影响）。

## Web 中控台

默认地址：`http://127.0.0.1:8765/`。

- **首页**：资金曲线、Hero 的 VPIP/PFR/3-bet/激进度、手牌数、胜率、AI 决策数、累计 Token、估算费用、实时日志、Bot 运行状态。
- **历史对局**：每页 20 手；可按盈亏、日期、位置、手牌/公共牌搜索；表格显示游戏级别、牌面图、最后一次行动、行动 EV（当前为 N/A）、盈亏、AI 决策数和底池；点击弹窗查看逐街行动路径与 AI 决策理由。
- **设置**：模型厂商、模型列表、API Key、超时、输出长度、思考深度和系统提示词编辑。
- **实时日志**：读取最新 `logs/sohoo_*.log` 的末尾，最多 1MB。

### 并发说明

| 场景 | 是否可行 | 说明 |
|---|---|---|
| Web + Bot | 可以 | 两者共享 SQLite（WAL 模式）；Bot 写对局/心跳，Web 主要读数据 |
| 两个 Bot（同一数据库） | 不建议，已有保护 | 第二个 Bot 会因检测到运行中心跳而拒绝启动 |
| 两个 Bot（不同数据库/不同目录） | 仍会冲突 | 两个进程仍会争抢同一个 iPhone Mirroring 窗口，不建议 |
| 两个 Web | 默认端口冲突 | 第二个使用 `--port 8766`；同时修改设置时以最后一次保存为准 |

系统提示词在 Bot 启动时加载并缓存；模型和 API 设置也从启动时读取。因此 Web 中保存修改后，需要**重启 Bot** 才会应用。

## 数据与隐私

- 对局和 AI 决策保存到 `data/sohoo.db`（SQLite WAL 模式）。首次运行会自动创建目录和数据库。
- `data/`、`logs/`、`.tmp/` 已被 `.gitignore` 忽略；不要把它们提交到 Git。
- **`data/sohoo.db` 中可能保存 API Key 明文**（文件权限尽力设置为 `0600`）。不要公开、上传或分享该数据库文件。
- Web 服务默认只监听 `127.0.0.1`，没有登录鉴权；不要将 `--host` 暴露到公网。
- 运行日志包含 AI 请求状态、牌桌信息和本地路径；分享日志前请先检查敏感信息。
- 历史数据的动作金额由屏幕/后手变化推断，可能受 OCR、牌桌费用、奖池、切桌影响；资金曲线是桌面后手曲线，不等同于账户余额。
- 已发现历史 OCR 异常手牌会放大统计；升级数据前请自行核对。行动 EV 目前没有 solver/equity 数据源，页面显示 N/A；费用是按内置单价表估算的 CNY 金额。

## 项目结构

```text
.
├── bin/sohoo                 # 仓库内入口
├── sohoo/
│   ├── cli.py                # 命令行、web/migrate 子命令
│   ├── bot.py                # 主循环、选桌、执行、心跳
│   ├── screen.py             # 界面分类、坐标与控件解析
│   ├── ocr.py                # Vision OCR
│   ├── cards.py              # 牌面识别
│   ├── positions.py          # 座位/位置/筹码识别
│   ├── mirror.py             # iPhone Mirroring 窗口捕获与点击
│   ├── ai_advisor.py         # DeepSeek/Qwen 请求与决策
│   ├── config.py             # CLI/Web 设置合并
│   ├── db.py                 # SQLite 数据层
│   ├── history.py            # 手牌动作记录
│   ├── providers.py          # 模型厂商与模型列表
│   ├── pricing.py            # Token 费用估算
│   ├── web.py                # 标准库 HTTP 中控台
│   ├── prompts/              # 系统提示词
│   ├── templates/            # 预生成 OCR/牌面模板
│   └── webui/                # 静态前端、SVG 扑克牌、vendor 资源
├── scripts/
│   ├── generate_card_svgs.py # 生成 52 张 SVG 牌
│   └── build_templates.py    # 重建 OCR 模板（需参考截图）
├── docs/images/              # README 界面截图
├── tests/                    # 离线单元测试
├── requirements.txt
└── pyproject.toml
```

## 开发与测试

```bash
# 全部离线测试
python3 -m unittest discover -s tests -v

# 重新生成 web 牌面 SVG
python3 scripts/generate_card_svgs.py
```

当前测试共 **69 项**。测试覆盖 OCR/位置解析、行动延迟、点击随机化、AI 请求解析、SQLite 迁移、Web API、Bot 状态和并发保护等。

`scripts/build_templates.py` 用于维护 OCR 模板，需要参考游戏截图 `temp/*.png` 和 `scripts/assets/poll_*.png`；当前检出的工作树不包含这些参考截图。运行程序只需要已提交的 `sohoo/templates/` 预生成模板。`scripts/generate_card_svgs.py` 不依赖这些截图，可直接运行。

## 常见问题

**启动时报 API Key 缺失**

在 Web「设置」中保存 Key，或设置对应环境变量后重新启动 Bot。使用 Qwen 时注意环境变量名是 `DASHSCOPE_API_KEY`，不是 DeepSeek 的 `MY_DS_APIKEY`。

**找不到 iPhone Mirroring 窗口 / 识别不到页面**

确认 iPhone Mirroring 已连接并打开、窗口未最小化、游戏为繁体中文、Mac 已授予屏幕录制权限，并保持游戏在大厅/目标桌面。权限修改后重启终端。

**Bot 拒绝启动，提示 another Bot is already running**

同一个数据库已经有一个 Bot 在运行。关闭旧 Bot（或等待其心跳超过 20 秒后自动失效）再启动。不要在未停止第一个 Bot 的情况下强行运行第二个。

**Web 端口被占用**

```bash
./bin/sohoo web --port 8766
```

**修改 Web 设置后当前 Bot 没反应**

这是设计行为：模型、API Key、超时、Token 上限、思考深度和提示词都在 Bot 启动时读取；请停止并重新启动 Bot。

**Qwen 模型列表为空或显示内置列表**

DashScope 兼容接口可能不提供 `/models`。可以在模型下拉框中手动选择已支持的模型，或根据厂商控制台的模型名填写。DeepSeek 厂商列表通过 `/models` 实时请求。

**Web 首页 AI 决策数/Token/费用为 0**

这些统计从 v0.4 的新对局开始记录；旧 CSV/Markdown 迁移的历史对局不会回填旧日志中的 AI 决策/token。

**历史盈亏曲线异常放大**

历史数据中可能存在 OCR 后手异常；当前数据库原样保留，没有自动剔除。需要严格统计时请先在历史对局中核对或另行清洗。

## 已知限制

- 仅支持 macOS + iPhone Mirroring；不支持 Windows、Linux、Docker、Android 或 iOS 模拟器。
- 依赖固定的游戏界面布局和繁体中文文本；游戏版本、字体、分辨率或 UI 改动可能导致识别失败。
- 没有公开的 iPhone Mirroring 输入 API；点击依赖 macOS 辅助功能/CGEvent，运行时会占用鼠标和窗口焦点。
- 行为受 AI 模型与提示词影响，可能出现错误决策或超时；本工具不保证盈利，也不构成扑克策略建议。
- AI 可能在推理或 JSON 输出时超时/失败；失败时会执行安全的过牌/弃牌回退。
- Qwen 的思考参数和模型列表取决于具体账号、模型和接口版本。
- 自动化操作可能触发游戏厂商的风控；请使用低价值/play-money 账号，并自行确认合规性。

## License

当前仓库未附带 LICENSE 文件，默认保留所有权利。如计划公开分发或商用，请先补充明确的许可证。

## 仓库

- GitHub: <https://github.com/chaodchen2001/SohooPokerBot>
- 当前版本：`v0.4.3`

发布时使用的 GitHub Token 仅用于推送本仓库，不是运行本程序的依赖，也不应写入代码或提交到仓库。
