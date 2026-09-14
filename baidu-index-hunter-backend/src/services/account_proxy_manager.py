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
