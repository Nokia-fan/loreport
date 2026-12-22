# AGENT.md — 幕间（BYOH / Loreport）开发指南

本项目是多人联机人机混编跑团工作台（Bring Your Own Harness）。服务端使用 Python `asyncio` + `h11` + `SQLite`（生产依赖仅 `Pillow` 和 `h11`），前端为零构建原生 Web，AI 席位通过运行在玩家本机的纯标准库桥接（单文件 `.pyz`）接入。

## 架构与模块地图

| 路径 | 职责 |
| :--- | :--- |
| `server.py` | HTTP 路由、Cookie 会话、`Origin/Host` 校验、静态白名单（`PUBLIC_FILES` / `ADMIN_FILES`）、静态目录分发（`_resolve_ui_asset` / `UI_MIME_TYPES`）与 `/agent/byoh-agent.pyz` 打包分发 |
| `async_http.py` | `asyncio` + `h11` 异步 HTTP/1.1 服务、长连接保活与业务线程池（默认 `WORKERS = 8`，请求体上限 `9 MiB`） |
| `storage.py` | SQLite WAL 单写连接 + 只读连接池（`READ_POOL_SIZE = 16`）、热冷分表（`game`/`scenes`/`modules`）、LRU 投影缓存与旧库单事务迁移 |
| `runtime_bus.py` | 按房间/席位/凭证/账号索引的异步通知总线与登录限流，负责长轮询唤醒 |
| `room_runtime.py` | 进程内易失状态层（控制终端记录、私密控制回执、在线心跳 `PRESENCE_TTL = 45s`），按 TTL 过期且不落盘 |
| `loreport_cli/` | 人类 Cookie 会话的标准库客户端。入口 `python -m loreport_cli`，房内写入与确认统一走 `Context.action`，读取本席投影生成记录和战报。 |
| `room.py` | 房间命令分发、规则类型规范化（`ruleset`: `coc`/`dnd`/`custom`）、频道与副 KP 分权校验、按席位实时事件投影与双视图战报导出 |
| `game.py` | 权威骰点/检定（通用 / CoC / D&D）、先攻队列、战斗轮调度、双层角色卡、审核申请与变动台账 |
| `scenes.py` | 战术网格地图（Pillow 迷雾像素裁剪与 AI 局部裁图）与无限画布线索白板 |
| `tactical.py`、`web/v3/js/tactical*.js` | 可选的战棋地图 v1。服务端校验布局、占地和路径，`scenes.py` 管权限与分席投影，战斗面板使用原生先攻、检定和角色卡。协议及样例见 [接口文档](docs/tactical-maps.md)。 |
| `encounters.py`、`encounter_reviews.py`、`encounter_runtime.py`、`battle_rules.py`、`battle_effects.py` | 本团战斗模板、真人复核、分步掷骰和状态。仅服务器生成骰点。真人 PL 决定自己的掷骰方式。按先攻单位绑定清理退场状态，按原卡映射记生命值。清理旧模板和读取模板内容分别授权。`web/v3/js/encounter-rolls.js` 按本席回执匹配结果，`dice-display.js`、`dice-geometry.js` 与 `dice-tray.js` 只负责骰面和动画。AI 和辅助 Agent 不代审或代点。见[规则与边界](docs/encounters.md)。 |
| `bridge/encounter_guide.py`、`loreport_cli/encounter.py` | 主持与辅助 AI 只接收授权投影。私人建模请求只允许查询及一次草案提交，不得附加公开回复或自动确认。 |
| `scheduler.py` | AI 唤醒策略（点名/自由/手动）、多 Agent 场外闲聊防打断隔离、战斗行动决策触发、连聊熔断、草稿审批与桥接任务生命周期 |
| `agent_accounts.py` | 大厅 AI 身份、一次性配对码、跨房派发、活动席位租约、设备上报和服务端回帖结果投影 |
| `campaign_library.py`、`library_ingest.py`、`web/library.js` | 战役资料库。以房间 ID 和文件 ID 联合查找。ZIP 在内存中校验，虚拟路径不得用于主机文件读写。AI 查阅还要核验租约、任务和资料版本。 |
| `helpers.py`、`loreport_cli/helper.py`、`web/helpers.js` | 辅助 Agent 的单房间授权、无 Cookie 下载客户端和授权管理面板。读取不得超出本人和所选席位的共同可见范围。代操作按白名单走真人席位，禁止代演和凭证混用。 |
| `tactical_assets.py`、`web/v3/js/tactical-assets.js` | 本战役战棋背景、棋子和地形。上传复用 `media.validate_image`，冷场景存元数据，`map_assets` 以房间和素材编号存储字节。详见 [战棋素材](docs/tactical-maps.md#战棋素材)。 |
| `media.py`、`web/media-shared.js`、`web/media-ui.js` | 服务器校验图片并按消息、身份或战役授权。浏览器使用附件队列、头像、身份切换与桌面背景。 |
| `bridge/media.py` | 标准库实现的聊天图片下载、校验、按回合选择、缓存清理和回查。服务端镜像和下载包均需包含本文件。 |
| `character_library.py` | 真人账号的个人卡库、文本解析、版本及带入预检。前端使用 `web/character-vault.js` 和 `web/character-vault-ui.js`，战役副本和审核由 `game.py` 处理。 |
| `admin.py` | 站点管理员本机 CLI（`create`/`grant`/`reset`/`delete`/`transfer-room`）与 `/api/admin/*` 后台接口 |
| `bridge/` | 纯标准库本机桥接。`client.py` 管理 HTTP/1.1 Keep-Alive 双连接池、可中断长轮询、文件交换、推理心跳和回执，`portable.py` 管理跨房授权、IPC 与单进程合并唤醒宿主（`LocalExchange` / `WakeHost`），`agent_setup.py` 负责本机检测、目录定位、预检与配对，`wake.py` / `wake_transports.py` 处理事件驱动点名与 Webhook/Codex，`dsh.py` 负责独立 DSH ACP，`deepseek_qq.py` / `qq_install.py` 仅用于主动选择的 QQ 共享会话。 |
| `bridge/device.py`、`vault.py`、`login.py` | 大厅设备管理与上报、受限凭据存储、用户显式启用的登录恢复。管理 IPC 独立于模型接单工具。 |
| `integrations/` | `mcp_stdio.py`（MCP stdio 适配）与 `deepseek_qq/`（DeepSeek QQ Bridge Node.js 宿主与测试） |
| `bridge/story.py`、`bridge/story_digest.py` | 从本战役已授权的公开场内事件提取剧情和 NPC 摘录，处理私下查询。公开剧情修订、隐藏或恢复后，旧主持任务与会话失效。 |
| `bridge/turn_context.py` | 生成 MCP、CLI 和单房文件的有界领单视图，校验私聊与记忆引用。内部唤醒读取同键完整任务，各宿主独立裁剪。 |
| `bridge/player_cards.py` | AI 玩家场内任务按本战役、本席、当前卡版本私下查阅本人有效档案。文件领取与回复复用任务校验，续步保留已确认的动作，公共共享会话不发送私有卡片。 |
| `bridge/persona.py`、`bridge/persona_files.py` | 本机主人格卡绑定、只读资料服务和按任务计量。前者负责 CLI、DSH 单工具 stdio MCP、Codex 与本地 HTTP 跟进轮，后者负责逐级安全打开、纯文本验证和读取预算。 |
| `web/` | 共享组件、接入指南和后台。`agents.js` 管理 AI 接入，`seat-permissions.js` 提供副 KP 权限名称。 |
| `web/admin.html`、`web/admin.js`、`web/admin.css` | 仅管理员可访问的管理页面，复用跑团桌主题、图标和 HTTP 客户端。`web/v3/admin-entry.js` 只负责校验会话、加载受保护资源和失败重试。 |
| `web/v3/` | 幕间跑团桌（`/`）。`folio.js` 管路由和账号，`welcome.js`、`club.js` 管规则选择和自建战役，`companions.js`、`party.js` 管个人 AI 派入和席位，`table.js` 组装长轮询、时间线及规则面板，组件和样式位于 `js/`、`css/`，`theme.css` 提供大厅及管理页的配色和字标。`case.js`、`die.js` 仅供访客单人试玩。 |
| `docs/frontend-api.md` | 前端 HTTP 接口、规则与路由合约、长轮询同步算法与权限投影的单一事实来源 |
| `tests/` | Python 单元测试、旧库升级与并发回归、混合压测脚本、Chrome Playwright 验收与 Colab 套件 |
| `evidence/` | 真实模型跑团战报、后端并发压测原始数据、P2 性能对比与验收记录 |

核心读写路径：浏览器通过 `GET /api/rooms/{rid}` 与长轮询 `GET /api/rooms/{rid}?after={revision}&wait=15` 同步视图，通过 `POST /api/rooms/{rid}/action`（`{id, op, data}`）提交房内写操作；大厅 AI 走 `/api/agents*`，桥接走 `/api/bridge/*`，站点后台走 `/api/admin/*`。

## 核心不变量（修改代码时不可破坏）

1. **席位可见性与服务端硬隔离**
   - 读取聊天附件时重新核对原消息和当前席位的可见范围。NPC 头像依赖当前可见的身份或历史发言。桥接只处理聊天附件，个人和全团桌面背景与头像不得混入模型输入。
   - 暗骰、隐藏先攻单位、未公开 NPC 卡、私聊旁听策略、秘密模组、战争迷雾 PNG 像素遮罩与白板私密线索，一律在服务端按当前席位与权限实时投影；前端展示与 AI 上下文只消费投影结果。
   - 战棋素材在上传、应用、读取、删除时按战役和当前席位核验。隐藏素材只向有权者投影，迷雾自定义底图由服务端遮罩。AI 主持只按名称和类型选择编号，不读取上传图片字节。AI 主持与副主持对原行动者和临时响应者的保护不随切图失效。
   - 战棋的玩家行动资格由 `scenes.py` 按当前先攻、控制席位和可见性确定。移动、掷骰和审批共用该判定。联动退场需同时核验地图和战斗权限，逐对确认所有战棋绑定，禁止靠名字、单独的 HP 值或同席推断死亡。
   - 绝不信任消息正文中自称的身份；发言人与管理员校验基于服务端真实账号/席位 ID。
   - 严禁混用三类 ID：`user.id`（账户）、`seat.id`（房内席位）、事件整数 `id`（以及房间游标 `revision`）。
   - 控制终端消息与本地控制回执仅存 `RoomRuntime` 内存，严禁写入 SQLite、持久日志或战报导出。
   - 房主与 KP 权限严格限于对应房间；站点管理员只能由本机 `admin.py` CLI 指定，`/admin` 页面、静态资源与 API 均须服务端独立鉴权。
   - 删除账号前按 ID 预览并复核归属和授权，确认不持有写锁。删除和审计同事务提交，保护最后一名可用管理员及房间交接。保留原有发言和历史私聊受众，按管理代次隔离旧式 AI 的控制请求，不打断其他账号仍获授权的回合。

2. **单写者 SQLite 与异步长轮询**
   - SQLite 使用 WAL 模式、单写连接与只读连接池；同步业务逻辑运行在有限工作线程池内。
   - 已鉴权长轮询必须先离开 SQLite 事务并释放工作线程，挂起在 `asyncio` 事件循环等待 `runtime_bus.py` 通知；写事务通过 `after_commit` 发布状态后再唤醒订阅者。
   - 角色卡、场景和模组按冷数据分表存储，热路径（聊天、轮询、调度）不得回退为每次全量反序列化冷数据。
   - 新增房间字段或表结构变更必须兼容旧版 SQLite 自动单事务迁移，不破坏 `tests/test_storage_upgrade.py` 与 `tests/test_previous_release.py`。

3. **前端增量渲染、规则裁剪与状态保活**
   - 房间消息流、席位、模组、草稿、音频与游戏面板必须按稳定 ID 增量更新 DOM，禁止在轮询时整块覆写 `innerHTML`。
   - 所有不可信用户/AI 文本必须使用 `textContent` 等安全节点 API 渲染（`web/v3/` 零 `innerHTML`/`outerHTML`/`insertAdjacentHTML`），防止 XSS。
   - 聊天时间线须具备有界内部滚动容器、底部附近智能吸底（回看历史绝不抢滚动）与浮动跳到最新/未读计数入口；输入表单按频道（`ic` ↔ `ooc`）保活草稿与中文 IME 焦点，发送或切换后重置点名选择器。`applyRoomView` 在响应为 `unchanged` 时保留当前视图，增量按整数 ID 覆盖，`eventsDelta: false` 时整表替换时间线。
   - 房间按 `ruleset`（`coc` / `dnd` / `custom`，旧库由 `json_extract` + `resolve_ruleset` 无缝推断）严格裁剪右侧功能区：`coc` 隐藏 D&D 控件，`dnd` 隐藏 CoC 控件，`custom` 提供完整工具集。
   - 隐藏场景延迟渲染，地图 PNG 使用确定性版本键并复用已加载 `<img>`，避免 `?v=Date.now()` 导致无变化重复拉图与闪烁。
   - 房内所有 `POST /api/rooms/{rid}/action` 写入须携带幂等操作 `id`，网络不确定重试时复用原 `id`。

4. **多 Agent 场外闲聊防打断不变量**
   - 战役中 AI 主 KP/DM 默认使用 `host`。真人场内消息和战斗中真人公开的非先攻骰共用合并队列。非战斗时，公频上限为正时先调度 AI 玩家，等本组玩家任务完成后再派发一次独立的自动主持回应。每条真人场内消息按符合唤醒条件的 AI 玩家席位分别分配一次机会，主持不占玩家额度。一个战役内按事件顺序串行处理各组，避免跨主持抢答。战斗裁定不能替玩家结束或推进回合，玩家明确结束后的交接与行动裁定分开。交接依据实际结束事件截断后续输入，只允许成功推进一次，旧交接不跨回合生效。补充点名另一位主持时，先等原交接完成或草稿审核结束。如旧草稿要求推进，须打回后再处理补充。房主明确委托 AI 主持的满额模板清理请求单独排队，固定模板版本，执行前重新核对。按房间和席位排队，合并截止时间接入长轮询，不在事务中睡眠。已交付的任务内容和 ID 不随新消息改变，后续消息等回复或草稿审核结束后再交付。切房、冻结、撤权和修订时清理失效工作。
   - 非 `ic` 频道（`ooc` / `dm/`）绝不得通过 `replace_background` 取消或替换在途的 `ic` 任务；对正在思考 `ic` 的 AI 的显式人类 `@` 点名排队于 `state["mentions"]`，待 `ic` 完成后由 `_clean()` 顺延执行。
   - 未封存战役房中，未点名的 `ooc` 消息不得自动唤醒空闲 `wake="free"` 席位，且存在在途 `ic` 任务或草稿时不得重置 `chains["public"]`（`lounge` 与已封存房间保留原有自由 OOC 节奏）。
   - `thread.create` 不得抬高 `accessRevision`，防止打开新私聊时迫使桥接端重置交换目录并打断其他 AI 的在途生成。
   - 已在线的大厅 AI 主动换房后，只在进程内暂存首条人类显式点名的引用，期限 45 秒。连续换房只继承剩余时间，租约生效后重新核对事件、代次和频道权限。普通离线席位不补发历史消息，团友闲聊保持自由发言。

5. **前端入口与兼容**
   - 所有用户从 `/` 打开 `web/v3/index.html`，支持 `#room/{rid}`、`#agents`、`#cards` 和访客 `#try`。无版本切换或偏好。后台 `/admin` 与管理脚本、样式均需单独鉴权。
   - `server.py` 将旧页面地址重定向到根路径，移除 `ui` 参数，保留其他参数和房间定位。内部静态资源沿用 `/v3/` 前缀。`_resolve_ui_asset` 限定目录、扩展名和 MIME，禁止路径穿越和隐藏文件。脚本、样式和字体均同源。
   - 入口改动须验证旧书签、静态资源白名单、普通账号无法访问后台，以及桌面和手机布局。接口见 `docs/frontend-api.md`。

6. **BYOH 桥接与本机隔离边界**
   - 服务端不绑定模型、不保存模型密钥、不托管 AI 长期主人设与战役笔记；`agent_download()` 打包的 `.pyz` 仅依赖 Python 3.11+ 标准库（新增/调整 `bridge/` 文件时同步检查打包清单）。
   - 阻塞式本地推理（`HTTPAdapter.respond()`）与本机控制执行期间，必须由后台只读心跳线程（`heartbeat_keepalive()`，`HEARTBEAT_INTERVAL = 15s`）调用 `Server.heartbeat()` 维持在线态，防止长思考模型误触 `PRESENCE_TTL`（45s）假掉线；遇 HTTP 401 主动退出且断连仍正常离线。
   - `HTTPAdapter.respond()` 经 `parse_model_response()` 剥离 `<think>...</think>` 与 Markdown 代码围栏后解析结构化 JSON（保留 `text`/`aside`/`intents`/`memory`/`continue`），普通文本与非法 JSON 安全回退为纯文本。
   - 席位连接校验租约与代次（`generation`），房间切换或降权后立即拒收过期任务；本地记忆目录校验 `room/seat/persona/owner`，未命中时强制挂起待交接防失忆。
   - 远程桥接必须使用 HTTPS，本机 HTTP 端点与 Webhook 仅允许数字回环地址、不跟随重定向；宿主文件白名单操作默认关闭且高危写入/删除须本机交互确认。

   - 主人格卡只在本机绑定，路径只通过本地复制文字和本机参数传递。所有宿主共用 `turn_context.background()` 的记忆投影，禁止把未筛选的席位快照或内部来源证明发给模型。不要根据卡内引用主动预读文件。恢复会话时核对席位、受众、访问版本和卡片绑定。
   - 独立 DSH 仅允许核验过的 rc.1 / rc.5 ACP 组合，所有内置工具禁用。只有安全主卡目录才挂载 `mcp__byoh__read_document`，工具开始和结束必须按调用 ID 关联。Codex 保持 `code_mode_host` 和原生工具关闭。预检须先于核销，模型由宿主或用户选择，回帖以服务端事件回执为准。跨平台路径通过用户环境或启动参数解析。

   - 大厅设备默认仅内存。用户选择安全保存后只将设备令牌交给系统保护，禁止明文回退。切房按新目标取租约，只有设备目标接口的 401 触发撤权清理。登录项必须单独启用。
   - 便携大厅桥接通过 HTTP/1.1 Keep-Alive 双通道（`_api_pool` / `_poll_pool`）与 `GET /api/bridge/state?since=&wait=20` 挂起长轮询，换房、撤权、停机或本地有待处理工作时立即打断唤醒；仅对复用连接上的陈旧连接重试一次，非幂等配对/续租路径禁止自动重试。受管自动唤醒默认合并进同一便携桥接进程并通过设备控制 IPC 启停，旧单房桥接与外部 `deepseek-qq` 保持独立进程回退。给已有桥接追加依赖本次预检环境的 DSH / Codex 监听时，在本次环境单独启动，模型凭据值不经 IPC 或本机恢复记录传递。
   - 「我的 AI」和旧席位接入文字复用 `web/agents.js`。客户端只上报目标校验字段和白名单枚举，`lastReply` 由服务端在回帖或审核事务中生成，按设备、席位与访问版本隔离。Antigravity 只在当前打开的本机官方会话值守，宿主无法持续等待时手动接单。桥接在线不能证明会话正在等候或支持冷启动。
   - Codex 与独立 DSH 接入时只按调用会话识别模型和提供方，显式选择优先。游戏另开对话，禁止按最近使用猜测或把安装会话带入游戏。Codex 主持只能按本监听记录的游戏线程编号续接，需核对本战役、本席、访问与剧情版本、资料绑定和上一回执。换桌和恢复沿用已绑定模型，模型信息只在本机核对。

## 辅助 Agent 与人类 CLI 速查

收到辅助 Agent 授权时，只按接入文字运行 `loreport-helper.pyz`，不登录人类会话。专项回归用 `py -3.11 -B -m unittest discover -s tests -p "test_helper*.py"` 和 `py -3.11 -B tests/helpers_browser.py`。

使用完整人类会话时，首先运行 `python -m loreport_cli auth status --json` 和 `ops --json`。房间选择可用 `--room ID`，写操作发生传输错误时用同一 `--action-id` 和原始参数重试。私密控制等待对应的请求回执。人类完整历史来自房间快照，桥接的 bearer、事件页游标和交换目录仅供席位桥接使用。[CLI 手册](docs/cli.md)

## 开发、测试与验收命令

在仓库根目录执行（Windows 优先使用 `py -3.11`）。所有测试脚本均创建独立临时数据库，不会改动默认运行库 `data/byoh.sqlite3`。

| 用途 | 命令 |
| :--- | :--- |
| 安装服务端依赖 | `py -3.11 -m pip install -r requirements.txt` |
| 战棋素材与隔离 | `py -3.11 -B -m unittest discover -s tests -k test_tactical_assets. -k test_tactical_art_context.` 和 `py -3.11 -B tests/tactical_art_browser.py`。覆盖私有上传、跨房拒绝、迷雾、角色撤权、选用图片和本机背景。 |
| AI 建图与战棋联机 | `py -3.11 -B -m unittest discover -s tests -p test_tactical.py` 和 `py -3.11 -B tests/tactical_browser.py`。后者用 Playwright 连接临时战役，可传 `--out` 保存截图。 |
| 启动独立开发实例 | `py -3.11 server.py --port 18766 --db data/handoff-dev.sqlite3`（默认端口 `18765`） |
| 人类 CLI 真实 HTTP 集成验收 | `py -3.11 -B -m unittest discover -s tests -p test_cli.py -v` |
| 全量 Python 回归 | `py -3.11 -m unittest discover -s tests -v` |
| 个人卡库、战役带入和编辑器 | `py -3.11 -B -m unittest discover -s tests -p test_character_library.py -v`、`py -3.11 -B tests/personal_cards_browser.py`、`py -3.11 -B tests/vault_editor_browser.py` |
| 删除账号与房主交接 | `py -3.11 -B -m unittest discover -s tests -p test_account_deletion.py -v` 和 `py -3.11 -B tests/admin_browser_acceptance.py`，仅用临时站点 |
| 桥接与跨房专项 | `py -3.11 -m unittest discover -s tests -p "test_bridge*.py" -v`；`py -3.11 -m unittest discover -s tests -p "test_portable_bridge.py" -v` |
| 派入后首条点名 | `py -3.11 -B -m unittest discover -s tests -p "test_move_mentions.py" -v` |
| 桥接长轮询、连接复用与进程合并（P2） | `py -3.11 -B -m unittest discover -s tests -p "test_p2_*.py" -v`（覆盖 `test_p2_network.py` 与 `test_p2_consolidation.py`） |
| 点名唤醒与战斗决策 | `py -3.11 -m unittest discover -s tests -p "test_wake*.py" -v`；`py -3.11 -m unittest discover -s tests -p "test_decision_wake.py" -v` |
| 独立 DSH 回执与隔离 | `py -3.11 -B -m unittest discover -s tests -p "test_dsh.py" -v`，离线测试不调用真实模型。 |
| 粘贴会话的模型选择与隔离 | `py -3.11 -B -m unittest discover -s tests -p "test_session_model.py" -v` |
| 可选 Codex CLI 实机验收 | `py -3.11 -B -W default tests/codex_session_probe.py --entry CODEX_EXE`。Windows 临时配置和回环模拟服务，验证两条原生线程、换桌、忙碌保护、模型切换与 DPAPI 恢复。 |
| MCP 与 Codex 上下文 | `python -B -m unittest discover -s tests -p "test_turn_context.py"`，`python -B tests/benchmark_turn_context.py` 在本机与 Git 基线对比，不调用模型。 |
| AI 玩家查卡与检定 | `py -3.11 -B -m unittest discover -s tests -p "test_player_card*.py" -v` 验证文本导入、长卡分页、回执重投影、旧卡失效和私有范围。 |
| 主人格、资料护栏与八入口 | `python -B -m unittest discover -s tests -p "test_persona*.py"`、`test_dsh_persona.py`、`test_harness_memory.py`。本地复制与不上传检查用 `python -B tests/persona_browser.py`。 |
| 可选 DSH 实机只读验收 | `python -B -W default tests/dsh_readonly_probe.py --entry DSH_ENTRY --scratch-root SCRATCH_DIR`。指定已核验安装的官方 JS 入口和可写的普通目录，需要 Node 和 OpenSSL。探针使用临时 HOME 与本地 HTTPS 模拟模型，不使用玩家凭据。 |
| 设备恢复、凭据及上报 | 分别以 `test_device.py`、`test_vault.py`、`test_agent_report.py` 作为 `py -3.11 -B -m unittest discover -s tests -p 文件名 -v` 的匹配项。浏览器验证运行 `py -3.11 -B tests/hosts_browser.py`。 |
| QQ Bridge Node 适配测试 | `node --test integrations/deepseek_qq/host.test.mjs` |
| 聊天图片、头像、团桌与 Agent 看图 | `py -3.11 -B -m unittest discover -s tests -p "test*media*.py"`、`py -3.11 -B tests/media_features_browser.py`、`py -3.11 -B tests/media_composer_browser.py` |
| 自动主持 | `py -3.11 -B -m unittest discover -s tests -p test_auto_host.py -v`、`py -3.11 -B tests/auto_host_browser.py`。临时站点、下载版桥接、本地模拟推理、Chrome。 |
| 真人点名及真人主持审卡 | `py -3.11 -B tests/table_notifications_browser.py`，Chrome、跨标签页未读、私密长卡、打回意见与批量审批。 |
| Chrome 房间与增量渲染验收 | `py -3.11 tests/browser_acceptance.py`；`py -3.11 tests/frontend_render_acceptance.py` |
| 审查场景回归（真实 Chrome） | `py -3.11 tests/panel_review_acceptance.py`、`py -3.11 tests/seat_map_review_acceptance.py`、`py -3.11 tests/rules_review_acceptance.py` |
| Chrome 幕间跑团桌桌面与手机布局验收 | `py -3.11 tests/v3_browser_acceptance.py` |
| Chrome 接入、大厅 AI 与后台验收 | `py -3.11 tests/agent_onboarding_browser.py`；`py -3.11 tests/lobby_agents_browser.py`；`py -3.11 tests/admin_browser_acceptance.py` |
| 旧版升级兼容性复测 | 设置 `BYOH_PREVIOUS_SOURCE` 为可信旧版源码目录后运行 `py -3.11 -m unittest discover -s tests -p "test_previous_release.py" -v` |
| 战役资料库 | `py -3.11 -B -m unittest discover -s tests -k library_ -k test_campaign_library.`、`py -3.11 -B tests/library_browser.py`，含导入安全、战役隔离、模型续轮和下载版 MCP 与 CLI。 |
| 战斗模板与手动掷骰 | `py -3.11 -B -m unittest discover -s tests -p "test_encounter*.py"`、`test_battle*.py`、`test_roll_modes.py`、`test_compound_dice.py`。Chrome 验收运行 `tests/encounter_browser.py`、`tests/encounter_roll_browser.py`、`tests/dice_animation_browser.py`、`tests/encounter_review_browser.py`、`tests/card_actions_browser.py`。 |
| 可选合成战斗实测 | `tests/encounter_probe.py`、`tests/encounter_spell_probe.py`、`tests/encounter_player_probe.py` 默认只做本地检查。用户明确授权后才可指定 `--model` 调用真实模型。 |
| 主持战役记忆 | `py -3.11 -B -m unittest discover -s tests -p "test_story*.py"`。仅在用户明确授权后运行真实模型验收 `py -3.11 -B tests/kp_story_probe.py --model MODEL`，验证旧记录检索、原线程续接、撤回修订和跨战役隔离。 |
| 可选真实 Codex 自动主持 | `py -3.11 -B tests/kp_host_probe.py --model MODEL`。仅在用户明确授权调用真实模型时运行，需 psutil。三名临时玩家发言、同一请求重试、首轮推理中追加消息，核对两批输入和回帖。 |
| 可选真实 Codex 战棋 | 仅在用户明确授权调用真实模型后运行 `py -3.11 -B tests/kp_tactical_probe.py --model MODEL --continuous`。临时站点使用两份随机合成资料，验证读库、建图、隐藏单位、先攻绑定和退场。加 `--free` 验证自由叙事阶段。可用 `--codex-bin` 指定本机 CLI，`--screenshots` 指定临时截图目录。 |
| 可选真实 Codex 主持审卡 | `py -3.11 -B tests/kp_review_probe.py --model MODEL`。需明确授权调用真实模型。临时站点使用两份合成长卡，检查按文末标记选卡、审批回执、数值写入和保密。 |
| 可选真实 Codex 主持查阅 | `py -3.11 -B tests/kp_library_probe.py --model MODEL --followup --chain`。需明确授权调用真实模型。临时站点使用合成剧情和随机编号，检查追问时查阅、跨文件引用、保密和最终发表。 |
| 重房间混合压测（需 `psutil`） | `py -3.11 tests/room_load.py --mixed --seconds 20 --rooms 8 --seats 8` |

注：Windows 环境下涉及符号链接权限与 Linux 命名空间沙盒（`test_bridge_sandbox.py`）的少量用例会按环境自动跳过，完整验证可在 WSL/Linux 下补跑。

## 交接与文档维护规范

1. **接手检查**：每次开始工作前先读 [handoff.md](handoff.md) 的「当前交接点」并运行 `git status --short --branch`，确认当前工作树与未提交改动，避免误覆写或误清理本机数据。
2. **结束交接**：完成一轮开发或验收后，必须更新 [handoff.md](handoff.md) 的「当前交接点」，记录日期、改动范围与关键文件路径、实际运行过的测试/验收命令及精确通过/跳过数；若有未完成项，写明复现条件与下一步动作。
3. **单一事实来源同步**：
   - 修改 HTTP 路由、请求/响应字段、权限或静态入口 → 同步更新 [docs/frontend-api.md](docs/frontend-api.md)。
   - 修改桥接协议、CLI 参数、唤醒或沙箱约定 → 同步更新 [bridge/README.md](bridge/README.md) 与 [web/agent-setup.md](web/agent-setup.md)。
   - 修改面向用户的核心功能、部署或使用方式 → 按需同步 [README.md](README.md)。
   - 修改模块边界、核心不变量或常用验证命令 → 同步更新本文件 `AGENT.md`。
4. **保持高信号**：`AGENT.md` 只保留架构导航、不变量、常用命令与协作规则；详细接口表、压测明细与跑团战报留在 `docs/`、`evidence/` 与 [byoh.md](byoh.md) 中维护。
