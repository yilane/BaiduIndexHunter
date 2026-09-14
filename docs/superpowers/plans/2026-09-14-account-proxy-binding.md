# 账号代理绑定 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 用户在 Cookie 管理页面为账号绑定一个固定代理，绑定持久化到 MySQL，所有携带账号身份的百度请求统一走该出口，代理故障时严格失败关闭（绝不直连、不误封 Cookie）。

**Architecture:** 新增独立表 `account_proxy_bindings`（account_id 唯一）存储绑定；`AccountProxyManager` 维护绑定缓存与按代理地址共享的健康状态（连续失败 3 次冷却 10 分钟）；`AccountRequestClient` 作为所有账号身份请求的唯一出口，负责注入代理与成败上报；旧动态代理池 `ProxyManager` 最终删除。前端在 Cookie 管理表加"绑定代理"列 + 绑定/测试/解除对话框。

**Tech Stack:** 后端 Flask + SQLModel + MySQL + Redis + requests；测试 pytest（unittest 风格）；前端 Vue3 + Element Plus + vue-i18n（9 个语言文件）+ 新增 `@iconify/vue`。

**Spec:** `docs/superpowers/specs/2026-09-14-account-proxy-binding-design.md`（本计划所有规则编号均指向该文档章节）

## Global Constraints

- 后端根目录 `baidu-index-hunter-backend/`，测试命令统一为 `venv/Scripts/python -m pytest <文件> -v`（Git Bash 下同样适用）。
- 前端根目录 `baidu-index-hunter-frontend/`，包管理用 npm（start.sh 使用 `npm install` / `npm run dev`）。
- 每个账号最多绑定 1 个代理；同一代理可被多账号复用；更换直接覆盖；解除后恢复直连（spec §4.1）。
- 已绑定账号代理不可用时：不直连、不换代理、不解绑、不封 Cookie、只跳过（spec §4.2）。
- 连续连接失败 3 次进入冷却，冷却固定 10 分钟，按规范化代理地址共享；成功一次即清零计数（spec §4.3）。
- 代理协议白名单：`http` / `https` / `socks5` / `socks5h`；省略协议补 `http://`；`socks5://` 规范化为 `socks5h://`；主机与端口必填、端口 1-65535、总长 ≤1024、无路径/查询/锚点（spec §7）。
- 代理密码只允许出现在保存/测试请求体、数据库、实际代理请求中；列表、日志、错误信息、接口响应一律经统一脱敏函数（spec §14）。
- `status` 字段只允许 `unbound` / `active` / `cooling_down`（spec §13.1）。
- 代理测试目标固定 `https://index.baidu.com/`，不依赖第三方 IP 服务（spec §13.4）。
- HTTP 响应（含非 2xx）代表代理连接成功，不算代理故障（spec §11.5）；百度状态 10000/10001 不计代理失败（spec §11.1/11.2）；10018 已绑定账号归因代理、不动 Cookie（spec §11.3）。
- 前端新图标只用 Iconify：`mdi:lan-connect`、`mdi:swap-horizontal`、`mdi:connection`、`mdi:link-off`，不新增 Element Plus 图标（spec §12）。
- 每个任务结束都要运行该任务的测试并提交 commit（TDD：先写测试→确认失败→实现→确认通过→提交）。

---

### Task 1: 代理地址工具（校验 / 规范化 / 脱敏）

**Files:**
- Create: `baidu-index-hunter-backend/src/utils/proxy_url.py`
- Test: `baidu-index-hunter-backend/tests/test_proxy_url.py`

**Interfaces:**
- Consumes: 无（纯函数，无依赖）
- Produces（后续任务全部依赖，签名固定）:
  - `ALLOWED_SCHEMES: set`、`MAX_PROXY_URL_LENGTH = 1024`
  - `class ProxyUrlError(ValueError)` —— message 为可直接返回给用户的中文原因
  - `normalize_proxy_url(raw: str) -> str`
  - `validate_proxy_url(raw: str) -> str`（返回规范化地址；非法抛 `ProxyUrlError`）
  - `mask_proxy_url(proxy_url: str) -> str`（密码替换为 `******`）
  - `redact_proxy_secret(text: str, proxy_url: str) -> str`（从错误文本中抹掉密码）

- [ ] **Step 1: 写失败测试**

创建 `tests/test_proxy_url.py`：

```python
"""代理地址工具单元测试（设计文档 §7 / §14）"""
import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import unittest
from src.utils.proxy_url import (
    normalize_proxy_url, validate_proxy_url, mask_proxy_url,
    redact_proxy_secret, ProxyUrlError,
)


class TestNormalize(unittest.TestCase):
    def test_omitted_scheme_defaults_to_http(self):
        self.assertEqual(normalize_proxy_url('1.2.3.4:8080'), 'http://1.2.3.4:8080')

    def test_socks5_upgrades_to_socks5h(self):
        self.assertEqual(
            normalize_proxy_url('socks5://1.2.3.4:1080'),
            'socks5h://1.2.3.4:1080')

    def test_keeps_auth(self):
        self.assertEqual(
            normalize_proxy_url('http://tom:pass@1.2.3.4:8080'),
            'http://tom:pass@1.2.3.4:8080')

    def test_strips_whitespace(self):
        self.assertEqual(normalize_proxy_url('  1.2.3.4:8080 \n'), 'http://1.2.3.4:8080')


class TestValidate(unittest.TestCase):
    def test_valid_urls(self):
        for url in (
            'http://1.2.3.4:8080',
            'http://user:pass@1.2.3.4:8080',
            'socks5://1.2.3.4:1080',
            'socks5://user:pass@1.2.3.4:1080',
            'https://proxy.example.com:3128',
            'socks5h://1.2.3.4:1080',
        ):
            self.assertTrue(validate_proxy_url(url), url)

    def test_socks5_normalized_to_socks5h(self):
        self.assertEqual(
            validate_proxy_url('socks5://1.2.3.4:1080'),
            'socks5h://1.2.3.4:1080')

    def test_reject_empty(self):
        with self.assertRaises(ProxyUrlError):
            validate_proxy_url('   ')

    def test_reject_multiple_addresses(self):
        with self.assertRaises(ProxyUrlError):
            validate_proxy_url('http://1.2.3.4:8080,http://5.6.7.8:8080')

    def test_reject_bad_scheme(self):
        with self.assertRaises(ProxyUrlError):
            validate_proxy_url('ftp://1.2.3.4:8080')

    def test_reject_missing_port(self):
        with self.assertRaises(ProxyUrlError):
            validate_proxy_url('http://1.2.3.4')

    def test_reject_missing_host(self):
        with self.assertRaises(ProxyUrlError):
            validate_proxy_url('http://:8080')

    def test_reject_port_out_of_range(self):
        with self.assertRaises(ProxyUrlError):
            validate_proxy_url('http://1.2.3.4:0')
        with self.assertRaises(ProxyUrlError):
            validate_proxy_url('http://1.2.3.4:70000')

    def test_reject_non_numeric_port(self):
        with self.assertRaises(ProxyUrlError):
            validate_proxy_url('http://1.2.3.4:abc')

    def test_reject_path_query_fragment(self):
        for url in ('http://1.2.3.4:8080/path', 'http://1.2.3.4:8080?q=1', 'http://1.2.3.4:8080#f'):
            with self.assertRaises(ProxyUrlError):
                validate_proxy_url(url)

    def test_reject_too_long(self):
        with self.assertRaises(ProxyUrlError):
            validate_proxy_url('http://' + 'a' * 1100 + '.com:8080')


class TestMask(unittest.TestCase):
    def test_mask_password(self):
        self.assertEqual(
            mask_proxy_url('http://tom:secret@1.2.3.4:8080'),
            'http://tom:******@1.2.3.4:8080')

    def test_no_password_unchanged(self):
        self.assertEqual(mask_proxy_url('http://1.2.3.4:8080'), 'http://1.2.3.4:8080')

    def test_socks5h(self):
        self.assertEqual(
            mask_proxy_url('socks5h://u:p@1.2.3.4:1080'),
            'socks5h://u:******@1.2.3.4:1080')

    def test_empty(self):
        self.assertEqual(mask_proxy_url(''), '')


class TestRedact(unittest.TestCase):
    def test_redact_removes_password(self):
        out = redact_proxy_secret('connect to socks5h://tom:secret@1.2.3.4:1080 failed', 'socks5h://tom:secret@1.2.3.4:1080')
        self.assertNotIn('secret', out)

    def test_noop_without_password(self):
        self.assertEqual(redact_proxy_secret('boom', 'http://1.2.3.4:8080'), 'boom')


if __name__ == '__main__':
    unittest.main()
```

- [ ] **Step 2: 运行确认失败**

Run: `cd baidu-index-hunter-backend && venv/Scripts/python -m pytest tests/test_proxy_url.py -v`
Expected: FAIL（`ModuleNotFoundError: src.utils.proxy_url`）

- [ ] **Step 3: 实现工具模块**

创建 `src/utils/proxy_url.py`：

```python
"""
代理地址工具：校验、规范化与脱敏。
列表/日志/错误信息统一使用本模块的脱敏函数，禁止各调用方自行处理（设计文档 §14）。
"""
from urllib.parse import urlsplit, urlunsplit

ALLOWED_SCHEMES = {'http', 'https', 'socks5', 'socks5h'}
MAX_PROXY_URL_LENGTH = 1024


class ProxyUrlError(ValueError):
    """代理地址不合法（message 为可直接返回给用户的原因）"""


def normalize_proxy_url(raw: str) -> str:
    """规范化：省略协议补 http://；socks5:// 升级为 socks5h://（DNS 经代理解析，避免本机 DNS 泄露）"""
    url = (raw or '').strip()
    if '://' not in url:
        url = f'http://{url}'
    scheme, rest = url.split('://', 1)
    if scheme == 'socks5':
        scheme = 'socks5h'
    return f'{scheme}://{rest}'


def validate_proxy_url(raw: str) -> str:
    """
    校验并返回规范化后的代理地址；不合法抛 ProxyUrlError。
    规则（设计文档 §7）：协议白名单、主机/端口必填、端口 1-65535、
    总长 <=1024、不含路径/查询/锚点、一次只允许一个地址。
    """
    if not raw or not raw.strip():
        raise ProxyUrlError('代理地址不能为空')
    url = raw.strip()
    if ',' in url or ' ' in url:
        raise ProxyUrlError('一次只能填写一个代理地址')
    if len(url) > MAX_PROXY_URL_LENGTH:
        raise ProxyUrlError('代理地址长度不能超过 1024 字符')

    url = normalize_proxy_url(url)
    parts = urlsplit(url)
    if parts.scheme not in ALLOWED_SCHEMES:
        raise ProxyUrlError(f'不支持的代理协议：{parts.scheme}（允许 http/https/socks5/socks5h）')
    if not parts.hostname:
        raise ProxyUrlError('代理地址缺少主机')
    try:
        port = parts.port
    except ValueError:
        raise ProxyUrlError('代理端口必须是数字')
    if port is None:
        raise ProxyUrlError('代理地址缺少端口')
    if not (1 <= port <= 65535):
        raise ProxyUrlError('代理端口必须在 1-65535 之间')
    if parts.path not in ('', '/') or parts.query or parts.fragment:
        raise ProxyUrlError('代理地址不能包含路径、查询参数或锚点')
    return url


def mask_proxy_url(proxy_url: str) -> str:
    """脱敏：密码替换为 ******；无密码时保持 scheme://host:port"""
    if not proxy_url:
        return ''
    parts = urlsplit(proxy_url)
    if not parts.password:
        return urlunsplit((parts.scheme, parts.netloc, '', '', ''))
    masked_netloc = f'{parts.username}:******@{parts.hostname}'
    if parts.port:
        masked_netloc += f':{parts.port}'
    return urlunsplit((parts.scheme, masked_netloc, '', '', ''))


def redact_proxy_secret(text: str, proxy_url: str) -> str:
    """从任意文本（如 requests 异常信息）中抹掉代理密码，防止凭据外泄"""
    if not text or not proxy_url:
        return text or ''
    parts = urlsplit(proxy_url)
    if parts.password:
        text = text.replace(parts.password, '******')
    return text
```

- [ ] **Step 4: 运行确认通过**

Run: `cd baidu-index-hunter-backend && venv/Scripts/python -m pytest tests/test_proxy_url.py -v`
Expected: PASS（全部用例）

- [ ] **Step 5: 提交**

```bash
cd baidu-index-hunter-backend
git add src/utils/proxy_url.py tests/test_proxy_url.py
git commit -m "feat: 代理地址校验/规范化/脱敏工具"
```

---

### Task 2: 数据模型 + 绑定仓储 + 迁移脚本 + 全量 SQL

**Files:**
- Create: `baidu-index-hunter-backend/src/data/models/account_proxy_binding.py`
- Create: `baidu-index-hunter-backend/src/data/repositories/proxy_binding_repository.py`
- Create: `baidu-index-hunter-backend/scripts/migrate_account_proxy_bindings.py`
- Create: `baidu-index-hunter-backend/tests/test_proxy_binding_repository.py`
- Modify: `baidu-index-hunter-backend/scripts/BaiduIndexHunter.sql`（新增表定义，放在 `cookies` 表之后）

**Interfaces:**
- Consumes: `BaseDataModel`（`src/data/models/base.py`）、`BaseRepository`、`session_scope`
- Produces:
  - `AccountProxyBindingModel`（字段：`id`, `account_id`, `proxy_url`, `create_time`, `update_time`）
  - 单例 `proxy_binding_repo`，方法：
    - `get_by_account(account_id: str) -> Optional[AccountProxyBindingModel]`
    - `get_by_accounts(account_ids: List[str]) -> Dict[str, AccountProxyBindingModel]`
    - `upsert(account_id: str, proxy_url: str) -> AccountProxyBindingModel`
    - `delete(account_id: str) -> int`（返回删除行数，0 表示本就未绑定）
    - `get_account_ids_by_proxy(proxy_url: str) -> List[str]`（共享健康状态清理用，spec §13.3）
  - `scripts/migrate_account_proxy_bindings.py` 的 `migrate()`（幂等）

- [ ] **Step 1: 写失败测试**

创建 `tests/test_proxy_binding_repository.py`（用 SQLite 内存库替换 `session_scope`，无需 MySQL）：

```python
"""ProxyBindingRepository 单元测试：新增、覆盖、删除、唯一约束语义（设计文档 阶段一）"""
import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import unittest
from contextlib import contextmanager

from sqlmodel import SQLModel, Session
from sqlalchemy import create_engine

from src.data.models.account_proxy_binding import AccountProxyBindingModel
import src.data.repositories.proxy_binding_repository as repo_mod


def make_repo():
    engine = create_engine('sqlite:///:memory:')
    SQLModel.metadata.create_all(engine, tables=[AccountProxyBindingModel.__table__])

    @contextmanager
    def fake_scope():
        with Session(engine) as session:
            yield session

    # 仓储方法在调用时从模块全局解析 session_scope，直接替换即可
    repo_mod.session_scope = fake_scope
    return repo_mod.ProxyBindingRepository()


class TestProxyBindingRepository(unittest.TestCase):
    def setUp(self):
        self.repo = make_repo()

    def test_upsert_then_get(self):
        model = self.repo.upsert('acc1', 'http://1.2.3.4:8080')
        self.assertIsNotNone(model.id)
        row = self.repo.get_by_account('acc1')
        self.assertEqual(row.proxy_url, 'http://1.2.3.4:8080')

    def test_upsert_overwrites_same_account(self):
        self.repo.upsert('acc1', 'http://1.2.3.4:8080')
        self.repo.upsert('acc1', 'socks5h://1.2.3.4:1080')
        row = self.repo.get_by_account('acc1')
        self.assertEqual(row.proxy_url, 'socks5h://1.2.3.4:1080')
        # 覆盖不产生第二行（一账号一绑定）
        bindings = self.repo.get_by_accounts(['acc1'])
        self.assertEqual(list(bindings.keys()), ['acc1'])

    def test_get_by_accounts_batch(self):
        self.repo.upsert('acc1', 'http://1.2.3.4:8080')
        self.repo.upsert('acc2', 'http://5.6.7.8:8080')
        result = self.repo.get_by_accounts(['acc1', 'acc2', 'acc3'])
        self.assertEqual(set(result.keys()), {'acc1', 'acc2'})
        self.assertEqual(result['acc2'].proxy_url, 'http://5.6.7.8:8080')

    def test_get_by_accounts_empty_list(self):
        self.assertEqual(self.repo.get_by_accounts([]), {})

    def test_delete_returns_rowcount_and_idempotent(self):
        self.repo.upsert('acc1', 'http://1.2.3.4:8080')
        self.assertEqual(self.repo.delete('acc1'), 1)
        self.assertIsNone(self.repo.get_by_account('acc1'))
        self.assertEqual(self.repo.delete('acc1'), 0)  # 幂等

    def test_same_proxy_reusable_by_multiple_accounts(self):
        self.repo.upsert('acc1', 'http://1.2.3.4:8080')
        self.repo.upsert('acc2', 'http://1.2.3.4:8080')
        self.assertEqual(
            sorted(self.repo.get_account_ids_by_proxy('http://1.2.3.4:8080')),
            ['acc1', 'acc2'])

    def test_get_account_ids_by_proxy_no_match(self):
        self.assertEqual(self.repo.get_account_ids_by_proxy('http://9.9.9.9:1'), [])


if __name__ == '__main__':
    unittest.main()
```

- [ ] **Step 2: 运行确认失败**

Run: `cd baidu-index-hunter-backend && venv/Scripts/python -m pytest tests/test_proxy_binding_repository.py -v`
Expected: FAIL（`No module named ...account_proxy_binding`）

- [ ] **Step 3: 实现模型与仓储**

创建 `src/data/models/account_proxy_binding.py`：

```python
"""
账号代理绑定数据模型（设计文档 §6）
"""
from datetime import datetime
from typing import Optional
from sqlmodel import Field
from src.data.models.base import BaseDataModel


class AccountProxyBindingModel(BaseDataModel, table=True):
    """对应数据库中的 account_proxy_bindings 表（一个账号最多一条绑定）"""
    __tablename__ = "account_proxy_bindings"

    id: Optional[int] = Field(default=None, primary_key=True, description="自增ID")
    account_id: str = Field(..., max_length=50, description="账号ID")
    proxy_url: str = Field(..., max_length=1024, description="规范化后的完整代理地址")
    create_time: Optional[datetime] = Field(None, description="创建时间")
    update_time: Optional[datetime] = Field(None, description="更新时间")
```

