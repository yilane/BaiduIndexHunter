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
