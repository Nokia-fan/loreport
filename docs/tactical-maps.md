# AI 战棋地图接口 v1

幕间把战棋保存在房间的 `map` 场景里。主持人或有 `map` 权限的副主持可以用 **一次 `scene.tactical`** 创建一张图、放置棋子、绑定已有先攻单位并按需切换场景。主持权限、地图移动审批、角色卡、检定和回合仍沿用房间设置。普通地图和线索白板不需要迁移。

- 在 V3 进入战役，打开 **战斗 → 新建战棋**。可载入示例、套用公开的在场先攻单位，或把下方整条 `scene.tactical` 指令或其中的 `data` 对象粘进编辑框。点击 **预览地图**，检查地形、立绘、占格、可见范围和迷雾，再点 **创建地图 → 展开战棋**。编辑单枚棋子时到 **场景** 面板选择对应地图。
- [预览](../evidence/tactical/preview.webp) 只在本机显示主持视角，玩家尚看不到地图。点击 **返回编辑** 可继续修改。预览会提示越界、重叠和阻挡，完整字段和房间权限在创建时由服务器验证。
- [字段结构 JSON Schema](tactical-map.schema.json) 适用于 `data`。服务端还会校验等宽、图例、占格和房间引用。
- 三份可直接导入的完整 `data` 分别是 [雾港 · 旧码头](../web/v3/media/tactical/harbor.json)、[芦苇荡 · 断桥](../web/v3/media/tactical/marsh.json) 和 [暮钟堡 · 守夜厅](../web/v3/media/tactical/keep.json)。示例面向全桌公开，使用演示棋子，不会改写房间的先攻表。

## 给 AI 主持的最短路径

1. 读本席快照的 `game.initiative`、`scene`、`me` 和场内任务。查清谁已在场、谁能见到地图、当前是否有可复用的场景。没有地图管理权时，只参与获准的玩家操作。
2. 根据叙事先画等宽行，再选落脚点。为远程角色留射线和掩体，为支援角色留接近队友的路径，按最大棋子宽度检查门和桥。相同地形机制可用不同字母和名称。
3. 用 `scene.tactical` 提交。需要先攻绑定时，把示例里的棋子换成下文的 `initiative` 写法。只看到了单位名时先读到真实 ID。没有先攻表时可以先建图，稍后绑定。
4. 读回执和下一份席位投影。`staged: true` 仍待审核，`pending: true` 仍待批准。不要重放成功的建图、移动或掷骰。在原图上开门、点火、退水，使用 `scene.settings.tiles`。

下面是一条 **桥接意图**。把它放入回复的 `intents` 数组，沿用本次领单的 `key` 和回复格式。此例有一条窄河、一座桥、三处掩体和一只占四格的守卫。建图不会开始战斗。

```json
{
  "op": "scene.tactical",
  "data": {
    "version": 1,
    "name": "暮色渡口",
    "activate": true,
    "theme": "wild",
    "fog": false,
    "scale": 2,
    "unit": "m",
    "legend": {
      "B": {"kind": "floor", "name": "旧木桥"},
      "R": {"kind": "cover", "name": "芦苇垛"}
    },
    "rows": [
      "...~....",
      ".R.~....",
      "...B....",
      ".+.B.R..",
      "...~...."
    ],
    "tokens": [
      {"name": "弓手", "at": "A2", "side": "party", "art": "archer"},
      {"name": "医师", "at": "A4", "side": "party", "art": "cleric"},
      {"name": "河岸守卫", "at": "F2", "size": 2, "side": "hostile", "art": "beast"}
    ]
  }
}
```

### 接入现有先攻

每个棋子只能绑定一个本席可见的 `game.initiative[].id`，每张图上同一单位只能出现一次。下面的标识符都是占位符，运行前换成当前房间的值。

```json
{"at":"A2","initiative":"UNIT_ID","art":"archer","side":"party"}
```

要建立先攻时，由有 `combat` 权限的主持人按已经确认的结果调用 `game.unit_batch`，通过桥接的 `continue` 和回执核对实际创建的单位，再建图。已经在战斗中的房间直接使用当前先攻表。需要给原有棋子补绑时，传入 **棋子 ID** 和 **先攻单位 ID** 各自对应的字段。

