"""手动校准窗口：0V / 5V / 10V 万用表闭环反馈输出 + 手动板卡校准命令。

【用途】
  • 使用 Keithley 2280S 电源 + DMM7510 万用表闭环反馈，精确输出 0V / 5V / 10V（及自定义电压）
  • 支持手动逐条发送板卡校准命令（CALIB_START / CALIB_POINT 零点 / CALIB_POINT 满量程 / CALIB_ABORT）
  • 实时打印整定过程、万用表读数、板卡应答与 TX/RX 十六进制原始帧，便于现场排查单通道问题

【安全】
  • 窗口关闭或点击「关闭输出」时，强制把电源归零并关闭输出（safe_shutdown）
  • 所有仪器读写与整定均在后台线程执行，不阻塞界面
"""
from __future__ import annotations

from datetime import datetime
import time

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QComboBox, QDoubleSpinBox, QGroupBox, QHBoxLayout, QLabel,
    QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from core.board import BoardSession
from core.board_proto import (
    CAL_POINT_FULL, CAL_POINT_ZERO, CHANNEL_FULL_SCALE_V,
)
from core.constants import (
    BOARD_CAL_ACK_TIMEOUT_S, DEFAULT_BOARD_ADDR, TRIM_ABS_TOL_V,
)
from core.drivers import (
    DMM_READ_TIMEOUT_S, PSU_READ_TIMEOUT_S,
    Keithley2280SDriver, KeithleyDMM7510Driver,
)
from core.transport import create_instrument_client
from core.trim import TRIM_PROBE_STEP_V, trim_psu_to_dmm


class _TaskWorker(QThread):
    """在后台线程执行单个耗时操作（仪器连接 / 闭环输出 / 板卡命令）。"""

    finished_ok = Signal(object)
    finished_err = Signal(str)
    log_msg = Signal(str)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn

    def run(self):
        try:
            res = self._fn(self.log_msg.emit)
            self.finished_ok.emit(res)
        except Exception as e:
            self.finished_err.emit(str(e))


