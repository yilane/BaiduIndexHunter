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
