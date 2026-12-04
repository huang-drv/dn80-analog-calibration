"""后台测试线程：真实电源 + 万用表 + 闭环判稳 + 板卡读数。"""
from __future__ import annotations

import random
import time

import numpy as np
from PySide6.QtCore import QThread, Signal

from .drivers import (
    DMM_READ_TIMEOUT_S, PSU_READ_TIMEOUT_S,
    Keithley2280SDriver, KeithleyDMM7510Driver,
)
from .transport import USB_IFACE_CDC, create_instrument_client


class ChannelTestWorker(QThread):
    # 信号：(通道id, 序号, 设定V, DMM真值V, 板载值V, 绝对误差mV, 相对误差%, 稳定耗时ms, 是否通过)
    point_measured = Signal(int, int, float, float, float, float, float, int, bool)
    channel_finished = Signal(int, list, bool, str)
    log_msg = Signal(str)

    def __init__(self, ch_cfg: dict, common_params: dict):
        super().__init__()
        self.ch_cfg = ch_cfg
        self.params = common_params
        self._is_running = True

    def stop(self):
        self._is_running = False

    def read_board_ai_voltage_sim(self, ch_id: int, true_v: float, sim_fault: bool) -> float:
        """
        【模拟板卡读数接口】
        晚点拿到板卡纯文本协议后，直接把这里替换为 Socket 读取并解析文本字符串即可。
        """
        if sim_fault and ch_id == 1 and true_v >= 6.0:
            return round(true_v * 1.0016 + 0.0045 + random.uniform(-0.0003, 0.0003), 4)
        return round(true_v * 0.9998 + 0.0010 + random.uniform(-0.0002, 0.0002), 4)

    def wait_until_stable(
        self,
        dmm: KeithleyDMM7510Driver | None,
        target_v: float,
        min_delay_ms: int,
        stab_tol_mv: float,
        timeout_ms: int = 3000
    ) -> tuple[bool, float, int]:
        """
        闭环判稳引擎：
        1. 先等待最小物理建立延时
        2. 连续读取 DMM7510，直到连续 3 次峰峰值波动 <= stab_tol_mv 且到位
        """
        start_t = time.perf_counter()
        time.sleep(min_delay_ms / 1000.0)

        recent_readings = []
        required_samples = 3

        while self._is_running:
            elapsed_ms = int((time.perf_counter() - start_t) * 1000)

            if dmm is not None:
                # 真实 DMM7510 采样
                curr_v = dmm.read_voltage()
            else:
                # 纯离线演示模式下的指数收敛仿真
                tau_ms = 60.0
                transient = -0.05 * np.exp(-elapsed_ms / tau_ms) if target_v > 0 else 0.0
                curr_v = target_v + transient + random.uniform(-0.00004, 0.00004)

            recent_readings.append(curr_v)
            if len(recent_readings) > required_samples:
                recent_readings.pop(0)

            if len(recent_readings) == required_samples:
                span_mv = (max(recent_readings) - min(recent_readings)) * 1000.0
                offset_mv = abs(curr_v - target_v) * 1000.0
                # 波动收敛在阈值内，且确认电源输出未因过流保护跌落（偏差 < 80mV）
                if span_mv <= stab_tol_mv and offset_mv < 80.0:
                    return True, round(curr_v, 6), elapsed_ms

            if elapsed_ms >= timeout_ms:
                return False, round(curr_v, 6), elapsed_ms

            # 采样间隔：给 DMM 留出足够时间完成一次读数（避免连发把仪器压垮）
            time.sleep(0.03)

        return False, 0.0, int((time.perf_counter() - start_t) * 1000)

    def _connect_instrument(self, label: str, mode: str, addr: str, kind: str,
                            usb_iface: str, baudrate: int | None):
        """
        建立单台仪器连接，并逐步骤打日志。

        关键点：把「打开会话」「*IDN?」「初始化」分开报，
        这样出问题时能一眼看出卡在哪一步，而不是笼统一个 TMO。
        """
        self.log_msg.emit(f"── 连接{label} [{mode}] {addr} ──")

        timeout = DMM_READ_TIMEOUT_S if kind == "dmm" else PSU_READ_TIMEOUT_S
        client = create_instrument_client(
            mode, addr, timeout=timeout,
            usb_iface=usb_iface, baudrate=baudrate,
        )

        self.log_msg.emit(f"  [1/3] 打开会话 …")
        t0 = time.perf_counter()
        client.connect()
        self.log_msg.emit(f"  [1/3] 打开会话 OK ({int((time.perf_counter()-t0)*1000)}ms) → {client.describe()}")

        self.log_msg.emit(f"  [2/3] 查询 *IDN? …")
        t0 = time.perf_counter()
        idn = client.query("*IDN?")
        self.log_msg.emit(f"  [2/3] *IDN? OK ({int((time.perf_counter()-t0)*1000)}ms) → {idn}")

        return client, idn

    def run(self):
        ch_id = self.ch_cfg["id"]
        ch_name = self.ch_cfg["name"]
        start_v = self.ch_cfg["start_v"]
        stop_v = self.ch_cfg["stop_v"]
        step_v = self.ch_cfg["step_v"]
        tol_mv = self.ch_cfg["tol_mv"]
        curr_limit = self.ch_cfg["curr_limit"]

        min_delay_ms = self.params["min_delay_ms"]
        stab_tol_mv = self.params["stab_tol_mv"]
        sim_fault = self.params["sim_fault"]
        sim_instruments = self.params["sim_instruments"]

        psu: Keithley2280SDriver | None = None
        dmm: KeithleyDMM7510Driver | None = None
        results = []

        try:
            # 1. 建立真实仪器连接与初始化（除非勾选了纯离线演示）
            if not sim_instruments:
                psu_mode = self.params["psu_mode"]
                dmm_mode = self.params["dmm_mode"]
                psu_addr = self.params["psu_addr"]
                dmm_addr = self.params["dmm_addr"]
                psu_usb_iface = self.params.get("psu_usb_iface", "USBTMC")
                dmm_usb_iface = self.params.get("dmm_usb_iface", "USBTMC")
                psu_baud = self.params.get("psu_baudrate")
                dmm_baud = self.params.get("dmm_baudrate")

                # --- 电源 ---
                psu_client, _ = self._connect_instrument(
                    "电源 2280S", psu_mode, psu_addr, "psu", psu_usb_iface, psu_baud)
                psu = Keithley2280SDriver(psu_client)
                self.log_msg.emit("  [3/3] 初始化电源输出 …")
                psu.init_output(curr_limit)
                self.log_msg.emit("  [3/3] 电源初始化完成（输出已开启，限流 "
                                  f"{curr_limit:.3f} A）")

                # --- 万用表 ---
                dmm_client, _ = self._connect_instrument(
                    "万用表 DMM7510", dmm_mode, dmm_addr, "dmm", dmm_usb_iface, dmm_baud)
                dmm = KeithleyDMM7510Driver(dmm_client)
                self.log_msg.emit("  [3/3] 初始化万用表 DCV 模式 …")
                dmm.init_dcv()
                self.log_msg.emit("  [3/3] 万用表初始化完成（固定 60V 量程 / 1 NPLC）")

            # 2. 生成扫描序列
            voltages = []
            curr = start_v
            while curr <= stop_v + 1e-6:
                voltages.append(round(curr, 4))
                curr += step_v

            self.log_msg.emit(f"开始测试 [{self.params['sn']}] -> 通道{ch_id+1}【{ch_name}】({start_v}~{stop_v}V)...")

            for idx, set_v in enumerate(voltages, start=1):
                if not self._is_running:
                    self.log_msg.emit(f"通道{ch_id+1}【{ch_name}】已手动停止！")
                    self.channel_finished.emit(ch_id, results, True, "")
                    return

                # 3. 电源设置新电压
                if psu is not None:
                    psu.set_voltage(set_v)

                # 4. 闭环等待电源与万用表完全稳定
                is_stable, dmm_v, settle_ms = self.wait_until_stable(
                    dmm=dmm,
                    target_v=set_v,
                    min_delay_ms=min_delay_ms,
                    stab_tol_mv=stab_tol_mv,
                    timeout_ms=3000
                )

                if not self._is_running:
                    self.channel_finished.emit(ch_id, results, True, "")
                    return

                # 5. 稳定后读取板卡值（当前为模拟读取）
                board_v = float(self.read_board_ai_voltage_sim(ch_id, dmm_v, sim_fault))

                # 6. 误差与单点判定（必须稳定且误差在阈值内才算 PASS）
                abs_err_mv = round((board_v - float(dmm_v)) * 1000.0, 3)
                rel_err_pct = round(((board_v - float(dmm_v)) / float(dmm_v) * 100.0), 3) if abs(float(dmm_v)) > 1e-4 else 0.0
                is_pass = bool(is_stable and (abs(abs_err_mv) <= tol_mv))

                row_data = {
                    "idx": idx,
                    "set_v": set_v,
                    "dmm_v": dmm_v,
                    "board_v": board_v,
                    "abs_err_mv": abs_err_mv,
                    "rel_err_pct": rel_err_pct,
                    "settle_ms": settle_ms,
                    "stable": is_stable,
                    "pass": is_pass
                }
                results.append(row_data)

                self.log_msg.emit(
                    f"通道{ch_id+1} 点 {idx}/{len(voltages)}: 设定 {set_v:.2f}V | 万用表 {dmm_v:.5f}V | "
                    f"板卡 {board_v:.4f}V | 误差 {abs_err_mv:+.2f}mV | 稳定耗时 {settle_ms}ms"
                )
                self.point_measured.emit(ch_id, idx, float(set_v), float(dmm_v), float(board_v),
                                        float(abs_err_mv), float(rel_err_pct), int(settle_ms), bool(is_pass))

            self.log_msg.emit(f"通道{ch_id+1}【{ch_name}】测试完成，电源已安全归零断电。")
            self.channel_finished.emit(ch_id, results, False, "")

        except Exception as e:
            err_msg = self._format_error(e)
            self.log_msg.emit(err_msg)
            self.channel_finished.emit(ch_id, results, True, err_msg)

        finally:
            # 无论正常结束、用户停止还是网络异常，强制把电源归零并关闭输出！
            if psu is not None:
                psu.safe_shutdown()
                psu.close()
            if dmm is not None:
                dmm.close()

    @staticmethod
    def _format_error(e: Exception) -> str:
        """把底层异常翻译成可操作的提示，而不是甩一个错误码"""
        raw = str(e)
        msg = f"仪器通信或采集异常：{raw}"

        # VI_ERROR_TMO：VISA 超时
        if "-1073807339" in raw or "VI_ERROR_TMO" in raw or "Timeout expired" in raw:
            msg += (
                "\n\n【原因解析】VISA 读超时：命令已发出，但仪器在超时时间内没回完整应答。\n"
                "常见原因：\n"
                "  1) 万用表自动量程切换太慢 → 本程序已改为固定 60V 量程并放宽读超时至 20s\n"
                "  2) 仪器被别的程序（KickStart 等）占用 → 关闭它们再试\n"
                "  3) 仪器还在执行上一条命令 → 前面板按一下 Reset\n"
                "  4) USBTMC 在该指令上不可用 → 改用 LAN 方式，或把接口类型改成「虚拟串口」"
            )
        elif "VI_ERROR" in raw:
            msg += "\n\n【建议】先点顶部「🔍 深度诊断」按钮，逐环节定位问题所在。"
        elif "未找到 VISA 资源" in raw or "无法自动匹配" in raw:
            msg += (
                "\n\n【建议】USB 资源选错了：\n"
                "  • 若设备管理器显示「USB 测试与测量设备 (IVI)」→ 接口类型选 USBTMC\n"
                "  • 若设备管理器显示「USB 串口设备 (COMx)」→ 接口类型选「虚拟串口 (COM)」"
            )
        return msg
