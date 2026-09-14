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
