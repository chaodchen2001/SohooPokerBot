# 竞技联盟德州扑克稳定性测试

## 背景
此项目用于利用macos的镜像功能，结合ai大模型实现自动玩ios德州扑克的功能。
竞技联盟德州扑克是一款在appstore的正版游戏，不含真实的金钱筹码；

游戏名称：竞技联盟德州扑克
游戏语言：繁体中文
游戏规则：常规桌扑克：每个玩家有10s思考时间，超过思考时间系统默认ford/check

## 技术栈
- 开发语言：python3
- 核心决策：DeepSeek Chat Completions API（OpenAI 兼容；v0.3 起唯一引擎，OpenSpiel 已移除）
- 图片识别/牌面分析：Apple Vision + OpenCV
- 截屏：Quartz 进程内窗口捕获（v0.3）
- 自动点击：随意
- 自动点击离散程度/空间熵增：NumPy、SciPy
- 数据与中控台：SQLite（`data/sohoo.db`）+ Python 标准库 HTTP 服务；前端 Alpine.js + Chart.js（本地 vendor，无构建步骤）

## 安装与运行

环境：macOS（已授权屏幕录制与辅助功能），Python 3.9+。依赖见 `requirements.txt`（pyobjc、OpenCV、NumPy、SciPy；不再包含 OpenSpiel）。

```shell
pip3 install -r requirements.txt

# API key：v0.4 起可在 web 设置页保存到本地数据库；环境变量仍作为兜底
export MY_DS_APIKEY="你的 DeepSeek API Key"

# 程序入口（仓库内 bin/sohoo，或已链接到 ~/.local/bin/sohoo）
./bin/sohoo -l 20k -h 10

# v0.4：启动本地数据中控台（独立进程，默认 http://127.0.0.1:8765）
./bin/sohoo web

# 旧版 CSV/Markdown 历史一次性迁移到 SQLite；成功后删除旧对局数据
./bin/sohoo migrate --delete

# 可选参数
#   -l LEVEL      牌局级别；20k 表示盲注 10K/20K
#   -h HANDS      要玩的手数
#   --debug        保存关键帧到 logs/debug_<时间>/（JPEG）
#   --no-social    关闭随机聊天/表情
#   --no-entropy   关闭随机空闲点击
#   --seed N       固定随机种子（复现测试用）
#   --max-minutes  总超时保护
#
#   --db FILE                        SQLite 路径，默认 ./data/sohoo.db
#   --decision ai  v0.2 兼容参数；AI 是唯一后端，OpenSpiel 已移除
#   --ai-provider deepseek|qwen      覆盖 web 设置中的厂商
#   --ai-api-key-env NAME            API key 环境变量；未传时 deepseek=MY_DS_APIKEY、qwen=DASHSCOPE_API_KEY
#   --ai-model NAME                  覆盖 web 设置中的模型
#   --ai-base-url URL                覆盖厂商默认 base URL
#   --ai-prompt FILE                 覆盖系统提示词文件
#   --ai-timeout / --ai-max-tokens   不传时读取 web 设置（默认 4.5 / 128）
#   --ai-temperature / --ai-cache-seconds
#                                    --ai-max-tokens 默认 128（action + 简短 reason）
# 已移除：-a/--aggression、--no-ai-fallback、--decision open_spiel
```

脚本从**大厅**启动，自动选择牌桌、调整为 10K/20K 并坐下；打满指定手数后通过菜单返回大厅。

### v0.3 运行说明

