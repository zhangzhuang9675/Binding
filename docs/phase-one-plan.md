# 影视分享核心服务首阶段 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. 在当前会话顺序执行，除非用户另行要求并行代理。

**Goal:** 建立可在 Windows 及 Docker 运行的作品索引、名称匹配、双盘执行状态和 cloud-auto-save v0.8.18 连接基础，提供默认只读演练的命令行工具。

**Architecture:** 新建独立项目 `Binding`，与现有转存项目通过 HTTP 通信。使用本地 SQLite 保存作品、文件夹位置和每盘执行状态。首阶段产物可独立运行和验收，真实资源搜索与群消息执行端分别作为后续子项目；本阶段不把它们标记为已实现。

**Tech Stack:** Python 3.12、标准库 dataclasses/enum/sqlite3/urllib/unittest/argparse、Docker Compose。运行服务和 CI 需要安装 `requirements-engine.txt`；Windows 桌面执行端另需 `requirements-sender.txt`。首阶段无需模型服务。

**Spec:** `docs/design.md`

## Global Constraints

- 目标设备操作系统已确认：Windows。
- 用户确认部署方式：Docker；版本：v0.8.18。
- 百度和夸克均在处理范围内；优先双盘，至少一盘可用即可继续分享，不因另一盘缺失或失败阻塞。
- 仓库查重范围为百度和夸克整个网盘，递归处理目录。
- 转存来源中对应作品的整个文件夹，保留原名及内部目录结构。
- 群消息可附带一张海报、标题、正文和可用分享地址；不生成或发布小红书笔记。
- 凭据从本地环境或未跟踪配置读取；测试使用假的凭据与本地模拟响应，日志不输出完整凭据和来源提取码。
- 本计划只产出核心模块和接口连接；完整日常自动运行必须通过设计文档中的后续来源、分享和群消息发送验收。
- 既有 cloud-auto-save 不升级、不替换、不直接修改数据库。

## 执行记录（2026-11-04）

Task 1–5 的本地代码、测试和使用说明已创建；34 项测试、本地 CLI 演练、编译与语法检查通过，只读代码审查发现的两项兼容问题已修正并复核。当前 Python 为 3.14.2，未安装 Docker CLI，因此 Docker 构建及目标设备运行尚未验证。远程网盘、小红书和实际转存任务均未操作。

防重复约束经回归测试补充：除包含来源地址的请求主键外，同一作品、网盘、账号、目标路径另有唯一约束；更换来源不能绕过结果不明的任务。源链接保留为记录，不参与绕过目标预留。

2026-11-05 范围调整：暂停小红书笔记发布，目标仅为 QQ 群与小红书群。新增群消息数据结构与目标校验，单盘门槛函数改名为 `can_deliver_group_message`；38 项本地测试、编译检查通过。按群保存回执、仅重试失败群列入后续发送端验收，尚未实现真实发送。

## 文件布局与接口

新建独立目录，执行命令均在 `Binding` 中运行。

```text
film-share-assistant/
  film_share/
    __init__.py
    __main__.py
    models.py           # 数据结构与状态
    store.py            # SQLite 本地存储和唯一约束
    matching.py         # 名称候选、已确认对应关系
    cas_client.py       # v0.8.18 HTTP 传输和接口
    workflow.py         # 防重复提交、单盘可用门槛
    messaging.py        # QQ／小红书群目标、消息结构与校验
    cli.py              # 本地导入、匹配、探测、演练
  tests/
    __init__.py
    test_store.py
    test_matching.py
    test_cas_client.py
    test_workflow.py
    test_messaging.py
    test_cli.py
  examples/inventory.json
  Dockerfile
  compose.yaml
  .dockerignore
  .gitignore
  README.md
```

作品与网盘类型在 `models.py` 定义，群消息类型在 `messaging.py` 定义：

