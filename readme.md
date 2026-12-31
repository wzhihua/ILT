# ILT5000 实时监控与数据分析套件（零基础说明版）

这是一套面向 **ILT5000** 光度/辐射度计的本地监控、全量数据采集与日志统计分析工具集。代码与说明均采用**零基础友好**风格编写，方便没有编程经验的同事直接调整参数、启动监控、导出报表以及做后续扩展。

---

## 一、项目文件清单与职责分工

| 文件名 | 作用说明 | 典型使用场景 |
| :--- | :--- | :--- |
| **`ilt5000_config.json`** | **统一参数配置文件** | 调整波特率、采样间隔、曲线点数、校准倍率、换算系数或报警阈值，无需修改 Python 源码 |
| **`ILT5000Dashboard.py`** | **浏览器实时监控仪表盘** | 实时看光照度与电流、点击 `lux` / `fc` 切换单位、看自适应曲线、点按钮录制 CSV 或查看设备详情 |
| **`data_ILT5000.py`** | **命令行全量采集脚本** | 一次性读取设备全部只读通道（型号、序列号、固件、暗电流、温度、时钟、电压、电流、光强、透射率、光密度），输出到终端、全量 CSV 与最新快照 `ilt5000_latest.json` |
| **`analyze_ilt5000_log.py`** | **日志统计分析脚本** | 读取 `data_ILT5000.py` 生成的 CSV 日志，计算光强、电流、温度的**有效点数、均值、最小值、最大值**，导出 `*_summary.txt` 和方便 Excel 打开的 `*_stats_summary.csv` |
| **`.gitignore`** | **Git 忽略规则配置** | 过滤每次运行生成的采样日志（`ilt5000_*.csv`）、最新快照（`ilt5000_latest.json`）与统计汇总表（`*_stats_summary.csv`），保持仓库整洁 |

---

## 二、核心原理与“前后端 / 上下游”协作方式

### 1. 串口通信与单位换算约定
* **串口时序**：发送命令时严格按 ILT 手册时序先发首字符 → 停顿 `50ms` → 再发剩余字符与回车符 `\r`，避免丢字或粘连。
* **电流换算**：`getcurrent` 原始单位为 `pA`（皮安），按 `1 mA = 1,000,000,000 pA`（`1e-9`）换算为 `mA`。
* **光照度换算**：`getirradiance` 原始单位为 `lm/ft²`（即 `fc`，英尺烛光），按 `1 lm/ft² = 1 fc ≈ 10.764 lux` 换算为 `lux`（报警阈值基准单位为 `lux`）。
* **仪器错误码过滤**：如遇 `-500`（未设置校准数据/电压饱和）、`-501`（电流超出范围）、`-502`（信号饱和）或超时/非数字返回，脚本会标记为异常/状态码，不会误当成正常测量值参与统计。

### 2. `ILT5000Dashboard.py` 前后端分工
* **后端（Python 后台采数线程 + 本地 HTTP 服务 `127.0.0.1:8765`）**：
  * 后台线程周期性连接串口、读电流与光强、计算 `mA` 与 `lux` / `fc`、更新线程安全的共享状态字典（`shared_state`），并在开启录制时写入 CSV。
  * HTTP 服务负责把网页发给浏览器、通过 `/api/data` 提供最新状态 JSON，以及接收“开始/停止记录”“清空曲线”“设备详情”“重新连接”“修改阈值”“停止运行”等操作请求。
* **前端（网页内的 HTML + CSS + JavaScript）**：
  * 每隔 `0.5` 秒向 `/api/data` 拉取一次最新数据，更新状态灯、读数卡片、设备信息与弹窗。
  * 点击 `lux` / `fc` 按钮时，前端按换算系数即时切换数值与曲线单位；曲线采用**按当前有效数据上下限自适应缩放**（留出边距），便于观察波动。

### 3. `data_ILT5000.py` 上下游分工
* **底层采集与换算层**：`open_ilt_serial()` 自动扫描 `/dev/cu.usb*` 识别 ILT 设备，`send_ilt_cmd()` 发送指令，`collect_all_data()` 采集全部通道并换算单位、判断阈值。
* **展示、落盘与复用层**：`print_snapshot()` 在终端分块打印结果；每次采样写入 `ilt5000_full_log_时间戳.csv` 并更新 `ilt5000_latest.json`；其他脚本也可直接 `from data_ILT5000 import open_ilt_serial, collect_all_data` 调用。

---

## 三、配置文件说明（`ilt5000_config.json`）

将 `ilt5000_config.json` 放在脚本同级目录下，内容如下：

