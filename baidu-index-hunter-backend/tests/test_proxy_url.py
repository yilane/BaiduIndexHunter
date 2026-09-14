"""代理地址工具单元测试（设计文档 §7 / §14）"""
import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import unittest
from src.utils.proxy_url import (
    normalize_proxy_url, validate_proxy_url, mask_proxy_url,
    redact_proxy_secret, ProxyUrlError,
)


class TestNormalize(unittest.TestCase):
    def test_omitted_scheme_defaults_to_http(self):
        self.assertEqual(normalize_proxy_url('1.2.3.4:8080'), 'http://1.2.3.4:8080')

    def test_socks5_upgrades_to_socks5h(self):
        self.assertEqual(
            normalize_proxy_url('socks5://1.2.3.4:1080'),
            'socks5h://1.2.3.4:1080')

    def test_keeps_auth(self):
        self.assertEqual(
            normalize_proxy_url('http://tom:pass@1.2.3.4:8080'),
            'http://tom:pass@1.2.3.4:8080')

    def test_strips_whitespace(self):
        self.assertEqual(normalize_proxy_url('  1.2.3.4:8080 \n'), 'http://1.2.3.4:8080')

    def test_host_port_user_pass_reordered_to_standard(self):
        # 代理商标签常见的四段冒号格式 -> user:pass@host:port
        self.assertEqual(
            normalize_proxy_url('socks5://27.128.152.218:9102:eryue222:abc2568'),
            'socks5h://eryue222:abc2568@27.128.152.218:9102')

    def test_four_part_without_scheme_gets_http(self):
        self.assertEqual(
            normalize_proxy_url('1.2.3.4:8080:tom:pass'),
            'http://tom:pass@1.2.3.4:8080')

    def test_standard_auth_not_reordered(self):
        # 已是标准写法（含 @）时不受四段重排影响
        self.assertEqual(
            normalize_proxy_url('socks5h://tom:pass@1.2.3.4:1080'),
            'socks5h://tom:pass@1.2.3.4:1080')

    def test_three_part_left_alone(self):
        # host:port:user（缺密码）不重排，交给校验层报错
        self.assertEqual(
            normalize_proxy_url('1.2.3.4:8080:tom'),
            'http://1.2.3.4:8080:tom')


class TestValidate(unittest.TestCase):
    def test_valid_urls(self):
        for url in (
            'http://1.2.3.4:8080',
            'http://user:pass@1.2.3.4:8080',
            'socks5://1.2.3.4:1080',
            'socks5://user:pass@1.2.3.4:1080',
            'https://proxy.example.com:3128',
            'socks5h://1.2.3.4:1080',
            # 四段冒号格式（自动重排为标准格式后校验通过）
            'socks5://27.128.152.218:9102:eryue222:abc2568',
            '1.2.3.4:8080:user:pass',
        ):
            self.assertTrue(validate_proxy_url(url), url)

    def test_four_part_validates_to_standard_form(self):
        self.assertEqual(
            validate_proxy_url('socks5://27.128.152.218:9102:eryue222:abc2568'),
            'socks5h://eryue222:abc2568@27.128.152.218:9102')

    def test_socks5_normalized_to_socks5h(self):
        self.assertEqual(
            validate_proxy_url('socks5://1.2.3.4:1080'),
            'socks5h://1.2.3.4:1080')

    def test_reject_empty(self):
        with self.assertRaises(ProxyUrlError):
            validate_proxy_url('   ')

    def test_reject_multiple_addresses(self):
        with self.assertRaises(ProxyUrlError):
            validate_proxy_url('http://1.2.3.4:8080,http://5.6.7.8:8080')

    def test_reject_bad_scheme(self):
        with self.assertRaises(ProxyUrlError):
            validate_proxy_url('ftp://1.2.3.4:8080')

    def test_reject_missing_port(self):
        with self.assertRaises(ProxyUrlError):
            validate_proxy_url('http://1.2.3.4')

    def test_reject_missing_host(self):
        with self.assertRaises(ProxyUrlError):
            validate_proxy_url('http://:8080')

    def test_reject_port_out_of_range(self):
        with self.assertRaises(ProxyUrlError):
            validate_proxy_url('http://1.2.3.4:0')
        with self.assertRaises(ProxyUrlError):
            validate_proxy_url('http://1.2.3.4:70000')

    def test_reject_non_numeric_port(self):
        with self.assertRaises(ProxyUrlError):
            validate_proxy_url('http://1.2.3.4:abc')

    def test_reject_path_query_fragment(self):
        for url in ('http://1.2.3.4:8080/path', 'http://1.2.3.4:8080?q=1', 'http://1.2.3.4:8080#f'):
            with self.assertRaises(ProxyUrlError):
                validate_proxy_url(url)

    def test_reject_too_long(self):
        with self.assertRaises(ProxyUrlError):
            validate_proxy_url('http://' + 'a' * 1100 + '.com:8080')

    def test_reject_too_long_after_normalization(self):
        """规范化（补 http://）后超过 1024 也拒绝：长度以最终存储形态为准"""
        raw = '1.2.3.4:' + '9' * 1016  # 恰好 1024 字符（无协议）
        self.assertEqual(len(raw), 1024)
        self.assertEqual(len(normalize_proxy_url(raw)), 1031)  # +7 (http://)
        with self.assertRaises(ProxyUrlError):
            validate_proxy_url(raw)


class TestMask(unittest.TestCase):
    def test_mask_password(self):
        self.assertEqual(
            mask_proxy_url('http://tom:secret@1.2.3.4:8080'),
            'http://tom:******@1.2.3.4:8080')

    def test_no_password_unchanged(self):
        self.assertEqual(mask_proxy_url('http://1.2.3.4:8080'), 'http://1.2.3.4:8080')

    def test_socks5h(self):
        self.assertEqual(
            mask_proxy_url('socks5h://u:p@1.2.3.4:1080'),
            'socks5h://u:******@1.2.3.4:1080')

    def test_empty(self):
        self.assertEqual(mask_proxy_url(''), '')


class TestRedact(unittest.TestCase):
    def test_redact_removes_password(self):
        out = redact_proxy_secret('connect to socks5h://tom:secret@1.2.3.4:1080 failed', 'socks5h://tom:secret@1.2.3.4:1080')
        self.assertNotIn('secret', out)

    def test_noop_without_password(self):
        self.assertEqual(redact_proxy_secret('boom', 'http://1.2.3.4:8080'), 'boom')


if __name__ == '__main__':
    unittest.main()