- **AI 唯一后端**：每次决策要求 AI 返回 `action`、`preset` 和一句简短的 `reason`（例如 `{"action":"fold","reason":"..."}`）；reason 只用于日志复盘，不参与执行。equity/share/pot_odds 等字段不再请求。AI 请求失败时由自动化层执行安全过牌/弃牌，不再回退 OpenSpiel。
- **AI 行动历史**：每次 AI 决策的 state 都附带当前手牌 `action_history`，包含从翻前到当前决策前的全部已观察行动，每条含街、座位/位置、是否 Hero、动作、原始动作、金额、后手、底池。本手内不截断；下一手牌开始自动清空，不把上一手行动带入下一手。
- **手牌记录（v0.4 更新）**：每手结束写入 SQLite `data/sohoo.db`（hands/actions/ai_decisions）；不再生成 CSV/Markdown 对局文件。动作金额由后手变化推断，受 OCR、牌桌费用/奖池影响可能是近似值；超时自动弃牌等隐藏动作可能不可见；切换牌桌时桌面后手可能重置，资金曲线是桌面后手曲线，不等于账户余额曲线。旧版 CSV/Markdown 已迁移并删除，详见 v0.4。
- **自动切桌**：达到随机 30–50 手间隔后，在每个手牌结束检查一次；当 Hero 后手低于 `2 × 最大带入` 时，使用牌桌菜单的 `切換牌桌` 继续游戏。带入从选择牌桌界面的 `最小/最大 買入` 解析，假设当前勾选 `最大買入`。
- **能耗/速度**：截图改用进程内 Quartz 窗口捕获，不再每帧启动 `screencapture`；Vision OCR 使用内存 JPEG（默认质量 90），高分辨率 2x 座位识别只在手牌开始时执行；点击激活优先使用 Cocoa，失败才回退 osascript。
- **OCR 稳定性**：每次识别新建 Vision request/handler，失败自动重试，并在线程内自动释放 PyObjC 对象；可选的 2x 座位 OCR 失败时自动退回 1x，不再中断整局运行。
- **行动延迟**：执行 AI 策略前按“本次动作涉及筹码 / 自己后手”线性等待 1–4 秒；全下或跟全下约 4 秒，小额跟注约 1 秒。接近 10 秒回合上限时会自动缩短，避免超时。
- **界面说明**：当前游戏牌桌的返回菜单入口实际在左上角（参考图 `temp/back.png`，需求写成右上角）；切桌流程沿用该返回按钮打开菜单后点击 `切換牌桌`，在新牌桌出现座位提示时自动入座。

## 游戏界面参考图
./temp/tap_palyer.png           点击[其他玩家]头像时
./temp/select_table.png         点击[选择牌桌后]选择牌桌级别
./temp/bet.png                  点击[加注]按钮后
./temp/home.png                 进入游戏后的主页面
./temp/gameing.png              正在游戏中（还没轮到我决策）
./temp/my_turn2.png             轮到我决策
./temp/my_turn3.png             轮到我决策
./temp/tap_me.png               点击我自己头像，可以发送表情
./temp/my_turn.png              轮到我决策
./temp/chat.png                 点击左上角往下数第二个按钮（说话按钮）
./temp/back.png                 点击左上角第一个按钮（返回按钮）
./temp/back_to_home.png         点击[返回大厅]后
./temp/bet_sizing_config.png    游戏自定义的下注尺度


## 版本列表
### v0.1
最初版本的程序从命令行启动，两个必选参数是牌局级别和手数；另外提供了可选的策略松紧参数 `-a`。例如：
```shell
sohoo -l 20k -h 10
# 进入盲注 10K/20K 的常规桌玩 10 手，然后通过菜单返回大厅
sohoo -l 60k -h 100 -a tight
# 更保守的策略
```
#### 版本需求: 
- [x] 在大厅界面开始运行脚本，能顺利选择牌桌，并且进入游戏对局
- [x] 能正确识别公共牌以及手牌信息
- [x] 能正常调用OpenSpiel做决策（下注使用游戏自定义的下注尺度）
- [x] 能随机发送短语对话和随机发送表情。
- [x] 能正常辨别出当前游戏界面是否轮到我进行决策还是在其他玩家回合
- [x] 能利用NumPy、SciPy让每一次点击的坐标具备离散性，以及具备空间熵增性（空闲点击限定在安全的空白区域，避免误触玩家头像/按钮）；
- [x] 在20k级别完成10手牌自测；过程中发现的问题已修正（见下方自测结果）。
- 有不确定拿不准的信息即使停下来问我
- mac上的镜像我一直为你开着，你随时可以操控我的iPhone；

