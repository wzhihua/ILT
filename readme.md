# ILT5000 Local Web Dashboard

基于 Python 标准库（`ThreadingHTTPServer`）与 `pyserial` 开发的 **International Light ILT5000** 本地网页监控仪表盘（零前端第三方依赖），支持 macOS 通过 USB 转 Type-C 串口直连设备、实时曲线显示、阈值告警、设备详情查询与 CSV 数据记录。

## 功能特性

- **自动识别串口**：启动时自动扫描 `/dev/cu.usb*`，跳过无响应端口，自动匹配并连接 `ILT5000`。
- **兼容 ILT 专用通信时序**：严格按照官方手册要求（`115200 8N1`，无流控；先发首字节、停顿 `50ms`，再发剩余字节与 `\r`）收发指令。
- **实时仪表盘与曲线**：
  - 实时显示光亮度（`getirradiance`）与探测器电流（`getcurrent`，单位 pA）。
  - 使用原生 HTML5 Canvas 绘制最近 120 个采样点的光亮度实时曲线及上下限参考线。
  - 状态指示灯：绿灯（正常）/ 黄灯（偏低）/ 红灯（偏高或异常）。
- **网页端控制按钮**：
  - **开始记录 / 停止记录**：随时启停 CSV 日志记录（自动生成带时间戳的文件，不覆盖历史数据）。
  - **清空曲线**：一键清空当前画布历史点。
  - **设备详情**：弹窗逐条读取并展示型号、序列号、硬件代数、固件版本、校准通道、暗值、温度、时钟等 17 项只读参数。
  - **重新连接**：手动释放并重新扫描连接串口。
  - **停止运行**：安全关闭 CSV 文件、释放串口并退出本地 HTTP 服务。
- **动态阈值调整**：可在网页直接修改上下限阈值并即时生效。

## 环境要求

- macOS（已在 MacBook Pro M1 上验证通过）
- Python 3.10+
- 依赖库：`pyserial`

## 快速开始

### 1. 安装依赖

建议使用项目虚拟环境 `.venv`：

```bash
cd /Users/zhihua/tmp/GitHub/ILT
python3 -m venv .venv
source .venv/bin/activate
pip install pyserial
```

### 2. 运行仪表盘

> **注意**：启动前请确保已**完全退出**官方 `DataLight III for Mac`（`Command + Q`），避免串口被占用。

```bash
python3 -u ILT5000Dashboard.py
```

启动后浏览器会自动打开：`http://127.0.0.1:8765`

### 3. 命令行简易版（可选）

如果只需要在终端打印实时数据与保存 CSV，也可以直接运行：

```bash
python3 -u ILT500Meter.py
```

## 常用配置说明

在 `ILT5000Dashboard.py` 顶部可根据需要调整以下参数：

```python
HOST = "127.0.0.1"
PORT_HTTP = 8765      # 本地网页端口（如冲突可改为 8766 等）
BAUDRATE = 115200     # 串口波特率
SCALE = 1.0           # 实测较新固件返回科学计数法真实值；如返回 x1000 整数可改为 0.001
POLL_INTERVAL = 0.5   # 采样间隔（秒）
MAX_POINTS = 120      # 曲线保留点数
DEFAULT_LOW = 1.0     # 默认下限阈值
DEFAULT_HIGH = 3000.0 # 默认上限阈值
```

## 常见问题排查

1. **枚举出多个 `/dev/cu.usbserial-*` 端口**：TI USB 转串口芯片通常会枚举出两个端口（例如 `...730` 与 `...731`），本脚本会自动逐个发送 `getmodelname` 识别正确端口。
2. **提示无法连接设备 / `Resource busy`**：检查是否仍有 `DataLight III` 或其他 Python 脚本占用串口。
3. **浏览器未自动打开或无显示**：手动访问 `http://127.0.0.1:8765`，或访问 `http://127.0.0.1:8765/api/data` 检查后端 JSON 状态。
4. **`getirradiance` 返回错误码**：
   - `-500`：未设置校准数据
   - `-501`：电流超出校准曲线范围
   - `-502`：信号饱和，读数无效

## 目录文件说明

- `ILT5000Dashboard.py`：本地网页仪表盘主程序
- `ILT500Meter.py`：终端版实时监控脚本（可选）
- `ilt5000_log_*.csv`：运行记录时自动生成的 CSV 数据文件（已加入 `.gitignore`）