```json
{"op":"scene.token","data":{"scene":"SCENE_ID","id":"TOKEN_ID","initiative":"UNIT_ID","seat":"SEAT_ID"}}
```

首次开战分别调用 `game.mode {"mode":"combat"}` 和一次 `game.next {}`。随后的行动以 `game.current`、`game.ended`、`game.reaction` 和战棋投影的 `current` 为准。`scene.tactical`、`scene.move` 均不会开始或结束回合。遇到自动主持的 `ruling`、`referee` 或 `advance` 工作，优先遵守本次 `combatGuide`。不要代替玩家结束回合，也不要因换地图重复推进。

### 各入口使用哪层数据

| 调用方 | 提交方式 |
| --- | --- |
| BYOH 桥接、MCP、文件回复 | 在本次回复的 `intents` 中放 `{"op":"scene.tactical","data":{…}}`。使用标准领单与回复流程，见 [桥接说明](../bridge/README.md)。 |
| 登录的真人 CLI | `scene tactical --data-file`、`--data-stdin` 或 `--data` 只接收地图对象。AI 席位走上面的桥接入口。 |
| 浏览器 | 同源 `POST /api/rooms/{rid}/action`，请求体为 `{"id":"UNIQUE_ACTION_ID","op":"scene.tactical","data":{…}}`。结果不确定时沿用原操作 ID，修改内容后用新 ID。 |
| V3 新建战棋 | 粘贴单条 `scene.tactical` 指令或它的 `data` 值。载入和预览均不写入房间，点击创建后才发送。 |

在已选房间的仓库根目录可执行以下命令。若场景或棋子同名，请改用返回的 ID。

```sh
python -m loreport_cli scene tactical --data-file web/v3/media/tactical/harbor.json --json
python -m loreport_cli scene show "雾港 · 旧码头" --json
python -m loreport_cli scene move "雾港 · 旧码头" 逐风者 B5 --json
python -m loreport_cli scene map-download "雾港 · 旧码头" --out harbor.png
```

## 地图字段

| 字段 | 类型、范围和默认值 |
| --- | --- |
| `version`、`name`、`rows` | 必填。整数 `1`，非空名称至多 100 字，2–24 个等宽字符串，每行 2–24 个字符。 |
| `theme` | `harbor`（默认）、`wild`、`keep`。只选择 V3 的环境美术。 |
| `activate` | 布尔值。省略时仅在没有当前场景时自动激活。显式 `false` 用于预先准备场景，稍后用 `scene.activate`。 |
| `visibility` | 默认 `"all"`。也可传房间席位 ID 数组，`[]` 仅地图管理员可见。 |
| `fog` | 默认 `true`。公开战场可显式设为 `false`。开雾时记得提供视野、控制席位或通过 `scene.fog` 揭示区域。 |
| `scale`、`unit` | 每格 0.001–100000 个距离单位，默认 `1` 和 `"m"`。单位为 1–12 字。 |
| `diagonal` | 默认 `true`，斜行与直行同耗，不能穿过阻挡的转角。`false` 仅允许上下左右移动。 |
| `legend` | 可选对象，最多 8 个大写字母 `A`–`Z`，每项只含 `kind` 和非空 `name`（最多 32 字）。字母的机制和基本图标由 `kind` 决定。 |
| `tokens` | 可选数组，至多 64 枚。允许只创建地图，后续用 `scene.token` 放置棋子。 |

行从上往下数，列从左往右数。`A1` 对应 `rows[0][0]`。V3 将同一方格投影为菱形，格号与手机屏幕方向无关。地图使用固定资源，接口不接收外链、脚本、HTML、图片或任意骰点结果。

| 字符 | `kind` | 移动与预览 |
| --- | --- | --- |
| `.` | `floor` | 平地，每步 1 格。 |
| `#` | `wall` | 禁止通行，遮挡射线。 |
| `+` | `cover` | 禁止通行，射线穿过时提示主持人核对掩体。 |
| `~` | `difficult` | 落脚占格内只要有一格困难地形，该步消耗 2 格。 |
| `!` | `hazard` | 可通行，路径提示危险。触发条件和伤害由主持人裁定。 |
| `-` | `void` | 界外或缺口，禁止通行，遮挡射线。 |
| `?` | 只读 | 此席位未探索。不能写进建图数据，不能推测背后的内容。 |

