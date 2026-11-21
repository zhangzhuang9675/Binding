# 维护与多会话协作指南

这份指南面向首次拉取 Binding 的开发者，以及接手维护的 Codex 会话。命令均从仓库根目录执行，除非步骤明确要求进入 `web/`。项目可以放在任意目录，不依赖原作者的磁盘、用户名或本地虚拟环境。

本指南描述维护流程与约束，不代表所有功能已在每个分支实现；具体能力、页面和接口以当前检出版本的 README、代码及验证结果为准。

## 1. 获取代码与阅读入口

```powershell
git clone https://github.com/zhangzhuang9675/Binding.git
cd Binding
git status --short
git branch --show-current
git log -5 --oneline
```

默认克隆的是远端默认分支。如果接手的是尚未合并的功能，由交接人明确提供分支名或提交号，再基于该版本继续；不要假定某个历史功能分支永远是主分支。更新前检查未提交改动，工作目录干净且已确认更新目标时使用 `git pull --ff-only`。

优先阅读：

- [README](../README.md)：部署方式、功能现状与尚未接通的能力。
- [AGENTS.md](../AGENTS.md)：整个仓库的维护规则，代码助手开始工作前也应阅读。
- [小红书发送接入与交接](xiaohongshu-sending.md)：已验证的专用浏览器登录、队列发送、校准方式与尚未接入的能力；维护小红书前先读。
- [整体设计](design.md) 与 [网盘仓库设计](remote-library-design.md)：了解系统与仓库关联的背景。所在分支如包含 `docs/superpowers/`，还应阅读本次任务对应的设计和计划。
- 对应模块的代码与测试：历史设计用于理解背景，不能代替当前实现的验证。