创建 `src/data/repositories/proxy_binding_repository.py`：

```python
"""
账号代理绑定仓储（设计文档 §8.1）
"""
from typing import Dict, List, Optional
from sqlmodel import select, col, delete

from src.data.database import session_scope
from src.data.models.account_proxy_binding import AccountProxyBindingModel
from src.data.repositories.base_repository import BaseRepository


class ProxyBindingRepository(BaseRepository[AccountProxyBindingModel]):
    def __init__(self):
        super().__init__(AccountProxyBindingModel)

    def get_by_account(self, account_id: str) -> Optional[AccountProxyBindingModel]:
        """获取单个账号的绑定"""
        with session_scope() as session:
            statement = select(AccountProxyBindingModel).where(
                AccountProxyBindingModel.account_id == account_id)
            return session.exec(statement).first()

    def get_by_accounts(self, account_ids: List[str]) -> Dict[str, AccountProxyBindingModel]:
        """批量获取绑定（列表页必须使用，禁止逐账号 N+1 查询，设计文档 §8.1）"""
        if not account_ids:
            return {}
        with session_scope() as session:
            statement = select(AccountProxyBindingModel).where(
                col(AccountProxyBindingModel.account_id).in_(account_ids))
            rows = session.exec(statement).all()
            return {r.account_id: AccountProxyBindingModel.model_validate(r) for r in rows}

    def upsert(self, account_id: str, proxy_url: str) -> AccountProxyBindingModel:
        """新增或覆盖绑定；account_id 唯一键在数据库层兜底"""
        with session_scope() as session:
            existing = session.exec(select(AccountProxyBindingModel).where(
                AccountProxyBindingModel.account_id == account_id)).first()
            if existing:
                existing.proxy_url = proxy_url
                model = existing
            else:
                model = AccountProxyBindingModel(account_id=account_id, proxy_url=proxy_url)
                session.add(model)
            session.commit()
            session.refresh(model)
            return AccountProxyBindingModel.model_validate(model)

    def delete(self, account_id: str) -> int:
        """删除绑定，返回删除行数（0 表示本就未绑定，接口幂等）"""
        with session_scope() as session:
            result = session.exec(delete(AccountProxyBindingModel).where(
                AccountProxyBindingModel.account_id == account_id))
            session.commit()
            return result.rowcount

    def get_account_ids_by_proxy(self, proxy_url: str) -> List[str]:
        """查询仍引用该代理地址的全部账号（解除绑定时判断是否清除共享健康状态，设计文档 §13.3/§16）"""
        with session_scope() as session:
            statement = select(AccountProxyBindingModel.account_id).where(
                AccountProxyBindingModel.proxy_url == proxy_url)
            return list(session.exec(statement).all())


# 全局单例
proxy_binding_repo = ProxyBindingRepository()
```

- [ ] **Step 4: 运行确认通过**

Run: `cd baidu-index-hunter-backend && venv/Scripts/python -m pytest tests/test_proxy_binding_repository.py -v`
Expected: PASS

- [ ] **Step 5: 编写幂等迁移脚本**

创建 `scripts/migrate_account_proxy_bindings.py`：

```python
"""
幂等迁移脚本：创建 account_proxy_bindings 表并校验唯一索引（设计文档 §17）
用法: venv/Scripts/python scripts/migrate_account_proxy_bindings.py
"""
import os
import sys

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text
from src.data.database import session_scope
from src.core.logger import log

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS `account_proxy_bindings` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `account_id` varchar(50) NOT NULL,
  `proxy_url` varchar(1024) NOT NULL,
  `create_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `update_time` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_account_proxy_account_id` (`account_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
"""


def migrate() -> None:
    with session_scope() as session:
        session.exec(text(CREATE_TABLE_SQL))
        session.commit()

        table_ok = session.exec(text(
            "SELECT COUNT(*) FROM information_schema.tables "
            "WHERE table_schema = DATABASE() AND table_name = 'account_proxy_bindings'"
        )).one()
        index_ok = session.exec(text(
            "SELECT COUNT(*) FROM information_schema.statistics "
            "WHERE table_schema = DATABASE() "
            "  AND table_name = 'account_proxy_bindings' "
            "  AND index_name = 'uk_account_proxy_account_id'"
        )).one()
        if not table_ok or not index_ok:
            raise RuntimeError("account_proxy_bindings 表或唯一索引 uk_account_proxy_account_id 校验失败")
    log.info("迁移完成：account_proxy_bindings 表与唯一索引均已就绪")


if __name__ == '__main__':
    migrate()
```

- [ ] **Step 6: 更新全量初始化 SQL**

在 `scripts/BaiduIndexHunter.sql` 中 `cookies` 表的 `CREATE TABLE` 语句块之后，插入与上面 `CREATE_TABLE_SQL` 完全一致的表定义（不带 `IF NOT EXISTS`，与该文件其他表保持风格一致）。

- [ ] **Step 7: 对开发库执行迁移（人工验证）**

Run: `cd baidu-index-hunter-backend && venv/Scripts/python scripts/migrate_account_proxy_bindings.py`
Expected: 日志输出 `迁移完成：account_proxy_bindings 表与唯一索引均已就绪`；再次执行同样成功（幂等）。
（无 MySQL 环境时跳过本步，在 PR 描述中注明。）

- [ ] **Step 8: 提交**

```bash
cd baidu-index-hunter-backend
git add src/data/models/account_proxy_binding.py src/data/repositories/proxy_binding_repository.py scripts/migrate_account_proxy_bindings.py scripts/BaiduIndexHunter.sql tests/test_proxy_binding_repository.py
git commit -m "feat: account_proxy_bindings 表模型/仓储/迁移脚本"
```

---

### Task 3: AccountProxyManager（缓存 + 健康状态 + 异常）

**Files:**
- Create: `baidu-index-hunter-backend/src/services/account_proxy_manager.py`
- Test: `baidu-index-hunter-backend/tests/test_account_proxy_manager.py`

**Interfaces:**
- Consumes: `proxy_binding_repo`（Task 2）、`mask_proxy_url`（Task 1）
- Produces（Task 4/5/6/7/8/9 依赖，签名固定）:
  - `class BoundProxyUnavailableError(Exception)`、`class NoRoutableAccountError(Exception)`
  - 常量 `MAX_CONSECUTIVE_FAILURES = 3`、`COOLDOWN_SECONDS = 600`
  - 单例 `account_proxy_manager`，构造器支持依赖注入 `AccountProxyManager(repo=None)`：
    - `resolve(account_id: str) -> Optional[Dict[str, str]]` —— None=可直连；dict={'http':url,'https':url}；冷却中抛 `BoundProxyUnavailableError`
    - `bind(account_id: str, proxy_url: str) -> None`（upsert + 更新缓存）
    - `unbind(account_id: str) -> Optional[str]`（删除 + 更新缓存，返回被解除的代理地址）
    - `report_success(proxy_url: str)` / `report_failure(proxy_url: str)`
    - `report_failure_for_account(account_id: str)`（百度 10018 归因用，spec §11.3）
    - `get_status(account_id: str) -> Dict`、`binding_status(proxy_url: Optional[str]) -> Dict`、`can_route(account_id: str) -> bool`
    - `get_bound_proxy_url(account_id: str) -> Optional[str]`、`clear_health(proxy_url: str)`、`invalidate_account(account_id: str)`

- [ ] **Step 1: 写失败测试**

创建 `tests/test_account_proxy_manager.py`：

```python
"""AccountProxyManager 单元测试：缓存语义、失败计数、冷却共享、失败关闭（设计文档 §4/§8.2/§19）"""
import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import unittest
import time
from typing import Dict, List, Optional

from src.services.account_proxy_manager import (
    AccountProxyManager, BoundProxyUnavailableError,
    MAX_CONSECUTIVE_FAILURES, COOLDOWN_SECONDS,
)

PROXY = 'http://1.2.3.4:8080'


class FakeRepo:
    def __init__(self):
        self.store: Dict[str, str] = {}
        self.read_count = 0

    def get_by_account(self, account_id: str):
        self.read_count += 1
        return self.store.get(account_id)

    def upsert(self, account_id: str, proxy_url: str):
        self.store[account_id] = proxy_url
        return SimpleNamespace(proxy_url=proxy_url)

    def delete(self, account_id: str) -> int:
        return 1 if self.store.pop(account_id, None) else 0


class SimpleNamespace:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class TestResolveContract(unittest.TestCase):
    def setUp(self):
        self.repo = FakeRepo()
        self.mgr = AccountProxyManager(repo=self.repo)

    def test_unbound_returns_none_direct_allowed(self):
        self.assertIsNone(self.mgr.resolve('acc1'))

    def test_bound_returns_requests_proxies_dict(self):
        self.mgr.bind('acc1', PROXY)
        self.assertEqual(self.mgr.resolve('acc1'), {'http': PROXY, 'https': PROXY})

    def test_cache_distinguishes_not_loaded_and_unbound(self):
        self.mgr.bind('acc1', PROXY)
        self.mgr.resolve('acc1')
        reads_after_bind = self.repo.read_count
        self.mgr.resolve('acc1')
        # bind 后缓存命中，不再查库
        self.assertEqual(self.repo.read_count, reads_after_bind)

    def test_unbound_cached_no_repeat_db_read(self):
        self.mgr.resolve('ghost')
        reads = self.repo.read_count
        self.mgr.resolve('ghost')
        self.assertEqual(self.repo.read_count, reads)  # "确认未绑定"被缓存

    def test_unbind_restores_direct(self):
        self.mgr.bind('acc1', PROXY)
        self.assertEqual(self.mgr.unbind('acc1'), PROXY)
        self.assertIsNone(self.mgr.resolve('acc1'))

    def test_invalidate_account_forces_reload(self):
        self.mgr.bind('acc1', PROXY)
        self.mgr.invalidate_account('acc1')
        self.repo.store['acc1'] = 'http://5.6.7.8:8080'  # 外部改动（如改名/直接改库）
        self.assertEqual(self.mgr.resolve('acc1')['http'], 'http://5.6.7.8:8080')


class TestCooldown(unittest.TestCase):
    def setUp(self):
        self.repo = FakeRepo()
        self.mgr = AccountProxyManager(repo=self.repo)

    def test_three_consecutive_failures_trigger_cooldown(self):
        self.mgr.bind('acc1', PROXY)
        for _ in range(MAX_CONSECUTIVE_FAILURES):
            self.mgr.report_failure(PROXY)
        with self.assertRaises(BoundProxyUnavailableError):
            self.mgr.resolve('acc1')

    def test_success_resets_failure_count(self):
        self.mgr.bind('acc1', PROXY)
        self.mgr.report_failure(PROXY)
        self.mgr.report_failure(PROXY)
        self.mgr.report_success(PROXY)  # 归零
        self.mgr.report_failure(PROXY)
        self.mgr.report_failure(PROXY)
        # 只累计 2 次，不应冷却
        self.assertEqual(self.mgr.resolve('acc1')['http'], PROXY)

    def test_cooldown_expires_after_600s(self):
        self.mgr.bind('acc1', PROXY)
        for _ in range(MAX_CONSECUTIVE_FAILURES):
            self.mgr.report_failure(PROXY)
        with self.assertRaises(BoundProxyUnavailableError):
            self.mgr.resolve('acc1')
        # 直接把冷却截止时间改为过去，模拟 10 分钟后
        self.mgr._cooldown_until[PROXY] = time.time() - 1
        self.assertEqual(self.mgr.resolve('acc1')['http'], PROXY)

    def test_cooldown_shared_by_normalized_url_across_accounts(self):
        self.mgr.bind('acc1', PROXY)
        self.mgr.bind('acc2', PROXY)  # 同一代理被复用（设计文档 §16）
        for _ in range(MAX_CONSECUTIVE_FAILURES):
            self.mgr.report_failure(PROXY)
        with self.assertRaises(BoundProxyUnavailableError):
            self.mgr.resolve('acc1')
        with self.assertRaises(BoundProxyUnavailableError):
            self.mgr.resolve('acc2')

    def test_clear_health_ends_cooldown(self):
        self.mgr.bind('acc1', PROXY)
        for _ in range(MAX_CONSECUTIVE_FAILURES):
            self.mgr.report_failure(PROXY)
        self.mgr.clear_health(PROXY)
        self.assertEqual(self.mgr.resolve('acc1')['http'], PROXY)

    def test_can_route_false_while_cooling_true_otherwise(self):
        self.assertTrue(self.mgr.can_route('acc1'))  # 未绑定可路由
        self.mgr.bind('acc1', PROXY)
        self.assertTrue(self.mgr.can_route('acc1'))
        for _ in range(MAX_CONSECUTIVE_FAILURES):
            self.mgr.report_failure(PROXY)
        self.assertFalse(self.mgr.can_route('acc1'))

    def test_report_failure_for_account_uses_bound_url(self):
        self.mgr.bind('acc1', PROXY)
        for _ in range(MAX_CONSECUTIVE_FAILURES):
            self.mgr.report_failure_for_account('acc1')
        self.assertFalse(self.mgr.can_route('acc1'))


class TestStatus(unittest.TestCase):
    def setUp(self):
        self.repo = FakeRepo()
        self.mgr = AccountProxyManager(repo=self.repo)

    def test_status_unbound(self):
        self.assertEqual(
            self.mgr.binding_status(None),
            {'is_bound': False, 'display_url': None, 'scheme': None,
             'status': 'unbound', 'cooldown_until': None})

    def test_status_active_masks_password(self):
        self.mgr.bind('acc1', 'http://tom:secret@1.2.3.4:8080')
        status = self.mgr.get_status('acc1')
        self.assertTrue(status['is_bound'])
        self.assertEqual(status['display_url'], 'http://tom:******@1.2.3.4:8080')
        self.assertEqual(status['scheme'], 'http')
        self.assertEqual(status['status'], 'active')
        self.assertIsNone(status['cooldown_until'])

    def test_status_cooling_down(self):
        self.mgr.bind('acc1', PROXY)
        for _ in range(MAX_CONSECUTIVE_FAILURES):
            self.mgr.report_failure(PROXY)
        status = self.mgr.get_status('acc1')
        self.assertEqual(status['status'], 'cooling_down')
        self.assertIsNotNone(status['cooldown_until'])


if __name__ == '__main__':
    unittest.main()
```

- [ ] **Step 2: 运行确认失败**

Run: `cd baidu-index-hunter-backend && venv/Scripts/python -m pytest tests/test_account_proxy_manager.py -v`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现 AccountProxyManager**

创建 `src/services/account_proxy_manager.py`：

```python
"""
账号代理绑定管理器：绑定缓存 + 代理健康状态（设计文档 §4/§8.2）

