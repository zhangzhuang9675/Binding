# 四种资源获取方式接入

用户逐项确认：Telegram 公开频道采集内置；外部 CloudSaver 可选；PanSou 和 net 服务可选、默认关闭，net 地址可配置。已有 HTML/RSS 保留。实施沿用已确认方案，不再次请求相同范围的批准。

## 配置与安全

`resource_sources` 增加 telegram/cloudsaver/pansou/net 类型。一个 Telegram 来源对应一个公开频道，URL 为 `https://t.me/s/<channel>`；多个频道通过多个来源并行查询。支持显式 HTTP 代理，不需要 Telegram token。服务来源允许管理员配置本机或远端 HTTP(S) 服务，限制请求为该服务、拒绝重定向、限制大小和超时。HTML/RSS 仍只允许公开 HTTPS。

公共字段为 id/name/url/kind/enabled/search_param/page_param/username/proxy_url。密码和 API token 写入独立的私有 settings 项，API 只返回 configured 布尔标记。空密码保留同一服务身份的旧值，clear_password/clear_api_token 显式清除；修改服务地址或用户名后不向新地址沿用旧凭据。随机配置版本使凭据修改后缓存和健康失效。来源被删除时清理其秘密。默认不新增启用的外部服务或发起网络请求。

## 适配器契约

`telegram_discovery.search(source, keyword, *, page=1)` 与 `service_discovery.search(source, keyword, *, page=1)` 返回与现有 resource_discovery.search 相同的 items/page/next_page/has_more 字段。items 包含 title/url/description/poster_url/pub_date/tags/cloud_links/cloud_type。telegram 同时提供 probe(source) 和 inspect(source,url)；service 提供 probe(source)。错误统一使用 DiscoveryError，不能返回服务原始错误正文或凭据。

私有运行字段 `_password`、`_api_token` 只在后端使用。`proxy_url` 禁止凭据。Telegram 复用 CloudSaver 的公开消息 DOM 解析策略及 before 游标；分页缓存有界且绑定配置与关键词。CloudSaver 登录调用 `/api/user/login`，搜索 `/api/search`，兼容 string[] 与对象形式的 cloudLinks；PanSou 读取 merged_by_type；net 调用可配置服务的 `/task_suggestions`。不复制固定第三方地址或认证常量。

## 统一候选与回填

所有结果进入 DiscoveryHub，保持来源健康、缓存、证据、去重、已有登记精确关联、忽略恢复。保存必要说明文本作为候选证据。增加登录及 CSRF 保护的 `POST /api/resources/candidates/prefill {id}`，仅从已有候选生成登记表单，不访问分享地址、不新建登记、不转存、不创建分享、不发消息。网页/RSS 仍可读取详情；Telegram 可读取已配置频道的具体消息；外部服务候选从本地证据回填。

## 验证与交付

各适配器先用虚构响应测试真实解析、分页、鉴权和错误；集成测试覆盖秘密不回显、修改身份清密、配置指纹失效、多源部分失败、持久化和回填无副作用。前端检查各类型配置及 360/390/768/1280px 操作。完整 Python 回归、Node 测试、npm ci/build、compileall、diff check 通过后提交推送当前分支，实际部署和账号验证分别说明。
