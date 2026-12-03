"""通道参数配置的持久化（channels_config.json 读写）。"""
from __future__ import annotations

import json

from .constants import CONFIG_FILE, DEFAULT_CHANNELS_CONFIG


def load_channels_config() -> list:
    """读取通道配置；文件缺失或损坏时回退到默认配置。"""
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list) and len(data) == 5:
                    return data
        except Exception:
            pass
    return [dict(item) for item in DEFAULT_CHANNELS_CONFIG]


def save_channels_config(cfg_list: list):
    """把通道配置写回 channels_config.json。"""
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg_list, f, ensure_ascii=False, indent=2)
