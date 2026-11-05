# Binding：影视分享助手

这个目录包含可运行的本地核心，用于建立影视与网盘文件夹的对应关系，并连接 cloud-auto-save v0.8.18。目标环境是 Windows + Docker；目前不是每天自动选片并发送群消息的完整成品。

项目仓库：[zhangzhuang9675/Binding](https://github.com/zhangzhuang9675/Binding)。

当前交付渠道为 QQ 群和小红书群，暂不生成或发布小红书笔记。日常流程目标为：选片 → 双盘查重 → 查找和转存资源 → 验证自己的分享链接 → 准备群消息 → 发送到配置的群。

## 网页管理后台

已提供电脑浏览器使用的中文后台：概览、基础配置、群聊管理、消息模板、作品仓库和运行记录。首次打开设置管理密码，之后使用该密码登录。

Windows 直接运行（Python 3.12+，仓库已包含构建后的网页，无需安装 Node）：

```powershell
python -m film_share serve
```

保持命令窗口运行，然后在部署电脑浏览器打开 **http://localhost:18679**。端口被占用时可执行 `python -m film_share serve --port 18680`。后台默认只监听本机，当前不配置手机、局域网或公网访问。

Docker Desktop 运行：

```powershell
docker compose up -d --build web
```

同样打开 **http://localhost:18679**。后续更新：先 `git pull --ff-only`，再执行上述 Compose 命令。停止网页服务使用 `docker compose stop web`。宿主机端口只绑定 `127.0.0.1`，容器数据挂载到项目 `data/`，更新镜像保留配置。

网页中可以实际使用：

- 保存并连接转存服务，自动发现已有的百度、夸克账号；首次发现的已启用账号自动关联并后台递归同步整盘目录。
- 关联/解除网盘账号，查看同步进度、停止或重新扫描；浏览网盘并选择新增资源保存目录。账号 Cookie 继续留在 cloud-auto-save。
- 添加、编辑、删除、启停 QQ 群和小红书群目标。
- 保存消息模板，使用 `{title}`、`{progress}`、`{baidu_url}`、`{quark_url}` 生成并复制文本预览。
- 已关联网盘的原文件夹自动出现在作品仓库，分页搜索并确认改写片名对应；JSON 清单导入保留为辅助入口。
- 查看后台操作、本地转存记录和远程已有任务配置摘要；远程任务配置不代表已经执行成功。

配置存储在 `data/web.sqlite3`，作品索引在 `data/state.sqlite3`。令牌不会明文返回页面，密码以哈希保存；留空保存令牌会保留原值，清除需勾选独立选项。重启服务后会话失效，重新登录即可。页面尚未提供密码重置入口，请保存好管理密码。

保存配置、启用群目标、生成预览均不会触发真实转存或群发送。自动选片、分享链接生成、真实群发送和定时运行仍待接入；小红书笔记发布已暂停。模板预览只校验链接格式，不进行在线可用性验证。网盘账号与保存目录设置供后续流程使用，当前不会自动修改既有转存项目。

开发网页时进入 `web/` 执行 `npm ci`、`npm run build`，随后刷新 Python 服务提供的页面。前端采用 React + Vite，构建结果在 `film_share/static/`；Docker 使用 Node 构建阶段，运行镜像只需 Python。

## 自动关联网盘与仓库

在“基础配置”填写从 **Binding 后端所在环境** 能够访问的 cloud-auto-save 地址和 API 令牌，点击“保存并连接”。首次发现的启用百度/夸克账号会自动关联，后台扫描整个账号中的文件夹。关联多个账号时分别显示扫描进度，已读目录逐步出现在“作品仓库”，无需手填账号名称或导入 JSON。

在转存服务新增账号后，点击“刷新已保存的连接”重新发现。原先主动解除关联的账号不会被强制重新关联。账号名称需要全局唯一，且不能叫 `auto`（原服务将其视为默认账号）。连接配置切换到其他地址或令牌后，远程索引和片名确认按连接隔离；手工导入的清单仍作为独立辅助清单保留。

“浏览目录”使用实际发现的关联账号，选择后点击“保存配置”。这个保存位置供后续新增资源流程使用，不会移动或修改现有网盘内容。已有任务在“运行记录 → 远程任务配置”显示摘要，不创建、重跑或替换任务。

扫描队列保存在 `data/web.sqlite3`，重启后继续未完成的目录。停止、异常或不完整扫描保留之前索引；只有某个账号完整扫描成功后，才删除该账号本地缓存中已经不存在的旧条目，不会删除网盘文件。目录名称与层级保留原样；相近片名仍需确认。单账号扫描上限为 100000 个目录、128 层，达到上限明确标为不完整。扫描不完整时，未找到候选不能证明网盘中不存在该作品。

**v0.8.18 百度分页限制：** 原项目百度目录适配器只取每目录前 200 项，Binding 检测到 200 项或以上会显示不完整；夸克原适配器会处理分页。可选 [只读兼容入口及安装说明](integrations/README.md) 为百度补齐分页（每目录最多 10000 项）。不安装也可以连接、浏览和扫描已返回的目录，页面会保留完整性提示。原接口有上游目录缓存，重新扫描不保证绕过其缓存。

目前已用本地 HTTP 模拟 v0.8.18 的双盘、多账号、嵌套目录、认证失败、取消、重启、跨连接隔离和分页行为验证。用户真实服务位于另一台电脑，本机未连接其账号；需要在目标设备完成部署后验证真实访问。部署命令保持 `docker compose up -d --build web`，端口仍为 18679。转存服务与 Binding 位于不同容器时不要把容器自身的 localhost 当成另一个服务。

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
- 群消息结构：支持 QQ 群、小红书群目标，校验空目标和重复目标，组织标题、正文、分享链接和可选海报。这里提供数据结构与校验，实际发送端尚未接通。
- 网页管理后台：本机登录、持久配置、群目标、模板预览、仓库导入及片名确认。
- 命令行默认演练，不提供真实提交或群消息发送命令。写接口在 Python 客户端中实现，待实际目录层级与账号验证后接入完整流程。

## 尚未接通

自动核实同音/替换字片名、swangpan 搜索、自己的分享链接生成与访问验证、热门作品选择、海报文案、QQ 群和小红书群发送。连载追更规则单独接入现有项目。

你已确认 Windows 浏览器能够操作小红书群聊；QQ 群的执行方式仍需接入。本项目尚未登录或操控 QQ、小红书账号。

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

目标标识为虚构示例，正式接入时填写实际群标识。可配置多个群；后续发送端按渠道与群标识分别记录结果，已成功的群不因其他群失败而重复发送。结果不明时先核对，再决定是否重试。这些发送记录与重试功能仍属后续实现。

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

`./data` 映射到容器 `/app/data`。核心容器是当前命令行工具，不会自动长期运行。Compose 不会修改或启动你的既有转存容器。`core` 仍为命令行演练，新增的 `web` 服务单独在本机开放 18679 端口。

连接既有服务时，根据实际网络设置 `CAS_BASE_URL`。若从容器连接 Windows 宿主机已映射的服务，可使用 Docker Desktop 支持的宿主机访问方式；若两个容器处于共同网络，可配置现有服务的网络名。容器内 `localhost` 指向自身，不能直接照抄 Windows 浏览器中的 `localhost` 地址。

需要探测服务时，复制配置示例，并在目标电脑本地编辑 `.env` 中的地址和令牌：

```powershell
Copy-Item .env.example .env
notepad .env
docker compose run --rm core probe-cas
```

`.env` 只由 Docker Compose 自动加载。直接执行 Python 命令时，请在 PowerShell 中配置 `$env:CAS_BASE_URL` 与 `$env:CAS_TOKEN`；Python 工具本身不读取 `.env`。

管理后台通过浏览器配置本地服务。未来执行 QQ／小红书群发送的 Windows 执行端、持久任务领取和回报接口仍未接通。

## 检查

```powershell
python -m unittest discover -s tests -v
python -m compileall -q film_share tests
```

测试覆盖数据库持久化和双连接防重复、名称歧义、真实本地 HTTP 请求编码与认证、超时/响应截断、转存与群消息门槛、命令行完整导入与确认流程。测试不使用真实网盘账号和影视资源。

本机验证环境：Windows，Python 3.14.2。当前开发环境没有 Docker 命令，因此 Docker 构建和容器运行尚未验证；Python 3.12 镜像是交付配置，不能据此声称已在 3.12 中实测。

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
