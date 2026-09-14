# Cookie 账号与 IP 代理绑定设计

日期：2026-09-14
状态：已确认，待实施

## 1. 背景

项目当前通过环境变量维护代理池：

- `SPIDER_PROXY_ENABLED`
- `SPIDER_PROXY_URL`
- `SPIDER_PROXY_AUTH`
- `SPIDER_PROXY_BIND_SIZE`
- `SPIDER_PROXY_MAX_FAILURES`
- `SPIDER_PROXY_COOLDOWN`

运行时由 `ProxyManager` 从代理池中为账号动态分配一至多个出口。绑定关系只保存在进程内存中，重启后会丢失，也不能在 Cookie 管理页面查看或修改。

本次改造把绑定权交给用户：用户在 Cookie 管理页面为账号配置一个固定代理，绑定关系持久化到 MySQL，并在所有携带该账号身份的百度请求中使用。

## 2. 目标

本次必须实现：

1. 每个 Cookie 账号最多绑定一个代理。
2. 用户可以在 Cookie 管理页面绑定、更换、测试和解除代理。
3. 绑定关系保存到数据库，服务重启后仍然有效。
4. 保存或解除后，无需重启服务即可生效。
5. 未绑定账号允许使用本机直连。
6. 已绑定账号只能使用绑定代理。
7. 已绑定代理不可用时，严禁回退到本机直连。
8. 代理故障不能导致 Cookie 被误封。
9. 同一账号发出的全部身份相关请求使用同一个出口。
10. 旧动态代理池和自动补绑逻辑退出运行链路。

## 3. 非目标

首期不实现：

- 独立代理资产管理页面
- 一个账号绑定多个代理
- 自动选择或自动更换代理
- 代理地区、供应商、余额和到期管理
- 代理历史与一键回滚
- 代理配置批量导入
- 跨进程缓存同步
- 代理密码加密存储
- 可配置的失败阈值和冷却时间

## 4. 已确认的业务规则

### 4.1 绑定关系

- 一个账号最多绑定一个代理。
- 同一个代理允许被多个账号复用。
- 用户更换代理时直接覆盖原绑定。
- 用户主动解除绑定后，账号恢复直连。
- 代理故障不会自动解除绑定。

### 4.2 失败关闭

已绑定账号的代理不可用时：

- 不使用本机直连
- 不自动换代理
- 不自动解除绑定
- 不封禁 Cookie
- 暂时跳过该账号

当所有可用 Cookie 都无法路由时，任务暂停，并记录“没有可用账号线路”。

### 4.3 健康状态

- 连续连接失败三次后，代理进入冷却。
- 冷却时间固定为十分钟。
- 冷却状态按规范化后的代理地址共享。
- 正常完成一次代理连接后，连续失败计数归零。
- HTTP 业务错误不能一概算作代理连接失败。

## 5. 方案选择

### 5.1 未采用：在 `cookies` 表增加代理字段

一个账号在 `cookies` 表中对应多行 Cookie。把代理写入该表会造成重复数据，并使更新、校验和一致性处理变复杂。

### 5.2 采用：独立账号代理绑定表

独立表用 `account_id` 唯一标识绑定关系。它既避免重复，又能保持当前以 `account_id` 聚合 Cookie 的设计。

### 5.3 暂不采用：代理表加关系表

代理资产表加绑定关系表适合复杂代理池，但会引入额外页面和生命周期，不符合本次简化目标。

## 6. 数据模型

新增表 `account_proxy_bindings`：