```json
{
  "serial": {
    "baudrate": 115200,
    "poll_interval": 1.0,
    "max_points": 120
  },
  "calibration": {
    "scale": 1.0,
    "lm_ft2_to_lux": 10.764,
    "pa_to_ma": 1e-9
  },
  "thresholds_lux": {
    "low": 1.0,
    "high": 3000.0
  }
}



可以！下面把整份 `README.md` 合并成**一个连续、完整的纯 Markdown 代码块**，包含项目文件说明、前后端与上下游协作方式、`ilt5000_config.json` 配置说明、三个脚本的使用步骤、常见问题排查和 Git 推送命令，你直接点代码块右上角复制、粘贴进 `README.md` 保存即可。

```markdown
# ILT5000 实时监控与数据分析套件（零基础说明版）

这是一套面向 **ILT5000** 光度/辐射度计的本地监控、全量数据采集与日志统计分析工具集。所有代码与说明均按**零基础也能看懂**的标准整理，方便直接调整参数、启动实时监控、导出统计报表以及开展后续扩展。

---

## 一、核心文件清单与职责分工

| 文件名 | 角色定位 | 什么时候使用 |
| :--- | :--- | :--- |
| **`ilt5000_config.json`** | **统一参数配置文件** | 调整波特率、采样间隔、曲线点数、校准倍率、换算系数或高低报警阈值时修改这里，无需改动 Python 代码 |
| **`ILT5000Dashboard.py`** | **浏览器实时监控仪表盘** | 实时观察光照度与探测器电流、点击 `lux` / `fc` 切换单位、看自适应曲线、点击按钮开始/停止录制 CSV 或查看设备详情 |
| **`data_ILT5000.py`** | **命令行全量采集脚本** | 一次性查询设备全部只读通道（型号、序列号、固件、暗电流、温度、时钟、电压、电流、光强、透射率、光密度），输出到终端、全量 CSV 与最新快照 `ilt5000_latest.json`，也支持被其他脚本调用 |
| **`analyze_ilt5000_log.py`** | **日志统计分析脚本** | 读取 `data_ILT5000.py` 生成的 CSV 日志，计算光照度、电流和温度的**有效点数、均值、最小值、最大值**，导出 `*_summary.txt` 和方便 Excel 打开的 `*_stats_summary.csv` |
| **`.gitignore`** | **Git 忽略规则配置** | 忽略运行生成的采样日志（`ilt5000_*.csv`）、最新快照（`ilt5000_latest.json`）与统计汇总表（`*_stats_summary.csv`），保持仓库干净 |

---

## 二、核心原理与“前后端 / 上下游”协作方式

### 1. 串口通信与单位换算约定
* **串口时序**：发送命令时严格按 ILT 手册时序先发首字符 → 停顿 `50ms` → 再发剩余字符与回车符 `\r`，避免丢字或粘连。
* **电流换算**：`getcurrent` 原始单位为 `pA`（皮安），按 `1 mA = 1,000,000,000 pA`（`1e-9`）换算为 `mA`。
* **光照度换算**：`getirradiance` 原始单位为 `lm/ft²`（即 `fc`，英尺烛光），按 `1 lm/ft² = 1 fc ≈ 10.764 lux` 换算为 `lux`（报警阈值基准单位为 `lux`）。
* **仪器错误码过滤**：如遇 `-500`（未设置校准数据/电压饱和）、`-501`（电流超出范围）、`-502`（信号饱和）或超时/非数字返回，脚本会标记为异常/状态码，不会误当成正常测量值参与统计。

### 2. `ILT5000Dashboard.py` 前后端分工
* **后端（Python 后台采数线程 + 本地 HTTP 服务 `127.0.0.1:8765`）**：
  * 后台线程周期性连接串口、读取电流与光强、计算 `mA` 与 `lux` / `fc`、更新线程安全的共享状态字典（`shared_state`），并在开启录制时写入 CSV。
  * HTTP 服务负责把网页发给浏览器、通过 `/api/data` 返回最新状态 JSON，以及接收“开始/停止记录”“清空曲线”“设备详情”“重新连接”“修改阈值”“停止运行”等请求。
* **前端（网页内的 HTML + CSS + JavaScript）**：
  * 每隔 `0.5` 秒向 `/api/data` 拉取最新数据，更新状态灯、读数卡片、设备信息与弹窗。
  * 点击 `lux` / `fc` 按钮时，前端按换算系数即时切换数值与曲线单位；曲线采用**按当前有效数据上下限自适应缩放**（留出边距），便于观察波动。

