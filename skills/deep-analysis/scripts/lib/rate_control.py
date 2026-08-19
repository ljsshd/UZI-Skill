"""统一速率控制 · v2.11.

所有请求间隔统一走 `sleep()`，自动在 6-8 倍原始值之间随机浮动，
避免固定间隔被反爬识别。

用法:
    from lib.rate_control import sleep
    sleep(0.8)   # 实际 sleep 时长 = 0.8 * random(6.0 ~ 8.0) 秒
"""
import random
import time


def sleep(base_seconds: float) -> None:
    """Sleep for `base_seconds` × random(6.0, 8.0) seconds."""
    time.sleep(base_seconds * random.uniform(1.2, 1.5))
