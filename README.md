# Binding：影视分享助手

Binding 已内置 cloud-auto-save v0.8.18：一个 Docker 项目、一个容器、一个 18679 网页入口，即可管理网盘账号、转存与定时追更、作品仓库和群聊配置。无需另外部署转存服务，也无需填写内部服务地址或 API 令牌。Windows 宿主机执行端已接入 QQ NT 群聊文本发送，使用系统 OCR 定位并核对当前窗口；自动选片、QQ 频道和小红书群发送仍待接入验收。

项目仓库：[zhangzhuang9675/Binding](https://github.com/zhangzhuang9675/Binding)。

自动选片暂时暂停，当前流程为：用户登记作品与转存来源链接 → 双盘查重与持续转存 → 确认自己的目录实际新增正片 → 创建或验证自己的分享链接 → 自动通知预设 QQ 群。小红书群、QQ 频道及图片发送仍待接入验收，暂不生成或发布小红书笔记。

## 自己网盘更新后自动通知

1. 在“网盘账号”配置百度或夸克账号，并完成仓库同步。
2. 在“作品与链接”填写正式片名、年份、季数、来源链接、来源原文件夹名和更新说明，准备并提交持续转存。已有部分内容时，沿用唯一已确认的原目录继续追更；单次已完结作品仍跳过已确认内容。
3. 在“更新通知”选择已登记追更的作品，勾选预设 QQ 群并开启通知。自有分享地址可留空，由内置引擎为精确目标目录创建并持久复用；也可填写已有自有分享，程序仍须验证所属账号和目录。转存来源地址不会作为消息链接发送。
4. 首次完整扫描建立基线，不发历史内容。以后识别到新增正片集数，重新完整读取自己的目录，验证自有分享所属和新增文件的相对路径、大小，并再次核对目标文件未变化后，才生成通知。
5. 通知进入持久发送队列，由已配对的 Windows QQ 执行端逐群发送。同一作品同集在两盘先后到达时不重复通知；只有已核实的盘会出现在正文里，不把夸克进度当成百度进度。
6. “更新通知”保留每批新增集数、消息和各群回报。暂停会取消尚未领取的通知；已经发送中或结果不明的记录保留核对。删群、禁用群或修改目标后，旧待发任务在领取时会取消。

通知后台约每 60 秒检查已启用作品；转存实际频率仍由内置引擎定时规则决定。字幕、海报、花絮、预告、无法识别的集数和不完整目录不触发更新消息。界面已保存或引擎已接收请求，都不代表自己的网盘已更新。

自动分享使用当前版本百度/夸克客户端的网页协议。分享创建写入结果不明时保留本地预留，不盲目重建；可登记已有自有链接核对。此功能的模拟适配器测试不能代替真实账号验收。Docker 负责网页和转存；QQ 仍需要 Windows 执行端、QQ 登录和可操作的交互桌面。

## 网页管理后台

账号、转存任务和本地同步已经改为 Binding 原生 React 页面，与作品仓库、追更管理、更新通知、发送队列共用分组导航、管理密码、账号和任务配置。主界面不再嵌入原项目的管理网页，也不需要第二次登录。

网页采用分组侧栏和顶部子功能标签：左侧按“工作台、资源与转存、群聊与通知、系统管理”选择模块，模块内分别查看配置、列表与记录。基础配置分为“运行服务、仓库关联、保存目录、资源来源、定时规则、通知渠道、插件配置、匹配规则、搜索服务”；发送队列分为“任务队列、准备消息、执行端设置”。切换同一模块的标签会保留未提交内容，子页面可通过地址直接打开并支持浏览器前进、后退；刷新会重新读取已保存数据。保存目录中的“浏览目录”使用弹窗，确认回填后仍需保存配置。 保存成功、操作失败及复制等即时反馈统一使用右上角悬浮小弹窗，显示 5 秒后自动关闭，也可手动关闭；滚动页面或打开目录弹窗时仍可见。失败提示使用红色，相同提示合并并重新计时，表单错误详情继续保留在原位置。

Windows 直接运行一体化模式（Python 3.12+；首次使用先安装引擎依赖）：

```powershell
python -m pip install -r requirements-engine.txt
python -m film_share start
```

保持命令窗口运行，然后在部署电脑浏览器打开 **http://localhost:18679**。端口被占用时可执行 `python -m film_share start --port 18680`。后台默认只监听本机，当前不配置手机、局域网或公网访问。

`python -m film_share bundle` 与 `python -m film_share start` 等价。旧的 `python -m film_share serve` 仍保留为外部转存服务兼容模式；它不会启动内置 cloud-auto-save。

推荐：Docker Desktop 一体化部署（无须启动旧的转存容器）：

```powershell
docker compose up -d --build web
```

同样打开 **http://localhost:18679**。后续更新：先 `git pull --ff-only`，再执行上述 Compose 命令。停止网页服务使用 `docker compose stop web`。宿主机端口只绑定 `127.0.0.1`，容器数据挂载到项目 `data/`，更新镜像保留配置。

网页中可以实际使用：

- 在“网盘账号”原生管理夸克、115、百度、迅雷、阿里、UC、123 和天翼账号，支持默认/启停/改名、令牌刷新与更新、阿里扫码和天翼验证码登录；保存后自动发现百度/夸克账号并同步仓库。
- 在“转存任务”新增、编辑、复制、导入、筛选和运行任务，保留文件匹配/替换、起始文件、子目录追更、运行星期、截止日期、任务插件和本地同步关联；来源与目标目录采用弹窗，提供匹配与重命名预览。
- 在“基础配置”统一管理转存定时规则、运行通知、插件参数、规则宏和搜索服务；分区保存及配置版本校验避免覆盖后台更新，已保存敏感字段不回显。
- 在“本地同步”管理 datafiles 内目录同步、增量/覆盖、MD5/文件名匹配、文件类型过滤、计划与通知，查看执行输出、停止/回滚/释放锁，以及分页/目录树同步记录和记录清理。Docker 需挂载本地目录；记录清理保留文件，回滚会删除本次已同步的目标文件。
- 关联/解除网盘账号，查看同步进度、停止或重新扫描；浏览网盘并选择新增资源保存目录。账号 Cookie 由内置引擎管理。
- 添加、编辑、删除、启停 QQ 群和小红书群目标。
- 配置 QQ 频道及子频道，并将同一消息拆分到发送队列的各个目标任务。
- 发送队列持久保存等待、发送中、成功、失败和待核对状态；可生成仅显示一次的 Windows 执行端令牌并让本机执行端安全领取任务。
- 保存消息模板，使用 `{title}`、`{progress}`、`{baidu_url}`、`{quark_url}` 生成并复制文本预览。
- 作品仓库按百度/夸克网盘、账号区分，默认只展示一级目录，点击逐层展开；每个目录列表最多展示 10 行高度，更多内容通过滚动查看，搜索保留上层目录。可以核对片名对应，JSON 清单导入保留为辅助入口。
- 仓库目录右上角提供“刷新目录”，重新读取当前索引；需要重新扫描网盘时使用“同步账号”。每个已同步的真实目录提供“获取永久分享链接”和“获取并复制”：两者都会先核对并复用自己的已有永久分享，无可复用链接且分享历史核对完整时才创建。获取只展示链接，复制会重新核对所属账号、目录 ID 与永久有效期后复制包含提取码的自有链接。导入清单需先关联并同步真实账号；不会批量自动生成分享。现有分享历史最多检查 300 条，历史读取不完整、有效期无法确认或写入结果不明时停止并提示具体原因，保留未知结果供后续核对，不重复创建。
- 查看后台操作、本地转存记录和远程已有任务配置摘要；远程任务配置不代表已经执行成功。

配置存储在 `data/web.sqlite3`，作品索引在 `data/state.sqlite3`。令牌不会明文返回页面，密码以哈希保存；留空保存令牌会保留原值，清除需勾选独立选项。忘记管理密码时，在部署电脑交互终端运行 `python -m film_share.admin_recovery --data-dir data`（使用实际数据目录），按隐藏提示输入两次新密码。所有旧网页会话随即失效；网盘账号、任务与发送端配对保留。网页没有免登录重置接口。

群目标配置和消息预览不会触发群发送。消息入队后会等待 Windows 执行端领取；执行端在已登录的 QQ NT 窗口中核对预设群名称、粘贴文本、触发发送并核对回显。目前支持 QQ 群文本，QQ 频道、小红书群和图片发送尚未完成验收。“转存任务”使用内置网盘适配与调度能力，手动运行任务、保存追更计划等操作会执行真实转存；填写和启用任务前请核对账号、链接与保存目录。自动选片和小红书笔记发布已暂停；自有分享创建与验证由已启用的更新通知流程执行。

开发网页时进入 `web/` 执行 `npm ci`、`npm run build`，随后刷新 Python 服务提供的页面。前端采用 React + Vite，构建结果在 `film_share/static/`；Docker 使用 Node 构建阶段，运行镜像只需 Python。

## 自动关联网盘与仓库

一体化模式：进入“网盘账号”添加并保存网盘账号即可；内部连接自动完成，账号和文件夹逐步出现在“基础配置”和“作品仓库”。首次发现的启用百度/夸克账号默认关联，后台扫描整个账号。只有需要连接另一台独立部署的旧转存服务时，才使用 `python -m film_share serve` 外部兼容模式。

原生账号或转存配置保存后会自动刷新发现，也可点击“更新账号与仓库”；外部连接模式点击“刷新已保存的连接”。原先主动解除关联的账号不会被强制重新关联。账号名称需要全局唯一，且不能叫 `auto`（原服务将其视为默认账号）。连接配置切换到其他地址或令牌后，远程索引和片名确认按连接隔离；手工导入的清单仍作为独立辅助清单保留。

“浏览目录”使用实际发现的关联账号，选择后点击“保存配置”。这个保存位置供后续新增资源流程使用，不会移动或修改现有网盘内容。已有任务在“运行记录 → 远程任务配置”显示摘要，不创建、重跑或替换任务。

扫描队列保存在 `data/web.sqlite3`，重启后继续未完成的目录。停止、异常或不完整扫描保留之前索引；只有某个账号完整扫描成功后，才删除该账号本地缓存中已经不存在的旧条目，不会删除网盘文件。目录名称与层级保留原样；相近片名仍需确认。单账号扫描上限为 100000 个目录、128 层，达到上限明确标为不完整。扫描不完整时，未找到候选不能证明网盘中不存在该作品。

**分页完整性：** 一体化模式默认启用只读分页兼容入口，百度与夸克单目录最多读取 10000 项，超限或失败会明确显示不完整。外部 v0.8.18 百度原接口只取每目录前 200 项；仍可选装 [兼容入口](integrations/README.md)。

已在本机隔离环境启动真实 v0.8.18 空配置引擎，验证统一登录、受保护代理、原管理页面和配置保存。账号递归与双盘匹配继续使用虚构适配器/HTTP 服务验收；未访问用户真实网盘。Docker 完整启动和重启持久化需以对应提交的仓库 CI 结果为准。

内置引擎源码完整保留在 `vendor/cloud-auto-save/`，版本和归档校验见 [来源说明](vendor/README.md)，许可证见 [AGPL-3.0](vendor/cloud-auto-save/LICENSE)。Binding 的适配、监督进程和代理源码也在本仓库可查看。部署不需要下载另一个项目或手装兼容脚本。

## 找到资源时记录更新信息

“资源收集”保存资源发现时的正式片名、年份/季数、swangpan 来源页面、百度/夸克分享地址、原文件夹名称与更新说明。页面自动提取“更新至8集”“共24集”“24集全”“连载中/已完结”等信息，给出持续追更、单次转存或待核对建议。可以修正识别结果；原文与修正值分别保留。相同作品与分享链接重复收集时更新已有记录，所有记录保存到本地 `web.sqlite3`。

- 作品已完结，但资源只有部分集数，仍建议追更或寻找完整来源。
- 来源声明全集只代表页面声明，不代表自己的网盘已经齐全；不会据此自动停止已有任务。
- 状态或集数冲突、缺少依据时标为待核对，不猜测完结。
- 转存草稿使用基础配置中当前选择的已关联账号，以及来源原文件夹名称；启用子目录检查，不启用删除重存。不明确原文件夹或没有已关联账号时说明阻塞原因。
- 计划区区分 `scheduled`（持续追更）和 `run_once`（单次执行）。生成计划不写入引擎；点击“提交可用网盘的转存任务”才实际执行。连载登记定时任务并立即运行一次，单次资源只运行明确指定的任务，不写入长期调度。
- 每个网盘单独报告已提交、仓库已有、需要核对、失败和结果不明；有一个可用盘也能处理。仓库未完整同步时阻止提交，已完结作品的已有确认映射跳过；持续更新作品使用唯一已确认目录续更，相近名称或多个对应目录要求先核对。
- 提交记录按服务、作品、账号、网盘和保存位置持久化。重复点击不重复运行，修改来源或文件夹不能绕过结果不明的记录。完整引擎响应仍不代表网盘文件已保存成功，需到转存任务核实。
- 连载提交后会尝试登记追更管理；缺少年份/季数或服务能力不足时单独显示登记原因，保留已经创建的定时任务。

资源查找器可以通过以下同源、已登录且带 CSRF 的 API 自动写入发现结果，无须手动选择追更状态：

```text
POST /api/resources/analyze    {description, corrections?} → 提取更新信息
POST /api/resources            {title, year?, season?, description, source_page?, baidu_url?, quark_url?, baidu_folder?, quark_folder?, corrections?, id?} → 保存记录
GET  /api/resources?page=1&search=片名 → 分页查询
POST /api/resources/plan       {id} → 使用当前网盘配置生成草稿
POST /api/resources/submit     {id} → 逐盘实际提交并返回独立结果
POST /api/resources/search     {source_id, keyword} → 搜索普通网站页面
POST /api/resources/inspect    {source_id, url} → 读取具体资源页
POST /api/resources/parse      {source_id, url, content} → 解析粘贴正文/HTML
```

`corrections` 支持 `series_status`（`ongoing`/`completed`/`unknown`）、`latest_episode` 与 `total_episodes`；省略则按资源原文提取。至少提供一个有效分享地址。可选 `poster_url` 保存 HTTPS 海报地址，当前发送端仍只交付文字。

普通网页读取已接入：搜索、读取和粘贴解析可提取百度/夸克链接、首张海报地址和更新说明。读取不会自动保存或转存；正式片名、年份/季数和原文件夹名仍需核对。公网 DNS 地址经验证后固定到 TLS 连接，逐跳限制为同源 HTTPS；最多读取 2 MiB、三次重定向和两次网络尝试，不执行页面脚本。2026-11-08 实际请求 swangpan 仍返回“安全检查中...”页面，程序明确报告受阻，可粘贴已经打开的页面内容继续。当前不具备绕过站点验证和每日热门选片能力；日常入口以手工提供作品与链接为主。自己的分享创建、验证与按群自动通知见前文，真实账号和桌面仍需分别验收。

## 从原转存项目迁移

先保留旧项目和其数据备份。全新 Binding 安装不带演示账号或演示任务。

1. 在目标电脑停止新的 Binding：`docker compose stop web`。第一次启动前也可直接准备数据。
2. **推荐完整迁移：** 将旧 cloud-auto-save 的配置卷目录内容复制到 `Binding/data/engine/config/`，保留 `sync_records.db`、`quark_config.json` 等原文件；数据库应在旧容器停止后复制，或使用 SQLite 一致性备份。文件同步数据如需保留，复制到 `data/engine/datafiles/`。
3. **只有 JSON 导出时：** 在新的空 `data/engine/config/` 中放入原项目导出的 `quark_config.json`。如果 Binding 内置引擎已经初始化数据库，不能只覆盖 JSON 期待生效；应先备份，再使用一份新的空引擎配置目录进行导入。原数据库一旦存在会优先使用数据库。
4. 迁移时应在首次一体化启动前准备配置。内部凭据由 Binding 生成；已有数据库中的单一用户配置会保留用户名。存在多个用户配置时，启动会停止并提示检查私有日志，应先从原项目导出目标用户的 JSON，使用上述空目录导入方式。
5. 停用旧转存容器，再执行 `docker compose up -d --build web`。登录后核对账号、任务和追更时间。避免两个引擎同时调度同一批任务。

内置模式不开放原引擎的数据库控制台，账号和任务通过 Binding 的网盘账号与转存任务页面管理；内部认证由 Binding 维护，不在页面提供改密入口。固定版本引擎的更新随 Binding 升级，不单独进行上游版本提示。

内部引擎仅监听容器回环端口 18780，不映射到宿主机；外部唯一入口仍为 18679。内置凭据、配置数据库、日志和文件同步数据都位于 `data/engine/`，Binding 自身数据仍位于 `data/web.sqlite3` 和 `data/state.sqlite3`。请保留整个 data 目录；升级镜像不会清空它。


## 在其他 Windows 设备获取项目

安装 Git 后，在你准备存放项目的目录执行：

```powershell
git clone https://github.com/zhangzhuang9675/Binding.git
cd Binding
```

已有项目时，在 `Binding` 目录执行 `git pull --ff-only` 更新。实际仓库数据库与本地配置不随 Git 更新覆盖。

Docker 用户继续按下方“Docker 演练”操作；不使用 Docker 时，安装 Python 3.12 或更新版本后按“Windows 本地演练”操作。设计与首阶段计划位于 [docs/design.md](docs/design.md) 和 [docs/phase-one-plan.md](docs/phase-one-plan.md)。

## 已实现

- SQLite 保存作品、双盘账号引用、原文件夹名称与位置、已确认片名对应关系和转存提交状态。
- 忽略片名中的分隔符和已知提示语；保留数字、年份和季数。改写名或同名作品先列为待核实，不仅凭相似度认定作品身份。
- 已确认的片名对应关系可重复使用，不改变网盘原文件夹名称。
- cloud-auto-save v0.8.18 客户端：读取配置、读取目录、添加任务、触发指定任务运行。
- 按 v0.8.18 的 `success/data` 结构读取配置；生成任务时启用子目录匹配，并明确关闭删除重存模式，避免原文件夹内的目录被跳过。
- 转存协调：已确认文件夹和同一远程任务可复用；提交结果不明时停止重复写入。同一作品、网盘、账号、目标路径更换来源后仍受防重复约束。
- 双盘判断：至少一盘被验证为可用，即可满足后续群消息门槛；仅提交任务或仅转存完成不等于分享链接可用。
- 群消息结构：支持 QQ 群、小红书群目标，校验空目标和重复目标，组织标题、正文、分享链接和可选海报。QQ NT 执行端当前发送文本；海报、QQ 频道和小红书群仍待验收。
- 网页管理后台：本机登录、持久配置、群目标、模板预览、仓库导入及片名确认。
- 命令行的仓库和转存预览命令保持演练行为；单独运行 `sender-agent` 会领取发送队列并操作已登录的 Windows 客户端。

## 尚未接通

自动核实同音/替换字片名、通过 swangpan 当前安全检查、热门作品选择、海报文案、QQ 频道和小红书群实际发送验收；自己的分享创建与访问验证已接入更新通知，真实账号仍需验收。普通网页搜索和解析已实现；QQ 群文本发送由本机执行端处理，仍需在部署设备校准和检查。连载追更由内置引擎的任务与定时规则管理。

QQ 和小红书账号由用户自己登录。QQ 群发送要求已解锁的 Windows 交互桌面；小红书浏览器驱动保留为待验收实现。

## 群消息接口示例

以下 Python 示例展示消息与目标的数据结构，不会登录账号或发送消息：

```python
from film_share.messaging import GroupChannel, GroupTarget, build_group_message, validate_targets

targets = validate_targets((
    GroupTarget(GroupChannel.QQ, "qq-group-1"),
    GroupTarget(GroupChannel.XIAOHONGSHU, "xhs-group-1"),
))
message = build_group_message(
    "示例剧",
    "更新到第 6 集",
    ("https://pan.baidu.com/s/example",),
)
```

目标标识为虚构示例，正式接入时填写实际群标识。可配置多个群；发送队列按目标分别记录结果。已成功或结果不明的任务不会被普通轮询重新领取；结果不明时需先核对群消息，不能直接当作失败重新发送。

## Windows 本地演练

需要 Python 3.12 或更新版本，无需安装额外 Python 包。先进入解压后的项目目录。以下命令在本地使用虚构样例，不访问网盘。

```powershell
python -m film_share --help
python -m film_share init-db --db .\data\demo.sqlite3
python -m film_share import-inventory --db .\data\demo.sqlite3 --file .\examples\inventory.json
python -m film_share match --db .\data\demo.sqlite3 --title 示例剧 --year 2026 --season 1
```

第一次结果是 `review`，列出两个相近文件夹。核实后可记录对应关系：

```powershell
python -m film_share confirm-match --db .\data\demo.sqlite3 --title 示例剧 --year 2026 --season 1 --drive baidu --account 百度示例账号 --folder-id example-baidu-1
python -m film_share match --db .\data\demo.sqlite3 --title 示例剧 --year 2026 --season 1
```

再次查询返回 `confirmed`。这只演示人工核实后的复用，不代表初始仓库已自动整理完毕。

生成一项转存配置预览：

```powershell
python -m film_share plan-transfer --work-key demo:2026:s1 --drive quark --account 夸克示例账号 --source https://pan.quark.cn/s/example --save-path /影视/原文件夹名
```

输出 `dry_run`，不提交任务、不创建转存记录、不校验来源在线状态。预览隐藏来源链接的查询参数及片段，原始请求在内存中保持完整。实际来源目录层级必须在写入前确认，避免只转存文件夹内部内容。

## 只读探测现有服务

在本机设置 `CAS_BASE_URL` 为现有服务地址，`CAS_TOKEN` 为该服务已有 API 令牌，然后运行：

```powershell
python -m film_share probe-cas
```

此命令只读取 `/data`，输出账号名称、网盘类型、启用状态和任务数量。不会输出 Cookie、API 令牌或整份服务配置，也不会创建任务。令牌在部署电脑本地填写，不需要发送到聊天中。

现有接口的认证令牌通过查询参数传递，属于该项目 v0.8.18 的行为。本客户端不记录带令牌的 URL，且不跟随 HTTP 重定向。远程反向代理的访问日志如何处理需要由现有服务配置决定。

## Docker 演练

在安装并启动了 Docker Desktop 的目标设备上，从项目目录执行：

```powershell
docker compose build
docker compose run --rm core --help
docker compose run --rm core init-db --db /app/data/demo.sqlite3
docker compose run --rm core import-inventory --db /app/data/demo.sqlite3 --file /app/examples/inventory.json
docker compose run --rm core match --db /app/data/demo.sqlite3 --title 示例剧 --year 2026 --season 1
```

`./data` 映射到容器 `/app/data`。核心容器是当前命令行工具，不会自动长期运行。Compose 不会修改或启动你的既有转存容器。`core` 为 tools profile 中的命令行演练；`web` 启动内置转存引擎和 Binding，只开放本机 18679 端口。

仅在外部连接兼容模式需要根据实际网络设置 `CAS_BASE_URL`，一体化 web 模式忽略外部 CAS 地址与令牌。若从容器连接 Windows 宿主机已映射的服务，可使用 Docker Desktop 支持的宿主机访问方式；若两个容器处于共同网络，可配置现有服务的网络名。容器内 `localhost` 指向自身，不能直接照抄 Windows 浏览器中的 `localhost` 地址。

外部兼容模式需要探测服务时，复制配置示例，并在目标电脑本地编辑 `.env` 中的地址和令牌：

```powershell
Copy-Item .env.example .env
notepad .env
docker compose run --rm core probe-cas
```

`.env` 只由 Docker Compose 自动加载。直接执行 Python 命令时，请在 PowerShell 中配置 `$env:CAS_BASE_URL` 与 `$env:CAS_TOKEN`；Python 工具本身不读取 `.env`。

管理后台通过浏览器配置本地服务。Windows 宿主机执行端通过 `/api/agent/next` 领取任务，通过 `/api/agent/finish` 回报结果；两个接口要求本机配对令牌。执行端只接受 `localhost` 或 `127.0.0.1` 的根地址，并且拒绝代理与 HTTP 重定向。Docker 中运行的是网页与转存服务；QQ 桌面执行端需在同一台 Windows 宿主机单独运行。

### Windows 桌面执行端

在目标 Windows 电脑上安装可选依赖，并生成本地配置文件：

```powershell
python -m pip install -r requirements-sender.txt
python -m film_share sender-agent --init
```

在网页“发送队列”生成令牌，把令牌粘贴到用户目录下的 `Binding\sender.json`，再执行：

```powershell
python -m film_share sender-agent --config "$env:USERPROFILE\Binding\sender.json"
```

也可在本机直接配对：将 `--init` 替换为以下命令，用当前项目的实际数据目录生成一份尚不存在的配置。令牌直接写入本地文件，不打印到终端；它会更新这个 Binding 安装的执行端配对，旧令牌随即失效。

```powershell
python -m film_share sender-agent --pair-local --data-dir .\data --config .\data\sender\sender.json
```

依赖包含 pywinauto、pywin32、剪贴板支持、Pillow 和原生 WinRT 投影包。OCR 使用 Windows 自带的 `Windows.Media.Ocr`；系统须有可用的识别语言，中文 QQ 界面需对应的中文语言组件。Python 的版本、架构及依赖轮子必须匹配。首次安装若失败，先在虚拟环境中核对依赖，勿在缺少 OCR 的情况下启动长期发送。

先登录 Windows QQ NT，并保持唯一 QQ 主窗口可见、桌面解锁，允许执行端将 QQ 置于前台。执行端会短暂使用鼠标、键盘和剪贴板；执行时避免同时输入。Windows 服务、锁屏、断开的远程桌面或后台 Docker 容器不能提供所需的交互桌面。窗口缩放、主题、客户端版本变化后，应重新验证 OCR 定位。输入框已有草稿、目标不唯一、标题不符或文本未确认时会停止该任务。

只读诊断会将本机控件结构保存到指定文件，不发送消息：

```powershell
python -m film_share sender-agent --diagnose-qq --diagnostic-file .\data\sender\qq-diagnostic.json
```

首次发送使用网页“发送队列”中的指定任务 ID，只处理这一条：

```powershell
python -m film_share sender-agent --config "$env:USERPROFILE\Binding\sender.json" --once --job-id 23
```

将 `23` 改成实际待发送任务 ID。`--once` 领取至多一条；`--job-id` 指定精确任务并在处理后退出，不会顺带领取其他群的等待任务。确认部署设备上的目标选择和文本回显后，再运行不带这两个参数的长期执行端。每个 Windows 用户只允许一个执行端进程持有桌面锁。

执行端每 15 秒向服务端续约；“发送队列”区分已配对、在线、离线、发送中及最近心跳。120 秒未续约会离线，同一服务只允许一个有效实例领取、恢复和回报任务。实际发送前还会同步确认权限；配对失效、实例冲突或网络无法确认时停止发送动作。网页每 5 秒刷新在线状态，关掉 Codex 不影响独立运行的执行端。

执行端领取任务后，找不到已登录且可见的 QQ 主窗口时，会回报“发送失败”，原因明确提示打开并登录 QQ；多个 QQ 主窗口、找不到或无法确认目标群等发送前错误也写入队列的失败原因，不会一直停在等待状态。失败任务不会由轮询自动重试。执行端尚未启动或离线时无法检查 QQ，未领取任务仍显示“等待执行端”，应先检查页面的在线状态。

QQ 不再强制调整窗口大小，OCR 区域和点击按当前窗口比例计算。默认参考尺寸 `qq.reference_size` 为 `[1200, 800]`，比例偏差超过 5% 或窗口过小会停止；不同布局可在本机校准 `qq.layout`、`qq.search_point` 和 `qq.composer_point`。名称与真实群号不同时，需要同一搜索结果行的准确群号、已校准的群资料字段 `qq.group_info_id_automation_id`，或明确的 `qq.bound_targets: [{"name":"群名称","identifier":"实际群号"}]`。沿用名称作为标识仅是名称匹配，不能当成群号校验。

执行端先将任务执行边界及结果保存到本地 `sender-outcomes.sqlite3`，默认与 `sender.json` 位于同一目录，回报得到服务端确认后再清理。网络回报失败时只重试同一结果；中途退出且不能确认发送结果的任务回报为 `unknown`，不会自动重发。数据库只保存任务 ID 与结果，不保存令牌和消息正文。请保留它直到队列核对完成，不要靠删除该文件恢复发送。`unknown` 需要先在群聊中核对；`failed` 表示驱动在发送前停止。

如果 `unknown` 的 QQ 群任务实际已发出，可使用只读核验；它只检查当前群和消息回显，核验成功后更新队列，不触发再次发送。数据目录必须与配对配置对应：

```powershell
python -m film_share sender-agent --config .\data\sender\sender.json --data-dir .\data --verify-job 23
```

当前 QQ 路径使用 OCR。小红书 Playwright 驱动仍待真实验收：必须校准群列表、标题、输入框及新消息选择器，另用 `xiaohongshu.group_identity_selector` 校验准确标识，或配置唯一的 `xiaohongshu.bound_targets: [{"name":"群名称","identifier":"准确标识","page_url":"具体会话页面地址"}]`；只有群名不能替代身份确认。默认使用独立 `xhs-profile` 登录；也可配置仅回环的 `xiaohongshu.cdp_url` 复用已登录的 Chrome/Edge 调试会话，`page_url` 用于选定唯一现有页面，不自动导航、关闭或新建用户标签页。需要专用浏览器时安装 `python -m playwright install chromium`。QQ 频道/子频道和图片尚未支持，带图片的任务会明确拒绝。

通过单条真实验收后，可安装当前 Windows 用户的登录启动任务：

```powershell
.\scripts\Install-SenderAutostart.ps1 -ConfigPath .\data\sender\sender.json -PythonPath python -WhatIf
.\scripts\Install-SenderAutostart.ps1 -ConfigPath .\data\sender\sender.json -PythonPath python
```

第二条命令实际安装，下次登录运行；加 `-StartNow` 可立即启动。任务使用当前用户的交互桌面与普通权限，不保存 Windows 密码。监督进程只在执行端退出后按 3–60 秒间隔重启，不杀死正在发送的进程。状态和日志保存在配置旁的 `sender-status.json`、`sender-supervisor-status.json` 和 `sender-supervisor.log`。使用 `Uninstall-SenderAutostart.ps1` 卸载任务会停止相关任务进程，保留配置和回报数据库，随后应核对发送队列中的结果不明项。此轮开发未替用户安装计划任务。

`sender.json`、`sender-outcomes.sqlite3`、OCR 截图、诊断文件和浏览器资料均属于本机私人数据，放在忽略目录中，不提交到 Git。

## 检查

```powershell
python -m unittest discover -s tests -v
python -m compileall -q film_share tests
```

测试覆盖数据库持久化和双连接防重复、名称歧义、真实本地 HTTP 请求编码与认证、超时/响应截断、转存与群消息门槛、命令行完整导入与确认流程。测试不使用真实网盘账号和影视资源。

本机验证环境：Windows，Python 3.14.2。当前开发环境没有 Docker 命令，因此 Docker 构建和容器运行尚未验证；Python 3.13 镜像是交付配置，不能据此声称已在 3.12 中实测。

仓库包含 GitHub Actions：Windows/Linux 下的 Python 3.12、3.14 测试，以及 Linux Docker 构建和容器演练。是否在 GitHub 上通过，以对应提交的 Actions 实际结果为准。

## 状态含义

| 状态 | 含义 |
| --- | --- |
| `review` | 发现名称候选，作品身份需要核实 |
| `confirmed` | 已有明确作品与文件夹关联 |
| `absent` | 当前导入索引中无候选，不代表真实整盘已确认没有 |
| `dry_run` | 只生成配置预览 |
| `reserved` | 已预留本地目标，未确认远程接收 |
| `submitted` | 任务已添加或已复用，不表示已执行 |
| `unknown` | 写入可能已发生，需核对远程结果后才能恢复 |
| `saved` | 转存完成；尚不足以认定分享可用 |
| `available` | 后续验证模块确认文件夹与自己的分享链接可用 |

本地数据库包含私人仓库名称、来源和提取信息，存储在忽略的 `data/` 下。分享项目源码时不包含该目录、环境配置和浏览器资料。


## 追更、失效补源与完结归档

一体化部署新增“追更管理”页面，分为“追更任务 / 更新记录 / 已完结”。先在“转存任务”建立任务，在“资源收集”保存对应的正式片名、年份、季数、原链接和版本信息，然后登记该任务。只有明确登记的任务会参与自动处理。

后台每 5 分钟读取完整保存目录，首次读取建立基线；后续新增或大小变化的文件进入更新记录。记录时间为检测时间，网页显示北京时间，不声称是网盘实际完成转存的精确时间。重启保留进度、变更核对状态、更新记录和归档；不同服务、账号、网盘分别追踪。

链接明确失效时先核对自己的网盘：用户已核实本季播完、总集数准确，且第 1 集至最后一集均已存齐，才移除原引擎中那一条追更任务并归档。网盘文件不删除。最高集数、文件个数、来源宣称“全集”、花絮文件或其他季内容都不能单独证明齐全。完结确认和总集数可以在任务卡片后续修改。

未齐全则尝试“资源收集”内同一片名、年份、季数、网盘和版本标记的其他来源；验证可用后接续到原来的保存目录，只允许已核实且每集唯一的缺集文件。每次核对会刷新允许列表，以便加入新发现的后续集数；保存位置和已有文件保留。新子目录不自动整包保存，复杂层级、多版本歧义、自定义覆盖或重命名规则需要核对。实际转存仍由原引擎的定时设置执行，“立即核对”负责核对进度和更新任务配置。

**网站搜索/页面解析已接入资源收集，自动补源暂仍只使用已收集来源。** 2026-11-08 实际访问 swangpan 收到安全检查页，不能当成正常资源结果。无可用的已收集来源时任务保留为“等待补源”，收集新链接后会重试，不会伪报已经在线找到资源。未知网络、账号或提取码错误保留重试，不当成明确失效。

内置私有追更接口通过原引擎认证，任务变更使用完整配置比较及执行互斥；结果不明的写入先核对，不重复提交。独立旧版 cloud-auto-save 或仅安装只读目录桥接的实例不支持此模块，需要使用本项目一体化部署。现有外部服务的账号、任务或网盘文件不会因启动 Binding 自动被修改。
