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
