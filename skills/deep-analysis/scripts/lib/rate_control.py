"""统一速率控制 · v2.11.

所有请求间隔统一走 `sleep()`，自动在 6-8 倍原始值之间随机浮动，
避免固定间隔被反爬识别。

⚠ 注意：`sleep(0.8)` 实际等待 0.8×6.0～0.8×8.0 = 4.8～6.4 秒。
不要被参数名误导——base_seconds 不是真实秒数，是缩放前的基数。

用法:
    from lib.rate_control import sleep
    sleep(0.8)   # 实际 sleep 4.8~6.4 秒

导入方:
    - data_sources.py: _retry() 内部 sleep
    - mx_api.py: API 限流重试
    - playwright_fallback.py: 反爬延迟
"""
import random
import time


def sleep(base_seconds: float) -> None:
    """Sleep for `base_seconds` × random(6.0, 8.0) seconds.

    `base_seconds` is NOT the actual sleep duration — it's multiplied by 6-8x.
    Example: sleep(0.8) → actual sleep ≈ 4.8~6.4s.
    """
    time.sleep(base_seconds * random.uniform(6.0, 8.0))