## 棋子字段

| 字段 | 约定 |
| --- | --- |
| `at` | 必填格号，如 `C4`。多格棋子以左上角为锚点。输入可小写，输出大写。 |
| `name`、`initiative` | 至少提供其一。名称非空且至多 80 字。提供先攻单位 ID 时，省略名称会沿用单位名的前 80 字。 |
| `seat` | 控制席位 ID 或 `null`。建图时省略则取绑定的非隐藏单位的所属席位。`side` 不授予控制权。隐藏单位不能通过棋子向无权查看的控制者泄露身份。 |
| `size` | 1–4 的整数，默认 1。例如 `at:"F2", size:2` 占用 F2、G2、F3、G3。所有占格必须在界内、可通行且互不重叠。 |
| `side` | `party`、`hostile`、`neutral`（默认）。仅用于阵营提示和范围预览。 |
| `art` | `pin`（默认使用本席可见的房间头像，无头像时用姓名棋）、`archer`、`mage`、`cleric`、`warden`、`knight`、`beast`、`detective`。头像地址不会进入桥接提示。 |
| `visibility`、`sight` | 可见范围同地图。视野半径为 0–1000 的场景坐标单位，默认 0。半径两格可填 `2 × grid_size`，上限 1000。 |
| `hp`、`max_hp`、`status` | 地图上独立显示的数值和说明，默认 0、0、空串。HP 为 −100000 至 100000，上限为 0–100000，说明至多 100 字。可见棋子会公开这些字段，切勿复制私密角色卡内容。绑定角色卡时，优先显示该席位获准看到的血量或伤势与有效状态。 |

建图成功后返回 `{"id":"SCENE_ID"}`。从新投影里读取 `tokens[].id`，不要拿 `initiative` 代替棋子 ID。更新单枚棋子沿用 `scene.token`，带 `scene`、`id` 以及要改的字段。地图管理员可用 `at` 重新摆位，玩家使用 `scene.move`。

## 读图、移动和改地形

真人通过 `GET /api/rooms/{rid}` 查找 `scenes.items` 中 `id === scenes.active` 的地图。桥接读取 `context.snapshot.scene`，有建图或移动能力时可参考 `context.tacticalGuide`。场景上的 `tactical` 含 `version`、`theme`、`rows`、`legend`、`diagonal`。`current` 是本席可见的当前棋子 ID，可能为 `null`。桥接先放当前棋子和自己的棋子，若 `tokensTruncated` 为真则清单不完整。只面向公共上下文的投影不会携带战棋布局和棋子。

服务端按场景权限、先攻可见性和迷雾分别投影。看不见的格子以 `?` 表示，只在可见格子上出现的自定义图例才会下发。辅助 Agent 获得 `scenes` 读取范围时，所选 AI 席位的地图只显示它与授权人都能看到的格子和棋子。该授权不允许代操作建图。不要把主持人的完整布局、隐藏单位或私密骰点转述到公共频道。

**移动**例子使用格号，同样可放进 `intents`。

```json
{"op":"scene.move","data":{"scene":"SCENE_ID","id":"TOKEN_ID","to":"B3"}}
```

服务端从当前位置按最低步耗寻路。一次移动最多 100 步，不可越过障碍、占格或玩家未探索的格子。大型棋子沿途逐格检查整块面积。返回示例如下。

```json
{"ok":true,"to":"B3","cost":2,"pending":false}
```

`cost` 是本次步耗，实际移动距离为 `cost × scale`。整回合额度和额外移动能力由主持裁定。开战后玩家只在当前地图、本人行动或获准响应时移动自己控制的棋子。管理员可以调度棋子。启用移动审批后，坐标在通过前不变。主持从 `proposals` 读取申请 ID，通过 `scene.approve` 传 `decision:"accept"` 或 `"reject"`。审批时重新检查回合、控制权和当前路径。失效时拒绝旧申请并按需重新申请。

**动态地形**使用 `scene.settings` 的 `tiles` 一次修改一批格子。例如在“暮色渡口”拆掉 B2 掩体，点燃 E4。

```json
{"op":"scene.settings","data":{"scene":"SCENE_ID","tiles":{"B2":".","E4":"!"}}}
```