```python
from dataclasses import dataclass
from enum import StrEnum

class Drive(StrEnum):
    BAIDU = "baidu"
    QUARK = "quark"

@dataclass(frozen=True)
class Work:
    key: str
    title: str
    year: int | None
    season: int | None

@dataclass(frozen=True)
class Folder:
    drive: Drive
    account: str
    folder_id: str
    name: str
    path: str

@dataclass(frozen=True)
class Match:
    status: str  # confirmed / review / absent
    folders: tuple[Folder, ...]

@dataclass(frozen=True)
class TransferRequest:
    work_key: str
    drive: Drive
    account: str
    source_url: str
    save_path: str

@dataclass(frozen=True)
class DriveResult:
    drive: Drive
    status: str  # missing / submitted / running / saved / available / failed / unknown
    folder_id: str | None = None
    share_url: str | None = None
```

## Task 1: 本地存储与幂等标识

**Files:** Create `film_share/__init__.py`, `film_share/models.py`, `film_share/store.py`, `tests/__init__.py`, `tests/test_store.py`, `.gitignore`.

**Interfaces:** `Store(path: str)`；`upsert_work(work: Work) -> None`；`upsert_folder(folder: Folder) -> None`；`confirm_link(work_key: str, drive: Drive, account: str, folder_id: str) -> None`；`folders_for(work_key: str) -> tuple[Folder, ...]`；`reserve_transfer(request: TransferRequest) -> bool`；`close() -> None`。

- [ ] 写失败测试，验证同一作品可关联不同网盘、同一文件夹重复导入不重复、转存请求重复预留被拒绝、数据库重新打开后仍保留记录。

```python
def test_transfer_reservation_is_unique(self):
    request = TransferRequest("work:1", Drive.QUARK, "quark-main", "https://pan.quark.cn/s/example", "/影视/原名")
    self.assertTrue(self.store.reserve_transfer(request))
    self.assertFalse(self.store.reserve_transfer(request))
```

- [ ] 执行 `python -m unittest tests.test_store -v`，确认测试在实现前失败。
- [ ] 创建 `works`、`folders`、`work_folders`、`transfers` 表。文件夹唯一键为 `(drive, account, folder_id)`；转存预留唯一键为 `(work_key, drive, account, source_url, save_path)`。预留在事务中完成，使用唯一约束判断，不能先查后插。
- [ ] 以参数化 SQL 实现上述接口，添加数据库初始化版本；添加 `.gitignore` 忽略 `.env`、`data/`、浏览器资料和日志。
- [ ] 再执行同一组测试，全部通过；只在独立新项目 Git 初始化和用户授权的提交策略下提交本任务文件，不操作 `E:/test` 下其他内容。

## Task 2: 名称候选与已确认对应关系

**Files:** Create `film_share/matching.py`, `tests/test_matching.py`.

**Interfaces:** `normalize_title(value: str) -> str`；`resolve(work: Work, folders: tuple[Folder, ...], confirmed: tuple[Folder, ...]) -> Match`。Task 1 提供已确认的文件夹关联。

- [ ] 写失败测试，覆盖分隔符、已知附加说明、有效数字、替换字与多候选。测试使用虚构片名，不需要在线查找真实影视。

```python
def test_keep_title_digits(self):
    self.assertNotEqual(normalize_title("故事1988"), normalize_title("故事1998"))

def test_exact_name_still_requires_identity_confirmation(self):
    work = Work("work:1", "示例剧", 2026, 1)
    folder = Folder(Drive.BAIDU, "baidu-main", "f1", "示-例-剧", "/资料/示-例-剧")
    self.assertEqual(resolve(work, (folder,), ()).status, "review")
    self.assertEqual(resolve(work, (folder,), (folder,)).status, "confirmed")
```

- [ ] 执行 `python -m unittest tests.test_matching -v` 确认失败。
- [ ] 规范化只移除明确分隔符和指定提示语，保留数字和季数；使用标准库相似度收集候选。相似度只产生待核实项，不写入正式关联。
- [ ] 已有明确关联优先返回 `confirmed`；存在候选但未确认返回 `review`；无候选返回 `absent`。首次建立对应表的自动身份核实属于后续元数据识别子项目，本模块提供保守边界而非假装已解决同音字识别。
- [ ] 运行测试并检查不能通过模糊分数直接跳过作品或触发新增转存。