规则：
- 已绑定账号只能使用绑定代理；代理冷却中抛 BoundProxyUnavailableError，绝不回退直连（§4.2）
- 连续连接失败 3 次进入 10 分钟冷却；冷却按规范化代理地址共享（§4.3/§16）
- 正常完成一次代理连接后失败计数归零
- 缓存以数据库为最终数据源，区分"尚未加载"与"确认未绑定"（§8.2）
"""
import threading
import time
from datetime import datetime
from typing import Dict, List, Optional, Set
from urllib.parse import urlsplit

from src.core.logger import log
from src.data.repositories.proxy_binding_repository import proxy_binding_repo
from src.utils.proxy_url import mask_proxy_url

# 固定阈值：首期不做可配置（设计文档 §3 非目标）
MAX_CONSECUTIVE_FAILURES = 3
COOLDOWN_SECONDS = 600


class BoundProxyUnavailableError(Exception):
    """账号已绑定代理，但该代理当前处于冷却期（线路不可用，禁止直连）"""


class NoRoutableAccountError(Exception):
    """所有可用 Cookie 都因 Cookie 状态或代理冷却而无法参与任务（设计文档 §9/§10）"""


class AccountProxyManager:
    def __init__(self, repo=None):
        self._repo = repo or proxy_binding_repo
        self._lock = threading.RLock()
        self._binding_cache: Dict[str, Optional[str]] = {}  # account_id -> proxy_url（None=确认未绑定）
        self._loaded: Set[str] = set()                       # 已从数据库加载过的账号
        self._fail_count: Dict[str, int] = {}                # proxy_url -> 连续失败次数
        self._cooldown_until: Dict[str, float] = {}          # proxy_url -> 冷却截止时间戳

    # ---------- 绑定关系 ----------

    def _load(self, account_id: str) -> Optional[str]:
        if account_id not in self._loaded:
            row = self._repo.get_by_account(account_id)
            self._binding_cache[account_id] = row.proxy_url if row else None
            self._loaded.add(account_id)
        return self._binding_cache[account_id]

    def resolve(self, account_id: str) -> Optional[Dict[str, str]]:
        """
        未绑定 -> None（调用方可直连）；已绑定且可用 -> requests proxies dict；
        已绑定但冷却 -> 抛 BoundProxyUnavailableError（设计文档 §8.2 resolve 合同）。
        """
        with self._lock:
            proxy_url = self._load(account_id)
            if proxy_url is None:
                return None
            if self._cooldown_until.get(proxy_url, 0) > time.time():
                raise BoundProxyUnavailableError(
                    f"账号 {account_id} 绑定的代理 {mask_proxy_url(proxy_url)} 处于冷却期，已跳过（禁止直连）")
            return {'http': proxy_url, 'https': proxy_url}

    def bind(self, account_id: str, proxy_url: str) -> None:
        """保存绑定（DB upsert）成功后立即更新本进程缓存"""
        self._repo.upsert(account_id, proxy_url)
        with self._lock:
            self._binding_cache[account_id] = proxy_url
            self._loaded.add(account_id)
        log.info(f"账号 {account_id} 已绑定代理 {mask_proxy_url(proxy_url)}")

    def unbind(self, account_id: str) -> Optional[str]:
        """删除绑定并更新缓存；返回被解除的代理地址（本就未绑定返回 None）"""
        url = self._load(account_id)
        self._repo.delete(account_id)
        with self._lock:
            self._binding_cache[account_id] = None
            self._loaded.add(account_id)
        if url:
            log.info(f"账号 {account_id} 已解除代理绑定 {mask_proxy_url(url)}")
        return url

    def invalidate_account(self, account_id: str) -> None:
        """丢弃账号缓存（账号删除/改名后由生命周期模块在事务提交后调用）"""
        with self._lock:
            self._binding_cache.pop(account_id, None)
            self._loaded.discard(account_id)

    def get_bound_proxy_url(self, account_id: str) -> Optional[str]:
        """查询绑定地址，不触发冷却检查；未绑定返回 None"""
        with self._lock:
            return self._load(account_id)

    # ---------- 健康状态（按规范化代理地址共享，设计文档 §16） ----------

    def report_success(self, proxy_url: str) -> None:
        with self._lock:
            self._fail_count[proxy_url] = 0

    def report_failure(self, proxy_url: str) -> None:
        with self._lock:
            count = self._fail_count.get(proxy_url, 0) + 1
            self._fail_count[proxy_url] = count
            if count >= MAX_CONSECUTIVE_FAILURES:
                self._cooldown_until[proxy_url] = time.time() + COOLDOWN_SECONDS
                self._fail_count[proxy_url] = 0
                log.warning(
                    f"代理 {mask_proxy_url(proxy_url)} 连续失败 {count} 次，"
                    f"进入 {COOLDOWN_SECONDS // 60} 分钟冷却（绑定它的账号将被暂时跳过，禁止直连）")

    def report_failure_for_account(self, account_id: str) -> None:
        """按账号上报失败（百度 10018 业务层归因代理时使用，设计文档 §11.3）"""
        proxy_url = self.get_bound_proxy_url(account_id)
        if proxy_url:
            self.report_failure(proxy_url)

    def clear_health(self, proxy_url: str) -> None:
        """清除共享健康状态（仅当该代理不再被任何账号引用时由调用方执行，设计文档 §13.3）"""
        with self._lock:
            self._fail_count.pop(proxy_url, None)
            self._cooldown_until.pop(proxy_url, None)

    # ---------- 状态输出（列表/诊断，设计文档 §13.1） ----------

    def can_route(self, account_id: str) -> bool:
        """账号可否参与任务：未绑定，或绑定代理不在冷却期（设计文档 §10）"""
        with self._lock:
            proxy_url = self._load(account_id)
            if proxy_url is None:
                return True
            return self._cooldown_until.get(proxy_url, 0) <= time.time()

    def binding_status(self, proxy_url: Optional[str]) -> Dict:
        """把绑定地址转换为 proxy_binding 结构；status 只允许 unbound/active/cooling_down"""
        with self._lock:
            if not proxy_url:
                return {'is_bound': False, 'display_url': None, 'scheme': None,
                        'status': 'unbound', 'cooldown_until': None}
            cooling_until = self._cooldown_until.get(proxy_url, 0)
            if cooling_until > time.time():
                status = 'cooling_down'
                until = datetime.fromtimestamp(cooling_until).strftime('%Y-%m-%d %H:%M:%S')
            else:
                status, until = 'active', None
            return {'is_bound': True, 'display_url': mask_proxy_url(proxy_url),
                    'scheme': urlsplit(proxy_url).scheme, 'status': status,
                    'cooldown_until': until}

    def get_status(self, account_id: str) -> Dict:
        return self.binding_status(self.get_bound_proxy_url(account_id))


# 全局单例
account_proxy_manager = AccountProxyManager()
```

- [ ] **Step 4: 运行确认通过**

Run: `cd baidu-index-hunter-backend && venv/Scripts/python -m pytest tests/test_account_proxy_manager.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
cd baidu-index-hunter-backend
git add src/services/account_proxy_manager.py tests/test_account_proxy_manager.py
git commit -m "feat: AccountProxyManager 绑定缓存与共享健康状态"
```

---

### Task 4: AccountRequestClient（统一请求入口 / 失败关闭）

**Files:**
- Create: `baidu-index-hunter-backend/src/services/account_request_client.py`
- Test: `baidu-index-hunter-backend/tests/test_account_request_client.py`

**Interfaces:**
- Consumes: `account_proxy_manager.resolve/report_success/report_failure`（Task 3）
- Produces（Task 7/8 全部请求方依赖）:
  - `PROXY_CONNECTION_ERRORS = (ProxyError, ConnectTimeout, ConnectionError)`（spec §11.4）
  - 单例 `account_request_client`，支持 `AccountRequestClient(manager=None)` 注入：
    - `request(account_id: str, method: str, url: str, **kwargs) -> requests.Response`
    - `get(account_id, url, **kwargs)` / `post(account_id, url, **kwargs)` 快捷方法

- [ ] **Step 1: 写失败测试（核心断言：绑定代理故障时 requests 收不到一次无代理的调用）**

创建 `tests/test_account_request_client.py`：

```python
"""AccountRequestClient 单元测试：代理注入、成败上报、失败关闭（设计文档 §8.3/§11/§19-1/2/3）"""
import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import unittest
from unittest.mock import MagicMock, patch, call

import requests

import src.services.account_request_client as client_mod
from src.services.account_request_client import AccountRequestClient

PROXY = 'http://1.2.3.4:8080'


class TestAccountRequestClient(unittest.TestCase):
    def setUp(self):
        self.manager = MagicMock()
        self.client = AccountRequestClient(manager=self.manager)

    def test_unbound_account_requests_without_proxies(self):
        self.manager.resolve.return_value = None
        with patch.object(client_mod.requests, 'request') as req:
            self.client.request('acc1', 'GET', 'https://index.baidu.com/api/x', timeout=10)
        req.assert_called_once_with('GET', 'https://index.baidu.com/api/x', proxies=None, timeout=10)
        self.manager.report_success.assert_not_called()
        self.manager.report_failure.assert_not_called()

    def test_bound_account_gets_fixed_proxies(self):
        self.manager.resolve.return_value = {'http': PROXY, 'https': PROXY}
        with patch.object(client_mod.requests, 'request') as req:
            self.client.request('acc1', 'GET', 'https://index.baidu.com/api/x', timeout=10)
        req.assert_called_once_with('GET', 'https://index.baidu.com/api/x',
                                    proxies={'http': PROXY, 'https': PROXY}, timeout=10)

    def test_caller_supplied_proxies_are_ignored(self):
        self.manager.resolve.return_value = None
        with patch.object(client_mod.requests, 'request') as req:
            self.client.request('acc1', 'GET', 'url', proxies={'http': 'http://evil:1'})
        self.assertIsNone(req.call_args.kwargs['proxies'])

    def test_proxy_connection_error_reports_failure_and_reraises(self):
        self.manager.resolve.return_value = {'http': PROXY, 'https': PROXY}
        with patch.object(client_mod.requests, 'request',
                          side_effect=requests.exceptions.ProxyError('boom')):
            with self.assertRaises(requests.exceptions.ProxyError):
                self.client.request('acc1', 'GET', 'url', timeout=10)
        self.manager.report_failure.assert_called_once_with(PROXY)
        self.manager.report_success.assert_not_called()

    def test_fail_closed_never_retries_without_proxy(self):
        """核心断言（设计文档 阶段二）：绑定代理故障后，requests 不会收到一次无代理的调用"""
        self.manager.resolve.return_value = {'http': PROXY, 'https': PROXY}
        with patch.object(client_mod.requests, 'request',
                          side_effect=requests.exceptions.ConnectTimeout('t')) as req:
            for _ in range(3):  # 模拟调用方 @retry 重试
                with self.assertRaises(requests.exceptions.ConnectTimeout):
                    self.client.request('acc1', 'GET', 'url', timeout=10)
        for c in req.call_args_list:
            self.assertEqual(c.kwargs['proxies'], {'http': PROXY, 'https': PROXY})

    def test_any_http_response_counts_as_proxy_success(self):
        """HTTP 500 也代表代理完成了连接（设计文档 §11.5）"""
        self.manager.resolve.return_value = {'http': PROXY, 'https': PROXY}
        fake_resp = MagicMock(status_code=500)
        with patch.object(client_mod.requests, 'request', return_value=fake_resp):
            resp = self.client.request('acc1', 'GET', 'url', timeout=10)
        self.assertIs(resp, fake_resp)
        self.manager.report_success.assert_called_once_with(PROXY)
        self.manager.report_failure.assert_not_called()

    def test_read_timeout_not_treated_as_proxy_failure(self):
        """ReadTimeout 不在 §11.4 清单中：异常上抛但不计代理失败"""
        self.manager.resolve.return_value = {'http': PROXY, 'https': PROXY}
        with patch.object(client_mod.requests, 'request',
                          side_effect=requests.exceptions.ReadTimeout('t')):
            with self.assertRaises(requests.exceptions.ReadTimeout):
                self.client.request('acc1', 'GET', 'url', timeout=10)
        self.manager.report_failure.assert_not_called()


if __name__ == '__main__':
    unittest.main()
```

- [ ] **Step 2: 运行确认失败**

Run: `cd baidu-index-hunter-backend && venv/Scripts/python -m pytest tests/test_account_request_client.py -v`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现 AccountRequestClient**

创建 `src/services/account_request_client.py`：

```python
"""
账号统一请求入口：所有携带账号身份的百度请求必须经过本模块（设计文档 §8.3/§15）。

