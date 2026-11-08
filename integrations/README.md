# cloud-auto-save v0.8.18 可选只读桥接

`cas_binding_bridge.py` 是可选启动包装器，适用于已经部署的 cloud-auto-save
v0.8.18。它不复制账号 Cookie，不安装新依赖，也不更改原项目源码。Binding
本身不会远程安装或修改你的 cloud-auto-save 容器；以下步骤由目标设备管理员执行。

桥接使用原服务的 `is_login()`，保留已有登录会话或 `token` 查询参数，并增加
`Authorization: Bearer <原 token>` 认证。提供只读目录发现的两个 GET 接口：

- `/api/binding/capabilities`：返回
  `{"success":true,"data":{"version":1,"full_baidu_pagination":true,"bearer_auth":true}}`。
- `/api/binding/directory?account_name=准确账号名称&fid=0`：返回
  `{"success":true,"data":{"account_name":"准确账号名称","drive_type":"baidu","list":[],"paths":[],"complete":true}}`。
  目录条目仅包含 `fid`、`file_name`、`dir`、`file_type` 和 `size`。

账号必须精确存在、名称唯一、启用且类型为百度或夸克。名称 `auto` 是上游的默认账号
保留字，因此拒绝它，避免静默访问别的账号。百度根目录 fid 为 `0`，子目录 fid 使用
绝对路径；夸克使用原目录 ID。无效登录返回 401；账号/参数错误返回 400、404 或 409；
首次目录读取失败返回 502。错误内容经过固定文本处理，不返回上游异常或响应正文。

百度通过原适配器的 `_request` / `_check_response` 逐页读取，每页 200 项；夸克直接
使用原适配器的完整分页 `ls_dir()`。单目录最多返回 10000 项。分页失败、重复项、
异常条目或达到上限时 `complete:false`，已读取的条目可以保留，但不能作为完整目录清理
旧缓存的依据。首次请求失败不冒充空目录。单目录扫描期间上游文件变化仍可能影响列表
一致性，接口不提供远程目录快照。

## 在现有容器配置中启用

1. 将本仓库的 `integrations/cas_binding_bridge.py` 复制到目标设备的一个普通文件，
   例如与现有 Compose 文件相邻的 `./integrations/cas_binding_bridge.py`。
2. 在**现有的 cloud-auto-save 服务定义**中追加一个只读挂载，并覆盖启动命令。
   保留原来的镜像（用户现用的 v0.8.18 镜像）、配置/数据卷、端口、网络、环境变量、
   用户及重启策略。不要用示例替换整个服务定义：

   ```yaml
   services:
     cloud-auto-save: # 替换为你现有的服务名
       # image / ports / environment / 既有 volumes 等继续使用现有值
       volumes:
         # 保留现有的所有卷映射，并追加：
         - ./integrations/cas_binding_bridge.py:/app/binding_bridge.py:ro
       command: ["python", "/app/binding_bridge.py"]
   ```

3. 在目标设备核对合并后的 Compose 配置，再按你原来的部署方式重建该服务容器。
   这里提供配置说明，没有替你执行远程部署。

该镜像的工作目录为 `/app`，原启动命令为 `python ./app/run.py`。包装器通过
`runpy.run_path('/app/app/run.py', run_name='__main__')` 执行原入口，保留原初始化、
配置加载及任务调度，并在原 `Flask.run()` 之前注册接口。为防调试重载绕过包装器或
重复启动调度器，包装器关闭 Werkzeug 自动重载；原 DEBUG 设置的其他行为仍由原应用
控制。若使用修改过入口路径的镜像，需要先核实路径，不能直接套用。

Bearer 对原有数据、任务和执行接口同样生效；提供错误 Bearer 时拒绝请求，不回退到浏览器 Cookie 或查询串。Binding 一体化连接和受保护代理只发送认证头，不把内部 token 放进 URL。外部兼容模式先以认证头探测能力；没有该能力的旧服务仍沿用查询参数，写请求不会在认证失败后自动重放。若旧设备也需要避免 token 出现在 URL，应安装此桥接。

Werkzeug 的访问日志会移除 URL 查询串，防止新接口认证 token 出现在访问日志中。
若另有反向代理或外部访问日志，也应配置成不记录查询串。此包装器不改变原服务已有的
其他 API 的业务行为或日志实现。一体化模式还启用追更所需的私有接口；独立包装器默认保持只读目录桥接。

## 验证与回退

使用现有认证方式访问 capabilities，应看到版本 1 和 `full_baidu_pagination:true`；
未登录访问应收到 HTTP 401。随后在 Binding 重新连接并同步百度/夸克账号，选择一个
超过 200 项的百度目录核对结果。不要把真实 token 写进示例命令、聊天或版本库。

Binding 探测 capabilities 返回 404 时仍可使用原生目录接口；原生百度单页达到
200 项时应显示“可能不完整”。卸载只需移除新增只读挂载及 command 覆盖，恢复原启动
命令，再按原方式重建服务容器；保留原数据卷和环境变量。

本地自动测试不需要安装 Flask：

```powershell
python -m unittest tests.test_cas_bridge -v
```

测试覆盖分页、截断/失败保留、严格账号校验、认证、字段白名单、访问日志和原入口包装。
真实目标设备的镜像运行、认证和目录数量仍需部署后验收。
