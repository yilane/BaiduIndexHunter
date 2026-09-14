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
