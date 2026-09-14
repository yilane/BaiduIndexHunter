"""
代理管理模块：为爬虫请求提供出口代理
- 代理池：SPIDER_PROXY_URL 支持逗号分隔多个代理，轮转使用
- 账号-IP 粘性绑定：同一 Cookie 账号固定走同一出口 IP，避免短时间内 IP 漂移触发风控
- 失败剔除：绑定代理连续失败达到阈值后冷却该代理，并将账号换绑到其他出口
配置来源：SPIDER_PROXY_ENABLED / SPIDER_PROXY_URL / SPIDER_PROXY_AUTH (见 .env.example)
"""
import threading
import time
from typing import Dict
from urllib.parse import urlsplit, urlunsplit

from src.core.logger import log
from src.core.config import SPIDER_CONFIG


class ProxyManager:
    def __init__(self):
        self._lock = threading.Lock()
        self._pool = []            # 规范化后的代理 URL 列表
        self._binding = {}         # account_id -> proxy_url 粘性绑定
        self._fail_count = {}      # proxy_url -> 连续失败次数
        self._cooldown_until = {}  # proxy_url -> 冷却截止时间戳
        self._rr_index = 0         # 轮转指针
        self.enabled = False
        # 连续失败多少次后冷却该代理并给账号换绑出口
        self.max_failures = int(SPIDER_CONFIG.get('proxy_max_failures', 3))
        # 被剔除代理的冷却时长（秒）
        self.cooldown_seconds = int(SPIDER_CONFIG.get('proxy_cooldown', 600))
        self.reload()

    def reload(self):
        """从 SPIDER_CONFIG 重新加载代理池（保留已有账号绑定）"""
        enabled = bool(SPIDER_CONFIG.get('proxy_enabled', False))
        raw = str(SPIDER_CONFIG.get('proxy_url', '') or '')
        auth = str(SPIDER_CONFIG.get('proxy_auth', '') or '')

        pool = []
        for part in raw.replace('\n', ',').split(','):
            part = part.strip()
            if part:
                pool.append(self._normalize(part, auth))

        with self._lock:
            self.enabled = enabled
            self._pool = pool
            # 绑定指向已不在池中的代理时清除，等待重新分配
            self._binding = {a: p for a, p in self._binding.items() if p in pool}

        if enabled:
            log.info(f"代理已启用，出口代理 {len(pool)} 个")
            if not pool:
                log.warning("SPIDER_PROXY_ENABLED=True 但未配置 SPIDER_PROXY_URL，请求将直连")

    @staticmethod
    def _normalize(url: str, auth: str) -> str:
        """规范化代理 URL：补全 scheme、注入认证信息 user:pass"""
        if '://' not in url:
            url = f'http://{url}'
        if auth and '@' not in urlsplit(url).netloc:
            scheme = urlsplit(url).scheme
            netloc = urlsplit(url).netloc
            url = urlunsplit((scheme, f'{auth}@{netloc}', '', '', ''))
        return url

    def _available(self, proxy_url: str, now: float) -> bool:
        return self._cooldown_until.get(proxy_url, 0) <= now

    def get_proxies(self, account_id: str):
        """
        获取账号绑定的出口代理。
        返回 requests 可用的 proxies dict；未启用/池为空/全部冷却中时返回 None（直连兜底）。
        """
        if not self.enabled:
            return None
        with self._lock:
            if not self._pool:
                return None
            now = time.time()
            bound = self._binding.get(account_id)
            if bound and self._available(bound, now):
                return self._to_requests(bound)

            # 换绑：从可用代理中轮转挑选一个
            for _ in range(len(self._pool)):
                candidate = self._pool[self._rr_index % len(self._pool)]
                self._rr_index += 1
                if self._available(candidate, now):
                    self._binding[account_id] = candidate
                    return self._to_requests(candidate)

            log.warning("所有出口代理均在冷却中，本次请求直连")
            return None

    @staticmethod
    def _to_requests(proxy_url: str) -> Dict[str, str]:
        return {'http': proxy_url, 'https': proxy_url}

    def report_proxy_result(self, account_id: str, success: bool):
        """上报该账号当前绑定代理的请求结果，用于连续失败计数与剔除"""
        if not self.enabled:
            return
        with self._lock:
            bound = self._binding.get(account_id)
            if not bound:
                return
            if success:
                self._fail_count[bound] = 0
                return

            count = self._fail_count.get(bound, 0) + 1
            self._fail_count[bound] = count
            if count >= self.max_failures:
                self._cooldown_until[bound] = time.time() + self.cooldown_seconds
                self._fail_count[bound] = 0
                self._binding.pop(account_id, None)
                log.warning(
                    f"代理 {self._mask(bound)} 连续失败 {count} 次，冷却 {self.cooldown_seconds // 60} 分钟，"
                    f"账号 {account_id} 将换绑出口"
                )

    @staticmethod
    def _mask(proxy_url: str) -> str:
        """日志脱敏：隐藏认证信息"""
        parts = urlsplit(proxy_url)
        return urlunsplit((parts.scheme, parts.hostname or '', '', '', '')) + f':{parts.port or ""}'

    def get_status(self) -> Dict:
        """获取代理池状态（诊断用）"""
        with self._lock:
            now = time.time()
            return {
                'enabled': self.enabled,
                'pool_size': len(self._pool),
                'bound_accounts': len(self._binding),
                'cooling_down': sum(1 for u in self._pool if not self._available(u, now)),
            }


# 全局单例
proxy_manager = ProxyManager()
