r"""
SCPI 报头合法性自检（离线）。

【背景 —— 两个真实踩过的坑】
1) DMM7510：程序发的是  :SENS:VOLT:RANG:AUTO OFF
   但手册 §11-82 的命令是 [:SENSe[1]]::RANGe:AUTO
   —— 【没有 VOLTage 这一层】！
   仪器把 VOLT 当成 RANGe 的非法子节点 → -113 "Undefined header"。

2) Keithley 2280S：程序发的是  :SOUR:FUNC VOLT
   但 2280S 手册里【没有】[:SOURce]:FUNCtion 这个命令
   （只有 :SENSe:FUNCtion，那是【测量】功能，不是源功能）。
   2280S 是固定功能电压源，本来就不需要选源功能 → 同样回 -113。

共同教训：SCPI 报头不能凭感觉写，必须查手册。
              少一层、多一层，仪器都只回一个 -113，不告诉你哪错了。

本脚本做两件事：
  A. 列出程序实际会发出的所有 SCPI 命令（从源码里提取）
  B. 逐条对照【人工整理的合法报头清单】做检查
     清单来自：
       - DMM7510 用户手册 §11 命令参考
       - Keithley 2280S 参考手册 §7 SCPI 命令参考
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


# ==========================================
# 合法报头清单（来自仪器手册）
# ==========================================

# DMM7510（用户手册 §11 命令参考）
DMM_VALID = {
    # 报头形式（SCPI 允许至少 4 字符缩写）
    ":SENS:FUNC":      '[:SENSe[1]]::FUNCtion  §11',
    ":SENS:VOLT:RANG": ':SENSe[1]::VOLTage[:DC]:RANGe[:UPPer]  §11-83',
    ":SENS:VOLT:NPLC": ':SENSe[1]]::NPLCycles  §11-78',
    ":SENS:AZERO":     ':SENSe[1]::AZERo[:STATe]  §11-65  (OFF 是参数)',
    ":SENS:RANG:AUTO": ':SENSe[1]::RANGe:AUTO  §11-82  ← 没有 VOLTage 层！',
    ":READ":           ':READ?  §11-8',
    ":SYST:ERR":       ':SYSTem:ERRor[:NEXT]?  §11-127',
}

# Keithley 2280S（参考手册 §7 SCPI 命令参考）
PSU_VALID = {
    ":OUTP":          ':OUTPut[:STATe]  §7-59',
    ":SOUR:VOLT":     '[:SOURce[n]]::VOLTage[:LEVel][:IMMediate][:AMPLitude]  §7-77',
    ":SOUR:CURR":     '[:SOURce[n]]::CURRent[:LEVel][:IMMediate][:AMPLitude]  §7-77',
}

# 公共命令
COMMON_VALID = {
    "*CLS":  '清错误队列',
    "*IDN":  '查询型号（IEEE 488.2 公共命令）',
}


def collect_commands() -> set[str]:
    """从 core/ 源码里提取所有发给仪器的 SCPI 命令"""
    cmds: set[str] = set()
    core = ROOT / "core"
    for path in core.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        src = path.read_text(encoding="utf-8", errors="ignore")
        # 匹配字符串字面量里以 : 或 * 开头的命令
        for m in re.finditer(r"""["']([:*][A-Za-z][^"']*)["']""", src):
            cmds.add(m.group(1).strip())
    return cmds


def base_header(cmd: str) -> str:
    """
    取出命令的【报头部分】（不含参数、不含问号）。

    例：
      ":SENS:VOLT:RANG 10"      → ":SENS:VOLT:RANG"
      ":SOUR:VOLT 0.0"          → ":SOUR:VOLT"
      ":SOUR:CURR {x:.4f}"      → ":SOUR:CURR"
      ":OUTP OFF"               → ":OUTP"        ← OFF 是参数不是报头
      ":SENS:AZERO:OFF"         → ":SENS:AZERO"  ← OFF 是参数不是报头
      ":SENS:FUNC \"VOLT:DC\""   → ":SENS:FUNC"
      ":SENS:RANG:AUTO OFF"     → ":SENS:RANG:AUTO"
      "*IDN?"                   → "*IDN"
    """
    # 去掉引号包裹的参数字符串（连同引号）
    cmd = re.sub(r'"[^"]*"', " ", cmd)
    # 去掉 f-string 里的花括号参数
    cmd = re.sub(r"\{[^}]*\}", " ", cmd)
    # 去掉问号及其后内容
    cmd = cmd.split("?")[0]
    parts = cmd.split()
    if not parts:
        return ""
    head = parts[0].strip()
    # 布尔参数（ON/OFF/0/1）不是报头的一部分 —— 从报头尾部剥掉
    for p in ("OFF", "ON"):
        if head.upper().endswith(":" + p):
            head = head[: -(len(p) + 1)]
    return head


def check(cmd: str, tables: list[tuple[dict, str]]) -> tuple[bool, str]:
    """检查一条命令的报头是否合法"""
    head = base_header(cmd)
    if not head:
        return True, ""
    for table, name in tables:
        for valid in table:
            # 报头必须完全匹配（大小写不敏感）
            if head.upper() == valid.upper():
                return True, f"{name} → {table[valid]}"
    return False, head


def main():
    print("=== SCPI 报头合法性自检 ===\n")

    cmds = collect_commands()
    print(f"从 core/ 提取到 {len(cmds)} 条命令：")
    for c in sorted(cmds):
        print(f"  {c}")
    print()

    tables = [(DMM_VALID, "DMM7510"), (PSU_VALID, "2280S"),
              (COMMON_VALID, "公共命令")]

    bad = []
    print("逐条检查：")
    for cmd in sorted(cmds):
        head = base_header(cmd)
        if not head:
            continue
        ok, info = check(cmd, tables)
        if ok:
            print(f"  [OK]   {cmd:<32} {info}")
        else:
            print(f"  [FAIL] {cmd:<32} 报头 {info!r} 不在任何仪器的合法清单里")
            bad.append((cmd, info))

    # ---- 专门检查这两个历史坑 ----
    print()
    print("历史坑复查：")
    for wrong, why in [
        (":SENS:VOLT:RANG:AUTO", "DMM7510 的 RANGe:AUTO 没有 VOLTage 层"),
        (":SOUR:FUNC", "2280S 没有 [:SOURce]:FUNCtion 命令"),
    ]:
        present = any(wrong.upper() in c.upper() for c in cmds)
        status = "仍存在 ❌" if present else "已消除 ✅"
        print(f"  [{status}] {wrong:<26} ({why})")
        if present:
            bad.append((wrong, why))

    print()
    if bad:
        print(f"=== 失败：{len(bad)} 条命令报头可能不合法 ===")
        for c, h in bad:
            print(f"  - {c}   ({h})")
        return 1

    print("=== 全部通过 ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
