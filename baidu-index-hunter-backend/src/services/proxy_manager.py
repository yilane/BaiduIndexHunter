"""
代理管理模块：为爬虫请求提供出口代理
- 代理池：SPIDER_PROXY_URL 支持逗号分隔多个代理，轮转使用
- 账号-IP 绑定集：每个 Cookie 账号绑定 1~N 个出口 IP（SPIDER_PROXY_BIND_SIZE，默认 2），
  集内轮转使用；绑定数少且稳定，避免短时间内 IP 漂移触发风控
- 失败剔除：代理连续失败达到阈值后全局冷却，并从所有账号的绑定集中移除，账号自动补绑新出口
- SOCKS5 支持：socks5:// 会被规范化为 socks5h://（DNS 经代理解析，避免本机 DNS 泄露）
  需要 PySocks 依赖（requirements.txt 中的 requests[socks]）
配置来源：SPIDER_PROXY_ENABLED / SPIDER_PROXY_URL / SPIDER_PROXY_AUTH (见 .env.example)
"""
import threading
import time
from typing import Dict, List, Optional
from urllib.parse import urlsplit, urlunsplit

from src.core.logger import log
from src.core.config import SPIDER_CONFIG


class ProxyManager:
    def __init__(self):
        self._lock = threading.Lock()
        self._pool = []            # 规范化后的代理 URL 列表
        self._binding = {}         # account_id -> List[proxy_url] 绑定集
        self._rr_index = {}        # account_id -> int 绑定集内轮转指针
        self._last_used = {}       # account_id -> proxy_url 最近一次 handed out 的出口
        self._fail_count = {}      # proxy_url -> 连续失败次数
        self._cooldown_until = {}  # proxy_url -> 冷却截止时间戳
        self._pool_rr = 0          # 补绑时池内轮转指针
        self.enabled = False
        # 每个账号绑定的出口 IP 数量（实际会夹在 1 与池大小之间）
        self.bind_size = max(1, int(SPIDER_CONFIG.get('proxy_bind_size', 2)))
        # 连续失败多少次后冷却该代理并从绑定集中剔除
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
            # 绑定指向已不在池中的代理时剔除，等待补绑
            for account_id in list(self._binding.keys()):
                self._binding[account_id] = [p for p in self._binding[account_id] if p in pool]
                if not self._binding[account_id]:
                    self._binding.pop(account_id)

        if enabled:
            log.info(f"代理已启用，出口代理 {len(pool)} 个，每账号绑定 {self._effective_bind_size()} 个")
            if not pool:
                log.warning("SPIDER_PROXY_ENABLED=True 但未配置 SPIDER_PROXY_URL，请求将直连")

    @staticmethod
    def _normalize(url: str, auth: str) -> str:
        """规范化代理 URL：补全 scheme、socks5 升级为 socks5h、注入认证信息 user:pass"""
        if '://' not in url:
            url = f'http://{url}'
        # socks5h: DNS 由代理解析，避免本机 DNS 直接解析目标域名泄露真实网络环境
        if url.startswith('socks5://'):
            url = 'socks5h://' + url[len('socks5://'):]
        if auth and '@' not in urlsplit(url).netloc:
            scheme = urlsplit(url).scheme
            netloc = urlsplit(url).netloc
            url = urlunsplit((scheme, f'{auth}@{netloc}', '', '', ''))
        return url

    def _effective_bind_size(self) -> int:
        """实际绑定数：配置值与池大小取小（池只有 1 个代理时退化为单 IP 绑定）"""
        with self._lock:
            return min(self.bind_size, max(1, len(self._pool)))

    def _available(self, proxy_url: str, now: float) -> bool:
        return self._cooldown_until.get(proxy_url, 0) <= now

    def get_proxies(self, account_id: str) -> Optional[Dict[str, str]]:
        """
        获取账号本次请求使用的出口代理（绑定集内轮转）。
        返回 requests 可用的 proxies dict；未启用/池为空/全部冷却中时返回 None（直连兜底）。
        """
        if not self.enabled:
            return None
        with self._lock:
            if not self._pool:
                return None
            now = time.time()

            # 绑定集：剔除冷却中的，不足则从池中补绑新出口
            bound = [p for p in self._binding.get(account_id, []) if self._available(p, now)]
            want = min(self.bind_size, len(self._pool))
            if len(bound) < want:
                for _ in range(len(self._pool)):
                    candidate = self._pool[self._pool_rr % len(self._pool)]
                    self._pool_rr += 1
                    if candidate not in bound and self._available(candidate, now):
                        bound.append(candidate)
                        if len(bound) >= want:
                            break
            if not bound:
                log.warning("所有出口代理均在冷却中，本次请求直连")
                return None

            # 绑定集内轮转：1 个出口时恒定，2 个出口时交替
            idx = self._rr_index.get(account_id, 0)
            chosen = bound[idx % len(bound)]
            self._rr_index[account_id] = idx + 1

            self._binding[account_id] = bound
            self._last_used[account_id] = chosen
            return self._to_requests(chosen)

    @staticmethod
    def _to_requests(proxy_url: str) -> Dict[str, str]:
        return {'http': proxy_url, 'https': proxy_url}

    def report_proxy_result(self, account_id: str, success: bool, proxies: Optional[Dict[str, str]] = None):
        """
        上报该账号本次请求所用代理的结果，用于连续失败计数与剔除。
        proxies 传本次请求实际使用的 proxies dict（并发下可精确归因），
        不传时归因到该账号最近一次 handed out 的出口。
        """
        if not self.enabled:
            return
        url = (proxies or {}).get('http') or self._last_used.get(account_id)
        if not url:
            return
        with self._lock:
            if success:
                self._fail_count[url] = 0
                return

            count = self._fail_count.get(url, 0) + 1
            self._fail_count[url] = count
            if count >= self.max_failures:
                self._cooldown_until[url] = time.time() + self.cooldown_seconds
                self._fail_count[url] = 0
                # 坏出口对所有账号都是坏的：从所有绑定集中移除，各账号下次取用时自动补绑
                for bound_list in self._binding.values():
                    if url in bound_list:
                        bound_list.remove(url)
                log.warning(
                    f"代理 {self._mask(url)} 连续失败 {count} 次，冷却 {self.cooldown_seconds // 60} 分钟并从绑定集中剔除，"
                    f"受影响账号将自动补绑出口"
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
                'bind_size': self._effective_bind_size_unlocked(),
                'bound_accounts': len(self._binding),
                'cooling_down': sum(1 for u in self._pool if not self._available(u, now)),
            }

    def _effective_bind_size_unlocked(self) -> int:
        return min(self.bind_size, max(1, len(self._pool)))


# 全局单例
proxy_manager = ProxyManager()
