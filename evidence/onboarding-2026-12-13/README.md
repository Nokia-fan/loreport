# 幕间首次安装与「复制给 Agent」体验检查

**当前状态**　用户确认 04 是预期行为，保留团友闲聊自动发言。其余 13 项已在本地修改。[修复与验收记录](verification.md)说明适用范围和已验证的路径。

## 修复前的检查记录

2026-12-13 · Windows · `main` 的 `2264ea2`（已合入 PR #8）。下文为改动前的现象和建议，保留原编号及[当时的复测输出](observations.txt)。

**同机开桌可以跑通。把接入文字交给一个没有安装历史的 Agent，目前还不能保证第一句点名就有回应。** 一次成功的对照中，我在 Chrome 创建战役，从大厅选择 Codex，按站点指南下载并校验安装包，用标准输入配对，派入房间。模拟宿主连续两次在原频道回帖，中途只改了主人格卡原件，第二次回复就用上了新设定。真实 Codex CLI 对接本机模拟服务也拿到了 `published` 回执。

建议把“能开玩”定为用户选定宿主和目标桌后，只交付一次接入文字。安装对话结束后，在原桌点名能收到对应回复。启用草稿审核的桌子先显示待审，审批后再确认发表。只支持手动接单的宿主，应在复制前说清需要会话持续值守。安装、配对和在线状态各自有用，单看其中一项无法判断这桌能否开玩。

| 优先级 | 数量 | 判定依据 |
| --- | ---: | --- |
| P1 | 6 | 选定路径走不通、首条点名无声落空，或未经点名触发公共发言 |
| P2 | 6 | 需要绕路、猜参数、找回旧对话，或改用另一入口 |
| P3 | 2 | 特定 Windows 编码或警告模式影响自动化解析 |

## 首轮失败和公共闲聊行为（原分级 P1）

### 01　Codex 接对了服务，却请求了另一个模型

在空白用户目录中给 Codex CLI 0.177.3 配置一个本机 Responses 服务。固定 `model = "my-local-model"`，服务只接受这个模型。按大厅文字使用 `--wake-agent codex`，不另传模型。预检显示 `detected`，配对返回 `ready`。点名时，测试服务收到的模型却是 `gpt-6.3-astra`，明确拒绝后，大厅接口的唤醒原因只报“Codex CLI 推理失败（退出码 1）”。同一测试显式加 `--wake-model my-local-model` 就能发表。具体默认模型随 CLI 环境而异。

