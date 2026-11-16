# 自动选片设计

本轮用户明确恢复自动选片，已确认结果自动保存为选片记录与资源候选，人工核对后再登记转存。沿用每天一部、近期热门、不限地区、整个网盘查重、优先双盘且单盘可用的规则。不是自动转存或发送入口。

## 上游依据

CloudSaver 672cc48 的 DoubanService.ts 使用豆瓣 search_subjects 热门榜；Douban.vue 点击片名跳转关键词搜索。CAS-x 8153be98 的 douban_client.py 使用 recent_hot movie/tv；media_discovery 提供热门分类、列表和详情后由用户添加任务。两者公开代码没有每天自动选一部并核对 Binding 仓库的完整调度。不可复制硬编码 Cookie，不能复用 CAS-x 的固定模拟影片回退。

## 功能与边界

热门适配器读取公开豆瓣近期电影/剧集元数据，固定 HTTPS 域名，无账号凭据；近期接口失败可尝试公开兼容热门榜，明确标注来源和失败，不提供虚构数据。榜单排名仅表示该榜排名，不能虚构跨榜热度或上映日期。默认电影和剧集，不限地区。

选择器使用当前已启用资源来源，不重复配置。默认每天一部，可配置 1–10 部、上海时区每天运行时间和作品类型；首次启用安排下一个运行时点，支持立即运行。默认开启功能但不会执行未配置的搜索；仓库未完整扫描、无可用关联账号或无启用来源时记录阻塞原因，不宣称缺片。手动与定时使用同一逻辑。每部热门作品先查整个本地目录索引及正式片名、登记记录；明确同名也只用于保守跳过，不能建立业务关联；名称相近则待核对，不自动视作同作品。

已入选或已忽略作品保留稳定 provider ID，不重复选择；每日额度仅计入成功入选，不计入已存在、待核对或无结果。所有选片结果是候选，不写 works/discovered_resources、不准备或提交转存、不创建分享或通知。回填时复用现有 resources/candidates/prefill 或 Telegram inspect，管理员仍需核对来源说明与原目录。候选严格匹配片名或保留待核对；不能仅靠包含关系合并不同作品。百度/夸克都在同一证据中时优先双盘，其他盘保留为线索但不消耗可用选片额度。

## 持久化与运行

网页数据库迁移新增选择器状态、运行记录与条目。配置保存在自身设置中，公开字段经过验证。SQLite 原子认领与有限租约避免重复运行，重启仅回收过期运行并标为中断；配置改变时旧运行不能覆盖新计划。选中作品唯一键和每日额度检查在事务中执行，重复点击和重启不重复入选。网络只发生在后台线程；HTTP立即运行返回运行编号，页面轮询最新状态。后台启动不立即访问外网，等待下次计划或显式立即运行。线程 start/stop 由网页服务生命周期管理，停止后不继续写运行结果。

## 页面/API契约

作品与链接增加同级“自动选片”，复用来源配置和候选回填函数。展示开关、上海时区时间、每日数量、电影/剧集、状态/下一次时间、选中作品、双盘或单盘、候选来源及跳过/失败原因。默认隐藏技术字段，不提供年份输入。小屏卡片布局，成功/错误使用现有5秒反馈。

GET /api/auto-selection 返回 {settings:{enabled,daily_limit,run_time,kinds}, status:{running,next_run_at,last_run,issues}, items:[{id,title,media_type,poster_url,status,reason,day,provider_url,candidate_ids,drives}], runs:[]}；最多返回100条目和20运行。
POST /api/auto-selection/configure 接受 {enabled,daily_limit,run_time,kinds}，要求登录/CSRF。
POST /api/auto-selection/run 接受 {}，异步返回 {run_id,status}。
POST /api/auto-selection/status 接受 {id,status:'ignored'|'pending'}，忽略/恢复不删除历史。
POST /api/auto-selection/prefill 接受 {id,candidate_id}，重新核对条目绑定候选及来源后返回现有登记草稿，禁止任意候选串接。

## 分工与验证

hot_titles.py 提供 fetch_hot(kinds,limit=30)->{items:[{provider_key,title,media_type,rank,poster_url,provider_url}],providers:[]}，测试用虚构JSON、地址/响应上限和无模拟回退。
auto_selection.py 提供 AutoSelection(path, hot_reader, searcher, library_reader)；state/configure/request_run/set_status/start/stop；library_reader返回 {ready,reason,titles:[str],registered_titles:[str]}，searcher(title)调用现有DiscoveryHub并返回候选及逐源状态。选择器及迁移由独立worktree实现。
主会话集成WebApp只读仓库回调、当前来源搜索、路由、worker生命周期、受保护回填、文档与产物；前端在独立worktree实现。

验证使用临时DB及虚构资源：扫描不完整、歧义、已登记、双盘优先、单盘回退、无结果、部分来源失败、每日额度、双击/租约/重启、取消与重配置、不执行转存发送。前端Node/构建与隔离浏览器桌面及360/390/768布局。完整后端回归、compileall、diff check、独立审查后提交推送，实际部署单独说明。
