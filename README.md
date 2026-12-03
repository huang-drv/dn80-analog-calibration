# 模拟量采集精度测试系统

> 真实仪器 SCPI 通信 + 闭环判稳 + 整机 5 路 AI 精度评定 + Excel 报告

## 快速开始

```powershell
cd C:\Users\HUANG\Desktop\scpi-calibrator
.\.venv\Scripts\python.exe main.py
```

首次使用 / 换电脑部署见 [部署](#部署)。

**通信方式**

| 方式 | 地址格式 | 说明 |
|---|---|---|
| 🌐 LAN | `192.168.1.102:5025` | Raw SCPI over TCP，默认端口 5025 |
| 🔌 USB | `USB0::0x05E6::0x2280::4344351::INSTR` | 后面板 USB Type-B，USBTMC |
| 🔗 串口 | `COM5` / `ASRL5::INSTR` | RS-232，默认 9600 8N1 |

> ⚠️ **安全保护**：无论正常结束、手动停止还是通信异常，程序都会强制把电源电压归零并关闭输出。

**查看历史数据**：点「📂 历史报告查看」打开独立窗口，可加载多份 `.xlsx` 报告叠加对比曲线。
该窗口与主窗口状态完全隔离，不会影响当前测试数据。

---

## 项目结构

```
scpi-calibrator/
├── main.py              # 入口（仅建 QApplication + 主窗口）
├── core/                # 核心层，不依赖 PySide6，可独立测试
│   ├── constants.py     #   常量、路径、通信方式
│   ├── config.py        #   channels_config.json 读写
│   ├── transport.py     #   SCPI 传输层（Socket / VISA）+ 资源枚举
│   ├── drivers.py       #   2280S / DMM7510 驱动
│   ├── evaluator.py     #   精度评定
│   ├── report.py        #   Excel 报告 + 日汇总 CSV
│   ├── importer.py      #   历史报告解析（导入查看曲线）
│   └── worker.py        #   后台测试线程
├── ui/                  # 界面层
│   ├── connection_widget.py / channel_dialog.py
│   ├── channel_tab.py / main_window.py
│   └── history_window.py #   历史报告查看窗口（独立，可多开）
├── channels_config.json # 5 路通道参数（自动保存）
├── requirements.txt
├── TestReports/         # 报告输出（按日期分目录）
└── .venv/               # 虚拟环境（不随工程拷贝）
```

**分层约定**：`core/` 不得 `import PySide6`；`ui/` 可依赖 `core/`，反向禁止。

---

## USB 通信：为什么需要额外配置

### 为什么

USB 仪器的控制走 **USBTMC** 协议，Windows 不自带实现，必须由某个 VISA 后端来驱动。
`PyVISA` 只是**接口层**，真正干活的需要一个**后端**：

| 后端 | 是否需要额外安装 | 说明 |
|---|---|---|
| NI-VISA Runtime | 需要（~2 GB，官网下载） | NI 官方实现，最稳 |
| **pyvisa-py** | **不需要**（pip 装即可） | 纯 Python 实现，本工程默认用它 |

**程序会自动选择**：优先用已安装的 NI-VISA，没有则回退 pyvisa-py。**你不需要手动做任何配置。**

### 唯一的手动步骤：换 USB 驱动

Windows 自带的 `USB Test and Measurement Device (IVI)` 驱动 pyvisa-py 读不了，
需要用 [Zadig](https://zadig.akeo.ie/) 把仪器换成 **WinUSB** 驱动：

1. 插上仪器，打开 Zadig
2. Options → List All Devices，选中 `USB Test and Measurement Device (IVI)`
3. 选 WinUSB → Install

只做一次，之后 Windows 会记住。

> 不想折腾 Zadig？那就装 [NI-VISA Runtime](https://www.ni.com/downloads)（≈2 GB），
> 或直接用 **LAN 方式**——两台 Keithley 都带网口，LAN 完全不需要任何额外驱动。

---

## 部署

### 不要拷贝 `.venv`

`.venv\pyvenv.cfg` 存的是绝对路径：

```ini
home = C:\Python314
executable = C:\Python314\python.exe
```

指向**本机的 Python**，拷过去只会报 `No Python at ...`，而且它有 700 MB+。
（用 git 同步不受影响 —— `.venv/` 已在 `.gitignore` 中。）

### 拷贝什么

| ✅ 拷贝 | ❌ 不拷 |
|---|---|
| `main.py`、`core/`、`ui/` | `.venv/`（700 MB+） |
| `channels_config.json`、`requirements.txt` | `__pycache__/`、`TestReports/` |

### 目标电脑部署（3 步）

前置：Python ≥ 3.10（安装时勾选 Add to PATH）

```powershell
cd <新路径>\scpi-calibrator
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

验证：

```powershell
.\.venv\Scripts\python.exe -c "import core.report, ui.main_window; print('OK')"
```

### ⚠️ channels_config.json 会跟着走

它存的是 5 路通道参数（名称、量程、阈值、限流）。若目标机器上的电路板
通道定义与源机器不同，**务必先点 ⚙️ 5路 AI 参数配置 改掉再测**，否则阈值判定会错。

---

## 常见问题

**Q: 启动报 `No Python at '...'`**
`.venv` 失效，删除重建：

```powershell
Remove-Item -Recurse -Force .venv
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

**Q: USB 扫描不到设备**
① 用普通 USB 数据线（**不是充电线**）连仪器后面板 USB Type-B 口
② 设备管理器应显示「USB Test and Measurement Device (IVI)」，否则用 Zadig 换 WinUSB
③ 关闭占用该仪器的其他软件（Keithley KickStart、SecureCRT 等）

**Q: 单点全 FAIL，误差偏大**
检查电源限流保护（默认 0.05 A）。限流触发会让输出电压跌落，判稳引擎因偏差 > 80 mV 判为未到位。

**Q: 报告存哪**
`TestReports/<日期>/<SN>_<时间戳>_<判定>.xlsx`，同目录另有 `Daily_Summary_<日期>.csv`。

---

## 待办

电路板数据源目前是**仿真**，实现在 `core/worker.py`：

```python
def read_board_ai_voltage_sim(self, ch_id: int, true_v: float, sim_fault: bool) -> float:
```

拿到电路板纯文本协议后，把这里换成 Socket 读取并解析即可，其余流程无需改动。