## Task 3: cloud-auto-save v0.8.18 客户端

**Files:** Create `film_share/cas_client.py`, `tests/test_cas_client.py`.

**Interfaces:** `CasClient(base_url: str, token: str, transport=None)`；`read_data() -> dict`；`list_directory(account: str, path: str) -> dict`；`add_task(payload: dict) -> dict`；`run_tasks(tasks: list[dict]) -> str`。传输接口为 `request(method: str, path: str, body: dict | None) -> tuple[int, bytes]`。

- [ ] 写失败测试，使用注入的模拟 transport，确认方法、路径、正文和失败处理。

```python
def test_empty_run_is_rejected_before_http(self):
    calls = []
    def fake(method, path, body):
        calls.append((method, path, body))
        return 200, b"{}"
    client = CasClient("http://127.0.0.1:5005", "test-only", transport=fake)
    with self.assertRaises(ValueError):
        client.run_tasks([])
    self.assertEqual(calls, [])
```

- [ ] 执行 `python -m unittest tests.test_cas_client -v` 确认失败。
- [ ] 使用 `urllib.request` 实现 HTTP 传输，token 按 v0.8.18 登录检查方式附加至请求；日志只记路由名和状态，不打印带 token 的 URL。连接和读取设置有限超时。
- [ ] 映射 `GET /data`、`GET /get_savepath_detail`、`POST /api/add_task`、`POST /run_script_now`。任务添加时先检查三个必填字段。拒绝空运行列表。执行输出流仅返回文本，不能把 HTTP 200 当成任务完成。
- [ ] 对 401/403、非 JSON、`success:false`、超时区分错误；GET 可有限重试，添加任务与触发运行超时返回结果不明，禁止自动再次提交。
- [ ] 添加测试：401 不算成功、POST 超时不会重试、数据读取不向日志输出账号 cookie、运行响应不直接生成 `available` 状态。运行本任务及前述全部测试。

## Task 4: 双盘门槛与执行协调

**Files:** Create `film_share/workflow.py`, `tests/test_workflow.py`；Modify `film_share/store.py` 增加 `set_transfer_status(request: TransferRequest, status: str) -> None`。

**Interfaces:** `can_deliver_group_message(results: tuple[DriveResult, ...]) -> bool`；`submit_transfer(store: Store, client: CasClient, request: TransferRequest, dry_run: bool = True) -> str`。返回演练、已预留、提交、失败或结果不明状态，不表示最终网盘转存成功。

- [ ] 写失败测试，验证至少一盘可用门槛、仅转存成功不满足分享门槛、缺少文件夹定位不满足、演练不访问写接口、重复提交被本地预留挡住。

```python
def test_one_available_drive_is_enough(self):
    results = (
        DriveResult(Drive.BAIDU, "available", "fid1", "https://pan.baidu.com/s/example"),
        DriveResult(Drive.QUARK, "failed"),
    )
    self.assertTrue(can_deliver_group_message(results))
    self.assertFalse(can_deliver_group_message((DriveResult(Drive.BAIDU, "saved", "fid1"),)))
```

- [ ] 执行 `python -m unittest tests.test_workflow -v` 确认失败。
- [ ] 实现纯函数门槛：存在一项 `status == 'available'` 且文件夹 ID、自己的分享地址均非空。只有独立验证模块能写入 `available`，转存提交不设置该状态。
- [ ] 演练返回计划的任务配置而不预留或提交。真实提交先事务预留，再添加任务；网络结果不明写 `unknown`，保留待核对记录。正常接收后记 `submitted`，不能记 `saved`。
- [ ] payload 保留 `replace` 为空，禁用命名整理；具体文件夹层级由已核实来源选择生成，不以正式片名自动构造或重命名源目录。添加任务参数中明确账号引用，按 v0.8.18 实际调度规则校验账号与链接网盘类型一致。
- [ ] 全部测试通过后检查每盘结果独立保存，没有“夸克失败重新跑百度”的路径。