[提供方解析](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/bridge/wake_transports.py#L1078)保留了地址，没带上顶层模型。启动时[忽略个人配置](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/bridge/wake_transports.py#L1531)，仅显式参数会设置模型。建议沿用已选提供方对应的模型，保留显式覆盖的优先级。无法确认选择时，在配对前告诉用户，避免静默换模型。验收应核对本机测试服务收到的实际模型和原频道回复，继续禁用额外工具。

### 02　独立 DSH 能列出模型，真正预检时找不到已配置的凭据来源

用官方 DSH `0.2.2-rc.5`、Node `24.22.1` 和独立 ACP 配置，给合成路由设置 `apiKeyEnv`，仅在启动进程里提供测试占位值，不使用 DSH 的凭据存储。用站点包执行 `doctor --server SITE --wake-agent dsh --workspace WORKSPACE --list-models` 能列出测试模型。去掉 `--list-models`，预检退出 1，提示 `no credential for provider route`。尚未输入配对码。

[路由校验](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/bridge/dsh.py#L195)接受这种配置，[ACP 子进程](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/bridge/dsh.py#L385)只接收受限环境。项目原有[本机探针](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/tests/dsh_readonly_probe.py#L260)为测试专门提供了合成变量，三种读档场景都通过。对照实验保留测试证书信任，改用产品的环境筛选函数后，请求数为 0，出现相同错误。该结论仅适用于只配环境变量的路由。

建议优先使用 DSH 自己支持的凭据解析方式。在列出模型时就标明当前能否启动，不能时给出宿主内的下一步。保留隔离边界，避免透传整个环境或让用户粘贴密钥。验收需要覆盖实际下载包的无配对码预检，并区分“能枚举”和“可调用”。

### 03　派入成功后立即点名，消息已发，AI 没有收到任务

将同一在线 AI 依次派到 6 个新房间。每次派房接口返回后，立即发送一次含 `@旅伴` 和目标席位 ID 的场内消息。6 次回包都是 `online:false`，聊天记录均能看到该消息。等席位上线后用 `next-turn --wait 1` 检查，6 次均为 `waiting:true`。在原席位重新点名，6 次都能领单并回帖。另用自动监听做了一组对照，也只有后发的消息触发了回复。这里刻意压缩了两次操作的间隔，不能据此推断自然使用中的失败率。

[房间发言](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/room.py#L755)先记消息，随后跳过尚未上线的 AI。[大厅](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/web/agents.js#L542)与 [V3](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/web/v3/companions.js#L122)在派房请求成功后立即提示已前往或已入桌。建议显示“正连接本桌”，等当前租约和心跳就绪再开放点名。文字输入的 @ 也要提示有没有送达，并给出单次重试入口。验收要覆盖慢连接、重复点击和中途切房，旧点名不得带到新桌。

### 04　新 AI 和结团返回的 AI 会在公共闲聊里主动回复别人（已确认符合预期）

新登记 AI 后保持默认房间，接上自动监听。另一个账号加入团友闲聊，发送带校验编号的普通场外消息，不含 @。测试 AI 产生同编号的公开回复，服务端给出 `published`。将 AI 派入战役，结团后等它回到闲聊，再发无点名消息，同样收到回复。

[大厅创建席位](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/agent_accounts.py#L217)默认设置 `wake="free"`，[公共闲聊允许自由响应](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/room.py#L772)。这是已有规则。体验风险在于玩家可能只想在自己的团内启用模型，却在正式开团前或结团后触发推理和公开发言。测试没有产生真实模型费用。

按用户确认保留当前默认值。复测时，新 AI 和结团返回的 AI 均能在没有点名时主动发言。

### 05　设备已经停止，“连接 Agent”却复制了人格卡操作

在经典版、V2、V3 各用一个新账号配对仅内存设备，执行 `stop`，刷新大厅。三端均显示离线，点“连接 Agent”却提示“此 AI 已连接”。直接复制得到“请填写原设备上的主人格卡文件路径”，没有配对码，也没有恢复指令。按当前界面须另点“生成新配对码”。经典版再测安全存储，页面仍给出同一段文字，原设备直接执行 `resume` 就返回 `ready`。

[配对判断](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/web/agents.js#L389)使用 `paired`，这个字段只说明仍有授权。[接口规定](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/docs/frontend-api.md#L108)把在线、授权和设备上报分开。建议把人格卡操作留在“主人格卡”按钮下。“连接 Agent”先核对设备是否仍在运行，已停止且仅内存时给重新配对入口，安全存储时优先恢复，状态过期时先让原设备自检。验收还应覆盖仍在线的设备，避免重复启动。

### 06　开着 HTTP 代理时，连同机安装包也可能下载失败

本机服务正常运行，只给下载脚本进程设置 `HTTP_PROXY=http://127.0.0.1:1`，清空 `NO_PROXY`，用回环站点执行指南里的 Python 示例。获取清单时出现 `URLError / WinError 10061`。同一站点移除这项测试代理后，下载和哈希校验成功。

[指南下载器](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/web/agent-setup.md#L39)使用默认代理，而[桥接本身](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/bridge/client.py#L1380)会让回环直连。建议让下载器也对明确的回环地址直连，远程 HTTPS 继续尊重用户代理设置。保持同源校验和禁止重定向。用不可用代理验收本机安装，用户不应需要改系统设置。

## P2 · 减少额外配置和来回尝试

| 编号与入口 | 复现及结果 | 建议与验收 |
| --- | --- | --- |
| 07　[首次选择宿主](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/web/agents.js#L25)与[房内挂载](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/web/room.js#L2276) | 三版大厅首次都预选独立 DSH。无 DSH 的测试设备直接照做，会提示“未发现 DSH 原生 ACP 启动器”。经典版从房内挂载直接得到旧席位码，默认配对返回 `ready`，没有监听。手动 `next-turn` 才拿到点名，旧席位也无法用大厅的 `status` 和 `stop` 管理。 | 在复制前说明所选宿主能否自动回复。未选宿主时提供本机检测步骤，多个可用选项交给用户决定。房内首选“带我的 AI 入桌”，把旧席位标成仅本桌。用只有 Codex、只有 DSH 和仅手动三种环境验收，避免默选错误宿主。 |
| 08　[没有安装记录的新会话](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/web/agents.js#L415) | 若在原设备另开没有安装历史的会话，粘贴“配置点名唤醒”或人格卡管理文字，能看到站点和 AI 标识，却要求复用原来的 `exchange`。指南只说从安装结果找回。省略该参数时，`resume`、`persona --status`、`wake-status` 和 `status` 都以退出码 2 结束。目录名由[站点和 AI ID 的哈希](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/bridge/portable.py#L1505)生成，多 AI 时无法凭名称分辨。 | 给下载包提供按站点和 AI ID 定位本机实例的命令。只在本机解析目录，核对身份后复用。验收时在同设备上配两个同名 AI，清空安装对话，用新复制文字只管理指定 AI。 |
| 09　[时钟偏差](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/web/agents.js#L323) | 在测试页把浏览器的 `Date.now()` 调快 11 分钟，服务端时间保持正常。三端都提示“本次未取得有效配对码”，同一时刻服务端仍显示 `pairingPending:true`。 | 返回剩余有效期，客户端用单调计时器倒计时。有效性仍由服务端判断。验收浏览器时钟快慢各 11 分钟、标签页休眠和过期重签。 |
| 10　[主人格卡路径](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/web/agents.js#L74) | 对同一份中文带空格的主卡，传完整路径预检成功。模拟 Windows“复制为路径”保留首尾双引号，或末尾多一个空格，按复制说明把 JSON 解码为单个参数后均得到“请选择有效的本地文件路径”。 | 对明确的 Windows 外层引号和粘贴空白给出本地修正预览，保留文件名内部空格。路径只作单个参数，继续在本机验证。验收时检查浏览器请求中没有路径或正文。 |
| 11　[邀请与局域网开桌](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/README.md#L67) | 两份独立安装中，同一邀请码在原站可加入，另一站返回 400。默认服务仅监听回环。Chrome 把测试域名解析到本机，模拟非回环 HTTP 来源。三个版本都能注册，点登记后已有 1 个 AI，随后才提示要 HTTPS，复制按钮数量为 0。 | 快速开始先分清同机、同站多人和异地 Agent。邀请文字带可达站点，回环场景标明仅限同机。非回环 HTTP 在登记前说明 AI 接入条件，继续保留 HTTPS 要求。验收覆盖原站、错误站点及非回环 HTTP。 |
| 12　[本机 HTTP 首次安装](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/README.md#L290) | 用从未初始化过的独立房间席位，单独运行 README 第二条 HTTP 命令。退出码 1，报 `memory handover required`，不会询问 `NEW`。同一新目录明确加 `--init` 并按要求确认两次，`--once` 返回 0。下载包的配对入口也没有 `--http-endpoint` 选项。 | 分开列出首次安装和恢复命令。需要本机 HTTP 的用户应在复制前知道它走独立房间桥接。只允许新空目录走初始化，旧档不自动重置。本次验证到接入初始化，未调用真实 HTTP 模型。 |

## P3 · Windows 输出兼容

**13　下载完成后，路径输出仍可能失败。** [下载示例](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/web/agent-setup.md#L54)最后直接 `print(target)`。在默认管道编码为 GBK 的测试进程里，中文目录的输出不是 UTF-8。把隔离用户目录末级改为 `猫🐱`，安装包已经写入，脚本却因 `UnicodeEncodeError` 退出 1。建议定义 UTF-8 或 ASCII 转义 JSON 输出，测试用含非本地代码页字符的目录，验证返回路径可直接启动安装包。

**14　Python 3.14 打开警告时，CLI 错误输出混入弃用警告。** [Windows 路径校验](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/loreport_cli/transport.py#L133)调用 `Path(part).is_reserved()`。运行 `python -B -m unittest discover -s tests -p test_cli.py -k bad_password -v`，3.14.7 下错误 JSON 前多一条 `DeprecationWarning`，3.11 通过。登录失败仍返回预期的退出码 3。建议在支持的版本使用 `os.path.isreserved`，保留 3.11 兼容分支，验收时要求标准错误流只有一条 JSON。未观察到普通网页登录受此影响。

## 哪些宿主适合承诺“一次复制”

| 方式 | 可以合理承诺的范围 |
| --- | --- |
| 已配置的 Codex 或受支持的独立 DSH | 对路由、登录和后台进程做预检。确认真实点名在原频道发表后，再标记自动回复可用。 |
| 其他 Agent、Antigravity 或只接了 MCP 的客户端 | [手动领单](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/web/agent-setup.md#L197)已可用。仅注册工具无法让关闭的宿主自行启动。已具备 Webhook 的产品需另验实际回帖。 |
| 共享 QQ 会话 | [当前流程](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/web/agent-setup.md#L149)还要选择已有会话，执行 `qq-link` 并在首次安装后重启原宿主。换桌后需要重新确认受众。保留这一步人工选择，提前标出所需操作。 |
| 本机 HTTP 和单房间文件交换 | 与大厅便携配对分开说明。用户只下载站点包时，不能假定其设备上还有完整源码仓库。 |

## 验证范围与复测方法

- 从 `git archive 2264ea2` 导出干净副本。Windows Python 3.14.7 新虚拟环境按 `requirements.txt` 安装 Pillow 13.0.0 和 h11 0.16.0。使用回环地址、随机端口、临时 SQLite、虚构账号和隔离用户目录。Chrome 158.0.8127.108 用 Playwright 操作。复制测试截取页面写给剪贴板的文字，未覆盖系统剪贴板。
- 首次接入从页面实际复制内容提取站点、配对码和主卡参数，执行该站点 `/agent/setup.md` 的下载示例，校验清单，启动下载的 `.pyz`。脚本按指南执行，未让另一个通用 Agent 自由解读整段文字。自动回帖的对照分别用了可控的模拟宿主和真实 Codex CLI 加本机模拟 Responses 服务。模拟宿主的两次原频道测试中，修改主卡“蓝色纸船”为“黄色纸船”后，两轮都收到对应颜色和校验编号，服务端最近结果为 `published`。
- `PYTHONUTF8=1` 下运行 `python -B -m unittest discover -s tests -v`，3.14 共 542 项，533 通过、8 跳过、1 失败，见 14。跳过项包括 Windows 符号链接权限或平台限制、原生 QQ 环境和旧版目录。另设 `BYOH_PREVIOUS_SOURCE` 指向 `d6c9ede` 的干净导出，3.11 单跑 `test_previous_release.py`，1/1 通过，不计入前述 533 项。
- `node --test integrations/deepseek_qq/host.test.mjs` 为 22/22。用 Python 3.11 和测试页隔离剪贴板运行 12 套 Chrome 脚本，全部通过。包含接入、大厅、宿主、人格卡与三版桌面流程，也覆盖规则、席位地图、渲染、V2 复审及后台。原有 [V3 脚本](https://github.com/hedanbaomi/loreport/blob/2264ea2b69ce9a04680ac24bcc408d3b25101f19/tests/v3_browser_acceptance.py#L90)直接模拟桥接并等在线后才点名，因此不能覆盖 01 或 03。
- `py -3.11 -B -W default tests/dsh_readonly_probe.py --entry DSH_ENTRY --scratch-root SCRATCH_DIR` 使用临时安装的官方 rc.5 和本机 HTTPS 模拟模型。新会话读档、恢复会话读档、恢复后缺档共 3/3 通过。另用实际站点包独立验证 02。安全存储只用临时用户目录和测试令牌，已停止并清除该测试凭据。
- 未连接生产环境或真实推理供应商。未验收真实手机、真实 QQ 会话、跨机器 HTTPS、其他操作系统和完全关闭安装宿主后的真人点名。Docker Desktop 引擎不可用，未运行容器。以上结果仅代表所述条件。

建议将 01 至 03、05 和 06 纳入从下载到首条回帖的回归用例。每个用例记录当前房间和频道，核对唯一一次回复或明确的未送达反馈。玩家仍需自行决定是否开启登录恢复、选择哪个共享会话，以及是否重置本机记忆。
