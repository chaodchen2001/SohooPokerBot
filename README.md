# 竞技联盟德州扑克稳定性测试

## 背景
此项目用于利用macos的镜像功能，结合ai大模型实现自动玩ios德州扑克的功能。
竞技联盟德州扑克是一款在appstore的正版游戏，不含真实的金钱筹码；

游戏名称：竞技联盟德州扑克
游戏语言：繁体中文
游戏规则：常规桌扑克：每个玩家有10s思考时间，超过思考时间系统默认ford/check

## 技术栈
- 开发语言：python3
- 核心决策库：OpenSpiel（v0.1/v0.2 可选）
- AI决策（v0.2 可选）：DeepSeek Chat Completions API（OpenAI 兼容）
- 图片识别/牌面分析: Apple Vision + OpenCV
- 自动点击：随意
- 自动点击离散程度/空间熵增：NumPy、SciPy

## 安装与运行

环境：macOS（已授权屏幕录制与辅助功能），Python 3.9。依赖见 `requirements.txt`（pyobjc、OpenCV、NumPy、SciPy、OpenSpiel）。

```shell
pip3 install -r requirements.txt

# 程序入口（仓库内 bin/sohoo，或已链接到 ~/.local/bin/sohoo）
./bin/sohoo -l 20k -h 10
sohoo -l 20k -h 10 -a normal

# 可选参数
#   -l LEVEL      牌局级别；20k 表示盲注 10K/20K
#   -h HANDS      要玩的手数
#   -a STYLE      策略松紧：tight / normal / loose，默认 normal
#   --debug        保存每一步截图到 logs/debug_<时间>/
#   --no-social    关闭随机聊天/表情
#   --no-entropy   关闭随机空闲点击
#   --seed N       固定随机种子（复现测试用）
#   --max-minutes  总超时保护

# v0.2 新增（AI 决策为可选模式；默认决策系统仍是 OpenSpiel）
#   --decision open_spiel | ai       默认 open_spiel；设为 ai 使用 DeepSeek
#   --ai-api-key-env NAME            API key 所在环境变量，默认 MY_DS_APIKEY
#   --ai-model NAME                  AI 模型，默认 deepseek-chat
#   --ai-base-url URL                OpenAI 兼容接口地址，默认 https://api.deepseek.com
#   --ai-prompt FILE                 可编辑的系统提示词文件
#   --ai-timeout / --ai-temperature / --ai-max-tokens / --ai-cache-seconds
#   --no-ai-fallback                 AI 失败时不回退 OpenSpiel
```

脚本从**大厅**启动，自动选择牌桌、调整为 10K/20K 并坐下；打满指定手数后通过菜单返回大厅。

### v0.2 使用 AI 决策

```shell
export MY_DS_APIKEY="你的 DeepSeek API Key"
sohoo -l 20k -h 10 --decision ai
# 可选：--ai-model deepseek-reasoner
#       --ai-prompt /path/to/custom_gto_prompt.md
#       --no-ai-fallback
```

- 默认决策系统仍是 `open_spiel`；**加 `--decision ai` 才切换到 AI**。
- AI 模式默认调用 DeepSeek API；模型为 `deepseek-chat`，接口为 `https://api.deepseek.com`，API key 默认读取 `MY_DS_APIKEY`。
- 可用 `--ai-base-url`/`--ai-model`/`--ai-api-key-env` 改接其他 OpenAI 兼容服务。
- 系统提示词默认位于 `sohoo/prompts/gto_system_prompt.md`，可直接编辑，无需改代码；也可用 `--ai-prompt` 指定另一个文件。程序每次决策都会重新读取提示词和牌局状态。
- AI 决策失败（超时、网络、非法 JSON 等）时默认回退到 OpenSpiel（`--no-ai-fallback` 可关闭）；相同状态在 `--ai-cache-seconds`（默认 8 秒）内复用 AI 结果，避免重复请求导致超时。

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
