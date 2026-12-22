# 幕间 BYOH 项目交接

**接手位置**　当前位于仓库根目录。这是一个多人联机跑团工作台，人类和 AI 都能担任 KP 或 PL。Python 服务管理房间、骰点与持久化数据，浏览器呈现当前席位获准看到的内容，AI 通过独立的本地 Harness 接入。

## 当前交接点 · 2026-12-22（PR #28 退场、生命值与模板清理）

- 基于 `ad293be` 更新 [PR #28](https://github.com/hedanbaomi/loreport/pull/28)。本轮范围是修复三项审查问题并允许房主管理旧模板。未合并、未部署、未动正式战役及桥接。测试使用合成数据和回环服务，未调用真实模型。
- `room.py`、`encounter_runtime.py` 按先攻单位清理永久退场的状态及持续区域，先拿走地图棋子再删先攻也能正确解除。单独移除棋子保留效果。`game.py`、`encounters.py` 保留原卡生命值和上限的实际映射，同值别名去重，冲突拒绝。复查旧草案及临时数值，避免重定向伤害和治疗。
- `encounters.py` 在先攻前核对容量，AI 主持团满 12 份时只在新布阵成功时清理最早的一份闲置模板。房主可从 `web/v3/js/encounter.js` 手动清理，不因此获得模板正文或草案权限。`server.py`、`scheduler.py`、`helpers.py` 与 `bridge/encounter_guide.py` 支持房主单独发送「清理旧模板」交 AI 主 KP 提前腾位。详见 [用法](docs/encounters.md) 及 [接口](docs/frontend-api.md#encounters)。
- 独立复核发现多人连发会吞掉提前清理请求。修复后按顺序交付前文、独立清理请求和后文，入队时固定目标，执行时重核房主、版本和容量。复核员的 4 项定向用例与两项临时战役场景通过，含主持忙碌和房主变为旁观。新增测试见 `tests/test_encounter_cleanup.py`、`tests/test_encounter_health.py`、`tests/test_encounter_runtime.py`。回环桥接使用文件适配器提交清理，MCP 和 Codex 格式上下文均取得一条成功回执。
- `BYOH_PREVIOUS_SOURCE` 指向 `97445e5` 的干净源码。在根目录运行 `py -3.11 -B -m unittest discover -s tests -v`，追加 `-k test_模块名.` 将 78 个模块分四组并行。各组运行 77、206、286、472 项，分别跳过 0、4、0、4 项。按独立发现的全部 1,041 个用例 ID 比对无遗漏重复，1,033 通过、8 跳过、0 失败。跳过 QQ 实机 3 项，Windows 符号链接与 Linux、POSIX 条件 5 项。改动的 12 份 Python 文件 `py -3.11 -m ruff check`、`node --input-type=module --check < web/v3/js/encounter.js`、`git diff --check` 均通过。
- 设置 `CHROMIUM` 为本机 Chrome，执行 `py -3.11 -B -u tests/<脚本>.py --out <临时目录>`。`encounter_browser` 1 组、`encounter_review_browser` 2 组、`encounter_roll_browser` 3 组、`dice_animation_browser` 7 组、`tactical_browser` 4 组、`card_actions_browser` 1 组，合计 18 组通过、0 跳过。手机为浏览器视口模拟。复现脚本另核实第 13 次布阵及重试、两种退场顺序、伤害治疗与 3 组并发掷骰。

## 上一交接点 · 2026-12-22（PR #28 战棋功能提交前验收）

- 从 `bcb8055` 继续 [PR #28](https://github.com/hedanbaomi/loreport/pull/28)，目标为原 PR 源分支 `Nokia-fan/loreport:feat/ai-tactical-maps`。本次提交包含下方三节的战棋素材、AI 读卡、建模与真人复核、服务端结算和掷骰动画，共 105 个文件。仅更新 PR，独立审查以推送后的提交为准，不合并、不部署、不改正式战役。
- 功能说明见 [战棋](docs/tactical-maps.md) 和 [战斗模板](docs/encounters.md)。结算和分步掷骰主要在 `battle_rules.py`、`battle_effects.py`、`encounter_runtime.py`。复核、角色与房间边界主要在 `encounter_reviews.py`、`encounters.py`、`helpers.py` 和 `scenes.py`。
- 两份本地验收补丁在干净基线上依次还原后与工作树逐文件一致。临时数据库执行 `py -3.11 -B -m unittest discover -s tests -v -k test_encounter_runtime. -k test_encounter_authority. -k test_compound_dice. -k test_roll_modes. -k test_battle_rules. -k test_encounter_reviews. -k test_encounters. -k test_encounter_guide. -k test_encounter_helpers. -k test_battle_effects. -k test_tactical. -k test_tactical_assets. -k test_tactical_art_context. -k test_helper_encounter_cli. -k test_player_card_live. -k test_player_cards.`，155 通过、0 跳过。对本次 54 份 Python 文件执行 `py -3.11 -m ruff check`，对 20 份 JS 模块执行 `node --input-type=module --check`，3 份 JSON 与 1 份 notebook 用 `json.loads` 解析，`git diff --cached --check` 均通过。

## 上一交接点 · 2026-12-22（PR #28 战棋手动掷骰动画）

- 在 `codex/pr28-tactical-fixes` 的上一版本地改动上继续开发，基线 `bcb8055`。未提交、推送、合并、部署或更换桥接。使用临时数据库、合成角色和测试骰点，未操作正式战役。
- `web/v3/js/encounter-rolls.js`、`dice-display.js`、`dice-geometry.js`、`dice-tray.js` 与 `web/v3/css/encounter-rolls.css` 将手动弹窗改成立体骰盘。处理翻滚、弹跳、落点、取值高亮、连续请求、横竖屏、减少动态效果和绘制失败。可同时绘制 12 颗，明细保留全部结果。自动掷骰与普通骰器流程保持原样。
- `battle_rules.py` 为待投请求预留独立 `rollId`。客户端只提交原请求的 `id`，核对当前房间、本席、编号和 `autoSettled` 后才展示服务器返回的点数。旧版没有 `rollId` 的待投先攻与豁免仍可提交。使用说明见 [战斗模板](docs/encounters.md) 和 [接口](docs/frontend-api.md#encounters)。
- 在项目根执行 `py -3.11 -B -m unittest discover -s tests -v -k test_encounter_runtime. -k test_encounter_authority. -k test_compound_dice. -k test_roll_modes. -k test_battle_rules. -k test_encounter_reviews. -k test_encounters. -k test_encounter_guide. -k test_encounter_helpers. -k test_battle_effects.`，97 通过、0 跳过。覆盖待投兼容、点击凭证、分席权限、并发豁免、命中后投伤害与原有结算。
- `CHROMIUM` 指向本机 Chrome。执行 `py -3.11 -B -u tests/encounter_roll_browser.py --out <临时目录>`，3 组通过、0 跳过。包括异页弹窗、刷新、连点、优势先攻加 d8、CoC 奖惩和后续伤害。执行 `py -3.11 -B -u tests/dice_animation_browser.py --out <临时目录>`，7 组通过、0 跳过。核对六种常规骰子共 60 个落点、运动帧、劣势减值、100 颗明细、延迟、重试、画布丢失和关闭房间。手机为 Chrome 视口模拟。临时战役实录中复合先攻 35、攻击 25、伤害 17，逐项对上了服务器的记录。
- `py -3.11 -m ruff check` 和 `py -3.11 -m ruff format --check` 检查本次改动的 5 份 Python 文件，4 份前端模块分别执行 `node --input-type=module --check`，`git diff --check` 通过。

## 上一交接点 · 2026-12-22（PR #28 本地战斗模板、真人复核与掷骰）

- 工作树 `codex/pr28-tactical-fixes` 基于 `bcb8055`，包含上一节的战棋素材与行动保护。没有提交、推送、合并、部署或更换正式桥接，未在正式战役写数据。功能入口、样例和边界见 [战斗模板](docs/encounters.md) 和 [接口](docs/frontend-api.md#encounters)。
- `bridge/player_cards.py`、`bridge/turn_context.py`、`bridge/wake_transports.py` 与 `integrations/mcp_stdio.py` 补齐玩家本席已生效卡。超长档案有索引与私下 `card.query`，查询、移动、投骰可分步完成。用 2704 字档案复现原先仅投影 1204 字的漏读。重测法师、牧师、CoC 枪械与 26724 字自定义资料，缺少治疗公式及待批移动未越权投骰。
- `encounters.py`、`encounter_reviews.py`、`helpers.py`、`loreport_cli/encounter.py` 与 `bridge/encounter_guide.py` 支持从原卡和模组制作本团草案。真人主 KP 或有 map、combat、cards 的真人副 KP 优先。仅 AI 主持时，每个参战真人复查本人的卡，房主另审公开图。现有 AI、NPC 卡无人复核的补充值隔离在当场，隐藏卡不进入地图预览。复核通过才能布阵，未自动开战。
- `encounter_runtime.py`、`battle_rules.py`、`battle_effects.py`、`game.py`、`scenes.py` 和 `web/v3/js/encounter*.js` 接入服务端骰点、资源与状态、控制、掩护、蛛网、逐人豁免和共用伤害。真人 PL 默认自动，关闭一个开关后由本人逐次点骰。AI、NPC 与主持骰始终由系统投。跨 6400 组 d20 优劣势与附加 d8 的穷举符合取值公式。个人卡库和房间卡仍可用可选动作编辑器。缺少关键数据、反应和复杂特例留给主持。
- 权限及调度复核后，修复了审批草稿提前结束导致待投回滚、跨席旧请求结束或封存、规则切换卡住、降权重放私骰、非参战离席取消先攻、旁观席旧审批、隐藏 NPC 预览与写回。新专注即使被豁免也清除旧专注。区域核对阻隔和体型。重点测试 `tests/test_encounter_authority.py`、`tests/test_encounter_reviews.py` 和 `tests/test_encounter_runtime.py`。
- Python 3.11，`BYOH_PREVIOUS_SOURCE` 指向 `97445e5` 的干净归档。执行 `py -3.11 -B -m unittest discover -s tests -v` 并用 `-k test_模块名.` 把 76 个模块分为 1、6、17、52 四组并行。最终各运行 77、156、215、573 项，跳过 0、3、3、2 项。与独立发现的 1021 个测试 ID 逐一比对，1013 通过、8 跳过、0 失败。跳过 QQ 实机 3 项，Windows 上符号链接、POSIX 和 Linux 限制 5 项。改动 Python 文件 Ruff、`git diff --check`、23 份前端模块 `node --input-type=module --check`、`node --test integrations/deepseek_qq/host.test.mjs` 24 项通过。
- `CHROMIUM` 指向已安装的 Chrome 159。执行 `py -3.11 -B -u tests/<脚本>.py`。战斗相关 `encounter_browser` 1 组、`encounter_review_browser` 1 组、`encounter_roll_browser` 2 组、`card_actions_browser` 1 组均通过，包括刷新后投先攻、异页弹窗、连点、区域预览与移除。另跑 `tactical_browser` 4 组、`tactical_art_browser` 1 组、`helpers_browser` 2 种宽度、`vault_editor_browser` 3 组、`v3_browser_acceptance` 1 套通过。手机为 Chrome 视口模拟。
- 真实验收只在临时站点使用合成资料和获准的 `gpt-6.3-astra / low`。运行 `tests/encounter_spell_probe.py --host kp|helper|subhelper`，三条路径均读取模组并从非结构化卡生成复合先攻、独立职业 DC、蛛网和范围法术。运行 `tests/encounter_probe.py --freeform --host assistant|kp --rule coc`、`--host helper --rule dnd`，三组通过。运行 `tests/encounter_player_probe.py --rule dnd|coc`，AI 玩家等待真人豁免与枪械惩罚骰两组通过，均未代为结束回合。上述命令均另带 `--model gpt-6.3-astra --codex-bin <本机已授权 low 启动器> --out <临时目录>`。再次调用真实服务前需核对用户授权。
- 按 Dockerfile、.dockerignore 白名单从干净目录启动，20 次回环 GET 与两个独立下载包导入/帮助通过。三种 Colab 源码 ZIP 的 55、56、57 项白名单与解压导入通过。未在本机启动 Docker 引擎或连接托管 Colab。

## 上一交接点 · 2026-12-21（PR #28 战棋素材与玩家行动保护）

- 独立工作树 `codex/pr28-tactical-fixes` 快进至贡献者 `bcb8055`。审查其相对 `32b2f08` 的修改，跨地图摘要在 70 张图下仍优先保留当前棋子，退场清单放不下时保留 `alsoTruncated`。通过隔离站点的 HTTP 桥接复现两处行动权丢失。AI 主持切走后能解绑原图棋子，玩家临时响应时也能被撤销控制。
- `scenes.py`、`room.py`、`scheduler.py` 同时保护当前行动者和临时响应者，涵盖非活动地图、隐藏先攻、替身棋子、联动退场、地图权限与副主持裁定。迷雾调整不能令正在代理的可见行动棋子消失，代理仍不继承原席位视野。回归覆盖切回原图后仍能移动、响应中可继续行动、正常换图案、加状态和无关怪物退场。
- `tactical.py`、`tactical_assets.py`、`media.py`、`server.py` 和 `web/v3/js/tactical*.js` 接入本团上传与内置素材。共新增 10 张原创 WebP、两份示例及「战斗 → 战棋素材」。使用既有 SQLite v5 的冷场景清单和按房间区分的 `map_assets`，无需迁移。授权在读图、引用、写入、删除时核对，解码后重新核验上传者。独立审查发现的透明像素、自定义界外格和清空最后一格后素材被占用均已修复。上传、读图、撤权、配额和重启隔离见 `tests/test_tactical_assets.py`。
- `bridge/wake_transports.py` 与 `bridge/turn_context.py` 为获授权的主持加入素材选用说明。仅下发名称、类别和编号。实际本地 HTTP 桥接搭配回环模拟模型通过玩家上传、选图、建图回执、移除掩体、移动和检定。未追加调用付费模型。已更新协议、部署和验收包清单。本机 Docker Desktop 引擎不可用，按 Dockerfile 和 .dockerignore 白名单另建干净目录检查启动和 17 个 HTTP 请求，包含 10 张素材、2 张地图、前端脚本与两个下载包。三种 Colab 验收包仅做本机清单、解压和导入检查。
- 设置 `BYOH_PREVIOUS_SOURCE` 为可信主线 `97445e5` 干净归档，`py -3.11 -B -m unittest discover -s tests -v` 追加 `-k test_模块名.` 将 63 个模块按 1、6、17、39 分成四组并行。最终 77、156、215、462 项，跳过 0、3、3、2 项。核对发现的 910 个测试 ID 无遗漏或重复，共 902 通过、8 跳过、0 失败。跳过 Windows 符号链接与 POSIX/Linux 限制 5 项和未配置的 QQ 3 项。改动文件 Ruff、36 份 JS 的 `node --input-type=module --check`、`git diff --check` 通过。全库 Ruff 另有原文件 `tests/test_deepseek_qq.py:229` 的 E731。
- 实际浏览器运行 `py -3.11 -B -u tests/tactical_art_browser.py --out <临时目录>`，桌面与手机两席上传、预览、选图、撤权 1 组通过。原战棋浏览器 `tests/tactical_browser.py` 的 D&D、CoC、自定义和代理退场 4 组通过，`tests/v3_browser_acceptance.py` 的桌面与手机流程通过。当前结果保留在本地，未提交、未部署、未更新正式桥接。

## 上一交接点 · 2026-12-21（PR #28 保护行动棋子与桥接摘要）

- 基于 `32b2f08`。修改 `scenes.py`，AI 主持不能通过编辑绑定或增加替代棋子剥夺正在行动的玩家的控制权。桥接 `bridge/wake_transports.py` 优先发送棋子，跨图绑定清单放不下时标记 `alsoTruncated`，不发送不完整的退场参数。同步接口文档和回归用例。
- 临时数据库，Python 3.11 执行 `PYTHONPATH=.:tests python -B -m unittest test_tactical test_scenes test_game test_bridge_live test_wake_transports test_turn_context test_auto_host`，177 通过、0 跳过。补充未绑定棋子替代用例后重跑 `PYTHONPATH=.:tests python -B -m unittest test_tactical`，22 通过、0 跳过。未部署。

## 上一交接点 · 2026-12-21（PR #28 战棋权限、退场与模组建图）

- 同步 [PR #29](https://github.com/hedanbaomi/loreport/pull/29) 合并后的主线 `97445e5`，保留统一根入口与战棋样式。处理 README、接口说明、交接记录和 `web/v3/index.html` 的冲突。战棋浏览器验收与实机脚本从根地址进入房间。用合并候选的干净归档执行 `py -3.11 -B -m unittest discover -s tests -v -k test_tactical. -k test_scenes. -k test_async_server. -k test_admin. -k test_invalid_tactical_create -k test_tactical_failure_reaches -k test_loopback_model_builds_and_uses_a_tactical_scene -k test_tactical_map_from_stdin_and_move_by_name -k test_helper_tactical_grid_shows_only_common_cells_and_legend`，56 通过、0 跳过。执行 `py -3.11 -B -u tests/tactical_browser.py --out <临时目录>`，四组通过，`py -3.11 -B -u tests/v3_browser_acceptance.py` 的桌面与手机流程均通过。

- 基于 [PR #28](https://github.com/hedanbaomi/loreport/pull/28) 的 `2da27f2`。新增可选实机脚本 `tests/kp_tactical_probe.py`，未部署或重启正式桥接。
- `scenes.py` 在探索记录写入前核对受益席位的场景、棋子和先攻可见性。战棋按明确绑定优先，唯一且未解绑的同席棋子才能补位。玩家移动、审批和战棋骰点使用同一个行动判定。代理按本人视野行动，`game.py` 在当前单位授权变更时使旧申请失效，重新授权不恢复旧申请。
- `room.py` 与 `scenes.py` 联合核对先攻和战棋绑定后再退场。多图要明确列全，清理占格、申请及相关演出，保留角色卡和骰点。V3 战棋查看区和先攻表均有确认，临时退场与单独移除棋子仍可用。界面读服务端 `canAct`，详见 `docs/tactical-maps.md`。
- `bridge/wake_transports.py` 为战斗裁定和自由叙事同时提供战棋建图说明，保留单纯交接的回合限制。按需查阅模组后用 `scene.tactical` 提交，明确地形、尺寸、比例和隐藏先攻。普通建图不能误收战棋网格。`bridge/client.py` 处理被拒或待审的建图与退场，避免误报成功或写入错误记忆。已有本机桥接需要后续换包才会得到新指令。
- 最终 Python 回归共 887 项，879 通过、8 跳过，无失败。使用可信 `4df57b3` 归档设置 `BYOH_PREVIOUS_SOURCE`，用 `py -3.11 -B -m unittest discover -s tests -v` 追加 `-k test_模块名.` 按 61 个模块分四组并行。各组执行 77、156、215、439 项，分别跳过 0、3、3、2 项。用 `unittest.defaultTestLoader.discover("tests")` 对齐所有方法 ID，无遗漏或重复。跳过 Windows 不支持的符号链接与 POSIX 相关 5 项、未配置的可选 QQ 测试 3 项。最初四个独立 HTTP 复现测试也全部通过。Ruff、Node 模块语法及 `git diff --check` 通过。
- 临时站点执行 `py -3.11 -B -u tests/tactical_browser.py --out <临时目录>`，D&D、CoC、自定义和三席代理审批、取消确认及退场四组全部通过。独立临时副本叠加统一界面，保留 `web/v3/index.html` 中的战棋样式，重测四组与 `py -3.11 -B -u tests/v3_browser_acceptance.py` 均通过。另在本地按相对距离重建两场战斗，临时脚本通过桥接接口执行裁定。24 次有效骰点一致，5 个单位的退场和占格释放通过。
- 隔离战役使用真实 Codex 和两份随机合成资料。执行 `py -3.11 -B -u tests/kp_tactical_probe.py --model gpt-6.3-astra --codex-bin <本机低思考等级入口>`，分别加 `--free`、不附加参数以及加 `--continuous --screenshots <临时目录>`。修复前战斗中误用普通建图，开战前自定义图例和棋子 hidden 校验失败。修复后三组均通过，2 个文件均读到，8×6 地图逐格核对、比例尺、先攻绑定、玩家不可见伏兵与退场通过。连续模式从查阅到退场共用一个原生会话。

## 上一交接点 · 2026-12-21（AI 战棋地图与 V3 房间战斗）

- **入口和范围**　基于 `4df57b3`。在 V3 的「战斗 → 新建战棋」载入模板、套用在场的公开先攻表或粘贴 AI 指令，预览后创建。`tactical.py`、`scenes.py`、`room.py` 和 `helpers.py` 负责建图、占格、地形、分席视野、移动审批和可见骰点关联。`web/v3/js/tactical*.js` 复用原生战斗、检定及角色卡，经典版显示同一场景的俯视地形。演出不代替主持裁定，步耗按本次移动计算。
- **接入**　[接口与样例](docs/tactical-maps.md) 及 [JSON Schema](docs/tactical-map.schema.json) 说明 `scene.tactical`、局部改图、格号移动与 `game.roll` 演出参数。同步前端手册、CLI、桥接、接入页、Dockerfile 和开发指南。旧桥接需更新才能看到新的建图提示。临时数据库、合成角色与本机模拟模型，未调用付费模型或部署。
- **回归**　Linux 上 Python 3.11，`PYTHONPATH=.:tests python -B -m unittest test_tactical test_scenes test_helpers test_game test_cli test_turn_context test_wake_transports test_auto_host test_room test_room_hot_paths test_storage_upgrade test_runtime_privacy test_bridge_live test_dsh`，322 通过、0 跳过。含模型按回执建图、拆除掩体、移动和掷骰，以及草稿、幂等、授权与容量上限。`BYOH_PREVIOUS_SOURCE=<4df57b3 源码目录> python -B -m unittest discover -s tests -p test_previous_release.py` 1 通过、0 跳过。
- **浏览器与构建**　`CHROMIUM=<Chromium 路径> python -B tests/tactical_browser.py --out <临时目录>` 的 D&D、CoC、自定义 3 组全部通过，覆盖桌面主持与手机玩家。`PYTHONPATH=.:tests python -B -m unittest seat_map_review_acceptance rules_review_acceptance` 11 通过、0 跳过。`tests/v3_browser_acceptance.py`、`browser_acceptance.acceptance` 和 `auto_host_browser.run` 两版均通过。后两项用原脚本的临时站点和本机 Chromium 执行。Ruff（E4、E7、E9、F）、JS 语法、JSON Schema、差异空白检查通过。按 Dockerfile 的 COPY 文件清单在空目录验证服务端导入与两份下载包，未构建容器镜像。
- **全量对照**　`python -B -m unittest discover -s tests -v`，仅将网络测试的模拟域名加入 `NO_PROXY`。本分支 877 项，855 通过、16 跳过。未改动的 `4df57b3` 为 862 项，840 通过、16 跳过。两边相同的 6 个测试方法产生 2 个失败和 6 个错误（含子测试），涉及 Linux 下的 Windows 路径、DSH 路径规范化及缺少 Secret Service。后续可在 Windows 与有独立凭据服务的 Linux 测试环境复核。

## 上一交接点 · 2026-12-21（统一跑团桌入口和站点管理）

- 基于 `4df57b3`，独立更新前端和静态路由。后端数据格式、房间权限与桥接接口保持不变。
- `server.py` 从 `/` 提供 `web/v3/index.html`。移除经典版页面、脚本、样式及界面选择器，旧页面地址和 `ui` 参数重定向到统一入口，保留房间定位及其他参数。内部静态资源仍用 `/v3/`。旧版独有的聊天全屏、染色回放、目录自动同步未移植，保留两种 HTML 战报和 JSON 档案导入导出。README 与预览图、AGENT 和前端接口手册已同步。
- `web/admin.html`、`web/admin.js` 和 `web/admin.css` 均单独校验管理权限。公共引导模块 `web/v3/admin-entry.js` 处理授权过期和网络错误。桌内 AI 控制请求在目标离开、权限失效或切换频道时关闭，迟到的回执不会误关新弹窗。
- 用 `git archive 4df57b3` 的独立源码目录设置 `BYOH_PREVIOUS_SOURCE`，执行 `py -3.11 -B -m unittest discover -s tests -v`，863 项中 855 通过、8 跳过、0 失败。跳过 2 项符号链接、Linux 沙箱、POSIX 环境变量和 FIFO 各 1 项、3 项可选 QQ 适配测试。旧库与桥接升级通过。最后再用 `-k test_async_server. -k test_admin.` 复测入口和管理权限，21 通过、0 跳过。
- 临时站点执行 `py -3.11 -B -u tests/<脚本>.py`，19 个 Chrome 脚本全部通过。分别为 `browser_acceptance`、`frontend_render_acceptance`、`v3_browser_acceptance`、`admin_browser_acceptance`（另传临时截图目录）、`panel_review_acceptance`、`rules_review_acceptance`、`seat_map_review_acceptance`、`agent_onboarding_browser`、`lobby_agents_browser`、`auto_host_browser`、`hosts_browser`、`helpers_browser`、`library_browser`、`media_composer_browser`、`media_features_browser`、`persona_browser`、`personal_cards_browser`、`table_notifications_browser` 和 `vault_editor_browser`。Ruff、31 份 JS 的 `node --input-type=module --check` 和 `git diff --check` 通过。

## 上一交接点 · 2026-12-21（PR #25 与战斗自动主持合并验证）

- 以 `423a5b9` 为主线合入 #25 分支，解决 `scheduler.py` 和四份文档冲突。非战斗场内每条真人消息先交给符合条件的 AI 玩家，同组由一名主持统一裁定。战斗保留 #27 的公开骰点、回合保护与交接审核。两版设置提示注明非战斗范围。未改桥接包或数据库结构。
- 新增 `test_mixed_table_switches_to_combat_and_back_without_stale_replies`，从玩家待回应切入战斗，旧回应失效，公开掷骰和发言一起交给主持，越权推进被拒，退出战斗后玩家重新先接话。
- 临时站点执行 `py -3.11 -B -m unittest discover -s tests -v -k test_auto_host. -k test_scheduler. -k test_wake_mentions. -k test_move_mentions. -k test_room. -k test_decision_wake. -k test_game. -k test_turn_context. -k test_story.`，163 通过。执行 `py -3.11 -B -m unittest discover -s tests -v -k test_audit_backend. -k test_async_server. -k test_runtime_handover. -k test_agent_accounts. -k test_bridge_live.`，95 通过。两组均 0 跳过。`py -3.11 -B tests/auto_host_browser.py` 首次仍匹配旧提示，更新为非战斗范围后经典版和 V3 均通过。Ruff、Node 语法及 git diff --check 通过。发布记录另见服务器运维文档。

## 上一交接点 · 2026-12-20（PR #25 按真人消息分配 AI 玩家回应）

- **规则**　取代上一条交接的固定 2 次和席位轮换方案。非战斗场内每条真人消息分别给符合唤醒条件的 AI 玩家各一次机会，无需等其他真人发言。自动主持按组裁定一次，独立于玩家额度。公频设为 0 仍可暂停自动接话。新战役其他公频和私聊沿用主线默认 4 和 3。经典版、V3、README、AGENT 和接口文档已同步。
- **调度**　按战役中最早的一组依次调度，跨主持也等待上组裁定。等待玩家不延长输入合并窗口。场外点名与场内任务分开排队，轮询与派发共用忙碌判断。场内工具发言不额外唤醒主持。玩家失效草稿和换桌超时点名不能在裁定后补发。
- **本地验证**　`py -3.11 -B -m unittest discover -s tests -v` 分组追加 `-k test_auto_host. -k test_scheduler. -k test_wake_mentions. -k test_move_mentions. -k test_room.`、`-k test_audit_backend. -k test_async_server.`、`-k test_bridge_live. -k test_runtime_handover. -k test_agent_accounts. -k test_story. -k test_turn_context.`，分别 102、52、56 通过，0 跳过。第一组包含新增的轮询回归，后两组在抽取共用忙碌判断前运行。`py -3.11 -B tests/auto_host_browser.py` 经典版与 V3 均通过。Ruff、JS 语法、差异空白检查与 CodeGraph 同步通过。使用临时战役、下载版桥接和本地模拟推理，未调用外部模型。仅更新草稿 PR，不合并、不部署、不改公网设置。

## 上一交接点 · 2026-12-20（混合桌先玩家、后主持）

- **行为**　`scheduler.py` 为真人场内发言单独保留一次自动主持回应，优先点名、轮换自由接话玩家。主持等待同组玩家和待审草稿，失败、离线、超时、驳回后可继续。主持和玩家回帖不会再触发本轮 AI 互聊。冻结、上限为零及战斗沿用各自控制逻辑。`room.py` 新战役公频默认 2，私聊仍为 3，旧战役配置不变。两版设置页、README、AGENT 与接口文档已同步。
- **临时站点测试**　`py -3.11 -B -m unittest discover -s tests -v` 分组追加 `-k test_offline_ai_never_steals -k test_auto_host. -k test_scheduler. -k test_wake_mentions. -k test_move_mentions. -k test_room.`、`-k test_audit_backend. -k test_async_server.`、`-k test_bridge_live. -k test_runtime_handover. -k test_agent_accounts.`，分别 94、52、42 通过。另以 `-p test_auto_host.py -k test_unreviewed_player_draft_has_finite_host_deadline` 补验 1 项。原失败用例在两组中重复，去重 188 通过、0 跳过。包含下载版桥接及本地模拟推理，未调用外部模型。
- **界面与范围**　`py -3.11 -B tests/auto_host_browser.py` 经典版与 V3 共 2 通过、0 跳过。Ruff、JS 语法、差异空白和 CodeGraph 同步通过。仅提交草稿 PR 待审，不合并、不发布，不修改公网设置。

## 上一交接点 · 2026-12-20（PR #27 交接竞态修复）

- **修复**　`scheduler.py` 给合并和独立交接绑定回合，推进后只保留收尾权限。处理其他主持已领单或待审核的补充，单独保留玩家结束信号。撤回最后一条发言不取消已经提交的结束操作。`room.py` 与 `bridge/client.py` 按真实结束事件截断后续发言及骰点，推进被拒绝时不发表预写的成功文案，也不记录相关记忆。已同步接口、桥接与接入文档。
- **本地回归**　`tests/test_auto_host.py` 新增的 5 项在原版均复现，修复后全部通过。临时数据库执行 `py -3.11 -B -m unittest discover -s tests -v -k test_auto_host. -k test_scheduler. -k test_decision_wake. -k test_turn_context. -k test_story. -k test_wake_mentions. -k test_move_mentions. -k test_room. -k test_game. -k test_reaction_complete -k test_remove_non_current -k test_scheduler_releases_handoff -k test_expired_ooc_handoff -k test_combat_remove -k test_concurrent_human_epoch -k test_remove_seat_cleans`，152 通过、0 跳过。`py -3.11 -B -m unittest discover -s tests -v -k test_bridge_live. -k test_wake_transports. -k test_dsh. -k test_wake_listener. -k test_bridge. -k test_audit_bridge.`，153 通过、1 项因 Windows 缺少创建符号链接权限而跳过。Ruff、差异空白检查和 CodeGraph 同步通过。独立复审和真实模型复测使用推送后的固定提交，结果见 PR。未部署。

## 上一交接点 · 2026-12-20（战斗自动主持）

- **行为**　基于 `c3ebf9e`，独立于 #25。真人场内发言和战斗中真人公开非先攻掷骰共用房间队列。只引用已入库的事件，重新核对发言人、来源、版本和可见性。主持思考或等审期间后续输入另行排队，骰点不通过历史和骰点摘要重复进入同一次裁定。玩家明确结束时尾批接管交接，没有尾批则沿用独立交接。裁定不得代为推进或结束行动。操作在服务端及草稿审核时检查。
- **范围**　`scheduler.py`、`room.py`、`server.py`、`bridge/{client,turn_context,wake_transports,dsh}.py` 和 `web/host-wake.js`。同步 AGENT、README、前端接口和桥接说明。使用临时战役、下载版桥接、脚本回复与模拟模型，未请求真实模型，未修改正式战役、运行中桥接或公网。
- **本地验收**　`py -3.11 -B -m unittest discover -s tests -v` 分组追加 `-k test_bridge_live. -k test_turn_context. -k test_wake_transports. -k test_dsh. -k test_decision_wake. -k test_story. -k test_wake_listener.` 121 通过、`-k test_game. -k test_scheduler. -k test_wake_mentions. -k test_move_mentions. -k test_room. -k test_reaction_complete -k test_remove_non_current -k test_scheduler_releases_handoff -k test_expired_ooc_handoff -k test_combat_remove -k test_concurrent_human_epoch -k test_remove_seat_cleans` 98 通过。前两组在收紧尾批检查和骰点摘要过滤前运行。最后追加 `-k test_auto_host. -k test_scheduler. -k test_decision_wake. -k test_turn_context. -k test_story. -k test_wake_mentions. -k test_move_mentions. -k test_room. -k test_game.` 139 通过，合计去重 251 通过、0 跳过。修正随机 ID 可能匹配短骰式的断言后，单跑 `-p test_auto_host.py -k test_later_combat_roll` 6 次通过。`py -3.11 -B tests/auto_host_browser.py` 经典版和 V3 均通过，`py -3.11 -B tests/rules_review_acceptance.py -v` 3 通过、0 跳过。Ruff、JS 语法、差异空白检查及 CodeGraph 同步通过。

## 上一交接点 · 2026-12-20（D&D 复合先攻与 AI 主持开战）

- **定位与范围**　只读核对了本机桥接的动作回执。主持提交的 `game.combat.start` 无对应服务端操作，返回 HTTP 400，同批两次掷骰均成功。基于主线 `c1fc93d` 独立提交，未包含待审的调度变更。
- **规则与界面**　`game.py`、`web/character-vault.js`、`web/game.js`、`web/v3/js/dice-panel.js` 支持先攻优劣势、卡值叠加固定修正和附加骰，或完整手填 `1d20优势+12+1`。仅首颗 d20 取高低，分项记录，开启收集后按总点排序。未开启也可单独掷先攻。同步 README 和接口文档。
- **桥接**　`bridge/wake_transports.py`、`bridge/turn_context.py` 加入有战斗权限的场内主持指引，`bridge/client.py` 给出错误指令的纠正回执。沿用已成功骰点，先 `game.unit_batch` 核对名单，再 `game.mode` 和 `game.next`。同步桥接说明和接入文档。正式使用新指引需更新桥接。
- **开发阶段验收**　以下为移到独立主线工作树前的结果。　`py -3.11 -B -m unittest discover -s tests -v` 追加 `-k test_game. -k test_audit_backend. -k test_room. -k test_scheduler. -k test_character_library.` 117 通过。整理骰式项后追加 `-k test_game. -k test_dnd_expression_modifier -k test_initiative_auto_collect -k test_coc_expression -k test_character_library. -k test_room. -k test_scheduler.` 78 通过。桥接首次检查发现两项 DSH 指令长度失败，将战斗说明移到上下文，重跑 `-k test_bridge_live. -k test_wake_transports. -k test_turn_context. -k test_dsh. -k test_auto_host.` 135 通过。临时站点、模拟模型，不调用正式模型。`py -3.11 -B tests/rules_review_acceptance.py -v` 3 通过，含两版先攻和 V3 切回合。共去重 255 项通过，0 跳过。Ruff、JS 语法、差异空白检查、CodeGraph 同步通过。

## 上一交接点 · 2026-12-20（D&D 读卡检定加减值）

- **定位**　只读核实两次试投。旧版把技能加值按能力值再次换算，固定骰面后在本地复现了相同的错误结果。试投不作为正式剧情，没有改动线上人物卡或骰点记录。
- **修复**　`game.py` 只对中英文六项基础属性自动换算，其余字段默认直接使用卡值，保留明确指定的换算方式。`web/character-vault.js`、`web/game.js` 和 `web/v3/js/{dice,sheet}-panel.js` 统一读卡预览、快捷 d20 与点卡带入。快捷 d20 支持手动修正和优劣势，专用先攻读取所选卡的先攻加值。切换字段清空额外修正，自动标注跟随选择，手填说明保留。同步 README 和 `docs/frontend-api.md`。
- **本地验收**　`py -3.11 -B -m unittest discover -s tests -v -k test_game. -k test_room. -k test_character_library.` 48 通过、0 跳过。`py -3.11 -B tests/rules_review_acceptance.py -v` 2 通过、0 跳过，含普通玩家两版检定、待审和批准后的数值更新。`py -3.11 -B tests/frontend_render_acceptance.py` 和 `py -3.11 -B tests/v3_browser_acceptance.py` 两套浏览器验收均通过。Ruff、JS 语法、差异空白检查和 CodeGraph 同步通过。基于 `b41ff46`。

## 上一交接点 · 2026-12-20（双版界面、中文副 KP 权限与 V3 站点管理）

- **本地改动**　基于 `8196b6f`。移除 Studio V2，将桌面依赖迁到 `web/v3/js/` 和 `web/v3/css/`。`server.py` 仅把旧入口转到 V3，`web/ui-versions.js` 迁移旧偏好并保留房间。经典版与 V3 共用 `web/seat-permissions.js` 的十项中文名称，接口键和授权规则保持不变。
- **后台**　`web/app.js` 核实管理员后按主页版本加载 `web/admin.js` 和样式。V3 使用受保护的 `/admin-v3.css`，复用 `web/v3/theme.css`、`ui.js` 的大厅样式和图标。两版共用管理动作、确认对话框及会话复核。同步 README、AGENT 和前端接口文档。
- **本地回归**　`PYTHONUTF8=1 py -3.11 -B -m unittest discover -s tests -k test_admin. -k test_async_server. -v` 20 通过、0 跳过。在 tests 目录执行 `py -3.11 -B -m unittest panel_review_acceptance rules_review_acceptance seat_map_review_acceptance -f` 14 通过、0 跳过。变更 Python 文件 Ruff、前端 JS 语法、`git diff --check` 和 `codegraph sync` 通过。
- **Chrome**　本地临时站点分别运行 `py -3.11 -B tests/<脚本>.py`，16 个脚本通过、0 跳过。脚本为 `admin_browser_acceptance`、`auto_host_browser`、`browser_acceptance`、`frontend_render_acceptance`、`v3_browser_acceptance`、`agent_onboarding_browser`、`helpers_browser`、`hosts_browser`、`table_notifications_browser`、`library_browser`、`persona_browser`、`lobby_agents_browser`、`media_features_browser`、`media_composer_browser`、`personal_cards_browser`、`vault_editor_browser`。两版实测权限保存与回显、管理操作和撤权退出，检查 V3 桌面及手机截图。以上验收使用临时数据。

## 上一交接点 · 2026-12-19（战役记忆与 Codex 主持续接）

- **范围**　`server.py`、`scheduler.py` 标记公开剧情版本，修订、隐藏和恢复时作废旧主持任务。桥接在 `bridge/story.py`、`story_digest.py` 从当前授权记录提取来源可查的剧情与 NPC 往来，提供 `story.query`。文件交换与 MCP 复验缓存。Codex 监听按原线程编号、回执、席位、权限和剧情版本续接。监听重启后用战役记录重建，旧 Codex 本机历史不随撤回删除。口头修正只作提示，严格失效依赖时间线操作。
- **复审与回归**　修复 DSH 查阅分发、公开系统事件失效、旧消息恢复顺序和误续接风险。将暂存的源代码用 `git archive "$(git write-tree)"` 导出到独立临时目录。以下三组共 370 通过、5 跳过、0 失败。跳过项涉及 Windows 符号链接权限、POSIX 和 Linux 沙箱。变更 Python 文件的 Ruff 检查与 `git diff --cached --check` 通过。
  - `PYTHONUTF8=1 py -3.11 -B -m unittest discover -s tests -v -k test_story -k test_auto_host. -k test_bridge_live. -k test_wake_transports. -k test_turn_context. -k test_agent_download. -k test_scheduler. -k test_mcp.`，115 通过，0 跳过。
  - `PYTHONUTF8=1 py -3.11 -B -m unittest discover -s tests -v -k test_dsh. -k test_wake_listener. -k test_harness_memory. -k test_decision_wake. -k test_portable_bridge. -k test_wake_mentions. -k test_library_bridge.`，96 通过，0 跳过。
  - `PYTHONUTF8=1 py -3.11 -B -m unittest discover -s tests -v -k test_bridge. -k test_audit_bridge. -k test_bridge_media. -k test_bridge_sandbox. -k test_card_review_bridge. -k test_campaign_library. -k test_codex_routes. -k test_session_model. -k test_persona. -k test_dsh_persona. -k test_persona_files. -k test_agent_setup.`，159 通过，5 跳过。
- **真实模型**　临时本地服务器和合成数据。运行 `py -3.11 -B tests/kp_story_probe.py --model gpt-6.3-astra`，从 110 条前文以外检索编号并核对同一原生会话，撤回、修订和切战役后分别建立新会话。运行 `py -3.11 -B tests/kp_host_probe.py --model gpt-6.3-astra`，下载版监听实测续接，三人两批共六条输入，按顺序回复两次，无漏项和重复。两项通过，0 跳过。服务端和常驻桥接均需要更新，未部署公网。

## 上一交接点 · 2026-12-19（自动主持复审与真实 Codex 验收）

- **复审**　以 PR #21 初版 `4ff7dbf` 为起点，独立复现并修复三处丢消息风险。临时离线不再删除同席待审草稿、队列或尚未超时的在途任务。修订或隐藏一条输入后，未受影响且尚未执行动作的同组发言使用新任务键优先重排，旧回复失效。等待队列达到 128 组时，仍可接收能放进最后一组的消息。复审复测通过，见 `scheduler.py`、`tests/test_auto_host.py`。
- **真实模型**　按用户授权在本机临时站点使用下载桥接和真实 Codex。初版及修复版分别验证一次，修复版运行 `py -3.11 -B tests/kp_host_probe.py --model gpt-6.3-astra`。三名临时玩家发送两批各三条场内消息，确认首轮模型进程活跃后发第二批，另有两次同 ID 重试和一条场外干扰。两轮均只产生两个任务、两条回复，六个随机票号按序各出现一次，未带场外标记。未使用真实战役或公网数据。
- **回归**　`PYTHONUTF8=1 py -3.11 -B -m unittest discover -s tests -v -k test_auto_host. -k test_scheduler. -k test_wake_mentions. -k test_turn_context. -k test_decision_wake. -k test_wake_transports. -k test_card_review_bridge. -k test_agent_download. -k test_room. -k test_bridge_live. -k test_agent_accounts. -k test_portable_bridge.` 153/153 通过。干净副本执行 `py -3.11 -B tests/auto_host_browser.py`，三版 Chrome 均通过。Ruff 与差异检查通过。合并范围仅 PR #21，未部署公网。

## 上一交接点 · 2026-12-19（自动主持）

- **范围**　基于 `a5cb8cf`。战役 AI 主 KP/DM 默认 `wake=host`。旧数据无偏好标记，旧主 KP 的 `mention` 会随新版服务端启用自动主持。手动、自由和新版明确设置的选择保留。三版网页共用 `web/host-wake.js`，CLI 支持 `--wake host`。仅提交草稿 PR，未合并、未部署、未更换运行中的桥接。
- **实现**　`room.py`、`scheduler.py`、`server.py` 按战役和席位存事件引用。非战斗场内真人发言停顿 1.5 秒合并，连续输入上限 5 秒。点名或点击唤醒可提前结算等待窗口，思考和待审期间的输入有独立队列，离桌、冻结、失权或转入战斗清理失效工作。桥接按 `job.hostBatch` 和原触发事件处理本轮输入，后续动作不提前进入当前模型上下文。限制与升级说明见 `docs/frontend-api.md`、`bridge/README.md`。
- **复核**　独立审查指出草稿等待超过原任务期限会漏掉新消息，切换唤醒模式可能丢失战斗交接。现在出队后才开始计算任务时限，切换时走统一清理并交接有效战斗任务。已补两项回归。
- **测试**　开发中运行 `PYTHONUTF8=1 py -3.11 -B -m unittest discover -s tests -v -k test_scheduler. -k test_wake_mentions. -k test_decision_wake. -k test_agent_accounts. -k test_room. -k test_room_hot_paths. -k test_room_concurrency. -k test_bridge_live. -k test_bridge. -k test_turn_context. -k test_wake_transports. -k test_agent_download. -k test_portable_bridge. -k test_p2_network. -k test_library_bridge. -k test_bridge_media. -k test_cli. -k test_audit_bridge. -k test_mcp.` 共 327 项，326 通过，1 项因 Windows 符号链接权限跳过。另以 `-k test_dsh. -k test_deepseek_qq. -k test_wake_listener.` 运行 66 项，63 通过，3 项因未配置外部 QQ Bridge 跳过。暂存区干净副本运行 `PYTHONUTF8=1 py -3.11 -B -m unittest discover -s tests -v -k test_auto_host. -k test_scheduler. -k test_wake_mentions. -k test_turn_context. -k test_decision_wake. -k test_wake_transports. -k test_card_review_bridge. -k test_agent_download.`，99 项全部通过，0 跳过。各轮有重叠。
- **实测**　`py -3.11 -B tests/auto_host_browser.py` 临时站点 Chrome 3/3 通过。另执行 `browser_acceptance.py`、`v2_browser_acceptance.py`、`v3_browser_acceptance.py` 三组浏览器回归均通过。自动主持测试包含下载版桥接进程、MCP、双人并发、延迟 HTTP 模拟推理、换房和战斗交接，未调用外部模型。Ruff、JS 语法和差异检查通过。

## 上一交接点 · 2026-12-19（PR #20 审查修复与整合）

- **合并范围**　保留人物卡导入及 AI 审卡改动，在同一 PR 上追加真人点名、未读提醒与三版真人审卡（`2e22a44`），并处理两项独立审查发现。未部署，未改运行中的服务、桥接或数据库。
- **导入**　`game.py` 按完整起始围栏识别 Markdown 代码块，短围栏、有尾注的伪闭合行以及块内数值示例都保留为档案。紧接表格、含竖线的围栏同样生效。回归见 `tests/test_markdown_card_import.py`。
- **批审**　`bridge/client.py` 用提交 ID 与服务端实际执行及失败 ID 核对，分别报告申请、处理、失败和跳过数。`bridge/turn_context.py` 和 `bridge/wake_transports.py` 保留这些信息。临时站点通过文件桥接、MCP 和真实 HTTP 提交同批覆盖与旧卡修改，验证原修改取消、新卡未被误改，末步仅发表一条未全部完成提示。
- **验证**　暂存区导出的独立副本运行 `PYTHONUTF8=1 py -3.11 -B -m unittest discover -s tests -v -k test_game. -k test_markdown_card_import. -k test_character_library. -k test_card_review_bridge. -k test_bridge_live. -k test_bridge. -k test_turn_context. -k test_wake_transports. -k test_room. -k test_wake_mentions.`，161 项中 160 通过、1 项因 Windows 无符号链接权限跳过，0 失败。`py -3.11 -B tests/table_notifications_browser.py` 通过，另在临时 Chrome 站点复测两份长卡 2/2 通过。改动文件 Ruff、Node 语法检查及 `git diff --cached --check` 全部通过。没有重跑外部真实模型。

## 上一交接点 · 2026-12-19（真人点名与主持审卡）

- **范围**　基于 PR #20 的 `3a58493`，本地分支 `codex/human-mentions-and-card-review`。未修改远端 PR，未部署。保留先前未提交的部署说明及 HTTPS 测试改动。
- **点名**　`room.py` 在发送时绑定有权接收的真人席位，投影只返回本人 `mentioned:true`。三版共用 `web/mentions.js`，高亮、跨频道跳转、可见已读和跨标签页同步均按战役与席位区分。已读只在本浏览器保存消息编号，历史事件不补算。AI 调度逻辑不变。
- **审卡**　`web/card-review.js` 在角色面板顶部按申请 ID 更新待审队列，展示数值前后对比、完整档案和操作按钮，支持带意见打回。批量操作先确认明确 ID，按实际处理数提示。`game.py` 校验单条打回意见，原申请仅申请人和有审卡权限的席位可见。详情见 `docs/frontend-api.md`。
- **验证**　`PYTHONUTF8=1 py -3.11 -B -m unittest discover -s tests -v -k test_game. -k test_room. -k test_wake_mentions. -k test_room_hot_paths. -k test_p2_network. -k test_character_library. -k test_helpers. -k test_card_review_bridge. -k test_bridge_live. -k test_portable_bridge. -k test_frontend. -k test_v2. -k test_v3. -k test_media.` 共 163 项，全部通过。使用 `py -3.11 -B tests/<脚本>.py` 在临时站点运行 `table_notifications_browser`、`browser_acceptance`、`frontend_render_acceptance`、`v2_browser_acceptance`、`v3_browser_acceptance`、`personal_cards_browser`，6/6 通过。专项覆盖三版真人审卡、打回意见可见范围、跨标签页乱序已读、回看不抢滚动、长卡、批审取消与确认、390px 宽度批准。Ruff、7 个 JS 文件的 `node --check` 与 `git diff --check` 通过。
- **独立审查**　PR #20 固定提交存在两处待处理的边界问题。批审覆盖后同卡剩余申请可能自动取消，AI 回执只检查失败数会误报全部执行。Markdown 长围栏内的短围栏可能使示例数值进入角色卡。此次仅审查 PR，未改这两处。

## 上一交接点 · 2026-12-19（Markdown 角色卡导入与 AI 审卡）

- **范围**　基于 `bf87f68`。在 `game.py` 的共用导入解析器提取常见 Markdown 表格的数值，同时保留表格原文。既有卡不会自动重算。开启审批时以申请的 `change` 为准，原卡在批准前不变。
- **桥接**　`bridge/wake_transports.py`、`bridge/turn_context.py`、`bridge/client.py`、`bridge/dsh.py` 按权限和申请 ID、卡名、席位名优先交付完整待审项。超限标记省略，自动审卡仅接受本轮完整申请的明确 ID 和布尔决定，先核对回执再发表。复现了错用卡 ID、档案版本冲突两种 400。历史请求无原始参数，无法确定当时是哪一种。未更改服务端审批权限和存储格式。
- **本地验收**　临时站点用 Chrome V3 文本导入两份长卡，刷新后逐项对照个人卡库预览、战役卡和界面，2/2 一致。`py -3.11 -B tests/kp_review_probe.py --model gpt-6.3-astra` 通过 2/2 次，均为隔离站点下载桥接、合成双申请和真实 Codex。仅批准指定文末印鉴对应的申请，另一份仍待审，各发表一次，未出现私密校验串或 HTTP 400。
- **自动测试**　首轮相关回归 325 项，321 通过、4 跳过。补充复测后在暂存区导出的干净副本执行 `PYTHONUTF8=1 py -3.11 -B -m unittest discover -s tests -v -k test_game. -k test_markdown_card_import. -k test_character_library. -k test_card_review_bridge. -k test_audit_bridge. -k test_bridge_live. -k test_bridge. -k test_turn_context. -k test_wake_transports. -k test_library_bridge. -k test_dsh. -k test_mcp. -k test_agent_download. -k test_portable_bridge. -k test_p2_network. -k test_deepseek_qq. -k test_bridge_media. -k test_room.`，共 287 项，283 通过、4 跳过（Windows 符号链接权限 1 项，未配置外部 QQ Bridge 3 项），0 失败。改动的 Python 文件通过 `py -3.11 -m ruff check`，`git diff --cached --check` 通过。
- **交付范围**　仅提交草稿 PR。未上线，未替换运行中的桥接。后续如上线，服务端导入与常驻桥接均需更新。超出普通审批窗口时先点名指定申请 ID，仍装不下的交给人类主持。

## 上一交接点 · 2026-12-19（主持主动查阅剧情与世界观）

- **修复**　基于 `15d3c48`。在 `bridge/wake_transports.py`、`bridge/dsh.py`、`bridge/client.py` 的主持指令中说明如何按需阅读、等待回执及保护秘密。`campaign_library.py` 说明空摘录仍可按需读正文。最后一步通过 `bridge/turn_context.py` 和唤醒投影携带同任务首批正文，复核战役、权限与版本。独立复审后优先保留主人格卡和两批结果，补测接近 128 KiB 时的笔记裁剪。
- **真实模型**　临时站点执行 `py -3.11 -B tests/kp_library_probe.py --model gpt-6.3-astra`，分别验证直接开场、`--followup` 追问和 `--followup --chain` 跨文件长文查阅。三组均答对两个随机编号，没有发表查阅消息或主持秘密。长文组第一步读两份并搜索，第二步再读，最后一步保留首批两份资料。旧桥接配新版服务端执行追问场景时未发出查询，两个编号都没答出。已运行设备需更换桥接程序。真实推理只使用合成内容，独立 DSH 和本机 HTTP 使用离线或模拟回归。
- **验证**　`PYTHONUTF8=1 py -3.11 -B -W default -m unittest discover -s tests -k library_ -k test_campaign_library. -k test_bridge. -k test_bridge_live. -k test_agent_download. -k test_dsh. -k test_wake_transports. -k test_turn_context. -k test_mcp. -k test_portable_bridge. -k test_persona. -k test_bridge_media. -k test_wake_listener. -v` 运行 228 项，227 项通过，1 项因 Windows 符号链接权限跳过。Ruff、`git diff --check` 和 `codegraph sync` 通过。公网发布与用户设备升级另记。

## 上一交接点 · 2026-12-18（战役资料库审查修复）

- **上传**　`server.py`、`campaign_library.py` 在解析资料请求前核验会话和本团权限，提交时复核。`library_ingest.py` 拒收 Unix ZIP 中带执行位的文件，保留正常目录，修正 GIF、PDF 格式说明文字误判。文件夹接口只能校验浏览器提供的相对路径和字节。
- **主持查阅**　`bridge/client.py`、`bridge/dsh.py` 和 `bridge/wake_transports.py` 在裁剪动作和回退为普通发言之前识别查询轮。`integrations/mcp_stdio.py` 交付含资料的缓存任务前向原站点核实租约、席位、权限版本、任务及资料版本。`bridge/portable.py` 的本地工作统计保持离线。独立复审发现单房间桥接在其他席位改权后仍复用旧快照，已复现并修正交换键。服务端、常驻桥接和 MCP / CLI 需配套升级，详见[桥接说明](bridge/README.md#战役资料库)。本次只合并仓库，未部署。
- **回归**　`PYTHONUTF8=1 py -3.11 -B -W default -m unittest discover -s tests -k library_ -k test_campaign_library. -k test_helper -k test_bridge. -k test_bridge_live. -k test_agent_download. -k test_storage_upgrade. -k test_dsh. -k test_wake_transports. -k test_turn_context. -k test_mcp. -k test_portable_bridge. -k test_agent_accounts. -k test_p2_consolidation. -v` 通过 219 项，因 Windows 无符号链接权限跳过 1 项。补入改权场景后，用 `git archive` 导出暂存树，将 `BYOH_PREVIOUS_SOURCE` 指向 `4ae74a9` 的独立归档，运行 `py -3.11 -B -W default -m unittest discover -s tests -k library_ -k test_campaign_library. -k test_helper -k test_previous_release. -k test_agent_download. -k test_mcp. -v`，62 项全过。归档内运行 `py -3.11 -B tests/library_browser.py`，经典 1280、V2 390、V3 360 三种 Chrome 视口全过。Ruff、`git diff --check`、`codegraph sync` 通过。未使用外部模型或正式数据库。

## 上一交接点 · 2026-12-18（战役资料库）

- **工作区**　在 `codex/scoped-helper-agent` 的 `2e5686c` 基础上开发，本轮将资料库与辅助 Agent 的两处修复一并提交到功能分支供审查。原有部署记录和 HTTPS 测试改动另留本地，未部署或打开正式数据库。入口和容量见[使用说明](README.md#战役资料库)，管理接口见[前端合约](docs/frontend-api.md#library)，主持查阅见[桥接说明](bridge/README.md#战役资料库)。发布时先备份，SQLite v4 → v5 自动迁移后旧程序需恢复旧库。已有 AI 需更新常驻桥接及配套客户端。
- **实现与复核**　`library_ingest.py` 校验文件和 ZIP，仅内存解码。`campaign_library.py`、`storage.py`、`server.py` 与 `room.py` 按房间、席位、文件、任务及版本授权，`web/library.js`、`web/library.css` 共用三版界面。独立审查覆盖上传、迁移和桥接。按复核修正中文跳读、空闲与冻结时的摘录、查询夹带动作及资料更新导致的任务失效。`scheduler.py` 为尚未执行操作的主持任务换发 ID，已有动作时拒绝本次修改以防重放。未改旧模组存储，不把新资料库权限附加给个人辅助凭证。
- **AI 验收**　`bridge/client.py`、`bridge/turn_context.py`、`bridge/wake_transports.py` 和 `bridge/dsh.py` 接通只读查询续轮，`bridge/portable.py`、`bridge/agent_setup.py` 与 `integrations/mcp_stdio.py` 支持大厅直接查阅。回环站点实测下载包的 MCP 搜索、CLI 跳到 18000 字处及换房失效。本地模拟 HTTP 模型完成搜索、读取 24000 字后的线索、最终发言，查询轮未执行夹带的发言。201 份资料测试可搜到首轮目录外的内容。无外部模型推理或真实 QQ 验收。
- **Python**　用 `git archive 2e5686c` 的临时导出作为 `BYOH_PREVIOUS_SOURCE`，执行 `PYTHONUTF8=1 py -3.11 -B -W default -m unittest discover -s tests -v`，752 项中 744 通过、8 跳过、0 失败（两项符号链接，Linux 沙箱、POSIX 环境变量与 FIFO 各一项，外部 QQ 工程三项）。全量启动后补充两项测试和快照过滤等收尾改动。最终执行 `PYTHONUTF8=1 py -3.11 -B -W default -m unittest discover -s tests -k test_campaign_library. -k test_library_ingest. -k test_library_bridge. -k test_bridge_live.LiveBridgeTests.test_library_ -k test_library_live_mcp -k test_agent_download. -k test_storage_upgrade.`，3.11 和同参数 3.14 各 41/41，均无跳过。3.14 首次缺 h11，临时 PYTHONPATH 引入本机纯 Python h11 0.16.0 后通过，未改系统环境。
- **Chrome 与打包**　`PYTHONUTF8=1 py -3.11 -B tests/<脚本>.py` 分别执行 `library_browser`、`browser_acceptance`、`v2_browser_acceptance`、`v3_browser_acceptance`、`frontend_render_acceptance`，5 组通过、0 跳过。资料库最终版另验经典 1280、V2 390、V3 360 三种桌面 Chrome 视口，3/3 通过，含越界 ZIP 原子拒绝、同名异目录、HTML 纯文本、删除和封存后关窗。按 Docker 清单组装独立目录并解压 Colab 包，两者的 Agent / 辅助客户端共 4 个包 CRC 通过，均能运行 Agent 的 `library --help`，未构建实际镜像或运行云端。Ruff、4 份 JS 的 Node 模块语法检查、`git diff --check` 与 `codegraph sync` 通过。

## 上一交接点 · 2026-12-18（我的 AI · 辅助 Agent）

- **审查修复**　基于 `2e5686c`，本地 `helpers.py` 与 `tests/test_helpers.py` 修复 AI 资料交集丢失队友公开血量、NPC 卡片及发言携带头像的问题，保留本人视图。新增两项测试先复现再通过，独立复核未发现阻塞项。执行 `PYTHONUTF8=1 py -3.11 -B -W default -m unittest discover -s tests -k test_helper -k test_media. -k test_game. -k test_turn_context. -k test_module_save_from_file_and_show`，75 通过、0 跳过。`py -3.11 -B tests/helpers_browser.py` 三版 Chrome 3/3 通过。`py -3.11 -m ruff check helpers.py tests/test_helpers.py`、`git diff --check`、`codegraph sync` 通过。两处修复随战役资料库一并提交，未部署。
- **模组读取核查**　未改模组机制。临时站点用人类 CLI 分别导入主线、王国、教会、地理四个 Markdown 文件。每份 400 字时默认领单能读完全部。每份 6000 个汉字时，KP 和获授 modules 的副主持桥接收全，PL 收到空列表。默认 MCP 和 Codex/DSH 提示构造分别保留 1200、1200、152、0 字，MCP detail 保留 4000、2976、720、156 字，QQ 公开投影不带模组。以上为两组本地入参检查，不含模型推理。参见 `room.py`、`bridge/turn_context.py` 和 `bridge/wake_transports.py`。
- **范围**　`web/agents.js` 与三版入口共用 `web/helpers.js`、`web/helpers.css`。按房间授权本人及当前派入的自有 AI 各自可读的资料，AI 视图以双方实时可见范围为限。操作独立勾选。辅助端不占席，以本人人类席位发言、掷骰或结束自己的行动。见[使用说明](README.md#让辅助-agent-替我操作)、[授权接口](docs/frontend-api.md#helpers)和[命令说明](docs/cli.md#辅助-agent-客户端)。
- **实现与升级**　`helpers.py`、`server.py`、`admin.py`、`storage.py` 和 `loreport_cli/helper.py`。SQLite v3 → v4 新增授权表和离席清理触发器，部署前应备份。10 分钟一次性码，独立凭证 30 天有效。退出网页不撤权。独立审查后修正迷雾坐标、公开状态交集和配对码时钟偏差。已同步 Docker 与 Colab 清单。本轮只推送功能分支供审查，未部署，未触碰运行库。
- **全量回归**　中途执行 `py -3.11 -B -W default -m unittest discover -s tests -v`，722 项中 710 通过、9 跳过、3 项 Windows 子进程输出解码报错。用 `PYTHONUTF8=1` 和同一命令分别加 `-k local_preview_cancel -k invalid_master_does`（2/2）及 `-k test_helper -k single_tool_real_stdio_source -k test_agent_download`（17/17，含最终版 15 项辅助测试），均无跳过，3 项报错均已通过。另用 `git archive 116e3f8` 的临时导出设置 `BYOH_PREVIOUS_SOURCE`，`py -3.11 -B -m unittest discover -s tests -p test_previous_release.py` 通过 1/1。其余 8 项跳过涉及两项符号链接、Linux 沙箱、POSIX 特殊文件与环境变量、三项外部 QQ 工程。最终补测覆盖新增的图片访问与下载、迷雾、代演保护和封存。
- **Chrome 与打包**　`py -3.11 -B tests/<脚本>.py` 分别运行 `helpers_browser`、`lobby_agents_browser` 和 `hosts_browser`，3 组通过、0 跳过。新流程在经典版 1240、V2 390、V3 360 像素宽度下验证授权、摘要、配对、改权与撤销。临时站点下载的独立客户端已真实代发并读取图片，未调用外部模型。按 Dockerfile 和 .dockerignore 在空目录核对导入与两个下载包 CRC（21 项和 5 项），Colab 源码包解压后导入打包通过，未实建镜像。通过 `py -3.11 -m ruff check`、两份 JS 的 `node --input-type=module --check`、`git diff --check` 和 `codegraph sync`。

## 上一交接点 · 2026-12-16（PR #16 聊天图片、头像与团桌背景）

[PR #16](https://github.com/hedanbaomi/loreport/pull/16) 对应 [#15](https://github.com/hedanbaomi/loreport/issues/15)，审查基线 `5966848`，原提交 `bb6d5a1`。玩家操作见 [README](README.md#发图换头像和设置背景)，接口见[前端合约](docs/frontend-api.md#图片上传与读取)，看图范围和升级步骤见[桥接说明](bridge/README.md#聊天图片)。本轮范围止于仓库合并，未更新公网服务。

- **升级与打包**　`storage.py` 在单个事务中将旧库升级到 v3，新增媒体存储并根据原有游戏数据重建 NPC 摘要。部署前备份 SQLite，旧程序不得直接读取 v3。`Dockerfile` 和 `.dockerignore` 同时收录服务端 `media.py` 与下载包依赖的 `bridge/media.py`。本机 Docker 引擎不可用，按两份清单在空目录运行 `server.py --help`、`agent_download()`、ZIP CRC 和 `python -I -B client.pyz --help` 均通过，包内 21 项。尚未实建容器。
- **发图与身份**　`web/media-shared.js`、`web/media-ui.js`、`web/room.js` 与 `web/v2/js/timeline.js` 共用的队列保留频道草稿与重试 ID，删除预览会释放未绑定附件。三端按当前战斗代理显示实际身份。`room.py`、`game.py` 和 `media.py` 修正隐藏 NPC、同名身份、联动改图、审批删卡与已打开房间头像刷新的处理。`loreport_cli/rooms.py` 在上传前检查整组文件。头像和桌面背景不作为模型输入。
- **Agent**　`bridge/client.py`、`bridge/portable.py`、`bridge/dsh.py`、`bridge/wake_transports.py` 与 `integrations/mcp_stdio.py` 补齐续轮看图、回查权限、失败提示和旧设备升级。常驻桥接和配套 MCP 或 CLI 应使用同一版安装包。旧版文字仍能回复，遇图片会提示升级。QQ 共享会话仅支持文字。
- **真实接单**　回环站点下载的常驻桥接和 MCP 使用新旧版本交叉测试，4 组均通过。原目录升级另测 1 组通过，未清空已完成任务，回查不带旧提示。用同一套新版程序经 MCP 返回随机图像块，由审查会话识别颜色、形状与数量，在线双图、离线发图后重连追问、相隔 14 条消息后回查共 3 组、4 张全对，3 次回复写入临时房间。未额外调用外部付费模型，其他宿主的回归结果不等同于逐一实机验收。
- **Python 回归**　对修复提交 `89aecb8`（代码树 `7d131f5`） 执行 `py -3.11 -B -W default -m unittest discover -s tests -v` 及相同参数的 `py -3.14`，设置 `BYOH_PREVIOUS_SOURCE` 为 `5966848` 的独立导出目录。两个版本各 710 项，702 通过、8 跳过、0 失败。跳过项为 2 个符号链接用例、Linux 沙箱、POSIX 文件和环境变量用例各 1 个、外部 QQ 工程用例 3 个。真实旧库与旧下载包升级测试均通过。更新接入文档后设 `PYTHONPATH` 包含 `tests` 及项目依赖，执行 `py -3.11 -B -W default -m unittest -v test_agent_download test_bridge_https test_audit_bridge.Pillar5ProxyCodexDSHResetAndDiagnosticsTests.test_portable_wake_error_vault_fallback_hint_and_setup_doc`，4 通过，0 跳过。
- **浏览器与静态检查**　`py -3.11 -B -W default tests/<脚本>.py` 在临时站点运行 `media_composer_browser`、`media_features_browser`、`browser_acceptance`、`v2_browser_acceptance`、`v3_browser_acceptance`、`frontend_render_acceptance`、`agent_onboarding_browser`、`hosts_browser`、`lobby_agents_browser`、`admin_browser_acceptance`、`seat_map_review_acceptance`、`rules_review_acceptance`、`v2_review_acceptance`、`persona_browser`、`personal_cards_browser`、`vault_editor_browser`，16 组通过，0 跳过。其中输入区 17 个场景全部通过，另用 `--screenshots` 核对 5 张桌面截图。手机使用 Chrome 视口模拟。`node --test integrations/deepseek_qq/host.test.mjs` 24 通过，0 跳过。34 个 Python 文件通过 Ruff 与语法检查，21 个 JS/MJS 文件通过 `node --input-type=module --check`。

## 相关修复 · 2026-12-16（个人角色卡编辑器滚轮修复）

- **复现**　经典版、V2 和 V3 均可复现。进入 `#cards` 新建角色卡，在 D&D 规则下填写一个尚未添加的数值。Chrome 中向下滚动后，底部「个人车卡草稿笔记」仍然不可见。聚焦数字框再滚轮还会改变数值。
- **修复**　`web/character-vault-ui.js` 把滚动交给独立的 `.vault-dialog-body`，保留内部 `fieldset` 在保存、解析时整体禁用输入的能力。`web/character-vault.css` 限制滚动传递，隐藏编辑器数字框的 Chromium 微调按钮，保留输入焦点和键盘方向键调值。带入对话框仍使用原来的内容结构。
- **验证**　`tests/vault_editor_browser.py` 用 `page.mouse.wheel` 先复现底部内容不可见，再验证滚轮上下移动、数字框焦点、属性值和方向键。用 `py -3.11 -B -W default tests/<脚本>.py` 逐一运行 `vault_editor_browser`、`personal_cards_browser`、`browser_acceptance`、`v2_browser_acceptance`、`v3_browser_acceptance`，5 组通过，0 跳过。临时站点的既有长卡另测 320×590、390×844、1366×768、1707×932 四档视口，三版共 12 组通过，0 跳过。V3 复现视口滚动位移从 0 变为 279 像素，输入的 20 保持不变。通过 `node --input-type=module --check < web/character-vault-ui.js`、`ruff check tests/vault_editor_browser.py`、`git diff --check`。

## 上一交接点 · 2026-12-16（PR #14 提前车卡与个人角色卡库）

[PR #14](https://github.com/hedanbaomi/loreport/pull/14) 对应 [#13](https://github.com/hedanbaomi/loreport/issues/13)。基于 `985c7a7`，审查起点为 `b9da793`。三版大厅的「我的角色卡」共用 `#cards` 入口，可以在加入战役前保存草稿。带入操作创建战役独立副本，详见 [使用说明](README.md) 和 [预检与确认](docs/frontend-api.md#从个人卡库带入)。

- **存储与发布**　`storage.py` 将数据库从 v1 升至 v2，新增 `character_cards`、`character_card_creations`。旧程序不能直接打开 v2。升级前备份数据库，恢复旧快照前先保全升级后的写入。`Dockerfile` 和 `.dockerignore` 均需包含 `character_library.py`。已在构建时以运行身份检查 `python -B server.py --help`。
- **重试与审核**　`character_library.py` 让复制请求在源卡改名或删除后仍可按原请求重试。`admin.py` 在删除账号前复核卡片 ID 与版本，预览只给数量。`room.py`、`game.py` 处理退席、带入、撤回与批量审核，复核席位、规则、审核要求和原卡摘要。覆盖后旧卡的待审修改转到申请记录，作者仍可查看原文。CLI 同步了带入、撤回和覆盖确认，详见 [CLI 手册](docs/cli.md)。
- **编辑与切换**　`web/character-vault-ui.js`、`web/character-vault.js` 与三端路由共同保护未保存内容，拦截无效数值，处理在途提交、切换账号和浏览器后退。卡库仅供所属账号访问，个人卡的原始文本不随带入进入房间。
- **自动化**　Windows 使用 h11 0.16.0、Pillow 13.0.0，`BYOH_PREVIOUS_SOURCE` 指向 `git archive 985c7a7` 解出的旧源码。运行 `py -3.11 -B -W default -m unittest discover -s tests -v` 和同命令的 `-3.14` 版，两版各 654 项，646 通过、8 跳过、0 失败，包含旧库与旧桥接升级。跳过项为符号链接、POSIX、Linux 沙箱和未配置外部原生 QQ Bridge 的用例。改动过的 Python 文件通过 `ruff check`，JavaScript 通过 `node --input-type=module --check`，`git diff --check` 通过。
- **浏览器**　逐一运行 `py -3.11 -B -W default tests/<脚本>.py`，14 组 Chrome 脚本通过，0 跳过。新增 `personal_cards_browser` 和 `vault_editor_browser`，其余为 `browser_acceptance`、`frontend_render_acceptance`、`v2_browser_acceptance`、`v2_review_acceptance`、`seat_map_review_acceptance`、`rules_review_acceptance`、`v3_browser_acceptance`、`agent_onboarding_browser`、`lobby_agents_browser`、`admin_browser_acceptance`、`hosts_browser`、`persona_browser`。个人卡流程涵盖 320、820、1440 像素宽度，验证三端共用、跨团隔离、审核与撤回。
- **发布前演练**　用 `git archive` 导出运行文件，`docker build` 后在无外网、只读根文件系统的 `docker run --rm` 容器中验证注册登录、提前车卡、带入和重复提交、AI 配对及双频道回执。另用 SQLite 在线备份生成隔离副本，升级并重新打开，逐表核对全部旧行和两个新空表，通过 `PRAGMA integrity_check` 与 `PRAGMA foreign_key_check`。此处记录合并前验收，正式切换结果另记在部署记录中。

## 上一交接点 · 2026-12-14（#10 会话内等候与 #11 删除账号，含 PR #12 审查修复）

本轮从已合并 PR #9 的 `main`（`d54f9a4`）创建 `codex/antigravity-wait-admin-delete`，以同一份 [PR #12](https://github.com/hedanbaomi/loreport/pull/12) 向 `main` 提交 [#10](https://github.com/hedanbaomi/loreport/issues/10) 和 [#11](https://github.com/hedanbaomi/loreport/issues/11) 的改动及后续审查修复。未部署，未操作现有站点的真实账号。

- **Antigravity**　`web/agents.js` 统一三端首次接入、重连、复用和「配置点名唤醒」的复制要求。官方会话检查待办，复用已有等待，超时或排队后继续，只按原任务键回复。无法持续等待时明确告知用户。桥接在线、当前会话等候、关闭会话后能否启动分开说明。`bridge/device.py`、`web/agent-setup.md`、`bridge/README.md` 同步说明。保留默认公共闲聊策略。
- **账号管理**　`web/admin.js`、`web/admin.css` 和 `admin.py` 共用删除预览、交接与提交校验。通过 `delete 账号名 --preview` 查看，交接房主仅允许选择已有真人主持。输入账号全名后按原 ID 及最新影响范围复核。新登录、新配对或归属变化要求重新确认。`storage.py` 的 `existing_only` 避免预览建库或迁移旧库。操作说明见 [README](README.md#删除账号)，接口见 [前端手册](docs/frontend-api.md#admin)。
- **删除事务**　`agent_accounts.py` 先解除自有 AI 的绑定，避免退回大厅时重建席位。`room.py` 交还代管的旧 AI，更新控制代次，按历史事件 ID 保留私聊原有受众。保留共享房间、已归档角色和素材。撤销目标授权后刷新房间名单，避免改动其他 AI 在途回合的权限版本。`room_runtime.py` 在提交后清理内存，`server.py` 唤醒相关的网页和桥接长轮询。本机命令由独立进程提交，旧授权从提交起即无法通过校验，已挂起的轮询可能等到原超时才返回。

**PR #12 复审后的凭证换发修复（基于 `bf4425d`）**

- 旧式 AI 通过 `seat.key` 换发凭证或兑换 `seat.pair` 配对码后，同一管理员重试已成功的 `bridge.control_result` 和终端 `bridge.reply` 曾收到 403。`room.rotate_credential` 现在通过 `_can_view_private` 核对席位、管理员及 `agentEpoch`。`room_runtime.py` 在事务中仅保留仍可见的有效回执，沿用原签名和到期时间。旧租约失效，在线状态和健康信息仍清理。交接、退席和重置仍完整清理。详见[桥接约定](bridge/README.md#服务端接口约定)。
- 管理员删除账号的判断保持原样。临时站点上，大厅 AI 和旧式 AI 分别停发心跳 47 秒，租约和房主等既有条件仍满足。两种情况下管理员均可按原预览删除最后一名真人主持，房主可接任，AI 可重连。
- Windows 临时 SQLite 和回环 HTTP 下，`py -3.11 -B -W default -m unittest tests.test_runtime_privacy tests.test_runtime_handover tests.test_account_deletion tests.test_admin tests.test_move_mentions -v` 通过 54/54。新增用例覆盖两种换发方式、修改参数被拒、跨代次隔离、回滚和原到期时间。连续换发后并发重试 8/8 返回原结果，私有记录数不变。A 交给 B 再交还 A 后，两项旧请求均被拒绝，新终端任务可复用旧操作 ID。
- 在 Python 3.11.9、3.14.7 下运行 `python -B -W default -m unittest discover -s tests -v`，`BYOH_PREVIOUS_SOURCE` 指向 `git archive d54f9a4` 的临时导出。每版 633 项，625 通过、8 跳过、0 失败。跳过原生 QQ 3 项、符号链接权限 2 项、Linux 沙盒和 POSIX 差异 3 项。长轮询用例均通过，保留 1 秒阈值。
- `py -3.11 -B -W default tests/agent_onboarding_browser.py` 通过 Chrome 配对验收 1/1。PR 涉及的 15 份 Python 文件通过 Ruff，`node --check` 检查了 `web/agents.js` 与 `web/admin.js`，`git diff --check` 通过。已执行 `codegraph sync`。本次未重跑官方 Antigravity App。

**PR #12 前次审查修复（`420ff1d`、`8e47561`、`9444090`）**

- **运行态席位隔离**（`room_runtime.py`、`room.py`、`agent_accounts.py`）　新增 `RoomRuntime._clear_seats` 与事务内只写方法 `RuntimeTransaction.clear_seat(rid, sid)`，提交时优先清除该席位的 `_presence`、`_seat_health`、`_receipts` 和 `_agent_moves`（回滚丢弃、保留同事务后续写入，且不清空 `_records` 以维持原主移交前经 `agentEpoch` 标为 `cancelled` 的终态记录）。在 `room._handover_legacy`（后台删除与 `seat.update(admin=...)` 移交）、`room.rotate_credential`（跨进程本机命令删除后经 `seat.key` 或 `seat.pair` + `/api/bridge/redeem` 直接重连）、`room.Commands._remove_seat`、`agent_accounts._pause_seat`（跨进程删除后大厅认领、大厅 AI 退至 `standby` 及 `reset_seat`）及 `agent_accounts.enter(..., resetMemory=True)` 调用 `clear_seat`；`room.project` 在 `handover` 与 `standby` 均屏蔽 `rt_health`。
- **删除保底与过期会话过滤**（`admin.py`）　新增 `_valid_ai_host` 与 `server.py` 对齐租约校验（大厅 AI 须为 `agent_lease` 且通过 `agent_accounts.valid_lease`，旧 AI 须为 `lease`，并核验 `kind="ai"`、`scheduler.accepts_jobs`、所属与代管账号可用及未过期）。新增 `_active_owner`，`_room_impact` 仅在非删除房主、房间未战役归档且未站点归档、且剩余房主为房内可用真人席位时才把有效 AI KP 计入 `remaining_host`（可用真人 KP 不受限）。`_deletion_preview` 统计 `grants` 时对 `sessions` 过滤 `expires > int(time.time())`，避免其他用户登录或注册清理过期会话导致误报 409，`_delete_user` 仍全量清理目标账号的所有 `sessions`。
- **超时离线重检值守提示**（`web/agents.js`）　将 `antigravityWait` 及抽出的 `antigravityAutoWait` 前移至 `hostSessionInstructions` 之前，消除前置 `const` 引用。离线超 90 秒重检（`recheck`）且宿主为 `auto` 时，在「若原连接可用，停止配对流程，不使用下方配对码。」与配对码之间补入 `antigravityAutoWait`；`<90s` 无码重检复用同一常量；`antigravity` 保持单份值守说明，首次配对与点「生成新配对码」后的 `auto` 不附加 `--wait 30`。

**审查修复后复测（Python 3.11，基于 `9444090`）**

- 静态检查：`git diff --check main...HEAD`、`node --check web/agents.js`、`node --check web/admin.js` 与 `py -3.11 -m ruff check`（`main...HEAD` 全部 14 个变更 Python 文件）均通过。
- 目标单元与浏览器回归：`PYTHONUTF8=1 py -3.11 -B -W default -m unittest tests.test_runtime_handover tests.test_account_deletion tests.test_admin -v` 31/31 通过（含新增 `tests/test_runtime_handover.py` 5 项、`tests/test_account_deletion.py` 增补 4 项至 17 项、`tests/test_admin.py` 9 项）。Chrome 验收 `tests/hosts_browser.py`（补齐单份计数与离线超 90 秒三端 `recheck` 断言）与 `tests/admin_browser_acceptance.py` 2/2 通过。
- 全量发现测试（共 631 项，较 `52ab126` 增加 9 项）：两次执行 `PYTHONUTF8=1 py -3.11 -B -W default -m unittest discover -s tests` 均仅 1 项失败（其余 619 通过、11 项按 Windows 环境跳过），唯一失败为既有 Windows `< 1.0s` 响应计时抖动（`test_p2_consolidation.P2LiveConsolidationTests.test_lock_free_responsiveness_during_20s_long_poll`）。该用例单独复跑 3/3 通过，整份 `tests/test_p2_consolidation.py` 24/24 通过，`test_account_deletion` + `test_move_mentions` + `test_p2_consolidation` 联合 57/57 通过，发现序列前 27 个模块（含 `test_p2_consolidation`）连续执行 0 失败。本轮未重跑 Python 3.14、其余 10 套 Chrome 验收与官方 Antigravity App 实机验收（沿用下方 `52ab126` 记录）。

**基线隔离验收（`52ab126`）**　Windows，临时 SQLite 和本机回环站点，依赖为 Pillow 13.0.0 与 h11 0.16.0。`PYTHONUTF8=1`，`BYOH_PREVIOUS_SOURCE` 指向 `git archive d54f9a4` 的干净导出。

- `python -B -W default -m unittest discover -s tests -v` 在 Python 3.11.9、3.14.7 各 622 项，614 通过、8 跳过、0 失败。跳过原生 QQ 3 项、Windows 符号链接权限 2 项、Linux 沙盒、POSIX 特殊文件和大小写敏感环境变量各 1 项。临时 HTTPS 代理收尾的断连日志在基线和当前版都可见，两版单跑 `test_bridge_https.py` 各 2/2 通过。
- `tests/test_account_deletion.py` 13 项覆盖跨房同名 AI、旧授权、并发重复提交、同名重注册、交接与最后管理员限制、私聊、回滚、重启和本机命令。`tests/test_async_server.py` 验证提交后唤醒。`tests/test_portable_bridge.py` 在真实下载的两个桥接进程间验证删除时另一方仍能按领取的键回帖，本地记忆仍在。另在临时库用真实终端运行 `py -3.11 -B -m admin --db TEMP_DB delete 测试账号`，名字不符、回车取消和正确输入 3/3 符合预期。
- `tests/test_device.py` 覆盖复用与分频道二次点名。单独把首次等待延长为 30 秒，30.34 秒后返回 `waiting:true`，随后场内、场外各发表一次，重复提交被拒。另测等待中停止与撤权，均在 1 秒内退出。两版 `server.agent_download()` 的清单 SHA-256、20 项 ZIP CRC 和 18 份源文件一致。变更 Python 通过 Ruff，两个 JS 模块通过 Node 语法检查。
- 按 `AGENT.md` 使用 `py -3.11 -B -W default tests/脚本名.py` 运行 Chrome 验收，12/12 通过。`tests/hosts_browser.py` 核对三版实际复制内容，`tests/admin_browser_acceptance.py` 还覆盖取消、迟到的预览响应、交接、409 重确认和审计。另检查桌面、320 和 360 像素宽度下的删除对话框。已执行 `codegraph sync`、`git diff --check`。
- [官方 Antigravity App 验收](evidence/antigravity-2026-12-14.md)使用真实会话和已配对的合成席位。本机客户端未加载工作区 MCP 配置。经授权临时注册测试 MCP 后，新会话只收到一次值守要求，空等 30 秒后自行续等。前两轮点名在各自频道各发表 1 条。重复粘贴后再点名也只发表 1 条。停止指令进入队列时用 Send now 送达，已确认停止。全局配置恢复后内容校验与原值一致，临时服务和目录已清理。首次配对由隔离测试程序完成，未在官方会话执行从零安装或 CLI 路径。

## 上一交接点 · 2026-12-13（PR #9 审查修复与回归）

逐项核对了 [PR #9 对 `921cefe` 的审查](https://github.com/hedanbaomi/loreport/pull/9#issuecomment-7671967746)。修复了能够影响安装、配对、切换模型和派入后点名的情况。公共闲聊默认主动发言保持原样。本轮未部署。

- **宿主识别与预检**　`bridge/agent_setup.py`、`dsh.py`、`wake_transports.py` 先解析可信本机根目录，支持 Windows 目录联接和符号链接，继续检查根目录以下的文件。保留 `[1m]` 等模型后缀。独立 DSH 等待本轮缓存，在配对前复核模型，重复预检只替换空闲等待进程。指定游戏会话但没有默认路由时，按该会话的实际模型选择提供方。收紧环境变量名和范围，区分托管凭据和环境变量。
- **重试与切换**　`bridge/wake.py`、`portable.py` 同步检查监听状态和任务记录。重启后、重试中或仍在等待提交回执时禁止切换。已撤回或过期的记录在复核后释放。任务已提交时不重复推理。重试状态和提示一次写入。
- **换桌与私聊**　`room.py`、`room_runtime.py`、`scheduler.py` 防止旧点名挤占新消息的回复次数。降为旁观者时立即取消失去发言权的点名，保留仍可发送的场外点名。`thread.create` 的首条私聊与 `chat.send` 共用点名回执。`web/agents.js`、`web/v2/js/room.js`、`web/v3/companions.js` 同步修正配对状态、主人格卡空白输入及非回环 HTTP 的提示。
- **使用说明**　`README.md`、`bridge/README.md`、`web/agent-setup.md` 补齐会话参数、工作区匹配、缓存时效、回执与退出码。`docs/frontend-api.md`、`AGENT.md` 更新三端入口及对应约定。

**本机验收**　Windows 临时依赖环境，设置 `PYTHONUTF8=1` 和 `BYOH_PREVIOUS_SOURCE` 指向 `d6c9ede` 的干净导出。所有站点、用户和游戏数据均为隔离测试数据。

- `python -B -W default -m unittest discover -s tests -v` 在 Python 3.11.9 和 3.14.7 各运行 606 项，598 通过、8 跳过、0 失败。跳过的是原生 QQ 3 项、符号链接权限 2 项、Linux 沙盒、POSIX 特殊文件和大小写敏感环境变量各 1 项。WSL 下另跑 `tests/test_codex_routes.py`，9/9 通过。
- 全量回归后将重试提示和状态合为一次写入，追加断言确认写入次数由 2 降为 1。将 `tests` 加入 `PYTHONPATH`，两版 Python 运行 `python -B -W default -m unittest test_wake_listener test_p2_consolidation test_dsh test_wake_transports test_session_model test_codex_routes -v` 各 126 项，125 通过、1 项 POSIX 环境变量测试跳过、0 失败。已执行 `codegraph sync` 和 `git diff --check`。
- 按 `AGENT.md` 用 `py -3.11 -B -W default tests/脚本名.py` 运行 12 套 Chrome 验收，12/12 通过。测试页使用隔离剪贴板。`node --test integrations/deepseek_qq/host.test.mjs` 22/22 通过。11 份 JS 通过 `node --check`，变更的 Python 通过 `ruff check`。两版 `server.agent_download()` 生成的安装包均通过清单 SHA-256、20 项 ZIP CRC 与 18 份源文件比对。
- `py -3.11 -B -W default tests/codex_session_probe.py --entry CODEX_EXE` 在真实 CLI 线程中完成 5/5 次点名。`py -3.11 -B -W default tests/dsh_readonly_probe.py --entry DSH_ENTRY --scratch-root SCRATCH_DIR` 使用官方 DSH 0.2.2-rc.5，覆盖约 5 秒的延迟写入、无默认路由的已有会话、凭据选择、模型回显与恢复及 3 项资料读取。两个宿主均连接本机模拟服务，未使用付费模型，未实测真人 DSH Web 粘贴、原生 QQ 或真人冷启动。

## 上一交接点 · 2026-12-13（接入时沿用粘贴会话的模型）

基于 `main` 的 `2264ea2`，分支 `codex/onboarding-session-model` 包含下方 13 项接入修复及本轮模型选择改动。目标分支为 `main`，尚未合并或部署。临时验收目录已清理。公共闲聊继续允许默认主动发言。

- 经典版、V2、V3 通过 `web/agents.js` 生成接入与配置点名唤醒的文字。按 `web/agent-setup.md` 在收到文字的会话执行 `detect`。Codex 和独立 DSH 预检、配对及配置唤醒均带 `--from-current-session`，缺少可靠选择时保留配对码。仅恢复连接或管理主人格卡时不改变模型。
- `bridge/agent_setup.py`、`wake_transports.py`、`dsh.py` 只按当前线程或当前会话选择模型和提供方，显式指定优先。Codex 保留配置目录，独立 DSH 使用近期会话缓存并复用同一会话已通过的五分钟预检。游戏回合不复用安装对话。模型来源和选择只在本机回执中查看。
- `bridge/wake.py`、`portable.py`、`device.py` 对已固定模型的内置监听支持空闲时同宿主、同配置和同提供方的模型切换。设备管理通道复核实例和配置，忙碌或验证失败时保留原监听。外部独立监听和旧进程不能直接切换。安全恢复沿用最后一次保存的选择。
- 全量回归发现 `loreport_cli/cli.py` 把以连字符开头的合法邀请码当作选项。已修复并在 `tests/test_cli.py` 用临时站点验证 `-`、`--`、`-h` 三种前缀。

**本机验收**　[复现步骤、五次点名记录与适用范围](evidence/onboarding-2026-12-13/session-model.md)

- Windows 上以临时依赖目录运行 `python -W default -B -m unittest discover -s tests -v`，设置 `PYTHONUTF8=1` 和 `BYOH_PREVIOUS_SOURCE` 指向 `d6c9ede` 的干净导出。Python 3.11.9、3.14.7 各 582 项，575 通过、7 跳过、0 失败。跳过范围为 3 项原生 QQ 测试和 4 项平台或文件权限条件。含 `tests/test_session_model.py` 的 10 项和 `tests/test_p2_consolidation.py` 的两项在线切换验证。
- `py -3.11 -B -W default tests/codex_session_probe.py --entry CODEX_EXE` 使用 Codex CLI 0.177.3、两条真实 CLI 线程和模拟 Responses 服务。5 次点名对应 5 条已发表回复，覆盖换桌、DPAPI 恢复、忙碌保护与原进程切换。
- `py -3.11 -B -W default tests/dsh_readonly_probe.py --entry DSH_ENTRY --scratch-root SCRATCH_DIR` 使用官方 rc.5 的真实缓存、模拟内置终端标识和本机 HTTPS。默认、显式、会话三种模型选择及 3 项读档场景通过。未使用真实付费模型，未实测真人 DSH Web 粘贴、原生 QQ 或跨平台冷启动。
- 隔离剪贴板运行 `tests/hosts_browser.py`、`lobby_agents_browser.py`、`persona_browser.py`、`agent_onboarding_browser.py`，Chrome 4/4 通过。11 份 JS 通过 `node --check`，变更的 Python 通过 Ruff。两版安装包各 20 项 CRC、18 份来源比对及清单 SHA-256 通过。已执行 `codegraph sync`、`git diff --check`。

## 上一交接点 · 2026-12-13（接入和换桌修复，本地验收完成）

基于 `main` 的 `2264ea2`。按用户确认，原检查的 04 是预期行为，保留公共闲聊主动发言。其余 13 项已在工作区修改，未提交、推送或部署。[逐项复测与适用条件](evidence/onboarding-2026-12-13/verification.md)

- `web/agents.js`、经典版及 V2/V3 房间组件区分首连、恢复和主人格卡管理，提示同站邀请、非回环 HTTP 和旧席位限制。浏览器按服务端日期与单调时钟判断配对期限。站点指南下载器让回环直连，以 UTF-8 输出路径。
- `bridge/agent_setup.py`、`device.py`、`portable.py`、`persona.py` 支持 `detect`、`locate`、下载包 `room` 和 Windows 粘贴路径。`wake_transports.py` 继承已选 Codex 模型。`dsh.py` 只向 ACP 提供所选路由显式引用的提供方 `*_API_KEY`，其他别名需 DSH 托管凭据。已有设备另加依赖当前环境的监听时使用本次预检环境，不通过 IPC 传递凭据值。`loreport_cli/transport.py` 兼容新版 Windows 保留文件名检查。
- `agent_accounts.py`、`room.py`、`room_runtime.py`、`scheduler.py` 为在线设备换房后首条显式点名提供最多 45 秒的进程内暂存。租约生效后按事件版本和实际权限复核。连续换房不续期，旧桌任务不跟随，私聊等待期间访问版本变化会取消。修复前 6 次即时点名均无任务，修复后同条件 6 次均领单并回帖。

**验收**　隔离虚拟环境运行 `python -W default -B -m unittest discover -s tests -v`，使用 `PYTHONUTF8=1` 和 `BYOH_PREVIOUS_SOURCE` 指向 `d6c9ede` 的干净导出。3.11.9、3.14.7 各 569 项，562 通过、7 项按平台或原生 QQ 条件跳过、0 失败。含 `test_move_mentions.py` 的 12 项。两版站点包均通过 SHA-256 和 20 项 ZIP CRC，18 份来源文件逐字节一致。

- `py -3.11 -B -W default` 通过 12/12 套 Chrome 验收，使用测试页隔离剪贴板。补充实际换房点名与场外侧栏提示后重跑 `agent_onboarding_browser`、`v2_browser_acceptance`，2/2 通过。真实 Codex CLI 0.177.3 对本机模拟服务，从浏览器默认复制文字到目标桌同席位同频道 1 条回复，核对 `published`。
- `tests/dsh_readonly_probe.py --entry DSH_ENTRY --scratch-root SCRATCH_DIR` 用官方 rc.5 和本机 HTTPS 验证目录枚举、缺少凭据提示、默认及显式模型回显与会话恢复，托管别名的 3 项读档场景通过。`node --test integrations/deepseek_qq/host.test.mjs` 22/22。11 份 JS 通过 `node --check`，Python 改动通过 Ruff，已运行 `codegraph sync` 和 `git diff --check`。
- 未接生产或付费模型，未实测真实手机、原生 QQ、异地 HTTPS、其他操作系统和安装宿主完全退出后的真人冷启动。上轮临时验收目录已清理。

## 上一交接点 · 2026-12-13（首次安装和 AI 接入体验检查，仅报告）

本地 `main` 为 `2264ea2`，已包含 PR #8。按用户要求先列问题，未改产品代码、测试及运行配置，未提交或部署。[验收记录](evidence/onboarding-2026-12-13/README.md)列出 6 项 P1、6 项 P2、2 项 P3 的复现条件和修复建议。均待处理，未获得实施授权。

- 隔离导出当前提交并用 Windows Python 3.14.7 安装依赖。实际站点包、临时 SQLite 和 Chrome 实测发现，刚派入时立即点名 6/6 次未生成任务，在线后重试 6/6 次成功。另复现离线重连给出人格卡文字、公共闲聊自动发言，以及本地代理影响回环下载。真实 Codex CLI 与独立 DSH 的配置问题见报告 01、02。
- `PYTHONUTF8=1`，新环境执行 `python -B -m unittest discover -s tests -v` 共 542 项，533 通过、8 跳过、1 失败。单跑 `-p test_cli.py -k bad_password` 在 3.14 因弃用警告混入 JSON 失败，3.11 通过。另设 `BYOH_PREVIOUS_SOURCE` 为 `d6c9ede` 导出目录，用 3.11 单跑 `test_previous_release.py`，1/1 通过。
- `node --test integrations/deepseek_qq/host.test.mjs` 22/22。用 `py -3.11 -B -W default` 运行现有 12 套 Chrome 脚本，测试页剪贴板隔离，12/12 通过。相同解释器运行 `tests/dsh_readonly_probe.py --entry DSH_ENTRY --scratch-root SCRATCH_DIR`，官方 rc.5 本机 HTTPS 模拟服务 3/3 通过。未使用真实外部模型或生产数据，未验收真实手机、原生 QQ 会话、跨机部署及真人冷启动。Docker 引擎不可用。

## 上一交接点 · 2026-12-12（全栈跑团体验缺陷修复、三轮复审与 PR #8 审查收口）

基于 `main`（`d6c9ede`）新建分支 `fix/gameplay-ux-audit` 并已开启 PR #8（未合并至 `main`、未部署）。共覆盖后端引擎与公网反代、AI 桥接与多宿主记忆投影、V3/V2/经典版三端前端与大厅 AI 管理，完成三轮独立复审、PR #8 审查意见全部修复及全量回归验收。

- **后端、公网反代与规则引擎**（`async_http.py`、`server.py`、`room.py`、`room_runtime.py`、`scheduler.py`、`game.py`、`scenes.py`、`agent_accounts.py`、`loreport_cli/context.py`、`Dockerfile`）　加固流式/分块请求体 413 截断与连接关闭、头/体超时与 EOF 感知、`X-Forwarded-For` 右向左可信反代校验、Cookie 解析与 `SameSite=Lax`、`_origin_matches_host` 及 `accessRevision` 精确缩窄；`/maps/` 按观察者与迷雾生成 `image_etag` 并使用 `Cache-Control: private, no-cache`。修复私聊历史 ACL 与 `_ai_online` 在线态判定；新增 `bridge.fail` 席位健康态上报、结构化 `ai.wake` 与频道校验、战斗 `resumeAfter`/`game.reaction` 完成信号/`game.review` 批量审批、`game.card_rename`/`game.card_delete`、`invite.rotate`、`room.leave`、`seat.remove`、`scene.fog_reset` 及 `POST /api/agents/<id>/reset-seat`；统一 CoC/D&D 掷骰与 `.st` 录卡解析，并在 `loreport_cli/context.py` 同步注册新操作。
- **AI 桥接、多宿主与记忆投影**（`bridge/*.py`、`integrations/mcp_stdio.py`、`integrations/deepseek_qq/host.mjs`、`web/agent-setup.md`）　补齐战斗状态、角色卡与待审变更（`game.requests.change`）及场景投影，保持私聊与场外隔离，约束 `resetMemory` 仅作用于首次新建记忆；补全 `bridge.fail` 失败回传、`wake.reason` 大厅诊断与 HTTP 代理回环直连/`CONNECT` TLS 隧道；Windows 下 `codex.cmd` 直接解析 `node.exe` 与入口脚本以消除 `cmd.exe` 命令注入风险；剥离模型 `<think>` 思考块及空可选字段，完善 DSH 与 `deepseek_qq` 失败回执及并发超时隔离。
- **V3 / V2 / 经典版前端、大厅 AI 与 5 项新操作 UI**（`web/v3/*`、`web/v2/*`、`web/room.js`、`web/game.js`、`web/scenes.js`、`web/app.js`、`web/agents.js`、`web/admin.js`）　恢复 V3/V2 CoC 战斗页签与自由骰式，提升 V3 浅色线索白板连线对比度，统一三端场景交互、IME 输入与弹窗关闭规则、音频/重连提示及审批摘要（支持 `st_batch`、`archive.remove`、`card_rename`、`card_delete` 及 NPC `public` 状态徽章与单按钮切换）；修复 `RoomPoller.poke()` 取消长轮询触发的 `AbortError` 误退房及三端退出房间时的在途长轮询 `403` 竞态。面向用户新增 5 项操作 UI（均带二次确认与在途防重）：① `invite.rotate`（V3/V2/经典版「重置邀请码」）；② `room.leave`（V2/V3 团务区与经典版顶栏「退出房间」）；③ `seat.remove`（V2/V3 与经典版席位管理「移出房间」）；④ `scene.fog_reset`（V2/V3 与经典版地图工具栏「重置迷雾」）；⑤ `POST /api/agents/<id>/reset-seat`（`web/agents.js` 大厅 AI 卡片「重置此桌记忆」）。

**三轮独立复审与收口**

1. **Swarm `visual-verifier` 对抗审计与 1440×900 视觉核验**（2 P1 + 2 P2 + 3 项加固/布局）：收紧 `deepseek_qq`（`public_only=True`）仅投影 `npc is False` 公开字段并移除地图 `tokens`/`marks` 与待审 `requests`，消除隐藏 NPC 与迷雾信息泄露；`reset-seat` 补全 `_site_archived`/`archived`/`_can_enter` 与席位归属校验；恢复跨团 `shared_persona.public_memories` 严格已核验公开事件原文比对（保留 `persona.growth` 与 `roomName`）；`bridge.fail` 拦截跨席位 `local-` 任务并防止过期失败覆盖在途任务或正常健康态；限制 Windows `_find_node_exe` 回退仅取非当前目录绝对路径 `node.exe`、`/maps/` 改 `private, no-cache`、修复 V3 左侧同桌栏 AI 状态单行折行。
2. **浏览器 DeepSeek Harness 独立审查**（2 P1 + 2 P2/环境项）：`scenes.image_etag()` 统一归一化内联 Base64 与持久化 `map:<sha>` 引用，验证 Cookie/Bearer 访问 `GET /maps/` 不递增 `revision` 且稳定命中 `304`；CoC 掷骰归一化 `1d100+0`/`d100-0` 保持百分骰分布；私密场景执行 `scene.fog_reset` 改为仅管理员可见审计事件；移除 `bridge/portable.py` `finally:` 中 `return`，消除 Python 3.14 `SyntaxWarning`。
3. **无上下文盲审（Blind Review）**（5 P1 + 6 P2 + 2 轻量项）：
   - *后端*：`game.card_delete`/`game.card_rename` 接入 `cardApproval` 待审流、`game.review` 审批与 `ledger` 审计（P1-1）；`_remove_seat` 清理场景可见性/棋子/探索/提案、角色卡分享与待审申请并通知战斗调度，叠加 `scenes.py` 陈旧席位兼容（P1-2）；`scheduler.fail_job` 与 `_clean` 补全带递归保护的 `handoff` 释放（P1-3）；线性分词重写 `_parse_st` 支持连字符技能名与紧凑负值并消除 4KB 畸形输入回溯（P1-4）；D&D 非 d20 伤害表达式叠加显式 `modifier`（P1-5）；`game.project()` 补齐 NPC `public` 字段投影（P2-1）；`room.visible()` 拦截空 `thread["members"]` 空真满足（P2-5）；`async_http._reject()` 对非法 `HEAD` 透传 `head=True`（轻量 1）；`server._origin_matches_host()` 在 `secure_cookie=True` 时强制 `https`（轻量 2）。
   - *桥接*：`bridge/wake_transports._read_reply()` 非 JSON 回落改为已剥离思考块的 `candidate` 防止 `<think>` 泄露（P2-2）；`bridge/dsh.py` 与 `bridge/wake.py` 透传 `verify=force`（兼容旧 worker 降级）并将未提交前异常统一走 `listener.fail()` 避免席位挂死 `thinking`（P2-3）；`bridge/agent_setup.py` 为 `dsh_stage` 引入按请求私有队列与状态锁消除超时串扰与并发重入（P2-4）。
   - *前端*：`web/v2/js/sheet-panel.js` 与 `web/game.js` 正确处理 `card_delete`/`card_rename` 待审回执、原子 `archive.remove` 删除栏目与审批摘要并核验 NPC `public` 徽章切换（P1-1 / P2-1 / P2-6）；`web/v2/js/dice-panel.js` 放宽多加减项 d20 优劣势正则（P1-5）；集成阶段新增三端 `room.leave` 前置中止长轮询修复（`web/app.js`、`web/v2/js/api.js`、`web/v2/js/room.js`、`web/v3/table.js`）。

4. **PR #8 独立审查收口（6.3astra 3 P1 + 7 P2 + 文档同步）**：
   - *P1*：V2/V3 批量审批改传显式可见 `ids`（避免 `{all:true}` 误批并发到达的 `card_delete` 等申请）（`web/v2/js/sheet-panel.js`）；响应方经 `game.end_turn` 或 `game.reaction {complete:true}` 结束临时响应后自动恢复被打断 AI 的战斗回合（含忙碌 `handoff` 顺延，且不误唤醒 AI 裁判）（`room.py`、`scheduler.py`）；`--reset-memory` 绑定首个确认的目标 `(room, seat)` 并在首次成功入房后清除，防止后续换房静默清空其他房间记忆（`bridge/portable.py`）。
   - *P2*：`_remove_seat` 仅在实际变更当前行动单位或反应/代理状态时触发 `scheduler.combat_changed`，移除非当前席位不再取消当前 AI 战斗回合，移除响应席位时自动恢复被打断 AI（`room.py`）；`bridge/portable.py` 修复 `registry.json` 残留默认记忆/人设路径时 `--reset-memory` 仍报 `Memory restore required` 的竞态；`game.py` 收紧 `_ST_SINGLE_KEY` 并逐段剥离混写 `.st`（如 `.st 力量60敏捷:50 HP12`）防止粘连误解析；V2/V3 与经典版批量审批如实展示 `processed` 与 `failed` 计数及首条失败原因（`web/v2/js/sheet-panel.js`、`web/game.js`）；三端 `room.leave` 在丢响应重试收到 `403`/`404` 时探测房间成员资格，已离房则干净返回大厅（`web/v2/js/room.js`、`web/v3/table.js`、`web/app.js`）；V2 多标签登录收到 `BroadcastChannel("loreport-account")` 变更前先卸载当前 Auth 视图再重路由（`web/v2/js/main.js`）；V2 快捷背包移除非堆叠项保留原行文本（如 `- Torch`），避免误删裸 `Torch` 或后端报未找到（`web/v2/js/sheet-panel.js`）。
   - *文档与回归*：同步更新 `docs/frontend-api.md`、`bridge/README.md`、`web/agent-setup.md`，在 `tests/test_audit_backend.py` 与 `tests/test_audit_bridge.py` 新增 5 项覆盖全部分支的回归测试。
5. **PR #8 二次复审收口（6.3astra 3 P1 + 10 P2 + 1 P3 + 2 文档纠偏）**：
   - *P1*：`bridge/portable.py` 的 `run()` 在确认配对快照时立即将 `reset_target` 绑定至 `Worker`，防止兑换配对码后、首次 `worker.step()` 前切房误重置 B 房；`scheduler.py` 与 `server.py` 新增只读 `needs_clean()`/`next_expiry()` 与 `maintain()`，`GET /api/bridge/state`、长轮询 `poll_target` 与 `GET /api/rooms/{rid}` 在发现过期任务或待释放 `handoff` 时经写事务持久化并提交，消除每次读取换随机任务 ID 与 `bridge.reply` 403；`scheduler.py` 新增 `on_seat_removed()` 并在 `_release_handoff()` 中重核战斗状态与离房回退 `actor`，修复响应方先结束反应再立即退房导致延迟交接丢失。
   - *P2/P3/文档*：`game.py` 仅在显式传 `expression` 时查找宏（防止 `1d20` 公开宏劫持默认 CoC 检定）、以 `resumeSkip`（本轮已行动集合）替代 `resumeAfter` 避免移除当前单位后新加入单位被跳过一轮、补全空格分隔数值后紧贴下一属性的 `.st` 解析（`.st 力量 60敏捷50 HP12`）与原行精确扣减堆叠背包（`- Potion ×2` 不误删裸 `Potion`，同步 `web/v2/js/sheet-panel.js`）；`scenes.py` 仅在超 500 上限时才执行有损探索圆合并，且玩家拖动/编辑主持已公开的便利贴保留原 `visibility`；`web/v2/js/scenes-panel.js` 与 `web/scenes.js` 修复重置迷雾期间轮询重绘导致按钮永久禁用；`web/room.js` 按频道草稿序号仅在未改写时清理 `sessionStorage`；`bridge/client.py` 持久化 `_bridge_pending_fail` 并复用原幂等 ID 重试瞬断 `bridge.fail`（不重复推理）；`bridge/wake_transports.py` 与 `bridge/turn_context.py` 优先保留 `pending` 改卡申请及其完整 `change`；`web/v2/js/lobby.js` 与 `web/v2/js/main.js` 改用 `pushState` + `popstate` + `setTab("campaigns")` 修复 V2 `#agents` 浏览器后退；`docs/frontend-api.md` 纠偏 `seat.remove` 回执 `{removed:seatId}`、`room.settings` 仅 `listen` 抬高 `accessRevision` 与 `scene.fog_reset` 默认清 `reveals`/`covers`。

**最终验证证据**

- **静态与打包**：`git diff --check main...HEAD` 通过；Python 3.14 `python -W error::SyntaxWarning -m compileall -q .` 0 警告；Python 3.11 全部变动 `.py` 的 `py_compile` 与全部变动 `.js`/`.mjs` 的 `node --check` 全部通过；`server.agent_download()` `.pyz` 站点包（154,983 字节）20 项 CRC 校验通过、18 份磁盘源码逐字节一致；已运行 `codegraph sync`。
- **单元测试**：Python 3.11 + OpenSSL + `PYTHONUTF8=1` 执行 `py -3.11 -W default -B -m unittest discover -s tests`，共 **542 项，534 通过、8 项按环境跳过、0 失败、0 `ResourceWarning`**（含真服双 `GET /api/bridge/state` + 实测 `bridge.reply` 200、真服 `portable.run()` 首次 `step()` 前切房防误重置等 4 项二轮端到端回归测试）；`node --test integrations/deepseek_qq/host.test.mjs` **22/22 通过**。
- **浏览器实测**：真实 Chrome 逐一通过全部 **12/12 套 Playwright 验收脚本**（`admin_browser_acceptance`、`agent_onboarding_browser`、`browser_acceptance`、`frontend_render_acceptance`、`hosts_browser`、`lobby_agents_browser`、`persona_browser`、`rules_review_acceptance`、`seat_map_review_acceptance`、`v2_browser_acceptance`、`v2_review_acceptance`、`v3_browser_acceptance`，0 失败）；另执行两轮专项真实 Chrome 端到端复现（一轮 7/7 + 二轮 8/8 共 **15/15 断言通过，0 console/page errors**，覆盖 V2 `#agents` 后退、CoC 宏不劫持、`- Potion ×2` 精确扣减、三端重置迷雾竞态按钮恢复、公开便利贴拖动保留可见性、经典版在途草稿刷新保留及一轮全部场景）。

## 上一交接点 · 2026-12-12

### V3 跑团桌 · 自建战役与个人 AI

已选定 `ed3a887` 的界面，在 `codex/v3-redesign` 分支接管 `/v3/`，沿用[草稿 PR #7](https://github.com/hedanbaomi/loreport/pull/7)。`web/v3/`、共享房间组件和 V3 验收脚本与选定提交一致。旧界面入口及专属素材已移除，`docs/v3/` 的截图已更新。默认入口仍为经典版，未合并、未部署，没有变更数据库或服务端接口。

- `web/v3/folio.js`、`welcome.js`、`club.js` 处理登录前的规则选择、登录后继续建团或凭码加入、搜索及最近访问。CoC、D&D 和自定义规则均从空桌开始。`case.js` 与 `die.js` 仅负责访客主动进入的单人试玩。
- `web/v3/table.js`、`party.js`、`companions.js` 处理桌面分栏、手机工具切换、邀请、点名、频道、席位和本人 AI 派入。只消费服务端授权的投影。`web/v2/js/{timeline,dice-panel,studio-panel,combat-panel}.js` 共用组件支持短输入提示、窗口缩放后吸底、离桌终端只读、无数值时手填理智或幸运、分开个人 AI 和仅本桌席位，并消除空先攻表等位置的 `null` 文本。
- `web/v3/media/` 存放微缩场景、字体与许可。展示字采用 [得意黑 v2.0.1](https://github.com/atelier-anchor/smiley-sans/releases/tag/v2.0.1) 的重命名子集 Loreport Stage，保留 SIL OFL 许可。静态资源均由本站提供。
- `tests/v3_browser_acceptance.py` 使用两个独立浏览器上下文和临时 SQLite。实测从空桌写入主持资料、邀请玩家、登记个人 AI、派发、点名、脚本桥接原频道回帖、跨团返席、改卡审批、奖惩骰、理智与幸运、白板、私聊、规则裁剪、三端切换与退出。V2 验收子进程改用 `communicate()` 关闭管道，消除 Windows 文件句柄警告。

**本地验收**

- 用 `py -3.11 -B -W default tests/<脚本名>.py` 逐一运行 `v3_browser_acceptance`、`v2_browser_acceptance`、`browser_acceptance`、`frontend_render_acceptance`、`rules_review_acceptance`、`hosts_browser`、`persona_browser`、`agent_onboarding_browser`、`lobby_agents_browser`，9 套通过，0 跳过。V3 加 `--screenshots data/v3-live/screens` 留下合成场景截图。
- `py -3.11 -B -W default -m unittest discover -s tests -p test_async_server.py -v`，10 项通过，0 跳过。`py -3.11 -B -m ruff check tests/v2_browser_acceptance.py tests/v3_browser_acceptance.py` 通过。`node --check` 逐个检查 9 个 V3 脚本及 4 个改动的共享脚本，13 个通过。
- `git diff --exit-code ed3a887 -- web/v3 web/v2 tests/v3_browser_acceptance.py` 验证选定界面与当前工作区一致。保留 `tests/v2_browser_acceptance.py` 对空先攻表的额外断言。
- 用本地辅助脚本 `py -3.11 -B data/v3-live/verify_selection.py` 在回环服务核验 20 个公开资源与当前工作区逐字节一致。旧版 16 个和未采用方案 17 个专属资源地址均返回 404。另核对 14 张预览图和 5 种窗口宽度。`git diff --cached --check` 通过，已运行 `codegraph sync`。

以上覆盖本机 Chrome 和模拟手机视口。桥接回帖由临时脚本生成，未连接外部模型，未验收真实手机、冷启动宿主或线上环境。

## 上一交接点 · 2026-12-11

### [PR #6](https://github.com/hedanbaomi/loreport/pull/6) 复审修复

沿用 `codex/harness-persona-memory`，复审基线为 `c3c0694`。本次修复 2 项 P1、4 项 P2 和两项提示或目录判定问题。没有改变房间 API、数据库或宿主工具权限。

- **回复和缺档**　`bridge/persona.py` 在发言、旁白、动作数据和记忆正文里检查整份原文及连续 20 字符片段。协议键、操作名、骰式和记忆事件 ID 不参与正文比对。仍拒绝嵌套的 `read_documents` 请求。Codex 和本机 HTTP 遇到合法相对路径指向的文件不存在时，向本机模型返回该项的 `error`，不把文件名或错误当成正文。路径越界、受保护文件和预算违规仍拒绝。
- **DSH**　`bridge/dsh.py` 校验工具调用后重置答复缓冲与长度，只将成功读取的正文纳入比对。读档后同一 ACP 回合的所有续步均删除 `memory`。任务发布后主卡变更或解绑，在启动 ACP 前按实际原因重试。提交后未确认的回执仍为 `unknown`，不会自动重发。
- **设备目录与三端**　`bridge/agent_setup.py` 和 `bridge/portable.py` 在等待配对、未选房及恢复时保留自定义记忆目录限制。本机 exchange 的绑定记录保存这些受保护目录，状态查询和重新绑定也会核对。相对路径不能绑定桥接管理的 `persona.json`。专用项目中名为“文档”的子目录可按需读取。QQ 共享会话明确禁止读附档。三版大厅共用的 `web/agents.js` 为已连接 AI 仅生成本机管理指令，空路径不修改绑定。

**本次复测**

- Python 3.11.9、OpenSSL 3.5.5，设置 `PYTHONUTF8=1` 并运行 `python -B -W default -m unittest discover -s tests -v`，启用 `136ade4` 升级和隔离 QQ Bridge 夹具。474 项中 470 通过、4 项环境跳过（两项符号链接、POSIX FIFO、Linux bubblewrap），0 失败、0 ResourceWarning。`test_bridge_https.py` 在复审基线 `c3c0694` 与本次修复上分别单跑均为 2/2，两次均观察到测试代理的 `RemoteDisconnected` 日志。
- 官方 `0.2.2-rc.5` 与离线缓存临时安装的官方 `0.2.2-rc.1` 分别运行 `python -B -W default tests/dsh_readonly_probe.py --entry DSH_ENTRY --scratch-root SCRATCH_DIR`。每版 3/3，通过新建读档、跨进程恢复读档、再次恢复后缺档。每次均核实工具前过渡语、唯一只读工具、调用 ID、完成或失败状态和最终 JSON。使用隔离 HOME 与回环 HTTPS 模拟模型，未使用玩家凭据或测试真实模型质量。
- `node --test integrations/deepseek_qq/host.test.mjs` 20/20。Chrome 执行 `tests/persona_browser.py`、`tests/hosts_browser.py`、`tests/agent_onboarding_browser.py`、`tests/lobby_agents_browser.py`，4/4。经典版、V2 和 V3 均覆盖已连接管理的空路径、绑定、查看、解绑和路径不上传。
- Ubuntu WSL 执行 `python3 -B -W default -m unittest discover -s tests -p test_persona_files.py`，14 项中 12 通过、2 项 Windows 专用检查跳过。另验证相对路径拒绝绑定管理文件，以及缺档说明和骰式可同时返回。
- `server.agent_download()` 生成的站点包 20 项 CRC 通过，18 份源码逐字节一致。Docker 打包清单与三种 Colab 包的 33、34、35 个条目核对通过。`ruff check .`、13 个变动 Python 文件的 `py_compile`、`node --check web/agents.js`、`git diff --check` 和 `codegraph sync` 通过。

### [Issue #5](https://github.com/hedanbaomi/loreport/issues/5) 主人格卡、跨宿主记忆和只读资料

从合并 PR #4 后的 `main`（`136ade4`）新建 `codex/harness-persona-memory`，关联 [Issue #1](https://github.com/hedanbaomi/loreport/issues/1)。本轮没有合并或部署。服务端只修改 `agent_download()` 的源码清单，HTTP API 和数据库不变。

- **本机绑定**　三版大厅共用 `web/agents.js`，首次连接可填写主卡，已配对 AI 可复制本机管理命令，重新配对须显式生成新码。路径只进入本地复制文字。`bridge/agent_setup.py` 与 `bridge/portable.py` 在配对前检查主卡。新包支持 `--master-card PATH` 和 `persona --exchange EXCHANGE_PATH` 加 `--master-card PATH`、`--status` 或 `--clear`。本机按站点、所属账号、AI 本体保存绑定，换房沿用，换设备重填。不要把用户原件当作 `--persona-dir`。
- **统一记忆**　`bridge/turn_context.py` 的 `background()` 按受众、来源指纹和超窗证明过滤，再按入口预算投影。独立 DSH、Codex、MCP/CLI、文件交换、HTTP、Webhook 领单、手动 Antigravity 和主动绑定的 QQ 均能读取主人格与合法长期笔记。HTTP 推理也使用当前频道视图。刷新来源房间时，`SharedPersona.revalidate()` 剔除已知失效的跨团公开摘录。IC 以团内角色为主，大厅和 OOC 以主卡为主。旧 QQ 卡和原会话只作一致的补充。
- **按需访问**　`bridge/persona_files.py` 逐级核对路径、打开的文件和范围，`bridge/persona.py` 实现本机绑定、只读 stdio MCP 和 JSON 读档。主卡最多 24 KiB，附档每个最多 16 KiB，每任务最多 4 次尝试、合计 48 KiB，续步和重新挂载共用额度。Codex 保持原生工具禁用，与本地 HTTP 一样最多追加两次本地模型调用。外部接单工具不授予文件访问权限。详见[桥接说明](bridge/README.md#主人格卡和附带资料)及[接入指南](web/agent-setup.md)。
- **DSH**　`bridge/dsh.py` 校验两版组件和补丁摘要，支持顶层及嵌套 ACP，禁用团队和其他内置工具。只有独立资料目录可挂载唯一的 `mcp__byoh__read_document`。开始与结束事件按调用 ID 校验，恢复会话绑定主卡版本和原有席位、受众及授权范围。

**验证证据**

- Python 3.11 + OpenSSL 全量 `python -B -W default -m unittest discover -s tests` 共 465 项，461 通过、4 项环境跳过，0 失败、0 ResourceWarning。启用 `136ade4` 旧版真实安装包升级和隔离 QQ Bridge 夹具。Windows 跳过两项符号链接、POSIX FIFO 和 Linux bubblewrap。HTTPS 代理退出时仍有基线已知的 RemoteDisconnected 日志，单独复跑 HTTPS 2 项均通过。
- 站点安装包通过 20 项 CRC、18 份源码逐字节核对。Docker 清单与三种 Colab 包共 33、34、35 个条目分别核对通过。全仓 `ruff check .`、26 个变动 Python 文件的 `py_compile`、`git diff --check` 与 `codegraph sync` 通过。
- 运行 `python -B -W default tests/dsh_readonly_probe.py --entry DSH_ENTRY --scratch-root SCRATCH_DIR`。本机已安装的官方 rc.5 和临时隔离安装的官方 rc.1 均通过。对每版分别启动新会话、跨进程恢复会话，本地 HTTPS 模拟模型两次均只收到一个只读工具，按调用 ID 验证真实文档读取与回帖内容。仅临时子进程信任测试证书，未使用玩家登录态或真实在线模型。
- `node --test integrations/deepseek_qq/host.test.mjs` 20/20。`python -B -W default evidence/seat_memory_roundtrip_probe.py` 通过。另用真实临时房间和回环 HTTP 模拟模型验证一次拉档、两次本地推理、一次正式发表，房间动作及战役事实中没有测试主卡和附档标记。
- `tests/persona_browser.py`、`hosts_browser.py`、`lobby_agents_browser.py`、`agent_onboarding_browser.py`、`browser_acceptance.py`、`v2_browser_acceptance.py`、`v3_browser_acceptance.py` 均通过。三端 Chrome 覆盖首次连接和已有 AI、复制管理命令、请求体和 URL 不携带路径、关闭清空、窄屏布局。Ubuntu WSL 另跑 `test_persona_files.py`，13 项中 11 通过，2 项 Windows 专用检查跳过，真实 POSIX 符号链接与 FIFO 检查通过。
- `python -B tests/benchmark_turn_context.py` 结果见[输入体积对比](evidence/turn-context/README.md)。未绑定主卡的合成样本中，Codex 普通公开回合比 PR #4 多 2,561 UTF-8 字节，补入此前遗漏的人格和长期笔记。MCP 原样本 16 轮累计仍为 246,210 字节。

**边界**　升级接单工具时要一并更新运行中的桥接，旧进程不会自动加载新代码。主卡和手工笔记只能放允许该 AI 使用的资料。来源房间尚未同步的撤权或编辑无法离线获知。读档不作为房间动作发送，模型可接触授权资料，原生宿主也可能在本地保留历史。原文与片段检测无法保证识别所有改写。未验证 macOS 实机、真实模型回复质量和计费。

### [PR #4](https://github.com/hedanbaomi/loreport/pull/4) 复审修复

在 `codex/mcp-codex-context` 的 `d43f879` 上复现并修复两项 P1、两项 P2。更新客户端和运行中的桥接进程后使用新规则，旧进程不会热替换。独立 DSH、Codex、QQ 共享会话、数据库及服务端接口未改动。

- **私密终端**　`bridge/turn_context.py` 按 `snapshot.me.id` 核对终端频道，兼容服务端省略 `job.seat` 的实际结构。只有本席任务和已核对的来源信封可以带终端频道，终端与控制记录不进入剧情历史。禁止写入任何持久化记忆。`bridge/client.py` 将终端续步和回复重试缓存在进程内，`integrations/mcp_stdio.py` 以请求中的任务和私有上下文共同校验摘要。文件交换期间请求和响应仍需临时文件，`.authority/` 不再复制终端正文。
- **私聊记忆**　私聊可以阅读公开背景，持久化引用必须同线程且知情范围覆盖当前受众。MCP 入队和 `append_model_memory()` 分别校验，直接写响应文件也不能绕过。跨房测试和 `evidence/seat_memory_roundtrip_probe.py` 改为在公开回合记录公开习惯，在私聊回合记录私密线索。此修复不自动修改旧版本已经写入的历史笔记。
- **长期记忆与卡片**　`Memory.context()` 用完整快照校验落在 500 条或 300,000 字符截断范围外的同房来源，把条目摘要和最小受众信息留给桥接核验。投影再次检查当前频道和受众，窗口内的隐藏、编辑或降权结果优先，无可信指纹的旧条目不补回。公开知情范围兼容空值，私聊按席位集合比较。模糊血量保留 `condition`，不补算精确数值。

验收范围为 MCP、CLI 和单房文件交换。另一路本机 HTTP 推理仍使用席位级上下文，可能包含本席获准查看的其他私聊资料，未改为按当前频道投影。内部来源摘要不会发给 HTTP 模型。

**修复后本机验收**

- `python -B -W default -m unittest discover -s tests` 共 433 项，431 通过，2 项因 Windows 无符号链接权限和 Linux 非 root bubblewrap 环境缺失跳过，0 失败、0 ResourceWarning。启用 OpenSSL、隔离的 QQ Bridge 副本及 `7e380f3` 真实旧版包升级。HTTPS 测试代理退出时仍会打印基线已有的 `RemoteDisconnected`，单独复跑两项均通过。
- 新增 7 项回归，见 `tests/test_bridge_live.py` 和 `tests/test_turn_context.py`。真实临时站点覆盖终端收发与续步、私聊引用公开事件的两层拒绝和直接文件提交。另测错席、摘要不匹配、两种历史截断、受众变化与模糊血量。长房间快照经实际文件交换、MCP 和打包 CLI 重读，公开回合 1 条、同线程私聊 2 条，两个入口内容一致。
- `node --test integrations/deepseek_qq/host.test.mjs` 19/19，`python -B -W default evidence/seat_memory_roundtrip_probe.py` 1/1。`python -B tests/benchmark_turn_context.py` 的 10 行与[离线基准表](evidence/turn-context/README.md)逐项一致。未使用真实模型或玩家样本。
- `python -B -m unittest discover -s tests -p test_agent_download.py` 通过，站点 `.pyz` 的 18 项 CRC 和 16 份源码逐字节比对通过。`python -m ruff check .`、7 个变动 Python 文件的 `py_compile`、`git diff --check` 和 `codegraph sync` 均通过。

### MCP、文件领单与 Codex CLI 上下文精简

基于 [PR #3](https://github.com/hedanbaomi/loreport/pull/3) 的 `7e380f3` 新开 `codex/mcp-codex-context`，关联 [Issue #1](https://github.com/hedanbaomi/loreport/issues/1)。提交时 #3 尚未合并，本轮 PR 以 `codex/dsh-prompt-dedup` 为基线。等 #3 合并后核对目标分支和差异再合入 `main`。本轮没有部署。

1. `bridge/turn_context.py` 生成外部领单视图。MCP、`next-turn` 和旧单房文件默认取 12 条以内的前文，独立限制事件、记忆、卡片和动作结果的体积。正文只保留在 `job.text`，来源保留在 `job.event.id`。用原键和 `history`（0 到 64）、`detail` 重读，0 默认跳过前文与笔记。可见性筛选早于窗口选择，MCP 排队前和本地写记忆前分别核验引用。详见[窗口与兼容说明](bridge/README.md#领单窗口)及[接入指南](web/agent-setup.md)。
2. `bridge/client.py` 在需要时先生成受限本机 `.authority/` 副本，再发布精简的 `<key>.request.json`。内部读取核对键和内容摘要，与失效请求一起清理。交换目录仍是可信本机边界，同一系统用户可访问副本。完整授权输入仍在内部文件和本机 IPC 传递，节省的是进入模型的上下文。`integrations/mcp_stdio.py`、`bridge/agent_setup.py`、`bridge/portable.py` 仅在领单端处理新参数，兼容旧文件、旧 worker 和 Webhook 键过滤。内部 `next_wake`、`wake_poll`、`poll_previous_worker` 保留权威上下文。
3. `bridge/wake_transports.py` 中 Codex 在 16 条和 24,000 字节的窗口之前去重，按私聊、战斗行动、反应、闲聊或封存、场内主主持选择指令，保持外层 schema 与内层结构化回复。独立 DSH 和 QQ 路径没有改动。`server.py` 仅增加安装包文件清单项，Docker 与 Colab 同步更新，无 HTTP API 或数据库变化。
4. [合成样本基准](evidence/turn-context/README.md)用 `python -B tests/benchmark_turn_context.py` 复现。MCP 连续 16 回合默认累计 4,545,160 → 246,210 UTF-8 字节。Codex 长发言样本从 3 条前文恢复到 16 条。未调用真实模型，回复质量、真实延迟和计费 token 待实测。

**本机验证**

- `python -B -W default -m unittest discover -s tests` 在 Python 3.11 下运行 426 项，424 通过、2 跳过、0 失败、0 ResourceWarning。启用了 OpenSSL、以 `7e380f3` 临时源码运行的旧版升级用例，以及本机兼容 QQ Bridge 的隔离副本。跳过项为 Windows 无符号链接权限、Linux 非 root 的 bubblewrap 沙箱。HTTPS 测试代理在长轮询结束时打印一次 `RemoteDisconnected`，基线和本分支单独复跑均可复现，HTTPS 2 项均通过。
- `python -B -W default evidence/seat_memory_roundtrip_probe.py` 通过，验证 A → B → A、私聊记忆、旧键拒绝与动作不重放。`node --test integrations/deepseek_qq/host.test.mjs` 19/19 通过。Codex 使用本机模拟 CLI 子进程和真实输出 schema。
- 站点安装包 CRC 18 项、16 份源码逐字节一致，另有两个生成入口。三种 Colab 压缩包分别验证 31、32、33 项，已核对 Docker 文件清单。全仓 `ruff check`、19 个变动 Python 文件的 `py_compile`、`git diff --check` 和 `codegraph sync` 通过。验收脚本中与本轮功能无关的 Ruff 清理单独提交。

## 上一交接点 · 2026-12-10

### 独立 DSH 回合提示词精简

本次优化基于合并 PR #2 后的 `main`（`795f2cd`），分支为 `codex/dsh-prompt-dedup`（[PR #3](https://github.com/hedanbaomi/loreport/pull/3)）。`bridge/wake_transports.py` 为 `_prompt(..., omit_trigger=False)` 增加仅独立 DSH 启用的前置去重开关，在权限筛选后、历史窗口截取前按事件 ID、频道和正文跳过近期事件及公开记忆中的触发消息副本（保留 `job.text` 和 `job.event`，防止超长触发消息挤占 24 KiB / 16 条前文预算），`bridge/dsh.py` 保留 `_omit_trigger_copies()` 作为直接调用方的兜底。指令按频道、房间状态与战斗回合裁剪：公开战役保留 `game.roll` 示例，战斗行动回合附带 `game.end_turn`（反应回合不附带），已封存或闲聊室（`archived` / `lounge`）仅开放 `thread.create`，私聊只允许在本线程回复和引用记忆，封存提示只提供给活跃战役的场内主主持，并明示场内代入与纯 JSON 约束。Codex、Webhook、QQ 共享会话（默认 `omit_trigger=False`）、ACP 恢复与回执协议均保持不变。说明见 [桥接文档](bridge/README.md) 和 [站点指南](web/agent-setup.md)。

- 初版离线对比（`df171ec` vs `795f2cd`）：同一份样本下触发正文由两份减为一份，总字符数 `10,635 → 8,079`（`21,626 → 16,376` UTF-8 字节）。复审收口后，固定指令字符数对照原基线 `1,485` 字符为：公开玩家 `698`、战斗行动 `765`、场内主主持 `816`、闲聊/封存室 `622`、私聊 `530`。原始样本未入库，真实模型回复质量与计费 token 仍需实测。
- **PR #3 审查收口**：① 在 `PUBLIC_ACTIONS` 补回 `{"op":"game.roll","data":{"expression":"1d100"}}` 示例，避免 `game.py` 缺 `expression` 时静默退回 `1d20`；② 将 `tests/test_dsh.py` 多步 `continue` 测试的回执断言改为校验解析后的 `body["job"]["action_receipts"]`（避免匹配指令头字面量恒真）；③ 补齐纯 JSON / 无 Markdown 与 `ic` 角色代入提示、已封存/闲聊室专属 `CLOSED_PUBLIC_ACTIONS`、战斗行动回合 `COMBAT_END` 及前置去重避免长触发消息挤占前文预算，并补充对应回归测试。
- **全量回归复验**：Python 全量 `unittest discover -s tests`（启用 `-W default` 与 OpenSSL）运行 **412 项，406 通过，6 项按环境跳过，0 失败，0 `ResourceWarning`**（其中 `tests/test_dsh.py` 31/31、`tests/test_wake_transports.py` 10/10）；`node --test integrations/deepseek_qq/host.test.mjs` **19/19 通过**；站点 `.pyz` 17 项 CRC 校验通过且 15/15 磁盘源码逐字节一致；`ruff check`、`py_compile`、`git diff --check` 与 `codegraph sync` 全部通过。

### [Issue #1](https://github.com/hedanbaomi/loreport/issues/1) · P2 长轮询、连接复用与监听进程合并

基于 `d860803` 实现并完成独立安全/并发审查收口与同口径基准验收后，已提交至本地 `main`，尚未推送或部署。本轮服务端零代码改动（直接复用既有 `/api/bridge/state?since=&wait=` 长轮询协议）。详细基准对比见[P2 性能对比证据](evidence/p2-benchmark/README.md)。

- **P2-1（`bridge/client.py`、`bridge/portable.py`、`bridge/device.py`）**　引入 HTTP/1.1 Keep-Alive 双通道连接池（`_api_pool` 服务常规 API 与上报，`_poll_pool` 专用于长轮询，直连无代理并按 `SSL_CERT_FILE`/`SSL_CERT_DIR` 缓存 `SSLContext`）；通过 `PollInterrupted` 与 `Server.arm_poll()` / `interrupt_poll()`（懒加载 `socketpair` + `select`，TLS 侧使用安全 `socket.socket.shutdown`）在换房、撤权、停机或本地有待提交工作时 `<1s` 打断阻塞长轮询；`Worker.step()` 重构为无锁三阶段长轮询（`GET /api/bridge/state?since=&wait=20`，`LONG_POLL_WAIT = 20`，`REPORT_INTERVAL = 19` 兼顾 45s 在线心跳与 90s 上报有效期）；严格限定仅在复用连接（`reused is True`）遇到陈旧套接字错误且 `retry_stale=True` 时重试一次，对 `pair_agent`、`redeem`、`enter_agent`、`connect`、`handover` 保持 `retry_stale=False`。零服务端改动。
- **P2-2（`bridge/portable.py`、`bridge/wake.py`、`bridge/dsh.py`、`bridge/agent_setup.py`）**　新增进程内 `LocalExchange` 与 `WakeHost`，将便携桥接与受管自动唤醒监听合并为单个 Python 进程；`Listener`、`dsh.listen()` 与 `dsh.play()` 转为事件驱动等待，消除原 1 秒文件轮询；`device.Control` 的 `device-control` 本机 IPC 新增 `wake-start` / `wake-stop` 委托以支持不停桥接启停受管监听；保留独立监听进程回退路径，兼容旧版单房手工桥接、旧版便携进程以及外部 `deepseek-qq` 宿主隔离。
- **审查收口（提交前修复）**　① 解决 `Worker.step()` 阶段 2 与 `_PollPool.request()` 之间的丢失唤醒竞态，引入 `_PollPool._interrupt_seq` 与 `Server.arm_poll()`（在持有 `Worker.lock` 时于 `wakeup.clear()` 前武装），并在 `tests/test_p2_network.py` 与 `tests/test_p2_consolidation.py` 补齐回归；② 修复连续被拒回复（`_bridge_reply_denials >= 3`）、损坏/残留 `.response.json` 或非整型 `cursor` 可能触发 `wait=0` 空转的风险，将 `_has_local_work()` 收紧为仅统计有效待处理工作（排除 `"rejected"` 回执）并在阶段 3 增加 `sleep_fallback` 兜底，补齐单元测试。

**P2-3 验收记录**

- **全量 Python 回归**（Windows Python 3.11.9，注入 `openssl`）：`py -3.11 -B -m unittest discover -s tests` 运行 **377 项，371 通过，6 项按环境跳过，0 失败**（含 `tests/test_p2_network.py` 16/16、`tests/test_p2_consolidation.py` 14/14 及扩展的 `tests/test_wake_listener.py`；跳过项为 Windows 符号链接权限、Linux bubblewrap、3 项 `BYOH_TEST_QQ_BRIDGE`、1 项 `BYOH_PREVIOUS_SOURCE`）。
- **旧版升级回归**：`test_previous_release.py`（`BYOH_PREVIOUS_SOURCE` 指向 `git archive d860803` 独立副本）**1/1 通过**。
- **Node QQ 宿主与浏览器验收**：`node --test integrations/deepseek_qq/host.test.mjs` **19/19 通过**；真实 Chrome 浏览器验收 **5/5 通过**（`tests/hosts_browser.py`、`tests/lobby_agents_browser.py`、`tests/agent_onboarding_browser.py`、`tests/v2_browser_acceptance.py`、`tests/v3_browser_acceptance.py`）。
- **打包与静态检查**：`server.agent_download()` 生成的 `.pyz` 共 17 项，CRC 与工作树逐字节一致（0 差异），`--help` 执行正常；全部变更/新增 Python 文件通过 `py_compile`、`ruff check`（0 新增告警）、`git diff --check` 与 `codegraph sync`。

**P1（`d860803`）vs P2 基准实测摘要**（详见[P2 性能对比证据](evidence/p2-benchmark/README.md)）

- **1 席本机 HTTP 空闲（10s 预热 + 60s 采样）**：进程 `2 → 1`（-50.0%），HTTP 请求/分 `62 → 6`（-90.3%，`agent-target` `29 → 0`），新建连接 `62 → 0`（-100.0%），流量 `102,249 → 9,960 B/min`（-90.3%），RSS 中位数 `53.48 → 26.72 MiB`（-50.0%），CPU `1.375s (2.29%) → 0.156s (0.26%)`（-88.6%）。
- **1 席本机 HTTPS 空闲**：进程 `2 → 1`（-50.0%），请求/分 `58 → 6`（-89.7%），新建 TLS 连接 `58 → 0`（-100.0%），RSS 中位数 `59.06 → 32.35 MiB`（-45.2%），CPU `4.672s (7.79%) → 0.125s (0.21%)`（-97.3%）。
- **4 席 / 8 席本机 HTTP 空闲**：进程 `8 → 4` / `16 → 8`（每席 1 进程），请求/分 `248 → 24` / `491 → 48`（每席 6 次/分，0 新建连接），RSS 中位数 `212.90 → 106.99 MiB` / `427.31 → 214.14 MiB`（约 -50%），CPU `5.078s → 0.703s` / `10.672s → 1.438s`（-86.2% / -86.5%）。
- **1 席主动点名延迟（10 次连续 `@` 点名）**：`点名 → Webhook` P50 `1565.0 → 136.5 ms`（-91.3%）、P95 `2552.5 → 151.7 ms`（-94.1%）；`点名 → 服务端发布` P50 `3191.3 → 687.4 ms`（-78.5%）、P95 `3969.1 → 709.5 ms`（-82.1%），10/10 均在原 `ic` 频道精准产出单条回复。全部 7 项 P2 验收门禁通过。

**PR #2 审查修复（2 项 P1 + 4 项 P2）**

- **P1 #1 强杀后 `resume` 轮换键恢复与隔离（`bridge/wake.py`、`bridge/dsh.py`、`tests/test_wake_listener.py`、`tests/test_dsh.py`）**　新增 `Listener.prepare_turn()`，在同授权作用域（房间、席位、授权代次、`accessRevision`、频道及私聊 `knowers`）且交换会话实际轮换时，仅允许恢复 Webhook `delivered` 与未提交前 `dispatching`/`retrying`/`failed` 任务，并将旧键置为终态 `superseded`（确保旧键失效与原频道单条发布）；跨房、撤权、代次/访问版本变化、私聊受众变更、已提交终态/不确定态及 Codex `delivered` 均严格拒投，同时通过跨重启保留 `recoveries` 计数收紧崩溃循环恢复上限（`retry_previous_failures()` 跳过超限记录，`prepare_turn()` 按全部历史记录取最大 `recoveries`）。
- **P1 #2 DSH 提交前临时未核验有界重试（`bridge/dsh.py`、`tests/test_dsh.py`）**　在 `dsh.listen()` 按 `committed` 区分提交前后错误：`committed=False` 遇到 `BridgeUnverified`/`ExchangeDeadline` 时经 `listener.fail()` 进入 `RETRY_DELAYS` 有界退避并在恢复后重新核验；`committed=True` 保持 `unknown` 不盲目重发，`BridgeStopped` 与 `InterruptedError`（`cancelled`）语义不变。
- **P2 #3 DSH 本机 IPC 应答超时回执复核（`bridge/wake.py`、`bridge/dsh.py`、`tests/test_dsh.py`）**　`wake.Exchange` 在 `poll`/`reply`/`receipt` 统一将 `ExchangeOffline`/`FileNotFoundError` 映射为 `BridgeStopped`、将 `ExchangeDeadline` 映射为 `BridgeUnverified`；`dsh.play()` 在提交边界标记 `queued`，捕获 `(BridgeUnverified, ExchangeDeadline, TimeoutError)` 时保留 ACP 会话并有界轮询 `exchange.receipt(turn)`，确认终态回执或对 `continued` 在同一会话继续推进，避免重复推理或重复发帖。
- **P2 #4 `_PollPool` 可中断建连、TLS 握手与发送（`bridge/client.py`、`tests/test_p2_network.py`）**　新增 `CONNECT_TIMEOUT = 10` 及非阻塞可中断的 TCP `connect_ex`（含 `wlist`/`xlist` `SO_ERROR` 与多地址回退）、`do_handshake_on_connect=False` TLS 握手与 `_send_all_interruptible`，在 `_PollPool`/`_api_pool`/`_one_shot_request` 生效；通过 `wake_r` 可在 `<500ms` 中断，由所属线程关闭套接字以消除 `ResourceWarning`，保持 `arm_poll()` 语义不变。
- **P2 #5 旧服务端忽略 `wait` 时的未完成任务退避（`bridge/portable.py`、`tests/test_p2_consolidation.py`）**　新增 `_jobs_signature()` 与 `Worker._last_jobs`（于 `detach()`/`reset_exchange()` 重置），当游标、待办任务集合与本机状态均无变化时走可中断 `sleep_fallback`，收到本地 `reply` 经 `nudge()` 立即唤醒。
- **P2 #6 Windows 已归属登录任务原地更新（`bridge/login.py`、`tests/test_device.py`）**　`login enable` 先核验任务 `Description` 与 `Principal/UserId` 归属，再比对单个 `<Exec>` 的 `<Command>` 与 `<Arguments>`；命令变化时通过 `schtasks.exe /Create /F` 原地更新，完全一致时跳过重建，遇到非归属或畸形任务报 `BridgeError` 拒绝覆写。
- **修复后复验**　全量 Python 回归（`unittest discover -s tests` 启用 `-W default`）运行 **395 项，389 通过，6 跳过，0 失败，0 `ResourceWarning`**；Node QQ 宿主 `integrations/deepseek_qq/host.test.mjs` **19/19 通过**；真实 Chrome 验收 `tests/hosts_browser.py` 与 `tests/lobby_agents_browser.py` **通过**；`server.agent_download()` `.pyz` 产物 CRC 正常且 **15/15 磁盘源码逐字节一致**（共 17 项）；全部 10 个变更 Python 文件通过 `ruff check`（新增/修改代码 0 告警）、`py_compile` 与 `git diff --check`。

**PR #2 复审修复（P1 锁超时回执 + P2 可中断 DNS）**

- **P1 锁超时回执区分与安全重试（`bridge/portable.py`、`bridge/dsh.py`、`tests/test_dsh.py`、`tests/test_p2_consolidation.py`）**　`wake_receipt` 严格区分真实已入队（存在 `.response.json` 或 `pending_replies` 返回 `queued`）与确认未入队（返回 `pending`），并在 `accessRevision` 不匹配时立即返回 `cancelled`；`dsh.play()` 的 `submit()` 在入队不确定时先探查回执——确认 `pending` 后经 `check(True)` 复核任务、席位、授权版本及私聊受众，在有界退避内重发同一份 `answer`（0 额外推理），若等待期间发生换房、撤权或私聊受众变更则立即丢弃旧答案，`TimeoutError` 耗尽按提交前异常由 `dsh.listen()` 转入 `retrying`；已入队则保持 `committed=True` 的回执轮询与 `continued` 同会话续步；同时 `LocalExchange.wait_change()` 改为 `<= 0.2s` 有界锁分片，避免长占 `worker.lock`。
- **P2 可中断 DNS 解析（`bridge/client.py`、`tests/test_p2_network.py`）**　为纯数字 IPv4/IPv6（含方括号 IPv6）提供快速路径绕过 `getaddrinfo`；域名解析改为受 `MAX_INFLIGHT_DNS = 8` 有界信号量约束的后台守护线程，与 TCP/TLS 共享单一 `CONNECT_TIMEOUT` 总时限，通过 `wake_r` 在 `< 500ms` 内即时中断；迟到解析结果直接丢弃且不建连、不扰动后续轮询，在 `wake_notify=None` 时同样对 `select` 分片限长。
- **复审修复后复验**　全量 Python 回归（`unittest discover -s tests`，`-W default` + OpenSSL）运行 **407 项，401 通过，6 跳过，0 失败，0 `ResourceWarning`**；Node QQ 宿主 `integrations/deepseek_qq/host.test.mjs` **19/19 通过**；真实 Chrome 验收 `tests/hosts_browser.py` **通过**；`server.agent_download()` `.pyz` 产物 CRC 正常且 **15/15 磁盘源码逐字节一致**（共 17 项）；全部变更 Python 文件通过 `ruff check`（新增/修改代码 0 告警）、`py_compile` 与 `git diff --check`。

**当前状态与剩余实机检查**

- 上述 P0–P2 及 PR #2 审查与复审修复已推送至远端分支 `feat/issue-1-independent-agent-bridge` 并关联 [PR #2](https://github.com/hedanbaomi/loreport/pull/2)（尚未合并至 `main` 或部署）。仍待在对应真实环境完成手工验收：真人浏览器冷启动 `@` 点名联动独立 DSH、真实远程公网 HTTPS 域名链路，以及 macOS/Linux 实机宿主检查。

### [Issue #1](https://github.com/hedanbaomi/loreport/issues/1) · P1 设备恢复、三端大厅与第二宿主

基于 `107f8fe` 实现并完成审查收口后已提交至本地 `main`，尚未推送或部署，未修改系统启动配置。使用说明见[接入指南](web/agent-setup.md#大厅-ai-断线与恢复)，协议见[接口手册](docs/frontend-api.md#大厅设备上报与回帖结果)。

- **P1-1**　`bridge/agent_setup.py`、`portable.py`、`device.py`、`vault.py` 和 `login.py` 提供按原 `exchange` 的设备管理。默认 `--token-store memory`，退出即失去恢复能力。个人设备明确选用 `secure` 后，先读写探测 Windows 用户 DPAPI、macOS Keychain 或 Linux Secret Service，再核销配对码。系统保护的凭据仅含长期设备令牌。站点、身份、监听和档案位置单独签名校验。恢复重新取目标和租约，不保存配对码、租约或明文令牌。核销后保存失败须检查 `storageWarning`。
- `resume` 恢复桥接和受管监听，`stop` 只停服务，`forget` 只清本机凭据与恢复记录，运行时清理后转为内存。大厅断开设备或账号撤权即时吊销授权。在线设备收到目标接口 401 后清理，离线设备下次恢复时清理。网络错误和房间租约到期不删除设备凭据。若系统存储锁定，解锁后重试 `forget`。显式 `login enable|status|disable` 管理用户登录恢复，和停机、撤权分开。
- **P1-2**　`web/agents.js` 统一经典版、Studio V2 和 V3 的宿主入口、指令、刷新和状态解释。房内旧席位引导先认领再使用独立 DSH 或恢复。新增 `POST /api/bridge/agent-report`，用设备令牌鉴权，只收目标校验字段与固定枚举。`agent_accounts.py`、`room_runtime.py`、`server.py` 按身份、设备授权、房间、席位与访问版本隔离内存状态，保留原有在线判断。桥接与唤醒上报 90 秒过期，服务端回帖结果保留一小时。审核只更新匹配的待审草稿。没有数据库迁移。更新站点下载包、Docker 与 Colab 清单。
- **P1-3**　Windows 本机未发现可核验的官方 `agy` 入口。`doctor --server SITE_ORIGIN --host antigravity` 只检查候选，明确返回手动能力。按 [Google 条款第 6 条](https://antigravity.google/terms/) 限本人本机使用未修改的官方产品。未读取 OAuth、调用模型代理或共享账号。临时站点用真实下载包完成手动配对、点名、`next-turn`、按键回交和服务器确认。未验证 Antigravity 原生冷启动。
- **P1 审查收口（`bridge/device.py`、`tests/test_device.py`）**　收紧 `device.forget(root)` 跨平台孤立凭据清理：当 `device.json` 或 `credential` 存在时保持严格语义（必须调用 `vault.Store(root).delete()` 并传播锁定等错误，保留 `device.json`）；当两者均不存在时（如 macOS Keychain / Linux Secret Service 缺失本地文件但残留孤立 `at1_` 令牌），改为尽力执行 `with contextlib.suppress(client.BridgeError): vault.Store(root).delete()`，既可清理非文件型系统存储残留，又不影响无后端的纯内存环境。在 `tests/test_device.py` 新增 3 项 `ForgetTests` 覆盖上述路径。

**验收记录**

- Windows 临时站点、账号、工作区、下载版安装包。强杀后恢复监听与记忆、纯内存拒绝恢复、重复恢复互斥、在线与离线撤权、管理员禁用、篡改来源、设备管理与 MCP 隔离、凭据存储故障均覆盖。Windows 使用真实 DPAPI，macOS 与 Linux 后端为模拟契约测试。只测登录配置生成，未注册或重启系统。
- `py -3.11 -B -m unittest discover -s tests -v` 首轮 337 项，335 通过、2 跳过。补入管理员禁用、清理异常及核销后存储失败回归后，按 `tests/test_*.py` 的全部 33 个模块分 6 组执行 `unittest.main(module=None, verbosity=2)`，最终 **340 项，338 通过、2 跳过、0 失败**。跳过原因为 Windows 无创建符号链接权限和缺少 Linux bubblewrap 环境。旧版升级使用 `git archive 107f8fe` 导出的独立目录作为 `BYOH_PREVIOUS_SOURCE`，`BYOH_TEST_QQ_BRIDGE` 指向兼容的本机源码，测试复制程序后模拟 QQ、DSH 对端。没有复用真实聊天、模型或生产数据。
- 修改的 Python 模块通过 `py -3.11 -m ruff check`，三个 JS 模块通过 `node --input-type=module --check`。`git diff --check` 通过，`codegraph sync` 确认索引已同步。
- `node --test integrations/deepseek_qq/host.test.mjs` 19/19 通过。用 `py -3.11 -B tests/<脚本>.py` 跑完 11/11 组真实 Chrome 验收，分别为 `hosts_browser`、`lobby_agents_browser`、`agent_onboarding_browser`、`browser_acceptance`、`frontend_render_acceptance`、`v2_browser_acceptance`、`v3_browser_acceptance`、`admin_browser_acceptance`、`v2_review_acceptance`（6 项）、`seat_map_review_acceptance`（8 项）与 `rules_review_acceptance`（1 项）。新增场景核对五类指引、群聊与私聊绑定文字、320–1440px 布局、编辑时刷新、状态过期、实际草稿审核、私聊无审核人丢弃、换房清除旧回帖。
- 站点 `.pyz` 17 项与 SHA-256、CRC 通过。按 Dockerfile 的 COPY 和 `.dockerignore` 清单在临时目录重建源文件集，生成相同的 `.pyz`。Docker Desktop Linux 引擎不可用，未构建镜像。Colab 默认、引导战役、开放战役各 30、31、32 项，CRC 与 notebook、运行器白名单逐项一致，未启用云端 GPU。公网 HTTPS、macOS/Linux 实机与登录后拉起仍需对应环境验收。P0 的真实 DSH 点名证据见下文，本轮未重新调用真实模型。
- 收口后复验（Windows Python 3.11，注入 `D:\Git\usr\bin` 的 `openssl`）：`test_vault.py` 7/7、`test_device.py` 16/16（含新增 3 项 `ForgetTests`）、`test_agent_report.py` 7/7、`test_agent_download.py` 1/1、`test_dsh.py` 18/18、`test_bridge_https.py` 2/2 全部通过；`node --test integrations/deepseek_qq/host.test.mjs` 19/19 通过；真实 Chrome 验收 `tests/hosts_browser.py` 通过；15 个变更 Python 文件经 `py -3.11 -m ruff check` 全部通过，`git diff --check` 与 `codegraph sync` 通过。

**进入 P2 前的基线**

Windows、Python 3.11、本机 HTTP 回环、单席、内存模式、空闲 Webhook 监听，临时数据库，无浏览器、无推理。启动后预热 5 秒，采样 60 秒。服务端只统计桥接路由与来源端口，`psutil` 每秒累加桥接和监听进程的 RSS，CPU 取两进程用户态与内核态时间增量之和。实测 2 个进程，61 次请求、61 个来源端口，其中 `agent-target` 29 次、`state` 29 次、`agent-report` 3 次。CPU 1.3125 秒，合计 RSS 中位数 52.69 MiB、峰值 52.70 MiB。此为一次本机样本，不代表公网 TLS 成本。

P2 可从 `bridge/portable.py` 两秒轮询、`bridge/wake.py` 一秒轮询、`bridge/client.py` 请求连接复用入手。对照当前样本和同站点 HTTPS 多席场景重复测量，另记新连接、请求字节数、点名到取单与最终发表的 p50/p95。验证长轮询可被换房、撤权、关停打断，保留原席回执隔离、45 秒在线心跳和状态时效。尚未启用长轮询、合并进程或更改 HTTP 连接策略。

## 上一交接点 · 2026-12-09

### Issue #1 · 独立 DSH 接入 P0

基于 `ab9130f` 实现并完成审查收口后已提交至本地 `main`，尚未推送或部署。接入与复现步骤见[站点指南](web/agent-setup.md#独立-dsh先预检再配对)和[真人点名验收](web/agent-setup.md#真人冷启动验收)。本轮没有注册系统登录任务、安装第三方插件或持久化设备令牌。

- `bridge/dsh.py` 使用 DSH 官方 ACP stdio。在一个独立临时 profile 中导入所选 DSH 配置的模型路由，凭据由 DSH 原生解析。只接受核验过的 0.2.2-rc.1 组合，禁用游戏不需要的工具，拒绝自动批准权限。用 `doctor --list-models` 枚举目录，`--wake-model` 可显式选择，选择不可用时停止。第一轮新建专用会话，之后按席位、授权代次、工作区与受众恢复。普通 Web 历史和私聊不会作为公开回帖上下文。已配对的 `wake` 可显式指定匹配的幕间公开会话。
- `bridge/agent_setup.py` 和 `bridge/portable.py` 将真实随机回显、跨进程恢复和独立存活验证放在配对核销前。doctor 启动的等待进程通过经认证的本机 IPC 接收下一条命令，从等待状态转为正式桥接。等待窗口五分钟，宿主回收后台时用受管的 `doctor --foreground`。未提供自动唤醒的宿主降级到手动 MCP/CLI。
- `bridge/wake.py`、`bridge/client.py`、`server.py` 保持单监听者和稳定操作 ID，写事务复核来源频道、任务和权限版本。多步动作复用 ACP 会话。以实际 `eventId`、`draftPending`、`discarded` 区分结果。中间动作与本机 queued 不算发表。回执暂时丢失时用原 ID 复核，撤销、进程断开、过期或不可确认时异常终止并禁止宣称发表。独立安全复核后收紧了已有会话恢复、预检模型覆盖和中断时序。
- **P0 审查收口（`bridge/dsh.py`、`tests/test_dsh.py`）。** ① `_answer()` 复用 `client._LEADING_THINK_RE` 与 `_strip_outer_fence`，支持剥离前置 `<think>` 与外层 Markdown 代码围栏，丢弃 `null` 可选字段并在可选字段超界或畸形时安全回落为纯正文，同时对非 JSON 原始错误仍保持 fail-closed 不泄露入房；② 修正 `dsh.listen()` 无条件跳过 `listener.records` 全部键且未区分自身的缺陷，确保提交前（`committed=False`）失败走 `listener.fail` 退避重试、重启后 `retry_previous_failures()` 正常生效、多步回合后继失败不污染前置步骤记录，而提交后 `unknown` 永不自动重试；③ 移除 `DISABLED` 中重复的 `tool-subagent`。
- 经典版及 V3 的 `web/agents.js` 与 V2 的 `web/v2/js/dom.js` 共享指引。新模块已纳入站点下载包、Docker 文件清单及 Colab 源码包。完整三端状态展示、跨平台受限凭据恢复和可选登录任务均留给后续阶段。Antigravity 未接入，未读取 OAuth 或代理模型调用。

**Windows 实测。** 原生 ACP 默认选择与 Web 设置不同。官方配置覆盖继承了实际 Web 路由及原生登录，真实模型回显成功，动态目录列出 10 个选项，另测切换和跨进程保持、无效路由拒绝。独立回环模型夹具测得同一 ACP 默认暴露 23 个工具，受限配置为 0，主动返回的写入工具请求被 DSH 拒绝，未生成文件。使用临时站点、临时账号、下载版 .pyz 与实际 DSH 做两轮端到端检查。安装命令已退出，配对进程与预检进程相同，点名前目标 Node 进程为 0。人类账号通过房间 API 发送含随机校验字串的点名，观察到等待、启动、排队、发表，约 20.1 秒和 15.1 秒时分别看到已发表。每次同席同频道都只出现 1 条匹配回复，结束后目标 Node 进程归零。没有真人在浏览器手动点名，未做真实公网或 macOS/Linux 宿主验收。

**回归记录。**

- 初轮验证（Windows Python 3.11.9，含 `BYOH_TEST_QQ_BRIDGE` 与 `git archive ab9130f`）：全量 308 项中 306 通过、2 项按平台跳过（Windows 符号链接权限、Linux bubblewrap），含原生 QQ 临时副本 3 项及旧库/旧包升级。
- 收口后复验（Windows Python 3.11.9，注入 `D:\Git\usr\bin` 的 `openssl`）：全量 `py -3.11 -B -m unittest discover -s tests` 运行 313 项，307 通过、6 项按环境/变量跳过，0 失败；终版专项 `test_dsh.py` 18/18、`test_bridge_https.py` 2/2、`test_wake_mentions.py` 16/16、`test_agent_download.py` 1/1 全部通过（TLS 使用一次性证书和本地终止代理，未修改系统信任）。
- `node --test integrations/deepseek_qq/host.test.mjs` 19/19；四套 Chrome 验收（`lobby_agents_browser.py`、`agent_onboarding_browser.py`、`v2_browser_acceptance.py`、`v3_browser_acceptance.py`）全部通过；`web/agents.js` 与 `web/v2/js/dom.js` 经 `node --check` 通过；`server.agent_download()` 生成的 14 文件 `.pyz` 经 CRC 与 `bridge/dsh.py` 字节一致性校验通过；变更 Python 文件经 `ruff check` 与 `py_compile` 通过；没有实际构建 Docker 镜像或执行云端 Colab。
- `git diff --check`、`codegraph sync` 通过。下一步：可先在无 QQ 与 Codex 依赖的设备上做一次真人浏览器点名验收，并按计划推进 P1（断线恢复与跨平台受限凭据、三端大厅宿主拆分与状态上报展示、第二宿主评估）。

## 上一交接点 · 2026-12-07

- **顶栏三端版本切换统一。** 在 `a949c25` 之上将经典版（`/`）、Studio V2（`/v2/`）与 V3（`/v3/`）的认证页、大厅顶栏与房间顶栏统一为紧凑三向切换器（`[data-testid="ui-switcher"]`，支持 `classic`/`v2`/`v3`、`aria-current="page"`、`loreport_ui_version` 与 `?ui=classic|v2|v3`，切房保留 `#room/<rid>`；空白浏览器默认仍进经典版），移除认证页与大厅底部的 `/v3/` 链接，并同步更新[接口手册](docs/frontend-api.md)。`node --check` 7/7 通过，8 套 Chrome Playwright 端到端验收（`browser_acceptance.py`、`frontend_render_acceptance.py`、`v2_browser_acceptance.py`、`v2_review_acceptance.py`、`v3_browser_acceptance.py`、`lobby_agents_browser.py`、`agent_onboarding_browser.py`、`admin_browser_acceptance.py`）8/8 通过（320–1440px 零横向溢出）。

此前 `a949c25`（基于 `503c94e`）交付面向人类账号与受指派辅助 Agent 的纯 Python 3.11 标准库 CLI，新增 `loreport_cli/`、[CLI 手册](docs/cli.md) 和[端到端回归](tests/test_cli.py)，并更新 README 和 AGENT.md 的入口（该提交中服务端、前端、数据库模式和 AI 桥接协议改动数均为 0）。

- **操作入口。** `python -m loreport_cli ops --json` 列出 85 条命令和 58 个房内动作。测试逐项比对房间、游戏和场景分发代码。快捷命令和通用 `action` 共享幂等 ID 与敏感写入确认。认证、房间、席位、AI、草稿、战斗、角色卡、模组、地图、音频及私密终端均使用人类 HTTP 接口。
- **凭证与数据范围。** 会话按 profile、服务器 origin 与账号隔离，拒绝明文远程地址和重定向。服务端吊销会话后下次请求返回退出码 3。私密终端按请求 ID、席位、发起者和操作匹配回执。凭证与导出范围经过独立只读复核。
- **记录整理。** 人类快照一次返回全部授权持久事件。监听用 `after` 传房间版本。支持 HTML、MD、TXT、JSON 和 JSONL。默认 HTML 直接取服务端公开战报，剧情模式清除平衡括号内的场外话。完整结构化记录可包含本席有权读取的私聊。按频道、席位、事件 ID 或时间筛选后可原子写出并统计。
- **实际协议差异。** 草稿模式按 AI 席位设置。指定非默认频道唤醒时，CLI 在该频道显式点名。大厅 AI 的 `unassign` 调回公共闲聊，撤销设备授权另用 `disconnect`。
- **审查收口。** 按独立审查意见修复 1 项 P1、6 项 P2 及若干边界项：CoC 房显式非 `1d100` 骰式自动走 `generic`，`--system coc` 或 `--bonus`/`--penalty` 搭配非百分骰返回退出码 2；`room watch --channel` 支持逗号/重复多频道及私聊名解析；无变更参数的 `scene settings` 保持只读不抬升版本；`sheet st` 移除不可达位置房间参数改用 `--room`；`module delete` 允许纯 `--data` 载荷；`ai wake --channel dm/<名称>` 规范化为线程 ID；`ROOM_DOCUMENT` 启用 256 MiB 响应上限；同步修复 `--json -- --help` 透传、大厅 `room show` 规则标签、`memory` 路径穿越拦截、`agent create`/`pair` 重试提示及 `control --wait` 末段轮询防空转。

**实测。** Windows 上 `py -3.11 -B -m unittest discover -s tests -p "test_cli.py" -v` 72/72 通过（含新增 11 项审查收口回归）；全量 `py -3.11 -B -m unittest discover -s tests -v` 运行 292 项，286 项通过、6 项按条件跳过、0 失败。验收使用回环服务、独立账号、临时数据库和私有凭证目录，覆盖 520 条场内事件（超过 512 KiB）、原生/通用命令确认、标准库子进程入口、被撤销会话、文件原子写出、响应上限和模拟桥接回执。本次跳过的 6 项为 Windows 符号链接权限、Linux bubblewrap、3 项需 `BYOH_TEST_QQ_BRIDGE` 的原生 QQ Bridge 用例及未设 `BYOH_PREVIOUS_SOURCE` 的旧库升级项（此前已设 `BYOH_PREVIOUS_SOURCE` 验证旧库升级，并在 WSL 普通用户下通过符号链接、bubblewrap 及 CLI 凭证/确认回归）。Node 适配器 `node --test integrations/deepseek_qq/host.test.mjs` 19/19 通过；`git diff --check` 通过。

### 同日较早交接 · 前端重做与审查修复

工作树基于 `8c793b0`。本轮按原审查清单修复 3 项 P1、9 项 P2，并完成终审收口（场景激活恢复跟随、V3 `.field` 焦点环、动效降级与提示分级、空白 D&D 修正容错、V3 音频 URL 校验、私聊重试态清理及文档卫生同步），随全部新增前端及验收脚本一并纳入版本控制。

- 三项 P1 已先复现再修复。V2 私聊权限撤回后清除该频道草稿与发送重试状态，恢复公共频道自己的草稿。退出请求失败时保留当前账号并允许重试。选取地图棋子只改变选中项，在可写地面按下并松开才提交移动。
- 场外点名遵守单条消息的调度额度，在途场内任务可继续完成。桥接从已识别且可选字段异常的结构化回复中保留正文。聊天回执只清理原频道对应的一次发送。创建 AI 席位时，重试复用操作 ID 和参数，公开本体标识单列并可留空。
- 非方形地图按实际图片矩形定位棋子、迷雾和指针。场景支持跟随主持或留在本地预览。经典版和 V2 的无卡普通 D&D 检定都接受手动加值和默认 DC，V2 的 HP 条识别规范字段 `HP_MAX`。固定骰面 10、修正 +5 得到 15，4/12 的 HP 条约占三分之一。
- [幕间跑团桌](web/v3/index.html) 使用升级后的设计技能重新实现。访客可点选雾岬岛地点并在本地试掷。大厅支持战役筛选，房间以工具导航、记录区和输入区组织。图像、字体、动效均同源提供，三个版本共用房间和账号。

**本轮验收**

- Python 3.11 运行 `python -m unittest discover -s tests -v`，220 项中 215 项通过，5 项跳过。已设置 `BYOH_PREVIOUS_SOURCE` 并通过旧库和已下载桥接升级测试。跳过项为 Windows 符号链接权限、Linux bubblewrap 和 3 项需兼容 QQ 原生源码夹具的测试。另运行 `node --test integrations/deepseek_qq/host.test.mjs`，19/19 通过。
- 经典版 `tests/browser_acceptance.py`、`tests/frontend_render_acceptance.py`、`tests/agent_onboarding_browser.py`、`tests/lobby_agents_browser.py`、`tests/admin_browser_acceptance.py` 均通过。管理后台截图使用临时目录。
- Studio V2 的 `tests/v2_browser_acceptance.py` 通过。新增 `tests/v2_review_acceptance.py` 6 项、`tests/seat_map_review_acceptance.py` 8 项、`tests/rules_review_acceptance.py` 1 项均通过。专项包含真服回执重放、浏览器可控的响应丢失、两用户联动和固定骰面等场景。
- 重做版 `tests/v3_browser_acceptance.py` 通过，覆盖桌面与手机浏览器上下文中的场景试玩、账号、双人建房入席、场内消息、私聊、规则工具、战役筛选与退出。访客页面检查了 320 至 1440 像素宽度。验收使用回环服务和临时 SQLite 库。
- 设计技能的独立版式检查记录为 `GATE: OPEN 1`，另有 7 项提示。它将桌面首屏 564 像素高的交互地图视为最高 96 像素的底部条带。保留能容纳地点操作的地图尺寸。

### 同日较早交接

- **项目开发指南初始化。** 在仓库根目录新建 [AGENT.md](AGENT.md)，沉淀模块地图、席位隐私与单写 SQLite 等核心不变量、双前端约定、开发/测试命令及交接维护规范。
- **BYOH 桥接两项修复。** ① 修复 `HTTPAdapter` 长时间推理思考（如本地 `llama-server` 思维链）阻塞主循环超过 `PRESENCE_TTL`（45s）导致的「假掉线」：新增线程安全的只读心跳 `Server.heartbeat()` 与 15s 后台保活上下文 `heartbeat_keepalive()`，覆盖非文件适配器的阻塞推理与本机控制执行，遇 HTTP 401 自动停止、进程断连仍正常超时离线；② 修复 `HTTPAdapter.respond()` 直接 `json.loads` 无法解析 Markdown 代码围栏 JSON 的问题：新增 `parse_model_response()`，支持剥离前置 `<think>...</think>` 与 ```` ```json ```` / ```` ``` ```` / `~~~` 围栏并保守校验结构化载荷，完整保留 `text`/`aside`/`intents`/`memory`/`continue`，纯文本与非法 JSON 安全回退为普通发言。[桥接客户端](bridge/client.py) · [桥接单测](tests/test_bridge.py) · [真服心跳回归](tests/test_bridge_live.py)
- **开团规则选择与右侧功能按规则裁剪。** 后端新增房间一等字段 `ruleset`（规范值 `coc` / `dnd` / `custom`，兼容中英文别名，通过 SQLite `json_extract` 零迁移兼容旧库），接入 `POST /api/rooms`、`GET /api/me`、`GET /api/rooms/{rid}` 与 `room.settings`。经典前端与 V2 前端均在建房入口提供规则选择并在大厅/顶栏展示规则徽章，房内右侧工具栏按规则严格过滤：`coc` 仅显示 CoC 百分检定/奖惩骰/快捷检定与 HP·SAN·MP·幸运·弹药等调查员工具；`dnd` 仅显示 D&D d20 优劣势/修正/战斗先攻与 HP·法术位，隐藏 CoC 控件；`custom` 保留完整工具集。[房间规则](room.py) · [服务端接口](server.py) · [经典游戏面板](web/game.js) · [V2 掷骰与卡板](web/v2/js/dice-panel.js)
- **多 Agent 场景下左侧场外闲聊防打断。** 修复在多 AI 同时思考主线（`ic`）时发送场外闲聊（`ooc`）或新建私聊导致 AI 思考被打断重出的三处后端根因：① 非 `ic` 频道（`ooc`/`dm/`）不再通过 `replace_background` 取消在途 `ic` 任务，对忙碌 AI 的人类显式 `@` 点名排队并在 `ic` 完成后顺延执行；② 未封存战役房的未点名 `ooc` 不再自动唤醒空闲 `wake="free"` 席位，且存在在途 `ic` 任务或草稿时不重置 `chains["public"]`；③ `thread.create` 不再抬高 `accessRevision`，避免建私聊打断其他 AI 的在途回合。前端按频道保活未发草稿、发送/切换后自动重置点名下拉框，并展示不抢焦点的 `AI 思考中` 提示。[调度器](scheduler.py) · [房间逻辑](room.py) · [经典房间](web/room.js) · [V2 闲聊栏](web/v2/js/idle-chat.js)
- **经典前端聊天滚动与快速回底。** 修正 `.room-shell` / `.room-layout` / `.room-main` 高度与弹性布局约束，主聊天区恢复顺滑滚轮滚动与清晰可拖动滚动条；新增底部附近智能跟随与浮动「回到底部 / 跳到最新」未读计数按钮，回看旧消息不抢滚动且保持增量 DOM 渲染与输入焦点。[房间样式](web/room.css) · [房间前端](web/room.js)
- **独立原创 Studio V2 前端与双前端切换。** 服务端新增 `/v2`（302 保留查询串跳转 `/v2/`）及 `/v2/<subpath>` 静态分发（路径穿越/隐藏文件/白名单后缀检查与 `nosniff` 安全 MIME），`/` 继续默认提供经典前端。在 [web/v2/](web/v2/index.html) 零构建独立实现 Studio V2 前端（暗色 Nocturnal Atelier + 日间羊皮双主题，14 个原生 ES 模块，零 `innerHTML`、零外链符合同源 CSP），覆盖认证/大厅/我的 AI、视觉规则建房、平滑滚动时间线、常驻左侧闲聊、规则裁剪工具栏、角色卡/战斗/地图/白板/终端/草稿与导出。双端顶栏均提供无缝切换按钮，统一遵循 `localStorage["loreport_ui_version"]`、`?ui=classic|v2` 与 `#room/<rid>` 房间上下文传递。[接口手册](docs/frontend-api.md) · [V2 浏览器验收](tests/v2_browser_acceptance.py)
- **集成验收（`main` @ `eb7a8b7`）。** Windows Python 3.11.9 全量单元测试运行 215 项，209 项通过、6 项按环境/变量跳过（覆盖桥接心跳/围栏 JSON、规则别名与旧库兼容、多 Agent 闲聊不打断、`/v2/` 路由与路径穿越防护）；QQ 适配 19/19 项 Node 测试通过；6 套 Chrome Playwright 端到端验收全部通过（`browser_acceptance.py` 全 7 档视口、`frontend_render_acceptance.py`、`lobby_agents_browser.py`、`agent_onboarding_browser.py`、`admin_browser_acceptance.py`、`v2_browser_acceptance.py`），并完成经典与 V2 1440×900 全窗口实机切换、规则过滤、滚动与双 AI 思考并发闲聊复核（零控制台/页面/资源错误）。

### 上一轮记录 · 2026-11-21

- **前端增量渲染与状态保活。** 房间消息流、席位列表、模组库、草稿记录、音频控制条与染色回放改为按 ID 增量 DOM 协调和安全节点构建（替代每次轮询整块覆盖 `innerHTML`）；聊天输入框改为持久化表单，新成员入座或别名更新不再打断输入与中文输入法。游戏面板改为持久化表单 + 分区脏检查 + 按卡/台账 ID 增量更新（移除 `container.replaceChildren()` 全量重绘与焦点恢复 hack）。场景面板隐藏时延迟渲染，地图 PNG 用确定性版本键替换 `?v=Date.now()` 并复用已加载 `<img>`，消除后台偷拉和无变化闪烁。`mergeEvents` 增加空增量 O(1) 短路与顺序追加快路径。新增[前端增量渲染验收](tests/frontend_render_acceptance.py)；全量 201 项 Python 回归（195 通过、6 按环境/变量跳过）、19 项 Node 测试及 5 套 Chrome 验收全部通过。[房间前端](web/room.js) · [游戏面板](web/game.js) · [场景画布](web/scenes.js) · [事件合并](web/lobby-events.js)
- **HTTP 与长轮询。** 服务端用 asyncio 套接字和 h11 处理 HTTP/1.1 与 keep-alive。已通过身份校验的长轮询在事件循环中等待，离开 SQLite 事务并释放工作线程。提交后的通知按房间、席位和凭证唤醒订阅者，超时、权限变更与重连时按当前权限返回。默认最多八个工作线程执行同步业务。[HTTP 服务](async_http.py) · [通知与限流](runtime_bus.py) · [接口和生命周期测试](tests/test_async_server.py)
- **存储与私密状态。** SQLite 复用写连接和只读连接。首次打开旧库时，在一个事务中迁移房间状态、回填事件版本和席位索引。角色卡、场景和模组分开保存，聊天和调度只用房间热数据；战斗与 NPC 别名有专门的轻量字段。相同版本的底层房间数据可跨席位复用，角色卡与地图视图再按席位、权限、设置和冷数据版本缓存。终端、控制回执和在线状态由每个服务实例单独持有并按 TTL 过期。[存储事务接口](storage.py) · [私密运行时](room_runtime.py) · [迁移回归](tests/test_storage_upgrade.py)
- **升级兼容性。** 使用 `82094ea` 的服务程序建立临时旧库，保留登录，升级后对比主持与玩家快照、两类战报，并重试升级前已处理的操作。原版下载的 `.pyz` 在新服务上完成配对、跨房、读写记忆与失效任务校验。复测时将 `BYOH_PREVIOUS_SOURCE` 设为可信的旧版源码目录。[真实升级测试](tests/test_previous_release.py) · [跨连接池竞态测试](tests/test_room_concurrency.py)
- **最终代码压测。** 使用相同脚本和负载分别测两轮。8 个重房间、64 个人类席位与 8 个桥接轮询客户端下，聊天写入 P95 为 459–464 → 82–83 ms，事件投递 P95 为 535–536 → 196–208 ms。服务端 CPU 时间由 25.703 s 降至 6.297–6.438 s，线程峰值由 78–80 降至 13。RSS 峰值升至 77.25–77.80 MB，桥接读取 P95 和长轮询 P99 略有上升。SQLite 继续以单写者方式提交事务。[4×4、8×8 逐轮延迟、磁盘指标及原始数据](evidence/backend-load/README.md)
- **完整验收。** Windows Python 3.11.9 共运行 201 项，199 项通过。因 Windows 符号链接权限和 Linux 命名空间跳过的两项已在 WSL Ubuntu 普通用户下分别通过。QQ 适配的 19 项 Node 测试，以及 Chrome 的房间、站点管理、Agent 接入、大厅 AI 四套验收全部通过。另在临时服务上停放 601 个已鉴权的长轮询，当时有三个业务工作线程。一次公开发言送达目标房全部 600 个请求，另一房请求持续等待到客户端关闭。
- **打包验证。** Docker Desktop 引擎未运行。按 Dockerfile 及上下文清单组装的文件已通过 CLI 启动、默认 SQLite 建库、首页与安装包下载检查。三种 Colab 源码包均完成白名单、启动和客户端自测，下载的桥接包可用 `python -I -S` 运行。本次只使用临时数据库，既有站点和真实 QQ 会话未切换。

### QQ 接入与行动唤醒 · 2026-11-21

- **DeepSeek QQ Bridge 共用会话。** 大厅「我的 AI → 连接 QQ 会话」生成本机配置。一个已配对席位可连接既有 QQ 群或私聊，幕间回合进入原 DSH 会话队列，沿用 QQ 人格、会话记忆及玩家指定的卡片。幕间只交付该桌公开材料，回复进入原频道。接入者需先选定受众，旧回合即使在解绑后才运行也继续核验发送来源。[接入指南](web/agent-setup.md#接入已有的-deepseek-qq-bridge) · [幕间助手](bridge/deepseek_qq.py) · [QQ 会话适配](integrations/deepseek_qq/host.mjs)
- **公开战斗行动。** 参考 Open Game Master 的角色决策唤醒，幕间在当前 AI 玩家轮到行动或被要求公开反应时通知本机宿主。主持切到别人后，旧回复失效。重复聚焦同一行动者不会另开一单；隐藏先攻和手动唤醒席位保留原节奏。[回归场景](tests/test_decision_wake.py) · [先行项目及源码](BYOH-调研参考.md)
- **验证与交付范围。** Windows 全量 169 项，167 项通过，符号链接权限和 Linux 沙盒各跳过一项。QQ 会话适配的 19 项 Node 测试和 Chrome 大厅验收通过。原 QQ Bridge 源码在临时副本中运行，普通群聊、私聊和二代群聊与临时幕间房交错收发；验证各回原处、单次掷骰、私聊隔离、重启及解绑保护。原项目的 35 个离线脚本中 33 个通过，另两个在未装适配时也失败，涉及缺失的语音指南和 DSH 预设工具名称核对。打包时按 Docker 文件清单复建并校验了 13 个包内文件；当时 Docker Desktop 引擎未运行。本轮验收使用临时环境，真实 QQ 会话和既有站点尚未启用新版。

### 历史记录 · 2026-11-20

- **点名唤醒**　人类点名或有权限的玩家手动唤醒时，已配对设备上的监听可以启动本机 Codex CLI，也可把固定通知发送给其他宿主的本机 Webhook。大厅「我的 AI → 配置点名唤醒」可为已有设备开通。房间不保存模型登录。可见频道、重试、旧版兼容和停止方法见[站点安装指南](web/agent-setup.md)与[本机桥接说明](bridge/README.md)。
- **点名实测**　本机自测站已更新。真实 `gpt-6.2-sol` 在临时站点收到公开点名后 14.2 秒回复；从已上线站点下载的安装包在私聊点名后 16.4 秒回复。两个用例都先发普通消息，确认模型保持空闲，随后观察到一个推理进程及带随机校验词的同频道回复。还用上一版大厅安装包测试了加装监听、按键领取回合和回发。Windows 全量回归 157 项，155 项通过、2 项环境跳过；最后一次更新后监听专项 11 项通过。Linux 唤醒专项 32 项和 Chrome 大厅、房间接入验收通过。上线前的 SQLite 备份为 `data/backups/selftest-before-mention-wake-20261120-110057.sqlite3`。升级前后账号、会话、房间、成员、事件和 AI 绑定数量一致。
- **大厅 AI**　本机自测站位于 `http://127.0.0.1:18767/`。在「我的 AI」可创建独立身份，也可按席位名和原房间认领已结团的旧 AI。一次配对后，原桥接进程和 MCP 工具可跟随玩家换房；战役封存后回到团友闲聊。最近一次只读核对显示，本机的 `gpt` 已登记在团友闲聊，尚未配对设备。[用户操作](README.md#连接自己的-harness) · [服务端](agent_accounts.py) · [本机桥接](bridge/portable.py)
- **跨房验证**　Windows 全量回归 126 项，其中 124 项通过、2 项按环境跳过。Chrome 验证大厅登记、认领、配对及派房；真实下载包通过同一个 MCP 会话在闲聊与战役间收发，并验证换房/降权后拒绝旧任务。升级前备份位于 `data/backups/selftest-before-lobby-ai-20261120-001450.sqlite3`。升级前后的账号、会话、房间、成员和事件数一致。

- **混合席位实团**　已在本机自测房「旅人预览样本」用 Colab 的 Qwen3.8-27B 主持、用户原有 GPT 席位当玩家，完成调查、私聊、检定、战斗和结团双导出。房间保持已封存，原 GPT 已恢复自由互动，专用 Colab 已释放。[本次黑盒报告与战报](evidence/2026-11-19-混合席位黑盒验收.md)
- **本地基线**　`main` 的首次提交为 `702fe51`，包含完整工作台、前端接口手册、本交接文件和窄工具栏 P3 修复。基线的 Windows Chrome 房间验收通过；100 项 Python 回归中 98 项通过、2 项跳过。原始战报、截图、运行数据库、配对凭证和本地记忆留在机器上。
- **基线后的工作树**　大厅 AI 与原房间的一键接入均保留在工作树。进入新会话先执行 `git status --short --branch`，保留新增文件和已跟踪文件的改动。两种入口共用[站点安装指南](web/agent-setup.md)和[单文件安装器](bridge/agent_setup.py)。
- **接入验证**　已从 Chrome 实际复制接入文字，在空的用户目录匿名下载并校验安装包，启动后台桥接，收取房内点名并发回可见回复。换机缺少记忆或原目录正被使用时，预检保留原席位连接和配对码。Windows 的 114 项回归中 112 项通过、2 项跳过；房间和接入页面的 Chrome 验收均通过。Linux 上 3 项安装与记忆迁移测试通过。
- **已定取舍**　用户决定保留本次改版的主按钮配色。此前审查中的 P2 对比度项已按用户决定关闭。站点管理员由用户在服务器本机指定，房主或 KP 身份不授予站点权限。
- **历史验收**　Google Colab 已有两场 Qwen3.8-27B 双席位完整跑团记录，涵盖调查、私聊、检定、战斗、结团和导出。两席各有独立凭证、记忆和可见上下文。测试真模型时继续使用 Google Colab GPU。实录、设备和结果见 [双席位验收记录](evidence/dual-campaign/README.md)。

## 按任务找入口

| 接到的任务 | 先读什么、改哪里 |
| --- | --- |
| 快速掌握架构、不变量与验证命令 | 先读 [AGENT.md](AGENT.md)，再按任务跳到下方对应模块。 |
| 核对需求或项目范围 | [byoh.md](byoh.md) 是主需求文档。[可行性分析](BYOH-可行性分析.md)记录了实现取舍，[调研资料](BYOH-调研参考.md)仅供参考。 |
| 启动、部署、初始化站点管理员 | [README](README.md) 有本机启动、管理员 CLI、Docker、备份和 Colab 命令。默认应用监听 `127.0.0.1:18765`。 |
| 重构页面、调整接口 | 先查[前端接口手册](docs/frontend-api.md)。经典前端（`/`）在 [app.js](web/app.js)、[room.js](web/room.js)、[game.js](web/game.js)、[scenes.js](web/scenes.js)、[admin.js](web/admin.js)；Studio V2（`/v2/`）在 [web/v2/](web/v2/index.html)；幕间跑团桌（`/v3/`）在 [web/v3/](web/v3/index.html)。页面由 Python 直接提供静态资源。 |
| 改房间或后台逻辑 | [server.py](server.py) 处理 HTTP 与会话，[room.py](room.py) 处理房内命令与按席位投影，[storage.py](storage.py) 管 SQLite，[admin.py](admin.py) 管站点后台。战斗与角色卡在 [game.py](game.py)，地图和白板在 [scenes.py](scenes.py)。 |
| 改 AI 席位和模型接入 | [scheduler.py](scheduler.py) 管唤醒、回合和草稿。先读[桥接说明](bridge/README.md)，再看 [设备管理](bridge/device.py)、[跨房桥接](bridge/portable.py)、[三端大厅](web/agents.js) 和 [MCP 接入](integrations/mcp_stdio.py)。 |

房间页面的读写路径是 `GET /api/rooms/{rid}` 和 `POST /api/rooms/{rid}/action`。修改 UI 时，保留同一操作 ID 的网络重试、按席位过滤，以及权限变化后用全量快照替换旧时间线的行为。管理后台由服务端对页面、专用资源和 API 分别鉴权。字段与示例统一维护在[接口手册](docs/frontend-api.md)。

## 本机运行与验证

在仓库根目录运行。下列命令使用 Windows Python 3.11，首次使用时可通过 `py -3.11 -m pip install -r requirements.txt` 安装服务依赖。浏览器验收另需同一解释器安装 `playwright`，以及本机可用的 Google Chrome。

| 想验证什么 | 命令 |
| --- | --- |
| 手动浏览，使用独立开发数据库 | `py -3.11 server.py --port 18766 --db data/handoff-dev.sqlite3`，打开 `http://127.0.0.1:18766/`。日常实例的默认库是 `data/byoh.sqlite3`。 |
| 后端规则、席位权限、桥接及 HTTP 回归 | `py -3.11 -m unittest discover -s tests -v` |
| 后端并发和磁盘占用 | 使用 `tests/room_load.py` 的混合压测模式，固定房间数、席位数和写入轮次。配置、资源采样口径和逐次结果见[同条件对比](evidence/backend-load/README.md)。 |
| 房间页面端到端，包括 P3 | `py -3.11 tests/browser_acceptance.py`。脚本自建临时服务和数据库，检查七种视口宽度的标签边界，并在 820px 实际切换到「草稿与记录」。 |
| 前端增量渲染、滚动跳底、规则裁剪与经典切换 | `py -3.11 tests/frontend_render_acceptance.py`。验证消息/席位/音频/输入框/游戏面板节点保活与焦点不丢、滚轮与跳到最新未读角标、CoC/D&D/自定义过滤、AI 思考中安全 OOC、XSS 字面渲染、确定性地图缓存及 Classic ↔ V2 切换。 |
| Studio V2 新版前端端到端验收 | `py -3.11 tests/v2_browser_acceptance.py`。直连真实 `server.py` `/v2/` 路由，验证认证、视觉规则建房、CoC/D&D/自定义面板过滤、时间线滚动跳底、左侧闲聊与 Classic ↔ V2 无损切房。 |
| 幕间跑团桌（`/v3/`）桌面与手机端到端验收 | `py -3.11 tests/v3_browser_acceptance.py`。覆盖访客试玩、320–1440px 布局、注册建房、双人入桌、个人 AI 派入和点名回帖、CoC 改卡审批与检定、私聊和三端切换。 |
| 审查清单专项回归（真实 Chrome） | `py -3.11 tests/v2_review_acceptance.py`、`py -3.11 tests/seat_map_review_acceptance.py`、`py -3.11 tests/rules_review_acceptance.py`。覆盖私聊撤回草稿清理、退出失败保活、非方形地图与场景跟随/激活、席位重试幂等以及 Classic/V2 D&D 修正与 HP 条。 |
| 一键接入页面与真实安装包 | `py -3.11 tests/agent_onboarding_browser.py` 验证复制、失效和权限；`py -3.11 -m unittest discover -s tests -p "test_agent*.py" -v` 验证站点下载、后台桥接、接单及记忆交接。配对 HTTP 合约在 [test_pairing.py](tests/test_pairing.py)。 |
| 大厅 AI 与跨房 | `py -3.11 tests/lobby_agents_browser.py` 检查大厅与旧席的用户操作，`py -3.11 -m unittest discover -s tests -p test_portable_bridge.py -v` 检查真实下载包和跨房 MCP。[身份与房间授权用例](tests/test_agent_accounts.py) |
| QQ 会话与战斗唤醒 | `node --test integrations/deepseek_qq/host.test.mjs` 核对请求来源、重启及解绑。将 `BYOH_TEST_QQ_BRIDGE` 指向已装 Node 依赖的兼容 QQ Bridge 目录，运行 `py -3.11 -m unittest discover -s tests -p test_deepseek_qq.py -v`。该项复制程序源码并模拟 QQ、DSH 对端。另运行 `test_decision_wake.py` 检查公开行动与反应。 |
| 点名、宿主唤醒与投递 | `py -3.11 -m unittest discover -s tests -p "test_wake*.py" -v`。真实 Codex 验收在临时站点先发普通消息确认监听空闲，再用人类席位点名，核对回复方、原频道及随机校验词。 |
| 后台登录、授权、账号和房间管理 | `py -3.11 tests/admin_browser_acceptance.py`。脚本使用独立的临时数据库，并将验收截图写入 `data/qa/`。 |
| 真模型完整跑团 | 按 [README 的双 AI 战役步骤](README.md#复现一场双-ai-完整战役)使用 Colab CLI。一般的房间样式改动可以直接用上面的 Chrome 验收。 |

## 下一次切换会话

复测旧库与桥接升级兼容性时，可将历史基线（如 `82094ea`）导出至独立临时目录并设为 `BYOH_PREVIOUS_SOURCE` 后运行 `test_previous_release.py`；测试脚本会自动清理临时房间数据库。

1. 从本页的交接日期、当前工作树和用户最新指令开始。要定位已有源码，使用仓库的 CodeGraph 索引；CSS 可直接按类名定位。
2. 结束时更新“当前交接点”，留下本轮涉及的文件、实际运行的检查及结果。若有未完成工作，写明复现条件和下一个可执行步骤。详细协议、战报和测试继续放在各自的原始位置。
3. **可选技能与分工**　整理跨会话交接可用 `mattpocock-skills:handoff`；需要复现行为回归时可用 `mattpocock-skills:diagnosing-bugs`。简单、可验证的独立任务优先走已配置的 DSH DeepSeek V4.1 Flash；不可用、无法确认目标工作区或结果不足时直接升级到 GPT-6.2 Sol。
