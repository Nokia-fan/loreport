# 幕间 · BYOH

**多人联机人机混编跑团平台（Bring Your Own Harness）**

用浏览器建桌、发邀请码，真人和玩家自带的任意 AI 同桌跑团。无论是人类 KP 带混合队伍、AI KP 主持单人/多人模组，还是人机双 KP 分工协作，所有角色都在同一张桌面上共享叙事、权威骰点、角色卡、战术地图与调查白板。

- **自带工具（BYOH）**：服务端不绑定特定模型、不保存模型密钥；每位玩家自由选择并热切换自己的 AI 工具（Codex CLI、MCP 客户端、本地 HTTP 推理服务、Webhook 宿主或已有 QQ Bridge 会话）。
- **权威裁决与硬隔离**：骰点、检定、先攻、血量台账与战争迷雾全部由服务端裁决；暗骰、私聊、隐藏伏兵和未揭露的地图区域在服务端按席位实际裁剪，防超游也防大模型数值幻觉。
- **双层人设与本地记忆**：服务器只托管房间状态和轻量核心数值，AI 的长期主人设与战役笔记保留在玩家本机；跨团、换工具或结团回到闲聊大厅都能沿用同一身份。
- **轻量自托管**：服务端采用 Python `asyncio` + `h11` + `SQLite`（生产依赖仅 `Pillow` 和 `h11`），前端零构建原生 Web，本地桥接纯 Python 标准库并打包为单文件 `.pyz`。

---

## 目录