## Task 5: 命令行、演练样例与 Windows/Docker 打包

**Files:** Create `film_share/__main__.py`, `film_share/cli.py`, `tests/test_cli.py`, `examples/inventory.json`, `Dockerfile`, `compose.yaml`, `.dockerignore`, `README.md`。

**Interfaces:** `python -m film_share` 提供 `init-db`、`import-inventory`、`match`、`probe-cas`、`plan-transfer`。首阶段不提供名字叫 `publish-note` 或 `daily-run` 的空实现。

- [ ] 写 CLI 测试，使用临时目录，不读用户实际凭据。验证样例导入、未确认名称返回待核实、演练输出不含 token、不触发任何真实写接口。
- [ ] 执行 `python -m unittest tests.test_cli -v` 确认失败。
- [ ] 用 argparse 实现命令；`probe-cas` 只读连接状态和必要结构，输出成功/失败及字段名称，不输出整个 `/data` 配置。来源链接、账号、任务名和目标路径作为显式参数；不预填用户真实配置。
- [ ] `examples/inventory.json` 使用虚构作品和文件夹，字段与 `Folder` 一致。README 明确示例是本地导入演练，不能称为已完成真实整盘扫描。
- [ ] 编写 Dockerfile：`python:3.12-slim`，复制 `film_share/`，工作目录 `/app`，入口 `python -m film_share`；Compose 挂载 `./data:/app/data`，注入 `CAS_BASE_URL`、`CAS_TOKEN`，不绑定新服务端口或挂载 Docker socket。
- [ ] README 给出以下实际验收命令，并列出真实整盘扫描、分享链接生成、资源搜索和 QQ／小红书群消息发送属于独立验收范围。

```powershell
python -m unittest discover -s tests -v
python -m film_share init-db --db .\data\state.sqlite3
python -m film_share import-inventory --db .\data\state.sqlite3 --file .\examples\inventory.json
python -m film_share match --db .\data\state.sqlite3 --title 示例剧 --year 2026 --season 1
docker compose run --rm core init-db --db /app/data/state.sqlite3
```

- [ ] 在可用环境运行单元测试和 CLI 演练。Docker 不可用时标记容器构建尚未验证，不把配置文件存在当成部署成功。

## 后续子项目边界与进入条件

1. **真实仓库与来源连接**：在目标 Windows 设备只读验证双盘目录返回和递归方式、swangpan 访问及搜索、百度夸克来源跳转；获取脱敏样例后编写各自适配计划。验收为真实目录可枚举、正确作品来源可定位，且没有写入网盘。
2. **转存闭环与分享地址**：用一项用户指定的授权测试内容验证双盘保留原文件夹、自己的链接生成及访问检查，再接通真实 `saved` 和 `available` 状态。
3. **Windows 群消息执行端**：验证 QQ 群和小红书群入口、登录保持及发送回执；执行端通过本机端口领取持久化任务并回传结果。每个群独立记录结果，仅重试失败群，结果不明先核对。网页版无法操作群聊时单独验证 Windows 客户端，不预承诺等价能力。
4. **内容与日常流程**：接入热度来源、身份识别和海报文案，验证准确性；用户提供运行时间和群标识后启用每日任务。连载追更要求单独讨论，不擅自配置运行频率和完结判定。

## 计划自查

- 首阶段所有对外接口与跨模块类型已列明，测试可以不依赖真实账号运行。
- 资源搜索、生成自己的分享地址、真实整盘扫描和 QQ／小红书群发送列入独立子项目，没有以模拟结果冒充完成；小红书笔记发布已暂停。
- 原设计的单盘可用、保留原名、名称歧义、防重复提交分别对应 Task 4、Task 4、Task 2、Task 1/3/4。
- 首阶段源码与测试现已创建；没有运行真实转存或发送群消息。Docker 和远程流程的验证状态须与本地核心分别报告。