流程：resolve 代理 -> 注入固定 proxies -> 发请求 -> 上报连接成败 -> 原样返回 Response。
失败关闭：已绑定账号的代理连接异常原样抛出，调用方严禁捕获后自行直连重试（§4.2）。
"""
import requests

from src.core.logger import log
from src.services.account_proxy_manager import account_proxy_manager
from src.utils.proxy_url import mask_proxy_url

# 代理连接阶段异常（设计文档 §11.4）：计代理失败，但不改 Cookie 状态
PROXY_CONNECTION_ERRORS = (
    requests.exceptions.ProxyError,
    requests.exceptions.ConnectTimeout,
    requests.exceptions.ConnectionError,
)


class AccountRequestClient:
    def __init__(self, manager=None):
        self._manager = manager or account_proxy_manager

    def request(self, account_id: str, method: str, url: str, **kwargs) -> requests.Response:
        """发起携带账号身份的请求；业务状态由调用方解析 Response 决定（§11.5）"""
        # 代理只能由本模块注入，调用方传入的 proxies 一律忽略
        kwargs.pop('proxies', None)
        proxies = self._manager.resolve(account_id)

        try:
            response = requests.request(method, url, proxies=proxies, **kwargs)
        except PROXY_CONNECTION_ERRORS as e:
            if proxies is not None:
                self._manager.report_failure(proxies['http'])
                log.warning(f"账号 {account_id} 代理连接失败（{mask_proxy_url(proxies['http'])}）: {e}")
            raise

        # 拿到 HTTP 响应即代表代理完成连接，非 2xx 不算代理故障（§11.5）
        if proxies is not None:
            self._manager.report_success(proxies['http'])
        return response

    def get(self, account_id: str, url: str, **kwargs) -> requests.Response:
        return self.request(account_id, 'GET', url, **kwargs)

    def post(self, account_id: str, url: str, **kwargs) -> requests.Response:
        return self.request(account_id, 'POST', url, **kwargs)


# 全局单例
account_request_client = AccountRequestClient()
```

- [ ] **Step 4: 运行确认通过**

Run: `cd baidu-index-hunter-backend && venv/Scripts/python -m pytest tests/test_account_request_client.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
cd baidu-index-hunter-backend
git add src/services/account_request_client.py tests/test_account_request_client.py
git commit -m "feat: AccountRequestClient 账号统一请求入口（失败关闭）"
```

---

### Task 5: API 层（错误码 + Schema + 列表扩展 + 保存/解除/测试接口）

**Files:**
- Modify: `baidu-index-hunter-backend/src/core/constants/respond.py`（10200 段 `IP_BANNED = 10210` 之后追加）
- Modify: `baidu-index-hunter-backend/src/api/schemas/cookie.py`（新增 3 个 Schema + 列表项字段）
- Modify: `baidu-index-hunter-backend/src/services/cookie_service.py`（列表附加 + 4 个新方法）
- Modify: `baidu-index-hunter-backend/src/api/v1/cookie_controller.py`（新增 3 个端点 + Swagger spec）
- Test: `baidu-index-hunter-backend/tests/test_proxy_binding_api.py`

**Interfaces:**
- Consumes: `proxy_binding_repo`、`account_proxy_manager`（Task 2/3）、`validate_proxy_url/mask_proxy_url/redact_proxy_secret/ProxyUrlError`（Task 1）
- Produces:
  - `ResponseCode.PROXY_UNAVAILABLE = 10211`、`ResponseCode.NO_ROUTABLE_ACCOUNT = 10212`（含 `_MSG`）
  - Schema：`SaveProxyBindingRequest{proxy_url: str}`、`TestProxyBindingRequest{account_id: str, proxy_url: Optional[str]}`、`ProxyBindingInfo{is_bound, display_url, scheme, status, cooldown_until}`；`CookieItemResponse` 增加 `proxy_binding: Optional[ProxyBindingInfo]`
  - `cookie_service` 新方法（controller 与后续任务依赖）：
    - `get_proxy_bindings_for_accounts(account_ids) -> Dict[str, dict]`
    - `save_proxy_binding(account_id: str, raw_proxy_url: str) -> dict`（账号不存在抛 `ValueError`；地址非法抛 `ProxyUrlError`）
    - `unbind_proxy_binding(account_id: str) -> dict`（返回 `{'was_bound': bool}`，幂等）
    - `test_proxy_binding(account_id: str, raw_proxy_url: Optional[str] = None) -> dict`（返回 `{'success', 'elapsed_ms', 'display_url', 'error'}`；未绑定且未给地址抛 `ValueError`）
  - HTTP 端点：`PUT /api/admin/cookie/proxy-binding/<account_id>`、`DELETE /api/admin/cookie/proxy-binding/<account_id>`、`POST /api/admin/cookie/proxy-binding/test`；`GET /api/admin/cookie/list` 每项新增 `proxy_binding`

- [ ] **Step 1: 写失败测试**

创建 `tests/test_proxy_binding_api.py`：

```python
"""代理绑定 API 测试：校验、脱敏、幂等、测试不落库（设计文档 §13/§19-11/12/14/20）"""
import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import json
import unittest
from unittest.mock import MagicMock, patch

from app import create_app


class TestProxyBindingAPI(unittest.TestCase):
    def setUp(self):
        os.environ['FLASK_ENV'] = 'testing'
        self.app = create_app()
        self.client = self.app.test_client()

    # ---- PUT 保存绑定 ----

    @patch('src.api.v1.cookie_controller.cookie_service')
    def test_save_binding_invalid_url_returns_param_error(self, mock_service):
        from src.utils.proxy_url import ProxyUrlError
        mock_service.save_proxy_binding.side_effect = ProxyUrlError('代理地址缺少端口')
        resp = self.client.put('/api/admin/cookie/proxy-binding/acc1',
                               data=json.dumps({'proxy_url': 'http://1.2.3.4'}),
                               content_type='application/json')
        data = resp.get_json()
        self.assertEqual(data['code'], 10100)
        self.assertIn('端口', data['msg'])

    @patch('src.api.v1.cookie_controller.cookie_service')
    def test_save_binding_account_not_found(self, mock_service):
        mock_service.save_proxy_binding.side_effect = ValueError('账号 acc1 不存在')
        resp = self.client.put('/api/admin/cookie/proxy-binding/acc1',
                               data=json.dumps({'proxy_url': 'http://1.2.3.4:8080'}),
                               content_type='application/json')
        self.assertEqual(resp.get_json()['code'], 10101)

    @patch('src.api.v1.cookie_controller.cookie_service')
    def test_save_binding_success_and_no_password_leak(self, mock_service):
        mock_service.save_proxy_binding.return_value = {
            'is_bound': True, 'display_url': 'http://tom:******@1.2.3.4:8080',
            'scheme': 'http', 'status': 'active', 'cooldown_until': None}
        resp = self.client.put('/api/admin/cookie/proxy-binding/acc1',
                               data=json.dumps({'proxy_url': 'http://tom:secret@1.2.3.4:8080'}),
                               content_type='application/json')
        body = resp.get_data(as_text=True)
        data = resp.get_json()
        self.assertEqual(data['code'], 10000)
        self.assertNotIn('secret', body)  # 接口响应不包含代理密码（§19-12）

    # ---- DELETE 解除绑定 ----

    @patch('src.api.v1.cookie_controller.cookie_service')
    def test_delete_binding_idempotent(self, mock_service):
        mock_service.unbind_proxy_binding.return_value = {'was_bound': False}
        for _ in range(2):  # 连续两次都成功
            resp = self.client.delete('/api/admin/cookie/proxy-binding/acc1')
            self.assertEqual(resp.get_json()['code'], 10000)

    # ---- POST 测试代理 ----

    @patch('src.api.v1.cookie_controller.cookie_service')
    def test_test_endpoint_passes_candidate_and_never_saves(self, mock_service):
        """测试候选地址：传 account_id + proxy_url，且不触发保存（§13.4/§19-14）"""
        mock_service.test_proxy_binding.return_value = {
            'success': True, 'elapsed_ms': 120,
            'display_url': 'socks5h://u:******@1.2.3.4:1080', 'error': None}
        resp = self.client.post('/api/admin/cookie/proxy-binding/test',
                                data=json.dumps({'account_id': 'acc1',
                                                 'proxy_url': 'socks5://u:p@1.2.3.4:1080'}),
                                content_type='application/json')
        data = resp.get_json()
        self.assertEqual(data['code'], 10000)
        self.assertTrue(data['data']['success'])
        mock_service.test_proxy_binding.assert_called_once_with('acc1', 'socks5://u:p@1.2.3.4:1080')
        mock_service.save_proxy_binding.assert_not_called()

    @patch('src.api.v1.cookie_controller.cookie_service')
    def test_test_endpoint_unbound_without_url_is_param_error(self, mock_service):
        mock_service.test_proxy_binding.side_effect = ValueError('该账号未绑定代理，且未提供待测试地址')
        resp = self.client.post('/api/admin/cookie/proxy-binding/test',
                                data=json.dumps({'account_id': 'acc1'}),
                                content_type='application/json')
        self.assertEqual(resp.get_json()['code'], 10100)


class TestProxyBindingService(unittest.TestCase):
    """service 层逻辑测试（真实方法 + mock 仓储/管理器）"""

    def setUp(self):
        os.environ['FLASK_ENV'] = 'testing'
        from src.services.cookie_service import cookie_service
        from src.data.repositories.proxy_binding_repository import proxy_binding_repo
        from src.services.account_proxy_manager import account_proxy_manager
        self.service = cookie_service
        self.repo = proxy_binding_repo
        self.manager = account_proxy_manager

    def test_list_attaches_proxy_binding_batch(self):
        """列表批量附加绑定状态，单次查询（§8.1/§19-11）"""
        bound = {'is_bound': True, 'display_url': 'http://1.2.3.4:8080',
                 'scheme': 'http', 'status': 'active', 'cooldown_until': None}
        unbound = {'is_bound': False, 'display_url': None, 'scheme': None,
                   'status': 'unbound', 'cooldown_until': None}
        with patch.object(self.repo.__class__, 'get_by_accounts',
                          return_value={'acc1': MagicMock(proxy_url='http://1.2.3.4:8080')}) as batch, \
             patch.object(self.manager.__class__, 'binding_status',
                          side_effect=lambda url: dict(bound) if url else dict(unbound)):
            result = self.service.get_proxy_bindings_for_accounts(['acc1', 'acc2'])
        batch.assert_called_once_with(['acc1', 'acc2'])  # 批量一次查询，无 N+1
        self.assertTrue(result['acc1']['is_bound'])
        self.assertFalse(result['acc2']['is_bound'])

    def test_save_binding_normalizes_and_checks_account(self):
        with patch.object(self.service.repo.__class__, 'get_cookies_by_account_id',
                          return_value=[MagicMock()]), \
             patch.object(self.manager.__class__, 'bind') as do_bind, \
             patch.object(self.manager.__class__, 'get_status',
                          return_value={'is_bound': True, 'display_url': 'socks5h://1.2.3.4:1080',
                                        'scheme': 'socks5h', 'status': 'active', 'cooldown_until': None}):
            status = self.service.save_proxy_binding('acc1', 'socks5://1.2.3.4:1080')
        do_bind.assert_called_once_with('acc1', 'socks5h://1.2.3.4:1080')  # 已规范化
        self.assertEqual(status['scheme'], 'socks5h')

    def test_save_binding_unknown_account_raises(self):
        with patch.object(self.service.repo.__class__, 'get_cookies_by_account_id',
                          return_value=[]):
            with self.assertRaises(ValueError):
                self.service.save_proxy_binding('ghost', 'http://1.2.3.4:8080')

    def test_unbind_clears_health_only_when_no_other_referencing_account(self):
        """解除共享代理不影响其他账号（§16/§19-20）"""
        with patch.object(self.manager.__class__, 'unbind', return_value='http://1.2.3.4:8080'), \
             patch.object(self.repo.__class__, 'get_account_ids_by_proxy',
                          return_value=['acc2']) as others, \
             patch.object(self.manager.__class__, 'clear_health') as clear:
            result = self.service.unbind_proxy_binding('acc1')
        others.assert_called_once_with('http://1.2.3.4:8080')
        clear.assert_not_called()  # 仍有 acc2 在用，健康状态保留
        self.assertEqual(result, {'was_bound': True})

    def test_unbind_clears_health_when_no_reference_left(self):
        with patch.object(self.manager.__class__, 'unbind', return_value='http://1.2.3.4:8080'), \
             patch.object(self.repo.__class__, 'get_account_ids_by_proxy', return_value=[]), \
             patch.object(self.manager.__class__, 'clear_health') as clear:
            self.service.unbind_proxy_binding('acc1')
        clear.assert_called_once_with('http://1.2.3.4:8080')


if __name__ == '__main__':
    unittest.main()
```

- [ ] **Step 2: 运行确认失败**

Run: `cd baidu-index-hunter-backend && venv/Scripts/python -m pytest tests/test_proxy_binding_api.py -v`
Expected: FAIL（属性/端点不存在，如 `test_proxy_binding` 返回 404）

- [ ] **Step 3: 添加错误码**

在 `src/core/constants/respond.py` 的 `IP_BANNED = 10210` / `IP_BANNED_MSG` 两行之后追加：

```python
    PROXY_UNAVAILABLE = 10211
    PROXY_UNAVAILABLE_MSG = "绑定代理不可用，禁止直连"
    NO_ROUTABLE_ACCOUNT = 10212
    NO_ROUTABLE_ACCOUNT_MSG = "没有可用账号线路"
```

- [ ] **Step 4: 添加 Schema**

在 `src/api/schemas/cookie.py` 的 `UpdateAccountIdRequest` 之后追加：

```python
class SaveProxyBindingRequest(BaseModel):
    """保存/更换账号代理绑定请求"""
    proxy_url: str = Field(..., min_length=1, description="代理地址，如 socks5://user:pass@1.2.3.4:1080")


class TestProxyBindingRequest(BaseModel):
    """测试代理请求：测试已有绑定只传 account_id；测试候选地址时传 proxy_url（不保存）"""
    account_id: str = Field(..., description="账号ID")
    proxy_url: Optional[str] = Field(None, description="待测试的候选代理地址")
```

并在响应 Schema 区、`CookieItemResponse` 类定义**之前**插入：

```python
class ProxyBindingInfo(BaseModel):
    """绑定状态（Cookie 列表项 proxy_binding 字段与保存接口返回共用）"""
    is_bound: bool = Field(False, description="是否已绑定")
    display_url: Optional[str] = Field(None, description="脱敏后的代理地址")
    scheme: Optional[str] = Field(None, description="代理协议")
    status: str = Field('unbound', description="unbound / active / cooling_down")
    cooldown_until: Optional[str] = Field(None, description="冷却截止时间")
```

并给 `CookieItemResponse` 增加字段（放在 `temp_ban_until` 之后）：

```python
    proxy_binding: Optional[ProxyBindingInfo] = Field(None, description="代理绑定状态")
```

同时把 `ProxyBindingInfo` 加入 `cookie_controller.py` 顶部的 schema 导入列表。

- [ ] **Step 5: cookie_service 增加方法并接入列表**

在 `src/services/cookie_service.py` 的 `get_cookie_list_with_pagination` 方法内，`return {...}` 之前（即 `result` 组装循环结束后）插入：

```python
            # 批量附加代理绑定状态（单次查询避免 N+1，设计文档 §8.1/§13.1）
            bindings = self.get_proxy_bindings_for_accounts(paginated_account_ids)
            for item in result:
                item['proxy_binding'] = bindings.get(item['account_id'])
```

并在类中新增四个方法（放在 `get_banned_accounts_list` 之后）：

```python
    # ================= 账号代理绑定（设计文档 §13） =================

    def get_proxy_bindings_for_accounts(self, account_ids):
        """批量获取账号绑定状态（列表页使用，单次查询）"""
        from src.data.repositories.proxy_binding_repository import proxy_binding_repo
        from src.services.account_proxy_manager import account_proxy_manager
        bindings = proxy_binding_repo.get_by_accounts(account_ids or [])
        result = {}
        for account_id in (account_ids or []):
            row = bindings.get(account_id)
            result[account_id] = account_proxy_manager.binding_status(row.proxy_url if row else None)
        return result

    def save_proxy_binding(self, account_id: str, raw_proxy_url: str) -> dict:
        """验证账号 -> 验证并规范化地址 -> UPSERT -> 刷新缓存 -> 返回脱敏状态（§13.2）"""
        from src.utils.proxy_url import validate_proxy_url
        from src.services.account_proxy_manager import account_proxy_manager

        if not self.repo.get_cookies_by_account_id(account_id):
            raise ValueError(f"账号 {account_id} 不存在")
        normalized = validate_proxy_url(raw_proxy_url)  # 非法时抛 ProxyUrlError
        account_proxy_manager.bind(account_id, normalized)
        return account_proxy_manager.get_status(account_id)

    def unbind_proxy_binding(self, account_id: str) -> dict:
        """解除绑定（幂等）；仅当该代理不再被其他账号引用时清除共享健康状态（§13.3/§16）"""
        from src.data.repositories.proxy_binding_repository import proxy_binding_repo
        from src.services.account_proxy_manager import account_proxy_manager
        removed_url = account_proxy_manager.unbind(account_id)
        if removed_url and not proxy_binding_repo.get_account_ids_by_proxy(removed_url):
            account_proxy_manager.clear_health(removed_url)
        return {'was_bound': removed_url is not None}

    def test_proxy_binding(self, account_id: str, raw_proxy_url=None) -> dict:
        """测试候选或已绑定代理；不保存绑定、不影响健康状态（§13.4）"""
        import time as _time
        import requests as _requests
        from src.utils.proxy_url import validate_proxy_url, mask_proxy_url, redact_proxy_secret
        from src.services.account_proxy_manager import account_proxy_manager

        if raw_proxy_url:
            candidate = validate_proxy_url(raw_proxy_url)
        else:
            candidate = account_proxy_manager.get_bound_proxy_url(account_id)
        if not candidate:
            raise ValueError("该账号未绑定代理，且未提供待测试地址")

        proxies = {'http': candidate, 'https': candidate}
        start = _time.perf_counter()
        try:
            resp = _requests.get('https://index.baidu.com/', proxies=proxies, timeout=10)
            elapsed_ms = int((_time.perf_counter() - start) * 1000)
            ok = resp.status_code < 400
            error = None if ok else f"HTTP {resp.status_code}"
        except Exception as e:
            elapsed_ms = int((_time.perf_counter() - start) * 1000)
            ok, error = False, redact_proxy_secret(str(e)[:200], candidate)
        return {'success': ok, 'elapsed_ms': elapsed_ms,
                'display_url': mask_proxy_url(candidate), 'error': error}
```

- [ ] **Step 6: controller 增加端点**

在 `src/api/v1/cookie_controller.py`：

1）顶部导入追加：`SaveProxyBindingRequest, TestProxyBindingRequest, ProxyBindingInfo`（加入现有 `from src.api.schemas.cookie import (...)` 列表），并追加：

```python
from src.utils.proxy_url import ProxyUrlError
```

2）Swagger spec 区（`UPDATE_AB_SR_SPEC` 之后）追加：

```python
SAVE_PROXY_BINDING_SPEC = create_swagger_spec(
    request_schema=SaveProxyBindingRequest,
    response_schema=ProxyBindingInfo,
    summary="保存/更换账号绑定的代理（覆盖原绑定）",
    tags=["Cookie管理"],
    parameters=[{'name': 'account_id', 'in': 'path', 'type': 'string', 'required': True}],
    request_in="body"
)

DELETE_PROXY_BINDING_SPEC = create_swagger_spec(
    summary="解除账号代理绑定（幂等）",
    tags=["Cookie管理"],
    parameters=[{'name': 'account_id', 'in': 'path', 'type': 'string', 'required': True}]
)

TEST_PROXY_BINDING_SPEC = create_swagger_spec(
    request_schema=TestProxyBindingRequest,
    summary="测试代理连通性（测试候选地址不会保存绑定）",
    tags=["Cookie管理"],
    request_in="body"
)
```

3）端点区（`update_ab_sr` 端点之后）追加：

```python
@admin_cookie_bp.route('/proxy-binding/<account_id>', methods=['PUT'])
@swag_from(SAVE_PROXY_BINDING_SPEC)
@validate_json(SaveProxyBindingRequest)
def save_proxy_binding(validated_data: SaveProxyBindingRequest, account_id: str):
    """保存/更换账号绑定的代理（重复调用覆盖原绑定，设计文档 §13.2）"""
    try:
        status = cookie_service.save_proxy_binding(account_id, validated_data.proxy_url)
        return jsonify(ResponseFormatter.success(status, "代理绑定成功"))
    except ProxyUrlError as e:
        return jsonify(ResponseFormatter.error(ResponseCode.PARAM_ERROR, str(e)))
    except ValueError as e:
        return jsonify(ResponseFormatter.error(ResponseCode.NOT_FOUND, str(e)))
    except Exception as e:
        log.error(f"保存代理绑定失败: {e}")
        return jsonify(ResponseFormatter.error(ResponseCode.SERVER_ERROR, f"保存代理绑定失败: {e}"))


@admin_cookie_bp.route('/proxy-binding/<account_id>', methods=['DELETE'])
@swag_from(DELETE_PROXY_BINDING_SPEC)
def delete_proxy_binding(account_id: str):
    """解除账号代理绑定（幂等，设计文档 §13.3）"""
    try:
        result = cookie_service.unbind_proxy_binding(account_id)
        return jsonify(ResponseFormatter.success(result, "已解除绑定，账号将恢复直连"))
    except Exception as e:
        log.error(f"解除代理绑定失败: {e}")
        return jsonify(ResponseFormatter.error(ResponseCode.SERVER_ERROR, f"解除代理绑定失败: {e}"))


@admin_cookie_bp.route('/proxy-binding/test', methods=['POST'])
@swag_from(TEST_PROXY_BINDING_SPEC)
@validate_json(TestProxyBindingRequest)
def test_proxy_binding(validated_data: TestProxyBindingRequest):
    """测试代理连通性（不保存绑定、不影响健康状态，设计文档 §13.4）"""
    try:
        result = cookie_service.test_proxy_binding(validated_data.account_id, validated_data.proxy_url)
        return jsonify(ResponseFormatter.success(result))
    except ProxyUrlError as e:
        return jsonify(ResponseFormatter.error(ResponseCode.PARAM_ERROR, str(e)))
    except ValueError as e:
        return jsonify(ResponseFormatter.error(ResponseCode.PARAM_ERROR, str(e)))
    except Exception as e:
        log.error(f"测试代理失败: {e}")
        return jsonify(ResponseFormatter.error(ResponseCode.SERVER_ERROR, f"测试代理失败: {e}"))
```

- [ ] **Step 7: 运行确认通过 + 回归既有 Cookie API 测试**

Run: `cd baidu-index-hunter-backend && venv/Scripts/python -m pytest tests/test_proxy_binding_api.py tests/test_cookie_api.py -v`
Expected: 全部 PASS

- [ ] **Step 8: 提交**

```bash
cd baidu-index-hunter-backend
git add src/core/constants/respond.py src/api/schemas/cookie.py src/services/cookie_service.py src/api/v1/cookie_controller.py tests/test_proxy_binding_api.py
git commit -m "feat: 代理绑定保存/解除/测试接口与列表扩展"
```

---

### Task 6: 账号选择与任务暂停（rotator 过滤冷却账号）

**Files:**
- Modify: `baidu-index-hunter-backend/src/services/cookie_rotator.py`
- Modify: `baidu-index-hunter-backend/src/engine/spider/base_crawler.py`
- Modify: 各爬虫的 `NoCookieAvailableError` except 子句（Step 5 用 grep 定位）
- Test: `baidu-index-hunter-backend/tests/test_account_routing.py`

**Interfaces:**
- Consumes: `account_proxy_manager.can_route`（Task 3）、`NoRoutableAccountError`（Task 3）
- Produces:
  - `CookieRotator.get_routing_summary() -> Dict[str, int]`，键为 `available_cookie` / `proxy_cooling` / `routable`
  - `CookieRotator` 新增实例属性 `proxy_cooling_count: int`
  - `BaseCrawler._get_cookie_dict()` 行为变更：无可路由账号且存在冷却账号时抛 `NoRoutableAccountError`（message 形如 `没有可用账号线路：可用 Cookie：5，代理冷却：5，可用线路：0`）；否则保持返回 `(None, None)`

- [ ] **Step 1: 写失败测试**

创建 `tests/test_account_routing.py`：

```python
"""账号路由测试：冷却账号被跳过、无线路时抛 NoRoutableAccountError（设计文档 §10/§19-5）"""
import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import threading
import unittest
from unittest.mock import MagicMock, patch

import src.services.cookie_rotator as rotator_mod
from src.services.cookie_rotator import CookieRotator
from src.services.account_proxy_manager import NoRoutableAccountError


def make_rotator(redis_accounts=None):
    """绕过构造器的 Redis/DB 初始化，直接构造可测实例"""
    rotator = CookieRotator.__new__(CookieRotator)
    rotator.cookie_list = []
    rotator.cookie_index = 0
    rotator.cookie_lock = threading.Lock()
    rotator.cookie_update_lock = threading.Lock()
    rotator.last_update_time = 0
    rotator.cookie_update_interval = 300
    rotator.proxy_cooling_count = 0
    rotator.cookie_manager = MagicMock()
    redis_accounts = redis_accounts if redis_accounts is not None else {}
    rotator.cookie_manager.get_all_redis_cookies.return_value = redis_accounts
    rotator.cookie_manager.get_redis_cookie_status.return_value = {'is_available': 1, 'is_permanently_banned': 0}
    rotator.cookie_manager.get_redis_cookie_ban_info.return_value = None
    rotator.cookie_manager.redis_client = None
    return rotator


class TestRotatorFilter(unittest.TestCase):
    @patch.object(rotator_mod.account_proxy_manager.__class__, 'can_route',
                  side_effect=lambda aid: aid != 'cooling_acc')
    def test_cooling_account_excluded_but_counted(self, _):
        rotator = make_rotator(redis_accounts={'ok_acc': {'BAIDUID': 'v'}, 'cooling_acc': {'BAIDUID': 'v'}})
        rotator._update_cookie_list()
        self.assertEqual([c['account_id'] for c in rotator.cookie_list], ['ok_acc'])
        self.assertEqual(rotator.proxy_cooling_count, 1)
        summary = rotator.get_routing_summary()
        self.assertEqual(summary, {'available_cookie': 2, 'proxy_cooling': 1, 'routable': 1})

    @patch.object(rotator_mod.account_proxy_manager.__class__, 'can_route', return_value=False)
    def test_all_cooling_summary(self, _):
        rotator = make_rotator(redis_accounts={'a': {}, 'b': {}})
        rotator._update_cookie_list()
        summary = rotator.get_routing_summary()
        self.assertEqual(summary, {'available_cookie': 2, 'proxy_cooling': 2, 'routable': 0})


class TestBaseCrawlerRaise(unittest.TestCase):
    def _make_crawler(self):
        from src.engine.spider.base_crawler import BaseCrawler
        crawler = BaseCrawler.__new__(BaseCrawler)
        crawler.task_type = 'test'
        crawler.cookie_usage_count = 0
        crawler.cookie_rotator = MagicMock()
        return crawler

    def test_no_routable_raises_with_summary(self):
        crawler = self._make_crawler()
        crawler.cookie_rotator.get_cookie.return_value = (None, None)
        crawler.cookie_rotator.get_routing_summary.return_value = {
            'available_cookie': 5, 'proxy_cooling': 5, 'routable': 0}
        with self.assertRaises(NoRoutableAccountError) as ctx:
            crawler._get_cookie_dict()
        self.assertIn('可用 Cookie：5', str(ctx.exception))
        self.assertIn('代理冷却：5', str(ctx.exception))
        self.assertIn('可用线路：0', str(ctx.exception))
        self.assertNotIn('secret', str(ctx.exception))  # 汇总不含代理凭据（§10）

    def test_exhausted_without_cooling_keeps_old_behavior(self):
        crawler = self._make_crawler()
        crawler.cookie_rotator.get_cookie.return_value = (None, None)
        crawler.cookie_rotator.get_routing_summary.return_value = {
            'available_cookie': 0, 'proxy_cooling': 0, 'routable': 0}
        self.assertEqual(crawler._get_cookie_dict(), (None, None))


if __name__ == '__main__':
    unittest.main()
```

- [ ] **Step 2: 运行确认失败**

Run: `cd baidu-index-hunter-backend && venv/Scripts/python -m pytest tests/test_account_routing.py -v`
Expected: FAIL（无 `get_routing_summary` / 不抛异常）

- [ ] **Step 3: 修改 cookie_rotator**

`src/services/cookie_rotator.py`：

1）顶部导入追加：

```python
from src.services.account_proxy_manager import account_proxy_manager
```

2）`__init__` 中 `self.usage_repo = cookie_usage_repo` 之后追加：

```python
        # 因绑定代理冷却而在本轮被跳过的账号数（设计文档 §10）
        self.proxy_cooling_count = 0
```

3）`_update_cookie_list` 中，在"检查是否被临时封禁"的 `continue` 块之后、`# 获取今日使用次数` 之前插入：

```python
                    # 绑定代理冷却中的账号只从本轮路由选择中跳过，不修改 Cookie 状态（设计文档 §10）
                    if not account_proxy_manager.can_route(account_id):
                        cooling_count += 1
                        continue
```

并在该方法开头 `current_time = time.time()` 之后加 `cooling_count = 0`；在方法末尾 `self.last_update_time = current_time` 之前加：

```python
                self.proxy_cooling_count = cooling_count
```

（注意缩进层级：`cooling_count` 累加在 `for account_id, cookie_dict in available_cookies.items():` 循环内；赋值到实例属性在 `with self.cookie_lock:` 块之后。）

4）新增方法（放在 `reset_cache` 之后）：

```python
    def get_routing_summary(self):
        """当前路由概况：可用 Cookie / 代理冷却 / 可用线路（设计文档 §10 汇总口径）"""
        with self.cookie_lock:
            routable = len(self.cookie_list)
        return {
            'available_cookie': routable + self.proxy_cooling_count,
            'proxy_cooling': self.proxy_cooling_count,
            'routable': routable,
        }
```

- [ ] **Step 4: 修改 BaseCrawler._get_cookie_dict 并导入异常**

`src/engine/spider/base_crawler.py` 顶部导入追加：

```python
from src.services.account_proxy_manager import NoRoutableAccountError, account_proxy_manager
from src.services.account_request_client import account_request_client
```

（`account_request_client` / `account_proxy_manager` 供 Task 7 使用，此处一并导入。）

把现有 `_get_cookie_dict` 替换为：

```python
    def _get_cookie_dict(self) -> Tuple[Optional[str], Optional[Dict]]:
        """通过轮换器获取可用的 Cookie；全部账号因代理冷却不可路由时抛 NoRoutableAccountError"""
        account_id, cookie_dict = self.cookie_rotator.get_cookie()
        if not cookie_dict:
            summary = self.cookie_rotator.get_routing_summary()
            if summary['routable'] == 0 and summary['proxy_cooling'] > 0:
                raise NoRoutableAccountError(
                    f"没有可用账号线路：可用 Cookie：{summary['available_cookie']}，"
                    f"代理冷却：{summary['proxy_cooling']}，可用线路：{summary['routable']}")
            log.warning(f"[{self.task_type}] 所有 Cookie 均被锁定")
            return None, None
        self.cookie_usage_count += 1
        return account_id, cookie_dict
```

同时在类中新增（Task 7 使用，此处先落地）：

```python
    def _account_request(self, account_id: str, method: str, url: str, **kwargs):
        """所有携带账号身份的请求统一入口（设计文档 §8.3/§15）"""
        return account_request_client.request(account_id, method, url, **kwargs)

    def _handle_risk_control_10018(self, account_id: str) -> None:
        """百度 10018 归因：已绑定账号只计代理失败，未绑定沿用账号风控（设计文档 §11.3）"""
        if account_proxy_manager.get_bound_proxy_url(account_id):
            account_proxy_manager.report_failure_for_account(account_id)
        else:
            self._report_cookie_status(account_id, False)
```

- [ ] **Step 5: 各爬虫捕获 NoRoutableAccountError 并暂停任务**

先定位所有需要改的 except 子句：

Run: `cd baidu-index-hunter-backend && grep -rn "NoCookieAvailableError" src/engine/ | grep -v "class NoCookieAvailableError"`

对 grep 结果中的每一处 `except NoCookieAvailableError:`（以及其内部 `self._update_task_db_status('paused', ...)` 的错误消息），替换为同时捕获两种异常。以 `search_index_crawler.py` 为例（其余文件同样处理，形如 `raise NoCookieAvailableError(...)` 的抛出点保持不变）：

```python
                    except (NoCookieAvailableError, NoRoutableAccountError) as e:
                        log.error(f"任务暂停：{e}")
                        self._flush_buffer(force=True)
                        self._update_task_db_status('paused', error_message=str(e) or "所有 Cookie 均被锁定，等待自动恢复")
                        for f in future_to_task: f.cancel()
                        return False
```

（`_process_task` 内的 `except NoCookieAvailableError: raise` 同样改为 `except (NoCookieAvailableError, NoRoutableAccountError): raise`。）

各爬虫文件顶部需导入：

```python
from src.services.account_proxy_manager import NoRoutableAccountError
```

`feed_index_crawler.py` 中直接 `raise NoCookieAvailableError("所有Cookie均被锁定，无法继续爬取")` 的位置之前，若 cookie 为空还应先让 `_get_cookie_dict` 抛出——该文件用的是 `self.cookie_rotator.get_cookie()` 而非 `_get_cookie_dict`；将 `account_id, cookie_dict = self.cookie_rotator.get_cookie()` 改为 `account_id, cookie_dict = self._get_cookie_dict()` 并删除其手写的 `if not cookie_dict: raise NoCookieAvailableError(...)` 块（`_get_cookie_dict` 已统一处理）。

- [ ] **Step 6: 运行确认通过 + 回归**

Run: `cd baidu-index-hunter-backend && venv/Scripts/python -m pytest tests/test_account_routing.py tests/test_account_proxy_manager.py -v`
Expected: PASS

- [ ] **Step 7: 提交**

```bash
cd baidu-index-hunter-backend
git add src/services/cookie_rotator.py src/engine/spider/base_crawler.py src/engine/spider/ tests/test_account_routing.py
git commit -m "feat: 账号路由过滤冷却代理并在无可用线路时暂停任务"
```

---

### Task 7: 爬虫链路接入 AccountRequestClient（6 爬虫 + 关键词检测）

**Files:**
- Modify: `baidu-index-hunter-backend/src/engine/spider/search_index_crawler.py`
- Modify: `baidu-index-hunter-backend/src/engine/spider/feed_index_crawler.py`
- Modify: `baidu-index-hunter-backend/src/engine/spider/region_distribution_crawler.py`
- Modify: `baidu-index-hunter-backend/src/engine/spider/demographic_attributes_crawler.py`
- Modify: `baidu-index-hunter-backend/src/engine/spider/interest_profile_crawler.py`
- Modify: `baidu-index-hunter-backend/src/engine/spider/word_graph_crawler.py`
- Modify: `baidu-index-hunter-backend/src/engine/spider/word_check_spider.py`
- Test: `baidu-index-hunter-backend/tests/test_crawler_proxy_integration.py`

**Interfaces:**
- Consumes: `self._account_request(account_id, method, url, **kwargs)`、`self._handle_risk_control_10018(account_id)`（Task 6 已加到 BaseCrawler）、`account_request_client`（Task 4）
- Produces: 所有爬虫的身份请求经统一客户端（不改变各方法返回值结构）

**统一的迁移模式（每个请求点相同）：**

删除：
```python
proxies = self._get_proxies(account_id)
response = requests.get(url, cookies=cookie_dict, headers=headers, proxies=proxies, timeout=15)
```
替换为：
```python
response = self._account_request(account_id, 'GET', url, cookies=cookie_dict, headers=headers, timeout=15)
```
并按以下规则调整上报：
- `if response.status_code != 200:` 分支：**删除** `self._report_proxy_result(account_id, False, proxies)`（HTTP 响应代表代理连通，§11.5）。
- 成功分支（`status == 0` 或正常数据）：**删除** `self._report_proxy_result(account_id, True, proxies)`（客户端已自动上报）。
- `status == 10000`：保持 `_report_cookie_status(account_id, False, permanent=True)`（§11.1，不计代理失败）。
- `status == 10001`：保持 `_report_cookie_status(account_id, False)`（§11.2，不计代理失败）。
- `status == 10018`：把原来的 `self._report_cookie_status(account_id, False)` + `self._report_proxy_result(account_id, False, proxies)` 两行替换为一行 `self._handle_risk_control_10018(account_id)`。
- `word_check_spider.py` 不继承 BaseCrawler：`proxies = proxy_manager.get_proxies(account_id)` + `requests.get(...)` 替换为 `response = account_request_client.request(account_id, 'GET', self.check_url, headers=self.headers, cookies=cookie_dict, params={"word": word}, timeout=10)`，顶部导入 `from src.services.account_request_client import account_request_client`，删除 `from src.services.proxy_manager import proxy_manager`；其 10000/10001 处理保持不变；外层 `except Exception` 里的 `proxy_manager.report_proxy_result(account_id, False)` 删除（客户端已上报）。

- [ ] **Step 1: 写失败测试**

创建 `tests/test_crawler_proxy_integration.py`：

```python
"""爬虫接入统一请求客户端测试（设计文档 §11/§15/§19-6/7/8）"""
import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import unittest
from unittest.mock import MagicMock, patch

import src.engine.spider.base_crawler as base_mod
from src.engine.spider.search_index_crawler import search_index_crawler


class TestRiskControlAttribution(unittest.TestCase):
    def test_10018_bound_account_blames_proxy_not_cookie(self):
        crawler = search_index_crawler
        crawler.cookie_ban_count = 0
        fake_manager = MagicMock()
        fake_manager.get_bound_proxy_url.return_value = 'http://1.2.3.4:8080'
        with patch.object(base_mod, 'account_proxy_manager', fake_manager), \
             patch.object(crawler, '_report_cookie_status') as rep_cookie:
            crawler._handle_risk_control_10018('acc1')
        fake_manager.report_failure_for_account.assert_called_once_with('acc1')
        rep_cookie.assert_not_called()  # 绑定场景不封 Cookie（§11.3/§19-8）

    def test_10018_unbound_account_keeps_cookie_risk_control(self):
        crawler = search_index_crawler
        fake_manager = MagicMock()
        fake_manager.get_bound_proxy_url.return_value = None
        with patch.object(base_mod, 'account_proxy_manager', fake_manager), \
             patch.object(crawler, '_report_cookie_status') as rep_cookie:
            crawler._handle_risk_control_10018('acc1')
        fake_manager.report_failure_for_account.assert_not_called()
        rep_cookie.assert_called_once_with('acc1', False)


class TestSearchCrawlerUsesClient(unittest.TestCase):
    def test_get_search_index_goes_through_account_request(self):
        import src.engine.spider.search_index_crawler as search_mod
        crawler = search_index_crawler
        fake_response = MagicMock(status_code=200)
        fake_response.json.return_value = {'status': 0, 'data': {'userIndexes': []}}
        with patch.object(search_mod, 'rate_limiter') as rl, \
             patch.object(crawler, '_get_cookie_dict', return_value=('acc1', {'BAIDUID': 'v'})), \
             patch.object(crawler, '_get_cipher_text', return_value='cipher'), \
             patch.object(base_mod, 'account_request_client') as client:
            rl.wait.return_value = None
            client.request.return_value = fake_response
            crawler._get_search_index('911', ['电脑'], '2026-08-01', '2026-08-31')
        client.request.assert_called_once()
        call_args = client.request.call_args
        self.assertEqual(call_args.args[0], 'acc1')       # 携带账号身份
        self.assertEqual(call_args.args[1], 'GET')        # 统一入口
        self.assertNotIn('proxies', call_args.kwargs)     # 代理由客户端注入


if __name__ == '__main__':
    unittest.main()
```

- [ ] **Step 2: 运行确认失败**

Run: `cd baidu-index-hunter-backend && venv/Scripts/python -m pytest tests/test_crawler_proxy_integration.py -v`
Expected: `TestSearchCrawlerUsesClient` FAIL（仍直接调用 requests / 传 proxies）；`TestRiskControlAttribution` 在 Task 6 后应已 PASS。

- [ ] **Step 3: 逐文件迁移（按上面"统一的迁移模式"）**

以 `search_index_crawler.py` 的 `_get_search_index` 为例，改后的关键片段：

```python
        # 获取有效的Cookie
        account_id, cookie_dict = self._get_cookie_dict()
        if not cookie_dict:
            raise NoRoutableAccountError("所有Cookie均被锁定，无法继续爬取")

        # 获取Cipher-Text (使用第一个关键词)
        cipher_text = self._get_cipher_text(keywords[0])
        headers = self._get_common_headers(cipher_text)

        response = self._account_request(account_id, 'GET', url, cookies=cookie_dict,
                                         headers=headers, timeout=15)

        if response.status_code != 200:
            log.error(f"请求失败: {response.status_code}")
            return None

        data = response.json()

        status = data.get('status')
        if status == 10001:  # 请求被锁定（§11.2：不计代理失败）
            log.warning(f"Cookie被临时锁定: {account_id}")
            self._report_cookie_status(account_id, False)
            return None
        elif status == 10000:  # 未登录（§11.1：永久失效，不计代理失败）
            log.warning(f"Cookie无效或已过期: {account_id}")
            self._report_cookie_status(account_id, False, permanent=True)
            return None
        elif status == 10018:  # 百度风控（§11.3：绑定场景归因代理，未绑定沿用账号风控）
            log.warning(f"百度指数风控拦截（10018），IP或账号已被限流: {data.get('message', '')[:80]}")
            self._handle_risk_control_10018(account_id)
            return None
        elif status != 0:
            log.error(f"请求失败: {data}")
            return None

        return data, cookie_dict
```

说明：原 `if not cookie_dict:` 分支改为兜底 raise（正常情况下 `_get_cookie_dict` 已在 Task 6 抛出更准确的异常）；`NoRoutableAccountError` 已在 Task 6 导入。返回值仍是 `(data, cookie_dict)`（account_id 传递见 Task 8）。

对其余 5 个爬虫文件 + `word_check_spider.py` 应用完全相同的模式。每个文件完成后运行：

Run: `cd baidu-index-hunter-backend && grep -n "_get_proxies\|_report_proxy_result\|proxy_manager" src/engine/spider/<文件名>`
Expected: 无输出（该文件已无旧代理调用；`base_crawler.py` 中的旧 helper 由 Task 12 统一删除）

- [ ] **Step 4: 运行确认通过 + 全量回归**

Run: `cd baidu-index-hunter-backend && venv/Scripts/python -m pytest tests/test_crawler_proxy_integration.py tests/test_crawler_interface_repro.py -v`
Expected: PASS（若 `test_crawler_interface_repro.py` 中有断言旧 proxies 参数的用例，按新行为更新断言并在 commit 信息中注明）

- [ ] **Step 5: 提交**

```bash
cd baidu-index-hunter-backend
git add src/engine/spider/ tests/test_crawler_proxy_integration.py
git commit -m "feat: 全部爬虫身份请求接入 AccountRequestClient 并按新规则归因失败"
```

---

### Task 8: 处理器 / ab_sr / Cookie 检测 / 需求图谱时间范围接入

**Files:**
- Modify: `baidu-index-hunter-backend/src/engine/processors/search_processor.py`
- Modify: `baidu-index-hunter-backend/src/engine/processors/feed_processor.py`
- Modify: `baidu-index-hunter-backend/src/engine/spider/search_index_crawler.py`（account_id 透传）
- Modify: `baidu-index-hunter-backend/src/engine/spider/feed_index_crawler.py`（account_id 透传）
- Modify: `baidu-index-hunter-backend/src/engine/crypto/ab_sr_updater.py`
- Modify: `baidu-index-hunter-backend/src/services/cookie_service.py`（`update_ab_sr_for_all_accounts`、`_test_single_cookie_logic`）
- Modify: `baidu-index-hunter-backend/src/api/v1/word_graph_controller.py`
- Test: `baidu-index-hunter-backend/tests/test_identity_request_routes.py`

**Interfaces:**
- Consumes: `account_request_client`（Task 4）、`account_proxy_manager`（Task 3）
- Produces:
  - `SearchProcessor._get_key(self, uniqid, cookie, account_id)`、`FeedProcessor._get_key(self, uniqid, cookie, account_id)` —— account_id 必填
  - `data_processor.process_multi_search_index_data(data, cookie, keywords, city_code, city_name, start_date, end_date, account_id)` / `process_multi_feed_index_data(..., account_id)` —— 末位新增必填参数 `account_id: str`
  - 爬虫 `_get_search_index` / feed 抓取方法返回值变为 `(data, cookie_dict, account_id)`；`_process_search_index_data` / `_process_multi_search_index_data` / `_process_feed_index_data` / `_process_multi_feed_index_data` 增加 `account_id` 参数
  - `AbSrUpdater.update_ab_sr(self, account_id: str, max_retries: int = 3)`
  - `word_graph` 时间范围接口经客户端请求

- [ ] **Step 1: 写失败测试**

创建 `tests/test_identity_request_routes.py`：

```python
"""身份相关请求接入统一客户端测试（设计文档 §15/§19-6/16/17/18）"""
import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import unittest
from unittest.mock import MagicMock, patch, ANY

import requests

import src.services.cookie_service as service_mod
from src.services.cookie_service import cookie_service


class TestProcessorKeyRequest(unittest.TestCase):
    @patch('src.engine.processors.search_processor.account_request_client')
    def test_search_processor_key_uses_account_proxy(self, client):
        from src.engine.processors.search_processor import SearchProcessor
        fake = MagicMock(status_code=200)
        fake.json.return_value = {'status': 0, 'data': 'KEYKEY'}
        client.get.return_value = fake
        key = SearchProcessor()._get_key('uniq1', {'BAIDUID': 'v'}, 'acc1')
        client.get.assert_called_once_with(
            'acc1', 'https://index.baidu.com/Interface/ptbk',
            params={'uniqid': 'uniq1'}, cookies={'BAIDUID': 'v'},
            headers=ANY, timeout=10)
        self.assertEqual(key, 'KEYKEY')

    @patch('src.engine.processors.feed_processor.account_request_client')
    def test_feed_processor_key_uses_account_proxy(self, client):
        from src.engine.processors.feed_processor import FeedProcessor
        fake = MagicMock(status_code=200)
        fake.json.return_value = {'status': 0, 'data': 'KEYKEY'}
        client.get.return_value = fake
        key = FeedProcessor()._get_key('uniq1', {'BAIDUID': 'v'}, 'acc2')
        client.get.assert_called_once()
        self.assertEqual(client.get.call_args.args[0], 'acc2')
        self.assertEqual(key, 'KEYKEY')


class TestCookieCheck(unittest.TestCase):
    def _run_check(self, client):
        """跳过 cipher 生成与 UA 随机化（execjs/fake_useragent 依赖），只验证请求出口"""
        with patch.object(service_mod, '_get_cipher_js_path',
                          side_effect=FileNotFoundError('skip js')), \
             patch.object(service_mod, 'UserAgent') as ua_cls, \
             patch.object(cookie_service, 'get_cookie_by_account_id',
                          return_value={'BAIDUID': 'v'}), \
             patch.object(cookie_service, '_resync_account_to_redis'):
            ua_cls.return_value.random = 'Mozilla/5.0 (test)'
            return cookie_service._test_single_cookie_logic('acc1')

    @patch.object(service_mod.requests, 'get')
    def test_single_check_uses_account_client(self, _legacy):
        """Cookie 检测使用账号代理（§19-17）"""
        with patch.object(service_mod, 'account_request_client') as client:
            fake = MagicMock(status_code=200)
            fake.json.return_value = {'status': 0, 'msg': 'ok'}
            client.get.return_value = fake
            result = self._run_check(client)
        client.get.assert_called_once()
        self.assertEqual(client.get.call_args.args[0], 'acc1')
        self.assertTrue(result['is_valid'])

    def test_proxy_failure_does_not_ban_cookie(self):
        """代理故障不误封 Cookie（§4.2/§19-6）"""
        with patch.object(service_mod, 'account_request_client') as client:
            client.get.side_effect = requests.exceptions.ProxyError('proxy down')
            with patch.object(cookie_service, 'ban_account_permanently') as ban:
                result = self._run_check(client)
        ban.assert_not_called()
        self.assertFalse(result['is_valid'])
        self.assertEqual(result['action_taken'], '无')


class TestAbSr(unittest.TestCase):
    def test_ab_sr_update_receives_account_id(self):
        """ab_sr 更新使用账号代理（§15/§19-18）"""
        import src.engine.crypto.ab_sr_updater as updater_mod
        fake_ctx = MagicMock()
        fake_ctx.call.return_value = '{"data":"d","key_id":"k","enc":"e"}'
        with patch.object(updater_mod, 'execjs') as execjs_mod, \
             patch.object(updater_mod, 'account_request_client') as client:
            execjs_mod.compile.return_value = fake_ctx
            fake = MagicMock()
            fake.cookies.get.return_value = 'new_ab_sr'
            client.post.return_value = fake
            value = updater_mod.AbSrUpdater().update_ab_sr('acc9')
        client.post.assert_called_once()
        self.assertEqual(client.post.call_args.args[0], 'acc9')
        self.assertEqual(value, 'new_ab_sr')


class TestWordGraphTimeRange(unittest.TestCase):
    def test_time_range_uses_account_client(self):
        from src.api.v1 import word_graph_controller as ctrl
        from app import create_app
        os.environ['FLASK_ENV'] = 'testing'
        app = create_app()
        client = app.test_client()
        fake = MagicMock(status_code=200)
        fake.json.return_value = {'status': 0, 'data': {'period': '20250209|20260201'}}
        with patch.object(ctrl, 'cookie_rotator') as rotator, \
             patch.object(ctrl, 'account_request_client') as arc:
            rotator.get_cookie.return_value = ('acc1', {'BAIDUID': 'v'})
            arc.request.return_value = fake
            resp = client.get('/api/word-graph/time-range')
        arc.request.assert_called_once()
        self.assertEqual(arc.request.call_args.args[0], 'acc1')
        self.assertEqual(resp.get_json()['code'], 10000)


if __name__ == '__main__':
    unittest.main()
```

- [ ] **Step 2: 运行确认失败**

Run: `cd baidu-index-hunter-backend && venv/Scripts/python -m pytest tests/test_identity_request_routes.py -v`
Expected: FAIL

- [ ] **Step 3: 处理器改造**

`search_processor.py`：顶部导入追加：

```python
from src.services.account_request_client import account_request_client
```

`_get_key` 替换为：

```python
    def _get_key(self, uniqid, cookie, account_id):
        """从百度接口获取解密密钥（必须携带 account_id 走账号代理，设计文档 §15）"""
        params = {'uniqid': uniqid}
        headers = {
            'Accept': 'application/json, text/plain, */*',
            'Referer': 'https://index.baidu.com/v2/main/index.html',
            'User-Agent': BAIDU_INDEX_API['user_agent'],
        }
        try:
            response = account_request_client.get(
                account_id, 'https://index.baidu.com/Interface/ptbk',
                params=params, cookies=cookie, headers=headers, timeout=10)
            if response.status_code == 200:
                res_json = response.json()
                if res_json.get('status') == 0:
                    return res_json.get('data')
            log.error(f"获取解密密钥失败: {response.status_code}, {response.text[:120]}")
            return None
        except Exception as e:
            log.error(f"获取解密密钥异常: {e}")
            return None
```

`process_multi_search_index_data` 签名与调用处改为（保持参数顺序，末位追加）：

```python
    def process_multi_search_index_data(self, data, cookie, keywords, city_code, city_name, start_date, end_date, account_id):
```

方法内 `key = self._get_key(uniqid, cookie)` 改为 `key = self._get_key(uniqid, cookie, account_id)`。

`feed_processor.py` 做完全相同的两处修改（`_get_key` 增加 `account_id` 并改用 `account_request_client.get`；`process_multi_feed_index_data` 末位追加 `account_id` 并透传）。

- [ ] **Step 4: 爬虫透传 account_id**

`search_index_crawler.py`：
1）`_get_search_index` 的成功返回 `return data, cookie_dict` 改为 `return data, cookie_dict, account_id`。
2）`_process_search_index_data` / `_process_multi_search_index_data` 两个包装方法增加末位参数 `account_id` 并透传给 `data_processor.process_multi_search_index_data(..., account_id)`。
3）`_process_task` 中 `data, cookie = result` 改为 `data, cookie, account_id = result`，其后的两次处理器调用都传入 `account_id`。

`feed_index_crawler.py` 同样处理：抓取方法成功路径返回 `(data, cookie_dict, account_id)`（包括 `status == 1` 的"无数据"分支）；`_process_feed_index_data` / `_process_multi_feed_index_data` 增加 `account_id` 参数；`_process_task` 解包三元组并透传。

改完运行全局搜索确认没有遗漏的旧签名调用：

Run: `cd baidu-index-hunter-backend && grep -rn "process_multi_search_index_data\|process_multi_feed_index_data\|_get_key(" src/ tests/ | grep -v "account_id"`
Expected: 除定义行外无调用遗漏（tests 中若有旧签名调用一并更新）。

- [ ] **Step 5: AbSrUpdater 接收 account_id**

`ab_sr_updater.py`：顶部导入追加：

```python
from src.services.account_request_client import account_request_client
```

`update_ab_sr` 签名改为：

```python
    def update_ab_sr(self, account_id, max_retries=3):
        """
        更新ab_sr cookie（必须携带 account_id：账号、UA、Cookie 与出口代理保持一致，设计文档 §15）
        """
```

方法内 `response = requests.post(self.url, headers=headers, params=self.params, data=data_json, timeout=10)` 替换为：

```python
                response = account_request_client.post(
                    account_id, self.url, headers=headers, params=self.params,
                    data=data_json, timeout=10)
```

`cookie_service.py` 的 `update_ab_sr_for_all_accounts` 中：

```python
                    future = executor.submit(self.ab_sr_updater.update_ab_sr, account_id)
```

（原来是 `executor.submit(self.ab_sr_updater.update_ab_sr)`。）

- [ ] **Step 6: Cookie 单账号检测改走客户端且代理故障不封禁**

`cookie_service.py` 顶部导入追加：

```python
from src.services.account_request_client import account_request_client
from src.services.account_proxy_manager import BoundProxyUnavailableError
from src.services.account_request_client import PROXY_CONNECTION_ERRORS
```

`_test_single_cookie_logic` 中 `response = requests.get(url, headers=headers, timeout=10)` 替换为：

```python
            response = account_request_client.get(account_id, url, headers=headers, timeout=10)
```

并把方法末尾的 `except Exception as e:` 拆分为（其余逻辑不变）：

```python
        except (BoundProxyUnavailableError,) + PROXY_CONNECTION_ERRORS as e:
            # 代理线路故障：跳过本次检测，绝不封禁 Cookie（设计文档 §4.2/§11.4）
            log.warning(f"账号 {account_id} 代理不可用，跳过检测（不封禁）: {e}")
            return {
                "account_id": account_id,
                "status": -1,
                "message": "绑定代理不可用，已跳过检测",
                "is_valid": False,
                "action_taken": "无"
            }
        except Exception as e:
            log.error(f"Test error {account_id}: {e}")
            return {
                "account_id": account_id,
                "status": -1,
                "message": f"测试异常: {str(e)}",
                "is_valid": False,
                "action_taken": "永久封禁"
            }
```

- [ ] **Step 7: 需求图谱时间范围接口接入**

`word_graph_controller.py`：顶部导入追加：

```python
from src.services.account_request_client import account_request_client
from src.services.account_proxy_manager import BoundProxyUnavailableError
from src.core.constants.respond import ResponseCode
```

（`ResponseCode` 若已导入则跳过。）`response = requests.get(url, headers=headers, cookies=cookie_dict, params=params, timeout=15)` 替换为：

```python
        response = account_request_client.request(
            account_id, 'GET', url, headers=headers, cookies=cookie_dict,
            params=params, timeout=15)
```

并在 `try:` 的 `except Exception` 之前插入：

```python
    except BoundProxyUnavailableError as e:
        log.warning(f"获取需求图谱时间范围失败：账号线路不可用: {e}")
        return jsonify(ResponseFormatter.error(
            ResponseCode.PROXY_UNAVAILABLE, "绑定代理不可用，禁止直连")), 503
```

- [ ] **Step 8: 运行确认通过 + 回归**

Run: `cd baidu-index-hunter-backend && venv/Scripts/python -m pytest tests/test_identity_request_routes.py tests/test_proxy_binding_api.py -v`
Expected: PASS

- [ ] **Step 9: 提交**

```bash
cd baidu-index-hunter-backend
git add src/engine/processors/ src/engine/crypto/ab_sr_updater.py src/services/cookie_service.py src/api/v1/word_graph_controller.py src/engine/spider/search_index_crawler.py src/engine/spider/feed_index_crawler.py tests/test_identity_request_routes.py
git commit -m "feat: 解密密钥/ab_sr/Cookie检测/需求图谱时间范围全部接入账号代理"
```

---

### Task 9: AccountLifecycleRepository（删除/改名跨表事务）

**Files:**
- Create: `baidu-index-hunter-backend/src/data/repositories/account_lifecycle_repository.py`
- Modify: `baidu-index-hunter-backend/src/services/cookie_service.py`（`delete_by_account_id`、`update_account_id` 改走生命周期仓储）
- Test: `baidu-index-hunter-backend/tests/test_account_lifecycle.py`

**Interfaces:**
- Consumes: `CookieModel`、`AccountProxyBindingModel`、`session_scope`
- Produces: 单例 `account_lifecycle_repo`：
  - `delete_account(account_id: str) -> int`（同一事务删 Cookie+绑定，返回 Cookie 删除行数）
  - `rename_account(old_account_id: str, new_account_id: str) -> int`（同一事务改 Cookie+绑定，返回 Cookie 更新行数；目标账号已有绑定时因唯一键冲突事务回滚并抛异常）

- [ ] **Step 1: 写失败测试**

创建 `tests/test_account_lifecycle.py`：

```python
"""账号生命周期测试：删除/改名同步迁移绑定（设计文档 §8.4/§19-9/10）"""
import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import unittest
from contextlib import contextmanager
from unittest.mock import patch

from sqlmodel import SQLModel, Session
from sqlalchemy import create_engine

from src.data.models.cookie import CookieModel
from src.data.models.account_proxy_binding import AccountProxyBindingModel
import src.data.repositories.account_lifecycle_repository as lifecycle_mod
from src.data.repositories.cookie_repository import CookieRepository
from src.data.repositories.proxy_binding_repository import ProxyBindingRepository


def make_engine():
    engine = create_engine('sqlite:///:memory:')
    SQLModel.metadata.create_all(engine, tables=[
        CookieModel.__table__, AccountProxyBindingModel.__table__])

    @contextmanager
    def fake_scope():
        with Session(engine) as session:
            yield session

    # 三个仓储共用同一个内存库，验证跨表一致性
    import src.data.repositories.cookie_repository as cookie_repo_mod
    import src.data.repositories.proxy_binding_repository as binding_repo_mod
    lifecycle_mod.session_scope = fake_scope
    cookie_repo_mod.session_scope = fake_scope
    binding_repo_mod.session_scope = fake_scope
    return engine


class TestAccountLifecycle(unittest.TestCase):
    def setUp(self):
        self.engine = make_engine()
        self.lifecycle = lifecycle_mod.AccountLifecycleRepository()
        self.cookies = CookieRepository()
        self.bindings = ProxyBindingRepository()
        with Session(self.engine) as s:
            s.add(CookieModel(account_id='acc1', cookie_name='BAIDUID', cookie_value='v'))
            s.commit()
        self.bindings.upsert('acc1', 'http://1.2.3.4:8080')

    def test_delete_account_removes_cookies_and_binding(self):
        deleted = self.lifecycle.delete_account('acc1')
        self.assertEqual(deleted, 1)
        self.assertEqual(self.cookies.get_cookies_by_account_id('acc1'), [])
        self.assertIsNone(self.bindings.get_by_account('acc1'))

    def test_delete_unknown_account_returns_zero(self):
        self.assertEqual(self.lifecycle.delete_account('ghost'), 0)

    def test_rename_account_migrates_binding(self):
        updated = self.lifecycle.rename_account('acc1', 'acc2')
        self.assertEqual(updated, 1)
        self.assertIsNone(self.bindings.get_by_account('acc1'))
        self.assertEqual(self.bindings.get_by_account('acc2').proxy_url, 'http://1.2.3.4:8080')
        self.assertEqual(len(self.cookies.get_cookies_by_account_id('acc2')), 1)

    def test_rename_without_binding_still_works(self):
        self.bindings.delete('acc1')
        self.assertEqual(self.lifecycle.rename_account('acc1', 'acc2'), 1)


class TestServiceWiring(unittest.TestCase):
    def test_delete_service_invalidates_proxy_cache_after_commit(self):
        """事务提交后同步内存缓存（设计文档 §8.4）"""
        from src.services.cookie_service import cookie_service
        from src.services.account_proxy_manager import account_proxy_manager
        with patch.object(lifecycle_mod.AccountLifecycleRepository, 'delete_account',
                          return_value=3) as del_mock, \
             patch.object(type(account_proxy_manager), 'invalidate_account') as inv:
            cookie_service.delete_by_account_id('acc1')
        del_mock.assert_called_once_with('acc1')
        inv.assert_called_once_with('acc1')


if __name__ == '__main__':
    unittest.main()
```

- [ ] **Step 2: 运行确认失败**

Run: `cd baidu-index-hunter-backend && venv/Scripts/python -m pytest tests/test_account_lifecycle.py -v`
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现生命周期仓储**

创建 `src/data/repositories/account_lifecycle_repository.py`：

```python
"""
账号生命周期仓储：Cookie 与代理绑定的跨表一致操作（设计文档 §8.4）
事务提交后，调用方负责同步 Redis Cookie 数据与代理内存缓存。
"""
from sqlalchemy import update, delete as sa_delete
from sqlmodel import Session

from src.data.database import session_scope
from src.data.models.cookie import CookieModel
from src.data.models.account_proxy_binding import AccountProxyBindingModel


class AccountLifecycleRepository:
    def delete_account(self, account_id: str) -> int:
        """同一事务删除该账号的 Cookie 与代理绑定，返回删除的 Cookie 行数"""
        with session_scope() as session:
            deleted = session.exec(sa_delete(CookieModel).where(
                CookieModel.account_id == account_id))
            session.exec(sa_delete(AccountProxyBindingModel).where(
                AccountProxyBindingModel.account_id == account_id))
            session.commit()
            return deleted.rowcount

    def rename_account(self, old_account_id: str, new_account_id: str) -> int:
        """同一事务更新该账号 Cookie 与绑定的 account_id，返回更新的 Cookie 行数。
        目标账号已存在绑定时唯一键冲突使事务回滚并抛出异常（由上层转为接口错误）。"""
        with session_scope() as session:
            updated = session.exec(update(CookieModel).where(
                CookieModel.account_id == old_account_id).values(account_id=new_account_id))
            session.exec(update(AccountProxyBindingModel).where(
                AccountProxyBindingModel.account_id == old_account_id).values(account_id=new_account_id))
            session.commit()
            return updated.rowcount


# 全局单例
account_lifecycle_repo = AccountLifecycleRepository()
```

- [ ] **Step 4: cookie_service 接入**

`src/services/cookie_service.py` 顶部导入追加：

```python
from src.data.repositories.account_lifecycle_repository import account_lifecycle_repo
from src.services.account_proxy_manager import account_proxy_manager
```

`delete_by_account_id` 中 `deleted_count = self.repo.delete_by_account_id(account_id)` 替换为：

```python
            deleted_count = account_lifecycle_repo.delete_account(account_id)
```

并把以下这行插入到方法体层级（与 `try:` 同缩进，即不受 `if deleted_count > 0` 限制）、`return deleted_count` 之前：

```python
            # 数据库事务提交后同步代理内存缓存（设计文档 §8.4）
            account_proxy_manager.invalidate_account(account_id)
```

`update_account_id` 中 `updated_count = self.repo.update_account_id(old_account_id, new_account_id)` 替换为：

```python
            updated_count = account_lifecycle_repo.rename_account(old_account_id, new_account_id)
```

并在 `return updated_count` 之前追加：

```python
            if updated_count > 0:
                account_proxy_manager.invalidate_account(old_account_id)
                account_proxy_manager.invalidate_account(new_account_id)
```

- [ ] **Step 5: 运行确认通过 + 回归**

Run: `cd baidu-index-hunter-backend && venv/Scripts/python -m pytest tests/test_account_lifecycle.py tests/test_cookie_service_logic.py tests/test_cookie_api.py -v`
Expected: PASS（若 `test_cookie_service_logic.py` 直接 mock 了 `repo.delete_by_account_id`，把 mock 目标改为 `account_lifecycle_repo.delete_account`）

- [ ] **Step 6: 提交**

```bash
cd baidu-index-hunter-backend
git add src/data/repositories/account_lifecycle_repository.py src/services/cookie_service.py tests/test_account_lifecycle.py
git commit -m "feat: 账号删除/改名在同一事务内迁移代理绑定"
```

---

### Task 10: 前端依赖 + 绑定对话框组件 + i18n 文案

**Files:**
- Modify: `baidu-index-hunter-frontend/package.json`（安装 `@iconify/vue`）
- Create: `baidu-index-hunter-frontend/src/components/ProxyBindingDialog.vue`
- Modify: 9 个语言文件 `src/i18n/locales/{zh_CN,zh-TW,en,ja,ko,ru,fr,de,es}.js`

**Interfaces:**
- Consumes: 后端 Task 5 的三个接口（PUT/DELETE `/admin/cookie/proxy-binding/{account_id}`、POST `/admin/cookie/proxy-binding/test`）
- Produces: `ProxyBindingDialog` 组件，props：`modelValue: boolean`、`accountId: string`、`currentDisplayUrl: string | null`；emits：`update:modelValue`、`bound`（保存成功后触发，父组件刷新列表）。i18n key 前缀 `views.cookiemanager.proxy.*`（Task 11 使用）

- [ ] **Step 1: 安装 @iconify/vue**

Run: `cd baidu-index-hunter-frontend && npm install @iconify/vue@^4.1.2`
Expected: package.json dependencies 出现 `@iconify/vue`，package-lock.json 更新。

- [ ] **Step 2: 添加 i18n 文案（9 个语言文件全部追加）**

每个语言文件的 `views.cookiemanager.*` 区域附近追加对应键。各语言完整键值如下（key 相同，值按语言）。

`zh_CN.js`：

```js
  "views.cookiemanager.proxy.column": "绑定代理",
  "views.cookiemanager.proxy.add": "添加代理",
  "views.cookiemanager.proxy.change": "更换",
  "views.cookiemanager.proxy.unbind": "解除",
  "views.cookiemanager.proxy.unavailable": "暂不可用",
  "views.cookiemanager.proxy.bindTitle": "绑定代理",
  "views.cookiemanager.proxy.accountLabel": "账号",
  "views.cookiemanager.proxy.urlLabel": "代理地址",
  "views.cookiemanager.proxy.urlPlaceholder": "http://user:pass@1.2.3.4:8080 或 socks5://1.2.3.4:1080",
  "views.cookiemanager.proxy.currentLabel": "当前代理",
  "views.cookiemanager.proxy.urlRequired": "请输入代理地址",
  "views.cookiemanager.proxy.test": "测试连接",
  "views.cookiemanager.proxy.save": "保存绑定",
  "views.cookiemanager.proxy.cancel": "取消",
  "views.cookiemanager.proxy.testOk": "连接成功，耗时 {ms} ms",
  "views.cookiemanager.proxy.testError": "连接失败：{error}",
  "views.cookiemanager.proxy.testFailed": "测试请求失败",
  "views.cookiemanager.proxy.bound": "代理绑定成功",
  "views.cookiemanager.proxy.saveFailed": "保存失败",
  "views.cookiemanager.proxy.unbound": "已解除绑定，账号将直连",
  "views.cookiemanager.proxy.unbindConfirm": "解除后账号会直连。确定继续吗？",
```

`zh-TW.js`：

```js
  "views.cookiemanager.proxy.column": "綁定代理",
  "views.cookiemanager.proxy.add": "新增代理",
  "views.cookiemanager.proxy.change": "更換",
  "views.cookiemanager.proxy.unbind": "解除",
  "views.cookiemanager.proxy.unavailable": "暫不可用",
  "views.cookiemanager.proxy.bindTitle": "綁定代理",
  "views.cookiemanager.proxy.accountLabel": "帳號",
  "views.cookiemanager.proxy.urlLabel": "代理位址",
  "views.cookiemanager.proxy.urlPlaceholder": "http://user:pass@1.2.3.4:8080 或 socks5://1.2.3.4:1080",
  "views.cookiemanager.proxy.currentLabel": "目前代理",
  "views.cookiemanager.proxy.urlRequired": "請輸入代理位址",
  "views.cookiemanager.proxy.test": "測試連線",
  "views.cookiemanager.proxy.save": "儲存綁定",
  "views.cookiemanager.proxy.cancel": "取消",
  "views.cookiemanager.proxy.testOk": "連線成功，耗時 {ms} ms",
  "views.cookiemanager.proxy.testError": "連線失敗：{error}",
  "views.cookiemanager.proxy.testFailed": "測試請求失敗",
  "views.cookiemanager.proxy.bound": "代理綁定成功",
  "views.cookiemanager.proxy.saveFailed": "儲存失敗",
  "views.cookiemanager.proxy.unbound": "已解除綁定，帳號將直連",
  "views.cookiemanager.proxy.unbindConfirm": "解除後帳號會直連。確定繼續嗎？",
```

`en.js`：

```js
  "views.cookiemanager.proxy.column": "Bound Proxy",
  "views.cookiemanager.proxy.add": "Add Proxy",
  "views.cookiemanager.proxy.change": "Change",
  "views.cookiemanager.proxy.unbind": "Unbind",
  "views.cookiemanager.proxy.unavailable": "Unavailable",
  "views.cookiemanager.proxy.bindTitle": "Bind Proxy",
  "views.cookiemanager.proxy.accountLabel": "Account",
  "views.cookiemanager.proxy.urlLabel": "Proxy URL",
  "views.cookiemanager.proxy.urlPlaceholder": "http://user:pass@1.2.3.4:8080 or socks5://1.2.3.4:1080",
  "views.cookiemanager.proxy.currentLabel": "Current Proxy",
  "views.cookiemanager.proxy.urlRequired": "Please enter a proxy URL",
  "views.cookiemanager.proxy.test": "Test Connection",
  "views.cookiemanager.proxy.save": "Save Binding",
  "views.cookiemanager.proxy.cancel": "Cancel",
  "views.cookiemanager.proxy.testOk": "Connected in {ms} ms",
  "views.cookiemanager.proxy.testError": "Connection failed: {error}",
  "views.cookiemanager.proxy.testFailed": "Test request failed",
  "views.cookiemanager.proxy.bound": "Proxy bound successfully",
  "views.cookiemanager.proxy.saveFailed": "Save failed",
  "views.cookiemanager.proxy.unbound": "Binding removed; the account will connect directly",
  "views.cookiemanager.proxy.unbindConfirm": "The account will connect directly after unbinding. Continue?",
```

`ja.js`：

```js
  "views.cookiemanager.proxy.column": "バインドプロキシ",
  "views.cookiemanager.proxy.add": "プロキシを追加",
  "views.cookiemanager.proxy.change": "変更",
  "views.cookiemanager.proxy.unbind": "解除",
  "views.cookiemanager.proxy.unavailable": "利用不可",
  "views.cookiemanager.proxy.bindTitle": "プロキシをバインド",
  "views.cookiemanager.proxy.accountLabel": "アカウント",
  "views.cookiemanager.proxy.urlLabel": "プロキシURL",
  "views.cookiemanager.proxy.urlPlaceholder": "http://user:pass@1.2.3.4:8080 または socks5://1.2.3.4:1080",
  "views.cookiemanager.proxy.currentLabel": "現在のプロキシ",
  "views.cookiemanager.proxy.urlRequired": "プロキシURLを入力してください",
  "views.cookiemanager.proxy.test": "接続テスト",
  "views.cookiemanager.proxy.save": "バインドを保存",
  "views.cookiemanager.proxy.cancel": "キャンセル",
  "views.cookiemanager.proxy.testOk": "接続成功、{ms} ms",
  "views.cookiemanager.proxy.testError": "接続失敗：{error}",
  "views.cookiemanager.proxy.testFailed": "テストリクエスト失敗",
  "views.cookiemanager.proxy.bound": "プロキシをバインドしました",
  "views.cookiemanager.proxy.saveFailed": "保存に失敗しました",
  "views.cookiemanager.proxy.unbound": "バインドを解除しました。アカウントは直接接続します",
  "views.cookiemanager.proxy.unbindConfirm": "解除するとアカウントは直接接続になります。続行しますか？",
```

`ko.js`：

```js
  "views.cookiemanager.proxy.column": "프록시 바인딩",
  "views.cookiemanager.proxy.add": "프록시 추가",
  "views.cookiemanager.proxy.change": "변경",
  "views.cookiemanager.proxy.unbind": "해제",
  "views.cookiemanager.proxy.unavailable": "사용 불가",
  "views.cookiemanager.proxy.bindTitle": "프록시 바인딩",
  "views.cookiemanager.proxy.accountLabel": "계정",
  "views.cookiemanager.proxy.urlLabel": "프록시 주소",
  "views.cookiemanager.proxy.urlPlaceholder": "http://user:pass@1.2.3.4:8080 또는 socks5://1.2.3.4:1080",
  "views.cookiemanager.proxy.currentLabel": "현재 프록시",
  "views.cookiemanager.proxy.urlRequired": "프록시 주소를 입력하세요",
  "views.cookiemanager.proxy.test": "연결 테스트",
  "views.cookiemanager.proxy.save": "바인딩 저장",
  "views.cookiemanager.proxy.cancel": "취소",
  "views.cookiemanager.proxy.testOk": "연결 성공, {ms} ms",
  "views.cookiemanager.proxy.testError": "연결 실패: {error}",
  "views.cookiemanager.proxy.testFailed": "테스트 요청 실패",
  "views.cookiemanager.proxy.bound": "프록시가 바인딩되었습니다",
  "views.cookiemanager.proxy.saveFailed": "저장 실패",
  "views.cookiemanager.proxy.unbound": "바인딩이 해제되었습니다. 계정은 직접 연결됩니다",
  "views.cookiemanager.proxy.unbindConfirm": "해제하면 계정이 직접 연결됩니다. 계속하시겠습니까?",
```

`ru.js`：

```js
  "views.cookiemanager.proxy.column": "Прокси аккаунта",
  "views.cookiemanager.proxy.add": "Добавить прокси",
  "views.cookiemanager.proxy.change": "Изменить",
  "views.cookiemanager.proxy.unbind": "Отвязать",
  "views.cookiemanager.proxy.unavailable": "Недоступен",
  "views.cookiemanager.proxy.bindTitle": "Привязка прокси",
  "views.cookiemanager.proxy.accountLabel": "Аккаунт",
  "views.cookiemanager.proxy.urlLabel": "Адрес прокси",
  "views.cookiemanager.proxy.urlPlaceholder": "http://user:pass@1.2.3.4:8080 или socks5://1.2.3.4:1080",
  "views.cookiemanager.proxy.currentLabel": "Текущий прокси",
  "views.cookiemanager.proxy.urlRequired": "Введите адрес прокси",
  "views.cookiemanager.proxy.test": "Проверить соединение",
  "views.cookiemanager.proxy.save": "Сохранить",
  "views.cookiemanager.proxy.cancel": "Отмена",
  "views.cookiemanager.proxy.testOk": "Соединение успешно, {ms} мс",
  "views.cookiemanager.proxy.testError": "Ошибка соединения: {error}",
  "views.cookiemanager.proxy.testFailed": "Ошибка тестового запроса",
  "views.cookiemanager.proxy.bound": "Прокси привязан",
  "views.cookiemanager.proxy.saveFailed": "Не удалось сохранить",
  "views.cookiemanager.proxy.unbound": "Привязка снята, аккаунт будет использовать прямое соединение",
  "views.cookiemanager.proxy.unbindConfirm": "После отвязки аккаунт будет подключаться напрямую. Продолжить?",
```

`fr.js`：

```js
  "views.cookiemanager.proxy.column": "Proxy lié",
  "views.cookiemanager.proxy.add": "Ajouter un proxy",
  "views.cookiemanager.proxy.change": "Modifier",
  "views.cookiemanager.proxy.unbind": "Dissocier",
  "views.cookiemanager.proxy.unavailable": "Indisponible",
  "views.cookiemanager.proxy.bindTitle": "Lier un proxy",
  "views.cookiemanager.proxy.accountLabel": "Compte",
  "views.cookiemanager.proxy.urlLabel": "Adresse du proxy",
  "views.cookiemanager.proxy.urlPlaceholder": "http://user:pass@1.2.3.4:8080 ou socks5://1.2.3.4:1080",
  "views.cookiemanager.proxy.currentLabel": "Proxy actuel",
  "views.cookiemanager.proxy.urlRequired": "Veuillez saisir une adresse de proxy",
  "views.cookiemanager.proxy.test": "Tester la connexion",
  "views.cookiemanager.proxy.save": "Enregistrer",
  "views.cookiemanager.proxy.cancel": "Annuler",
  "views.cookiemanager.proxy.testOk": "Connexion réussie en {ms} ms",
  "views.cookiemanager.proxy.testError": "Échec de connexion : {error}",
  "views.cookiemanager.proxy.testFailed": "Échec de la requête de test",
  "views.cookiemanager.proxy.bound": "Proxy lié avec succès",
  "views.cookiemanager.proxy.saveFailed": "Échec de l'enregistrement",
  "views.cookiemanager.proxy.unbound": "Liaison supprimée ; le compte se connectera en direct",
  "views.cookiemanager.proxy.unbindConfirm": "Après la dissociation, le compte se connectera en direct. Continuer ?",
```

`de.js`：

```js
  "views.cookiemanager.proxy.column": "Gebundener Proxy",
  "views.cookiemanager.proxy.add": "Proxy hinzufügen",
  "views.cookiemanager.proxy.change": "Ändern",
  "views.cookiemanager.proxy.unbind": "Lösen",
  "views.cookiemanager.proxy.unavailable": "Nicht verfügbar",
  "views.cookiemanager.proxy.bindTitle": "Proxy binden",
  "views.cookiemanager.proxy.accountLabel": "Konto",
  "views.cookiemanager.proxy.urlLabel": "Proxy-Adresse",
  "views.cookiemanager.proxy.urlPlaceholder": "http://user:pass@1.2.3.4:8080 oder socks5://1.2.3.4:1080",
  "views.cookiemanager.proxy.currentLabel": "Aktueller Proxy",
  "views.cookiemanager.proxy.urlRequired": "Bitte Proxy-Adresse eingeben",
  "views.cookiemanager.proxy.test": "Verbindung testen",
  "views.cookiemanager.proxy.save": "Speichern",
  "views.cookiemanager.proxy.cancel": "Abbrechen",
  "views.cookiemanager.proxy.testOk": "Verbindung erfolgreich, {ms} ms",
  "views.cookiemanager.proxy.testError": "Verbindungsfehler: {error}",
  "views.cookiemanager.proxy.testFailed": "Testanfrage fehlgeschlagen",
  "views.cookiemanager.proxy.bound": "Proxy erfolgreich gebunden",
  "views.cookiemanager.proxy.saveFailed": "Speichern fehlgeschlagen",
  "views.cookiemanager.proxy.unbound": "Bindung aufgehoben; das Konto verbindet sich direkt",
  "views.cookiemanager.proxy.unbindConfirm": "Nach dem Lösen verbindet sich das Konto direkt. Fortfahren?",
```

`es.js`：

```js
  "views.cookiemanager.proxy.column": "Proxy vinculado",
  "views.cookiemanager.proxy.add": "Añadir proxy",
  "views.cookiemanager.proxy.change": "Cambiar",
  "views.cookiemanager.proxy.unbind": "Desvincular",
  "views.cookiemanager.proxy.unavailable": "No disponible",
  "views.cookiemanager.proxy.bindTitle": "Vincular proxy",
  "views.cookiemanager.proxy.accountLabel": "Cuenta",
  "views.cookiemanager.proxy.urlLabel": "Dirección del proxy",
  "views.cookiemanager.proxy.urlPlaceholder": "http://user:pass@1.2.3.4:8080 o socks5://1.2.3.4:1080",
  "views.cookiemanager.proxy.currentLabel": "Proxy actual",
  "views.cookiemanager.proxy.urlRequired": "Introduzca una dirección de proxy",
  "views.cookiemanager.proxy.test": "Probar conexión",
  "views.cookiemanager.proxy.save": "Guardar",
  "views.cookiemanager.proxy.cancel": "Cancelar",
  "views.cookiemanager.proxy.testOk": "Conexión correcta en {ms} ms",
  "views.cookiemanager.proxy.testError": "Error de conexión: {error}",
  "views.cookiemanager.proxy.testFailed": "Error en la solicitud de prueba",
  "views.cookiemanager.proxy.bound": "Proxy vinculado correctamente",
  "views.cookiemanager.proxy.saveFailed": "Error al guardar",
  "views.cookiemanager.proxy.unbound": "Vinculación eliminada; la cuenta se conectará directamente",
  "views.cookiemanager.proxy.unbindConfirm": "Tras desvincular, la cuenta se conectará directamente. ¿Continuar?",
```

- [ ] **Step 3: 创建 ProxyBindingDialog.vue**

创建 `src/components/ProxyBindingDialog.vue`（对话框字段只有只读账号 ID + 单行代理地址；更换时只展示脱敏地址不回填，spec §12.1）：

```vue
<script setup lang="ts">
// @ts-nocheck
import { ref, reactive, watch } from "vue";
import { useI18n } from "vue-i18n";
import { ElMessage } from "element-plus";
import { Icon } from "@iconify/vue";
import axios from "axios";
import { apiBaseUrl } from "@/config/api";

const props = defineProps<{
  modelValue: boolean;
  accountId: string;
  currentDisplayUrl: string | null;
}>();
const emit = defineEmits(["update:modelValue", "bound"]);

const { t: $t } = useI18n();
const proxyForm = reactive({ proxy_url: "" });
const testing = ref(false);
const saving = ref(false);
const testResult = ref(null as any);

watch(
  () => props.modelValue,
  (visible) => {
    if (visible) {
      proxyForm.proxy_url = "";
      testResult.value = null;
    }
  },
);

const close = () => emit("update:modelValue", false);

const testConnection = async () => {
  if (!proxyForm.proxy_url.trim()) {
    ElMessage.warning($t("views.cookiemanager.proxy.urlRequired"));
    return;
  }
  testing.value = true;
  testResult.value = null;
  try {
    const response = await axios.post(
      `${apiBaseUrl}/admin/cookie/proxy-binding/test`,
      { account_id: props.accountId, proxy_url: proxyForm.proxy_url.trim() },
    );
    if (response.data.code === 10000) {
      testResult.value = response.data.data;
    } else {
      ElMessage.error(response.data.msg);
    }
  } catch (error) {
    ElMessage.error($t("views.cookiemanager.proxy.testFailed"));
  } finally {
    testing.value = false;
  }
};

const saveBinding = async () => {
  if (!proxyForm.proxy_url.trim()) {
    ElMessage.warning($t("views.cookiemanager.proxy.urlRequired"));
    return;
  }
  saving.value = true;
  try {
    const response = await axios.put(
      `${apiBaseUrl}/admin/cookie/proxy-binding/${encodeURIComponent(props.accountId)}`,
      { proxy_url: proxyForm.proxy_url.trim() },
    );
    if (response.data.code === 10000) {
      ElMessage.success($t("views.cookiemanager.proxy.bound"));
      emit("bound");
      close();
    } else {
      ElMessage.error(response.data.msg);
    }
  } catch (error) {
    ElMessage.error($t("views.cookiemanager.proxy.saveFailed"));
  } finally {
    saving.value = false;
  }
};
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    :title="$t('views.cookiemanager.proxy.bindTitle')"
    width="520px"
    destroy-on-close
    @update:model-value="emit('update:modelValue', $event)"
  >
    <el-form label-width="110px">
      <el-form-item :label="$t('views.cookiemanager.proxy.accountLabel')">
        <el-input :model-value="accountId" disabled />
      </el-form-item>
      <el-form-item :label="$t('views.cookiemanager.proxy.urlLabel')">
        <el-input
          v-model="proxyForm.proxy_url"
          :placeholder="$t('views.cookiemanager.proxy.urlPlaceholder')"
          clearable
        />
      </el-form-item>
      <el-form-item
        v-if="currentDisplayUrl"
        :label="$t('views.cookiemanager.proxy.currentLabel')"
      >
        <span class="current-proxy">{{ currentDisplayUrl }}</span>
      </el-form-item>
    </el-form>
    <el-alert
      v-if="testResult"
      :type="testResult.success ? 'success' : 'error'"
      :closable="false"
      class="test-result"
    >
      <template #title>
        <span v-if="testResult.success">{{
          $t("views.cookiemanager.proxy.testOk", { ms: testResult.elapsed_ms })
        }}</span>
        <span v-else>{{
          $t("views.cookiemanager.proxy.testError", {
            error: testResult.error || "",
          })
        }}</span>
      </template>
      <div class="test-url">{{ testResult.display_url }}</div>
    </el-alert>
    <template #footer>
      <el-button @click="close">{{
        $t("views.cookiemanager.proxy.cancel")
      }}</el-button>
      <el-button :loading="testing" @click="testConnection">
        <Icon icon="mdi:connection" />&nbsp;{{
          $t("views.cookiemanager.proxy.test")
        }}</el-button
      >
      <el-button type="primary" :loading="saving" @click="saveBinding">
        <Icon icon="mdi:lan-connect" />&nbsp;{{
          $t("views.cookiemanager.proxy.save")
        }}</el-button
      >
    </template>
  </el-dialog>
</template>

<style scoped>
.current-proxy {
  font-family: monospace;
  color: var(--el-text-color-secondary);
  word-break: break-all;
}
.test-result {
  margin-top: 8px;
}
.test-url {
  font-family: monospace;
  font-size: 12px;
  word-break: break-all;
}
</style>
```

- [ ] **Step 4: 构建验证**

Run: `cd baidu-index-hunter-frontend && npm run build`
Expected: 构建成功（新增文件无引用错误）。

- [ ] **Step 5: 提交**

```bash
cd baidu-index-hunter-frontend
git add package.json package-lock.json src/components/ProxyBindingDialog.vue src/i18n/locales/
git commit -m "feat: 代理绑定对话框组件与九语言文案"
```

---

### Task 11: 前端列表列与交互接入

**Files:**
- Modify: `baidu-index-hunter-frontend/src/views/CookieManager.vue`

**Interfaces:**
- Consumes: `ProxyBindingDialog`（Task 10）、列表项字段 `proxy_binding: {is_bound, display_url, scheme, status, cooldown_until}`（Task 5）
- Produces: Cookie 管理表新增"绑定代理"列（位于账号状态列与到期时间列之间，spec §12）

- [ ] **Step 1: script 区新增状态与处理函数**

在 `CookieManager.vue` 的 `<script setup>` 中（`updateAbSr` 函数之后）追加：

```ts
// ===== 账号代理绑定 =====
import ProxyBindingDialog from "@/components/ProxyBindingDialog.vue";
import { Icon } from "@iconify/vue";

const proxyDialogVisible = ref(false);
const proxyDialogAccount = ref("");
const proxyDialogCurrent = ref<string | null>(null);

// 打开绑定/更换对话框（更换时只展示脱敏地址，不回填原始密码）
const openProxyDialog = (row: any) => {
  proxyDialogAccount.value = row.account_id;
  proxyDialogCurrent.value =
    row.proxy_binding && row.proxy_binding.is_bound
      ? row.proxy_binding.display_url
      : null;
  proxyDialogVisible.value = true;
};

// 解除绑定：确认后账号才恢复直连（设计文档 §12.2）
const unbindProxy = async (row: any) => {
  try {
    await ElMessageBox.confirm(
      $t("views.cookiemanager.proxy.unbindConfirm"),
      $t("views.cookiemanager.proxy.column"),
      {
        confirmButtonText: $t("views.cookiemanager.proxy.unbind"),
        cancelButtonText: $t("views.cookiemanager.proxy.cancel"),
        type: "warning",
      },
    );
    const response = await axios.delete(
      `${apiBaseUrl}/admin/cookie/proxy-binding/${encodeURIComponent(row.account_id)}`,
    );
    if (response.data.code === 10000) {
      ElMessage.success($t("views.cookiemanager.proxy.unbound"));
      loadCookies();
    } else {
      ElMessage.error(response.data.msg);
    }
  } catch (error: any) {
    if (error !== "cancel") {
      console.error("解除代理绑定失败", error);
      ElMessage.error($t("views.cookiemanager.proxy.saveFailed"));
    }
  }
};
```

（`import` 语句按项目风格放到文件顶部 import 区，与现有 `import CookieUsageChart ...` 并列。）

- [ ] **Step 2: template 表格插入"绑定代理"列**

在 Cookie 列表 `<el-table>` 中，账号状态列（`:label="$t('views.cookiemanager.w5f1e1')"`，约 2704 行）之后、到期时间列（`:label="$t('views.cookiemanager.8j8u6u')"`，约 2715 行）之前插入：

```vue
            <el-table-column
              :label="$t('views.cookiemanager.proxy.column')"
              width="220"
            >
              <template #default="scope">
                <div
                  v-if="
                    scope.row.proxy_binding && scope.row.proxy_binding.is_bound
                  "
                  class="proxy-cell"
                >
                  <el-tooltip
                    :content="scope.row.proxy_binding.display_url"
                    placement="top"
                    :hide-after="0"
                  >
                    <span class="proxy-url">{{
                      scope.row.proxy_binding.display_url
                    }}</span>
                  </el-tooltip>
                  <el-tag
                    v-if="scope.row.proxy_binding.status === 'cooling_down'"
                    size="small"
                    type="warning"
                  >
                    <Icon icon="mdi:connection" />&nbsp;{{
                      $t("views.cookiemanager.proxy.unavailable")
                    }}
                  </el-tag>
                  <el-button
                    v-else
                    link
                    type="primary"
                    size="small"
                    @click="openProxyDialog(scope.row)"
                  >
                    <Icon icon="mdi:swap-horizontal" />&nbsp;{{
                      $t("views.cookiemanager.proxy.change")
                    }}
                  </el-button>
                  <el-button
                    link
                    type="danger"
                    size="small"
                    @click="unbindProxy(scope.row)"
                  >
                    <Icon icon="mdi:link-off" />&nbsp;{{
                      $t("views.cookiemanager.proxy.unbind")
                    }}
                  </el-button>
                </div>
                <el-button
                  v-else
                  link
                  type="primary"
                  size="small"
                  @click="openProxyDialog(scope.row)"
                >
                  <Icon icon="mdi:lan-connect" />&nbsp;{{
                    $t("views.cookiemanager.proxy.add")
                  }}
                </el-button>
              </template>
            </el-table-column>
```

并在该列 `<el-table-column ... sortable>`（到期时间列）结束后无需其他改动——`loadCookies` 已经原样保留后端新增的 `proxy_binding` 字段（`...item` 展开）。

- [ ] **Step 3: template 挂载对话框**

在模板末尾（`</el-row>` 之后、Cookie 使用量图表卡片之前）追加：

```vue
    <!-- 绑定/更换代理对话框 -->
    <ProxyBindingDialog
      v-model="proxyDialogVisible"
      :account-id="proxyDialogAccount"
      :current-display-url="proxyDialogCurrent"
      @bound="loadCookies"
    />
```

并在 `<style>` 区追加：

```css
.proxy-cell {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
}
.proxy-url {
  font-family: monospace;
  font-size: 12px;
  max-width: 120px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
```

- [ ] **Step 4: 构建验证**

Run: `cd baidu-index-hunter-frontend && npm run build`
Expected: 构建成功。

- [ ] **Step 5: 提交**

```bash
cd baidu-index-hunter-frontend
git add src/views/CookieManager.vue
git commit -m "feat: Cookie管理页新增绑定代理列与绑定/更换/解除交互"
```

---

### Task 12: 旧代理池清理 + 启动警告 + 配置/文档更新 + 全量回归

**Files:**
- Delete: `baidu-index-hunter-backend/src/services/proxy_manager.py`
- Modify: `baidu-index-hunter-backend/src/engine/spider/base_crawler.py`（删除 `_get_proxies` / `_report_proxy_result` 与 `proxy_manager` 导入）
- Modify: `baidu-index-hunter-backend/src/core/config.py`（删除 SPIDER_CONFIG 中 proxy_* 五项，`proxy_max_failures`/`proxy_cooldown` 一并删除）
- Modify: `baidu-index-hunter-backend/config/.env.example`（删除 SPIDER_PROXY_* 配置块，约 101-108 行）
- Modify: `baidu-index-hunter-backend/src/services/config_service.py`（删除默认配置 `'spider.proxy_enabled': False,`，约 167 行）
- Modify: `baidu-index-hunter-backend/app.py`（启动时旧配置脱敏警告）
- Modify: `baidu-index-hunter-frontend/src/views/Settings.vue`（删除 `spider.proxy_enabled` / `spider.proxy_url` 相关行，约 161-162 行）
- Modify: `README.md` / `README_EN.md`（新增"账号代理绑定"说明小节）
- Test: 无新测试文件；运行全量回归

**Interfaces:**
- Consumes: Task 1-11 全部
- Produces: 旧动态代理池完全退出运行链路（spec §2 目标 10 / §17 / §21）

- [ ] **Step 1: 确认旧代理池已无运行时引用**

Run: `cd baidu-index-hunter-backend && grep -rn "proxy_manager\|_get_proxies\|_report_proxy_result\|SPIDER_PROXY" src/ | grep -v "account_proxy_manager" | grep -v account_request_client`
Expected: 只剩 `src/services/proxy_manager.py` 自身、`base_crawler.py` 的旧 helper、`config.py`、`config_service.py`。若有其他残留，先按 Task 7 模式迁移再继续。

- [ ] **Step 2: 删除旧代码**

1）`git rm baidu-index-hunter-backend/src/services/proxy_manager.py`
2）`base_crawler.py`：删除 `from src.services.proxy_manager import proxy_manager` 导入，删除 `_get_proxies` 与 `_report_proxy_result` 两个方法。
3）`config.py`：删除 SPIDER_CONFIG 中的 `proxy_enabled` / `proxy_url` / `proxy_auth` / `proxy_max_failures` / `proxy_cooldown` / `proxy_bind_size` 六行。
4）`config_service.py`：删除 `'spider.proxy_enabled': False,` 行。
5）`config/.env.example`：删除 SPIDER_PROXY 配置块及注释（约 101-108 行）。
6）`Settings.vue`：删除 `'spider.proxy_enabled'` / `'spider.proxy_url'` 两行 label 映射，并搜索模板中渲染这两项的表单行一并删除：

Run: `cd baidu-index-hunter-frontend && grep -n "proxy_enabled\|proxy_url" src/views/Settings.vue`
对每处输出确认后删除对应 UI 行。

- [ ] **Step 3: 启动时旧配置脱敏警告（spec §17）**

`app.py` 顶部导入追加：

```python
from src.utils.proxy_url import mask_proxy_url, normalize_proxy_url
```

在 `create_app()` 中 `init_app_data()` 调用之后追加：

```python
    # 旧代理池已下线：检测到旧环境变量时仅记录脱敏警告（设计文档 §17）
    legacy_pool = [u.strip() for u in os.getenv('SPIDER_PROXY_URL', '').split(',') if u.strip()]
    if os.getenv('SPIDER_PROXY_ENABLED', '').lower() == 'true' or legacy_pool:
        masked = ', '.join(mask_proxy_url(normalize_proxy_url(u)) for u in legacy_pool) or '(空)'
        log.warning(
            "检测到旧版代理池环境变量（SPIDER_PROXY_*），该功能已下线且不会生效；"
            f"旧内存绑定无法自动迁移，请在 Cookie 管理页面重新为账号绑定代理。旧池: {masked}")
```

- [ ] **Step 4: 更新使用文档**

在 `README.md` 的 Cookie 管理相关章节之后新增小节（`README_EN.md` 放对应英文版）：

```markdown
## 账号代理绑定

在「Cookie 管理」页面为每个账号绑定一个固定代理：

- 点击列表中的「添加代理」输入代理地址，支持 `http://`、`https://`、`socks5://`（自动按 `socks5h` 处理，DNS 经代理解析）；省略协议时默认 `http://`。
- 「测试连接」只验证连通性，不会保存；「保存绑定」立即生效，无需重启服务。
- 已绑定账号的所有百度请求都走该代理；代理故障时任务会跳过该账号并进入冷却（10 分钟），绝不回退直连，也不会误封 Cookie。
- 解除绑定后账号恢复本机直连。绑定关系保存在 `account_proxy_bindings` 表，重启不丢失。
- 旧版 `SPIDER_PROXY_*` 环境变量代理池已移除；升级后请在页面重新绑定。
```

- [ ] **Step 5: 后端全量回归**

Run: `cd baidu-index-hunter-backend && venv/Scripts/python -m pytest tests/ -v`
Expected: 全部 PASS。若有个别用例引用了已删除的 `proxy_manager`，删除或改写该用例并在 commit 信息注明。

- [ ] **Step 6: 前端构建回归**

Run: `cd baidu-index-hunter-frontend && npm run build`
Expected: 构建成功。

- [ ] **Step 7: 启动冒烟（人工）**

Run: `./start.sh`（或按项目启动方式），打开 Cookie 管理页面：
- 列表出现"绑定代理"列，未绑定账号显示"添加代理"；
- 绑定一个测试代理后刷新，显示脱敏地址与"更换/解除"；
- 用错误地址测试「测试连接」返回失败但不改变已绑定状态；
- 解除绑定后列恢复"添加代理"。

- [ ] **Step 8: 提交**

本仓库为单一 git 仓库（backend/frontend 同库），在仓库根执行一次提交：

```bash
git add baidu-index-hunter-backend baidu-index-hunter-frontend README.md README_EN.md
git commit -m "refactor: 移除旧动态代理池与设置项，新增启动警告与绑定使用说明"
```

---

## 验收对照（spec §19 自动化测试 20 项 → 测试位置）

| # | spec 要求 | 测试 |
|---|---|---|
| 1 | 未绑定允许直连 | `test_account_request_client.py::test_unbound_account_requests_without_proxies` |
| 2 | 已绑定注入固定代理 | `test_account_request_client.py::test_bound_account_gets_fixed_proxies` |
| 3 | 绑定代理失败禁止直连 | `test_account_request_client.py::test_fail_closed_never_retries_without_proxy` |
| 4 | 连续失败三次冷却 | `test_account_proxy_manager.py::test_three_consecutive_failures_trigger_cooldown` |
| 5 | 冷却账号不被选中 | `test_account_routing.py::test_cooling_account_excluded_but_counted` |
| 6 | 代理异常不封 Cookie | `test_identity_request_routes.py::test_proxy_failure_does_not_ban_cookie` |
| 7 | 10000 使 Cookie 失效 | 现有逻辑保留；`test_crawler_proxy_integration.py::TestSearchCrawlerUsesClient` 覆盖请求路径 |
| 8 | 10018 绑定场景归因代理 | `test_crawler_proxy_integration.py::test_10018_bound_account_blames_proxy_not_cookie` |
| 9 | 改名同步迁移绑定 | `test_account_lifecycle.py::test_rename_account_migrates_binding` |
| 10 | 删除同步删除绑定 | `test_account_lifecycle.py::test_delete_account_removes_cookies_and_binding` |
| 11 | 列表批量返回绑定状态 | `test_proxy_binding_api.py::test_list_attaches_proxy_binding_batch` |
| 12 | 接口响应不含密码 | `test_proxy_binding_api.py::test_save_binding_success_and_no_password_leak` |
| 13 | 日志不含密码 | `test_proxy_url.py::TestMask/TestRedact` + manager/client 日志统一走 `mask_proxy_url` |
| 14 | 测试候选不覆盖旧绑定 | `test_proxy_binding_api.py::test_test_endpoint_passes_candidate_and_never_saves` |
| 15 | 解除后允许直连 | `test_account_proxy_manager.py::test_unbind_restores_direct` |
| 16 | 解密密钥用账号代理 | `test_identity_request_routes.py::test_search_processor_key_uses_account_proxy` / `test_feed_processor_key_uses_account_proxy` |
| 17 | Cookie 检测用账号代理 | `test_identity_request_routes.py::test_single_check_uses_account_client` |
| 18 | ab_sr 更新用账号代理 | `test_identity_request_routes.py::test_ab_sr_update_receives_account_id` |
| 19 | 共享代理共享冷却 | `test_account_proxy_manager.py::test_cooldown_shared_by_normalized_url_across_accounts` |
| 20 | 解除共享账号不影响他人 | `test_proxy_binding_api.py::test_unbind_clears_health_only_when_no_other_referencing_account` |

spec §20 的人工验收（账号 A/B 八项确认）在 Task 12 Step 7 冒烟后，由用户按设计文档 §20 执行。
