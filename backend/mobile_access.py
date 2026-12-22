"""
手机网页入口的访问控制（纯函数，便于单测）。

设计：
- 后端默认仍只监听 127.0.0.1；要手机访问时用环境变量 XIAOXING_HOST=0.0.0.0 打开局域网监听。
- 可选的访问口令 XIAOXING_MOBILE_TOKEN：
  - 设置后，来自非本机（手机/局域网其他设备）的 /m 与 /api/* 请求必须带口令
    （请求头 X-Mobile-Token 或查询参数 ?token=...）；
  - 本机回环（Electron 桌面端、本机浏览器）不受影响，避免打断桌面端；
  - 未设置口令时不做校验（方便临时测试，启动日志会给出警告）。
"""

import os

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
MOBILE_PATHS = ("/m", "/m/")


def mobile_token_from_env() -> str:
    return os.getenv("XIAOXING_MOBILE_TOKEN", "").strip()


def is_loopback_client(host: str) -> bool:
    return (host or "").strip() in LOOPBACK_HOSTS


def is_mobile_protected_path(path: str) -> bool:
    path = path or ""
    return path in MOBILE_PATHS or path.startswith("/api/")


def needs_mobile_token(path: str, client_host: str) -> bool:
    """只有配置了口令、请求来自非本机、且路径属于手机页或 API 时才要求口令。"""
    if not mobile_token_from_env():
        return False
    if is_loopback_client(client_host):
        return False
    return is_mobile_protected_path(path)


def mobile_token_valid(supplied: str) -> bool:
    expected = mobile_token_from_env()
    return bool(expected) and (supplied or "").strip() == expected


def mobile_access_allowed(path: str, client_host: str, supplied_token: str) -> bool:
    """中间件用的一站式判断。"""
    if not needs_mobile_token(path, client_host):
        return True
    return mobile_token_valid(supplied_token)