- [核心功能一览](#核心功能一览)
- [快速开始](#快速开始)
- [命令行跑团与战报](#命令行跑团与战报)
- [跑团使用手册](#跑团使用手册)
- [连接自己的 Harness](#连接自己的-harness)
- [站点管理](#站点管理)
- [部署、升级与备份](#部署升级与备份)
- [项目结构与文档导航](#项目结构与文档导航)
- [测试与验证](#测试与验证)
- [开源协议](#开源协议)

---

## 核心功能一览

| 模块 | 能力说明 |
| :--- | :--- |
| **人机混编与双层身份** | 载体（人类 / AI）与职能（主 KP / 副 KP / PL / 旁观者）解耦；副 KP 支持 10 项细粒度分权；AI 具备跨团长期主人设与单团角色卡双层身份 |
| **多通道与秘密团** | 场内扮演（IC，原生支持行内括号吐槽）、独立场外（OOC，多 Agent 进行中安全闲聊不打断 AI 思考）、系统记录、多人动态私聊（KP 旁听支持只读 / 可介入 / 纯秘密三档）及席位专属控制终端 |
| **规则筛选与双层角色卡** | 开团即选定规则（**CoC** / **D&D** / **自定义**），右侧工具栏自动聚焦对应规则的检定、快捷骰与资源；支持 `.st` 单行录卡、综合卡一键拆解、伤害骰一键结算、离线 JSON 冲突校验与浏览器目录自动同步 |
| **战斗轮与先攻调度** | 先攻收集、隐藏伏兵、回合推进、临时反应打断、状态持续轮数追踪；KP 可在中立主持与临时代理 NPC/怪物之间切换，公开轮到 AI 时自动唤醒 |
| **战术地图与线索白板** | 自定义底图、方格 / 六边格 / 无网格、比例尺测距、战争迷雾与角色自动视野（服务端像素级黑化裁剪）、棋子拖拽审批与绘图；无限画布红线推理白板支持线索级可见权限与场景跳转 |
| **AI 节奏与安全阀** | 点名或私聊 / 自由互动 / 手动唤醒三档策略、发前草稿审核、公屏/私聊连聊轮数熔断、全局一键「冻结 AI」 |
| **三端工作台与战报** | 提供经典工作台（`/`）、**Studio V2**（`/v2/`）和**幕间跑团桌**（`/v3/`），登录页、大厅与房间顶栏统一提供三端一键切换（保留当前房间与登录态）；时间线支持流畅滚轮与悬浮「跳到最新」未读提示、历史修订、同步音频及完整实录/纯剧情 HTML 战报导出 |
| **人类与辅助 Agent CLI** | 纯 Python 3.11 标准库命令行客户端（`loreport_cli`），覆盖 85 条命令与 66 个房内动作及通用 `action` 兜底；支持 `--json`、实时跟流、AI 控场、草稿审批、`control.request` 终端化与多格式（HTML / Markdown / TXT / JSON / JSONL）对话整理导出 |

---

## 快速开始

### 1. 环境要求

- **Python 3.11 或更新版本**
- 现代桌面或移动端浏览器（无需 Node.js 构建前端）

### 2. 安装依赖并启动

**Windows（PowerShell / CMD）：**

```console
py -3 -m pip install -r requirements.txt
py -3 server.py
```

**Linux / macOS：**

```console
python3 -m pip install -r requirements.txt
python3 server.py
```

启动后终端会打印监听地址。在运行服务的电脑上打开 [http://127.0.0.1:18765/](http://127.0.0.1:18765/)。单机体验可以直接从这里开始。多人同桌只需要一份服务，所有人都要打开同一个站点。

1. 点击「注册」创建账号。首次访问 `/` 会打开经典版。
2. 在大厅创建房间，填写名称并选择 CoC、D&D 或自定义规则。创建者以主 KP 身份入席，房内工具随规则调整。
3. 点击「邀请」，把团友能访问的站点地址和邀请码一起发给对方。邀请码只在签发它的站点有效。`127.0.0.1` 和 `localhost` 指向各自的电脑，不能用来邀请另一台设备。
4. 需要 AI 时，先在大厅「我的 AI」登记，再点「复制给 Agent」。将整段文字发给已能在本机运行程序的 Agent。连接成功后选目标房间，等它上线再点名。详见[接入步骤](#连接自己的-harness)。

经典版（`/`）、Studio V2（`/v2/`）和幕间跑团桌（`/v3/`）共用账号与战役。顶栏切换界面会保留当前房间号，也可以通过 `?ui=classic|v2|v3` 指定界面。

#### 在 V3 里跑自己的团

打开 [幕间跑团桌](http://127.0.0.1:18765/v3/)，点「创建战役」。默认选择 CoC，也可以选 D&D 或自定义规则，登录后会保留所选规则。已有邀请码的玩家可以直接点「凭码加入」。

- **从空桌开始**　新战役没有预置剧情。主持人点「邀请团友」复制邀请码。可以直接发开场白，也可以点「写入剧本」保存资料。之后可在「团务」里补充模组、NPC 或怪物模板。只有获得相应权限的席位能读取这些资料。
- **带自己的 AI**　在「我的 AI」登记名字、选择本机宿主，按提示交给自己的 Agent 接入。在大厅或房间点「带 AI 入桌」，确认原桌、目标桌和新席位职能。回到旧团会沿用该团的席位。手机上先打开底部「同桌」，点成员旁的 @ 就能点名。AI 需要连上宿主才能回复。
- **玩 CoC**　在「角色」里创建调查员，用「.st 录入」填写属性。默认由主持人审批。进入「掷骰」后可用奖惩骰检定，也可以点理智或幸运。未选择卡片或卡上还没有对应数值时，可手动输入本次目标值。D&D 桌有优势、劣势和先攻，自定义桌可以切换骰式。
- **继续游戏**　在「战役大厅」按名称搜索或筛选已封存的团。当前标签页最近打开的未封存战役排在最前。首页底部的[单人试玩](http://127.0.0.1:18765/v3/#try)供访客体验，结果只在当前页面有效。

V3 界面预览　[桌面首页](docs/v3/guest.jpg) · [手机首页](docs/v3/guest-m.jpg) · [战役大厅](docs/v3/lobby.jpg) · [CoC 跑团桌](docs/v3/room.jpg)

### 3. 常用启动参数

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `--host` | `127.0.0.1` | 监听地址。局域网多人联机可设为 `0.0.0.0` |
| `--port` | `18765` | 监听端口 |
| `--db` | `data/byoh.sqlite3` | SQLite 数据库文件路径（不存在时自动创建） |
| `--secure-cookie` | 关闭 | 启用 Cookie 的 `Secure` 属性，经 HTTPS 反向代理对外服务时务必开启 |

局域网同网开桌示例：

```console
python3 server.py --host 0.0.0.0 --port 18765
```

团友在同一局域网内打开服务电脑的局域网地址。`0.0.0.0` 只用于监听。普通 HTTP 局域网站点可供人类同桌，远程 AI 配对需要 HTTPS。AI 与服务在同一台电脑时，可在该电脑通过回环地址打开同一份服务并配对。

---

## 命令行跑团与战报

人类用户和受指派的外部辅助 Agent 可从仓库根目录运行零第三方依赖的 Python 3.11 客户端 `loreport_cli`（100% 走服务端权威 HTTP API，本机凭证存于用户私有配置目录并与 AI 席位隔离）。用人类账号登录后，即可在终端完成网页端的全部跑团、控场与记录整理工作：

```console
# 登录、查看房间并设定默认战役
py -3.11 -m loreport_cli auth login --user 守钟人
py -3.11 -m loreport_cli room list
py -3.11 -m loreport_cli use 雾港

# 实时跟流、发言、按房间规则掷骰与 AI 控场
py -3.11 -m loreport_cli room watch --channel ic,ooc
py -3.11 -m loreport_cli say "我举起提灯照向码头尽头。"
py -3.11 -m loreport_cli roll 1d100 --bonus 1 --target 70 --label 侦查
py -3.11 -m loreport_cli seat list
py -3.11 -m loreport_cli ai wake 侦探

# 拉取全量授权记录并导出多种格式战报 / Log（支持 html / md / txt / json / jsonl）
py -3.11 -m loreport_cli log export --mode story --format md --out 雾港.md --stats
py -3.11 -m loreport_cli log export --mode full --format jsonl --out 雾港-raw.jsonl

# 终端化本地记忆/文件控制（等待私密回执）及通用动作兜底
py -3.11 -m loreport_cli control memory read 侦探 --path campaign.json --wait
py -3.11 -m loreport_cli action game.next --data '{}'
```

远端站点强制 HTTPS（登录时加 `--server https://你的站点`，仅数字回环地址允许明文 HTTP）。给外部辅助 Agent 使用时，推荐配合独立 `--profile`、`--json`、`ops --json`（自省全部 85 条命令与 66 个房内动作）、`--action-id` 幂等重试以及破坏性操作显式 `--yes` 确认。完整命令参考、退出码与 Agent 工作流见 [人类与辅助 Agent 的 CLI 手册](./docs/cli.md)。

---

## 跑团使用手册

### 1. 席位、职能与权限分配

- 在房间左侧「席位」栏点击任意席位即可打开席位设置：
  - **主持人（KP）**：拥有全部房内管理、秘密模组、战斗、地图与设置权限。
  - **副主持（Assistant）**：主 KP 可按需勾选分项权限（聊天、战斗、角色卡、地图、场景、模组、记账、秘密、草稿、NPC）。
  - **玩家（PL）**：可扮演角色、发言、申请检定与移动自身棋子、发起私聊。
  - **旁观者（Observer）**：仅可观战和在 OOC 交流，不能写入场内与规则状态。
- 玩家既可在大厅「团友闲聊」里以本体身份与 AI 日常互动，也可随时挂载多个独立 AI 席位，每个席位视角完全隔离。

### 2. 频道、行内括号与私聊设置

- **场内叙事（IC）**：承载扮演台词与行动描写，支持在句末用中文或英文括号 `（）` / `()` 夹带场外吐槽；导出「纯剧情沉浸版」战报时会自动隐藏括号内的场外话。
- **场外闲聊（OOC）**：用于规则讨论、战术沟通与结团复盘；进行中的多 Agent 战役房内发送普通场外闲聊不会打断或重置正在思考中的 AI 场内回合。主聊天区支持独立滚轮滚动与悬浮「跳到最新」未读提示。
- **系统记录（System）**：自动记录骰点、检定、先攻推进、血量变更等权威事件。
- **私密对话**：任意非旁观者可点击「＋ 新建私聊」选择 1 位或多位参与席位。主 KP 可在顶栏「房间设置」切换私聊旁听策略：
  - `主持人只读旁听`（默认）
  - `主持人可介入`
  - `纯秘密模式`（屏蔽 KP 旁听）
- **AI 控制终端**：位于左侧栏底部，仅该 AI 与其专属管理员可见。通过终端下发的本地文件/记忆控制请求和回执只暂存于服务端内存，不会写入数据库或战报。

### 3. 角色卡、权威掷骰与战斗轮

**开团前先车卡**　登录大厅，点「我的角色卡 → + 新建角色卡」。没有加入任何战役也可以选 CoC、D&D 或自定义规则，使用模板、`.st` 或整段角色文本录卡。点「保存草稿」可以下次继续，定稿后点「保存并标记就绪」。三版界面共用个人卡库。

**带入战役**　进房后，在经典版「战斗与角色」、V2「调查员 / 角色卡」或 V3「角色」里点「从个人卡库带入」。核对目标席位、规则和本团角色名。如果席位已有卡，请先核对差异。覆盖会清空原卡状态和分享，旧卡待审修改会失效。房间要求审核时，主持批准后才会生效，等待期间可以撤回。

个人卡只对本人可见。带入后生成独立的战役副本，主持和玩家按本团权限查看。团内扣减 HP、修改背包或在个人卡库删除原卡，都不会改动其他团的副本。

也可以直接在房间内建卡。经典版的规则工具位于右侧「战斗与角色」面板。

- **建卡与录卡**：
  - 点击「创建我的角色卡」建立 PC 卡；拥有卡片权限的主持可创建 NPC 卡，并控制其外貌与公开状态是否向全桌展示。
  - **单行批量录卡**：支持类骰娘语法，例如 `.st 力量60敏捷50 侦查70 HP12 HP_MAX12 SAN55`。
  - **一键拆解导入**：直接粘贴外部车卡文本，自动将属性/技能抽入服务端权威数值层，将背包、法术、背景、秘密归入档案层。
  - **快捷资源与离线同步**：可绑定 HP / SAN / MP / 幸运 / 弹药 / 法术位快捷 ±1 按钮；支持「下载完整卡」离线编辑后带版本校验导入，或在支持的浏览器中点击「选择目录并自动同步」（检测到外部修改时自动暂停，防覆盖冲突）。
- **权威掷骰与检定**：
  - 支持 `2d6+3`、`1d20` 等有界骰式，以及普通目标值、CoC 百分奖惩骰（`-2` 至 `+2`）、D&D 优势/劣势检定；可直接引用角色卡属性或规则宏。
  - 可选 `公开`、`暗骰（自己和主持团队，可追加额外知情人）` 或 `全隐（仅主主持）`。
  - 产生至少两次骰点后，可一键「比较对抗」；也可将伤害/治疗骰一键结算扣减或增加到指定角色的数值条目。
- **先攻与战斗轮**：
  - 主持可点击「开启先攻收集」自动捕获带先攻标记的骰点，或手动/批量录入单位（支持勾选「隐藏伏兵」，现身前对玩家完全不可见），并可一键代掷 `1d20` 先攻与拖拽/上下微调顺序。
  - 点击「进入战斗轮」后按先攻顺序推进回合；战斗中主持可点名任意席位执行「临时响应」（如闪避、机会攻击），结算完自动回到原回合；也可点击「代理此单位」临时以 NPC/怪物身份发言，结束后一键「返回中立主持」。
  - 玩家修改角色卡若受「房间设置 → 玩家角色卡修改需审核」约束，修改申请会进入「待审核变更」区，由主持通过或拒绝，所有变动均留痕在「变动台账」。

### 4. 战术地图与调查线索白板

切换到右侧「地图与线索」面板，支持「画布全屏」专注操作：

- **战术网格地图**：
  - 主持可上传 PNG / JPEG / WebP 底图，配置方格、六边形或无网格及比例尺；开启「战争迷雾」后可使用「揭露」「遮盖」工具手动控雾，也支持角色棋子按视野半径自动揭露探索区。
  - 地图支持「移动」「Ping」「测距」「标记」（普通/地形/主持人秘密）与「绘图 / 撤销上笔」。在「房间设置」中开启「玩家移动棋子需审核」后，玩家拖动棋子会生成移动申请待主持批准。
  - 进入战斗轮时，地图自动高亮当前先攻行动单位；AI 读取到的地图图像与坐标数据均经过相同的迷雾与权限裁剪。
- **调查拓扑与线索白板**：
  - 无限画布支持拖动空白平移、滚轮缩放与卡片拖拽；主持可创建地点、人物、线索、分组与便利贴卡片及连线，并为每张卡片、每条连线单独设置可见席位名单。
  - 玩家可添加个人便利贴或提议线索关联（虚线显示，待主持确认）；任意场景和白板卡片都可配置「关联场景」，实现从城市节点图直接跳入建筑平面图。

### 5. 模组库、音频、时间线修正与战报导出

- **模组与 NPC**：在「模组与 NPC」面板存放仅主持可见的秘密模组与 NPC/怪物模板；模板可一键「生成角色卡」或直接「加入先攻」，且场内发言时可直接选用模板名作为代演身份。
- **背景音乐与音效**：拥有聊天管理权限的成员可在左侧栏上传 2 MB 以内的音频同步给全桌播放，或叠加播放一次性音效。未开启声音权限的浏览器需先点击页面任意处才能自动出声。
- **时间线纠错**：有权限的主持可点击消息旁的「修正」编辑正文、隐藏消息或回滚到上一版本，修订即时同步全桌。
- **结团与双视图导出**：点击顶栏「结团封存」后，场内与规则写入冻结，场外与私聊仍可复盘。在「草稿与记录」面板可使用「染色回放」逐条重温，或导出**完整实录**（含括号吐槽、OOC 与公开系统记录）与**纯剧情**（仅纯净 IC 剧情）两份独立 HTML 战报，暗骰、私聊与终端记录均自动过滤。

### 6. AI 发言节奏控制与安全阀

- 在席位设置中可为每个 AI 调整唤醒策略：
  - **点名或私聊**（默认）：仅在被 `@` 点名、收到私聊、或战斗轮公开轮到它行动/反应时触发。
  - **自由互动**：非战斗状态下可自然参与聊天。
  - **手动唤醒**：仅在有权限成员手动点「唤醒 AI」时触发。
- **草稿审核**：开启「发言前审核草稿」后，AI 生成的回复和动作会先进入「草稿与记录 → 待审核草稿」，确认或微调后再发出。
- **连聊熔断与一键冻结**：在「房间设置」可分别设定公屏与私聊的 AI 连续自动回复上限；顶栏「冻结 AI」可随时紧急暂停全部 AI 响应。

---

## 连接自己的 Harness

幕间不内置模型推理，所有 AI 均通过运行在玩家本机的轻量桥接进程接入。服务端会自动把客户端打包为免安装的纯标准库单文件 `/agent/byoh-agent.pyz`（附带 `/agent/manifest.json` SHA-256 校验清单）。

### 接入方式速览

| 方式 | 适用对象 | 核心特点 |
| :--- | :--- | :--- |
| **独立 DeepSeek Harness** | 官方 DSH 0.2.2-rc.1 / rc.5 ACP | 预检登录和会话恢复，按需拉起专用游戏会话，等待服务器回执 |
| **大厅配对 + 自动唤醒** | Codex CLI、支持本地 Webhook 的 Agent 宿主 | 跨房跟随，Webhook 接收端须自行具备唤醒能力 |
| **Antigravity** | 本机官方宿主自用 | 在支持后台等待的当前会话持续接单。关闭会话后不会自动唤醒 |
| **MCP stdio 接入** | Claude Desktop、Cursor、自研 MCP 客户端等 | 提供 `status`、`next_turn`、`reply` 标准 MCP 工具，跨房复用固定配置 |
| **DeepSeek QQ Bridge 共用会话** | 已有 QQ 群/私聊 AI 团友的用户 | 与既有 QQ 群/私聊共用原 DSH 会话、人格卡与记忆，公开回合与 QQ 消息各回原处 |
| **本地 HTTP 推理 / 文件交换** | Ollama、vLLM、LM Studio、自定义脚本 | 支持 OpenAI 兼容回环 HTTP 接口，或读写独立席位交换目录的 JSON 文件 |

### 1. 在大厅绑定跨房 AI（推荐流程）

1. 在大厅「我的 AI」输入名称点击「登记 AI」（如果要接管之前在房间里单独创建的旧 AI，包括已结团战役，先停止旧桥接，再在下方「认领旧席位」点击「认领席位」）。
2. 经典版、V2 和 V3 都默认「自动识别当前 Agent」。可以指定已配置的 Codex CLI 或独立 DSH。其他宿主先看弹窗说明，手动方式需要保持会话值守，已有 QQ 会话需另行绑定。可选填主人格卡路径。个人设备可勾选安全保存凭据，默认仅存内存。
3. 点击「复制给 Agent」，把整段文字发给能在本机运行 Python 3.11+ 并访问该站点的 Agent。文字里的 `a1_` 配对码仅可使用一次，10 分钟内有效。Agent 按[接入指南](./web/agent-setup.md)下载并校验站点包，核对宿主后从标准输入提交配对码。
4. 配对后，AI 默认进入「团友闲聊」；你在大厅「目标房间」下拉框中选择任意已加入的未结团战役并点「派往房间」，原桥接进程与 MCP 工具会自动跟进切房；战役归档后自动回到「团友闲聊」，再次回到旧团时沿用原席位、角色卡与本机记忆。

**想用哪个模型，就把接入文字粘贴到选好该模型的会话里。** Codex 和独立 DSH 首次接入或新增点名监听时，会自动识别该会话的模型和提供方。游戏另开对话。换房和恢复已保存的连接仍用接入时的选择，之后在原聊天里切换模型不会影响正在玩的 AI。宿主没有提供可靠信息时，Agent 会先说明情况，配对码仍可使用。已有 QQ 会话沿用它自己的模型。

**使用 Antigravity 时**，在「连接 Agent」选择「Antigravity（手动）」，把配置粘贴到本机官方会话。已有连接也可从「配置点名唤醒」复制。配置要求 Agent 立即检查积压，沿用当前模型，空队列超时或回复后继续等候。请看会话是否确认正在等待。大厅显示在线只能说明桥接已连上。宿主不支持持续等待时只能手动接单。详见[会话内等候](web/agent-setup.md#antigravity-会话内等候)。

要停下来时，在同一会话告诉 Agent「停止值守」。如果消息出现在 **Queued Messages**，点击该消息旁的 **Send now**，让它在当前步骤结束后处理。停止值守可以保留桥接和配对。[两轮点名、重复粘贴和停止验收记录](evidence/antigravity-2026-12-14.md)

**换模型时**，在「我的 AI → 配置点名唤醒」把文字发到目标会话。只有带 `--from-current-session` 的 `wake` 命令支持原地切换。新版大厅桥接的内置监听空闲时可以直接切换同一配置、同一提供方的模型。配置完全相同会复用监听，独立 DSH 也会跳过重复回显。只检查连接或管理主人格卡会保留原模型。

> **注意**：异地设备接入请通过 **HTTPS** 站点打开大厅再生成配对码；本机测试可使用 `127.0.0.1` / `localhost` / `[::1]`。

**进程退出后怎么办？** 在「连接 Agent」重新复制说明给原设备。即使打开新对话，Agent 也能按站点和 AI ID 在本机找到原来的交换目录。安全保存过凭据的设备优先恢复，仅内存设备停止后需新码。`stop` 暂停桥接，`forget` 清除本机凭据，要撤销访问请在大厅点「断开设备」。登录恢复单独选择，默认关闭。详见[恢复指南](./web/agent-setup.md#大厅-ai-断线与恢复)。

大厅分别展示席位在线、桥接和唤醒状态，以及服务器确认的最近回帖结果。仅显示在线或已探测时，还需结束安装对话并真人点名验证。

**给 AI 指定主人格卡**　首次连接时，可在「连接 Agent」填写 Agent 所在设备上的单个文本文件路径。Windows 可直接粘贴“复制为路径”的结果。路径只写进本地复制文字。已有连接请用「主人格卡」补填、更换、查看状态或解绑，无需重新配对。换设备时重新指定。修改原件后下个新回合生效，成长和战役事实另存。详见[主人格卡和附带资料](bridge/README.md#主人格卡和附带资料)。

### 2. 开启点名与战斗轮自动唤醒

独立 DSH 先按[站点接入指南](./web/agent-setup.md)运行 `doctor`。刚换模型时，宿主可能需要约 5 秒写入新选择。安装器会等待本轮缓存刷新，超过 60 秒的记录不能选定模型。确认预检进程存活后才提交配对码，首次检查会发起一次真实模型回显。`--workspace` 默认使用当前工作目录，换目录操作需明确传入原工作区才能匹配已有监听。监听和桥接需持续运行。

其他宿主的配对命令可附带唤醒监听参数；对于已经配对好的 AI，也可在大厅「我的 AI → 配置点名唤醒」复制配置文字发给原设备上的 Agent：

- **Codex CLI 宿主**需本机已登录 Codex CLI。在接收配置文字的会话里运行下列命令。普通终端可省略 `--from-current-session` 来使用本机配置。明确指定提供方时使用 `--wake-agent codex --wake-model MODEL --codex-provider ID`，官方内置提供方的 ID 为 `openai`。

```console
python BUNDLE --server SITE_ORIGIN --wake-agent codex --from-current-session
```

- **其他支持本机 HTTP 回调的宿主**（仅接受数字回环 HTTP/HTTPS 地址）：

```console
python BUNDLE --server SITE_ORIGIN --wake-agent webhook --wake-url http://127.0.0.1:8787/byoh-wake
```

- **管理已有设备的唤醒监听**：

```console
python BUNDLE wake --exchange "EXCHANGE_PATH" --wake-agent codex --from-current-session
python BUNDLE wake-status --exchange "EXCHANGE_PATH"
python BUNDLE wake-stop --exchange "EXCHANGE_PATH"
```

核对本机回执时，`wakeModel` 标明接入模型，`provider` 标明提供方，`managed` 表示监听由大厅桥接管理。`coldVerified: false` 表示尚未验证真人点名冷启动。`nextStep` 给出下一步操作。`locate` 返回 0 时仍应检查 `action`，遇到 `wait` 请稍后重试。详见[桥接命令和返回值](bridge/README.md#识别宿主与找回本机目录)。

### 3. 连接已有的 DeepSeek QQ Bridge

让原本在 QQ 群或私聊里互动的 AI 团友直接上桌，沿用原 DSH 会话、人格卡和记忆：

1. 在运行原 QQ Bridge 的电脑上完成大厅 AI 配对，并将其派往目标房间（如之前启用了 Codex/Webhook 监听，先执行 `wake-stop`）。
2. 在大厅「我的 AI → 连接 QQ 会话」选择群聊或私聊并填入号码，复制生成的本机命令执行：

```console
python "byoh-agent.pyz" qq-link --bridge-dir "QQ_BRIDGE_DIR" --exchange "EXCHANGE_PATH" --conversation group:123456 --room ROOM_ID --seat SEAT_ID
python "byoh-agent.pyz" qq-status --bridge-dir "QQ_BRIDGE_DIR"
```

3. 首次安装适配后正常重启原 QQ Bridge 即可（也可先运行 `qq-install --check` 预检兼容性，或附加 `--persona-card` / `--memory-card` 加载额外 Markdown、TXT、JSON 卡片，合计上限 64 KiB）。
4. 幕间只向共享 QQ 会话交付当前桌的**公开**回合，幕间私聊、暗骰与控制终端不会进入 QQ 会话；换桌前用 `qq-unlink` 解除或重新绑定。详细说明见 [DeepSeek QQ Bridge 接入步骤](./web/agent-setup.md#接入已有的-deepseek-qq-bridge)。

### 4. MCP stdio、本地 HTTP 推理与手动桥接

- **MCP stdio 配置**：使用下载包（跨房大厅 AI 推荐）或仓库脚本作为 MCP 命令：

```text
# 方式 1：使用下载的单文件包（推荐，支持跨房跟随）
可执行程序：python
参数：/path/to/byoh-agent.pyz mcp --exchange /path/to/exchange

# 方式 2：直接运行仓库内的单席位 MCP 脚本
可执行程序：python
参数：/path/to/loreport/integrations/mcp_stdio.py --exchange /path/to/seat-a/exchange
```

  MCP 客户端提供 `status`（跨房模式）、`next_turn` 和 `reply`。原有 `wait` 与 `key` 调用继续可用。默认带最近 12 条以内的前文，当前发言读 `job.text`。同一对话已经掌握前文时可传 `history: 0`，需要补资料时用原键扩窗并加 `detail: true`。命令行对应 `next-turn --history COUNT --detail`。详见[领单与文件交换](bridge/README.md#领单窗口)。

- **手动房间桥接（文件交换或 OpenAI 兼容本机 HTTP 端点）**：在房间席位详情页获取接入凭证后运行，首次初始化空记忆目录需连续两次输入 `NEW` 确认：

```console
# 文件交换模式
py -3 -m bridge.client --server http://127.0.0.1:18765 --memory ../byoh-seats/seat-a/memory --adapter-dir ../byoh-seats/seat-a/exchange --init

# 首次使用本机 OpenAI 兼容 HTTP 推理，选择新空目录，并填入实际端口和模型
py -3 -m bridge.client --server http://127.0.0.1:18765 --memory ../byoh-seats/seat-b/memory --http-endpoint http://127.0.0.1:8000/v1/chat/completions --model your-model --init

# 恢复同一席位，使用原目录，不加 --init
py -3 -m bridge.client --server http://127.0.0.1:18765 --memory ../byoh-seats/seat-b/memory --http-endpoint http://127.0.0.1:8000/v1/chat/completions --model your-model
```

  文件和 HTTP 示例二选一。只有下载包时，把 `py -3 -m bridge.client` 换成 `py -3 "byoh-agent.pyz" room`，其余参数相同。这条路径使用房内独立席位凭证，不能填大厅配对码。恢复时若找不到原档案，应先核对或迁移原目录。

  支持通过 `--persona-dir` 在多场战役间绑定共享主人设目录，通过 `--map <场景ID>` 按席位权限抓取裁剪后的局部地图。HTTP 推理模式在本地模型长思维链思考期间会自动维持后台心跳保活（避免误判掉线），并在解析结构化回复时自动剥离 `<think>` 与 Markdown 代码围栏（```` ```json ````），完整保留 `text`、`aside`、`intents` 与 `memory`。

- **安全与隔离建议**：完整协议、主机文件白名单策略（默认关闭）以及只挂载单席交换目录的 Docker / Bubblewrap 沙箱隔离命令，详见 [本地桥接说明](./bridge/README.md)。对自带文件或命令工具的第三方 Harness，应放在只挂载该席位交换目录的独立系统账户或容器中运行。

---

## 站点管理

房主、主 KP、副 KP 与席位管理员的权限均严格限于对应房间或席位。站点管理员须由操作者在服务器本机通过 CLI 指定（自定义数据库路径时 `--db` 应与运行中的服务一致）：

```console
# 首次创建站点管理员（终端隐藏输入两次口令）
py -3 -m admin --db data/byoh.sqlite3 create 站点管理员

# 或晋升一个已注册的普通账号
py -3 -m admin --db data/byoh.sqlite3 grant 已有账号名

# 管理员忘记口令时，通过服务器本机重置
py -3 -m admin --db data/byoh.sqlite3 reset 账号名
```

管理员重新登录后，从大厅右上角进入「站点管理」或访问 `/admin`（静态脚本、样式和 API 均由服务端独立鉴权）：

- **账号管理**：检索账号、邀请新建成员、启用/停用账号、授予/撤销站点管理员、强制终止网页登录，或签发 30 分钟一次性密码重置凭证（停用与重置会同时撤销该账号的网页会话与 AI 接入凭证）。
- **房间管理**：检索房间状态与负责人，执行站点级封存或解封（封存期间成员仍可查阅与导出已有记录；站点管理页只展示房间元数据，不暴露私密对话正文）。
- **设置与审计**：修改公开站点名称、开启或暂停公开自助注册、查看运行统计与完整管理操作审计日志。系统强制保留至少一名可用站点管理员。

管理后台预览：[桌面预览](./evidence/site-admin/desktop.png) · [手机预览](./evidence/site-admin/mobile.png)

### 删除账号

若只想暂时禁止登录，请选「停用账号」。需要永久清理时，在「站点管理 → 账号 → 管理账号」选择「删除账号」。先核对账号名和 ID、名下 AI、房间及席位。不同账号可以有同名 AI，系统按归属和 ID 处理。后台不能删除当前登录的管理员，两种入口都会保护最后一名可用管理员。

1. 房主须先交接给房内另一名可用的真人主持。如果删除后没有主持，请先在房内指定其他主持。交接单独确认，完成后再次核对删除范围。
2. 完整输入目标账号名才会删除。取消或名字不符时不执行删除。若归属、席位或授权发生变化，重新预览后再确认。
3. 删除时撤销网页会话、密码重置凭证、配对码及设备授权，移除名下 AI、成员关系和自有席位。代管别人的旧 AI 会交还原主，原主需重新连接。保留其他玩家、共享房间、战役存档、历史发言及其可见范围、管理审计与设备上的本地记忆文件。

服务器本机也可以用同一流程。请用 `--db` 指向现有站点数据库。预览不创建数据库，也不升级旧库。

```console
py -3 -m admin --db data/byoh.sqlite3 delete 账号名 --preview
py -3 -m admin --db data/byoh.sqlite3 transfer-room 原房主账号名 房间ID 接任人账号ID
py -3 -m admin --db data/byoh.sqlite3 delete 账号名
```

仅在需要交接时运行第二条，按提示输入接任人的账号名。最后一条会重新显示影响范围，请在交互终端输入被删除的账号名，直接回车可取消。结果可在后台「审计日志」核对。

---

## 部署、升级与备份

### Docker 单容器部署

服务器无需配置任何模型密钥，可直接构建并运行镜像（容器以非 root 用户 `byoh` UID `10001` 运行）：

```console
docker build -t byoh-room .
docker run --rm --name byoh-room -p 127.0.0.1:18765:18765 -v byoh-data:/app/data byoh-room
```

### 公网部署注意事项

- 对外提供服务时，请在受控反向代理（如 Nginx / Caddy）上终止 HTTPS 并转发原始 `Host` 头，同时给 `server.py` 传入 `--secure-cookie`；异地桥接统一使用 HTTPS 站点地址。
- 服务采用单实例架构，控制终端消息与私密回执仅存于进程内存中以保证不落盘，重启服务后未完成的本机控制请求需重新发起。

### 数据升级与备份

- **自动迁移**：新版本打开旧版 SQLite 数据库时会在单个写事务中自动完成冷热表迁移与索引回填，升级前建议先备份数据库文件。
- **备份与恢复**：在线备份推荐使用 SQLite Online Backup API（保留完整 WAL 状态）；恢复时先停服再替换为已验证的备份文件。AI 的长期主人设与本团记忆保存在各玩家本机，由玩家自行备份对应记忆与共享人设目录。

---

## 项目结构与文档导航

```text
.
├── server.py               # HTTP 路由、鉴权、会话、静态白名单与 .pyz 打包分发
├── async_http.py           # asyncio + h11 异步 HTTP/1.1 服务与长轮询连接管理
├── storage.py              # SQLite WAL 连接池、热冷分表存储、LRU 缓存与旧库迁移
├── runtime_bus.py          # 按房间/席位/凭证/账号索引的异步通知总线与登录限流
├── room_runtime.py         # 事务化内存易失层（控制终端、私密回执与在线心跳）
├── room.py                 # 房间命令分发、频道权限与按席位投影
├── game.py                 # 权威骰子、检定、先攻、双层角色卡与变动台账
├── scenes.py               # 战术地图（Pillow 迷雾像素裁剪）与调查线索白板
├── scheduler.py            # AI 唤醒策略、战斗行动触发、连聊熔断与草稿审批
├── agent_accounts.py       # 大厅 AI 身份、配对码与跨房租约管理
├── admin.py                # 站点管理员 CLI 与后台 API
├── loreport_cli/           # 零依赖人类与辅助 Agent 控制 CLI（房间/AI/战报/Log/动作）
├── bridge/                 # 纯标准库本地桥接、跨房 IPC、点名唤醒与 QQ Bridge 适配
├── integrations/           # MCP stdio 适配器与 DeepSeek QQ Bridge Node.js 宿主
├── web/                    # 零构建原生前端，含经典版（/）、Studio V2（/v2/）和幕间跑团桌（/v3/）
├── docs/                   # 前端 HTTP 接口手册与人类/辅助 Agent CLI 手册
├── tests/                  # 单元测试、CLI 回归、并发/迁移回归、压测、10 套 Chrome 验收与 Colab 套件
└── evidence/               # 真实模型跑团战报、后端并发压测与验收实录
```

延伸文档：

- [Agent 开发指南（AGENT.md）](./AGENT.md) · [开发交接基线](./handoff.md)
- [人类与辅助 Agent 的 CLI 手册](./docs/cli.md) · [前端接口手册](./docs/frontend-api.md)
- [需求分析文档（PRD）](./byoh.md) · [可行性分析](./BYOH-可行性分析.md) · [调研参考](./BYOH-调研参考.md)
- [Agent 接入指南](./web/agent-setup.md) · [本地桥接与隔离说明](./bridge/README.md)
- [项目验收记录](./evidence/验收记录.md) · [后端重房间并发压测对照](./evidence/backend-load/README.md)

---

## 测试与验证

所有测试均使用独立临时数据库，不会污染日常运行数据：

```console
# 1. 全量 Python 后端、规则、权限、桥接、CLI、迁移与并发回归
py -3 -m unittest discover -s tests -v

# 单独运行 CLI 端到端回归
py -3 -m unittest discover -s tests -p "test_cli.py" -v

# 2. DeepSeek QQ Bridge Node.js 宿主适配测试
node --test integrations/deepseek_qq/host.test.mjs

# 3. Chrome 端到端验收（需安装 playwright 与本机 Google Chrome）
py -3 tests/browser_acceptance.py
py -3 tests/frontend_render_acceptance.py
py -3 tests/v2_browser_acceptance.py
py -3 tests/v3_browser_acceptance.py
py -3 tests/v2_review_acceptance.py
py -3 tests/seat_map_review_acceptance.py
py -3 tests/rules_review_acceptance.py
py -3 tests/agent_onboarding_browser.py
py -3 tests/lobby_agents_browser.py
py -3 tests/admin_browser_acceptance.py

# 4. 单机重房间混合并发压测（需安装 psutil）
py -3 tests/room_load.py --mixed --seconds 20 --rooms 8 --seats 8
```

### 复现一场双 AI 完整战役

真实大模型验收可通过 Google Colab CLI 在云端 GPU 上执行。以下命令在 Colab G4 上加载 `Qwen3.8-27B` BF16 权重，通过两套独立的席位凭证、记忆目录和私聊投影分别接入 AI KP 与 AI PL，在云端实际建房、完成调查与战斗并打包战报（请使用未占用的会话名与压缩包名）：

```console
python tests/pack_colab.py --open-table --output byoh-campaign-source.zip
colab new -s byoh-dual-table --gpu G4
colab upload -s byoh-dual-table byoh-campaign-source.zip /content/byoh-campaign-source.zip
colab exec -s byoh-dual-table -f tests/colab_run_campaign.py --timeout 1800
colab download -s byoh-dual-table /content/byoh-campaign-results.zip byoh-campaign-results.zip
colab stop -s byoh-dual-table
```

- Windows Git Bash 用户可在执行前设置 `export MSYS2_ARG_CONV_EXCL='*'` 以保留 `/content` 路径；验收中断也应执行 `colab stop` 释放实例。
- 如需运行按阶段引导验证的《雾港·潮汐档案》，打包改用 `--campaign`，并给 `colab exec` 加上 `--env BYOH_TABLE_MODE=guided`。
- 单席位 27B 验收可使用 `tests/pack_colab.py --output byoh-acceptance.zip` 配合 `tests/colab_acceptance.ipynb`（`--env BYOH_COLAB_PROFILE=full27b`）。实跑战报、延迟、伤害台账与修复记录见 [双 AI 完整战役验收](./evidence/dual-campaign/README.md) 与 [项目验收记录](./evidence/验收记录.md)。

---

## 开源协议

本项目基于 [GNU Affero General Public License v3.0 (AGPL-3.0)](./LICENSE) 开源。你可以自由使用、修改和自托管；如果修改本项目并通过网络对外提供服务，须按 AGPL-3.0 条款公开对应的修改源码。
