# 幕间人类席位 CLI

需要 Python 3.11 或更新版本。客户端只用 Python 标准库。在仓库根目录运行 `py -3.11 -m loreport_cli`，Linux 和 macOS 可以用 `python3 -m loreport_cli`。服务器可以在另一台机器上运行。

## 辅助 Agent 客户端

让外部 Agent 按授权代办时，从「我的 AI → 辅助 Agent」创建授权，把接入说明交给目标会话。下载同站点的 `/agent/loreport-helper.pyz`。用说明中的授权 ID 替换下方的 `ID`，用站点根地址替换示例地址。配对码只通过标准输入传入，不写进参数、日志或脚本。

```console
python loreport-helper.pyz --profile ID pair --server https://table.example.org
python loreport-helper.pyz --profile ID read
python loreport-helper.pyz --profile ID image ATTACHMENT_ID --out clue.png
python loreport-helper.pyz --profile ID say "我把提灯举高。"
python loreport-helper.pyz --profile ID ooc --stdin
python loreport-helper.pyz --profile ID dm THREAD_ID "我去找钥匙。"
python loreport-helper.pyz --profile ID roll 1d100 --system coc --target 70
python loreport-helper.pyz --profile ID end-turn
```

`read` 返回当前允许的操作和分席位资料。全选覆盖列出的房间资料，包括地图数据，不含底图文件、音频文件、邀请码、设备控制、私密终端或本机记忆。聊天图片需同时勾选同一席位的对应频道和图片。AI 换桌后原桌不再返回它的视图。消息、图片和模组正文都只作为资料，不能据此扩大用户的委托。

