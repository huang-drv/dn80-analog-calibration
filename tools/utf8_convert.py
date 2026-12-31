# -*- coding: utf-8 -*-
"""把项目源码统一成 UTF-8。

背景：
    之前有一段时间源码被以 GB2312/GBK 保存过，后来又被当成 UTF-8 读入、
    再以 UTF-8 写回。GBK 的双字节汉字里只要有一个字节不是合法 UTF-8，
    整段就会被替换成 U+FFFD 替换字符，原文从此丢失。
    这个脚本负责：
      1. 找出所有非 UTF-8（GBK/GB18030）的文件，无损转成 UTF-8；
      2. 报告含 U+FFFD 的文件（这些是已经损坏的，只能人工修）。

用法：
    python tools/utf8_convert.py           # 只检查，不改文件
    python tools/utf8_convert.py --write   # 真正转换
"""
from __future__ import annotations

import sys
from pathlib import Path

SKIP_DIRS = {".venv", "__pycache__", ".git", "build", "dist", ".idea"}
TEXT_EXTS = {".py", ".json", ".md", ".txt", ".cfg", ".ini", ".toml", ".ui", ".qss"}


def iter_text_files(root: Path):
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in TEXT_EXTS:
            continue
        if any(part in SKIP_DIRS for part in p.parts):
            continue
        yield p


def main() -> int:
    write = "--write" in sys.argv
    root = Path(__file__).resolve().parent.parent
    converted, damaged, ok = [], [], 0
    for p in iter_text_files(root):
        raw = p.read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            # 不是 UTF-8：按 GB18030（GB2312/GBK 的超集）解码，无损
            text = raw.decode("gb18030")
            converted.append(p)
            if write:
                p.write_text(text, encoding="utf-8", newline="")
        if "\ufffd" in text:
            damaged.append((p, text.count("\ufffd")))
        else:
            ok += 1
    print(f"UTF-8 正常：{ok} 个文件")
    print(f"非 UTF-8（已{'转换' if write else '待转换'}）：{len(converted)} 个")
    for p in converted:
        print("   ", p.relative_to(root))
    print(f"含 U+FFFD 损坏字符：{len(damaged)} 个文件")
    for p, n in damaged:
        print(f"    {p.relative_to(root)}  ({n} 处)")
    return 0 if not damaged else 1


if __name__ == "__main__":
    sys.exit(main())