目标设备部署后的真实验收事项集中记录在 [VALIDATION.md 的“待目标设备验证”](../VALIDATION.md#待目标设备验证交给部署设备上的-ai-继续)；当前会话不应把这些未连接真实账号和桌面的项目标成已完成。目标设备上的 AI 应按清单逐项执行，遇到失败先保留脱敏证据，再判断是环境问题、第三方来源问题还是代码问题。

主要目录：

| 路径 | 用途 |
| --- | --- |
| `film_share/` | Python 后端、任务协调、更新通知和执行端逻辑 |
| `web/src/` | React 管理页面源码 |
| `film_share/static/` | Vite 生成的网页资源，供 Python 服务直接使用 |
| `tests/` | 单元、HTTP、模拟服务与容器验证 |
| `vendor/cloud-auto-save/` | 内置固定版本引擎源码，修改时保留来源和许可证 |
| `integrations/` | 引擎兼容与适配入口 |
| `scripts/` | Windows 执行端启动及自启动脚本 |
| `data/` | 部署设备的私有业务数据，不随 Git 分发 |

## 2. 准备开发环境

Windows 本地开发需要 Python 3.12 或更新版本；前端建议使用与 Docker 和 CI 一致的 Node.js 24。创建自己的虚拟环境，不引用其他维护者电脑上的解释器位置：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-engine.txt
Push-Location web
npm ci
npm run build
Pop-Location
```

如果 PowerShell 不允许激活脚本，可以直接用 `.\.venv\Scripts\python.exe` 代替后续命令中的 `python`，无需修改系统执行策略。其他系统使用对应虚拟环境的 Python。Windows 桌面执行端另需 `requirements-sender.txt` 中的依赖，安装及登录步骤见 README 的“Windows 桌面执行端”。仅维护网页或后端时不必安装发送依赖。

内置引擎固定监听 `127.0.0.1:18780`，因此同一宿主机只能运行一套本地一体化服务。修改网页端口和数据目录不会改变这个内部端口。先确认同机没有其他本地一体化实例在运行，再用独立开发数据目录启动：

```powershell
python -m film_share start --host 127.0.0.1 --port 18680 --data-dir ./data/dev
```

打开 `http://localhost:18680`。这里使用独立网页端口和空数据目录，便于识别开发环境，不能据此认为它可以与同机的本地一体化部署并存。如果生产实例必须持续运行，应使用独立主机，或具有独立容器网络、宿主机端口与数据挂载的开发容器。无论采用哪种方式，不要让两个实例打开同一份真实数据或同时调度同一账号的任务。

修改 React 后可重新执行 `npm run build`。需要热更新时，在 `web/` 运行 `npm run dev`；`web/vite.config.js` 中 `/api` 代理的 `target` 和 `headers.Origin` 默认均为 `http://127.0.0.1:18679`。只有该后端确实是隔离开发实例时才直接使用。开发后端使用其他端口时，同时修改这两个值以保持同源校验一致；只改 `target` 会导致写请求被拒绝。提交前检查不要把个人环境配置带入仓库。

`python -m film_share` 不带子命令时默认进入 `start`；`start` / `bundle` 会启动内置转存引擎。Windows 部署优先使用仓库根目录的 `Start-Binding.cmd` 或 `scripts/Start-Binding.ps1`，启动器从自身位置解析项目根目录和 `data`，避免从其他工作目录误读空配置。`serve` 仅用于外部兼容模式，必须显式写成 `serve --external-cas`；它不能验证完整的一体化启动，也不会提供内置网盘账号页面。端口 18679 和内置引擎专用端口 18780 会在创建凭据或子进程前预检，发现占用时直接退出并提示先处理已有实例。

一体化入口在网页服务就绪后，会自动启动 `data/sender/sender.json` 对应的发送执行端监督进程；如果执行端配置包含 `xiaohongshu`，还会启动独立资料目录 `data/sender/xhs-profile` 的本机 CDP 浏览器。重复运行入口会复用已在线的网页、执行端和浏览器。缺少配对配置时只启动网页并提示补齐一次性配对，不能由启动器生成令牌或替用户登录。可用 `-SkipSender` 和 `-SkipXiaohongshuBrowser` 临时关闭对应子进程。

网页和内置引擎由 `film_share.binding_supervisor` 监督。它会采纳已经健康的本地服务，网页或引擎退出后按 3–60 秒退避重启，并在 `data/binding-supervisor-status.json` 与 `data/binding-supervisor.log` 保存进程状态和退出信息。发送执行端使用独立的监督锁和状态文件。两个监督器都只管理自己创建的子进程，不根据端口强制终止其他 Python 服务。

## 3. 让其他 Codex 会话接手

在 Codex 中把克隆后的 **Binding 仓库根目录** 添加为本地项目；不要选一个不在 Git 仓库内的上级目录。新会话选择该项目，并先阅读根目录 `AGENTS.md` 和本指南。

接力维护时，一个会话结束修改并留下提交或明确的交接记录后，另一个会话可以在同一 Local 目录继续。不要让多个会话同时修改该目录或同时执行切分支、提交、合并等操作。

可直接发送下面的交接提示，将最后一行换成本次需求：

```text
请维护当前 Binding 仓库。
先阅读 AGENTS.md、README.md 和 docs/MAINTAINING.md，
再查看 git status、当前分支、最近提交和相关设计文档。
保留其他人的已有改动及无关未跟踪文件。
优先复用现有作品、目录、任务和分享关系，不重复要求用户填写已有数据。
验证使用临时数据，不操作真实网盘和真实群聊。
完成后说明修改范围、验证结果、提交号以及部署是否还需重启。
本次需求：……
```

新会话应以文件、Git 状态和交接说明建立上下文，不应假定已知其他会话的所有讨论。交接至少写清：修改目标、起始版本、已完成部分、未完成部分、测试结果，以及是否有未提交改动。

## 4. 多会话同时开发

并行开发使用独立 Git worktree。Codex 新会话中选择 Worktree，并选定共同起点；若需要提交并长期维护，再为该工作创建独立分支。操作说明见 [Codex Worktrees 官方文档](https://learn.chatgpt.com/docs/environments/git-worktrees)。

建议按任务分配会话，例如前端体验、转存关联、群通知、只读审查。各会话遵守以下约定：

1. 开始前确定共同基线与负责范围，并指定一个会话负责最终集成。
2. 每个会话在自己的工作树修改和验证，使用独立分支；共享文件有交叉改动时提前协调。
3. 工作树只携带代码所需内容。`data/`、`.env`、虚拟环境、浏览器登录和本地数据库通常不随 Git 复制，需要独立准备；不要把真实运行数据复制到测试工作树。
4. 提交后提供分支名、提交号、验证结果和剩余问题，由集成会话审阅并合并或挑选提交。
5. 集成后重新运行受影响测试和构建，再更新实际部署目录。不要让每个开发会话分别重启线上服务。

同一 Git 分支不能同时在两个工作树中检出。遇到此限制时应使用新的功能分支或由 Codex 执行 Handoff，不要手动删除 Git 锁或强行改写分支。工作树中的代码提交不会自动更新另一个目录中的运行服务。

## 5. 验证与提交

### 5.1 跨库操作的补偿核对

作品转存会先写入内置引擎的核心数据库，再把任务关联和追更信息投影到 Binding 网页库。维护这条流程时，必须把两步看成一次可恢复操作：网页进程可能在两次写入之间退出，不能据此再次调用引擎的 `add_task` 或 `run_tasks`。

`integration_repairs` 是网页库中的本地补偿队列。服务重新连接时，修复逻辑只读取已有的核心转存记录和当前任务快照，幂等补齐 `transfer_task_links` 与追更登记；`pending_core`、`pending_links` 和 `needs_review` 都会在作品详情中显示。核心记录缺失、任务状态为 `reserved`/`unknown`/`failed`、或任务无法唯一对应时，应保留待核对状态并说明原因，不能把不确定结果当成普通失败重试。补偿队列的 `payload` 只保留执行方式和预期网盘等最小信息，不向接口返回，也不得写入 Cookie、令牌或完整引擎任务配置。

涉及这条流程的修改至少覆盖：正常提交、网页关联中断后的只读修复、核心记录尚未出现，以及修复过程中没有再次写入引擎。真实网盘和真实任务仍按本指南的隔离测试要求验收。

网页库的 `schema_migrations` 账本当前由 `WebStore` 维护。现有 `groups.subchannel`、`transfer_task_links.account_fingerprint` 和 `integration_repairs` 结构完成后会记录到当前网页库版本；旧库升级和重复打开必须保持幂等。若账本中出现高于当前程序支持范围的版本，程序应拒绝继续打开，避免用旧代码改写新数据库。其他组件的历史兼容检查仍需保留，新增迁移时先写隔离测试，再决定是否纳入网页库账本或对应独立数据库的版本机制。

### 可靠性记录与恢复边界

近期可靠性字段集中在网页库的迁移版本中：`transfer_runs` / `transfer_run_events` 保存每次转存的幂等键、租约、阶段和脱敏事件；`source_link_health` / `source_repair_attempts` 保存来源失效证据和候选换源过程；`destination_snapshots` / `destination_snapshot_entries` 保存目标目录的完整性、内容摘要和可识别集数；远程账号和扫描队列保存限速、退避、认证失败及下次重试时间。新增字段必须通过幂等迁移写入 `schema_migrations`，不得把 Cookie、令牌、完整任务配置或账号指纹放进公开接口。

维护这些流程时遵守以下恢复规则：

1. `running` 运行记录超过租约后只能标记为 `aborted` 并保留事件，不能据此再次写入引擎；结果不明进入人工核对流程。
2. 来源失效时先记录健康状态和证据，再执行候选搜索；旧来源保留，候选没有唯一匹配不得自动替换。
3. 目标目录扫描不完整时只能保存不完整快照，不能推进基线或创建更新通知；完整快照按账号身份和目录身份隔离。
4. 远程认证错误暂停自动重试，普通网络错误使用持久化退避；服务重启后从 `next_retry_at` 继续，不要用手动刷新绕过账号冷却。

作品详情页是这些记录的人工入口：默认显示双盘进度、分享、追更、通知和当前问题，来源、转存任务与历史折叠显示；来源需要核对、账号需要重新登录、快照不完整和发送结果待核对都应能从详情页定位到对应模块。页面模型只接受脱敏摘要，前端测试不得写入真实账号数据。

资源发现来源使用 `resource_sources` 设置中的六类适配器。`resource_discovery.py` 处理 `html` / `rss` 公开 HTTPS 页面；`telegram_discovery.py` 处理 `https://t.me/s/频道` 的公开 DOM、同频道消息详情和 `before` 游标；`service_discovery.py` 处理可选的 `cloudsaver` / `pansou` / `net`。后者允许明确配置的本机/LAN HTTP(S) 服务，禁用环境代理与 `.netrc`，拒绝重定向并限制 JSON 响应；目前仅首批结果，不能把 CloudSaver 每频道游标或 net 的查询深度伪装成统一页码。Telegram 代理只接受显式、无凭据的 HTTP CONNECT，目标 DNS 固定为已验证的公开 IP，TLS 保留 `t.me` 主机验证。来源输出统一候选字段，新增类型必须用虚构响应验证解析、分页、认证失败、重复结果和地址边界。检查接口只读，不得创建转存、生成分享或触发消息。

`discovery_sources.py` 是来源配置的唯一验证入口。公开字段保存在 `resource_sources`，秘密独立存入 `resource_source_secrets`，浏览器只接收 `password_configured` / `api_token_configured`。保留空值仅适用于同类型、地址和用户名；显式清除、删除来源或身份变化须丢弃旧秘密。凭据变化生成不透明 revision，使搜索缓存和健康指纹失效，不将凭据本身写入指纹输出。检查未保存草稿只在内存合并秘密，不改变已保存配置。不要将私有运行时字段写入候选或引擎配置。

`discovery_hub.py` 负责候选持久化、最多 20 来源/4 并发的搜索、120 秒缓存和来源健康。`resource_candidates` 与来源证据表属于候选库，不等于 `discovered_resources` 中的正式登记；状态关联必须基于与已有登记精确对应的网盘分享身份，来源页面相同或片名相近都不能自动创建业务关系。来源预检严格只接受验证后的来源配置字段；配置指纹变化后不能沿用旧健康结果。分页与状态筛选不得重新访问站点。多来源失败必须逐源保留，不能把失败显示为空结果。

追更来源失效时，`Followups` 先读取同一 `work_key` 的正式登记候选，再通过 WebApp 注入的只读搜索适配器调用当前启用来源。适配器必须按当前来源 evidence 回填链接，不能直接使用候选表的历史聚合链接；补源核验要求网盘、片名/年份/季数、版本质量、当前来源完整读取和缺集模式全部通过。0 个候选保留 `waiting_source`，1 个候选才接续原保存目录，多个候选标记 `needs_review`。搜索失败、候选身份不符、分享失效和进度不明确都写入脱敏的 `source_repair_attempts` 摘要；同一失效任务 5 分钟内不重复访问搜索服务。`needs_review` 不由后台重复搜索，网页追更卡片的“重新搜索补源”会显式绕过该状态和退避窗口。补源不调用 `resources.save`，不新建转存任务，也不发送消息；完结且目标目录确认齐全的任务仍优先移除并归档。

外部服务的候选通过受登录与 CSRF 保护的 `POST /api/resources/candidates/prefill` 按本地 ID 回填，不访问服务或分享页、不自动登记。回填核对启用来源及 evidence 中的服务身份，并仅使用该条来源证据的链接，不能把候选汇总的旧服务链接带入新草稿。相同身份的简略搜索结果不得清空已读详情说明。Telegram 游标最多缓存 300 秒；游标丢失时提示重新搜索，不能重复第一页冒充后续页。服务接口与公开频道 DOM 的上游参考版本及许可见 [第三方说明](../THIRD_PARTY_NOTICES.md)。

`operations.py` 提供脱敏运行诊断，内置引擎通过管理桥读取调度器实际 jobs 与下一次时间，不能从 Cron 推算在线。后台核对器的心跳、阶段、完成时间和固定错误代码由 `worker_health.py` 记录。`health.py` 的就绪检查只读本地数据库与前端入口，不访问网盘；Docker HEALTHCHECK 只请求本机 `/api/health/ready`。诊断、健康检查和前端测试都不得领取转存/发送任务或修复未知结果。

一体化网页手动运行还会在 `engine_runs` 保存脱敏的最近 100 KB 输出尾部、任务数量、阶段和结束状态。网页启动时会把超过 120 秒仍为 `running` 的记录标为 `unknown/recovered`，不得据此自动重跑转存；管理员需要查看运行编号、内置引擎输出和自有网盘实际目录后再决定是否重试。发送队列使用服务端分页和状态/平台/关键词筛选，旧任务不能因为分页而从状态统计中消失；未校准的小红书目标可以保留在等待队列，但执行端不会领取它们。

在安装好引擎依赖的虚拟环境内运行后端测试：

```powershell
python -m unittest discover -s tests -v
python -m compileall -q film_share tests
```

开发时先运行对应测试模块，例如：

```powershell
python -m unittest tests.test_resources tests.test_web_services -v
```

修改前端后构建并检查页面：

```powershell
Push-Location web
npm ci
npm run build
Pop-Location
git diff --check
git diff --stat
git status --short
```

构建会重建 `film_share/static/`。本地 Python 部署使用这些文件，因此前端源码和对应构建结果要一同提交；Docker 构建则会在镜像中重新生成它们。不要直接手改生成资源。

纯文档变更只需核对相对链接、命令、内容一致性和敏感信息，并运行 `git diff --check`；无需为文档修改执行真实业务或整套测试。代码变更需要按影响范围验证，不能用旧测试结果替代本次验证。

只暂存和提交本次任务文件，不盲目 `git add .`。提交前用 `Start-Binding.ps1 -Check` 验证依赖、网页端口和固定的内置引擎端口；检查模式不会创建数据目录或启动服务。提交后推送本次功能分支，交接分支名和提交号，按仓库约定合并到目标分支。不要强制推送、清理无关未跟踪文件或回退别人的提交。

模拟测试通过，只证明已覆盖的代码路径。QQ 群文本发送、真实网盘转存与分享等仍需在获授权的测试账号和指定目标中单独验收。执行端离线、桌面锁屏、分享创建结果不明等情况必须如实报告，不用“服务已启动”代替端到端成功。

## 6. 更新部署与重启

合并代码不代表运行进程已加载新版本。先确认部署使用的分支和数据目录，备份后再更新；不要直接在有未提交工作或正在变基的目录中执行更新。

Docker 部署从仓库根目录执行：

```powershell
git pull --ff-only
docker compose up -d --build web
docker compose ps
docker compose logs --tail=100 web
```

Compose 绑定本机 `127.0.0.1:18679`，挂载 `./data`，镜像更新保留这个目录中的数据。不要删除数据目录来解决升级问题，也不要同时启动一套使用相同账号和任务的旧转存服务。

本地 Python 部署先安装本次需要的依赖，并在前端变更后构建，再正常停止原来的 Binding 进程，在已激活的虚拟环境中重新启动：

```powershell
python -m film_share start --host 127.0.0.1 --port 18679 --data-dir ./data
# Windows 也可以：
.\Start-Binding.cmd
```

使用自定义端口或数据目录的部署沿用原配置；Windows 启动器对应参数为 `.\scripts\Start-Binding.ps1 -Port 18680 -DataDir .\data\dev`。停止前核对进程命令和端口归属，不误停其他 Python 程序。后台运行和自启动方式由部署者选择，不依赖某个维护者的终端。

重启后可做基础检查：

```powershell
Invoke-WebRequest -Uri http://127.0.0.1:18679/ -UseBasicParsing
Invoke-RestMethod -Uri http://127.0.0.1:18679/api/session
```

首页和会话接口正常说明网页入口可用；`authenticated: false` 表示当前请求未登录，不代表故障。随后登录检查受影响页面和对应业务状态。未登录访问受保护接口返回 `401` 是预期行为，不能为了检查状态移除认证。

## 7. 保护配置与业务数据

Git 仓库分发代码，不分发部署设备的私有数据：

- `data/web.sqlite3`：网页配置、登记记录、关系及通知等。
- `data/state.sqlite3`：作品索引及相关状态。
- `data/engine/`：内置引擎配置、数据库、内部凭据、日志和同步数据。
- `.env`、浏览器资料、Cookie、执行端令牌等：按部署方式本地保存。

完整迁移或恢复需要保护整份数据目录；升级前先备份，并在停止相关写入后复制，或使用相应数据库的一致性备份方案。新机器仅克隆仓库不会继承账号、任务、分享缓存、历史记录和桌面登录。数据备份及私有日志不上传 GitHub，不在 Issue、截图或聊天中公开凭据。

一体化引擎存在 `data/engine/config/sync_records.db` 时，该数据库是账号和转存任务的唯一权威来源。旁边的 `quark_config.json` 只作为旧版导出或空数据库回退文件保留，不能直接编辑它来修改正在运行的任务。Binding 的配置接口会返回脱敏的权威来源提示，维护时应通过同步账号和转存任务页面保存修改。

从独立 cloud-auto-save 迁移时，优先在旧服务停止后使用本地命令行向导：

```powershell
python -m film_share migrate-legacy --legacy-root "D:\old-cloud-auto-save" --data-dir .\data
python -m film_share migrate-legacy --legacy-root "D:\old-cloud-auto-save" --data-dir .\data --apply
```

第一条只读检查旧 `config`、SQLite 完整性、账号/任务数量和 `datafiles`；第二条必须明确加 `--apply` 才复制。向导拒绝覆盖已有目标数据、拒绝复制旧 `credentials.json`，并保存不含敏感值的迁移清单。Binding 的作品登记、正式片名、追更、更新通知、发送队列、QQ 配对和浏览器登录状态仍需在迁移后重新关联或登录。

启动 Binding 后，使用“运行记录 → 迁移核对”逐项处理旧任务。这个页面只读当前任务和已登记作品，唯一候选只显示为建议，多候选或保存目录/账号不一致会要求人工选择；确认时会再次校验任务索引和 `task_key`。页面确认只写入 Binding 的 `transfer_task_links`，不修改引擎任务、不执行转存、不创建分享，也不发送群消息。迁移核对完成后，仍需按 [VALIDATION.md](../VALIDATION.md) 的目标设备清单验收真实网盘和执行端。

更新功能时同步维护 README 和相关设计说明，交接清楚“代码已实现”“模拟验证通过”“真实环境验收”各自的范围，帮助后续维护者判断下一步。


## 自动选片维护

`hot_titles.py` 只读取固定域名的公开豆瓣近期电影/剧集元数据及兼容热门榜，不携带 Cookie/token、不返回模拟影片；适配器保留稳定 provider ID、原榜排名和提供方错误。公开上游参考及许可见第三方说明。

`auto_selection.py` 管理网页库中的计划、运行租约和选片记录。后台和立即运行共用决策，SQLite 原子认领避免重复运行；配置变更、停机或仓库 revision 变化后旧运行不能继续提交结果。每日额度按首次入选记录累计，忽略不会释放额度。过期运行记录中断，不能在重启时伪造成功或立即重放所有旧操作。

`selection_integration.py` 是只读业务桥接：读取当前服务的全部已关联账号完整性、当前账号指纹对应的整个目录索引、原名称及正式片名、已有登记和已启用来源。历史手工导入目录不能证明当前网盘仍有该作品。不得调用会 upsert 作品的 `WebApp.match()` 作为查重。相近名称只标待核对；未完成扫描不能证明缺片。revision 包含仓库、登记及来源版本，公开状态不包含账号凭据。

选片的 candidate IDs 与固定 source_id/source_url 证据一起保存；双盘判断不得使用跨来源汇总的 cloud_links；同一来源 URL 改成另一部作品时，不继承旧片的链接、说明或海报。受登录/CSRF保护的自动选片回填接口只接受当前条目绑定的候选，并固定对应来源证据调用 `DiscoveryHub.prefill`，不能悄悄改用最新的另一条来源。只回填草稿，不调用资源登记、转存、分享或发送入口。改正式片名、删除登记等现有规则继续生效。

自动选片的配置、状态、运行和忽略/恢复 API 位于 `/api/auto-selection`；worker 与网页服务一起 start/stop。维护时使用虚构榜单、来源证据和临时仓库检查每日额度、双击/租约恢复、全库查重、配置/来源版本变化、双盘/单盘及无副作用。真实部署的定时触发与来源可达性需另行联测。