#### v0.1 实现说明
- **界面/识别**：Quartz 定位 iPhone 镜像窗口并截图；Apple Vision OCR + OpenCV 模板识别手牌、公共牌；固定镜像窗口 1324×688 的坐标布局。
- **位置与筹码**：用 D 图标、小盲/大盲标签与玩家标签识别按钮位及所有位置；对座位区域再做一次 2 倍放大的 OCR，避免顶部座位筹码/盲注标签漏识别；同一手牌内冻结已入局玩家集合，中途新坐下的人不会改变本手位置/对手数。解析每位玩家后手、当前跟注额和有效后手。
- **底池**：翻前汇总当前所有下注；翻后使用牌桌上的累计底池显示，再加上当前街各玩家已下注的筹码，避免把当前大注误判为异常大的超额下注。
- **决策**：OpenSpiel `universal_poker` 对每位对手随机发牌，计算对当前仍在牌局中的对手的权益；结合位置、底池赔率、SPR、有效后手、所有玩家后手决定 fold / check-call / raise，使用游戏提供的自定义下注尺度。
- **下注尺度**：只点击当前面板中 `enabled` 的尺度；按自己的后手和可用尺度逐级降级，不足时用 ALL IN；目标金额会与面板显示值/最大值核对。没有 check 按钮时（例如面对全下），check 意图会降级为 fold，行为只使用游戏当前提供的选项。自己的筹码已经全下后，不再处理本手后续动作条。结算/全下动画中若没有可读的行动标签，只记录警告、不盲目点击。
- **松紧参数**：`-a tight` 使用原始保守阈值；`normal`（默认）乘以 0.70 的底池赔率门槛并降低价值下注/加注门槛；`loose` 更松（0.58）。口袋 8 在普通加注入池的常见局面下，`normal` 会跟注而不是弃牌。参数只影响策略阈值，不改变下注尺度合法性。
- **社交**：每条手牌独立以低概率随机选择发送 chat 或 emote，两者独立、不按顺序保证；表情点击表情本体（文字上方），而非文字标签。频率已降低（空闲点击约 10–18 秒一次；社交冷却 12 秒）。
- **点击离散/空间熵**：按钮内用 Sobol 序列抖动，空闲点击只在避开头像/按钮的安全区域随机选取，并记录网格空间熵。误触其他玩家头像打开资料遮罩时，先点空白处关闭，必要时再点遮罩右上角 X。


#### 自测结果（2026-12-15）
- 命令：`sohoo -l 20k -h 10 --seed 4 --debug -a normal`（盲注 10K/20K；为覆盖两种社交动作使用了固定种子）
- 结果：10/10 手正常完成；`exit: success`，自动通过菜单返回大厅；社交动作 chat=1、emote=1；空闲点击空间熵 4.90 bits；未触发超时/踢下桌。
- 日志：`logs/sohoo_20261215_162828.log`；调试帧：`logs/debug_20261215_162828/`；表情截图：`logs/debug_20261215_162828/0012_emote_sent_貪婪.png`。
- 本次运行验证了高分辨率座位识别、无等待画面时由手牌变化触发的新手牌识别、当前街底池计算、表情本体点击（本手发送「貪婪」，截图可见玩家头像上的表情）以及聊天短语发送（「謝謝！」）。
- 策略阈值抽检：8♥8♠ 在 6 人桌 UTG、底池 50K、跟注 20K 时，`normal` 的 equity 0.202 ≥ required 0.175，选择跟注；`tight` 仍保留更保守的弃牌线。


### v0.2
> 历史版本说明。v0.3 已彻底移除 OpenSpiel；当前 AI 返回 `action`/`preset`/简短 `reason`，不再请求 equity/share/pot_odds 等字段，也不再回退 OpenSpiel。以下 v0.2 段落仅作历史记录。

我认为OpenSpiel策略过于鱼了；我打算把决策系统换成 AI决策；OpenSpiel可以保留，新增一个命令行参数可以让我把决策系统切换到ai决策；把ai决策和OpenSpiel决策模块化，默认使用DeepSeek的API接口，然后我将在环境变量中定义APIkey，唯一注意的点可能是在提示词中和AI约定好输入输出格式，因为当前的策略是按照OpenSpiel的输出格式设计的，那这一块尽量不要改，让AI的决策输出跟OpenSpiel一样就行了，然后让AI尽量按照GTO的打法进行决策，给AI的系统提示词设置为项目路径下的文件，我可以不用改代码就能对AI的策略做出调整；此次开发任务暂没有真机测试环节，所以镜像中没有正在使用的iPhone；代码开发完成后告诉我即可；另外开发之前使用git工具对当前版本做一下本地的commit；以便将来随时可以回滚到当前v0.1版本；