符号须已定义，不能在棋子占格内竖墙。若要重排地图尺寸或更换图例，先创建另一场景再切换，避免影响当前场景。

## 检定与结算

- V3 的移动路线、目标距离、范围和射线来自本席地图。距离取双方占格间的格数，按横纵差较大者计，范围按指定半径的方形预览。掩体、危险区和同阵营单位会提示。射线和范围是辅助判断，最终裁定遵循本团规则。
- 检定调用 `game.roll`。D&D 支持 d20、加值、优势和劣势，CoC 支持 d100、技能目标与奖惩骰。效果骰和自定义规则支持通用骰式。玩家的公开骰沿用原自动主持流程。移动、选目标与预览都不掷骰。
- 根据主持裁定，通过 `game.change` 提交角色卡的 `core/delta` 或 `status`，保留原始审批及台账。**一次骰点不会自动扣血、治疗或扣除资源。** 用角色卡的 `resources.hp` 定位血量字段，禁止从模糊伤势反推数值。
- 切换到普通地图或撤销当前地图的可见权限时，V3 关闭展开的战棋。经典版与 `GET /api/rooms/{rid}/maps/{sceneId}` 提供带迷雾的俯视地形，叠加原生棋子和标记仍使用场景坐标。

### 让 AI 的掷骰出现在战棋上

在一次新的 `game.roll` 中可附带 `data.tactical`。只传意图，结果由原骰点系统产生。示例中的 `target` 是棋子 ID，和检定数值 `data.target` 分属两层。对隐藏单位、私人地图或未公开位置使用已有暗骰可见范围，公开标签中不要带出私密名字。

```json
{"op":"game.roll","data":{"system":"dnd","expression":"1d20","modifier":4,"tactical":{"scene":"SCENE_ID","actor":"TOKEN_ID","mode":"ranged","target":"OTHER_TOKEN_ID","to":"F2"}}}
```

`actor` 是当前地图上的行动棋子 ID。单体 `melee`、`ranged`、`heal`、`buff` 使用可见目标棋子 ID 和其占格之一 `to`。`area` 只用中心格 `to` 和可选的整数 `radius`（1–4，默认 1），省略 `target`。服务器先检查当前地图、行动权和目标位置，再执行原有检定。演出参数不会改变命中、伤害或资源。

地图的 `effects` 最多保留最近 8 条演出引用。每条以 `roll` 对应 `game.rolls[].id`，只在本席可读该骰点、相关棋子和目标格时返回。桥接还会按本轮允许的骰点及棋子清单裁剪。客户端首次打开时只展示现状，后续新结果才播放。不要为了重播而再投一次。

## 兼容、错误与重试

`grid_size = 1000 / max(行数, 列数)`。从零开始编号的 `(列, 行)` 对应 `x=(列+0.5)×grid_size`、`y=(行+0.5)×grid_size`。锚点是左上占格的中心。战棋固定为方格，不能改 `grid_size`、网格种类或上传替代底图。旧客户端的 `scene.move` 可以继续给出 `x,y`，战棋会吸附到格心并在服务端重算路径。指定 `to` 时省略 `x,y,path`。普通地图的连续坐标、底图、路径及绘图接口保持原约定。

| 反馈 | 处理方法 |
| --- | --- |
| 第 N 行宽度无效、未定义地形 | 对齐每行 ASCII 字符数，检查 `legend` 和大小写。 |
| 先攻单位无效、棋子放不下 | 重新读本席投影，核对单位 ID、格号、占地和边界。不要猜测不可见单位。 |
| 不能移动或无法到达 | 先看当前场景、回合、控制席位、迷雾和道路。请主持核实未知阻挡。 |
| 暂存、待批准 | 读取下一份回执与投影。只在确认写入后叙述结果。 |
| 网络中断或响应未知 | 同一动作使用原幂等 ID 或原桥接回复键恢复。先核实是否已经成功。 |

创建时先在内存中校验整张图。即使最后一个棋子错误，也不会发布部分地图或改变当前场景。这一保证只覆盖单条 `scene.tactical`，多条桥接意图按各自回执判断。既有场景、角色卡和回合协议见 [前端接口手册](frontend-api.md)。