```sql
CREATE TABLE `account_proxy_bindings` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `account_id` varchar(50) NOT NULL,
  `proxy_url` varchar(1024) NOT NULL,
  `create_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `update_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_account_proxy_account_id` (`account_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
```

不建立到 `cookies.account_id` 的外键。当前 `cookies.account_id` 不是唯一键，无法作为可靠的外键目标。账号删除和改名的一致性由账号生命周期模块在同一事务内保证。

`proxy_url` 保存完整代理地址，可能包含认证信息。首期沿用项目对 Cookie 的明文存储模式，但数据库访问必须受限，应用接口和日志不得输出密码。

## 7. 代理地址规则

允许协议：

- `http`
- `https`
- `socks5`
- `socks5h`

允许省略协议，后端自动补为 `http://`。`socks5://` 自动规范化为 `socks5h://`，确保 DNS 通过代理解析。

地址必须满足：

- 主机存在
- 端口存在
- 端口范围为 1 至 65535
- 总长度不超过 1024 字符
- 不包含路径、查询参数或锚点
- 一次请求只包含一个代理地址

示例：

```text
http://1.2.3.4:8080
http://user:pass@1.2.3.4:8080
socks5://1.2.3.4:1080
socks5://user:pass@1.2.3.4:1080
```

## 8. 后端模块

### 8.1 `ProxyBindingRepository`

负责绑定关系的数据库读写，接口为：

```python
get_by_account(account_id)
get_by_accounts(account_ids)
upsert(account_id, proxy_url)
delete(account_id)
```

列表页必须使用 `get_by_accounts` 批量查询，禁止逐账号查询导致 N+1 问题。

### 8.2 `AccountProxyManager`

负责代理规则和运行状态，接口为：

```python
resolve(account_id)
bind(account_id, proxy_url)
unbind(account_id)
report_success(proxy_url)
report_failure(proxy_url)
get_status(account_id)
can_route(account_id)
```

`resolve(account_id)` 的合同：

- 未绑定：返回 `None`，调用方可以直连。
- 已绑定且可用：返回 `requests` 可用的代理字典。
- 已绑定但冷却：抛出 `BoundProxyUnavailableError`。

缓存以数据库为最终数据源。缓存必须区分“尚未加载”和“确认未绑定”。绑定和解除接口在数据库提交成功后立即更新本进程缓存。

首期按当前单进程部署方式设计。未来采用多进程时，再通过 Redis 失效通知同步缓存。

### 8.3 `AccountRequestClient`

所有携带账号身份的百度请求统一经过该模块：

```python
request(account_id, method, url, **kwargs)
```

模块内部执行：

1. 调用 `AccountProxyManager.resolve`。
2. 对已绑定账号注入固定 `proxies`。
3. 发起请求。
4. 对代理连接成功或失败进行上报。
5. 保留原始 `requests.Response` 给调用方处理业务状态。

调用方不能捕获代理异常后自行重试直连。

### 8.4 `AccountLifecycleRepository`

负责账号级操作：

```python
delete_account(account_id)
rename_account(old_account_id, new_account_id)
```

删除账号时，在同一数据库事务内删除 Cookie 和绑定。修改账号 ID 时，在同一事务内更新 Cookie 和绑定。事务提交后，再同步 Redis Cookie 数据和代理内存缓存。

## 9. 异常与错误码

新增异常：

```python
class BoundProxyUnavailableError(Exception):
    pass

class NoRoutableAccountError(Exception):
    pass
```

新增业务错误码：

```python
PROXY_UNAVAILABLE = 10211
NO_ROUTABLE_ACCOUNT = 10212
```

`BoundProxyUnavailableError` 表示账号已绑定代理，但线路当前不可用。`NoRoutableAccountError` 表示所有可用 Cookie 都因 Cookie 状态或代理冷却而无法参与任务。

## 10. 账号选择流程

账号参与任务必须同时满足：

1. Cookie 可用且未过期。
2. Cookie 未被临时或永久封禁。
3. 未绑定代理，或绑定代理不在冷却期。

绑定代理正在冷却的账号只从本轮路由选择中跳过，不修改其 Cookie 数据库状态。

当没有可路由账号时，任务进入 `paused` 状态，错误信息包含汇总数字但不包含代理凭据：

```text
可用 Cookie：5，代理冷却：5，可用线路：0
```

## 11. 失败归因

### 11.1 百度状态 `10000`

这是明确的登录失效。标记 Cookie 永久失效，不增加代理失败次数。

### 11.2 百度状态 `10001`

这是明确的账号临时锁定。临时停用 Cookie，不增加代理失败次数。

### 11.3 百度状态 `10018`

- 已绑定代理：增加代理失败次数，不封禁 Cookie。
- 未绑定代理：沿用现有账号风控处理。

### 11.4 连接异常

`ProxyError`、`ConnectTimeout` 和代理连接阶段的 `ConnectionError` 增加代理失败次数，但不修改 Cookie 状态。

### 11.5 HTTP 和业务错误

获得 HTTP 响应代表代理完成了连接。不能仅凭非 2xx 状态认定代理故障。业务层继续解析百度响应并决定 Cookie 状态。

## 12. 页面设计

不新增代理管理页面。在 Cookie 管理表中增加“绑定代理”列，位于账号状态与到期时间之间。

单元格状态：

- 未绑定：显示“添加代理”。
- 正常：显示脱敏地址和“更换”。
- 冷却：显示脱敏地址和“暂不可用”。

新功能图标使用 Iconify：

- `mdi:lan-connect`
- `mdi:swap-horizontal`
- `mdi:connection`
- `mdi:link-off`

前端新增 `@iconify/vue`，不为本功能继续增加 Element Plus 图标。

### 12.1 绑定与更换对话框

字段只有：

- 只读账号 ID
- 单行代理地址

操作按钮：

- 取消
- 测试连接
- 保存绑定

测试不是保存前置条件。更换时只展示当前脱敏地址，不回填原始密码；用户必须完整输入新地址。

### 12.2 解除绑定

解除前提示：“解除后账号会直连。确定继续吗？”用户主动确认后删除绑定，账号才恢复直连。

## 13. 接口设计

### 13.1 Cookie 列表

保留：

```http
GET /api/admin/cookie/list
```

每个列表项增加：

```json
{
  "proxy_binding": {
    "is_bound": true,
    "display_url": "http://tom:******@1.2.3.4:8080",
    "scheme": "http",
    "status": "active",
    "cooldown_until": null
  }
}
```

`status` 只允许 `unbound`、`active` 和 `cooling_down`。

### 13.2 保存绑定

```http
PUT /api/admin/cookie/proxy-binding/{account_id}
```

请求体：

```json
{
  "proxy_url": "socks5://user:pass@1.2.3.4:1080"
}
```

处理顺序：验证账号、验证并规范化地址、数据库 UPSERT、刷新缓存、返回脱敏结果。重复调用覆盖原绑定。

### 13.3 解除绑定

```http
DELETE /api/admin/cookie/proxy-binding/{account_id}
```

接口幂等。数据库删除成功后清理账号缓存；仅当该代理不再被其他账号引用时，才清除它的共享健康状态。

### 13.4 测试代理

```http
POST /api/admin/cookie/proxy-binding/test
```

测试候选地址时传 `account_id` 和 `proxy_url`。测试已有绑定时只传 `account_id`。测试目标固定为 `https://index.baidu.com/`，不依赖第三方 IP 查询服务。

返回成功状态、耗时、脱敏地址和短错误信息。测试候选地址不会保存绑定，也不会影响当前绑定的健康状态。

## 14. 凭据保护

代理密码只允许出现在保存或测试请求体、数据库存储和实际代理请求中。以下位置禁止出现真实密码：

- Cookie 管理列表
- 接口响应
- 后端日志
- 错误信息
- Swagger 示例
- 前端控制台
- 数据导出

列表和日志统一使用一个脱敏函数，避免各调用方自行处理。

## 15. 必须接入的运行链路

以下请求携带 Cookie 或为账号维护身份状态，必须经过 `AccountRequestClient`：

- 搜索指数爬虫
- 资讯指数爬虫
- 人群属性爬虫
- 地域分布爬虫
- 兴趣分布爬虫
- 需求图谱爬虫
- 关键词检测
- Cookie 单账号与批量检测
- 需求图谱时间范围接口
- `SearchProcessor` 解密密钥请求
- `FeedProcessor` 解密密钥请求
- `ab_sr` 更新请求

处理器获取解密密钥时必须接收 `account_id`。`AbSrUpdater.update_ab_sr` 也必须接收 `account_id`，确保账号、User-Agent、Cookie 和出口代理保持一致。

## 16. 共享代理

多个账号可以填写同一个规范化代理地址。健康状态按代理地址共享。共享代理进入冷却后，所有绑定它的账号都不可路由，且都不能回退直连。

解除一个账号的绑定不能影响仍在使用该代理的其他账号。

## 17. 数据库与配置迁移

新增幂等脚本：

```text
baidu-index-hunter-backend/scripts/migrate_account_proxy_bindings.py
```

脚本使用 `CREATE TABLE IF NOT EXISTS`，并检查表和唯一索引。同时更新全量初始化文件 `scripts/BaiduIndexHunter.sql`。

旧内存绑定无法在重启后准确还原，因此不自动导入旧环境变量。启动时若检测到旧代理配置，只记录脱敏警告，提示用户到 Cookie 管理页面重新绑定。

新功能稳定后移除：

- 旧代理池解析
- 自动分配和补绑
- `SPIDER_PROXY_BIND_SIZE`
- 设置页中的旧代理项
- `.env.example` 中的旧绑定配置

## 18. 实施顺序

### 阶段一：数据层

新增模型、仓储和迁移脚本。验证新增、覆盖、删除和账号唯一约束。

### 阶段二：代理核心

先用测试定义地址校验、脱敏、缓存、失败计数、冷却和失败关闭，再实现 `AccountProxyManager` 与 `AccountRequestClient`。

核心断言是：已绑定代理发生故障时，`requests` 不能收到一次无代理的重试。

### 阶段三：接口

实现列表扩展、保存、解除和测试接口，并补充请求模型、响应模型、错误码和 Swagger。

### 阶段四：运行链路

逐一接入全部身份相关请求，传递缺失的 `account_id`，并拆分代理异常和 Cookie 状态归因。

### 阶段五：页面

增加代理列、绑定对话框、测试、更换、解除、状态展示和全部现有语言的文案。

### 阶段六：旧逻辑清理

删除旧动态代理池和设置项，更新配置示例与使用文档，执行完整回归。

## 19. 自动化测试

最低覆盖：

1. 未绑定账号允许直连。
2. 已绑定账号注入固定代理。
3. 已绑定代理失败时禁止直连。
4. 连续失败三次进入冷却。
5. 冷却账号不会被选中。
6. 代理异常不会封禁 Cookie。
7. `10000` 正确使 Cookie 失效。
8. `10018` 在绑定场景归因代理。
9. 修改账号同步迁移绑定。
10. 删除账号同步删除绑定。
11. 列表批量返回绑定状态。
12. 接口响应不包含代理密码。
13. 日志不包含代理密码。
14. 测试候选代理不覆盖旧绑定。
15. 解除绑定后允许直连。
16. 解密密钥请求使用账号代理。
17. Cookie 检测使用账号代理。
18. `ab_sr` 更新使用账号代理。
19. 同一代理被多个账号复用时共享冷却。
20. 解除一个共享账号不影响其他账号。

## 20. 人工验收

准备账号 A 和账号 B：账号 A 绑定正常代理，账号 B 不绑定。

依次确认：

1. A 的身份相关请求都经过固定代理。
2. B 的请求使用本机网络。
3. 服务重启后 A 的绑定仍然存在。
4. 更换 A 的代理后立即生效。
5. 断开 A 的代理后，A 不出现任何直连请求。
6. A 的 Cookie 不因代理故障被封禁。
7. B 仍可正常执行任务。
8. 主动解除 A 的绑定后，A 才恢复直连。

## 21. 完成标准

功能完成必须同时满足：

- 绑定只需在 Cookie 页面操作。
- 绑定关系持久保存。
- 页面保存后立即生效。
- 账号固定使用其绑定代理。
- 代理故障时绝不回退直连。
- 代理故障不误伤 Cookie。
- 全部身份相关请求走统一入口。
- 旧动态代理池退出运行链路。