#### v0.2 实现说明
- **模块化**：`decision.py` 定义统一 `Decision` 数据结构与 `DecisionEngine` 接口；`advisor.py` 保留 OpenSpiel 实现；`ai_advisor.py` 是 DeepSeek/OpenAI 兼容的 AI 实现；`engines.py` 负责按 `--decision` 装配两个引擎。自动化层只依赖统一的 `Decision` 输出，不需要关心后端。
- **AI 输入**：除了 hero/公共牌、底池、跟注额、位置、SPR、后手、对手数，还传入当前街每位玩家的座位/位置/后手/是否弃牌/最近动作标签，以及 `available_actions`、`allowed_presets`、`call_kind` 等。这样 AI 能看到所有玩家的后手和实际可选项。
- **AI 输出格式**：与 OpenSpiel 完全一致：`{"action":"fold|check_call|raise","preset":"1/2底池|全底池|2倍底池|ALL IN|null","equity":0-1,"share":...,"pot_odds":...,"reason":"...","opponents":N}`。`action`/`preset` 会严格校验；`raise` 但 `can_raise=false` 或 preset 非法会触发回退。缺失的 equity 会尝试用 OpenSpiel 估计值补齐，share/pot_odds 会按实际状态规范化。
- **GTO 提示词**：默认提示词要求按 6-max GTO 范围、位置、SPR、底池赔率、牌面结构、阻断牌和多人底池调整行动；输出单一动作（混合节点选择最高频动作），优先使用游戏提供的自定义下注尺度。提示词可直接修改。
- **超时/回退**：AI 请求默认 4.5 秒超时；失败、非法输出等会按配置回退 OpenSpiel。缺少 API key 时启动阶段直接报错退出，不会静默使用 OpenSpiel。若没有可读的行动标签（结算/全下动画），自动层仍不会盲目点击；自己的后手全下后跳过本手后续动作条。
- **默认值**：默认决策系统仍为 OpenSpiel；AI 模式默认 DeepSeek：`--ai-model deepseek-chat`、`--ai-base-url https://api.deepseek.com`、`--ai-api-key-env MY_DS_APIKEY`，提示词文件为 `sohoo/prompts/gto_system_prompt.md`。
- **测试**：本次按需求没有做真机/iPhone 镜像测试；完成了离线单元测试：
  ```shell
  python3 -m unittest discover -s tests -v
  ```
  覆盖 AI 请求/解析/缓存/回退、CLI 参数/缺少 key、引擎工厂、牌桌上下文（所有后手与可用动作）以及 OpenSpiel 的 `table` 兼容。另使用 `MY_DS_APIKEY` 实测了 DeepSeek Chat API 连接和 JSON 输出格式（测试未操作 iPhone）。
- **回滚点**：开发前已对 v0.1 代码做本地提交 `98947ef`（tag `v0.1-baseline`）。


### v0.3
### 版本需求
- [x] 彻底移除OpenSpiel策略相关代码和库
- [x] 电脑运行该程序是发热比较严重，程序需要做能耗优化，比如降低截图质量或者采用区域截图？或者更换截屏逻辑？
- [x] 限制ai api接口的返回内容大小，主要用于节省token消耗，理论上ai只需要返回执行结果就行(call/check/ford之类的) 而不必解释为什么这么做
- [x] 把每一手牌从枪口的行动一直到这一手牌结束，把所有玩家的行动路径保存下来，以及资金曲线，用csv或者md的格式，后续可以用于ai的学习复盘以及用可视化界面展示历史战局；
- [x] 行动速度是否还有优化空间，从截图->提取牌面信息->ai决策->模拟点击这个过程，我感觉截图这里也可以适当降低图片质量或者保存为jpg格式等，尽量优化一下；
- [x] 每30-50手牌时，并且筹码量低于2倍带入时，点击右上角的返回->再点击切换牌桌，然后继续游戏；

#### v0.3 实现说明
- **OpenSpiel 移除**：删除 `sohoo/advisor.py`、`sohoo/engines.py`；从依赖中移除 OpenSpiel；移除 `-a/--aggression`、`--no-ai-fallback` 及 `--decision open_spiel`。AI 成为唯一引擎；`--decision ai` 作为 v0.2 兼容参数保留。
- **最小 AI 输出**：v0.3 起初只要求 `action` 和 raise 时的 `preset`；v0.3.8 起恢复一句简短 `reason` 供日志复盘，仍然不要求 `equity/share/pot_odds/opponents`；默认 `--ai-max-tokens 128`。AI 请求失败时由自动化层执行安全过牌/弃牌，不再回退 OpenSpiel。
- **能耗/速度**：截图改为进程内 Quartz 窗口捕获，不再逐帧启动 `screencapture`；Vision OCR 直接使用内存 JPEG，避免临时 PNG 文件；只在手牌开始时运行 2x 高分辨率座位识别；窗口信息缓存、点击激活优先使用 Cocoa。实测运行期间没有新的 `screencapture` 进程；系统已有的 `systemstatusd` 高 CPU 是屏幕捕获旧问题，需要在系统层面重启该守护进程/重启 Mac 才会恢复。
- **手牌记录**：`history.py` 逐帧读取座位动作标签、后手和底池，按牌桌行动顺序写入每手从 UTG 开始的动作路径；输出三个文件：`logs/history_<时间>_actions.csv`、`logs/history_<时间>_hands.csv`、`logs/history_<时间>.md`。包含 Hero 桌面后手/本手净变化/累计净变化的资金曲线、公共牌、初始后手和每个动作的后手/底池。只记录屏幕可见动作，超时自动弃牌等隐藏动作可能缺失；金额由后手变化推断，可能受 OCR、费用和奖池影响；切换牌桌时桌面后手会重置，因此资金曲线是桌面后手曲线，不是账户总余额曲线。
- **自动切桌**：随机间隔 30–50 手（`switch_interval`）；达到间隔后每个手牌结束检查，Hero 后手低于 `2 × 最大带入` 时打开返回菜单并点击 `切換牌桌`。带入从选桌界面 `最小/最大 買入` 解析，假设勾选 `最大買入`；实际牌桌返回按钮在左上角，新牌桌出现座位提示时自动入座。`切換牌桌` 的完整流程已用真机镜像自测（强制间隔 1 手）：返回菜单 → 切換牌桌 → 新桌座位提示 → 入座 → 继续下一手。
- **测试**：离线 `python3 -m unittest discover -s tests -v` 共 36 项通过；使用 `MY_DS_APIKEY` 实测 DeepSeek 最小 JSON 输出；保存帧上做了 40 轮 1x+2x OCR 压力测试无异常；真机镜像完成 1 手完整自测（截图→牌面→AI→点击→历史）、强制切桌自测（2 手），以及最后一次从大厅开始的 1 手完整运行并成功返回大厅。验证时未发现新的 `screencapture` 调用。
- **已知限制**：自动动作追踪依赖画面上的座位标签，隐藏动作/超时自动弃牌可能漏记；动作金额为后手差分推断，不是完美日志。需要精确牌局历史时应以游戏内为准。

