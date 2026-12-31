# 模拟量采集精度测试系统

> 真实仪器 SCPI 通信 + 延时判稳 + 整机 5 路 AI + 3 路 AO 精度评定 + Excel 报告

## 通道分组

系统支持两组通道，**上位机测试流程完全相同**（电源输出 → 延时判稳 → 读网口 →
万用表采集 → 网口值与万用表值对比），差异只在**电路接线方式**与**报告分组**：

| 分组 | 通道数 | 通道 | 接线方式 |
|---|---|---|---|
| **模拟量输入 (AI)** | 5 | P1传感器、P2传感器、压力设定、速率设定、阀门开度 | 电源 → 被测件「模拟量输入端」，万用表与网口探针打在输入端 |
| **模拟量输出 (AO)** | 3 | P1传感器输出、P2传感输出、阀门位置输出 | 电源 → 被测件「AO 设定/反馈输入端」，万用表与网口探针打在「模拟量输出端子」 |

- AO 三路复用采集卡报文中已有的 `P1` / `P2` / `deg` 三个槽位，**采集层无需改动**。
- 两组配置独立存放：`channels_config.json`（AI）/ `ao_channels_config.json`（AO）。
- 界面为两套独立页签（`模拟量输入 (AI)` / `模拟量输出 (AO)`），报告分 AI / AO 两个章节。

## 快速开始

```powershell
cd C:\Users\HUANG\Desktop\scpi-calibrator
.\.venv\Scripts\python.exe main.py
```

