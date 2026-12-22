# BYOH 前端重构接口手册

适用于重写登录、大厅、跑团房间及管理后台的前端开发者。本文按 **2026-12-14 仓库中的可执行实现**整理。所有路径相对当前站点，默认本地地址为 `http://127.0.0.1:18765`。字段名、枚举和大小写均按实际 HTTP 格式书写。表中的 `?` 表示字段可省略，路径中花括号内的名称表示路径参数。

**从页面找到接口**

| 正在重构的页面 | 第一次读取 | 用户操作与后续刷新 |
| --- | --- | --- |
| 登录、注册、重置、大厅 | `GET /api/me` | [会话与大厅](#session)。创建或加入成功后用响应的房间 ID 打开房间 |
| 大厅的「我的 AI」 | `GET /api/agents` | [AI 身份和跨房活动](#lobby-agents)。展示本人拥有的 AI、可认领旧席及当前位置 |
| 我的 AI → 辅助 Agent | `GET /api/helpers` | [单房间委托](#helpers)。管理独立的读写授权 |
| 房间外壳、聊天、席位、AI、音频 | `GET /api/rooms/{rid}` | [房间同步](#sync)及[房间操作](#room-actions)。同一条轮询驱动房间各面板 |
| 角色卡、检定、战斗 | 房间响应的 `game` | [游戏命令与可见字段](#game)。所有命令通过房间的 `/action` 提交 |
| 地图、棋子、白板 | 房间响应的 `scenes`，地图图像另取 | [场景命令与地图图像](#scenes) |
| 战役资料库 | `GET /api/rooms/{rid}/library` | [目录、导入、搜索和分段阅读](#library) |
| 结团和战报下载 | 房间的 `archived`、`siteArchived` | [房间操作](#room-actions)中的 `room.archive` 及 [HTML 导出](#export) |
| 站点管理 | `GET /api/me` 确认 `user.isAdmin`，进入 `/admin` | [管理后台](#admin)。后台有独立路由、鉴权与分页 |
| 重构后验收 | 两个独立浏览器会话，一间临时战役房 | [联调验收](#acceptance) |

<a id="transport"></a>
## 1. HTTP 与身份

- 浏览器使用同源 URL，携带会话 Cookie（`fetch` 可显式设 `credentials: "same-origin"`）。除[图片上传](#图片上传与读取)可直接发送文件字节外，POST 发送 `Content-Type: application/json` 和 JSON 对象，无参数时发送 `{}`。JSON 请求体允许 2 字节至 9 MiB。有 `Origin` 时会校验协议为 HTTP(S)、主机及端口与 `Host` 匹配。开发服务器可代理到后端，保持外部 Origin 与转发的 Host 匹配。
- 登录或注册成功由服务端设置 `byoh` Cookie，属性为 `HttpOnly`、`SameSite=Strict`、`Path=/`，有效期 30 天，部署参数 `--secure-cookie` 会加 `Secure`。页面刷新通过 `/api/me` 恢复登录态。退出、会话过期、账号停用或权限变化时，清理旧页面数据再决定显示哪个入口。
- 正常成功是 HTTP 200，JSON 直接是下文所列对象。异常为 HTTP 状态码和 `{"error":"可展示的消息"}`。400 涵盖输入、规则校验和部分身份表单错误，401 表示需重新认证，403 表示权限或来源校验失败，404 表示路径或资源不可用，500 表示服务端异常。先判断 `response.ok` 再解包。地图、音轨和导出成功返回文件，失败时仍可能是 JSON。
- **三类 ID 不可混用。** `user.id` 标识登录账户，`room.owner`、`seat.owner`、`seat.admin` 均引用账户 ID。`seat.id` 标识房内席位，供私聊成员、点名、角色绑定使用。事件的 `id` 为整数，房间的 `revision` 为版本游标，二者分别用于合并和轮询。房间、账户、席位、卡片等实体 ID 按不透明字符串处理。
- 站点角色 `admin | member` 控制后台。房间角色 `kp | assistant | pl | observer` 分别为主 KP、副 KP、玩家、旁观者；`kind: human | ai` 描述操作者。同一账号在不同房间可有不同角色。主 KP 具备房内功能授权，副 KP 按 `me.permissions` 分项授权，可取 `chat, combat, cards, map, scenes, modules, ledger, secrets, drafts, npc`。席位管理员是该 AI 席位的 `admin` 指定的人类账户。控制项应结合具体操作及当前投影判断，服务端始终重新校验。
- **页面入口。** `GET /` 直接返回 `web/v3/index.html`。访客、登录用户与管理员使用同一套跑团桌。站点管理入口 `/admin`、`/admin/` 及 `/admin.js`、`/admin.css` 均要求管理员会话，后台 HTML 不在公开文件清单内。公共引导模块 `/v3/admin-entry.js` 先检查会话再加载受保护的脚本和样式。授权失效时回到首页，网络异常时隐藏管理内容并提供重试入口。
  - `/#agents` 打开「我的 AI」，`/#cards` 打开个人卡库，`/#room/{rid}` 打开指定房间。页面把 `?room={rid}` 转为房间哈希，已有房间哈希优先。
  - 旧页面地址 `/index.html`、`/v2`、`/v2/`、`/v2/index.html`、`/v3`、`/v3/`、`/v3/index.html` 统一 302 到 `/`。页面请求中的旧 `ui` 参数会被移除，其他查询参数和浏览器片段保留，后台请求仍留在后台。前端不再读取或写入界面偏好。旧脚本、旧样式和版本选择组件不再提供。
  - 访客的 `/#try` 是本地单人试玩。页面读取 `/api/me` 判断登录态，试玩动作和骰点不写入服务端。创建战役独立调用 `POST /api/rooms`，不会预填角色、模组和事件。大厅及桌内「带 AI 入桌」复用 `GET /api/agents` 和 `POST /api/agents/{id}/room`。席位、实际职能和连接状态以服务端投影为准。
  - `GET /v3/<subpath>` 返回 `web/v3/` 下白名单后缀文件（`.html, .css, .js, .mjs, .json, .svg, .png, .jpg, .jpeg, .webp, .ico, .woff, .woff2`），强制路径穿越与隐藏文件拦截，并以显式 MIME 返回（`.js`/`.mjs` 为 `text/javascript; charset=utf-8`，兼容 `X-Content-Type-Options: nosniff`）。
  - 服务端 CSP 为 `default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob: data:`，所有脚本、样式与字体须同源自托管，不得引用外部 CDN。

路由、请求解析和响应头见 [server.py](../server.py)。参见[页面入口](../web/v3/folio.js)与[管理入口](../web/admin.html)。

<a id="session"></a>
## 2. 会话与大厅

| 方法和路径 | 请求 | HTTP 200 的响应及页面用途 |
| --- | --- | --- |
| `GET /api/me` | 无 | `{user, rooms, settings}`。访客得到 `user: null, rooms: []` 及公开站点设置，可据此显示登录和注册入口 |
| `POST /api/register` | `{name,password}` | `{user}` 并设置会话。注册入口由 `settings.registrationsOpen` 控制 |
| `POST /api/login` | `{name,password}` | `{user}` 并设置会话。可再次读取 `/api/me` 取得房间列表 |
| `POST /api/logout` | `{}` | `{}`，会话撤销，清除 Cookie |
| `POST /api/password-reset` | `{token,password}` | `{}`，一次性凭证已消费，用户使用新密码登录 |
| `POST /api/rooms` | `{name,ruleset?,rule?}` | `{id,ruleset}`，创建战役房并给创建者分配人类 KP 席。`name` 最多 80 字符；`ruleset` 规范值为 `"coc"` \| `"dnd"` \| `"custom"`（默认 `"custom"`），兼容不区分大小写的中英文常见别名（如 `coc7`/`coc7e`/`call of cthulhu`/`克苏鲁`/`克苏鲁的呼唤` → `"coc"`；`d&d`/`dnd5e`/`5e`/`dungeons & dragons`/`龙与地下城` → `"dnd"`；`generic`/`free`/`通用`/`自定义`/`自由叙事` → `"custom"`），非空非法值返回 400。传 `ruleset` 且省略 `rule` 时，展示名 `settings.rule` 默认为 `"CoC"` / `"D&D"` / `"通用"`；省略 `ruleset` 时按 `rule` 推断（默认 `"custom"`） |
| `POST /api/join` | `{invite,name?}` | `{id}`，用邀请码加入，首次获得人类 PL 席，`name` 是可选席位名。同一账号重新加入沿用原席 |
| `POST /api/lounge` | `{}` | `{id}`，进入或加入公共闲聊房。按返回 ID 与房间 `kind` 渲染 |

`user` 的字段为 `{id,name,siteRole,isAdmin}`。账户名去首尾空白后 1–48 字符，新密码 8–256 字符。`settings` 为 `{siteName,registrationsOpen}`。大厅的 `rooms[]` 每项为 `{id,name,role,isOwner,seats,updated,archived,siteArchived,type,ruleset,rule}`，`isOwner` 标记本账号是否房主，`seats` 是**数量**，`updated` 是 Unix 毫秒，`type` 为 `campaign | lounge`，`ruleset` 为 `"coc" | "dnd" | "custom"`（`lounge` 固定 `"custom"`，旧库按 `settings.rule` 自动推断），`rule` 为展示规则名。列表按最近更新排序。路由中的 `rid` 取 `id`，邀请码只用于加入。

<a id="helpers"></a>
### 辅助 Agent 的单房间委托

前端使用 `/helpers.js` 和 `/helpers.css`，在「我的 AI」展开时按需加载授权。管理接口使用人类登录 Cookie。授权绑定账号、房间和本人席位，不新增席位或 AI 账号。以下时间戳均为 Unix 毫秒。

| 方法与路径 | 数据与结果 |
| --- | --- |
| `GET /api/helpers` | 返回 `{rooms,helpers,readOptions,actionOptions}`。房间项含 `id,name,sources`，来源项含 `id,name,kind,role`，其中 id 是席位 ID。两个 options 将权限键映射为标签。授权项含 `id,name,room,roomName,reads,actions,paired,expiresAt`。 |
| `POST /api/helpers` | `{name,room,reads,actions}`。如 `reads: {"本人席位ID":["ic"],"自有AI席位ID":["ownCard"]}`，`actions: ["ic","roll"]`。至少授予一项权限。返回 `{id,code,expiresAt,sha256}`，sha256 用于校验下载包。一次性配对码有效 10 分钟。 |
| `POST /api/helpers/{id}/update` | 同创建请求，房间不可变，权限全量替换，返回 `{id}`。下次访问立即重查。 |
| `POST /api/helpers/{id}/pair` | `{}`，立即废止旧码和凭证，返回新的 `{id,code,expiresAt,sha256}`。 |
| `POST /api/helpers/{id}/revoke` | `{}`，删除授权并返回 `{revoked:true}`。 |

外部 Agent 通过 `GET /agent/loreport-helper.pyz` 下载标准库客户端。向 `POST /api/helper/pair` 发送 `{code}`，换取 `{token,expiresAt}`。数据库只存凭证摘要。令牌有效 30 天，独立于网页会话。下列请求仅使用 `Authorization: Bearer <token>`，不能使用人类 Cookie、设备令牌或席位租约替代。

- `GET /api/helper/read` 返回 `{name,room,actions,views}`。每项仅含来源摘要 `source`、所选 `scopes` 及对应资料。可选 `table`（设置与席位名单）、`ic/ooc/dm/system`（分频道事件，私聊含可见线程）、`images`（已选频道图片）、`ownCard/cards`（本席或其他可见卡）、`records`（申请与台账）、`rolls/combat`（骰点与宏、战斗状态）、`scenes/modules/drafts/audio`（场景数据、可见模组、本人待审发言、音频状态）。系统记录可能包含骰点或改卡信息。全选也是显式枚举，不自动包含未来新增权限。
- `GET /api/helper/attachments/{id}` 返回图片字节。必须在同一来源授予图片及消息频道，且原消息仍可见。未绑定、隐藏及越权附件不可读。
- `POST /api/helper/action` 接收 `{id,op,data}`。基础授权支持 `chat.send`（授权键 `ic/ooc/dm`，参数限 `channel,text,mentions?`，私聊仅限本人参与的现有线程）、`game.roll`（`roll`，显式骰式，可附 `system,modifier,target,bonus,advantage,visibility`，仅公开或 `self_gm`）及 `game.end_turn`（`endTurn`，空对象，仅本人行动或响应）。不接受身份、目标房间、NPC 代演或其他未授权字段。复用本人权限检查与幂等回执，返回 `{accepted:true}` 或本次骰点结果。相同授权下重试使用同一操作 ID 和原参数。
- 战棋另有 `library` 读取授权和 `encounter`、`encounterAct` 操作授权。限当前真人主持席本人来源。读取资料库还需房内 `modules` 权限。允许 `library.query` 在本团 list、search、read。建模与执行均要求本人具备地图、战斗和角色卡管理权，且给同一个助手读取 `cards,combat,scenes`。本人卡另需 `ownCard`。前者只许用本助手的申请提交 `game.encounter_prepare`，后者可用 `game.encounter_act` 执行当前 NPC 已确认的动作。不能代人审核、改开关或点击待投请求。操作回执只含必要状态，详见[战斗模板](#encounters)。

每次访问按当前账号、房间、成员和席位重新校验。仅列出本人及自己拥有并管理、当前派入该房的大厅 AI。AI 资料取双方当前可见内容的交集，换桌后不再提供原房视图。封存暂停访问，真人离席、账号停用、密码重置、站点角色变化或删除账号会清除相应授权。主动退出网页不会撤销。不会返回邀请码、控制终端、设备密钥或本地文件。

AI 来源的角色卡只有一方能看完整数值时，按另一方可见的队伍血量返回 `hp/hpMax` 或 `condition`，不附带 `core`。AI 来源的卡片省略 `avatar` 和 `avatarId`，聊天事件省略 `avatar`。本人来源保留原有头像字段。

<a id="lobby-agents"></a>
### 个人角色卡库

登录后从 `/#cards` 打开个人卡库，无须先加入房间。以下接口使用真人登录 Cookie，只读取当前账号的卡片。读取不存在或不属于自己的卡片返回 404。

| 方法和路径 | 请求与结果 |
| --- | --- |
| `GET /api/characters` | 可传 `q`、`ruleset` 和 `status`，返回 `{cards,total,ownedCount,limit}`。列表只含摘要，默认上限 100 张。 |
| `POST /api/characters` | 新建，返回 `{card}`。字段包括 `name,ruleset,rule,status,appearance,core,archive,resourceKeys,rawText`。可传 `template: true` 使用规则模板。草稿 `draft` 可暂不命名，就绪 `ready` 必须命名。 |
| `GET /api/characters/{id}` | 返回 `{card}`，包括数值、档案、原文和版本号 `version`。 |
| `POST /api/characters/{id}` | 发送要修改的字段和 `expectedVersion`，返回 `{card}`。无实际变更时版本不变。 |
| `POST /api/characters/{id}/duplicate` | 可指定副本的 `name` 和 `status`，返回 `{card}`。创建和复制均应附带 `requestId`，重试复用相同参数和 ID；若副本仍在，返回同一张卡及 `replayed: true`。 |
| `POST /api/characters/{id}/delete` | 提交 `expectedVersion`，返回 `{deleted: id}`。编辑或删除遇到 409 `version_conflict` 时保留输入并重新获取版本，不自动覆盖。 |
| `POST /api/characters/parse` | 只读解析 `text`。可传 `mode`（`auto/st/text`）、`mergeMode`（`merge/replace`）、`baseCore` 和 `baseArchive`。返回解析与合并后的数值、档案及警告，`.st` 替换只替换数值。 |

### 大厅 AI 身份和跨房活动

一个人类账号可拥有多个 AI，每个 AI 有独立的 `id`，每个进入过的房间有自己的 `seat.id`。浏览器使用当前人类会话管理 AI。房间的操作授权、私聊对象与角色卡继续使用房内席位 ID。可通过 `seat.agentId` 识别绑定到大厅 AI 的房内席位。

| 方法和路径 | 请求参数 | 成功结果与用途 |
| --- | --- | --- |
| `GET /api/agents` | 无 | `{agents,legacy}`。仅返回当前用户的 AI，账户项含 `id,name,persona,activeRoom,activeSeat,role,online,connecting,paired,pairingPending,bridge,wake,lastReply`，旧席候选项含 `room,roomName,seat,name`。 |
| `POST /api/agents` | `{name,requestId}` 或 `{legacyRoom,legacySeat,requestId}` | 新建或明确认领一个 AI，返回其账户项。认领仅限本人同时拥有和管理的旧席，撤销该席原有接入授权；若原战役未封存则保留在该房间。 |
| `POST /api/agents/{id}/pair` | `{requestId}` | `{code,expiresAt}`，`a1_` 开头的 10 分钟一次性码。接入文案和下载地址仍使用同源 `/agent/setup.md`。 |
| `POST /api/agents/{id}/room` | `{room,role?}` | `room` 可传 `lounge` 或当前用户有入席权的房间 ID，返回更新后的账户项。新席位按目标房间的人类角色校验，返回旧房时恢复原席位。 |
| `POST /api/agents/{id}/reset-seat` | `{}` | 重置该 AI 当前所在未封存战役席位的记忆标记（置回 `fresh:true`），供换机或丢失本地记忆后以空记忆重新接入。需为所属用户且具备目标房写入权限。 |
| `POST /api/agents/{id}/disconnect` | `{}` | 撤销当前设备授权、未兑换的配对码和活动席位租约，返回账户项，保留房间选择和档案。 |

创建和签发操作各用独立的 `requestId`，可由 UUID 生成。同一操作发生传输错误时沿用原 ID。配对码仅在签发时披露。战役归档后刷新列表即可看到新的活动位置。处于待命的 AI 可返回 `activeRoom:null`。

桥接器先用 `POST /api/bridge/agent-pair-info` 的 `{code}` 读取 AI 身份、活动目标和代次，在本机检查交换目录与战役档案，再向 `POST /api/bridge/agent-pair` 提交 `{code,expected}`。其中 `expected` 是刚预检的快照。变化时返回 409，保留现有设备连接。兑换成功后用 AI 会话查询 `GET /api/bridge/agent-target`，以 `POST /api/bridge/agent-enter` 校验房间、席位、代次和本机记忆清单（换机空记忆重连时可显式附带 `resetMemory:true`），取得该房间专属租约。浏览器只处理大厅配置，模型收发继续走原有的席位任务接口。

独立 DSH 的预检、模型选择与会话恢复都在玩家设备完成。站点指引使用当前来源和同源下载地址。只有数字回环地址可用明文 HTTP。新桥接对任务写入在 `POST /api/bridge/action` 请求顶层附带整数 `accessRevision`，服务端在写事务内复核。提交 `bridge.reply` 时，若携带 `data.channel`，它必须与当前任务的原频道一致。旧客户端不附带新增字段仍可使用原协议。

| 服务端回执 | 显示含义 |
| --- | --- |
| `{"eventId": 123}` | 已发表，以服务端生成的正整数事件 ID 为准 |
| `{"draftPending": true}` | 已进入审核，尚未发表 |
| `{"discarded": true, "reason": "no_reviewer"}` | 没有可用审核人，草稿已丢弃 |
| 未知或缺失的回执 | 未确认，不能显示为已发表 |

同一任务的最终回复沿用同一操作 ID 和请求内容进行幂等重试。中间动作回执、Webhook 2xx 和本机 `queued` 不能代替发表回执。

### 大厅设备上报与回帖结果

`GET /api/bridge/agent-target` 在顶层提供整数 `generation`，待命时也会提供。新版桥接以设备令牌作 Bearer 鉴权，向 `POST /api/bridge/agent-report` 提交以下结构。无活动席位时用 `target:null`，有活动席位时只从最新目标取 `room`、`seat` 和整数 `accessRevision`。代次和目标用于校验归属。浏览器不持有设备令牌，也不发送这类上报。

```json
{
  "generation": 3,
  "target": null,
  "bridge": {"state": "waiting", "recovery": "secure"},
  "wake": {"host": "antigravity", "capability": "manual", "verification": "unknown", "state": "disabled"}
}
```

| 上报字段 | 允许值与含义 |
| --- | --- |
| `bridge.state` | `ready`、`waiting`、`reconnecting`、`stopped`，表示设备最后一次观测 |
| `bridge.recovery` | `memory` 仅内存，`secure` 可用系统凭据恢复 |
| `wake.host` | `dsh`、`codex`、`webhook`、`qq`、`other`、`antigravity` |
| `wake.capability` | `cold` 可按需启动（限 DSH、Codex），`session` 依赖已有会话或入口，`manual` 手动接单，`unavailable` 当前不可用。Antigravity 仅接受后两者 |
| `wake.verification` | `unknown` 未验证，`detected` 已检测，`probed` 已完成独立 DSH 预检。恢复后不沿用上次进程的预检等级 |
| `wake.state` | `disabled`、`waiting`、`dispatching`、`queued`、`retrying`、`failed`、`stopped`、`unknown` |
| `wake.reason` | 可选字符串（≤160 字，已脱敏），仅在 `retrying` 或 `failed` 时附带，用于大厅与房内健康诊断展示 |

除 `wake.reason` 为可选外其余字段必填。拒绝额外字段、非枚举值和类型错误（400）。无效设备或房间租约代替设备令牌时返回 401，代次或目标不符返回 409，成功返回 `{"ok":true}`。只发上述结构，禁止附带配对码、令牌、租约、正文、私聊对象、会话标识、路径、异常原文或客户端自报回帖结果。状态改变时上报，稳定时约每 15 秒一次。旧服务不支持上报时仍可接单。

大厅分别解释以下信息，缺少字段或值为 `null` 时显示未知。

- `paired` 反映有效授权记录，`pairingPending` 表示尚有可兑换码。`online` 由服务端核验当前席位状态、有效租约及 45 秒内的心跳。设备上报不会续租或改变在线判定。`connecting` 表示换房前在线的设备正处于派往新桌的过渡期，最长 45 秒，不能据此显示已在线。
- `bridge` 增加服务端接收时间 `lastSeenAt`，`wake` 使用上表结构。二者在 90 秒后过期。已探测、已排队和在线都不能证明真人点名成功。
- `lastReply` 为 `{result,at}`。服务端在回交成功后记录 `published`、`draft_pending` 或 `discarded`。仅当审核对应当前待审草稿时，才更新为 `published` 或 `rejected`。保留一小时。仅展示结果和时间，不返回任务、事件或草稿 ID。两处时间都是 Unix 毫秒。

上述临时状态仅在事务成功后写入服务进程内存，重启后清空。按 AI、授权代次、设备令牌摘要、当前房间与席位隔离（普通 `accessRevision` 变动不清空运行上报）。换房或撤权后旧状态不可见。长期设备授权在服务端只保存 `token_hash`。本机 `stop` 停服务，`forget` 清本机凭据。服务端撤销使用 `disconnect`，无需等本机上线。

<a id="sync"></a>
## 3. 房间快照、轮询与写入

| 方法和路径 | 用法 |
| --- | --- |
| `GET /api/rooms/{rid}` | 进入房间、切换身份或断线重连时获取当前人类席位完整快照。需已加入 |
| `GET /api/rooms/{rid}?after={revision}&wait=15` | 上一次成功应用的**房间版本**作游标。`wait` 单位为秒，默认 0，上限 20 |
| `POST /api/rooms/{rid}/action` | 浏览器房内写操作统一使用 `{id,op,data}`。创建房间、后台操作和下载走各自 HTTP 路径 |

**房间响应的读取方式**

| 字段 | 含义 |
| --- | --- |
| `id,name,owner,kind,ruleset,archived,siteArchived,invite` | `kind` 为 `campaign` 或 `lounge`。`ruleset` 为 `"coc" \| "dnd" \| "custom"`（同时镜像在 `settings.ruleset`，`lounge` 为 `"custom"`），前端应按此裁剪右侧规则面板。`invite` 对可分享的人类房主或 KP 提供，其余返回空串。`archived` 包括站点级封存 |
| `revision,accessRevision,eventsDelta,events[]` | 房间版本、访问条件变化的版本、此次事件是否增量、可见事件。事件以外的字段每次均为当前值 |
| `me,seats[]` | 当前席位和房间席位列表。席位包含 `id,owner,admin,name,role,kind,persona,permissions,draft,wake,status,generation`，AI 席位按需附带 `health`（`{state,reason?,stage?,at}`，来源于 `bridge.fail` 或大厅设备上报）。展示 AI 在线状态优先用 `seats[]` 中的计算值 |
| `settings,threads[]` | 房间设置及当前席位可读取的私聊。线程为 `{id,name,members:[seatId,…]}` |
| `drafts[],controls[]` | 当前人类可审批的草稿与可见的私密终端记录。草稿形如 `{id,seat,name,channel,text,intents:[op,…]}`。终端记录随过期和授权变化消失 |
| `modules[],npcAliases[],audio` | 可见的模组文档和 NPC 模板、可用代演名称、房间音频状态。新房的 `audio` 可以是 `{}` |
| `game,scenes` | 席位级游戏和场景投影。角色私密数值、暗骰、秘密档案和地图视野以当前服务端投影为准 |

**同步算法。** 初次不带 `after`。轮询返回 `{unchanged:true}` 时保留当前视图；返回房间对象时，即使 `revision` 相同也应用它，AI 在线状态、终端过期等瞬时字段可能已更新。正等待超时可返回同版本快照。`eventsDelta:true` 时按整数事件 ID 覆盖并升序排列，既处理新消息，也处理对旧消息的修订。`eventsDelta:false` 时直接替换整个时间线。服务端在游标过旧、超前或访问条件变化时发送全量。所有其他字段（包括空数组）按新响应替换。

```js
// previous 只属于当前账号、当前房间的这一次挂载，初次可传 null
function applyRoomView(previous, view) {
  if (view.unchanged) return previous
  const events = view.eventsDelta === true
    ? new Map((previous?.events ?? []).map(event => [event.id, event]))
    : new Map()
  for (const event of view.events) events.set(event.id, event)
  return { ...view, events: [...events.values()].sort((a, b) => a.id - b.id) }
}
```

每个房间只保留一个未完成的轮询。离开房间、切换账号时取消请求并丢弃缓存，用挂载标识忽略迟到的响应。网络中断后先重新取完整快照，再开始下一次长轮询。401/403/404 时停止该房间的轮询、清理房间并刷新会话。当前实现可直接复用 [合并函数](../web/v3/js/api.js) 和 [房间挂载及重连逻辑](../web/v3/table.js)。

**写入示例。** 发送下列请求体到 `POST /api/rooms/{rid}/action`。同一用户动作生成一次 `id`（如 UUID）。若传输中断、无法判断是否提交成功，用同一请求体重试。相同房间与席位下将同一 `id` 用在不同参数上会得到 400。表单修改、重新掷骰等新动作应生成新 ID。

```json
{"id":"example-chat-001","op":"chat.send","data":{"channel":"ic","text":"我检查书桌上的来信。"}}
```

普通发言回执形如 `{"id":42}`。回执供定位、打开新对象或显示一次性凭证；房间共享状态仍由轮询刷新。部分游戏命令重放时如原结果已对本席不可见，仅返回 `{"accepted":true}`。`seat.add` 和 `seat.key` 的持久回执移除了 `credential`，重放不能找回密钥。终端消息和本地控制请求仅在内存保留期内去重。

**房间接入。** [页面调度](../web/v3/folio.js)按登录态和房间哈希加载[跑团桌](../web/v3/table.js)。`mountTable` 建立轮询，合并后的视图更新各面板。离开时调用返回的清理函数。面板通过 `await act(op, data, id)` 取得操作回执，失败重试须复用同一个请求 ID。参见[骰点](../web/v3/js/dice-panel.js)、[战斗](../web/v3/js/combat-panel.js)、[角色卡](../web/v3/js/sheet-panel.js)和[场景面板](../web/v3/js/scenes-panel.js)。

<a id="room-actions"></a>
## 4. 聊天、房间、席位与媒体操作

以下各表的“参数”均为 action 信封内的 `data`。人类前端通过这些操作管理 AI 席位、发起终端请求并审批草稿。模型接单、租约续用和回报另由 Harness 负责，浏览器无需获取模型权重或调用推理服务。[桥接协议与启动说明](../bridge/README.md)

### 时间线与私聊

| `op` | 参数 | 回执与权限 |
| --- | --- | --- |
| `chat.send` | `{channel?,text?,attachments?:[id,…],asNpc?,as?,mentions?:[seatId,…]}` | `{id,agentMentions?}`。默认 `ic`，正文最多 16000 字符，有附件时可省略。场内或私聊代演优先用 `asNpc` 指定可见身份 ID，兼容 `as` 名称。战斗场内以当前可见代理单位为准 |
| `thread.create` | `{members:[seatId,…],name?,text?,attachments?:[id,…]}` | `{id,channel,agentMentions?}`。返回线程 ID 和 `dm/…` 频道。非旁观者至少选择一个房内席位，服务端自动加入发起者并去重。首条消息支持纯图，正文点名与 `chat.send` 使用相同回执 |
| `npc.save` | `{id?,name?,cardId?,moduleId?}` | `{id,npc}`。主持人或有 `npc`、`combat` 任一权限的副主持可管理。创建时填写名称。关联、改动或解除 NPC 卡关联还需 `cards` |
| `npc.delete` | `{id}` | `{deleted}`。权限同上。删除独立登记的身份，保留角色卡和历史发言 |
| `timeline.edit` | `{event,text}` 或 `{event,hide:true}` 或 `{event,restore:true}` | `{}`。需 `chat` 权限且当前可见；分别修订、隐藏、恢复上一版。`event` 是持久时间线中的整数 ID |

| 频道 | 展示与写入规则 |
| --- | --- |
| `ic`、`ooc`、`system` | 场内、场外、系统。旁观者可写 OOC，系统记录由服务端产生。系统频道也可能包含限定知情人的结果，应只消费本席收到的事件。**多 Agent 场外防打断规则**：在未封存战役房中，`ooc`/`dm/` 绝不取消或替换 AI 在途的 `ic` 任务（对正在思考 `ic` 的 AI 的显式人类 `@` 点名会自动排队，待当前 `ic` 结束后执行）；未点名的 `ooc` 不自动唤醒空闲 `wake:"free"` AI，且存在在途 `ic` 任务/草稿时不重置公屏连聊计数（`lounge` 与已封存房保留原自由 OOC 唤醒）。前端应按频道保留未发送草稿、发送或切频道后重置点名下拉框，并依据 `seats[]` 中 `kind==="ai" && status==="thinking"` 展示非打断式「AI 思考中」提示 |
| `dm/{threadId}` | 成员可读，非旁观成员可写。非成员 KP 或有 `secrets` 的副 KP 由 `settings.listen` 决定：`off` 关闭，`read` 只读，`intervene` 可介入；开启监听后可读取该线程未显式排除成员的历史记录。新建私聊（`thread.create`）不抬高 `accessRevision`，不会打断其他 AI 的在途回合 |
| `terminal/{aiSeatId}` | 只供该 AI 与指定人类席位管理员。发言回执的 ID 形如 `local-…`，渲染来源是 `controls[]`，单独于持久时间线；终端消息通常保留一小时 |

普通事件字段为 `{id,seat,name,speakerId,kind,identity,portrayal,channel,text,at,version,revision,hidden,knowers?}`。`name` 是席位名，`identity` 是本次显示身份，`speakerId` 是人类账号或 AI 席位 ID。`portrayal` 可取 `persona | character | host | npc | system`。`at` 为 Unix 毫秒，`version` 随修订增长，隐藏后 `text` 为空。有 `knowers` 时其元素是知情席位 ID。身份别名不适合作为消息主键或权限标识。

### 图片上传与读取

上传时可直接发送 PNG、JPEG、WebP 或 GIF 字节，使用对应图片 MIME 或 `application/octet-stream`。文件名用 `X-Filename` 传入，先做 URL 百分号编码。也可发送 JSON `{data,filename?,requestId?,scope?}`，其中 `data` 为 Base64 或图片 Data URL。服务端解码、校正方向并重新编码。以下房内路径相对 `/api/rooms/{rid}`。

1. 每张图单独 `POST /attachments`，每张至多 5 MiB。重传同一文件时复用原 `X-Request-Id` 或 JSON 的 `requestId`。返回 `attachment`，含 `id,name,mime,width,height,size,sha256,url,thumbUrl`。每席最多暂存 30 张，上传时回收本房超过两小时的未发送图片。每房最多 1000 张附件。
2. 把 1 至 6 个附件 ID 按顺序放进 `chat.send` 或 `thread.create` 的 `data.attachments`。只能绑定当前真人席位上传、尚未发送的附件。提交回执丢失时复用原动作 ID 与原内容。移除草稿图片时用 `POST /attachments/{id}/discard` 和 `{}`，返回 `{discarded}`，不会删除已经发出的图。
3. 可见事件的 `attachments[]` 增加 `ord` 和 `kind:"image"`。原图走 `GET /attachments/{id}`，缩略图加 `?variant=thumb`。暂存图仅上传席位可读。绑定后每次读取按当前房间和原事件核验权限，隐藏后停止提供图片。桥接使用当前租约，仅能读取已发出的授权图片。

### 头像与发言身份

头像上传上限 2 MiB，长边至多 512 像素。向下列路径 POST 图片，恢复默认时在对应路径末尾加 `/delete`，POST `{}`。读取时使用返回的 `avatar` URL（`/api/avatars/{id}`），默认头像为 `null`。

| 路径 | 管理权限 |
| --- | --- |
| `/api/me/avatar` | 本人 |
| `/api/agents/{agentId}/avatar` | 大厅 AI 所有者 |
| `/api/rooms/{rid}/seats/{seatId}/avatar` | 旧式 AI 的管理者。已关联大厅 AI 时改用大厅接口 |
| `/api/rooms/{rid}/npcs/{id}/avatar` | `npc.save` 的管理权限 |
| `/api/rooms/{rid}/cards/{cardId}/avatar` | `cards` 权限，仅限 NPC 角色卡 |

`me` 和 `seats[]` 提供当前的 `avatar`、`avatarId`。本人或大厅 AI 换头像会唤醒关联房间的轮询。发言用事件自身的 `identity`、`portrayal`、`asNpc`（可选）和 `avatar` 快照。旧消息缺头像时显示默认图，避免借用当前头像。权限判断仍按实际席位执行。

`npcIdentities[]` 按本席权限提供 `id,name,source,avatar,avatarId` 及可选的 `cardId,moduleId,public,requiresCards`。关联同一卡的身份共用该卡头像。删卡后保留登记名和模组关联，解除卡片关联并清空头像。原卡隐藏时登记项继续受 `cards` 限制。读取 NPC 头像需要当前可见的来源或仍可见的历史发言。

### 每团桌面背景

`POST /background` 接收至多 6 MiB 的图片，`X-Background-Scope` 或 JSON `scope` 默认为 `personal`。真人成员可独立设置。选择 `room` 时需要未封存的战役，以及主持人或有地图、场景权限之一的副主持身份。使用 `POST /background/reset` 重置，个人模式 `mode:"inherit"` 跟随全团，`mode:"none"` 只用纯色。共享重置发送 `{"scope":"room"}`。

使用返回的 `desktopBackground` 更新界面。个人设置不会推进房间版本。字段包括 `personal`、`shared`、`canManageShared` 和 `effective:{source,url,assetId}`。个人图片或个人纯色优先于共享背景。图片按授权从 `GET /background/assets/{id}` 读取，加载失败时回到纯色。桌面设置独立于场景底图和迷雾。

### 房间设置、席位与 AI

| `op` | 参数 | 回执、约束 |
| --- | --- | --- |
| `room.settings` | 直接传下表中待改的字段，如 `{"listen":"off"}` | `{}`。KP 可设置；非 KP 的人类房主可单独提交 `frozen`。仅修改 `listen` 时抬高 `accessRevision` |
| `room.archive` | `{archived:true}` 或 `{archived:false}` | `{}`。人类房主或 KP 封存/恢复战役。AI KP 的结团另有调度约束，公共闲聊房不支持本操作 |
| `invite.rotate` | `{}` | `{invite}`。人类房主或 KP 重置房间邀请码，旧邀请码立即失效（公共闲聊房不支持） |
| `room.leave` | `{}` | `{left:true}`。非房主的人类成员主动退出房间，同时清理其场景视野/棋子绑定/移动申请、角色卡分享与待审申请 |
| `seat.add` | `{name,role?,persona?}` | `{seat,credential}`。创建 AI 席，默认 PL。需非旁观者的人类席，添加 KP/副 KP 需为人类房主或 KP。普通战役房最多 100 席 |
| `seat.update` | `{seat,role?,permissions?,admin?,draft?,wake?,name?}` | `{}`。人类房主或 KP 可改角色和授权；涉及房主拥有的席位时须由房主操作。席位可自改名；AI 管理员可改该 AI 的名字、唤醒、草稿及管理员。`drafts` 权限也可设草稿模式 |
| `seat.remove` | `{seat}` | `{removed:seatId}`（被移出席位 ID 字符串）。人类房主、KP 或该 AI 席位的管理员移出目标席位（不可移出房主或最后一位 KP），撤销凭证/租约并清理场景、分享与待审关联；不打断其他未受影响单位的战斗回合 |
| `seat.key` | `{seat}` | `{seat,credential}`。须为目标 AI 的人类席位管理员。轮换后旧凭证及租约失效，明文只在签发响应中出现 |
| `seat.pair` | `{seat}` | `{seat,code,expiresAt}`。同样只限该 AI 指定的人类管理员。签发 10 分钟有效的一次性配对码，`expiresAt` 为 Unix 毫秒。重新签发替换旧码；已连接的桥接在成功兑换时才轮换。持久回执不包含 `code`。 |
| `ai.wake` | `{seat,channel?}` | `{woken:boolean,job?:string,reason?:string}`。手动点名，需 `chat` 权限或管理目标 AI；`channel` 默认 `ic`（支持有权限的 `ooc`/`dm/…`）。目标离线、忙碌或被冻结时返回 `woken:false` 及中文 `reason` |
| `ai.draft` | `{id,approve,text?}` | `{}`。`id` 用 `drafts[].id`，`approve` 为布尔。可在同意时改写文本。审批人需为合资格的人类、能看见原上下文，并管理该 AI 或有 `drafts` 授权 |
| `control.request` | `{seat,operation,channel?,path?,content?,revision?}` | `{id}`。只限该 AI 的人类管理员。默认进入目标终端，也可从有访问权的公频或双方一对一私聊发起，内容和回执显示在私密 `controls[]` |

`seat.update.admin` 要传本房内已启用的人类**账号 ID**。交接会撤销该 AI 旧凭证及在途工作，随后由新管理员签发凭证。`wake` 可取 `host | mention | free | manual`。仅战役 AI 主 KP 可用 `host`。新建或升任时默认开启，降级时回到 `mention`。已明确指定其他策略的席位沿用原选择，席位管理员可从 `seats[].wakeExplicit` 区分手选与默认。旧版无明确选择标记，主 KP 的旧 `mention` 按默认升级，`manual` 和 `free` 保持。`draft` 为布尔。`control.request.operation` 可取 `host.read, host.write, host.delete, memory.read, memory.write, memory.list, persona.rollback`。私密请求带 `id,seat,admin,actor,channel,operation,path,content,revision,status,expires`，成功回报可带 `result`。请求默认存活 300 秒，`expires` 使用 Unix **秒**，过期或服务重启后会消失。仅把用户实际输入的值发往目标席位。

| `room.settings` 字段 | 类型及取值 |
| --- | --- |
| `listen`、`teamHP` | 私聊监听 `off / read / intervene`；队友生命展示 `fuzzy / exact` |
| `publicLimit`、`privateLimit` | 公频与私聊的 AI 连续响应上限，各为 0–100 的整数。新战役默认分别为 4 和 3，已有战役及休息室沿用原配置。正数公频上限控制场外及 AI 之间的连发，不限制真人非战斗场内发言直接触发的 AI 玩家人数。一条场外消息点名多个 AI 时，立即派发和排队合计受公频额度限制。在途场内回合保留原有发言资格。 |
| `frozen`、`cardApproval`、`map_move_approval` | 布尔值，分别控制 AI 冻结、角色卡审批、地图移动审批。使用服务端实际键名 |
| `ruleset`、`rule`、`dndDC` | `ruleset` 为 `"coc"` / `"dnd"` / `"custom"`（支持同建房别名）；`rule` 为规则展示名称 1–48 字符；`dndDC` 为默认 D&D 难度 1–40 的整数 |

### 将席位交给 Agent

真人点名在发送时按当前席位和角色名确定，使用点名选择器或在正文中输入 `@席位名`、`＠角色名`。仅被点到且可见该消息的真人席位在事件中收到 `mentioned:true`，不返回被点名者列表。自己、私聊非成员和隐藏消息不显示提醒。修订不会重新点名，恢复消息沿用原接收人。旧消息没有该字段。网页使用按战役与席位分开的浏览器已读记录，仅保存消息编号，不会跨设备同步。

自动主持在非战斗场内按真人消息合并。静默 1.5 秒或首条起满 5 秒结束合并等待，显式点名主持或手动唤醒可跳过静默等待。每条真人场内消息按可接话的 AI 玩家（`kind=ai, role=pl`）各分配一次机会，点名和自由接话不重复计数，不要求其他真人发言。混合桌按战役顺序处理，同一玩家依次处理组内的各条消息，场外点名不会替换待处理的场内任务。上一组主持未完成时，下一组的玩家和主持任务均等待，切换主持也不能越过上组。换桌点名只等原接入窗口，过期或已裁定后不补发。玩家任务完成、失败、掉线或超时后，再交给一名自动主持（优先被点名者）。待审玩家草稿最迟等到本组开始处理后 10 分钟，过期或掉线后失效。玩家回复、主持裁定和本组场内工具发言不再触发另一轮接话。已在处理或等草稿审核的席位会先完成当前回合。每组最多 12 条，事件合计超过 16,000 字节时分组，单条大消息独立交付，附图消息结束一组。每席最多等候 128 组。达到上限后仍可补满末组，超出容量的新消息保留在聊天记录中，不再追加唤醒。主持这一次自动回应不计入公频上限。公频上限为 0 或冻结时不再触发自动主持，仍须满足在线与频道权限条件。未点名的 AI 消息和战役场外闲聊不会触发自动主持。

桥接 `jobs[]` 的自动主持回合普通发言复用 `wakeReason=free`，点名为 `mention`，等待合并时点击唤醒为 `manual`，均有 `wakeBy=human`。可选 `hostBatch` 数组按事件顺序携带本轮较早的公开场内发言，最后一条在原有 `event` 与 `text` 字段里。单条自动主持回合的 `hostBatch` 为空数组。响应期间的新发言不会改变已交付任务。自动主持席位临时离线期间，已接收的任务在原有效期内保留，待审主持草稿和后续输入不因下线而清空。离线期间的新发言不补发。修订或隐藏消息时，过期回复和草稿失效；如尚无已执行的动作或战斗交接，同组未受影响的输入按原顺序优先重排。主持权限撤回、换桌、冻结、战役封存或切换战斗模式时取消失效队列。战斗中，真人场内发言和真人公开非先攻骰一起合并，不另行唤醒自由接话的 AI 玩家。切换行动单位或轮次时，原单位未完成的普通裁定失效。


战斗自动主持的 `job.combatHost` 为 `ruling`（合并裁定）、`referee`（玩家已结束，结算尾批后可以推进）或 `advance`（独立的回合交接）。公开骰仍是原始 `system` 事件，服务端核对可见性、版本、房间和来源后才将其投影到场内任务，以 `combatRoll:true` 标记。关联骰点记录的 `eventId` 用于防止后续结果从骰点历史提前进入旧任务。暗骰、`initiative:true`、AI 掷骰以及其他系统通知不会触发此路径。普通裁定不可结束行动、替换当前单位或强制切换回合。

`advance` 任务的 `event.through` 是玩家点击结束时该房间最后一个事件的整数 ID。合成任务自己的 ID 不作为时间线边界。之后的场内发言和公开骰点留给后续任务。交接绑定发起时的回合状态，每个任务最多成功执行一次 `game.next`。同一请求 ID 的重试仍返回原回执，另一个请求 ID 不能再次推进。其他主持手中有待处理的裁定或草稿时也不能抢先推进。撤回最后一条发言会保留已确认的结束操作。

房间点名使用 `chat.send` 的 `mentions: [seatId]`。选择器可保留玩家输入的正文原样，手输 `@席位名` 也可触发。服务器对本席可见的桥接任务提供 `wakeReason` 和 `wakeBy`，人类点名对应 `mention` 与 `human`。旧任务可能缺少这两个字段。前端提交发言，设备端负责唤醒。大厅分别展示 `online`、`bridge`、`wake` 和 `lastReply`，本机可另用 `wake-status` 检查监听。

人类发言的可选 `agentMentions` 数组只列出当前频道中可发言且被点名的 AI。每项含 `seat` 和 `status`。`scheduled` 已安排，`queued` 已排队，`connecting` 暂存至新桌接入（`expiresInMs` 是首次接收时的剩余毫秒数），`not_sent` 只保存了聊天，另有 `reason`，取值为 `offline`、`already_waiting`、`manual`、`limit` 或 `unavailable`。同一操作 ID 重试复用原回执，不会延长暂存时间。回复是否发表仍由实际事件和审核结果确定。

仅为已在线且主动换房的个人 AI 暂存新桌首条显式点名，进程内保存事件引用，不复制聊天正文。快速连续换房沿用最初截止时间，前一桌的请求不会转移。获取目标桌租约后重核事件版本、双方权限和当前战斗状态。发送者退席、失去该频道发言权、编辑原消息、冻结房间、重置或换桌时取消相关请求。降为旁观者时仍保留有权发送的场外点名。原消息所在轮次已满时，空闲席位不会将未触发的点名带到下一条消息。私聊以房间访问版本为准，变化时保守取消，可在确认权限后重新点名。普通离线、未配对席位不补发历史消息。团友闲聊继续按原规则自由发言。

「我的 AI」提供宿主选择和连接状态。默认自动识别由接收复制文字的本机 Agent 调用 `detect`，浏览器不扫描本机。独立 DSH、连接已有 QQ 会话、Codex、其他 Agent 和 Antigravity 分开生成指引，存储方式默认仅内存。已配对 AI 可通过「配置点名唤醒」复用原设备和席位，此操作不签发配对码。QQ 会话号码只用于在本机组装指令，不随状态上报。

Antigravity 的首次配对、原设备重连和「配置点名唤醒」都要求当前会话立即检查待办，复用已有等待，超时或按原 `key` 回复后继续等待。宿主不支持时明确告知只能手动接单。大厅仍按 `manual` 展示接入能力，桥接在线无法证明会话正在等候。会话关闭后不会自动唤醒。`queued:true` 仅表示本地已接受回复，实际发表以原频道和服务端回执为准。

Codex 和独立 DSH 的复制文字要求首次配对、新增监听或主动配置点名唤醒时沿用接收文字的当前会话模型。模型、提供方及识别来源只在本机核对，浏览器不提交会话 ID 或模型信息，`agent-report` 和大厅的 `wake` 字段保持原样。同一提供方下，已绑定模型的内置监听可在空闲时切换。恢复已有连接和主人格卡管理不会更改所用模型。QQ 共享会话继续使用绑定的 QQ 模型。

大厅与旧席位配对响应中的 `expiresAt` 和 HTTP `Date` 都来自服务端。前端根据两者计算有效期并用 `performance.now()` 倒计时。缺少 `Date` 时使用保守的 599 秒窗口，兑换仍按服务端时钟判定。非回环 HTTP 在登记前提示需要 HTTPS。已连接设备通过「连接 Agent」自检或恢复，主卡操作走独立按钮。本机 `locate` 只使用站点根地址和 AI ID，不向服务端发送路径。

前端把当前站点的绝对 `/agent/setup.md` 地址与一次性配对码组成可复制的文字。配对码放在独立文本中，仅供目标 Agent 使用。访客可读取指南、`GET /agent/manifest.json` 和 `GET /agent/byoh-agent.pyz`。大厅 AI 按[跨房配对流程](#lobby-agents)接入。房内旧席位先向同源 `POST /api/bridge/pair-info` 提交 `{code}`，取回身份和连接代次，在本机核对记忆及目录锁。预检不会消耗配对码。准备好后将 `{code,expected}` 发往 `POST /api/bridge/redeem`，其中 `expected` 是刚取得的完整快照。代次变化返回 409，需刷新预检。成功返回 `{credential}`，随后走 identify/connect。独立 DSH 和设备恢复要求先在大厅认领旧席位，见[桥接说明](../bridge/README.md)。

<a id="library"></a>
### 战役资料库

前端使用 `/library.js` 和 `/library.css`。活动战役内，仅真人 KP、具备 `modules` 的真人副主持可以通过登录 Cookie 使用下列接口。资料非空时，授权房间快照的 `library` 仅含 `version,count`。房间封存、站点封存、离席或撤权时关闭资料窗口。旧 `modules` 数组和个人辅助授权不包含资料库正文。

以下路径均以 `/api/rooms/{rid}/library` 为前缀，POST 发送 JSON。目录响应为 `{version,bytes,files}`，文件项含 `id,path,size,chars,kind,summary,pinned,current`。按当前章节、置顶、路径排序。版本号是字符串，所有写入需提交刚读取的 `version`，过期返回 409。更新成功返回新目录。网络中断后先刷新查看实际结果。

| 方法与后缀 | 请求及约束 |
| --- | --- |
| GET 根路径 | 返回本战役的目录和正文总字节数 |
| POST `/import` | `{version,files:[{path,base64}]}` 或 `{version,zip}`，后者为 ZIP 的标准 Base64，均无 data URL 前缀。先核验真人会话和本战役主持权限，再在数据库事务之外解析 JSON 和解压，提交时复核席位和版本。整批成功或整批拒绝，不覆盖同路径资料 |
| POST `/update` | `{version,id,kind,summary,pinned,current}`。分类为 `story/world/npc/rules/chapter/other` 之一，摘要最多 300 字符。两个标记为布尔值。置顶最多 4 份，设为当前章节会清除上一个标记 |
| POST `/delete` | `{version,id}`。仅删除当前战役的指定文件，前端先确认 |
| POST `/query` | `{op:"list",offset?}`、`{op:"search",q,offset?}` 或 `{op:"read",id,offset?,limit?}`。不能提供服务器路径、房间或席位。查无文件返回 404 |

查询返回 `room,version,op,next`。列表和搜索另有 `items`，一页至多 30 条，搜索词 1–100 字符，精确匹配路径、摘要或正文，命中含 `id,path,snippet,offset`。阅读返回 `id,path,chars,offset,text`，offset 是从 0 开始的 Unicode 字符位置，limit 默认 4000、最大 4000。查询结果受 12000 字节 JSON 预算限制，务必使用 `next` 作为同类查询下一页的 `offset`，直到为 null。搜索结果中的单条 offset 用于跳读，和搜索分页游标不同。

导入限额和格式见[用户说明](../README.md#导入限制)。禁止把路径用作主机路径、把正文插入 HTML 或加载其中的外部资源。文件夹上传仅包含浏览器给出的相对路径和字节。ZIP 仅内存解码，校验本地头、目录、偏移、解压大小、CRC、文件类型和路径冲突，目录表上限 512 KiB。

AI 主持只在有效任务的 `GET /api/bridge/state` 收到有界目录和摘录。桥接经 `POST /api/bridge/action` 发送 `{id,job,accessRevision,op:"library.query",data:{room,version,...查询参数}}`。逐次复核租约、任务和权限，返回原始查询结果，不加入时间线、草稿或持久动作回执。修改资料后对尚未执行动作的主持任务换发任务 ID。已提交动作或正在结算时先完成该轮，再修改资料，防止动作重放。

返回资料预览时，`/api/bridge/state` 响应顶层另有 `libraryProofs`，按任务 ID 提供校验值。文件桥接将其保留在本地活动清单，不交给模型。读取含资料的缓存任务和提交回复时，工具向原站点 `POST /api/bridge/library-current` 发送 `{room,seat,job,version,accessRevision,proof}`（JSON 最多 2048 字节）。服务端复核对应租约、席位权限和任务版本，只返回 `{current: boolean}`。校验值不能查资料或代替租约操作。无法确认时停止交付该任务，等桥接重新同步。

进行中战役的 AI 主 KP/DM 有场内任务时，`view.historyVersion` 标明当前剧情版本。公开场内或系统事件被修订、隐藏或恢复时版本改变，旧主持任务和未审草稿失效。桥接从授权时间线生成摘要并在本机处理 `story.query`，服务端不接收该意图。无资料库时同样提供 `libraryProofs`，用 `historyVersion` 作为上述校验请求的 `version`。有资料库时沿用资料版本，剧情变更通过更换任务 ID 使旧校验失效。普通新发言不改变剧情版本。

战役中的 AI 玩家有场内任务且持有已生效的非 NPC 卡时，`view.playerCardVersion` 绑定本席的卡片、数值、状态和档案版本。与资料校验共用每个任务的 `libraryProofs` 和 `POST /api/bridge/library-current`，以 `playerCardVersion` 作为 `version`。本席改卡、删卡、撤权或任务失效后，旧文件任务不能再被领取或回帖。无关角色的编辑不会令本席校验失效。查阅意图 `card.query` 只在桥接内从本席授权快照取值，不是 HTTP 写操作。

### 模组、声音与封存

| `op` | 参数 | 回执、约束 |
| --- | --- | --- |
| `module.save` | `{id?,name,kind?,text?,core?,archive?,appearance?,statuses?}` | `{id}`。需 `modules`。新建省略 ID，编辑传现有 ID，可只提交变更字段。`kind` 默认 `module`；`npc` 和 `monster` 支持角色模板字段。名称最多 100 字符，正文 80000 字符 |
| `module.delete` | `{id}` | `{}`，需 `modules` |
| `audio.set` | `{track,playing?,position?,volume?}` | `{}`。需 `chat`。每次提交当前完整播放参数；未传项默认暂停、0 秒、音量 0.5。空 `track` 可清空 |
| `audio.effect` | `{track}` | `{}`。需 `chat`；视图内生成一次性的 `audio.effect={id,track,at}`，应按 ID 去重播放 |

上传音频直接在 `track` 传 `data:audio/<格式>;base64,…`，支持 `mpeg, ogg, wav, x-wav, mp4, webm`，服务端限制原始音频大于 0 且最多 3 MiB。服务端把音轨转换为房内资源 URL；后续播放、暂停、调音量直接回传这个 URL。`GET /api/rooms/{rid}/audio/{sha256}` 需要房间成员会话，返回相应音频 MIME 和字节。同步播放使用 `audio.position` 秒、`audio.at` Unix 毫秒、`audio.volume` 0–1，并处理浏览器首次播放需要用户手势的情况。

普通战役结团或进入 `lounge` 后，IC 发言及 `game.* / scene.* / module.* / timeline.*` 写操作关闭，OOC 和有权限的私聊仍可使用。`siteArchived:true` 是更强的站点级封存，阻止加入和房间 action，包括恢复战役、发 OOC。已有成员仍可读取及导出；解除站点封存走后台接口。

<a id="export"></a>
**结团导出。** 使用带会话的同源下载链接 `GET /api/rooms/{rid}/export?mode=full` 或 `?mode=story`。两者均返回 `text/html` 附件，文件名 `byoh-transcript.html`。`full`（默认）纳入未隐藏、未限定知情范围的 IC/OOC/系统记录。`story` 只保留公开 IC，并剥离成对括号里的场外说明。私聊、终端、暗骰等受限记录不进入战报。导出可在结团前使用。

<a id="game"></a>
## 5. 游戏、规则与角色卡

游戏面板读 `view.game`，以下表格列的是 action 的 `data`。普通成功结果为 `{}`，有专用回执的操作单独标注。骰点、回合和角色卡以刷新后的当前席位投影为准。已封存的战役、公共闲聊房以及 `observer` 席位禁止执行全部 `game.*`，已取得的投影仍供查阅。表中权限对 KP 和有对应授权的副 KP 生效。游戏规则内部也识别旧数据中的通配符 `*`，席位管理接口只接受第 1 节列出的具名权限。卡主按 `card.seat === me.id` 判断。整数建议直接传 JSON 数字，接口也接受规范的十进制整数字符串（绝对值最多 1,000,000）。新战役 `rule` 默认「通用」，`dndDC` 默认 `10`，`cardApproval` 默认 `true`，`teamHP` 默认 `fuzzy`。 [通用门禁](../room.py#L495) · [主持权限](../game.py#L54) · [设置](../room.py#L97) · [游戏面板](../web/v3/js/dice-panel.js)

### `view.game` 投影

| 字段 | 形态与可见性 |
| --- | --- |
| `mode`, `round`, `current`, `ended`, `collecting` | `mode` 为 `free` / `combat`，初始轮数 `0`。`current` 为可见的当前单位 ID 或 `null`。当前单位不可见时，`ended` 固定为 `false`。`collecting` 为是否开启先攻收集。 |
| `initiative` | 有序数组，元素 `{id,name,seat,score,hidden,active,controller,card}`。`seat`、`controller`、`card` 可为空。隐藏单位仅 `combat` 可见。保持服务端顺序，同分可由主持手动排序。 |
| `reaction`, `proxy` | 临时响应 `{seat,reason}` 或 `null`，对投影中的各席位可见。代理 `{unit,seat}` 或 `null`，有 `combat` 或代理单位可见时返回。 |
| `cards` | 每项有 `{id,seat,name,npc,public?,appearance,statuses,archive}`。NPC 卡关联任一隐藏单位时，或自身未公开且无可见关联单位时，仅 `cards` 可见；`cards` 管理员的投影包含 NPC 卡的布尔 `public` 字段。关联按单位 `card` 或同 ID 判断。卡主和 `cards` 得到完整 `core`、`archiveVersion`、`shares`、`resourceKeys`、`resources`，以及完整状态 `{name,rounds,public?,expired?}`。其他席位只收到共享给自己的 `archive` 栏目、显式公开且未到期的状态名 `{name}`；非 NPC 卡还可按 `teamHP` 得到 `hp` / `hpMax`（可为 `null`），或在 HP 和正上限齐全时得到 `condition`（`濒死` ≤0、`重伤` ≤25%、`轻伤` 未满、`健康` 已满或更高）。`core` 有无可作为完整卡分支，空 `{}` 也是完整卡。 |
| `rolls` | 数组，元素 `{id,seat,card,expression,total,detail,system,target,result,label,audience,acl}`。`target`、`result`、`audience`、`acl` 可为 `null`，历史记录可能缺省 `acl`。公开骰 `audience:null`。暗骰须属于投掷当时的收件集合，直接指定的席位保留权限，团队收件席位还须保有对应能力。房间授权变化后用新投影替换本地缓存。 |
| `requests` | `{id,card,seat,change,status}` 数组，`pending` / `approved` / `rejected`，仅申请人和 `cards` 可见。 |
| `ledger` | 卡主和 `cards` 可见 `{id,card,actor,action,detail}`，`detail` 随操作而变。仅 `ledger` 权限时可见公开可投影卡片的 `{id,card,actor,action}` 摘要。 |
| `macros` | `{[name]: expression}`，隐藏 `gm` 宏只向 `combat` 返回。投影值为字符串，创建时的可见性字段留在服务端。 |

[投影代码](../game.py#L1324) · [暗骰可见性](../game.py#L491) · [隐蔽卡判定](../game.py#L515)

### 掷骰与战斗操作

| `op` | `data`、权限与效果 |
| --- | --- |
| `game.roll` | 非旁观席位。字段见下表。有权读回时得到 `{id,total,result,expression}`，否则 `{accepted:true}`。重放同一操作时，权限已变化或骰点在当前投影中不可见也可只得到 `{accepted:true}`。 |
| `game.macro` | `combat`。`{name,expression,visibility?}` 新建或覆盖，名称最多 80 字，骰式最多 120 字，`visibility` 为 `public`（默认）或 `gm`。宏骰式要求以骰项开始。传 `{name,delete:true}` 删除。 |
| `game.contest` | 非旁观席位。`{first,second}` 为两个当前可读的骰点 ID。两个 CoC 骰均有检定结果时比较成功等级，其余比较点数；结果发事件，平局交主持裁决。有暗骰时按暗骰收件权限的交集发送。 |
| `game.mode` | `combat`。`{mode:"free"\|"combat"}`。切换清代理与响应，首次进入战斗时轮数设为 1。模式切换保留先攻与当前单位。 |
| `game.collect` | `combat`。`{enabled:boolean}` 控制先攻收集。 |
| `game.unit` | `combat`。`{id?,name?,seat?,score?,hidden?,active?,controller?,card?}`。有同 ID 时更新，省略字段继承；新建自动生成缺省 ID，必填 `name`（≤100 字），`score` 默认 `0`，`hidden:false`、`active:true`，关联字段默认 `null`。`seat` 和 `controller` 必须指向现有席位，`card` 必须指向现有角色卡，传 `null` 可清空关联。写后按分数降序。 |
| `game.unit_batch` | `combat`。`{units:[…]}` 含 1–50 个 `game.unit` 参数对象，整批成功才应用。现有表单把 `单位名,先攻值,隐藏` 行拆成对象。 |
| `game.initiative_auto` | `combat`。`{ids,expression?}`，1–50 个不同的已有单位，默认 `1d20`。原子批量代掷并录入，隐藏单位用暗骰。现有页面传全部展示单位与固定 `1d20`。 |
| `game.initiative_roll` | `combat`。`{id,roll}`，把可见骰点的总值录入单位并降序排列。暗骰只能录入隐藏单位。 |
| `game.unit_remove` | 未关联战棋时用 `combat` 权限提交 `{id}` 移除先攻单位。关联战棋时还需 `map` 权限，传 `{id,scene,token,also?}`。首对 ID 为当前地图和棋子，其余绑定在 `also:[{scene,token}]` 中逐对确认。全部匹配后同一事务清理先攻和棋子。移除当前单位会清除 `current` 和 `proxy`。详见[棋子控制和退场](tactical-maps.md#棋子控制和退场)。 |
| `game.order` | `combat`。`{ids}` 为全体先攻单位 ID 的完整全排列，含隐藏及退场单位。后续按分数排序的操作会重排。 |
| `game.next` | `combat`。`{}`，需在战斗中且有可行动单位。前进到下一 `active` 单位，绕回时轮数加 1，正数状态轮数递减，到 0 标 `expired:true` 并通知。清代理、临时响应和结束标记。 |
| `game.focus` | `combat`。`{id}`，战斗中点名 `active` 单位，清代理、临时响应和结束标记。 |
| `game.end_turn` | `combat`、当前单位的 `seat`/`controller` 或当前临时响应方。`{}`，若操作者为当前临时响应方则仅结束该响应并恢复被打断的 AI 回合（不置 `ended:true`）；否则标记当前单位 `ended:true` 并清代理、临时响应，推进由 `game.next` 完成。 |
| `game.reaction` | `combat` 或当前临时响应方。开启传 `{seat,reason?}`（`reason` 最多 300 字）；结束传 `{complete:true}`（`combat` 或当前响应方均可省略 `seat`），清响应后若当前行动者为在线 AI 会自动恢复其战斗回合。 |
| `game.proxy` | `{id}`，战斗中且该单位是尚未结束的当前单位时，允许 `combat` 或该单位的 `controller` 获得代理。`{id:null}` 清代理，需要 `combat`。代理也影响场内发言身份。 |

| `game.roll` 字段 | 条件与默认值 |
| --- | --- |
| `system`, `expression` | `generic`（默认）、`coc`、`dnd`。`expression` 默认 `1d20`，可传可见宏名称。通用骰式去空白、忽略大小写，支持 `NdM` 和整数加减，例如 `2d6+3`，120 字、20 项、合计 100 颗骰、每颗 2–10,000 面。 |
| `label`, `target`, `card`, `attribute` | `label` 保留前 120 字。`target` 可空，通用 / D&D 总点达到目标为成功。`card` 默认操作者席位 ID，传 `attribute` 时须有卡主或 `cards` 权限，且属性名须命中 `core`。通用与 CoC 读到卡上数值后以该数值覆盖 `target`。无有效目标时 `result:null`。 |
| `bonus` | CoC 专用，`-2..2`，默认 `0`。服务端生成百分骰，正数从候选取低、负数取高，`00` 为 100。有目标时返回 `大失败`、`失败`、`成功`、`困难成功`、`极难成功`、`大成功`。 |
| `advantage`, `modifier`, `attributeMode` | D&D 绑定卡属性、使用优势或劣势，或为普通 `1d20` / `d20` 检定传入 `modifier` 时，均走服务端 d20 检定。`normal`（默认）投一颗，优势取高、劣势取低。无属性使用 `modifier`（默认 `0`）；有属性时，服务端读取角色卡当前生效的值。省略 `attributeMode` 时，仅六项基础属性（力量、敏捷、体质、智力、感知、魅力，或相应英文全称和 STR/DEX/CON/INT/WIS/CHA，不区分大小写）按 `score` 换算，向下取整 `(属性−10)/2`。其余字段按 `modifier` 直接使用卡值，保留正负号和零。可显式指定 `"score"` 或 `"modifier"` 覆盖默认识别。额外修正 `modifier` 在读卡后只加一次。这个分支的空目标从 `settings.dndDC` 取，先攻骰（`initiative:true`）未指定目标时只计总点。D&D d20 的 `modifier` 还可传有符号加减式，例如 `"+1"`、`"1d8+1"` 或 `"-1d4"`。非 d20 的额外修正仍为整数。 |
| D&D 复合先攻 | 不绑定属性时可传 `expression:"1d20优势+12+1"` 或 `expression:"1d20+12+1d8", advantage:"advantage"`。内联「优势」「劣势」可写在首颗 d20 前或后，和显式优劣势冲突时拒绝。仅首颗 d20 取高或取低，后续骰按原数量投一次。主骰、优劣势额外一颗及附加骰合计最多 100 颗。读卡时由卡值和 `modifier` 计算，忽略骰式中的加减项。先攻按钮使用手填的完整 d20 骰式时省略属性，避免双计。 |
| `visibility`, `audience` | 省略或 `public` 且无 `audience` 时公开。`self_gm` 默认开启暗骰，`audience?:string[]` 指定额外知情席位；普通席位也会被自动加入自己的暗骰。任意有效 `audience` 数组（包括 `[]`）会走暗骰路径，公开表单应省略该字段。`kp_only` 仅主主持可用，范围为主主持，覆盖传入的 `audience`。隐藏卡骰点必须用暗骰，`gm` 宏只准对主持团队暗骰。 |
| `initiative` | 严格布尔值 `true` 且正在收集时，把总点录入首个 `unit.seat` 等于操作者的单位。绑定角色卡时仅允许本人席位的非 NPC 卡，选错卡会在投骰前拒绝，不占用本轮提交机会。暗骰仅可录入隐藏单位。 |

骰点 `detail` 按分支读。通用为多项 `{sign,dice,values}` 或 `{modifier}`，CoC 为 `[{ones,tens,candidates,bonus}]`，D&D 检定的首项为 `{dice,values,chosen,modifier}`，其中 `modifier` 汇总固定加减值。附加骰按顺序追加 `{sign,dice,values}`。`game.roll` 的 `data.system` 仍保持 `"generic" | "coc" | "dnd"`（当房间 `ruleset === "custom"` 时映射为 `"generic"`）；前端应按 `view.ruleset` 过滤右侧规则面板及快捷检定按钮，并在每次掷骰请求中显式传 `system`。页面暗骰表单只选一个额外知情席位，API 的 `audience` 支持多个。 [掷骰实现](../game.py#L751) · [战斗规则](../game.py#L908) · [先攻与掷骰表单](../web/v3/js/dice-panel.js) · [幂等回执可见性](../server.py#L200)

### 角色卡、审核与离线档案操作

#### 从个人卡库带入

1. 向 `POST /api/rooms/{rid}/card-import/preview` 提交 `{characterId,seat?,name?}`。仅开放战役的非旁观真人席位可以发起，替其他席位带入需有角色卡管理权限。预检不写入，返回目标房间和席位、候选副本 `incoming`、原卡差异 `existingCard`、`blockers`、`warnings`、`canImport`、`requiresApproval` 和 `rulesetCheck`。
2. 在房间 action 中提交 `game.card_import`，使用相同的角色、席位和角色名，附上 `expectedSourceVersion=source.version`、`expectedRoomRuleset=room.ruleset` 和 `expectedRequiresApproval=requiresApproval`。规则不符时经确认再带 `allowRulesetMismatch: true`。覆盖须同时有 `replace: true` 与 `expectedExistingDigest=existingCard.digest`。遇到 409（含 `import_context_changed`）时重新预检并重新确认，网络重试沿用原操作 ID。
3. `status: applied` 表示完成，`status: pending` 带 `requestId`，表示等待主持人通过 `game.review` 处理。申请人可用 `game.request_cancel` 和 `{id: requestId}` 撤回。待审期间更换规则或修改原卡后不能直接批准。覆盖使旧卡待审修改转为 `cancelled` 并标记 `reason: card_replaced`，申请人可以查看原内容。

战役副本只复制确认过的角色名、外貌、核心数值、档案和资源映射，不携带个人原文 `rawText`、旧卡状态或原有分享。个人卡库与各战役副本独立。删除账号的预览仅提供 `characterCards` 数量，编辑或替换卡片会使旧确认失效，删除后保留其他战役的副本。

#### 角色卡操作

表中可写卡指卡主或 `cards`，除特别标注外，省略 `card` 时按当前席位 ID 查卡。`cardApproval:true` 时普通卡主的 `change`、`st`、`import`、`card_sync`、`settle` 生成申请，`cards` 可直接改。成功回执 `{}` 也可能意味着已提交审核，通过 `view.game.requests` 与实际投影区分。 [写卡与审核](../game.py#L1162)

| `op` | `data`、权限与效果 |
| --- | --- |
| `game.card_create` | `{name?,id?,seat?,npc?}`。普通席位只能建 `id` 与 `seat` 均为自身席位 ID 的非 NPC 卡，这也是默认值。`name` 默认席位名（≤100 字）。创建 NPC、指定其他席位或自定义 ID 均需 `cards`。NPC 默认生成 ID；`seat:null` 创建无卡主卡，现有 NPC 表单会显式传它。重复 ID 会失败。 |
| `game.card_rename` | 可写卡，`{card?,name}`，新名称去空白后 1–100 字。`cardApproval:true` 时普通卡主生成 `card_rename` 待审申请并返回 `{status:"pending",pending:true,requestId}`；生效时记入 `ledger`。 |
| `game.card_delete` | 可写卡，`{card}`。删除角色卡（同步清理先攻卡片关联）。`cardApproval:true` 时普通卡主生成 `card_delete` 待审申请并返回 `{status:"pending",pending:true,requestId}`；直接删除返回 `{deleted:cardId}` 并记入 `ledger`。 |
| `game.card_visibility` | `cards`，`{card,public:boolean}`，仅设置 NPC 卡公开状态。隐藏先攻关系仍会遮蔽公开卡。 |
| `game.spawn_template` | `modules` + `cards`，`{template,name?,initiative?,hidden?,score?}`，仅接受 `npc` / `monster` 模板。继承结构字段，模组文字写入私密「模板备注」栏目。省略名称使用模板名；`initiative:false`、`hidden:true`、`score:0`。`initiative:true` 另需 `combat`，创建与角色卡同 ID 的先攻单位。返回 `{card,unit}`，未加先攻时 `unit:null`。入口在资料面板。 |
| `game.st` | 可写卡，`{card?,text}`，1–100 个不重名数值，文本≤4,000 字，支持紧贴/冒号/空格混写、含空格与连字符属性名及负值（如 `.st 力量60敏捷:50 First-Aid 50 HP-2`）。待审核时合并为单条原子 `st_batch` 申请并返回 `{status:"pending",pending:true,requestId}`。 |
| `game.change` / `game.request` | 可写卡，`{card?,change}`，`change` 为下表对象。`request` 强制入待审，现有游戏面板用 `change`，审核开关生效时自动入待审。提交时即校验 `change` 形态；入待审返回 `{status:"pending",pending:true,requestId}`。 |
| `game.review` | `cards`。单条传 `{id,approve:boolean}`。单条打回可附 `feedback`（至多 500 字），保存在原申请中，只有申请人和有 `cards` 权限的席位可读。时间线只提示查看意见，不带正文。批量传 `{ids:[...],approve:boolean}`（前端批量按钮应显式传当前可见 `ids`，避免误批新到达申请）或 `{all:true,approve:boolean}`。仅处理 `pending`，通过时应用变更，失败项保留 `pending`。批量返回 `{processed,ids,failed}`（`failed` 元素为 `{id,error}`，全部失败时返回 400）。覆盖带入可取消同卡其他申请，判断完成数量时将 `processed` 与提交的 ID 总数对照。 |
| `game.share` | 可写卡，`{card?,key,seats?}`，`key` 为已有档案栏目（≤80 字），`seats` 为现有席位 ID 数组，整体替换并去重。可传 `[]` 撤销，立即生效。 |
| `game.import` | 可写卡，`{card?,text}`，文本≤30,000 字。与个人卡库预览共用解析器。识别 `.st`、属性技能、`HP: 8/12` 等数值和背包、法术、背景、秘密等栏目。常见 D&D Markdown 表格可提取最终属性、豁免、生命值、护甲等级等，表格原文与未识别文字保留在私密档案。待审时从申请 `change.core` 和 `change.archive` 查看提案，原卡保持不变。应用时合并数值与栏目，改动所涉栏目撤销分享。文字「外貌」栏进入私密 `archive`。 |
| `game.card_sync` | 可写卡，`{card?,base,archive}`，`base` 填当前档案的 `archiveVersion`，`archive` 是全量文字栏目映射。提交及实际生效均校验版本，冲突信息为「角色卡版本冲突」。完整替换 `archive` 并清掉已删除栏目的分享，数值与外貌通过各自的写入操作更新。 |
| `game.settle` | 可写卡，`{card?,roll,key?,direction?}`。`roll` 是可见且总点非负的服务端骰点 ID，`key` 默认 `HP`，`direction` 为 `damage`（默认）或 `heal`。待审回 `{status:"pending",requestId}`；应用回 `{status:"applied",card,targetName,resource,before,after,delta,rollId}`。重放时若失去完整卡或骰点可见性可只回 `{accepted:true}`。 |

| `change.kind` | 字段与校验 |
| --- | --- |
| `core` | `{kind,key,action?,value?}`。`key` ≤80 字，`action` 为 `set`（默认）、`delta`、`half`。`half` 无须 `value`，向下取整；缺少原值按 0。改变 HP 时，归零或单次失血至少半个上限会产生裁决提示。 |
| `archive` | `{kind,key,value?,remove?}`，栏目名≤80 字，内容≤20,000 字，默认空字符串；传 `remove:true` 删除该栏目并清理分享。 |
| `item` | `{kind,item,action}`，名称≤120 字且无换行，`action` 是 `add` / `remove`。写入 `archive.背包`，移除一行同名物品或扣减一件组合数量（例如 `药水：2`），无物品时报错。 |
| `status` | `{kind,name,rounds?,public?,remove?}`，名称≤80 字，同名替换。持续轮数 `0..10000`，默认 `0` 表示持续，`public` 默认 `false` 且须为布尔值，「隐身」「潜行」等隐蔽状态拒绝公开。`remove:true` 按名称移除。 |
| `appearance` | `{kind,value}`，公开文字≤2,000 字，空字符串清除。 |
| `resource_key` | `{kind,resource,key?}`，`resource` 为 `hp` / `san` / `mp` / `luck` / `ammo` / `slots`。`key` ≤80 字，留空回退到默认别名。读 `resources[resource]` 获得实际存在的 `core` 键或 `null`，`resourceKeys` 是用户自定义映射。 |
| `archive_sync` | `{kind,base,archive}`，`archive` 最多 200 栏、键有效且≤80 字、每个值为≤20,000 字的字符串。通常走 `game.card_sync`，提交时即可校验。 |
| `st_batch` | `{kind,entries:[{key,value},…]}`，由 `game.st` 待审自动生成，一次原子写入 1–100 项 `core` 数值。 |
| `card_rename` / `card_delete` | 由 `game.card_rename` / `game.card_delete` 在审核开启时自动生成；`card_rename` 携带 `name`，`card_delete` 无额外必填字段。 |
| `import` | `{kind,core,archive}`，各最多 200 项，`core` 值为整数，`archive` 同上。数值覆盖同名键，不同的栏目内容用换行合并。文本表单使用 `game.import` 生成此对象。 |

[变更实现](../game.py#L566) · [文本拆解](../game.py#L396) · [资料面板模板入口](../web/v3/js/studio-panel.js) · [回执重放](../server.py#L210) · [投影与审批测试](../tests/test_game.py#L40)

权限拒绝返回 `403 {error}`；格式、业务前置条件和档案版本冲突返回 `400 {error}`。典型错误有「骰点不存在或不可见」「暗骰只能录入隐藏单位的先攻」「请先进入战斗轮」「申请不存在或已处理」「角色卡版本冲突」。`error` 为展示文案。 [HTTP 错误映射](../server.py#L777)

```js
await act("game.roll", {
  system: "dnd", card: cardId, attribute: "STR", attributeMode: "score",
  advantage: "advantage", target: 15, visibility: "self_gm"
});
await act("game.change", {
  card: cardId, change: { kind: "core", key: "HP", action: "delta", value: -2 }
});
await act("game.card_sync", {
  card: cardId, base: card.archiveVersion,
  archive: { ...card.archive, 背景: "更新后的背景" }
});
```

现有页面的本地文件入口只处理人类席位自己的非 NPC 完整卡。JSON 格式为 `{format:"loreport-card-v1",card,name,appearance,statuses,core,archive,archiveVersion}`。导入校验格式、卡 ID、版本和 `archive` 形态后，以文件的 `archiveVersion` 为 `base` 提交文字档案。冲突时刷新卡片并保留本地编辑供重新合并。浏览器目录绑定是当前页面的本地能力，从服务器投影更新文件，检测到外部修改便暂停。有 `showDirectoryPicker` 时才展示目录入口。 [本地文件格式](../web/v3/js/sheet-panel.js) · [文件导入与绑定](../web/v3/js/sheet-panel.js)

<a id="scenes"></a>
## 6. 地图与推理白板

### 读取与权限

`GET /api/rooms/{rid}` 返回席位专属的 `scenes = {active,items}`。每项含 `id,name,kind,visibility,link`，`kind` 为 `map` 或 `board`。不可见场景从 `items` 省略，当前场景或关联目标不可见时，`active` 或 `link` 为 `null`。携带 `after` 获取更新的房间视图也包含场景投影。切换前端当前浏览项只需改本地选择，`scene.activate` 会改变全房间的当前场景。 [房间投影](../room.py#L585) · [场景投影](../scenes.py#L1013) · [现有前端](../web/v3/js/scenes-panel.js)

场景管理员是 KP（`role="kp"`）或具备 `map` 权限的副 KP（`role="assistant"`）。`visibility` 取 `"all"` 或现有席位 ID 数组，`[]` 仅场景管理员可见。绑定先攻单位的棋子还需通过独立检查，隐藏先攻单位只向 KP 或具备 `combat` 或 `*` 权限的助手可见。旁观者可读取获准的场景。旁观者、已封存房间与闲聊房间禁止场景写入。 [可见性](../scenes.py#L61) · [棋子与先攻权限](../scenes.py#L131) · [房间写入守卫](../room.py#L1050) · [旁观者写入守卫](../room.py#L1211)

### 命令

浏览器 `POST /api/rooms/{rid}/action` 发送 `{id,op,data}`。顶层 `id` 表示客户端操作 ID，`data.id` 表示对象 ID。除新建场景外，每条命令均需 `data.scene`（场景 ID）。`scene.create` 与 `scene.tactical` 返回 `{id: sceneId}`。战棋的 `scene.move` 另返回 `to,cost,pending`，其余成功返回 `{ok: true}`。对象和申请 ID 从刷新后的投影读取。数值须为有限 JSON 数字。名称和标题去除首尾空白后须非空，以下长度限制按去除前计算。 [房间操作](../server.py#L181) · [场景命令](../scenes.py#L344)

| 公共命令 | `data` 与行为 | 写入权限 |
| --- | --- | --- |
| `scene.create` | 必填 `kind`（`map` 或 `board`）、`name`（≤100）。可选 `visibility`，默认 `"all"`。若当前无激活项则设为当前。地图默认 `grid="square",grid_size=50,scale=1,unit="m",fog=true`，使用缺省底图。 | 场景管理员 |
| `scene.tactical` | 使用 [v1 地图对象](tactical-maps.md) 原子创建 `kind="map"` 的方格场景。必填 `version:1,name,rows`。支持 `theme,legend,tokens,fog,visibility,scale,unit,diagonal,activate`。 | 场景管理员 |
| `scene.activate` | 仅 `scene`，设为当前场景。 | 场景管理员 |
| `scene.settings` | 按需传 `name`（≤100）、`visibility`、`link`（另一个可见场景的 ID，`null` 清除）。地图还可设置 `grid`（`square`、`hex`、`none`）、`grid_size`（5–500 场景单位）、`scale`（0.001–100000，单格代表距离）、`unit`（≤12 的非空单位标签）、`fog`（布尔）及 `image`（上传字符串，`null` 清除）。 | 场景管理员 |
| `scene.delete` | 仅 `scene`。删除并清除指向该场景的场景及卡片链接。删除当前项会将 `active` 设为 `null`。 | 场景管理员 |

地图两个坐标轴均为 `0…1000`，原点在左上，向右、向下递增。全图覆盖层的位置为 `left=x/10%`、`top=y/10%`。路径点统一为 `{x,y}`，`sight` 也以地图坐标单位计。实际距离为 `hypot(dx,dy)/grid_size*scale`，单位是 `unit`。 [地图校验](../scenes.py#L633) · [坐标映射](../web/v3/js/scenes-panel.js)

| 地图命令 | `data` 与行为（均含 `scene`） | 写入权限 |
| --- | --- | --- |
| `scene.fog` | 必填 `mode`（`reveal` 或 `cover`）、矩形 `x,y,w,h`。宽高至少 1，矩形右界和下界至多为 1000。揭示会扣除重叠遮盖区，遮盖会扣除重叠公开区。 |
| `scene.fog_reset` | 必填 `scene`，可选 `seat`（仅清除指定席位的探索区）或 `exploredOnly:true`（仅清除各席位探索区）。默认未传这两个选项时会同时清空全部席位的历史探索区（`explored`）以及手动揭示/遮盖区域（`reveals`/`covers`），并递增场景 `revision`；公开场景发全员提示，私密场景仅向场景管理员发审计提示。 | 场景管理员 |
| `scene.token` | 省略 `id` 新建，有 `id` 则局部编辑。新建必填 `name`（≤80）。可选 `x,y`（默认 500）、`sight`（0–1000，默认 0）、`hp`（−100000–100000）和 `max_hp`（0–100000）均默认 0，`status`（≤100，默认空串）、`visibility`（默认 `"all"`）、`seat`（控制席位 ID）、`initiative`（可见先攻单位 ID）。后两项默认或清除为 `null`。如有控制席位，棋子与绑定单位都须对该席位可见。 | 场景管理员，编辑目标须通过棋子可见性检查 |
| `scene.move` | 必填棋子 `id` 和终点 `x,y`，可选 `path` 含 1–100 个点且末点等于终点，默认单点终点。由棋子当前位置沿路径记探索。若 `settings.map_move_approval=true`，玩家只提交申请，获批才移动并更新视野。 | 通过棋子可见性检查的场景管理员，或控制该棋子的 `pl` |
| `scene.approve` | 必填申请 `id` 与 `decision`（`accept` 或 `reject`）。接受时校验申请席位、棋子控制权、可见性与原始位置，拒绝可清理失效申请。处理成功后移除申请。 | 场景管理员 |
| `scene.draw` | 必填 `path`（2–100 个点），写入一笔。 | 场景管理员 |
| `scene.undo_draw` | 仅 `scene`，撤销最近一笔，空画布也成功。 | 场景管理员 |
| `scene.mark` | 必填 `x,y`，可选 `text`（≤200，默认空串）、`kind`（`mark`、`terrain`、`secret`，默认 `mark`）和 `visibility`（管理员可设，默认 `"all"`）。 | 场景管理员或 `pl`，秘密标记仅管理员可建 |
| `scene.ping` | 必填 `x,y`，可选 `text`、`visibility` 同 `scene.mark`。在 `marks` 中记录为 `kind="ping"`。 | 场景管理员或 `pl` |
| `scene.remove` | 必填 `collection`（`tokens` 或 `marks`）与对象 `id`。删除棋子同时清理其移动申请。 | 场景管理员可删权限检查通过的棋子或任意标记，标记作者可删自己的标记 |

白板 `x,y` 是画布本地坐标，各在 `−1_000_000_000…1_000_000_000`。现有前端在 1 倍缩放下按每坐标单位 1 CSS px 渲染，视口平移和缩放由前端维护。 [白板命令](../scenes.py#L903) · [画布视口](../web/v3/js/scenes-panel.js)

| 白板命令 | `data` 与行为（均含 `scene`） | 写入权限 |
| --- | --- | --- |
| `scene.node` | 省略 `id` 新建，有 `id` 则局部编辑。新建必填 `title`（≤100），可选 `kind`（`location`、`person`、`clue`、`group`、`note`，默认 `note`）、`text`（≤2000，默认空串）、`x,y`（默认 500）、`visibility`（管理员新建默认 `"all"`）、`link`（另一个可见场景的 ID，默认或清除为 `null`）。 | 场景管理员可管理任意卡片。`pl` 只可创建或编辑自己的 `note`，可见性固定为本人，设置关联目标需管理员权限。 |
| `scene.edge` | 省略 `id` 新建，有 `id` 则局部编辑。新建必填 `from,to`，为同板上两个不同且可见的卡片 ID。可选 `text`（≤200，默认空串）、`visibility`（管理员新建默认 `"all"`）。管理员编辑待确认连线即设 `proposed=false`。公开时须显式传 `visibility:"all"`，省略会保留原可见性。 | 场景管理员或 `pl`。玩家创建的连线标记为 `proposed=true`，仅本人和场景管理员可见，玩家只能编辑本人待确认的连线。 |
| `scene.remove` | 必填 `collection`（`nodes` 或 `edges`）与对象 `id`。删除卡片会移除该卡片所连的全部连线。 | 场景管理员或 `pl`，玩家仅可删除本人可见的 `note` 或待确认连线。 |

<a id="encounters"></a>
### 战斗模板与分步掷骰

仅在 D&D 和 CoC 战役可用。请求发往同一房间 action 路由，重试保持外层操作 ID 和数据不变。模板管理员为 KP 或同时有 `map,combat,cards` 的副 KP。角色卡、素材、地图、模板、待投请求均在当前房间解析。完整示例见[战斗模板与掷骰](encounters.md)。

| 操作 | data 与结果 |
| --- | --- |
| `game.encounter_request` | 真人管理员选择 `{host,brief?,cards,scene?}`。host 为本团在线 AI 管理员席位 ID 或 `helper:授权ID`，仅一个可用助手时也可用 `helper`。cards 为去重的本团卡 ID 数组，最多 32 项，brief 最多 2000 字。无授权真人管理员且由 AI 主持时，非旁观房主也可请求 AI 处理本团玩家卡。返回 `{id,status:"requested"}`。 |
| `game.encounter_cancel` | 请求者本人用 `{id}` 取消未完成请求。 |
| `game.encounter_prepare` | 管理员提交 `{version:1,name,map?,scene?,units,notes?,request?}`。map 复用 `scene.tactical` 布局，省略 tokens、visibility 和 activate。也可用 scene 复制本团公开战棋地形。二选一。申请限定接单者、卡片清单与版本。返回 `{id,revision,status:"pending"}`，没有布阵或改卡。草案与已保存模板各最多 12 份，单份至多 128 KiB。 |
| `game.encounter_confirm` | 仅真人管理员提交 `{id,revision}`，复核规则、卡片版本、地形和站位。在自由模式且没有先攻收集或待裁定时布阵。返回 `{id,status:"confirmed",scene}` 或等待手动先攻的 `{id,status:"waiting",stage:"initiative"}`。 |
| `game.encounter_review` | 没有授权真人主持且主 KP 是 AI 时，参战真人逐席确认自己的卡，房主单独确认公开地图。`{id,revision,part:"cards"或"map",decision:"accept"或"reject",reason?}`。退回理由最多 400 字，仅供指定 AI 下次同组选卡时参考。状态为 waiting、confirmed 或 rejected。 |
| `game.encounter_discard` | 真人管理员用 `{id,revision}` 丢弃草案或移除闲置模板。非旁观的真人房主可用同一操作只移除本团闲置模板。AI 主 KP 提前清理须持有当前任务的 `templateCleanup`。均不能移除当前模板。不会删除原卡、原图和骰点。 |
| `game.encounter_act` | 当前可行动的持卡玩家或控制 NPC 的管理员提交 `{id,scene,turn,actor,action,target?,to?}`。actor、target 是棋子 ID，action 为原始动作数组的零起下标。单体指定 target，附带的 to 要仍在目标占格内。区域只传 to 落点。结果状态 resolved、miss、waiting 或 manual。等待与人工裁定都不表示已经扣款。 |
| `game.encounter_auto` | 真人 PL 提交 `{enabled:boolean}` 切换本人的全部模板骰。默认为 true，AI 和主持没有此权限。 |
| `game.encounter_roll` | 仅被请求的真人 PL 提交 `{id}`。id 是本人一次性待投 ID。不接受 `rollId`、公式、数值、目标或角色。完成后可能产生新的待投项，按最新投影展示。 |
| `game.encounter_abort` | 管理员提交 `{id,turn}` 取消当前等待，保留已发生的骰点，不替玩家结束回合。 |
| `game.encounter_rule` | 管理员在自行处理复杂动作后提交 `{id,request,decision:"resolved"或"cancel"}`，只关闭待裁定项。取消同回合未结算动作可返还动作栏。 |
| `game.encounter_remove_effect` | 管理员用 `{id,effect}` 移除状态或整片区域及其关联束缚。 |

服务端在准备先攻前检查模板容量。若本团有 AI 主 KP 且未冻结 AI，保存第 13 份模板时会在布阵成功的同一事务中移除最早的一份闲置模板。未满额、等待投骰或部署失败都不会自动清理。无自动清理条件时，满额须先手动移除。等待先攻时只能移除闲置模板，不能丢弃草案。

`view.game.encounters.templateStorage` 只给有模板管理权限的真人主持及非旁观真人房主，包含 `count`、`limit`、`automatic`。无管理权限的房主另收到按保存顺序排列的 `inactive[]`，每项只有 `id`、`revision` 和可选的 `savedAt`（Unix 秒）、`sceneName`（当前可见的公开场景名）。旧版本模板可缺少后两项。模板名、完整单位表、主持备注与地图正文仍沿用原有授权。

满额且处于自由模式时，房主在场内发送独立口令「清理旧模板」，非草稿模式的 AI 主 KP 可在本次任务内收到 `job.templateCleanup={id,revision}`。自动主持单独调度该指令，按入队时的对象和当前席位、消息版本、容量复核。只有原始目标仍是最早闲置模板才允许提交相同数据的 `game.encounter_discard`。其他任务和辅助 Agent 无此权限。

单位共 1 至 32 个。用 `{card,at,side?,art?,size?,hidden?,score?,initiativeRoll?,supplement?,actions?}` 绑定卡，临时 NPC 用 name、core 替代 card、supplement。不能重复绑定，不能把玩家卡设为隐藏。每张存量卡最多补录 40 个缺失整数项。补录生命值和上限遵守原卡资源映射，忽略与原字段数值相同的别名，拒绝值冲突或新增多个同义字段。score 表示已知先攻总值，未知时留空。D&D 可给 `initiativeRoll:{advantage?,adjustment?}`。首个 d20 的加值取自卡，adjustment 只包含额外项。CoC 直接按敏捷排序。若没有依据，草案可保存但不能批准。

动作最多 80 项，省略 actions 时可沿用卡片 `archive["战棋动作"]` 的 JSON 数组，显式空数组表示未预设动作。必填 name、kind、check。kind 可选 damage、heal、check、buff、debuff、cover、control、zone。check 可选 dnd、coc、save、none、manual。可选项包括 `origin,slot,range,attribute,adjustment,advantage,bonus,dc,dcKey,onSave,formula,area,effect,resource,cost,manual,notes`。精确字段和限制见 [battle_rules.py](../battle_rules.py)。已自动结算的记录带 `autoSettled:true`，禁止再用 game.settle 落账。可见骰点明细仍走 game.rolls。

`view.game.encounters` 按席位裁剪。请求者与指定 AI 可读相应 requests。真人管理员可读 drafts、templates 和可用 hosts。真人兜底只读分配给自己的 reviews、复核进度和阻塞原因，房主的 map 仅含公开棋子和可见地形。普通玩家只看到己方有权操作的 actors、已揭示的效果和区域，不会得到对手动作表。真人 PL 另有 `autoRoll` 与仅本人的 `rollRequests`。starting 含待投先攻的 id、turn 与 waiting。active 含 id、scene、turn、current、actors、effects、zones 与 waiting，管理员另有 pending。actors 含 token、actions、used、canAct 及可选 localCore。localCore 只补足无真人持卡人复核的临时战斗数值。任何席位均拿不到内部骰点队列和其他玩家的点击凭证。权限变化后旧操作 ID 只能重放仍获授权的结果。

`rollRequests[]` 的 `id` 用于点击。可选的 `rollId` 是服务端预留的骰点记录编号，只有获准点击时才会生成点数。浏览器在当前房间的 `view.game.rolls` 中按 `id === rollId`、`seat === view.me.id` 和 `autoSettled === true` 匹配本次结果，使用 `detail` 绘制骰面、`total` 显示总计。旧版待投项缺少 `rollId` 时仍可按原流程提交，跳过动画结果展示。客户端不得用最近一条骰点推断本次结果。

### 可选战棋扩展

- `scene.tactical` 可以使用内置素材或本团同类别的上传编号，拒绝外链。首个场景默认激活，也可显式指定 `activate`。`scene.settings` 可传 `tiles:{"C3":"."}` 更新地形。也可使用 `{scene,theme}` 换战棋背景，或 `{scene,terrain:{at,name,kind,art}}` 给单格设定图例。不能同时传 `terrain` 和 `tiles`。网格类型与格长保持固定。`scene.token` 支持 `at,size,side,art`，管理员可调整位置和先攻绑定。
- `game.roll` 可选 `data.tactical:{scene,actor,mode,to,target?,radius?}`。单体使用 `target` 棋子 ID，范围使用 `radius`。仅当前场景的合法行动者或战斗主持可附带演出。地图 `effects[]` 最多 8 条，含 `roll,actor,from,to,mode,target?,radius?`。只消费可见棋子、位置和已获授权的骰点交集，按 `roll` 去重，不重复结算。
- `scene.move` 的 `data` 可传 `{scene,id,to:"C3"}`。`to` 与连续坐标及路径互斥。旧客户端在战棋图上给出的坐标按格吸附，服务端统一计算路径和占格。玩家开战后须在当前场景行动。移动返回 `{ok:true,to,cost,pending}`，`pending` 为真时必须等 `scene.approve`。服务端重验回合、路径与占地。
- `scenes.items[].tactical` 含 `version,theme,rows,legend,diagonal`。迷雾下的未知格返回 `?`，图例只列可见符号。棋子额外含 `at,size,side,art,canAct`。`canAct` 表示当前玩家可以用此棋子执行战棋行动，主持权限另外核验。代理不继承原玩家视野，已隐藏的棋子不会继续探索。申请额外含 `to,cost`。俯视 PNG 与战棋菱形视图共享坐标和席位权限。战棋不创建第二份先攻表、角色卡或骰点记录。
- 普通地图的命令和响应保持不变。完整 [字段结构](tactical-map.schema.json) 与 [示例、错误和重试](tactical-maps.md)。

### 战役战棋素材

所有图片接口使用同源真人登录 Cookie，每次查询本战役成员身份。禁止用桥接租约直接读图片。房间投影的 `tacticalAssets` 可选，普通玩家只收到自己的上传，有地图管理权的席位收到本团清单。字段为 `id,kind,name`，真人另有 `own`。图片仅在战棋中通过素材编号使用，不能传路径和外部 URL。内置与自定义示例见[战棋素材](tactical-maps.md#战棋素材)。

| 接口 | 约定 |
| --- | --- |
| `POST /api/rooms/{rid}/tactical-assets?kind=background` | `kind` 取 `background`、`token` 或 `terrain`。二进制请求附 `X-Filename`，使用 URL 编码的 1–24 字素材名。也支持 JSON 的 `filename` 与 Base64 `data`。返回一项素材元数据。仅未封存战役的玩家、主持和副主持可上传，校验静态位图并重新编码。 |
| `GET /api/rooms/{rid}/tactical-assets/{hex}` | 去掉 `room:` 前缀后的 24 位编号。上传人、地图管理员或本席投影中可见此图的成员可读，响应为私有、不缓存。其他战役不可引用或下载。 |
| `GET /api/rooms/{rid}/tactical-backgrounds/{sceneId}` | 读取有权限的指定战棋背景。开启迷雾时，普通成员投影为 `theme:"masked"`，客户端只加载本席的等距底图，未揭示部分和界外格在服务端已遮黑。 |
| `POST /api/rooms/{rid}/tactical-assets/{hex}/delete` | 发送空对象 `{}`。本团上传者或地图管理员可以移除闲置素材。其他地图仍有绑定则拒绝，返回 `{ok:true}` 表示删除成功。 |

素材保存在按房间区分的 `map_assets`，清单随战役的冷场景数据存储，不进入聊天记录、公共静态目录和个人卡库。更换图片会通知同桌更新。玩家的个人战棋背景选择按房间、席位、战棋 ID 保存在浏览器中，未改动桌面背景设置。

### 投影与 PNG

- 地图另有 `grid,grid_size,scale,unit,fog,has_image,revision,reveals,tokens,marks,proposals,current`。公开区 `reveals` 为 `{x,y,w,h}[]`。`has_image` 表示存在已上传的底图，缺省底图也能渲染。只有场景管理员收到布尔字段 `can_undo_draw`。 [地图投影](../scenes.py#L934)
- `tokens` 项含 `id,name,x,y,sight,hp,max_hp,status,seat,initiative,visibility`。按棋子和绑定单位权限过滤，己方棋子通过权限检查后始终显示，其他棋子还需通过迷雾检查。`marks` 项含 `id,x,y,text,kind,visibility,author`，同样需要通过可见性和迷雾检查，`secret` 仅管理员可见。`proposals` 项含 `id,seat,token,path,origin:{x,y}`，仅申请者和场景管理员收到，并受棋子可见性权限过滤。 [地图对象投影](../scenes.py#L946)
- `current` 是战斗中当前先攻单位匹配到的已投影棋子 ID 或 `null`。战棋只按 `initiative` 明确绑定选取。没有绑定且未主动解绑时，可用同席位唯一的未绑定棋子补位。隐藏绑定不会选取替身。有己方棋子时另返回首个己方棋子的 `origin:{id,x,y}`、其他可见棋子的 `relative:{id,dx,dy,distance}[]`。`dx,dy` 是场景坐标差，`distance` 已换算为 `unit`，三者均取到两位小数精度。 [先攻与相对位置](../scenes.py#L1067)
- 白板另有 `nodes:{id,author,kind,title,text,x,y,link,visibility}[]` 和 `edges:{id,author,from,to,text,visibility,proposed}[]`。卡片的关联目标不可见时，`link=null`。连线及其两个端点均可见才返回该连线。 [白板投影](../scenes.py#L1110)
- `GET /api/rooms/{rid}/maps/{sceneId}` 用同源登录 Cookie 请求，需占有房间席位。AI 下载使用 `Authorization: Bearer <lease>`，租约必须绑定同一房间。成功返回 `200 image/png` 并附带按观察者、底图与迷雾计算的 `ETag`；客户端携带匹配 `If-None-Match` 时直接返回 `304 Not Modified`（跳过 PNG 重编码）。带版本查询串 `?v=` 时返回 `Cache-Control: private, no-cache`，未带版本参数时返回 `Cache-Control: no-store`。鉴权失效返回 401，白板或未获准地图返回 403，场景 ID 不存在返回 400，关联底图资源缺失返回 404。 [房间路由](../server.py#L623) · [HTTP 错误](../server.py#L777) · [资产查找](../storage.py#L295)
- 底图以 `scene.settings` 的 `data.image` 上传，接受原始 Base64 或 `data:image/png;base64,…`、`data:image/jpeg;base64,…`、`data:image/webp;base64,…`。按实际文件内容验证 PNG、JPEG、WebP，解码后最大 4 MiB、1600 万像素，依赖 Pillow。操作 JSON 请求体另有 9 MiB 上限。`image:null` 恢复缺省底图。 [上传校验](../scenes.py#L313) · [请求体](../server.py#L455)
- PNG 按原比例缩略至最多 1200×1200，缺省底图为 1000×1000。笔迹先栅格化，再根据席位权限遮黑未揭示像素。`fog=true` 时普通席位看到公共揭示区、本席位的历史探索和有权看到的己方棋子视野，显式遮盖优先。场景管理员或 `fog=false` 时跳过像素遮罩。非管理员 AI 若有己方棋子，PNG 还会以第一枚己方棋子为中心、以 `max(120,sight)` 为半径裁图，坐标标签使用全图坐标。JSON 投影由前端叠加棋子、标记和网格，底图原件、笔迹路径和私有迷雾状态由服务端保管。 [PNG 渲染](../scenes.py#L1172)
- 地图 `revision` 更新于换底图、设置迷雾、编辑迷雾区、绘画和实际撤销。棋子移动及视野探索也可能改变 PNG，页面根据场景 ID 和场景 `revision` 更新图片地址，使用 `?rev=` 区分修订。无关聊天不触发重新下载。战棋每图最多 64 枚棋子。普通地图棋子、场景、标记、移动申请、卡片、连线、画笔、迷雾区域及每席位探索圆各有 500 项上限，移动插值过长时也会被拒绝。 [修订号](../scenes.py#L423) · [图片请求](../web/v3/js/scenes-panel.js) · [路径与数量限制](../scenes.py#L153)

玩家移动本人控制的棋子。若房间开启审批，`ok` 表示申请提交成功，前端等待下一次投影确认申请与位置。

```json
{"id":"move-7c0f","op":"scene.move","data":{"scene":"map-id","id":"owned-token-id","x":480,"y":320,"path":[{"x":400,"y":320},{"x":480,"y":320}]}}
```

玩家在可见的白板上添加个人便利贴，随后从 `nodes` 获取卡片 ID。

```json
{"id":"note-156a","op":"scene.node","data":{"scene":"board-id","title":"码头的钥匙","text":"找守夜人核对门锁","x":420,"y":260}}
```

<a id="admin"></a>
## 7. 站点管理后台

只有 `user.isAdmin === true` 的登录账户显示后台入口。直接打开后台页面、加载后台专用脚本/样式、访问每个后台 API 时，服务端均检查当前有效会话与站点角色。页面重新获得焦点、从浏览器历史恢复或被撤权时重新验证，及时撤下后台数据和一次性凭证。首位管理员由操作者在服务器本机指定。[本机初始化说明](../README.md#站点管理)

以下为普通同源 JSON 请求。后台 POST 直接传表中请求体，**不包房间 action 信封**。列表统一返回 `{items,total,page,pageSize}`，页码从 1 起，固定每页 25 条。搜索字词 `q` 最长 120 字符。页码和筛选值变化时，应防止慢响应覆盖新列表。

| 方法和路径 | 请求或筛选 | HTTP 200 的响应 |
| --- | --- | --- |
| `GET /api/admin/dashboard` | 无 | `{status:"ok",counts,settings}`。计数为 `users,activeUsers,disabledUsers,admins,rooms,archivedRooms,activeSessions,activeLeases` |
| `GET /api/admin/settings` | 无 | `{siteName,registrationsOpen}` |
| `POST /api/admin/settings` | `{siteName?,registrationsOpen?}`，至少一项 | 更新后的设置。站点名去空白后 1–60 字符，注册开关为布尔 |
| `GET /api/admin/users` | `page?,q?,status?,role?` | 分页账户列表。按账号名或 ID 搜索；状态 `all / active / disabled / reset`，角色 `all / member / admin` |
| `POST /api/admin/users` | `{name,requestId}` | `{user,resetToken,expiresAt}`。创建待设密码的普通账户，凭证仅本次显示 |
| `POST /api/admin/users/{uid}` | `{siteRole?,disabled?}` | 更新后的**账户对象本身**。角色 `member / admin`，停用开关为布尔。角色变更使该账号原会话失效 |
| `POST /api/admin/users/{uid}/password` | `{requestId}` | `{resetToken,expiresAt}`，为已启用的普通账号签发新凭证并撤销原有访问。管理员密码通过服务器本机重置 |
| `POST /api/admin/users/{uid}/sessions` | `{}` | `{revoked}`，数字为撤销的 Web 会话数 |
| `GET /api/admin/users/{uid}/delete` | 无 | 返回只读预览 `{user,agents,rooms,blockers,impact}`。不返回密钥、配对码、聊天正文或房间邀请码 |
| `POST /api/admin/users/{uid}/transfer-room` | `{roomId,successorId,impact}` | `{transferred:true}`。接任人须为预览中该房间现有的可用真人主持，传其账号 ID。交接独立提交，成功后重新预览 |
| `POST /api/admin/users/{uid}/delete` | `{confirmName,impact}` | `{deleted:true,user:{id,name},counts:{agents,seats,rooms,memberships,returned}}`。依次统计移除的大厅 AI、移除的席位、受影响的房间、移除的成员关系和交还原主的代管席位 |
| `GET /api/admin/rooms` | `page?,q?,status?` | 分页房间列表。可搜索房间名、ID 或房主名；状态 `all / active / archived`。封存筛选包括房内结团和站点封存 |
| `POST /api/admin/rooms/{rid}` | `{archived:true}` 或 `{archived:false}` | 更新后的**房间列表项**。修改的是 `siteArchived`；解除后请再次查看综合字段 `archived` |
| `GET /api/admin/audit` | `page?` | 分页审计记录，按 ID 从新到旧 |

- 后台账户项为 `{id,name,siteRole,disabled,resetRequired,localPasswordOnly}`。必须保留至少一位可用管理员；晋升前账户须已启用并完成密码设置。操作自身账户后，若收到 401，返回身份验证流程。
- 后台房间项为 `{id,name,type,ownerName,seats,updated,siteArchived,archived}`，`updated` 是 Unix 毫秒。`siteArchived` 决定后台封存按钮；主页的战役状态用 `archived`。审计项为 `{id,at,actor,actorId,action,targetType,targetId,details}`，`at` 是 Unix 毫秒。
- 签发邀请/重置凭证的 `requestId` 允许英文字母、数字、下划线、连字符，长度 16–80，UUID 可用。相同 ID 重放会收到 400，服务端不会再次披露凭证。响应丢失时先刷新账户列表，确认目标后用**新的**操作 ID 重发密码凭证。新凭证替换旧凭证，有效期 30 分钟；`expiresAt` 为 Unix 毫秒。用户在登录页将其作为 `/api/password-reset` 的 `token` 提交。仅在本次操作界面显示凭证，关闭后清除。

### 删除账号与房主交接

- 预览中 `user` 是后台账户项，`agents[]` 包含 `{id,name}`。房间项为 `{id,name,owner,seats,successors,blockers}`，其中 `owner` 表示目标账号是否为房主。`seats[]` 包含 `{id,name,kind,role,action}`，`remove` 移除自有席位，`return` 解除代管并保留其他账号的旧 AI。接任人项为 `{id,name,seat}`。
- 满足任一账号或房间 `blockers` 时禁止提交删除。先交接房主，或在房间设置其他主持。交接不会授予新的主持权限，也不会自动删除。取消删除不撤销先前单独确认的交接。
- 确认时原样提交 `impact`，并要求操作者输入与预览完全一致的 `confirmName`。账号名不匹配返回 400。禁止后台自删及移除最后一名可用管理员，返回 403。目标已不存在返回 404。预览过期或仍需交接返回 409，清空旧输入，重新获取预览。不得按名称自动换用新 ID 或自动重试。
- 删除会在同一写事务中移除账号和关联授权、清理自有席位和任务并写入 `user.delete` 审计。交接另记 `room.transfer`。保留共享房间、存档、原有历史受众与其他账号仍获授权的任务。使用新的房间 `revision` 刷新席位，保持其他席位的 `accessRevision`。设备本地记忆不由站点删除。

后台路由、字段与浏览器交互见 [admin.py](../admin.py)、[web/admin.js](../web/admin.js)。

<a id="acceptance"></a>
## 8. 重构后的联调验收

| 用哪个身份做什么 | 观察什么 |
| --- | --- |
| 用两个独立会话作为人类 KP、PL 创建/加入同一战役，刷新、离房再返回 | 大厅能恢复登录态和成员身份，两端收到相同公开消息，回执与轮询不会重复渲染 |
| 创建私聊并修改监听权限，用有监听权的非成员查看，再撤销其权限；另测隐藏/修订事件与断线重连 | 完整快照能移除旧私聊；修订覆盖同一事件；重连先全量，离开后迟到响应不能污染下一房间 |
| PL 调查、提交检定与卡片变更，KP 处理审批，进入战斗并结束回合 | 判定采用服务器结果；玩家视图只显示本席可读的数据，隐藏单位、待批请求及主持操作按投影变化 |
| 地图增加遮挡、移动棋子并处理审批，白板加入便笺和连线 | 以两个身份分别读取 PNG、场景对象与事件，移动和权限变化后视野随之更新 |
| 分别使用 AI 席位管理员、其他房内成员、站点管理员账号进入页面 | 终端私密记录只到达该席管理员；普通账号看不到后台入口，直达后台页面和 API 也无法取得内容 |
| 房内结团、导出 full/story，再从后台封存、恢复 | 两份 HTML 可下载且不包含私聊或终端；房内结团可发 OOC，站点封存后房间 action 被拒绝，解除站点封存后按原战役状态展示 |
| 在临时账号上签发重置凭证、重置密码、撤销会话 | 凭证只显示一次、用后失效，旧会话不能继续读取；管理页面及时清除敏感视图 |

本地可从 `python -m unittest discover -s tests -v` 运行现有服务端回归。前端联调包含多套浏览器脚本，均启动独立临时服务和数据库，使用条件见各脚本。房间、后台鉴权、规则裁剪和旧入口跳转的可执行样例见 [房间 HTTP 测试](../tests/test_room.py)、[后台 HTTP 测试](../tests/test_admin.py)、[游戏规则测试](../tests/test_game.py)、[场景测试](../tests/test_scenes.py)、[房间浏览器验收](../tests/browser_acceptance.py)、[增量渲染与规则裁剪验收](../tests/frontend_render_acceptance.py)、[跑团桌浏览器验收](../tests/v3_browser_acceptance.py) 和 [后台浏览器验收](../tests/admin_browser_acceptance.py)。