#### v0.3.1 修复与追加
- **修复高分辨率 OCR 报错**：`OCR` 不再跨整局复用同一个 `VNRecognizeTextRequest`；每次识别新建 request/handler、在 autorelease pool 中执行、失败重试两次。2x 座位 OCR 现在只作为可选增强，任何非用户中断的异常都会退回 1x OCR，而不是让整局退出。主循环每一步也放入 autorelease pool，避免长时间运行后 Vision/Quartz 对象堆积。
- **新增行动延迟**：在 AI 决策完成后、点击执行前等待 1–6 秒，按风险筹码占自己后手的比例计算；`call` 金额很小约 1 秒，`call` 很大/全下约 6 秒，`raise` 按对应底池尺度估算。延迟受 8.5 秒自设回合预算保护，超时压力下会缩短并在日志打印 `THINK delay ...` / 截断原因。
- **测试补充**：新增 OCR 重试/回退、可选 2x OCR 失败不崩溃、行动延迟映射与回合预算截断测试；总计 36 项离线测试通过。本轮修复没有再次操作真机对局，避免干扰正在进行中的牌局；OCR 使用保存的镜像帧做了 40 轮 1x+2x 压力测试，行动延迟用单元测试覆盖。

#### v0.3.2 调整
- 行动延迟上限从 6 秒调整为 **4 秒**，最小仍为 **1 秒**；映射仍按风险筹码占自己后手的比例计算。当前 36 项离线测试通过。

#### v0.3.3 修复（河牌免费过牌误弃等）
- **免费过牌硬保护**：AI 返回 `fold` 但动作条是免费过牌（`bar.call_kind == "check"`）时，Bot 强制改为过牌并打印警告；同时提示词明确禁止在 `call_amount=0` 或存在 `check` 时弃牌，并补充“公共牌成顺/同花/葫芦时先判断 board plays”。
- **AI 状态与逐帧历史同步**：下注前把历史记录器每帧观察到的 `folded`、后手和当前街 `last_action` 合并进 AI 位置状态，并重算活跃对手数、行动顺序、`after_ratio` 和有效后手；修复了实际只剩 1 个对手却向 AI 报告 3 个、Hero 后手/Turn 标签滞后等状态污染。
- **历史后手保留**：当逐帧轻量 OCR 漏读某个后手时，历史记录器保留上一帧后手，不再回退到可能过期很多帧的位置解析结果。
- **诊断日志**：DEBUG 日志新增完整 `AI request state` 与 `AI raw response`，后续可直接复现/核查每次 AI 输入的对手数、后手、标签和原始输出。
- **下注面板 ALL IN**：最大全下金额的识别区域从窗口右侧 >0.86 放宽到 >0.84，修复参考图中 7.18M 最大额读不到的问题；ALL IN 的 target 缺失时优先使用解析到的 max 金额，仍缺失时确认已选中的 ALL IN 面板，不再降级为跟注。
- **测试**：离线测试增至 **43 项全部通过**；新增免费过牌保护、AI 状态同步、历史标签/后手、最大额解析、ALL IN target 缺失不降级为跟注等回归测试。本轮未操作真机对局，避免干扰当前游戏。

