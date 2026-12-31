"""通道参数配置的持久化（channels_config.json / ao_channels_config.json 读写）。

AI 与 AO 两组通道各自独立保存到自己的配置文件，互不干扰。
"""
from __future__ import annotations

import json

from .constants import (
    DEFAULT_AO_CHANNELS_CONFIG, DEFAULT_CHANNELS_CONFIG,
    GROUP_AI, GROUP_AO, GROUP_CONFIG_FILE,
)

# 分组 → 默认配置
DEFAULT_BY_GROUP = {
    GROUP_AI: DEFAULT_CHANNELS_CONFIG,
    GROUP_AO: DEFAULT_AO_CHANNELS_CONFIG,
}


def load_channels_config(group: str = GROUP_AI) -> list:
    """读取指定分组的通道配置；文件缺失或损坏时回退到默认配置。

    group: GROUP_AI（模拟量输入）/ GROUP_AO（模拟量输出）
    """
    defaults = DEFAULT_BY_GROUP.get(group, DEFAULT_CHANNELS_CONFIG)
    path = GROUP_CONFIG_FILE.get(group)
    if path is None or not path.exists():
        return [dict(item) for item in defaults]
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            # 数量必须与默认配置一致，否则视为损坏（避免界面与配置错位）
            if isinstance(data, list) and len(data) == len(defaults):
                return data
    except Exception:
        pass
    return [dict(item) for item in defaults]


def save_channels_config(cfg_list: list, group: str = GROUP_AI):
    """把指定分组的通道配置写回对应的配置文件。"""
    path = GROUP_CONFIG_FILE.get(group)
    if path is None:
        return
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg_list, f, ensure_ascii=False, indent=2)
