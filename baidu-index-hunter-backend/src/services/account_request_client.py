"""
账号统一请求入口：所有携带账号身份的百度请求必须经过本模块（设计文档 §8.3/§15）。

流程：resolve 代理 -> 注入固定 proxies -> 发请求 -> 上报连接成败 -> 原样返回 Response。
失败关闭：已绑定账号的代理连接异常原样抛出，调用方严禁捕获后自行直连重试（§4.2）。
"""
import requests

from src.core.logger import log
from src.services.account_proxy_manager import account_proxy_manager
from src.utils.proxy_url import mask_proxy_url

# 代理连接阶段异常（设计文档 §11.4）：计代理失败，但不改 Cookie 状态
PROXY_CONNECTION_ERRORS = (
    requests.exceptions.ProxyError,
    requests.exceptions.ConnectTimeout,
    requests.exceptions.ConnectionError,
)


class AccountRequestClient:
    def __init__(self, manager=None):
        self._manager = manager or account_proxy_manager

    def request(self, account_id: str, method: str, url: str, **kwargs) -> requests.Response:
        """发起携带账号身份的请求；业务状态由调用方解析 Response 决定（§11.5）"""
        # 代理只能由本模块注入，调用方传入的 proxies 一律忽略
        kwargs.pop('proxies', None)
        proxies = self._manager.resolve(account_id)

        try:
            response = requests.request(method, url, proxies=proxies, **kwargs)
        except PROXY_CONNECTION_ERRORS as e:
            if proxies is not None:
                self._manager.report_failure(proxies['http'])
                log.warning(f"账号 {account_id} 代理连接失败（{mask_proxy_url(proxies['http'])}）: {e}")
            raise

        # 拿到 HTTP 响应即代表代理完成连接，非 2xx 不算代理故障（§11.5）
        if proxies is not None:
            self._manager.report_success(proxies['http'])
        return response

    def get(self, account_id: str, url: str, **kwargs) -> requests.Response:
        return self.request(account_id, 'GET', url, **kwargs)

    def post(self, account_id: str, url: str, **kwargs) -> requests.Response:
        return self.request(account_id, 'POST', url, **kwargs)


# 全局单例
account_request_client = AccountRequestClient()
