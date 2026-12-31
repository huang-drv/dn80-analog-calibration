"""后台测试线程：真实电源 + 万用表 + 闭环判稳 + 板卡读数。"""
from __future__ import annotations

import time

from .qt_compat import QtCore
QThread = QtCore.QThread
Signal = QtCore.Signal

from .board_proto import CHANNEL_FULL_SCALE_V
from .constants import (
    BOARD_CAL_ACK_TIMEOUT_S, BOARD_CAL_POINTS, BOARD_FIELD_INDEX,
    CALIB_FAIL, CAL_TARGET_GROUP, DEBUG_CAL_ONLY, MODE_CALIBRATE,
    MODE_CAL_THEN_PREC, MODE_PRECISION, SCPI_ERROR_TEXT, TRIM_ABS_TOL_V,
    TRIM_ON_PRECISION_POINTS,
)
from .drivers import (
    DMM_READ_TIMEOUT_S, PSU_READ_TIMEOUT_S,
    Keithley2280SDriver, KeithleyDMM7510Driver,
)
from .trim import TRIM_PROBE_STEP_V, TrimResult, trim_psu_to_dmm
from .transport import USB_IFACE_CDC, create_instrument_client


class ChannelTestWorker(QThread):
    # point_measured: (分组, 通道id, 序号, 设定V, DMM真值V, 板载值V,
    #                  绝对误差mV, 相对误差%, 稳定耗时ms, 是否通过)
    point_measured = Signal(str, int, int, float, float, float, float, float, int, bool)
    # channel_finished: (分组, 通道id, 结果列表, 是否中止, 错误信息)
    channel_finished = Signal(str, int, list, bool, str)
    # 【已废弃】旧版 K/D 校准完成信号。
    # 校准现在由板卡自己完成（EEPROM），上位机没有标定结果可报。
    # calibration_done = Signal(str, int, object)
    log_msg = Signal(str)
    # 【已删除】operator_prompt / operator_ready
    # 板卡校准不再需要人工确认接线：
    #   • 零点   → 电源电压自动归零（输出保持开启），板卡采 0V
    #   • 满量程 → 由电源供给，并用万用表整定到目标电压

    def __init__(self, ch_cfg: dict, common_params: dict, board_session=None):
        super().__init__()
        self.ch_cfg = ch_cfg
        self.params = common_params
        self._is_running = True
        # 采集卡会话（长连接，由主窗口持有、跨通道复用）
        self.board_session = board_session
        # 所属分组（GROUP_AI / GROUP_AO）：随信号一起发出，主窗口据此分派到对应页签
        self.group = common_params.get("group", "AI")
        # 测试模式：MODE_PRECISION / MODE_CALIBRATE / MODE_CAL_THEN_PREC
        #   MODE_CALIBRATE      → 只做板卡校准
        #   MODE_CAL_THEN_PREC  → 先板卡校准，再做精度测试
        self.cal_mode = common_params.get("cal_mode", MODE_PRECISION)

    def stop(self):
        self._is_running = False

    def read_board_voltage(self, ch_id: int, timeout: float = 2.0) -> float:
        """
        从真实采集卡（TCP 推流）读取被测件当前通道电压。

        绝对不回退任何模拟/假数据：
          • 等待电源稳定之后新到达的一帧 data: 报文（不拿上一测点的旧缓存）
          • 采集卡未连接、断流或超时无数据 → 直接抛 ConnectionError 中止测试
        """
        session = self.board_session
        if session is None:
            raise ConnectionError("采集卡未连接，无法读取被测件网口数据。")
        client = session.get_client()
        if client is None:
            raise ConnectionError("采集卡会话为空，无法读取被测件网口数据。")
        if client.error:
            raise ConnectionError(f"采集卡数据流异常：{client.error}")

        # 记录当前帧序号，等待稳态之后到达的新帧
        prev_seq = client.frame_count()
        frame = client.wait_for_new_frame(prev_seq, timeout=timeout)
        if not frame:
            raise ConnectionError(
                f"采集卡推流超时（{timeout:g}s 内未收到新的 data: 报文），"
                f"请检查板卡是否已响应 run 命令并正常推流。"
            )

        parse_key = self.ch_cfg.get("parse_key")
        idx = BOARD_FIELD_INDEX.get(parse_key)
        if idx is None:
            idx = ch_id
        if idx < 0 or idx >= len(frame):
            raise ConnectionError(
                f"采集卡报文通道下标越界：parse_key={parse_key!r}, idx={idx}, 帧长={len(frame)}"
            )
        return float(frame[idx])

    def _board_start(self) -> None:
        """
        打开采集卡推流（发送固件的 "run" 命令）并等待首帧到达。

        板卡是被动应答型：不发 run 就不会推数据，
        必须在每个通道精度测试【开始之前】打开并确认收到真实数据帧。
        """
        session = self.board_session
        if session is None:
            raise ConnectionError("采集卡未连接，无法启动推流（run）。")
        client = session.get_client()
        if client is None or client.error:
            raise ConnectionError(
                f"采集卡连接异常，无法启动推流：{client.error if client else '未连接'}"
            )
        if not client.streaming:
            if not session.start_stream():
                raise ConnectionError(
                    f"向采集卡发送 run 命令失败：{client.error or '未知错误'}"
                )
            self.log_msg.emit("采集卡已启动推流（run），等待首帧数据 …")

        prev_seq = client.frame_count()
        frame = client.wait_for_new_frame(prev_seq, timeout=3.0)
        if not frame:
            raise ConnectionError(
                "已发送 run 命令，但 3.0s 内未收到采集卡推送的 data: 报文。\n"
                "请检查板卡网络与固件推流状态（已禁止使用模拟假数据）。"
            )
        self.log_msg.emit(
            f"采集卡推流正常（已收到真实网口帧：{', '.join(f'{v:.4f}' for v in frame)}）"
        )

    def _board_stop(self) -> None:
        """
        关闭采集卡推流（发送固件的 "exit" 命令）。

        必须在【测试结束之后】关闭，否则板卡会一直空转推数据。
        """
        session = self.board_session
        if session is None:
            return
        try:
            client = session.get_client()
            if client is None or not client.streaming:
                return
            if session.stop_stream():
                self.log_msg.emit("采集卡已停止推流（exit）")
        except Exception:
            pass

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

        if dmm is None:
            raise RuntimeError("基准万用表 DMM7510 未连接，无法执行闭环判稳。")

        while self._is_running:
            elapsed_ms = int((time.perf_counter() - start_t) * 1000)
            # 真实 DMM7510 采样
            curr_v = dmm.read_voltage()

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

    # ==========================================
    # 【已删除】旧版 K/D 校准（上位机拟合增益与零点偏置）
    #
    # 为什么删掉：
    #   校准由【板卡】自己完成（板卡二进制协议 CALIB_START/POINT/ABORT）——
    #   板卡自己采样、自己校验、自己把校准参数写进 EEPROM。
    #   上位机再算一套 K/D 并在精度评定时套用修正，等于【二次修正】，
    #   会把板卡真实的误差掩盖掉，测出来的就不是板卡的真实精度了。
    #
    # 所以：校准 = 板卡的事；精度测试 = 直接比板卡读数 vs 万用表真值。
    #
    # core/calibration.py（K/D 拟合模块）已整体删除。
    # ==========================================

    # ==========================================
    # 电源输出闭环整定（以万用表为准）
    # ==========================================
    def _trim_output(self, psu, dmm, target_v: float,
                     ch_id: int, ch_name: str) -> TrimResult | None:
        """
        把电源输出整定到目标电压（以万用表实测为准）。

        电源设定值 ≠ 实际输出值（电源精度 + 负载压降 + 温漂），
        这里反复微调电源设定值，直到万用表读数与目标的偏差在允差内。

        允差是【绝对值 ±5mV】（不是百分比）：
            目标 10V  → 9.995 ~ 10.005 算达标
            目标 0.5V → 0.495 ~ 0.505 算达标
        偏正偏负都可以（「以万用表为准」）。

        返回 TrimResult；未连接仪器时返回 None。
        """
        def _on_step(it, set_v, measured, err_v, done):
            if not self._is_running:
                return
            self.log_msg.emit(
                f"    整定 {it}: 设定 {set_v:.5f}V → 万用表 {measured:.5f}V "
                f"(偏差 {err_v * 1000:+.2f}mV){' ✓ 达标' if done else ''}")

        res = trim_psu_to_dmm(psu, dmm, target_v,
                              abs_tol_v=TRIM_ABS_TOL_V,
                              probe_step_v=TRIM_PROBE_STEP_V,
                              on_step=_on_step)
        if res.trace:
            first_set, first_meas = res.trace[0]
            if first_meas is not None:
                self.log_msg.emit(
                    f"  ▶ 整定 通道{ch_id+1}【{ch_name}】目标 {target_v:.4f}V "
                    f"（允差 ±{res.tol_v * 1000:.1f}mV）："
                    f"初始设定 {first_set:.4f}V 实测 {first_meas:.5f}V "
                    f"(偏差 {(first_meas - target_v) * 1000:+.1f}mV)")
        # 上下两侧各自测到的最小误差
        if res.best_below:
            s, m = res.best_below
            self.log_msg.emit(
                f"    偏低端最小误差：设定 {s:.5f}V → 实测 {m:.5f}V "
                f"({(m - target_v) * 1000:+.2f}mV)")
        if res.best_above:
            s, m = res.best_above
            self.log_msg.emit(
                f"    偏高端最小误差：设定 {s:.5f}V → 实测 {m:.5f}V "
                f"({(m - target_v) * 1000:+.2f}mV)")
        if res.ok:
            self.log_msg.emit(
                f"    ✓ 整定达标：最终设定 {res.final_set_v:.5f}V，"
                f"实测 {res.measured_v:.5f}V，"
                f"绝对误差 {res.abs_err_v * 1000:+.2f}mV "
                f"(±{res.tol_v * 1000:.1f}mV 内)")
        else:
            self.log_msg.emit(f"  [WARN] 整定未达标：{res.describe()}")
        return res

    # ==========================================
    # 板卡二进制校准流程（core/board_proto.py 协议）
    #
    # 与上面的 _run_calibration 不同，这条路径【不依赖万用表】：
    #   CALIB_START (0x20)  → 数据域：通道号（1 字节）
    #   CALIB_POINT (0x21)  → 数据域：通道号 + 点类型（各 1 字节）
    #   CALIB_ABORT (0x22)  → 数据域：空
    #
    # 【上位机不发送任何电压值】—— 板卡自己知道各通道量程，
    # 自己采样、自己校验、自己写 EEPROM。
    # 上位机只负责按协议发命令、读应答、报状态，
    # 并在每个采集点前提示操作员把信号源接到正确电压。
    # ==========================================
    def _run_board_calibration(self, psu, dmm, ch_id: int, ch_name: str) -> bool:
        """
        执行一次板卡二进制校准。

        步骤：
            1. 若有电源，把电压归零（输出保持开启，零点基准更干净）
            2. CALIB_START：告知板卡「现在校准通道 N」
            3. CALIB_POINT 零点 → 采 0V
            4. CALIB_POINT 满量程 → 接满量程电压 → 采集
            5. CALIB_ABORT：回到空闲状态

        参数 dmm：可选。给定时，满量程点会用【万用表实测值】反推
        电源该设多少（电源设定值 ≠ 实际输出值），保证送到板卡的是准确电压。

        返回 True 表示校准成功。
        """
        session = self.board_session
        if session is None:
            self.log_msg.emit("[ERR] 采集卡未连接，无法执行板卡校准。")
            return False

        client = session.get_client()
        if client is None or client.error:
            self.log_msg.emit(f"[ERR] 采集卡连接异常：{client.error if client else '未连接'}")
            return False

        # 板卡协议的通道号是 1~5（界面里的通道1~5）
        board_ch = ch_id + 1
        # 满量程电压仅用于【提示操作员接什么电压】，不发到板卡
        full_scale_v = CHANNEL_FULL_SCALE_V.get(board_ch)
        if full_scale_v is None:
            # 兜底：用通道配置的量程上限
            full_scale_v = float(self.ch_cfg.get("stop_v", 10.0))
        self.log_msg.emit(
            f"── 板卡校准：通道{ch_id+1}【{ch_name}】(板卡通道号 {board_ch}) ──")

        # 校准零点：把电源电压归零，但【保持输出开启】
        # ⚠️ 这里【不能】用 safe_shutdown（关输出）：
        #    输出关断后板卡输入端会浮空，拾取到几十 mV 的寄生电压，
        #    零点基准反而不干净。
        #    输出开着、电压给 0V —— 是一个低阻的干净零点。
        #    这样也不需要「关输出 → 等放电 → 再采」这一整套动作。
        if psu is not None:
            psu.zero_voltage()
            self.log_msg.emit("  电源电压已归零（输出保持开启，准备采集零点）")
            # ⚠️ 仍需等一下：电压刚改到 0，板卡输入端的电容/寄生耦合
            #    要时间放电到接近 0；同时也让 DMM 从上一次的读数恢复到 0。
            time.sleep(0.5)

        # ---- 1. CALIB_START（只带通道号）----
        try:
            ack = session.calib_start(board_ch, BOARD_CAL_ACK_TIMEOUT_S)
        except Exception as e:
            self.log_msg.emit(f"[ERR] CALIB_START 失败：{e}")
            return False
        self.log_msg.emit(f"  CALIB_START(通道{board_ch}) → {ack.describe()}")
        _note = ack.consistency_note(board_ch)
        if _note:
            self.log_msg.emit(f"  {_note}")
        if not ack.ok:
            self.log_msg.emit(f"[ERR] 板卡拒绝开始校准：{ack.result_text}")
            self._safe_board_abort(session)
            return False
        self.log_msg.emit(
            f"  ★ 板卡现已锁定在【通道{board_ch}】，"
            f"后续 CALIB_POINT 必须带同一个通道号")

        # ---- 2. CALIB_POINT × N（零点 → 满量程）----
        for kind in BOARD_CAL_POINTS:
            if not self._is_running:
                self.log_msg.emit("[WARN] 板卡校准已手动停止，发送 CALIB_ABORT 中止。")
                self._safe_board_abort(session)
                return False

            if kind == "zero":
                point_type = 0
                point_name = "零点"
                hint_v = 0.0
            else:
                point_type = 1
                point_name = "满量程"
                hint_v = float(full_scale_v)

            # ---- 满量程点：如果有电源，就由电源供信号 ----
            # 电源「设定值」≠「实际输出值」，所以用万用表整定后再采点，
            # 保证送到板卡的确实是满量程电压。
            #
            # ⚠️ 这里【不能】再调 init_output()：
            #    init_output 会先 ":OUTP OFF" 再 ":OUTP ON"，
            #    也就是在零点刚采完、还没进满量程的时候，
            #    把输出关一次再开一次 —— 白白多一轮 ON/OFF 跳变，
            #    跳变期间被测件上的电压会掉到 0V 再冲上来。
            #    输出从连接时开一次就保持开启，直到最后统一关断。
            #    这里只改电压设定值（限流在连接时已设好）。
            if psu is not None and kind != "zero":
                self.log_msg.emit(
                    f"  ▶ 满量程点由电源供给：目标 {hint_v:g}V"
                    f"（以万用表实测为准整定）")
                try:
                    psu.set_voltage(hint_v)
                except Exception as e:
                    self.log_msg.emit(f"[WARN] 电源设置失败：{e}")
                if dmm is not None:
                    trim_res = self._trim_output(psu, dmm, hint_v, ch_id, ch_name)
                    if trim_res is not None and not trim_res.ok:
                        self.log_msg.emit(
                            f"  [WARN] 满量程整定未达标（{trim_res.describe()}），"
                            f"仍继续采点。")

                    # ⚠️ 整定之后必须【闭环判稳】再采点。
                    #    整定的最后一步是「把电源设回最佳点」，电源输出到
                    #    目标值需要建立时间；不等稳定就发 CALIB_POINT，
                    #    板卡采样时拿到的还是旧电压 —— 表现为
                    #    「万用表 9.99945V，板卡却报 电压不符 / 实测 0.00000V」。
                    #    这里复用精度测试那套判稳逻辑，保证送进板卡的电压
                    #    已经稳定在目标值上。
                    cal_min_delay_ms = int(self.params.get("min_delay_ms", 300))
                    cal_stab_tol_mv = float(self.params.get("stab_tol_mv", 0.20))
                    is_stable, stable_v, settle_ms = self.wait_until_stable(
                        dmm=dmm,
                        target_v=hint_v,
                        min_delay_ms=cal_min_delay_ms,
                        stab_tol_mv=cal_stab_tol_mv,
                        timeout_ms=5000,
                    )
                    self.log_msg.emit(
                        f"  ▶ 整定后判稳：{'已稳定' if is_stable else '未稳定'}，"
                        f"实测 {stable_v:.5f}V（耗时 {settle_ms}ms）")
                    if not is_stable:
                        self.log_msg.emit(
                            f"  [WARN] 满量程信号未稳定（实测 {stable_v:.5f}V，"
                            f"目标 {hint_v:g}V），仍继续采点。")
                    else:
                        # 稳定后的实测值才代表真正送进板卡的电压
                        dev_mv = (float(stable_v) - float(hint_v)) * 1000.0
                        self.log_msg.emit(
                            f"  ▶ 送入板卡电压 = {stable_v:.5f}V"
                            f"（偏差 {dev_mv:+.2f}mV）")
            elif kind == "zero":
                # 零点：电源电压已归零（输出保持开启），板卡采 0V，不需要人工接线
                self.log_msg.emit(
                    f"  ▶ 零点采集：电源已归零，板卡采 0V")
                # ⚠️ 用万用表确认一下真的已经归零了。
                #    万用表读的是「板卡通道上那个点」的电压 ——
                #    如果这里读出来不是 ~0V，说明信号没断干净，
                #    板卡必然采不到零，提前发现比让板卡判失败好。
                if dmm is not None:
                    try:
                        zv = dmm.read_voltage()
                        self.log_msg.emit(
                            f"  ▶ 万用表在板卡通道读到 {zv * 1000.0:+.2f}mV"
                            f"（零点基准）")
                        if abs(zv) > 0.005:
                            self.log_msg.emit(
                                "  [WARN] 零点基准不是 0 —— 板卡采零点时"
                                "大概率会被判「电压不符」。请确认："
                                "① 电源确实已归零（输出保持开启）；"
                                "② 通道上没接别的电压源；"
                                "③ 传感器通道的固有偏置（此时需要板卡支持"
                                "带偏置零点校准）。")
                    except Exception as e:
                        self.log_msg.emit(
                            f"  [WARN] 读零点基准失败（不影响继续）：{e}")
            else:
                # 无电源时的满量程点：只写日志，不再弹窗打断操作员
                # （现场电压需人工设置，操作员自行确认）
                self.log_msg.emit(
                    f"  ▶ 满量程点：请确认信号源已接到 {hint_v:g}V 并稳定，继续采点 …")

            try:
                ack = session.calib_point(board_ch, point_type,
                                          BOARD_CAL_ACK_TIMEOUT_S)
            except Exception as e:
                self.log_msg.emit(f"[ERR] CALIB_POINT({point_name}) 失败：{e}")
                self._safe_board_abort(session)
                return False

            self.log_msg.emit(f"  CALIB_POINT({point_name}) → {ack.describe()}")

            # ⚠️ 自洽性检查：实测电压与 ADC 码必须互相印证。
            #    字节序解析错了不会有任何报错，只会静悄悄地让校准失败，
            #    这里主动检查并报出来（详见 CalibResult.consistency_note）。
            note = ack.consistency_note(board_ch)
            if note:
                self.log_msg.emit(f"  {note}")

            if not ack.ok:
                # 板卡采到的电压和期望差太多时，要把两边的值都摆出来，
                # 否则现场只能看到一句「电压不符」，无从判断是
                # 「信号没送到板卡」还是「电压精度不够」。
                self.log_msg.emit(
                    f"[ERR] {point_name}采集失败：{ack.result_text}")

                # 万用表实测（零点也要读，用来判断是「信号没断干净」
                # 还是「板卡自身的零点偏置」）
                cur_v = None
                if dmm is not None:
                    try:
                        cur_v = dmm.read_voltage()
                    except Exception:
                        cur_v = None

                self.log_msg.emit(
                    f"  ├ 板卡采到：{ack.meas_v:.5f}V"
                    f"（码值 {ack.adc_code}）")
                self.log_msg.emit(f"  ├ 期望电压：{hint_v:g}V")
                if cur_v is not None:
                    self.log_msg.emit(f"  ├ 万用表实测：{cur_v:.5f}V")
                    self.log_msg.emit(
                        f"  └ 板卡 vs 万用表 偏差："
                        f"{(ack.meas_v - cur_v) * 1000.0:+.2f}mV")

                if kind == "zero":
                    # 零点：板卡采到的是一个【本该为 0 的小电压】
                    self.log_msg.emit(
                        f"  ⚠️ 零点偏差 {ack.meas_v * 1000.0:+.1f}mV "
                        f"（占满量程 {ack.meas_v / float(full_scale_v) * 100.0:.3f}%）")
                    if cur_v is not None and abs(cur_v) > 0.01:
                        self.log_msg.emit(
                            "  └ ⚠️ 万用表在板卡通道上也读到 "
                            f"{cur_v * 1000.0:+.1f}mV —— 信号源没断干净，"
                            "或通道上有别的电压源。")
                    else:
                        self.log_msg.emit(
                            "  └ ⚠️ 万用表读到 ~0V，说明信号源确实已归零 —— "
                            "这个偏差来自【板卡自身】"
                            "（ADC 零点偏置 / 传感器通道的寄生热电势 / 地环路）。")
                        self.log_msg.emit(
                            "  └ 排查方向：① 通道1 是不是接了传感器而不是"
                            "电压源（传感器带偏置很正常）；"
                            "② 换到通道3~5（5V量程、偏置更小）试试；"
                            "③ 板卡固件的零点容差是否可调。")
                else:
                    if ack.meas_v < 0.05 and hint_v > 0.5:
                        self.log_msg.emit(
                            "  └ ⚠️ 板卡几乎没采到电压 —— 多半是【信号没送到板卡】"
                            "（接线/通道不对），不是精度问题。请先查接线。")
                    else:
                        self.log_msg.emit(
                            "  └ ⚠️ 板卡采到了电压但判定不符 —— 检查电压精度、"
                            "或板卡量程与信号是否匹配。")
                self._safe_board_abort(session)
                return False

        # ---- 3. CALIB_ABORT ----
        self._safe_board_abort(session)
        self.log_msg.emit(f"[OK] 通道{ch_id+1} 板卡校准完成。")
        return True

    # 【已删除】_wait_operator_ready / notify_operator_ready
    # 板卡校准不再弹窗等待人工确认：
    #   • 零点   → 电源电压自动归零（输出保持开启），板卡采 0V
    #   • 满量程 → 由电源供给并用万用表整定
    # 现场电压若需人工设置，只在日志里提示。

    @staticmethod
    def _safe_board_abort(session):
        """发送 CALIB_ABORT，失败只记日志不抛异常（用于收尾清理）"""
        try:
            ack = session.calib_abort()
            return ack
        except Exception:
            return None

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

        psu: Keithley2280SDriver | None = None
        dmm: KeithleyDMM7510Driver | None = None
        results = []

        try:
            # 1. 建立真实仪器连接与初始化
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
            # 初始化只做一次：设 0V + 限流，然后开输出。
            # 输出从这一刻起保持开启，直到通道测试结束才统一关断，
            # 中间不再有多余的 ON/OFF 动作。
            psu.init_output(curr_limit)
            self.log_msg.emit("  [3/3] 电源初始化完成（输出已开启 @0V，限流 "
                              f"{curr_limit:.3f} A）")

            # --- 万用表 ---
            dmm_client, _ = self._connect_instrument(
                "万用表 DMM7510", dmm_mode, dmm_addr, "dmm", dmm_usb_iface, dmm_baud)
            dmm = KeithleyDMM7510Driver(dmm_client)
            self.log_msg.emit("  [3/3] 初始化万用表 DCV 模式 …")
            # 先清空仪器错误队列，避免历史错误干扰后面的读数
            dmm.clear_errors()
            dmm.init_dcv()
            # init_dcv 内部也会清一次；这里再清一次，
            # 确保初始化过程中产生的错误（哪怕 init_dcv 没清干净）
            # 不会留到后面被 :SYST:ERR? 读出来，误报成"现在还在出错"
            dmm.clear_errors()
            self.log_msg.emit("  [3/3] 万用表初始化完成（固定 10V 量程 / 1 NPLC）")

            # 2. 生成扫描序列
            voltages = []
            curr = start_v
            while curr <= stop_v + 1e-6:
                voltages.append(round(curr, 4))
                curr += step_v

            # ==========================================
            # 2.5 校准阶段（可选）
            #     校准由【板卡】自己完成（板卡二进制协议）：
            #     板卡自己采样、自己校验、自己把校准参数写进 EEPROM。
            #     上位机只发「通道号 + 点类型」，不参与标定运算，
            #     所以这里【没有】K/D 拟合、也【没有】软件修正 ——
            #     板卡读出的值已经包含了板卡自己的校准参数。
            #
            #     ⚠️ 校准只作用于 AI 组；AO 组一律只做精度测试。
            # ==========================================
            if self.params.get("do_calibrate") and self.group != CAL_TARGET_GROUP:
                self.log_msg.emit(
                    f"AO 组不做精度校准，通道{ch_id+1}【{ch_name}】直接做精度测试。")

            # ==========================================
            # 2.5a 板卡二进制校准（板卡协议 CALIB_START/POINT/ABORT）
            #      校准参数由板卡自己写入 EEPROM（上位机不发电压值）。
            #
            #      【校准】模式   → 只做板卡校准
            #      【校+精】模式 → 先做板卡校准，再自动接着做精度测试
            #
            #      ⚠️ 板卡校准需要操作员手动接线（零点 0V / 满量程），
            #         界面会弹出确认提示。
            # ==========================================
            if self.cal_mode in (MODE_CALIBRATE, MODE_CAL_THEN_PREC):
                if self.group != CAL_TARGET_GROUP:
                    self.log_msg.emit(
                        f"[WARN] 板卡校准只作用于 AI 组，通道{ch_id+1}（{ch_name}）跳过校准。")
                else:
                    self.log_msg.emit(
                        f"════════ 板卡校准流程（CALIB_START → POINT×2 → ABORT） ════════")
                    ok = self._run_board_calibration(psu=psu, dmm=dmm,
                                                      ch_id=ch_id, ch_name=ch_name)
                    if not ok:
                        self.log_msg.emit(
                            f"[ERR] 通道{ch_id+1}【{ch_name}】板卡校准失败。")
                        # ⚠️ 校准失败【不是】通信错误：
                        #    stopped=False + 带 CALIB_FAIL 前缀的错误信息，
                        #    让界面显示「校准失败」而不是弹「仪器通信错误」。
                        self.channel_finished.emit(
                            self.group, ch_id, results, False, CALIB_FAIL + "板卡校准失败")
                        return
                    self.log_msg.emit(
                        "════════ 板卡校准完成 ════════")

                    # 校+精模式：校准完成后等待 0.5s 再进入精度测试
                    if self.cal_mode == MODE_CAL_THEN_PREC:
                        delay = float(self.params.get("cal_to_precision_delay_s", 0.5))
                        self.log_msg.emit(f"校准完成，{delay:g}s 后开始精度测试 …")
                        waited = 0.0
                        while waited < delay and self._is_running:
                            time.sleep(min(0.05, delay - waited))
                            waited += 0.05
                        if not self._is_running:
                            self.channel_finished.emit(self.group, ch_id, results, True, "")
                            return
                    else:
                        # 【校准】模式：只做校准，结束该通道
                        self.log_msg.emit("════════ 校准模式完成，已跳过精度测试 ════════")
                        self.channel_finished.emit(self.group, ch_id, results, False, "")
                        return

            # ==========================================
            # 3. 启动采集（对应固件的 run 命令）
            #     板卡是被动应答型：不发 run 就没有数据。
            #     必须在【开始测试之前】打开，测完在 finally 里关掉。
            # ==========================================
            self._board_start()

            self.log_msg.emit(f"开始测试 [{self.params['sn']}] -> 通道{ch_id+1}【{ch_name}】({start_v}~{stop_v}V)...")

            for idx, set_v in enumerate(voltages, start=1):
                if not self._is_running:
                    self.log_msg.emit(f"通道{ch_id+1}【{ch_name}】已手动停止！")
                    self.channel_finished.emit(self.group, ch_id, results, True, "")
                    return

                # 3. 电源整定：以【万用表实测】为准，把输出调到目标电压
                #    （电源设定 10V 实测 9.86V 时，反向微调设定值直到万用表读数对上）
                trim_info = ""
                if psu is not None and dmm is not None and TRIM_ON_PRECISION_POINTS:
                    trim_res = self._trim_output(psu, dmm, set_v, ch_id, ch_name)
                    if trim_res is not None:
                        trim_info = (f" | 整定 {trim_res.iterations} 次 → "
                                     f"设定 {trim_res.final_set_v:.5f}V "
                                     f"实测 {trim_res.measured_v:.5f}V "
                                     f"({'达标' if trim_res.ok else '未达标'})")
                elif psu is not None:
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
                    self.channel_finished.emit(self.group, ch_id, results, True, "")
                    return

                # 5. 稳定后读取真实板卡网口值（不回退任何模拟数据）
                #    ⚠️ 这里【不做任何软件修正】：板卡读出的值已经包含了
                #       板卡自己写入 EEPROM 的校准参数，软件的 K/D 修正
                #       会造成二次修正，把真实的板卡误差掩盖掉。
                board_v = self.read_board_voltage(ch_id)

                # 6. 误差与单点判定（必须稳定且误差在阈值内才算 PASS）
                abs_err_mv = round((board_v - float(dmm_v)) * 1000.0, 3)
                rel_err_pct = round(((board_v - float(dmm_v)) / float(dmm_v) * 100.0), 3) if abs(float(dmm_v)) > 1e-4 else 0.0
                is_pass = bool(is_stable and (abs(abs_err_mv) <= tol_mv))

                row_data = {
                    "idx": idx,
                    "set_v": set_v,
                    "dmm_v": dmm_v,
                    "board_v": board_v,
                    "board_v_raw": board_v,
                    "abs_err_mv": abs_err_mv,
                    "rel_err_pct": rel_err_pct,
                    "settle_ms": settle_ms,
                    "stable": is_stable,
                    "pass": is_pass
                }
                results.append(row_data)

                self.log_msg.emit(
                    f"通道{ch_id+1} 点 {idx}/{len(voltages)}: 目标 {set_v:.2f}V | "
                    f"万用表 {dmm_v:.5f}V | "
                    f"板卡 {board_v:.4f}V | 误差 {abs_err_mv:+.2f}mV | 稳定耗时 {settle_ms}ms"
                    f"{trim_info}")
                self.point_measured.emit(self.group, ch_id, idx, float(set_v), float(dmm_v),
                                        float(board_v), float(abs_err_mv),
                                        float(rel_err_pct), int(settle_ms), bool(is_pass))

            self.log_msg.emit(f"通道{ch_id+1}【{ch_name}】测试完成，电源已安全归零断电。")
            self.channel_finished.emit(self.group, ch_id, results, False, "")

        except Exception as e:
            err_msg = self._format_error(e)
            self.log_msg.emit(err_msg)
            self.channel_finished.emit(self.group, ch_id, results, True, err_msg)

        finally:
            # 无论正常结束、用户停止还是网络异常，强制把电源归零并关闭输出！
            if psu is not None:
                psu.safe_shutdown()
                psu.close()
            if dmm is not None:
                dmm.close()
            # 采集卡也要停推（对应固件的 exit），否则板卡会一直空转推数据
            self._board_stop()

    @staticmethod
    def _format_error(e: Exception) -> str:
        """把底层异常翻译成可操作的提示，而不是甩一个错误码"""
        raw = str(e)
        msg = f"仪器通信或采集异常：{raw}"

        # ⚠️ SCPI 仪器错误码（IEEE 488.2 标准负码）—— 这是【仪器返回的】，
        #    不是 VISA 错误码。最常见的就是 -102 语法错误。
        scpi_err = None
        for code, desc in SCPI_ERROR_TEXT.items():
            if f"{code}" in raw and ("万用表报错" in raw or "SCPI" in raw.upper()
                                     or desc in raw):
                scpi_err = (code, desc)
                break
        if scpi_err is not None:
            code, desc = scpi_err
            msg += (
                f"\n\n【原因解析】万用表返回 SCPI 错误 {code}（{desc}）——"
                f"这是仪器解析命令时报的错，说明【发出去的命令语法不被接受】。\n"
                f"常见原因：\n"
                f"  1) 量程参数非法 → DMM7510 的 DCV 合法量程只有 "
                f"100mV / 1V / 10V / 100V / 1000V\n"
                f"  2) 命令里带了仪器不接受的引号或分隔符\n"
                f"  3) 仪器不在远程模式 → 前面板按一下 Reset\n"
                f"  4) 错误留在队列里没清 → 后续查询可能超时"
                f"（程序已在初始化时用 *CLS + :SYST:ERR? 清队列）"
            )
            if code == -113:
                msg += (
                    "\n\n【-113 专项】-113 = Undefined header："
                    "报头【语法正确】但【本机不认识这条命令】。\n"
                    "  • 如果这条错误出现在【没有发过新命令】的时候 —— "
                    "多半是上一条命令的残留应答被误读了\n"
                    "    （程序现在每次查询前都会 drain() 排空缓冲区）\n"
                    "  • 如果确实发过新命令 —— 检查命令拼写，"
                    "尤其是仪器型号/固件版本是否支持该命令\n"
                    "  • 也可以在 DMM 前面板按 Reset 恢复远程状态"
                )
            elif code == -102:
                msg += (
                    "\n\n【-102 专项】-102 = Syntax error：命令的【参数格式】不对。\n"
                    "  • 检查数值参数：范围、小数位数、单位后缀\n"
                    "  • 检查字符串参数是否带了不该有的引号"
                )

        # VI_ERROR_TMO：VISA 超时
        elif "-1073807339" in raw or "VI_ERROR_TMO" in raw or "Timeout expired" in raw:
            msg += (
                "\n\n【原因解析】VISA 读超时：命令已发出，但仪器在超时时间内没回完整应答。\n"
                "常见原因：\n"
                "  1) 万用表自动量程切换太慢 → 本程序已改为固定 10V 量程并放宽读超时至 20s\n"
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