#### v0.3.4 让 AI 看到完整当前手牌行动路径
- **完整 action_history**：`HandHistory` 新增 `current_action_path()`，按顺序返回当前手牌已观察到的全部动作；`Bot` 在每次 AI 决策时将其放入 `action_history`，并由 AI engine 写入 state。每条包含 `seq/street/seat/position/is_hero/action/raw_action/amount/stack_after/pot_after`，不做条数截断。
- **生命周期**：action_history 只来自当前手牌的 `HandRecord`；`start_hand()` 创建新记录，下一手开始时自动清空，不会把上一手行动带入新一手。AI 每次调用仍是无状态的，但每次请求都携带本手到当前为止的完整路径。
- **提示词**：明确要求每个决策先通读 `action_history`，用它推断对手跨街范围，不要只看当前街 `last_action`；并说明下一手开始才会清空。
- **测试**：离线测试增至 **45 项全部通过**；新增完整行动路径/跨街顺序/新一手开始重置、`Bot._decision_table` 与 AI state 携带 `action_history` 的回归测试。本轮未操作真机对局。

#### v0.3.5 修复截图内存泄漏
- **根因**：`Mirror._cg_capture()` 对 `Quartz.CGDataProviderCopyData()` 返回的 `__NSCFData` 使用了 `bytes(data)`。隔离测试发现该转换每帧约泄漏 4MB；84 手、约 72 分钟后可累积到 36GB 的 memory footprint，导致 8GB 机器 swap 用尽、系统暂停进程。
- **修复**：改用 `memoryview(data)` 做零拷贝缓冲区视图，返回前仍用 `np.ascontiguousarray` 复制出独立 BGR 帧；不手动调用 `CGImageRelease`/`CFRelease`（PyObjC 管理包装对象，手动释放会 double-free 崩溃）。`CGWindowListCreateImage`/`CGDataProviderCopyData` 本身经隔离测试不会泄漏。
- **验证**：修复后连续截图 100 帧 RSS 稳定在约 91MB；连续截图+OCR 60 帧 RSS 稳定在约 188MB，不再线性增长。新增回归测试验证截图走 buffer view 且不会调用 `bytes(data)`。
- **测试**：离线测试增至 **46 项全部通过**。本轮未操作真机对局；如遇到进程被暂停，先强制结束 Python 再重启。

#### v0.3.6 83 手复盘与剥削提示词
- **83 手样本（第 84 手为空手）**：Hero 自己 VPIP 约 53%、PFR 约 35%，偏松且过于激进；位置分布约 CO 80%、BTN 69%、SB 67%、UTG 26%。重点问题包括：J9o 翻前 all-in（第 19 手）、转牌成顺却 check（第 65 手）、顶对 A 在多人过牌后连续 check（第 51/42 手）、用 87o 第二对和 ATo/A5o 的 A 高连续跟多街（第 48/56/44 手）、以及 T8s/J8o/72s/T5o/93o 等垃圾牌入池（第 63/72/35/49/58 手）。
- **提示词更新**：加入本游戏 play-money 松弱池画像（VPIP 71%/PFR 16%/Limp 36%/3bet 12%/平均 5.6 人；翻后面对下注约 47% 弃牌、43% 跟注），并写入翻前收紧/隔离 limper/价值 3bet、翻后顶对+ 连续拿价值、转牌成顺成花不慢打、第二对/A 高不要连续跟、河牌三同花/四顺大注尊重等剥削规则。保留此前的 120bb 基准与 action_history 要求。
- **说明**：第 82 手手牌表显示 -47M，但 AI 实际是面对 CO all-in 后弃牌；该笔异常来自历史后手记录，不作为打法错误。测试仍为 46 项通过。

#### v0.3.7 修复 idle click 进场立即触发与随机性
- **启动立即点击**：`next_idle_at` 不再在 Bot 构造时开始计时（大厅/选桌/座位流程超过 10 秒，会在一进牌局就过期）。现在初始为 `None`，每次新一手真正开始后才按随机延迟重新排期。
- **频率**：从固定 `10–18s` 改为随机分段延迟：70% 约 12–24s、22% 约 28–48s、8% 约 60–120s；避免固定节奏。
- **位置**：idle 点仍限制在 6 个 `SAFE_IDLE_RECTS` 内，但坐标改为均匀随机，并从 24 个候选中的熵最高 4 个里随机选择，不再总是取唯一最大熵点，减少重复路径和固定位置感。
- **测试**：离线测试增至 **48 项全部通过**；新增 idle 延迟分布和 idle 点安全区域/变化性回归测试。