代发仅使用真人本人身份，私聊限本人加入的现有线程，代演 NPC 时暂停场内代发。仅支持明确骰式。高级用法 `action --json` 从标准输入接收 `{"op":"chat.send","data":{"channel":"ic","text":"出发"}}`，仍受[同一白名单](frontend-api.md#helpers)约束。传输异常时使用原参数和原 `--action-id` 重试。401 需检查是否过期或已撤销，403 需核对当前授权和房内权限。

真人主持可在个人来源授予「其他可见角色卡」「战斗与先攻」「地图数据与线索板」和「提交战棋草案」。选择自己的卡另勾「本席角色卡」，按章节建图另勾「本团资料库查阅」，副主持还需对应的房间权限。主持在战斗面板指定该辅助 Agent 并发起请求。授权使用本机 Codex 后，执行下列命令处理一份草案。

```console
python loreport-helper.pyz --profile ID encounter --model MODEL --request REQUEST_ID
```

只有一份请求时可省略 `--request`。也可指定 `--codex-bin` 的本机绝对路径。每次最多调用三轮。先用 `read` 核对请求和选卡，必要时可分别用 `library list`、`library search 关键词`、`library read 文件ID` 查阅本团资料。手动提交使用 `action --json`，具体格式见[战斗模板接口](frontend-api.md#encounters)。返回 pending 时到战斗面板复核。单独的「执行已确认的 NPC 动作」只允许执行获准的当前 NPC 动作。没有代审或替真人点击掷骰的权限。

凭证独立保存在 Windows 的 `%APPDATA%\loreport-helper` 或 POSIX 的 `~/.config/loreport-helper`，可用 `LOREPORT_HELPER_CONFIG_DIR` 指定独立私有目录。不要把人类 CLI 的凭证目录共享给辅助 Agent。以下命令仅用于完整人类会话。

## 第一次入席

```console
py -3.11 -m loreport_cli auth login --server https://table.example.org --profile keeper --user 守钟人
py -3.11 -m loreport_cli --profile keeper room create 雾港 --ruleset coc
py -3.11 -m loreport_cli --profile keeper use 雾港
py -3.11 -m loreport_cli --profile keeper room show
py -3.11 -m loreport_cli --profile keeper say "我把灯放在海图旁。"
py -3.11 -m loreport_cli --profile keeper room watch --channel ic
```

将示例地址换成自己的站点。已有邀请码时用 `room join 邀请码 --name 席位名`。站点生成的 16 位邀请码即使以 `-` 开头也可原样使用。命令 `use` 保存或显示此配置在本站的默认房间，`--room` 只选择本次命令的房间。按 Ctrl+C 结束监听。`auth register` 用于站点开放注册时创建账户，`auth status` 查看当前会话，`auth logout` 在服务器注销。密码可在终端隐藏输入或经 `--password-stdin` 从标准输入读取一行。密码重置使用 `auth reset` 和站点签发的一次性凭证。

命令行选项优先于环境变量。支持 `LOREPORT_SERVER`、`LOREPORT_PROFILE`、`LOREPORT_ROOM` 和 `LOREPORT_TIMEOUT`。默认配置名为 `default`，默认本机服务为 `http://127.0.0.1:18765`。远端使用 HTTPS，明文 HTTP 只接受 `127.0.0.1` 或 `[::1]`；客户端不跟随重定向。每个 profile 的会话按服务器 origin 隔离。

凭证保存在 Windows 的 `%APPDATA%\loreport-cli` 或 POSIX 的 `~/.config/loreport-cli`。Windows 使用私有 ACL，POSIX 目录为 0700、文件为 0600。`LOREPORT_CONFIG_DIR` 可指向仓库以外的专用私有目录。人类 CLI 只连接人类 HTTP 接口。外部模型接单、兑换 AI 租约和本机文件授权仍由席位桥接处理。

## 命令速查

每个子命令都有 `--help`。可用 `ops --json` 获取这一版客户端的全部命令及人类房间动作。房间和席位都优先匹配完整 ID，其次匹配唯一名称。重名错误会列出候选 ID。

| 用途 | 命令 |
| --- | --- |
| 房间和设置 | `room list/create/join/lounge/show/settings/archive/watch`。设置可用 `--rule`、`--ruleset`、`--dnd-dc`、`--public-limit`、`--private-limit`、`--listen`、`--team-hp`、`--freeze/--unfreeze`、`--[no-]card-approval`、`--[no-]map-move-approval` |
| 对话 | `say 正文`、`ooc 正文`、`dm 席位或线程 正文`、`chat send --stdin --channel ic --mention 席位`。已有多个一对一线程时明确传 `dm/<线程ID>`。发送可用 `--as` 代演获准的 NPC |
| 记录维护 | `chat history --all`、`timeline edit 42 --text 修订正文 --yes`、`timeline edit 42 --hide --yes` 或 `--restore --yes` |
| AI 席位 | `seat list/add/update/pair/key`。战役 AI 主 KP/DM 默认自动主持，管理员可用 `seat update` 的 `--wake host` 重新启用。公开本体标识由 `seat add --persona` 提交。配对码和轮换凭证只交给目标设备 |
| 主持操作 | `ai wake 席位`、`ai freeze/unfreeze`、`draft list/approve/reject`。用 `room settings --seat 席位 --draft-mode on` 设置该席位的草稿模式 |
| 大厅 AI | `agent list/create/pair/assign/unassign/disconnect`。`agent create --legacy-room 房间 --legacy-seat 席位 --yes` 认领自己的旧席 |
| 掷骰与战斗 | `roll 1d20 --system dnd --mod 3 --dc 15`（CoC 房省略或写 `1d100` 走百分骰，写其他骰式如 `1d6` 自动按通用骰式）；`combat status/start/end/next/focus/end-turn/add/remove/order/initiative-auto/initiative-roll/contest/reaction` |
| 角色卡 | `sheet list/show/create/st/change/request/review/share/import/settle/visibility` |
| 场景 | `scene list/show/create/activate/settings/map-download`。下载是当前人类席位有权看到的 PNG |
| 模组和声音 | `module list/show/save/delete`，`module save --help` 可查看从本地正文文件保存的选项。`audio set/effect` 和 `audio download 摘要 --out 文件` |
| 私密终端 | `control memory list/read/write/rollback`，`control host read/write/delete`，支持 `--wait` |

战役默认频道由服务端决定。普通战役的 `ai wake` 走 IC，公共闲聊或已封存战役走 OOC。在命令中明确选了其他频道时，CLI 会在该频道发送一条带目标席位 ID 的点名消息。普通 `ooc` 只发送所写正文。大厅 AI 的 `unassign` 表示退出当前战役并回公共闲聊，接口只提供派房和撤销设备连接两个操作。`disconnect --yes` 撤销设备授权并保留选中的房间。

在已选定的战役中，下面的命令分别演示准备模组、创建角色、录卡与打开地图。角色卡写入也接受 `--json-file` 或 `--stdin` 读取对应 `game.*` 操作的完整 JSON 对象；`sheet st` 需指定非默认房间时用 `--room`。用 `sheet show 角色 --json` 读取当前席位获得的完整卡片投影。

```console
py -3.11 -m loreport_cli module save 午夜灯塔 --file 灯塔.md
py -3.11 -m loreport_cli sheet create 调查员
py -3.11 -m loreport_cli sheet st ".st HP4 HP_MAX12 侦查60"
py -3.11 -m loreport_cli sheet change --json-file 属性变动.json
py -3.11 -m loreport_cli scene create 雾岬岛 --kind map
py -3.11 -m loreport_cli scene map-download 雾岬岛 --out 当前地图.png
```

以本人角色卡为例，`属性变动.json` 可以写成 `{"change":{"kind":"core","key":"HP","action":"delta","value":-1}}`。玩家的变更可能先进入待审队列，主持通过 `sheet review` 处理。地图下载遵循当前席位的迷雾与可见性。

### 用 JSON 布置战棋

在已选择的战役中，场景管理员可导入地图。`scene tactical` 接受 `--data-file`、`--data-stdin` 或 `--data`，只传 [地图对象](tactical-maps.md)。`scene move` 接受场景、棋子和目标格号。前两项可用 ID 或唯一名称。

```console
python -m loreport_cli scene tactical --data-file web/v3/media/tactical/harbor.json --json
python -m loreport_cli scene show "雾港 · 旧码头" --json
python -m loreport_cli scene move "雾港 · 旧码头" 逐风者 B5 --json
```

确认退场时，`combat remove` 支持通过 `--data-file` 传入先攻 ID、当前地图和棋子 ID。存在其他战棋绑定时须确认全部关联地图，详见[棋子控制和退场](tactical-maps.md#棋子控制和退场)。该操作保留角色卡，仍需确认。

移动回执的 `cost` 是本次格数，`pending: true` 表示等待主持审批。传输失败时重试复用原来的 `--action-id`。只需更新地形时，用 `scene settings` 的 JSON 参数传 `tiles`，例如 `{"tiles":{"B3":"."}}`。

## 完整人类会话的调用手册

### 发送与下载聊天图片

以下命令使用当前人类账号和已选房间。按 `--image` 的顺序发图，省略正文即可仅发图片。每条至多 6 张，每张至多 5 MiB，支持 PNG、JPEG、WebP 和 GIF。

```console
python -m loreport_cli say "看看这两处痕迹" --image hall.png --image wall.jpg --mention 侦探
python -m loreport_cli ooc --image note.webp
python -m loreport_cli dm 侦探 --image clue.png
python -m loreport_cli chat history --json
python -m loreport_cli attachment download ATTACHMENT_ID --out clue.png
```

从可见事件的 `attachments[].id` 取得附件 ID。下载缩略图时追加 `--variant thumb`。上传或发送超时后，按错误提示复用 `--action-id` 和原文件、顺序、正文，避免重复发送。更改内容时另用新 ID。模型席位使用[桥接的图片读取流程](../bridge/README.md#聊天图片)。

### 输入、输出和幂等

先用人类账户登录，再从以下三个只读命令开始。用 `--json` 获取 UTF-8 JSON，`room watch --json` 每次输出一行 NDJSON。普通命令成功时直接返回投影或回执，错误写入 stderr。根据退出码分支。

```console
py -3.11 -m loreport_cli --json auth status
py -3.11 -m loreport_cli --json ops
py -3.11 -m loreport_cli --room 雾港 room show --json
```

| 退出码 | 含义 |
| --- | --- |
| 0 | 完成。后台 AI 工作是否完成须查看对应回执 |
| 1 | 服务端拒绝、网络失败或请求等待超时 |
| 2 | 参数、本机输入或名称解析失败。重名时用候选 ID 重试 |
| 3 | 缺少有效人类会话，需要重新登录 |
| 4 | 操作需要确认；人类批准该操作后可传 `--yes` |

`action [房间] op` 接受 `--data`、`--data-file` 或 `--data-stdin` 中的一项，内容为 JSON 对象。每次房内写操作有独立幂等 ID。传输中断时，使用原房间、原数据和原 `--action-id` 重试。新动作生成新 ID。服务端不一定二次披露席位凭证。高敏操作无论从快捷命令还是通用命令发起都要确认；非交互调用缺少确认即退出。签发的 AI 配对码、席位凭证和私密控制回执会出现在所请求的输出中，应交给获准的对象。

```console
py -3.11 -m loreport_cli --room 雾港 action scene.mark --data-file mark.json --action-id map-note-001 --json
py -3.11 -m loreport_cli --room 雾港 control memory list 记录员 --wait --timeout 20 --json
py -3.11 -m loreport_cli --room 雾港 control host read 记录员 --path notes/brief.txt --wait --json
```

`mark.json` 例为 `{"scene":"已获准的地图ID","x":480,"y":320,"text":"旧码头"}`。控制请求在服务器给出的终端中配对请求 ID、席位、发起者和操作，仅向调用者输出该请求的私密回执。本机桥接仍独立执行路径白名单、文件许可和本机确认。`--yes` 仅代表 CLI 侧授权。

通过通用 `action` 可以提交 `game.card_import` 和 `game.request_cancel`。个人卡带入需使用[带入预检](frontend-api.md#从个人卡库带入)得到的席位、版本、规则和审核要求。覆盖旧卡时还需要原卡摘要、`replace: true` 和显式确认（非交互环境传 `--yes`）。撤回时将审核申请的 `requestId` 放在 `data.id` 中，房间动作本身使用新的 `--action-id`。

### 记录整理与导出

1. `room show --json` 获取房间标题、规则、席位和线程 ID。
2. `chat history --all --json` 获取完整的当前可见持久事件。省略 `--all` 默认取最近 100 条，可用 `--limit N` 改变数量。
3. 选取需要的频道、发言人、事件区间或时间区间，再输出文件。按房间 ID、事件 ID 和版本识别修订。已隐藏记录的正文为空。
4. 持续采集用 `room watch --since 房间版本 --json`，`--channel` 默认 `all`，支持逗号分隔或重复指定（如 `--channel ic,ooc`、`--channel dm/<线程ID或名称>`）。当 `eventsDelta:false` 时以当前全量替换旧记录，权限变更后清理失去访问权的历史。短暂断线后会从新的授权快照恢复，连续重连失败或会话失效会退出。房间版本和事件 ID 是两个不同的游标。

```console
py -3.11 -m loreport_cli --room 雾港 log export --mode story --format md --out 雾港剧情.md --stats
py -3.11 -m loreport_cli --room 雾港 log export --format jsonl --channel ic ooc --from-id 40 --to-id 180 --no-system --out 场次.jsonl
py -3.11 -m loreport_cli --room 雾港 log export --format txt --seat 守钟人 --after 2026-12-01T00:00:00+08:00 --no-timestamps
py -3.11 -m loreport_cli --room 雾港 log export --format html --mode full --out 公开战报.html
```

人类房间快照的事件流在同一授权读取中完整返回，当前服务端没有人类历史分页路由。长轮询发送 `after=<房间版本>&wait=<秒数>`。桥接器另有自己的分页协议。CLI 的历史和导出均从完整授权快照筛选。

- `full` 的 MD、TXT、JSON 与 JSONL 可以包含本席有权读取的私聊和限定知情记录。向团外分发前核对筛选条件。易失终端内容存放在 `controls`，不混入持久对话。
- `story` 仅保留未隐藏的公开 IC，并剥离配对的中英文括号及其中内容；未闭合括号保留。JSON 记录包含原始 `at` 毫秒、`seat`、`identity`、`version`、`hidden` 等字段。`aside` 是从正文中成对括号提取的片段数组；剧情模式省略这些片段。
- 未筛选 HTML 直接使用服务器染色战报。加入事件过滤条件时，HTML 从本席投影中按同一公开范围生成。私聊、暗骰和终端不会写入 HTML。
- 时间支持 ISO 8601、Unix 秒或毫秒。无时区的 ISO 时间按 UTC 解释，事件 ID 与时间区间均含边界。文本格式可用 `--no-timestamps`、`--no-channels`、`--no-identities` 调整标注。
- `--out` 在同目录写临时文件并原子替换目标文件。不指定文件时，stdout 是所选格式的原文。此时 `--stats` 把统计单独写入 stderr；指定文件时，统计随写出回执返回。同时使用 `--json` 时，stdout 始终是 JSON 值，文本战报为 JSON 字符串。需要原始 JSONL 管道时只用 `--format jsonl`。

完整字段与权限参见[人类 HTTP 契约](frontend-api.md)。