### 3. `data_ILT5000.py` 上下游分工
* **底层采集与换算层**：`open_ilt_serial()` 自动扫描 `/dev/cu.usb*` 识别 ILT 设备，`send_ilt_cmd()` 发送指令，`collect_all_data()` 采集全部通道并换算单位、判断阈值。
* **展示、落盘与复用层**：`print_snapshot()` 在终端分块打印结果；每次采样写入 `ilt5000_full_log_时间戳.csv` 并更新 `ilt5000_latest.json`；其他脚本也可直接 `from data_ILT5000 import open_ilt_serial, collect_all_data` 调用。

---

## 三、配置文件说明（`ilt5000_config.json`）

将 `ilt5000_config.json` 放在脚本同级目录下，内容如下：

```json
{
  "serial": {
    "baudrate": 115200,
    "poll_interval": 1.0,
    "max_points": 120
  },
  "calibration": {
    "scale": 1.0,
    "lm_ft2_to_lux": 10.764,
    "pa_to_ma": 1e-9
  },
  "thresholds_lux": {
    "low": 1.0,
    "high": 3000.0
  }
}

```

* **容错机制**：如果未找到 `ilt5000_config.json` 或某项数值填错，脚本会自动回退到内置默认配置，不会直接崩溃退出。
* **单位说明**：`thresholds_lux.low` 和 `thresholds_lux.high` 均以 **`lux`** 为基准单位。

---

## 四、标准使用流程

### 1. 启动前准备

1. **关闭占用串口的上位机软件**（例如 `DataLight III`），确保串口未被独占。
2. 将 ILT5000 通过 USB 连接到电脑，打开终端进入仓库目录并激活已安装 `pyserial` 的 Python 环境。

### 2. 启动网页实时仪表盘（`ILT5000Dashboard.py`）

```bash
python3 -u ILT5000Dashboard.py

```

* 启动后会打开（或访问）`http://127.0.0.1:8765`。
* 可在页面切换 `lux` / `fc` 单位、调整高低报警阈值、点击“开始记录 / 停止记录”保存 CSV、点击“设备详情”查看只读参数，或点击“停止运行”释放串口并退出。

### 3. 运行全量通道采集（`data_ILT5000.py`）

```bash
python3 -u data_ILT5000.py

```

* 终端实时打印全量通道读数，同时生成 `ilt5000_full_log_YYYYMMDD_HHMMSS.csv` 与 `ilt5000_latest.json`。
* 按 `Ctrl + C` 停止采集并安全关闭串口。

### 4. 统计分析 CSV 日志（`analyze_ilt5000_log.py`）

```bash
# 自动分析当前目录最新生成的 ilt5000_full_log_*.csv
python3 analyze_ilt5000_log.py

# 或手动指定某一份 CSV 日志
python3 analyze_ilt5000_log.py ilt5000_full_log_20261230_220000.csv

```

* 会在终端打印统计结果，并在日志同目录下生成：
* `*_summary.txt`：纯文本统计报告；
* `*_stats_summary.csv`（`utf-8-sig` 编码）：包含光照度（`lux`、`fc`）、电流（`mA`、`pA`）和温度（MCU `°F`、环境温度 `°C` / `°F`）的**有效点数、均值、最小值、最大值**，可直接用 Excel 打开查看。



---

## 五、常见问题排查

1. **提示“未发现任何 `/dev/cu.usb*` 串口设备”**：
* 检查 USB 线缆与 ILT5000 供电状态；重新插拔 USB 线后点击仪表盘“重新连接”或重启脚本。


2. **提示“均未收到 ILT5000 响应”**：
* 确认已完全退出 `DataLight III` 等占用串口的程序；核对 `ilt5000_config.json` 中的 `baudrate`（通常为 `115200`）。


3. **运行 `analyze_ilt5000_log.py` 提示找不到日志文件**：
* 确认是否已通过 `data_ILT5000.py` 生成过 `ilt5000_full_log_*.csv`，或在命令行显式传入日志文件名。



---

## 六、更新到 GitHub 的常用命令

在项目根目录执行以下命令，将代码、配置与说明同步到 GitHub：

```bash
git status
git add .
git commit -m "Update ILT5000 scripts, config support, log analysis, and README"
git push

```

```

<ElicitationsGroup message="复制完 README 后如果还需要继续，可以选择：">
  <Elicitation label="查看推送到 GitHub 的完整命令" query="请给出把更新后的 README.md 和所有脚本推送到 GitHub 的完整命令与核对步骤。"/>
  <Elicitation label="清理旧的小写 readme.md" query="仓库里如果同时有旧的 readme.md 和新的 README.md，在 Git 里该怎么安全统一成 README.md？"/>
</ElicitationsGroup>

<FollowUp label="想看看如果仓库里原来有小写 readme.md，怎么安全统一成 README.md 吗？" query="仓库里如果同时有旧的 readme.md 和新的 README.md，在 Git 里该怎么安全统一成 README.md？"/>

```