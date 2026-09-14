"""
代理地址工具：校验、规范化与脱敏。
列表/日志/错误信息统一使用本模块的脱敏函数，禁止各调用方自行处理（设计文档 §14）。
"""
from urllib.parse import urlsplit, urlunsplit

ALLOWED_SCHEMES = {'http', 'https', 'socks5', 'socks5h'}
MAX_PROXY_URL_LENGTH = 1024


class ProxyUrlError(ValueError):
    """代理地址不合法（message 为可直接返回给用户的原因）"""


def normalize_proxy_url(raw: str) -> str:
    """
    规范化：省略协议补 http://；socks5:// 升级为 socks5h://（DNS 经代理解析，避免本机 DNS 泄露）；
    兼容代理商标签常见的 host:port:user:pass 四段冒号格式，重排为标准 user:pass@host:port。
    含 @ 的标准写法不受影响；密码含冒号的地址必须用标准写法输入。
    """
    url = (raw or '').strip()
    scheme, rest = 'http', url
    if '://' in url:
        scheme, rest = url.split('://', 1)
    if scheme == 'socks5':
        scheme = 'socks5h'
    parts = rest.split(':')
    if len(parts) == 4 and parts[1].isdigit():
        # host:port:user:pass -> user:pass@host:port
        rest = f'{parts[2]}:{parts[3]}@{parts[0]}:{parts[1]}'
    return f'{scheme}://{rest}'


def validate_proxy_url(raw: str) -> str:
    """
    校验并返回规范化后的代理地址；不合法抛 ProxyUrlError。
    规则（设计文档 §7）：协议白名单、主机/端口必填、端口 1-65535、
    总长 <=1024、不含路径/查询/锚点、一次只允许一个地址。
    """
    if not raw or not raw.strip():
        raise ProxyUrlError('代理地址不能为空')
    url = raw.strip()
    if ',' in url or ' ' in url:
        raise ProxyUrlError('一次只能填写一个代理地址')

    url = normalize_proxy_url(url)
    # 长度校验放在规范化之后：补 http:// 前缀可能增加 7 字符，须以最终存储形态判定（§7）
    if len(url) > MAX_PROXY_URL_LENGTH:
        raise ProxyUrlError('代理地址长度不能超过 1024 字符')
    parts = urlsplit(url)
    if parts.scheme not in ALLOWED_SCHEMES:
        raise ProxyUrlError(f'不支持的代理协议：{parts.scheme}（允许 http/https/socks5/socks5h）')
    if not parts.hostname:
        raise ProxyUrlError('代理地址缺少主机')
    try:
        port = parts.port
    except ValueError:
        raise ProxyUrlError('代理端口必须是数字')
    if port is None:
        raise ProxyUrlError('代理地址缺少端口')
    if not (1 <= port <= 65535):
        raise ProxyUrlError('代理端口必须在 1-65535 之间')
    if parts.path not in ('', '/') or parts.query or parts.fragment:
        raise ProxyUrlError('代理地址不能包含路径、查询参数或锚点')
    return url


def mask_proxy_url(proxy_url: str) -> str:
    """脱敏：密码替换为 ******；无密码时保持 scheme://host:port"""
    if not proxy_url:
        return ''
    parts = urlsplit(proxy_url)
    if not parts.password:
        return urlunsplit((parts.scheme, parts.netloc, '', '', ''))
    masked_netloc = f'{parts.username}:******@{parts.hostname}'
    if parts.port:
        masked_netloc += f':{parts.port}'
    return urlunsplit((parts.scheme, masked_netloc, '', '', ''))


def redact_proxy_secret(text: str, proxy_url: str) -> str:
    """从任意文本（如 requests 异常信息）中抹掉代理密码，防止凭据外泄"""
    if not text or not proxy_url:
        return text or ''
    parts = urlsplit(proxy_url)
    if parts.password:
        text = text.replace(parts.password, '******')
    return text