#### v0.3.8 AI 简短决策解释
- **输出格式**：AI 每次返回 `action`、raise 时的 `preset`，以及必填的 `reason`；`reason` 为一句话中文，最多约 30 个汉字，只说明最关键的理由，不输出长篇思考过程或额外字段。
- **解析与日志**：`_parse_decision()` 保留 `reason`（超过 60 字符会截断防日志过长），仍容错缺失/非字符串 reason；Bot 原有 `DECISION: ... reason=...` INFO 日志即可看到每次决策解释。`equity/share/pot_odds` 等字段继续忽略。
- **Token**：`--ai-max-tokens` 默认从 64 调整为 128，给简短中文解释留出 JSON 输出空间。
- **测试**：离线测试增至 **50 项全部通过**；新增/更新 reason 保留、缺失/非字符串容错、长 reason 截断、max_tokens 默认值测试。

### v0.4
### 版本需求
- [x] 制作web数据展示中控台，配色参考./tmp/after_click3.png；自选你认为合适的前端框架，要求轻量化方便维护；
- [x] 必须展示数据：
- - [x] 首页
      - [x] 资金曲线
      - [x] hero数据（入池率、3b频率、激进度等等）
      - [x] 已玩多少手牌、ai参与多少次决策、累计消耗多少token价值多少钱、胜率
      - [x] 实时日志窗口，日志截取最新的1m大小就行
- - [x] 历史对局: 用列表的方式展示，每页最多20手牌；
      - [x] 表头：唯一id、时间、位置、手牌、公共牌、最后一次行动、行动ev、此手盈亏；还有其他我没想到的可以加进去
      - [x] 点击列表项目弹出一个窗口可以展示这一手的详情，所有玩家的决策路径；
      - [x] 筛选：亏损/盈利/持平、日期、位置、手牌/公共牌搜索
- - [x] 设置
      - [x] 大模型设置
        - [x] 大模型厂商、模型选择（根据apikey去实时获取模型列表）、APIKEY、超时、输出长度限制、思考深度；支持 qwen/deepseek
        - [x] 系统提示词编辑、保存
- [x] 数据迁移工作：旧 CSV/Markdown 全部导入 SQLite，迁移完成后删除本地旧对局数据

#### v0.4 实现说明
- **技术栈**：SQLite（`data/sohoo.db`，WAL，文件权限 0600）；web 服务使用 Python 标准库 `http.server`；前端是 Alpine.js + Chart.js（`sohoo/webui/vendor/` 本地文件，无 Node 构建步骤），配色参考 `.tmp/after_click3.png` 的紫金/深蓝风格。
- **启动**：`./bin/sohoo web`，默认监听 `127.0.0.1:8765`；可传 `--host/--port/--db/--logs-dir`。web 与 Bot 可同时运行，SQLite 使用 WAL。
- **数据库结构**：`sessions`、`hands`、`actions`、`ai_decisions`、`settings`、`legacy_migrations`。每手牌有唯一自增 `id`，保留来源会话、时间、Hero 位置/手牌/公共牌、后手、净变化、结果、最终底池、完整动作路径；AI 决策单独保存 action/preset/reason/street/位置/token/费用/模型/cache/fallback。
- **首页**：资金曲线（按手牌净变化累计）、Hero 的 VPIP/PFR/3-bet/激进度、胜率、手牌数、AI 决策数、累计 token、估算费用（CNY）、实时日志（最新日志文件末尾最多 1MB，前端 1.5s 轮询）。
- **历史对局**：每页最多 20 手；表头含 ID、时间、位置、手牌、公共牌、最后一次行动（含 Hero 最后行动）、行动 EV、盈亏、AI 决策数、底池；点击弹窗展示全部玩家逐街动作路径和该手 AI 决策理由。筛选支持盈亏、日期、位置、手牌/公共牌搜索。
- **行动 EV**：当前没有 solver/equity 数据源，按确认结果先保留列并显示 `N/A`，不伪造数值。
- **设置**：厂商 DeepSeek/Qwen、模型（`POST /api/models` 用 API Key 实时请求厂商列表，失败/不支持时回退内置列表）、API Key、超时、输出长度、思考深度、系统提示词编辑保存。DeepSeek 思考深度映射为 `deepseek-reasoner`，Qwen 映射为请求体 `enable_thinking`。设置保存到 SQLite，**下次启动 Bot 生效**；API Key 只在设置接口返回脱敏值。提示词仍写回 `sohoo/prompts/gto_system_prompt.md`。
- **AI 用量**：`Decision` 增加 token/provider/model/cached/fallback/cost 元数据；AI 请求解析 `usage`；cache 命中 token 记为 0；Bot 执行决策时写入 `ai_decisions`。费用按 `sohoo/pricing.py` 中可编辑的内置 CNY 单价表估算，仅供参考。
- **数据迁移**：`./bin/sohoo migrate --delete` 导入全部旧 `history_*_hands.csv` / `_actions.csv`，校验后删除 CSV/Markdown 对局文件。本次实际迁移 19 个会话、231 手牌、3006 个动作；按确认未回填旧日志里的 AI 决策/token，因此旧手牌的 AI 决策数/token/费用为 0。旧 `.log` 和调试帧保留。
- **记录变更**：`history.py` 不再创建任何 CSV/Markdown；新数据全部直接写 SQLite。旧 CSV/Markdown 对局数据已删除；说明文档和提示词文件仍保留。
- **历史数据质量提示**：迁移保留 CSV 原值，未擅自清洗；例如手牌 #89（`hero_net=+699,955,000`，最终底池 225,000）和 #216（`hero_net=-47,045,000`）存在明显的后手/OCR 异常，会把累计盈亏与资金曲线放大。Web 目前原样展示，后续如需可增加异常手牌标记或剔除开关。
- **测试**：运行 `python3 -m unittest discover -s tests -v`；v0.4 时共 60 项通过。