首次使用 / 换电脑部署见 [部署](#部署)。

**通信方式**（默认使用 🔌 USB，电源与万用表可在顶部各自切换）：

| 方式 | 地址格式 | 说明 |
|---|---|---|
| 🔌 USB（默认） | `USB0::0x05E6::0x2280::4344351::INSTR` | 后面板 USB Type-B，USBTMC |
| 🌐 LAN | `192.168.1.102:5025` | Raw SCPI over TCP，默认端口 5025 |
| 🔗 串口 | `COM5` | RS-232，默认 9600 8N1 |

> ⚠️ **安全保护**：无论正常结束、手动停止还是通信异常，程序都会强制把电源电压归零并关闭输出。

### USB 有两种接法（可在界面切换）

仪器的 USB 口有两种完全不同的工作模式，Windows 的识别方式也不同：

| 接口类型 | 设备管理器显示 | 所需依赖 | 地址示例 |
|---|---|---|---|
| **USBTMC (VISA)** | USB 测试与测量设备 (IVI) | VISA 后端（NI-VISA 或 pyvisa-py） | `USB0::0x05E6::0x2280::4344351::INSTR` |
| **虚拟串口 (COM)** | USB 串口设备 (COMx) | 用 pyserial（**无需 VISA**） | `COM7` |

在顶部连接栏的「USB」模式下，接口类型下拉框可自由切换。**若仪器在设备管理器里
显示为串口，就选「虚拟串口 (COM)」** —— 这条路完全不需要装 NI-VISA，也不用折腾 Zadig。

### 🔍 深度诊断按钮

点顶部「🔍 深度诊断」会逐环节探测两台仪器：

```
后端 → 资源可见性 → 打开会话 → *IDN? → 真实读数耗时
```

每步单独显示耗时与成败，能精确定位 `VI_ERROR_TMO` 发生在哪一步，
而不是只给一个笼统的错误码。

> 📌 **联机按钮即开关**：显示「🟢 已连接」时再次点击即断开，状态回到「⚪ 未连接」。

**查看历史数据**：点「📊 历史报告查看」打开独立窗口，可加载多份 `.xlsx` 报告叠加对比曲线。
该窗口与主窗口状态完全隔离，不会影响当前测试数据。

---

## 项目结构

```
scpi-calibrator/
├── main.py              # 入口（仅启 QApplication + 主窗口）
├── core/                # 核心层，不依赖 PySide6，可独立测试
│   ├── constants.py     #   常量、路径、通信方式、AI/AO 分组
│   ├── config.py        #   通道配置读写（按组：channels_config.json / ao_channels_config.json）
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
├── channels_config.json # 5 路 AI 通道参数（自动保存）
├── ao_channels_config.json # 3 路 AO 通道参数（自动保存）
├── requirements.txt
├── TestReports/         # 报告输出（按日期分目录）
└── .venv/               # 虚拟环境（不随工程拷贝）
```

**分层约定**：`core/` 不得 `import PySide6`；`ui/` 仅依赖 `core/`，反向禁止。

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

## 采集卡通信

采集卡走 **TCP 主动推送**，连上后主机无需发任何查询命令：

| 项 | 值 |
|---|---|
| 默认地址 | `192.168.1.165:6200`（界面顶部「采集卡」输入框可改） |
| 启动命令 | 连上后必须先发 `run`（采集卡收到才开始推数据，**无应答**） |
| 停止命令 | `stop`（可选，无应答） |
| 报文格式 | `data: %8.5f,%8.5f,%8.5f,%8.5f,%8.5f\r\n` |
| 推流速率 | 实测约 50~56 帧/秒 |
| 字段顺序 | `P1, P2, press_set, rate_set, deg`（单位 V） |

> 📌 **术语**：报文字段里的值是**被测件输出的模拟量电压**（经采集卡 ADC 采上来）。
> 界面上显示为「被测件读数」；「采集卡」指的是那台提供 TCP 报文的设备本身。

字段 → 通道对应（`channels_config.json` / `ao_channels_config.json` 的 `parse_key`）：

| AI 通道 | parse_key | 采集卡字段 | 量程 | 起始 |
|---|---|---|---|---|
| 通道1 | `P1` | P1（传感器） | 0~10 V | 0.01 V |
| 通道2 | `P2` | P2（传感器） | 0~10 V | 0.01 V |
| 通道3 | `press_set` | 压力设定 | 0~5 V | 0.01 V |
| 通道4 | `rate_set` | 速率设定 | 0~5 V | 0.01 V |
| 通道5 | `deg` | 阀门开度 | 0~5 V | 0.01 V |

| AO 通道 | parse_key | 采集卡字段 | 量程 | 起始 |
|---|---|---|---|---|
| AO1 | `P1` | P1传感器输出 | 0~10 V | 0.01 V |
| AO2 | `P2` | P2传感输出 | 0~10 V | 0.01 V |
| AO3 | `deg` | 阀门位置输出 | 0~5 V | 0.01 V |

> 📌 **起始电压默认 0.01V 而不是 0V**：0V 点上被测件读数恒为 0，
> 无法区分「真值就是 0」与「通道没接线/断线」，且对线性度/增益拟合无贡献。
> 可在「⚙️ 通道参数配置」里改。

> 📌 **扫描序列**：从 `start_v` 起按 `step_v` 递增，且**保证终点精确落在 `stop_v`**
> （否则会丢掉满量程点，满量程误差无从计算）。
> 例如通道1 = `0.01, 1.01, ..., 9.01, 10.0`，共 11 点。

> 📌 **连接生命周期**：整个测试期间保持**一条长连接**（采集卡只允许单客户端），
> 切换到下一台设备时才断开重连。切换设备的按钮会先断开再清数据。

代码位置：`core/board.py`（`BoardClient` 底层 + `BoardSession` 会话管理），
单测点取值在 `core/worker.py` 的 `read_board_ai_voltage()`。

---

## 判定规则

**只判 PASS / FAIL，不设精度等级**：

- 全部测试点的 |被测件读数 − 万用表真值| ≤ 该通道的误差阈值 → **PASS**
- 存在任一点超出阈值 → **FAIL**

阈值在「⚙️ 通道参数配置」里按通道单独设置（如 ±10 mV、±5 mV）。

---

## 部署

### 不要拷贝 `.venv`

`.venv\pyvenv.cfg` 存的是绝对路径：

```ini
home = C:\Users\Huang\AppData\Local\Programs\Python\Python312
executable = C:\Users\Huang\AppData\Local\Programs\Python\Python312\python.exe
```

指向**本机的 Python**，拷过去就会报 `No Python at ...`，而且它有 700 MB+。
（用 git 同步不受影响 —— `.venv/` 已在 `.gitignore` 里。）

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

### ⚠️ 通道配置文件会跟着走

`channels_config.json`（5 路 AI）与 `ao_channels_config.json`（3 路 AO）存的是
通道参数（名称、量程、阈值、限流）。若目标机器上的电路板通道定义与源机器不同，
**务必先点 ⚙️ 通道参数配置 改掉再测**（切到对应分组页签后再打开对话框），
否则阈值判定会错。

---

## 常见问题

**Q: 启动报 `No Python at '...'` 或 `did not find executable at '...'`**
`.venv` 失效（多半是它指向的 Python 被卸载/移动了），删除重建：

```powershell
Remove-Item -Recurse -Force .venv
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

**Q: USB 扫描不到设备**
• 用普通 USB 数据线（**不是充电线**）连仪器后面板 USB Type-B 口
• 设备管理器应显示「USB Test and Measurement Device (IVI)」，否则用 Zadig 换 WinUSB
• 关闭占用该仪器的其他软件（Keithley KickStart、SecureCRT 等）

**Q: 报 `VI_ERROR_TMO (-1073807339): Timeout expired`**
这是 **VISA 读超时**：命令发出去了，仪器没在超时时间内回完整应答。
程序已做的处理：
- 万用表从**自动量程改为固定 60V 量程**（自动量程每次读数前都要重新判量程，
  在 USBTMC 上会大幅拉长响应时间）
- 万用表读超时从 5s **放宽到 20s**，电源放宽到 10s

仍超时时按顺序排查：
1. 点「🔍 深度诊断」看卡在哪一步
2. 关闭占用仪器的其他软件（KickStart、SecureCRT、NI MAX）
3. 仪器前面板按一次 Reset（可能还卡在上一条命令）
4. 把 USB 接口类型改成「虚拟串口 (COM)」试试（若仪器被枚举成串口）
5. 改用 **LAN** 方式 —— 两台 Keithley 都带网口，LAN 完全不需要任何额外驱动

**Q: PyVISA 装了却报 `cannot import name 'Self' from 'typing_extensions'`**
`typing_extensions` 版本太老（< 4.0），而 PyVISA 1.14 需要它：

```powershell
python -m pip install -U "typing_extensions>=4.5"
```

**Q: 报 `module 'numpy' has no attribute 'float'`**
`openpyxl` 版本太老，与 NumPy ≥ 1.24 不兼容（会影响报告导出）：

```powershell
python -m pip install -U "openpyxl>=3.1"
```

**Q: 单点判 FAIL，误差偏大**
检查电源限流保护（默认 0.05 A）。限流触发会让输出电压跌落，判稳引擎因偏差 > 80 mV 判为未到位。

**Q: 报告存哪**
`TestReports/<日期>/<SN>_<时间戳>_<判定>.xlsx`，同目录另有 `Daily_Summary_<日期>.csv`。

---

## 待办

- 采集卡已接入真实硬件（`core/board.py`），`read_board_ai_voltage()` 直接取最新帧。
  当前按「取最新一帧」取值，单帧有 ±0.0001 V 抖动；若后续需要更稳的读数，
  可在该函数内改为「最近 N 帧平均」。
- 采集卡目前只做被动读取，是否需要下发配置命令（量程/采样率/滤波）待与固件确认。
