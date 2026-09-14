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
        url = self.store.get(account_id)
        return SimpleNamespace(proxy_url=url) if url is not None else None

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
