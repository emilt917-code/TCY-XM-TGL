"""路径边界守卫：统一处理「路径是否位于目录内」判断。

为什么单独成模块（2026-11-30 issue #1/#3）：
- os.path.commonpath 跨盘符（如 C:\\ vs D:\\）抛 ValueError，Windows 才触发，
  macOS 测试全绿掩盖了线上 500；
- Windows 还有 8.3 短名/大小写差异，realpath+normcase 一并吸收；
- 所有「外部输入路径 vs 游戏目录」的比较必须走这里，禁止裸 commonpath。
"""
from __future__ import annotations

import os


def path_within(path: str, root: str) -> bool:
    """path 解析后是否位于 root 内（含 root 本身）。

    跨盘符、无效路径、空路径一律 False（宁拒勿放，安全边界）。
    """
    if not path or not root:
        return False
    try:
        real = os.path.normcase(os.path.realpath(path))
        real_root = os.path.normcase(os.path.realpath(root))
        if not real_root:
            return False
        return os.path.commonpath([real, real_root]) == real_root
    except (ValueError, OSError):
        # Windows 跨盘符 commonpath 抛 ValueError；路径非法时 OSError
        return False