### v0.4.1
#### 版本需求
- [x] 手牌和公共牌显示为扑克牌图形，并缩小尺寸
- [x] 首页显示 Bot 运行状态：运行中 / 已停止
- [x] 明确 Web 与 Bot 同时运行、多个 Bot 同时运行时的并发行为

#### v0.4.1 实现说明
- **扑克牌图**：`sohoo/webui/cards/` 内生成 52 张 SVG 牌面；历史列表和详情弹窗使用 `<img>` 显示，列表约 `24×34px`、弹窗约 `34×48px`。SVG 由 `scripts/generate_card_svgs.py` 生成，不依赖外部图片包；`webui/cards/*.svg` 已加入 package data。
- **Bot 运行状态**：`bot_runtime` 表记录 `state/pid/started_at/heartbeat_at/goal_hands/hands_played` 等；Bot 启动时标记 running，主循环每 2 秒写心跳，正常退出/异常退出 finally 标记 stopped。Web 通过 `GET /api/bot/status` 读取，首页 1.5 秒轮询显示“运行中/已停止”；若 `state=running` 但心跳超过 20 秒，视为已停止并提示“心跳超时”。
- **单实例保护**：Bot 启动前检查同一数据库的 heartbeat；若已有另一个 PID 的 Bot 正在运行，则拒绝启动（避免两个 Bot 抢同一个 iPhone 镜像窗口）。旧版本或被杀死的 Bot 在心跳过期后可重新启动。
- **并发说明**：
  - **Web + Bot 可以同时开**：Bot 只写对局/AI 决策/心跳，Web 主要读数据，仅在保存设置/提示词时写；两者共用 SQLite WAL，连接超时 15 秒。
  - **系统提示词在 Bot 启动时快照**：Web 保存提示词后，当前正在运行的 Bot 不会热切换，下一次启动才使用新提示词；模型/API Key/超时/Token 上限/思考深度同样下次启动生效。
  - **两个 Bot 同时开**：同一数据库下会拒绝第二个 Bot；如使用不同 `--db` 或不同工作目录绕开检查，仍会争抢同一个镜像窗口，不建议。
  - **两个 Web 同时开**：默认 8765 端口会冲突，第二个可用 `./bin/sohoo web --port 8766`；两个 Web 同时改设置时以最后一次保存为准。
- **测试**：运行 `python3 -m unittest discover -s tests -v`；v0.4.1 时共 66 项通过。

### v0.4.2
#### 版本需求
- [x] 历史数据新增游戏级别字段，例如 `60k/120k`

#### v0.4.2 实现说明
- **字段**：`hands.game_level` 保存游戏级别；由 `big_blind` 自动推导小盲/大盲（例如 `big_blind=120000` → `60k/120k`，`150000` → `75k/150k`）。新对局直接写入。
- **旧数据回填**：打开数据库时自动检测缺少 `game_level` 的旧表，执行 `ALTER TABLE` 并用 `big_blind` 回填；当前 231 手历史数据已回填为 `10k/20k`、`30k/60k`、`75k/150k`。
- **Web 展示**：历史对局表新增“游戏级别”列，详情弹窗标题显示级别；API 字段为 `game_level`。
- **测试**：运行 `python3 -m unittest discover -s tests -v`；当前共 68 项通过。
