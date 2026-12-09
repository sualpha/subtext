"""Subtext 后端测试套件入口：自动挂载四大领域模块目录到 sys.path。"""

import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent.parent
TESTS_ROOT = Path(__file__).resolve().parent
DOMAIN_DIRS = ("core", "library", "knowledge", "research")

for _dir in (TESTS_ROOT, *(BACKEND_ROOT / _subdir for _subdir in DOMAIN_DIRS)):
    _path_str = str(_dir)
    if _path_str not in sys.path:
        sys.path.insert(0, _path_str)


def backend_file(filename: str) -> Path:
    """按文件名定位后端生产源码路径（屏蔽领域子目录拆分细节）。"""
    for subdir in DOMAIN_DIRS:
        candidate = BACKEND_ROOT / subdir / filename
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"未在 backend 领域目录中找到源码文件：{filename}")