class ManualCalibWindow(QWidget):
    """手动校准窗口：0V / 5V / 10V 闭环反馈输出 + 板卡手动校准。"""

    def __init__(
        self,
        get_inst_params,
        board_session: BoardSession,
        get_board_addr,
        ch_configs: list[dict],
        parent=None,
    ):
        super().__init__(parent)
        self.setWindowTitle("手动校准（万用表闭环反馈输出 · 0V / 5V / 10V）")
        self.resize(860, 680)

        self._get_inst_params = get_inst_params
        self._board_session = board_session
        self._get_board_addr = get_board_addr
        self._ch_configs = ch_configs

        self._psu: Keithley2280SDriver | None = None
        self._dmm: KeithleyDMM7510Driver | None = None
        self._worker: _TaskWorker | None = None
        self._connected = False
        self._output_active = False

        self._init_ui()
        self._update_controls()

    # ==========================================
    # UI 构建
    # ==========================================
    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setSpacing(10)

        # ---- 1. 仪器连接区 ----
        conn_group = QGroupBox("1. 仪器与采集卡连接（自动沿用主窗口顶部地址）")
        conn_lay = QHBoxLayout(conn_group)

        self.connect_btn = QPushButton("🔌 连接电源 + 万用表 + 采集卡")
        self.connect_btn.setMinimumHeight(36)
        self.connect_btn.setStyleSheet(
            "background-color: #1565C0; color: white; font-weight: bold; padding: 6px 14px;")
        self.connect_btn.clicked.connect(self.toggle_connect)

        conn_lay.addWidget(self.connect_btn)

        conn_lay.addWidget(QLabel("限流 (A):"))
        self.curr_spin = QDoubleSpinBox()
        self.curr_spin.setRange(0.005, 5.0)
        self.curr_spin.setDecimals(3)
        self.curr_spin.setSingleStep(0.01)
        self.curr_spin.setValue(0.050)
        self.curr_spin.setFixedWidth(85)
        conn_lay.addWidget(self.curr_spin)

        self.conn_status_lbl = QLabel("● 未连接")
        self.conn_status_lbl.setAlignment(Qt.AlignCenter)
        self.conn_status_lbl.setMinimumWidth(140)
        self.conn_status_lbl.setStyleSheet(
            "background-color: #616161; color: white; font-weight: bold; "
            "padding: 6px 10px; border-radius: 4px;")
        conn_lay.addWidget(self.conn_status_lbl)
        conn_lay.addStretch()
        root.addWidget(conn_group)

        # ---- 2. 万用表闭环反馈输出控制区 ----
        out_group = QGroupBox("2. 电压输出控制（万用表 DMM7510 闭环反馈整定）")
        out_lay = QVBoxLayout(out_group)
        out_lay.setSpacing(10)

        # 快捷输出按钮行：0V / 5V / 10V / 关闭输出
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.btn_0v = QPushButton("0V 输出\n（归零 · 保持输出）")
        self.btn_0v.setMinimumHeight(56)
        self.btn_0v.setStyleSheet(
            "QPushButton { background-color: #0277BD; color: white; font-size: 14px; "
            "font-weight: bold; border-radius: 5px; padding: 6px 14px; }"
            "QPushButton:disabled { background-color: #B0BEC5; color: #ECEFF1; }")
        self.btn_0v.clicked.connect(lambda: self.output_voltage(0.0))

        self.btn_5v = QPushButton("5V 输出\n（万用表闭环整定）")
        self.btn_5v.setMinimumHeight(56)
        self.btn_5v.setStyleSheet(
            "QPushButton { background-color: #2E7D32; color: white; font-size: 14px; "
            "font-weight: bold; border-radius: 5px; padding: 6px 14px; }"
            "QPushButton:disabled { background-color: #B0BEC5; color: #ECEFF1; }")
        self.btn_5v.clicked.connect(lambda: self.output_voltage(5.0))

        self.btn_10v = QPushButton("10V 输出\n（万用表闭环整定）")
        self.btn_10v.setMinimumHeight(56)
        self.btn_10v.setStyleSheet(
            "QPushButton { background-color: #EF6C00; color: white; font-size: 14px; "
            "font-weight: bold; border-radius: 5px; padding: 6px 14px; }"
            "QPushButton:disabled { background-color: #B0BEC5; color: #ECEFF1; }")
        self.btn_10v.clicked.connect(lambda: self.output_voltage(10.0))

        self.btn_off = QPushButton("■ 关闭输出\n（0V + OUTP OFF）")
        self.btn_off.setMinimumHeight(56)
        self.btn_off.setStyleSheet(
            "QPushButton { background-color: #C62828; color: white; font-size: 14px; "
            "font-weight: bold; border-radius: 5px; padding: 6px 14px; }"
            "QPushButton:disabled { background-color: #B0BEC5; color: #ECEFF1; }")
        self.btn_off.clicked.connect(self.turn_off_output)

        btn_row.addWidget(self.btn_0v, 1)
        btn_row.addWidget(self.btn_5v, 1)
        btn_row.addWidget(self.btn_10v, 1)
        btn_row.addWidget(self.btn_off, 1)
        out_lay.addLayout(btn_row)

        # 自定义电压 + 手动读一次万用表
        custom_row = QHBoxLayout()
        custom_row.addWidget(QLabel("自定义电压 (V):"))
        self.custom_v_spin = QDoubleSpinBox()
        self.custom_v_spin.setRange(0.0, 20.0)
        self.custom_v_spin.setDecimals(4)
        self.custom_v_spin.setSingleStep(0.5)
        self.custom_v_spin.setValue(2.5)
        self.custom_v_spin.setFixedWidth(100)
        custom_row.addWidget(self.custom_v_spin)

        self.btn_custom_v = QPushButton("⚡ 闭环输出自定义电压")
        self.btn_custom_v.setMinimumHeight(32)
        self.btn_custom_v.clicked.connect(
            lambda: self.output_voltage(self.custom_v_spin.value()))
        custom_row.addWidget(self.btn_custom_v)

        custom_row.addSpacing(20)
        self.btn_read_dmm = QPushButton("🔄 读取万用表")
        self.btn_read_dmm.setMinimumHeight(32)
        self.btn_read_dmm.clicked.connect(self.read_dmm_once)
        custom_row.addWidget(self.btn_read_dmm)
        custom_row.addStretch()
        out_lay.addLayout(custom_row)

        # 实时读数卡片
        meter_row = QHBoxLayout()
        meter_row.setSpacing(12)

        self.lbl_target = self._make_meter_box("目标电压", "--")
        self.lbl_psu_set = self._make_meter_box("电源最终设定", "--")
        self.lbl_dmm_meas = self._make_meter_box("万用表实测 (DMM7510)", "--", highlight=True)
        self.lbl_err_mv = self._make_meter_box("偏差 (实测 - 目标)", "--")

        meter_row.addWidget(self.lbl_target["box"], 1)
        meter_row.addWidget(self.lbl_psu_set["box"], 1)
        meter_row.addWidget(self.lbl_dmm_meas["box"], 2)
        meter_row.addWidget(self.lbl_err_mv["box"], 1)
        out_lay.addLayout(meter_row)

        root.addWidget(out_group)

        # ---- 3. 手动板卡校准命令区 ----
        cal_group = QGroupBox("3. 手动板卡校准命令（配合上方 0V / 5V / 10V 输出使用）")
        cal_lay = QVBoxLayout(cal_group)

        cal_row = QHBoxLayout()
        cal_row.addWidget(QLabel("选择通道:"))
        self.ch_combo = QComboBox()
        self.ch_combo.setMinimumWidth(200)
        for ch in self._ch_configs:
            cid = ch["id"] + 1
            fs = CHANNEL_FULL_SCALE_V.get(cid, ch.get("stop_v", 10.0))
            self.ch_combo.addItem(f"通道{cid}: {ch['name']} ({fs:g}V)", cid)
        cal_row.addWidget(self.ch_combo)

        self.btn_cal_start = QPushButton("① CALIB_START")
        self.btn_cal_zero = QPushButton("② 采零点 (0V)")
        self.btn_cal_full = QPushButton("③ 采满量程")
        self.btn_cal_abort = QPushButton("■ CALIB_ABORT")

        self.btn_cal_start.clicked.connect(self.send_calib_start)
        self.btn_cal_zero.clicked.connect(lambda: self.send_calib_point(CAL_POINT_ZERO))
        self.btn_cal_full.clicked.connect(lambda: self.send_calib_point(CAL_POINT_FULL))
        self.btn_cal_abort.clicked.connect(self.send_calib_abort)

        for b in (self.btn_cal_start, self.btn_cal_zero, self.btn_cal_full, self.btn_cal_abort):
            b.setMinimumHeight(34)
            b.setStyleSheet(
                "QPushButton { background-color: #6A1B9A; color: white; font-weight: bold; "
                "padding: 5px 10px; border-radius: 4px; }"
                "QPushButton:disabled { background-color: #B0BEC5; color: #ECEFF1; }")
            cal_row.addWidget(b)
        cal_row.addStretch()
        cal_lay.addLayout(cal_row)

        self.board_state_lbl = QLabel("板卡校准状态：未开始")
        self.board_state_lbl.setStyleSheet(
            "font-size: 12px; font-weight: bold; color: #455A64; padding: 2px 4px;")
        cal_lay.addWidget(self.board_state_lbl)

        root.addWidget(cal_group)

        # ---- 4. 操作日志区 ----
        log_group = QGroupBox("4. 手动校准日志（含整定明细与板卡十六进制原始帧）")
        log_lay = QVBoxLayout(log_group)

        self.log_edit = QPlainTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setFont(QFont("Consolas", 9))
        log_lay.addWidget(self.log_edit)

        log_btn_row = QHBoxLayout()
        clear_btn = QPushButton("清空日志")
        clear_btn.clicked.connect(self.log_edit.clear)
        log_btn_row.addStretch()
        log_btn_row.addWidget(clear_btn)
        log_lay.addLayout(log_btn_row)

        root.addWidget(log_group, 1)

    @staticmethod
    def _make_meter_box(title: str, init_val: str, highlight: bool = False) -> dict:
        box = QGroupBox(title)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(8, 6, 8, 6)
        val_lbl = QLabel(init_val)
        val_lbl.setAlignment(Qt.AlignCenter)
        if highlight:
            val_lbl.setStyleSheet(
                "font-size: 22px; font-weight: bold; color: #1B5E20; "
                "font-family: Consolas, monospace; padding: 4px;")
        else:
            val_lbl.setStyleSheet(
                "font-size: 15px; font-weight: bold; color: #263238; "
                "font-family: Consolas, monospace; padding: 4px;")
        lay.addWidget(val_lbl)
        return {"box": box, "val": val_lbl}

    # ==========================================
    # 状态与日志辅助
    # ==========================================
    def is_connected(self) -> bool:
        return self._connected

    def _append_log(self, msg: str):
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_edit.appendPlainText(f"[{ts}] {msg}")

    def _update_controls(self):
        busy = self._worker is not None and self._worker.isRunning()
        ready = self._connected and not busy

        self.connect_btn.setEnabled(not busy)
        self.curr_spin.setEnabled((not self._connected) and (not busy))

        if self._connected:
            self.connect_btn.setText("🔌 断开仪器（电源归零关闭）")
            self.connect_btn.setStyleSheet(
                "background-color: #455A64; color: white; font-weight: bold; padding: 6px 14px;")
            if busy:
                self.conn_status_lbl.setText("● 执行中 …")
                self.conn_status_lbl.setStyleSheet(
                    "background-color: #F57F17; color: white; font-weight: bold; "
                    "padding: 6px 10px; border-radius: 4px;")
            else:
                self.conn_status_lbl.setText("● 已连接 ✓")
                self.conn_status_lbl.setStyleSheet(
                    "background-color: #2E7D32; color: white; font-weight: bold; "
                    "padding: 6px 10px; border-radius: 4px;")
        else:
            self.connect_btn.setText("🔌 连接电源 + 万用表 + 采集卡")
            self.connect_btn.setStyleSheet(
                "background-color: #1565C0; color: white; font-weight: bold; padding: 6px 14px;")
            self.conn_status_lbl.setText("● 未连接")
            self.conn_status_lbl.setStyleSheet(
                "background-color: #616161; color: white; font-weight: bold; "
                "padding: 6px 10px; border-radius: 4px;")

        for b in (
            self.btn_0v, self.btn_5v, self.btn_10v, self.btn_off,
            self.btn_custom_v, self.btn_read_dmm,
        ):
            b.setEnabled(ready)

        board_ready = (not busy) and self._board_session.is_alive()
        for b in (self.btn_cal_start, self.btn_cal_zero, self.btn_cal_full, self.btn_cal_abort):
            b.setEnabled(board_ready)

    def _run_async(self, fn, on_ok=None, on_err=None):
        if self._worker is not None and self._worker.isRunning():
            return
        w = _TaskWorker(fn, self)
        w.log_msg.connect(self._append_log)

        def _ok(res):
            self._worker = None
            if on_ok:
                on_ok(res)
            self._update_controls()

        def _err(err_str):
            self._worker = None
            self._append_log(f"[ERR] {err_str}")
            if on_err:
                on_err(err_str)
            self._update_controls()

        w.finished_ok.connect(_ok)
        w.finished_err.connect(_err)
        self._worker = w
        self._update_controls()
        w.start()

    # ==========================================
    # 仪器连接 / 断开
    # ==========================================
    def toggle_connect(self):
        if self._connected:
            self._disconnect_instruments()
            return

        params = self._get_inst_params()
        board_addr = (self._get_board_addr() or DEFAULT_BOARD_ADDR).strip()
        curr_limit = float(self.curr_spin.value())

        def _do_connect(emit):
            psu = None
            dmm = None
            try:
                emit(f"连接电源 2280S [{params['psu_mode']}] {params['psu_addr']} …")
                psu_client = create_instrument_client(
                    params["psu_mode"], params["psu_addr"],
                    timeout=PSU_READ_TIMEOUT_S,
                    usb_iface=params["psu_usb_iface"],
                    baudrate=params["psu_baudrate"],
                )
                psu_client.connect()
                psu_idn = psu_client.query("*IDN?")
                emit(f"  电源 OK → {psu_idn}")
                psu = Keithley2280SDriver(psu_client)
                psu.init_output(curr_limit)
                emit(f"  电源已初始化（0V · 限流 {curr_limit:.3f} A · 输出开启）")

                emit(f"连接万用表 DMM7510 [{params['dmm_mode']}] {params['dmm_addr']} …")
                dmm_client = create_instrument_client(
                    params["dmm_mode"], params["dmm_addr"],
                    timeout=DMM_READ_TIMEOUT_S,
                    usb_iface=params["dmm_usb_iface"],
                    baudrate=params["dmm_baudrate"],
                )
                dmm_client.connect()
                dmm_idn = dmm_client.query("*IDN?")
                emit(f"  万用表 OK → {dmm_idn}")
                dmm = KeithleyDMM7510Driver(dmm_client)
                dmm.clear_errors()
                dmm.init_dcv()
                dmm.clear_errors()
                emit("  万用表已初始化（固定 10V 量程 / 1 NPLC）")

                if board_addr:
                    try:
                        self._board_session.ensure_connected(board_addr)
                        emit(f"采集卡 [{board_addr}] TCP 已连接")
                    except Exception as be:
                        emit(f"[WARN] 采集卡连接失败（不影响电源/万用表输出）：{be}")

                v0 = dmm.read_voltage()
                return (psu, dmm, v0)
            except Exception:
                if psu is not None:
                    psu.safe_shutdown()
                    psu.close()
                if dmm is not None:
                    dmm.close()
                raise

        def _on_ok(res):
            psu, dmm, v0 = res
            self._psu = psu
            self._dmm = dmm
            self._connected = True
            self._output_active = True
            self.lbl_target["val"].setText("0.0000 V")
            self.lbl_psu_set["val"].setText("0.00000 V")
            self.lbl_dmm_meas["val"].setText(f"{v0:.5f} V")
            self.lbl_err_mv["val"].setText(f"{v0 * 1000.0:+.2f} mV")
            self._append_log(f"[OK] 仪器就绪，当前万用表读数 {v0:.5f} V")

        def _on_err(err_str):
            QMessageBox.critical(self, "连接失败", f"仪器连接失败：\n{err_str}")

        self._run_async(_do_connect, _on_ok, _on_err)

    def _disconnect_instruments(self):
        if self._psu is not None:
            try:
                self._psu.safe_shutdown()
            except Exception:
                pass
            try:
                self._psu.close()
            except Exception:
                pass
            self._psu = None
        if self._dmm is not None:
            try:
                self._dmm.close()
            except Exception:
                pass
            self._dmm = None
        self._connected = False
        self._output_active = False
        self.lbl_target["val"].setText("--")
        self.lbl_psu_set["val"].setText("--")
        self.lbl_dmm_meas["val"].setText("--")
        self.lbl_err_mv["val"].setText("--")
        self._append_log("已断开电源与万用表（电源已归零关闭输出）")
        self._update_controls()

    # ==========================================
    # 0V / 5V / 10V 闭环反馈输出
    # ==========================================
    def output_voltage(self, target_v: float):
        if not self._connected or self._psu is None or self._dmm is None:
            return
        target_v = float(target_v)
        curr_limit = float(self.curr_spin.value())

        def _do_output(emit):
            psu = self._psu
            dmm = self._dmm
            # 若之前点过「关闭输出」，先重新开启输出
            if not self._output_active:
                psu.init_output(curr_limit)
                self._output_active = True

            if target_v <= 1e-6:
                emit("── 输出 0V（归零，保持输出开启）──")
                psu.zero_voltage()
                time.sleep(0.35)
                meas = float(dmm.read_voltage())
                emit(f"  万用表实测：{meas:.5f} V（偏差 {meas * 1000.0:+.2f} mV）")
                return {
                    "target_v": 0.0,
                    "set_v": 0.0,
                    "meas_v": meas,
                    "ok": abs(meas) <= 0.005,
                }

            emit(f"── 闭环输出 {target_v:g}V（万用表反馈整定，允差 ±{TRIM_ABS_TOL_V * 1000:.1f}mV）──")

            def _on_step(it, set_v, measured, err_v, done):
                emit(
                    f"  整定 {it}: 电源设定 {set_v:.5f}V → 万用表 {measured:.5f}V "
                    f"(偏差 {err_v * 1000:+.2f}mV){' ✓ 达标' if done else ''}")

            res = trim_psu_to_dmm(
                psu, dmm, target_v,
                abs_tol_v=TRIM_ABS_TOL_V,
                probe_step_v=TRIM_PROBE_STEP_V,
                on_step=_on_step,
            )
            # 整定结束后再读一次万用表确认稳定值
            time.sleep(0.2)
            final_meas = float(dmm.read_voltage())
            err_mv = (final_meas - target_v) * 1000.0
            if res.ok:
                emit(
                    f"[OK] 闭环达标：电源设定 {res.final_set_v:.5f}V → "
                    f"万用表实测 {final_meas:.5f}V（偏差 {err_mv:+.2f}mV）")
            else:
                emit(f"[WARN] 闭环未达标：{res.describe()}，当前实测 {final_meas:.5f}V")
            return {
                "target_v": target_v,
                "set_v": res.final_set_v,
                "meas_v": final_meas,
                "ok": res.ok,
            }

        def _on_ok(info):
            tv = info["target_v"]
            sv = info["set_v"]
            mv = info["meas_v"]
            err_mv = (mv - tv) * 1000.0
            self.lbl_target["val"].setText(f"{tv:.4f} V")
            self.lbl_psu_set["val"].setText(f"{sv:.5f} V")
            self.lbl_dmm_meas["val"].setText(f"{mv:.5f} V")
            self.lbl_err_mv["val"].setText(f"{err_mv:+.2f} mV")

        self._run_async(_do_output, _on_ok)

    def turn_off_output(self):
        if not self._connected or self._psu is None:
            return

        def _do_off(emit):
            self._psu.safe_shutdown()
            self._output_active = False
            emit("电源输出已归零并关闭（OUTP OFF）")
            meas = None
            if self._dmm is not None:
                time.sleep(0.15)
                try:
                    meas = float(self._dmm.read_voltage())
                    emit(f"  关断后万用表读数：{meas:.5f} V")
                except Exception:
                    pass
            return meas

        def _on_ok(meas):
            self.lbl_target["val"].setText("OFF")
            self.lbl_psu_set["val"].setText("0.00000 V")
            if meas is not None:
                self.lbl_dmm_meas["val"].setText(f"{meas:.5f} V")
            self.lbl_err_mv["val"].setText("--")

        self._run_async(_do_off, _on_ok)

    def read_dmm_once(self):
        if not self._connected or self._dmm is None:
            return

        def _do_read(emit):
            v = float(self._dmm.read_voltage())
            emit(f"万用表实测：{v:.5f} V")
            return v

        def _on_ok(v):
            self.lbl_dmm_meas["val"].setText(f"{v:.5f} V")

        self._run_async(_do_read, _on_ok)

    # ==========================================
    # 手动板卡校准命令（含 TX/RX 十六进制帧日志）
    # ==========================================
    @staticmethod
    def _hex_bytes(data: bytes) -> str:
        return " ".join(f"{b:02X}" for b in data) if data else "(空)"

    def _current_board_ch(self) -> int:
        return int(self.ch_combo.currentData())

    def send_calib_start(self):
        ch = self._current_board_ch()

        def _do(emit):
            ack = self._board_session.calib_start(ch, BOARD_CAL_ACK_TIMEOUT_S)
            client = self._board_session.get_client()
            if client is not None:
                emit(f"  TX: {self._hex_bytes(client.last_tx)}")
                emit(f"  RX: {self._hex_bytes(client.last_rx)}")
            emit(f"CALIB_START(通道{ch}) → {ack.describe()}")
            return (ch, ack)

        def _on_ok(res):
            c, ack = res
            self.board_state_lbl.setText(
                f"板卡校准状态：通道{c} · {ack.state_text}（{ack.result_text}）")

        self._run_async(_do, _on_ok)

    def send_calib_point(self, point_type: int):
        ch = self._current_board_ch()
        pt_name = "零点" if point_type == CAL_POINT_ZERO else "满量程"

        def _do(emit):
            dmm_v = None
            if self._dmm is not None:
                try:
                    dmm_v = float(self._dmm.read_voltage())
                    emit(f"  采点前万用表实测：{dmm_v:.5f} V")
                except Exception:
                    pass
            ack = self._board_session.calib_point(ch, point_type, BOARD_CAL_ACK_TIMEOUT_S)
            client = self._board_session.get_client()
            if client is not None:
                emit(f"  TX: {self._hex_bytes(client.last_tx)}")
                emit(f"  RX: {self._hex_bytes(client.last_rx)}")
            emit(f"CALIB_POINT(通道{ch}, {pt_name}) → {ack.describe()}")
            note = ack.consistency_note(ch)
            if note:
                emit(f"  {note}")
            return (ch, pt_name, ack, dmm_v)

        def _on_ok(res):
            c, pt_name, ack, dmm_v = res
            if dmm_v is not None:
                self.lbl_dmm_meas["val"].setText(f"{dmm_v:.5f} V")
            self.board_state_lbl.setText(
                f"板卡校准状态：通道{c} {pt_name} → {ack.result_text} · {ack.state_text} "
                f"(板卡 {ack.meas_v:.5f}V / 码值 {ack.adc_code})")

        self._run_async(_do, _on_ok)

    def send_calib_abort(self):
        def _do(emit):
            ack = self._board_session.calib_abort(BOARD_CAL_ACK_TIMEOUT_S)
            client = self._board_session.get_client()
            if client is not None:
                emit(f"  TX: {self._hex_bytes(client.last_tx)}")
                emit(f"  RX: {self._hex_bytes(client.last_rx)}")
            emit(f"CALIB_ABORT → {ack.describe()}")
            return ack

        def _on_ok(ack):
            self.board_state_lbl.setText(f"板卡校准状态：{ack.state_text}（已中止/回到空闲）")

        self._run_async(_do, _on_ok)

    # ==========================================
    # 关闭安全保护
    # ==========================================
    def closeEvent(self, event):
        if self._worker is not None and self._worker.isRunning():
            self._worker.wait(3000)
        self._disconnect_instruments()
        super().closeEvent(event)
