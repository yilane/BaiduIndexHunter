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

    def test_status_10000_invalidates_cookie(self):
        """§19-7：百度 10000（未登录）→ Cookie 失效并永久封禁"""
        with patch.object(service_mod, 'account_request_client') as client:
            fake = MagicMock(status_code=200)
            fake.json.return_value = {'status': 10000, 'msg': 'not login'}
            client.get.return_value = fake
            with patch.object(cookie_service, 'ban_account_permanently') as ban:
                result = self._run_check(client)
        ban.assert_called_once_with('acc1')
        self.assertFalse(result['is_valid'])
        self.assertEqual(result['action_taken'], '永久封禁')

    def test_status_10018_bound_attributes_proxy_only(self):
        """§11.3：已绑定账号遇 10018 只计代理失败，不封禁/修改 Cookie"""
        with patch.object(service_mod, 'account_request_client') as client:
            fake = MagicMock(status_code=200)
            fake.json.return_value = {'status': 10018, 'msg': 'risk control'}
            client.get.return_value = fake
            with patch.object(service_mod.account_proxy_manager, 'get_bound_proxy_url',
                              return_value='http://1.2.3.4:8080') as bound, \
                 patch.object(service_mod.account_proxy_manager, 'report_failure_for_account') as report, \
                 patch.object(cookie_service, 'ban_account_permanently') as ban:
                result = self._run_check(client)
        bound.assert_called_once_with('acc1')
        report.assert_called_once_with('acc1')
        ban.assert_not_called()
        self.assertFalse(result['is_valid'])
        self.assertIn('10018', result['message'])

    def test_status_10018_unbound_keeps_cookie_risk_control(self):
        """§11.3：未绑定账号遇 10018 沿用现有账号风控（永久封禁）"""
        with patch.object(service_mod, 'account_request_client') as client:
            fake = MagicMock(status_code=200)
            fake.json.return_value = {'status': 10018, 'msg': 'risk control'}
            client.get.return_value = fake
            with patch.object(service_mod.account_proxy_manager, 'get_bound_proxy_url',
                              return_value=None), \
                 patch.object(service_mod.account_proxy_manager, 'report_failure_for_account') as report, \
                 patch.object(cookie_service, 'ban_account_permanently') as ban:
                result = self._run_check(client)
        report.assert_not_called()
        ban.assert_called_once_with('acc1')
        self.assertEqual(result['action_taken'], '永久封禁')


class TestProxySecretLogging(unittest.TestCase):
    """§19-13：代理密码不得出现在日志中"""

    def test_cooldown_log_masks_password(self):
        import io
        from types import SimpleNamespace
        from loguru import logger
        from src.services.account_proxy_manager import (
            AccountProxyManager, MAX_CONSECUTIVE_FAILURES,
        )

        class FakeRepo:
            """最小化的绑定仓储桩（字典存储）"""
            def __init__(self):
                self.store = {}

            def get_by_account(self, account_id):
                url = self.store.get(account_id)
                return SimpleNamespace(proxy_url=url) if url is not None else None

            def upsert(self, account_id, proxy_url):
                self.store[account_id] = proxy_url
                return SimpleNamespace(proxy_url=proxy_url)

        mgr = AccountProxyManager(repo=FakeRepo())
        secret_url = 'http://tom:secret@1.2.3.4:8080'
        mgr.bind('acc1', secret_url)

        buf = io.StringIO()
        sink_id = logger.add(buf, format="{message}")
        try:
            for _ in range(MAX_CONSECUTIVE_FAILURES):
                mgr.report_failure(secret_url)  # 第 3 次触发冷却告警日志
        finally:
            logger.remove(sink_id)

        log_text = buf.getvalue()
        self.assertIn('******', log_text)   # 触发了包含脱敏地址的冷却告警
        self.assertNotIn('secret', log_text)  # 明文密码绝不出现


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
