"""
Copyright (c) 2026 Zhihua Wang. All rights reserved.

项目名称：ILT5000 实时监控与数据分析套件
说明：本脚本仅供授权内部使用，未经许可请勿用于商业分发或公开转载。
"""

import copy
import csv
import glob
import json
import os
import threading
import time
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

import serial

# ==================== 1. 默认配置与配置文件加载 ====================
# 零基础提示：
# 1) DEFAULT_CONFIG 是“保底默认值”。即使没放 ilt5000_config.json，或里面某项写错，
#    仪表盘也会先用这里的默认值启动，保证不闪退。
# 2) 建议把波特率、采样间隔、曲线点数、校准倍率、阈值等写进同级目录的 ilt5000_config.json，
#    方便你和同事统一调整，不用翻 Python 源码。

APP_VERSION = "v0.1.0"      # 软件版本号：显示在终端启动日志与网页标题旁
HOST = "127.0.0.1"          # 仅在本机访问（127.0.0.1），无需联网
PORT_HTTP = 8765            # 本地网页端口，浏览器打开 http://127.0.0.1:8765

CONFIG_FILENAME = "ilt5000_config.json"

DEFAULT_CONFIG: dict[str, dict[str, Any]] = {
    "serial": {
        "baudrate": 115200,         # 串口波特率（每秒传输位数）
        "poll_interval": 0.5,     # 后台采样间隔（秒）
        "max_points": 120,        # 实时曲线最多保留的采样点数
    },
    "calibration": {
        "scale": 1.0,             # 额外校准倍率（默认 1.0 表示不额外乘除）
        "lm_ft2_to_lux": 10.764,  # 照度换算系数：1 lm/ft^2 = 1 fc ≈ 10.764 lux
        "pa_to_ma": 1e-9,         # 电流换算系数：1 mA = 1e9 pA
    },
    "thresholds_lux": {
        "low": 1.0,               # 默认照度报警下限（基准单位：lux）
        "high": 3000.0,           # 默认照度报警上限（基准单位：lux）
    },
}


def load_config(filename: str = CONFIG_FILENAME) -> tuple[dict[str, dict[str, Any]], str]:
    """
    读取脚本同级目录下的 ilt5000_config.json，并与 DEFAULT_CONFIG 合并。
    返回：(最终生效的配置字典, 配置文件完整路径)
    """
    # deepcopy 会完整复制一份字典，避免合并时修改到 DEFAULT_CONFIG 原型
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    base_dir = os.path.dirname(os.path.abspath(__file__))
    cfg_path = os.path.join(base_dir, filename)

    if not os.path.exists(cfg_path):
        print(f"[配置] 未找到 {cfg_path}，将使用内置默认配置。", flush=True)
        return cfg, cfg_path

    try:
        with open(cfg_path, mode="r", encoding="utf-8") as f:
            user_cfg = json.load(f)

        if isinstance(user_cfg, dict):
            for section, section_vals in user_cfg.items():
                if section in cfg and isinstance(section_vals, dict):
                    for key, val in section_vals.items():
                        if key in cfg[section] and val is not None:
                            default_val = cfg[section][key]
                            try:
                                # 注意：Python 中 bool 是 int 的子类，先排除 bool 再转 int
                                if isinstance(default_val, float):
                                    cfg[section][key] = float(val)
                                elif isinstance(default_val, int) and not isinstance(default_val, bool):
                                    parsed_int = int(val)
                                    # 曲线点数 max_points 至少要有 1 个点
                                    if key == "max_points" and parsed_int < 1:
                                        raise ValueError("max_points 必须大于等于 1")
                                    cfg[section][key] = parsed_int
                                else:
                                    cfg[section][key] = val
                            except (ValueError, TypeError):
                                print(
                                    f"[配置警告] {section}.{key} 的值 ({val!r}) 无效，保留默认值 {default_val!r}。",
                                    flush=True,
                                )
        print(f"[配置] 已加载配置文件: {cfg_path}", flush=True)
    except Exception as e:
        print(f"[配置警告] 读取 {cfg_path} 失败（{e}），将使用内置默认配置。", flush=True)

    return cfg, cfg_path


# 启动时读取配置，提取各模块需要的参数
APP_CONFIG, CONFIG_FILE_PATH = load_config()

BAUDRATE: int = APP_CONFIG["serial"]["baudrate"]
POLL_INTERVAL: float = APP_CONFIG["serial"]["poll_interval"]
MAX_POINTS: int = APP_CONFIG["serial"]["max_points"]
SCALE: float = APP_CONFIG["calibration"]["scale"]
LM_FT2_TO_LUX: float = APP_CONFIG["calibration"]["lm_ft2_to_lux"]
PA_TO_MA: float = APP_CONFIG["calibration"]["pa_to_ma"]
DEFAULT_LOW: float = APP_CONFIG["thresholds_lux"]["low"]
DEFAULT_HIGH: float = APP_CONFIG["thresholds_lux"]["high"]
# ========================================================


# ==================== 2. 线程通信与共享状态 ====================
# 零基础提示：
# 后台采数线程（sensor_worker）和网页服务线程（ThreadingHTTPServer）同时运行。
# 用 Lock 保护共享字典 shared_state，用 Event 传递按钮点击信号（重连、清曲线、查详情、停止）。

state_lock = threading.Lock()
stop_event = threading.Event()
reconnect_event = threading.Event()
clear_event = threading.Event()
info_event = threading.Event()

shared_state = {
    "version": APP_VERSION,
    "config_file": CONFIG_FILE_PATH,
    "lm_ft2_to_lux": LM_FT2_TO_LUX,  # 把换算系数也传给前端，保证前后端换算一致
    "pa_to_ma": PA_TO_MA,
    "connected": False,
    "port": "",
    "model": "搜索中...",
    "fw": "-",
    "cal": "-",
    "current_pA": None,
    "current_mA": None,
    "irradiance": None,        # 统一按 lux 存储，方便前端实时在 lux 与 fc 之间切换
    "irradiance_fc": None,     # 对应的 fc (lm/ft^2) 数值
    "irr_raw": "",
    "status": "init",          # init | ok | low | high | error | stopped
    "status_text": "正在连接设备...",
    "low_threshold": DEFAULT_LOW,
    "high_threshold": DEFAULT_HIGH,
    "timestamp": "",
    "recording": False,
    "record_count": 0,
    "log_path": "",
    "history": deque(maxlen=MAX_POINTS),
    "device_details": {},
    "device_details_time": "",
    "details_loading": False,
}

record_cmd_lock = threading.Lock()
record_desired = False
server_ref = None

# 点击“设备详情”时逐条查询的只读命令列表
DETAIL_COMMANDS = [
    ("型号 (getmodelname)", "getmodelname"),
    ("序列号 (getserialnumber)", "getserialnumber"),
    ("硬件代数 (getgeneration)", "getgeneration"),
    ("固件版本 (getfwversion)", "getfwversion"),
    ("校准通道 (getcalfactor)", "getcalfactor"),
    ("暗电流模式 (getdarkmode)", "getdarkmode"),
    ("出厂暗值 uV (getfactorydark)", "getfactorydark"),
    ("用户暗值 uV (getuserdark)", "getuserdark"),
    ("微控制器温度 °F (gettemp)", "gettemp"),
    ("环境温度 °F×100 (getambienttemp)", "getambienttemp"),
    ("设备时钟 (getdatetime)", "getdatetime"),
    ("当前电压 uV (getvoltage)", "getvoltage"),
    ("当前电流 pA (getcurrent)", "getcurrent"),
    ("当前光强 lm/ft² (getirradiance)", "getirradiance"),
    ("100% 参考电压 uV (get100perc)", "get100perc"),
    ("透射率 %×10 (gettrans)", "gettrans"),
    ("光密度 ×100 (getod)", "getod"),
]


# ==================== 3. 串口通信与数据解析 ====================

def send_ilt_cmd(ser: serial.Serial, cmd: str) -> str:
    """
    按 ILT 手册时序发送命令：先发首字符 -> 停顿 50ms -> 发剩余字符与回车符 \\r。
    """
    raw = (cmd.strip() + "\r").encode("ascii")
    ser.reset_input_buffer()

    ser.write(raw[:1])
    ser.flush()
    time.sleep(0.05)

    if len(raw) > 1:
        ser.write(raw[1:])
        ser.flush()

    return ser.readline().decode("ascii", errors="ignore").strip()


def open_ilt_serial(baudrate: int = BAUDRATE):
    """
    自动扫描 /dev/cu.usb* 并找到能正确响应 getmodelname 的 ILT5000 端口。
    """
    candidates = sorted(glob.glob("/dev/cu.usb*"))
    if not candidates:
        raise RuntimeError("未发现任何 /dev/cu.usb* 串口设备，请检查 USB 连接。")

    for port in candidates:
        try:
            ser = serial.Serial(
                port=port,
                baudrate=baudrate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=0.8,
                xonxoff=False,
                rtscts=False,
                dsrdtr=False,
            )
            time.sleep(0.2)
            model = send_ilt_cmd(ser, "getmodelname")
            if "ILT" in model.upper():
                return ser, port, model
            ser.close()
        except Exception:
            continue

    raise RuntimeError(
        f"已扫描端口 {candidates}，但均未收到 ILT5000 响应。请确认已退出 DataLight III。"
    )


def parse_number(resp: str, err_map: dict[float, str]):
    """
    将串口字符串解析为浮点数；若超时、非数值或命中仪器错误码，返回 (None, 错误说明)。
    """
    if not resp:
        return None, "超时无返回"
    try:
        val = float(resp)
    except ValueError:
        return None, f"非数值({resp})"
    if val in err_map:
        return None, err_map[val]
    return val, None


def query_all_device_details(ser: serial.Serial) -> dict:
    """逐条查询 DETAIL_COMMANDS 中的只读参数，组装成字典供弹窗展示。"""
    details = {}
    for label, cmd in DETAIL_COMMANDS:
        try:
            resp = send_ilt_cmd(ser, cmd)
            details[label] = resp if resp != "" else "(无返回)"
        except Exception as e:
            details[label] = f"错误: {e}"
    return details


# ==================== 4. 后台采数线程 ====================

def sensor_worker():
    """
    后台采数线程：负责连接串口、响应控制信号、按 POLL_INTERVAL 周期采样、
    计算换算值、更新 shared_state，并在开启记录时写入 CSV。
    """
    base_dir = os.path.dirname(os.path.abspath(__file__))
    ser = None
    csv_file = None
    csv_writer = None

    def close_csv():
        nonlocal csv_file, csv_writer
        if csv_file is not None:
            try:
                csv_file.flush()
                csv_file.close()
            except Exception:
                pass
            csv_file = None
            csv_writer = None
        with state_lock:
            shared_state["recording"] = False

    def close_serial():
        nonlocal ser
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass
            ser = None

    try:
        while not stop_event.is_set():
            # 1) 清空曲线历史点
            if clear_event.is_set():
                clear_event.clear()
                with state_lock:
                    shared_state["history"].clear()

            # 2) 重新连接串口
            if reconnect_event.is_set():
                reconnect_event.clear()
                close_serial()
                with state_lock:
                    shared_state.update({
                        "connected": False,
                        "status": "init",
                        "status_text": "正在重新连接...",
                    })
                print("[控制] 正在重新扫描并连接串口...", flush=True)

            # 3) 处理 CSV 录制开关
            with record_cmd_lock:
                want_rec = record_desired

            if want_rec and csv_file is None:
                log_filename = f"ilt5000_log_{time.strftime('%Y%m%d_%H%M%S')}.csv"
                log_path = os.path.join(base_dir, log_filename)
                csv_file = open(log_path, mode="w", newline="", encoding="utf-8")
                csv_writer = csv.writer(csv_file)
                csv_writer.writerow([
                    "时间戳",
                    "电流原始值(pA)",
                    "电流换算值(mA)",
                    "光亮度原始值(lm/ft²)",
                    "光亮度(lux)",
                    "光亮度(fc)",
                    "状态",
                ])
                csv_file.flush()
                with state_lock:
                    shared_state["recording"] = True
                    shared_state["record_count"] = 0
                    shared_state["log_path"] = log_path
                print(f"[记录] 开始记录 CSV: {log_path}", flush=True)
            elif not want_rec and csv_file is not None:
                with state_lock:
                    saved_path = shared_state["log_path"]
                    cnt = shared_state["record_count"]
                close_csv()
                print(f"[记录] 已停止记录，共保存 {cnt} 条 -> {saved_path}", flush=True)

            # 4) 建立串口连接并读取型号、固件、校准通道
            if ser is None:
                try:
                    ser, port, model = open_ilt_serial(baudrate=BAUDRATE)
                    fw = send_ilt_cmd(ser, "getfwversion")
                    cal = send_ilt_cmd(ser, "getcalfactor")
                    with state_lock:
                        shared_state.update({
                            "connected": True,
                            "port": port,
                            "model": model,
                            "fw": fw,
                            "cal": cal,
                            "status": "ok",
                            "status_text": "已连接，等待读数...",
                        })
                    print(f"[已连接] {port} | {model} | FW: {fw} | CAL: {cal}", flush=True)
                except Exception as e:
                    with state_lock:
                        shared_state.update({
                            "connected": False,
                            "status": "error",
                            "status_text": str(e),
                        })
                    time.sleep(1.5)
                    continue

            # 5) 响应“设备详情”弹窗查询请求
            if info_event.is_set():
                info_event.clear()
                with state_lock:
                    shared_state["details_loading"] = True
                print("[控制] 正在读取设备全部信息...", flush=True)
                try:
                    details = query_all_device_details(ser)
                    details["串口端口 (Port)"] = shared_state["port"]
                    with state_lock:
                        shared_state["device_details"] = details
                        shared_state["device_details_time"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        shared_state["details_loading"] = False
                    print("[控制] 设备全部信息读取完成。", flush=True)
                except Exception as e:
                    with state_lock:
                        shared_state["device_details"] = {"错误": str(e)}
                        shared_state["details_loading"] = False

            # 6) 常规周期采样：读取电流 (pA -> mA) 与光照度 (lm/ft^2 -> lux / fc)
            try:
                now_full = time.strftime("%Y-%m-%d %H:%M:%S")
                now_short = time.strftime("%H:%M:%S")

                curr_resp = send_ilt_cmd(ser, "getcurrent")
                curr_val, _ = parse_number(curr_resp, {-500.0: "电压饱和(-500)"})
                curr_ma = (curr_val * SCALE * PA_TO_MA) if curr_val is not None else None

                irr_resp = send_ilt_cmd(ser, "getirradiance")
                irr_raw, irr_err = parse_number(
                    irr_resp,
                    {
                        -500.0: "未设置校准数据(-500)",
                        -501.0: "电流超出范围(-501)",
                        -502.0: "信号饱和(-502)",
                    },
                )

                with state_lock:
                    low_th = shared_state["low_threshold"]
                    high_th = shared_state["high_threshold"]
                    shared_state["timestamp"] = now_full
                    shared_state["current_pA"] = curr_val
                    shared_state["current_mA"] = curr_ma
                    shared_state["irr_raw"] = irr_resp

                    if irr_raw is not None:
                        irr_fc = irr_raw * SCALE
                        irr_lux = irr_fc * LM_FT2_TO_LUX
                        shared_state["irradiance"] = irr_lux
                        shared_state["irradiance_fc"] = irr_fc
                        shared_state["history"].append({
                            "t": now_short,
                            "v": irr_lux,
                            "fc": irr_fc,
                            "c_pA": curr_val,
                            "c_mA": curr_ma,
                        })
                        if irr_lux < low_th:
                            status, status_text = "low", f"偏低 (< {low_th:.2f} lux)"
                        elif irr_lux > high_th:
                            status, status_text = "high", f"偏高 (> {high_th:.2f} lux)"
                        else:
                            status, status_text = "ok", "正常"
                    else:
                        shared_state["irradiance"] = None
                        shared_state["irradiance_fc"] = None
                        status, status_text = "error", f"异常: {irr_err}"

                    shared_state["status"] = status
                    shared_state["status_text"] = status_text

                if csv_writer is not None:
                    curr_ma_log = f"{curr_ma:.6e}" if curr_ma is not None else "N/A"
                    irr_lux_log = f"{irr_raw * SCALE * LM_FT2_TO_LUX:.6g}" if irr_raw is not None else "N/A"
                    irr_fc_log = f"{irr_raw * SCALE:.6g}" if irr_raw is not None else "N/A"
                    csv_writer.writerow([
                        now_full,
                        curr_resp,
                        curr_ma_log,
                        irr_resp,
                        irr_lux_log,
                        irr_fc_log,
                        status_text,
                    ])
                    csv_file.flush()
                    with state_lock:
                        shared_state["record_count"] += 1

            except Exception as e:
                print(f"[串口断开/错误] {e}，将尝试重连...", flush=True)
                with state_lock:
                    shared_state.update({
                        "connected": False,
                        "status": "error",
                        "status_text": f"串口断开: {e}",
                    })
                close_serial()
                time.sleep(1.0)
                continue

            time.sleep(POLL_INTERVAL)
    finally:
        close_csv()
        close_serial()
        with state_lock:
            shared_state["status"] = "stopped"
            shared_state["status_text"] = "服务已停止"


# ==================== 5. 前端网页模板（HTML + CSS + JS） ====================

HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>ILT5000 实时光强仪表盘</title>
<style>
  :root {
    --bg: #0f172a;
    --card: #1e293b;
    --border: #334155;
    --text: #f8fafc;
    --muted: #94a3b8;
    --ok: #22c55e;
    --low: #f59e0b;
    --high: #ef4444;
    --accent: #38bdf8;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; padding: 24px;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg); color: var(--text);
  }
  .container { max-width: 980px; margin: 0 auto; }
  header {
    display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
    gap: 12px; margin-bottom: 18px;
  }
  h1 { margin: 0; font-size: 22px; font-weight: 600; }
  .meta { color: var(--muted); font-size: 13px; margin-top: 4px; }
  .status-pill {
    display: inline-flex; align-items: center; gap: 10px;
    padding: 8px 16px; border-radius: 999px;
    background: var(--card); border: 1px solid var(--border);
    font-size: 14px; font-weight: 500;
  }
  .lamp {
    width: 14px; height: 14px; border-radius: 50%;
    background: #64748b; box-shadow: 0 0 8px rgba(100,116,139,0.6);
  }
  .lamp.ok { background: var(--ok); box-shadow: 0 0 12px var(--ok); }
  .lamp.low { background: var(--low); box-shadow: 0 0 12px var(--low); }
  .lamp.high, .lamp.error, .lamp.stopped { background: var(--high); box-shadow: 0 0 12px var(--high); }
  .grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
    gap: 14px; margin-bottom: 16px;
  }
  .card {
    background: var(--card); border: 1px solid var(--border);
    border-radius: 12px; padding: 16px 18px;
  }
  .label { font-size: 12px; color: var(--muted); margin-bottom: 8px; }
  .value-row {
    display: flex; align-items: baseline; justify-content: space-between; gap: 10px;
  }
  .value { font-size: 30px; font-weight: 700; font-variant-numeric: tabular-nums; }
  .unit-toggle {
    padding: 4px 10px; border-radius: 999px;
    border: 1px solid var(--accent); background: rgba(56, 189, 248, 0.14);
    color: var(--accent); font-size: 13px; font-weight: 600;
    cursor: pointer; transition: background 0.15s, color 0.15s;
  }
  .unit-toggle:hover {
    background: var(--accent); color: #082f49;
  }
  .unit-static {
    font-size: 14px; font-weight: 600; color: var(--muted);
  }
  .sub { font-size: 12px; color: var(--muted); margin-top: 6px; }
  .toolbar {
    display: flex; flex-wrap: wrap; align-items: center; gap: 10px;
  }
  .btn {
    padding: 8px 14px; border-radius: 8px; border: 1px solid var(--border);
    background: #0f172a; color: var(--text); font-size: 13px; font-weight: 600;
    cursor: pointer; transition: opacity 0.15s;
  }
  .btn:hover:not(:disabled) { opacity: 0.88; }
  .btn:disabled { opacity: 0.4; cursor: not-allowed; }
  .btn-rec-start { background: var(--ok); color: #052e16; border-color: var(--ok); }
  .btn-rec-stop { background: var(--low); color: #451a03; border-color: var(--low); }
  .btn-accent { background: var(--accent); color: #082f49; border-color: var(--accent); }
  .btn-danger { background: var(--high); color: #fef2f2; border-color: var(--high); }
  .rec-badge {
    margin-left: auto; font-size: 13px; color: var(--muted);
    display: inline-flex; align-items: center; gap: 6px;
  }
  .rec-dot {
    width: 10px; height: 10px; border-radius: 50%; background: #475569;
  }
  .rec-dot.active {
    background: var(--high); box-shadow: 0 0 8px var(--high);
    animation: blink 1s infinite;
  }
  @keyframes blink { 0%, 100% { opacity: 1; } 50% { opacity: 0.35; } }
  .controls {
    display: flex; flex-wrap: wrap; align-items: center; gap: 12px;
    margin-top: 4px;
  }
  .controls label { font-size: 13px; color: var(--muted); }
  .controls input {
    width: 100px; padding: 6px 8px; border-radius: 6px;
    border: 1px solid var(--border); background: #0f172a; color: var(--text);
    font-size: 13px;
  }
  canvas { width: 100%; height: 280px; display: block; margin-top: 10px; }
  .footer { margin-top: 14px; font-size: 12px; color: var(--muted); word-break: break-all; }

  .modal-backdrop {
    display: none; position: fixed; inset: 0;
    background: rgba(2, 6, 23, 0.72); z-index: 1000;
    align-items: center; justify-content: center; padding: 20px;
  }
  .modal-backdrop.open { display: flex; }
  .modal {
    width: 100%; max-width: 680px; max-height: 82vh; overflow-y: auto;
    background: var(--card); border: 1px solid var(--border);
    border-radius: 14px; padding: 20px;
  }
  .modal-header {
    display: flex; justify-content: space-between; align-items: center;
    margin-bottom: 12px;
  }
  .modal-header h2 { margin: 0; font-size: 18px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td {
    text-align: left; padding: 8px 10px;
    border-bottom: 1px solid var(--border);
  }
  th { color: var(--muted); font-weight: 500; width: 46%; }
  td { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
</style>
</head>
<body>
<div class="container">
  <header>
    <div>
      <h1>ILT5000 实时光强仪表盘 <span id="appVersion" style="font-size:13px;color:#94a3b8;font-weight:normal;"></span></h1>
      <div class="meta" id="deviceInfo">型号: 加载中... | 固件: - | 校准通道: - | 端口: -</div>
    </div>
    <div class="status-pill">
      <span class="lamp" id="statusLamp"></span>
      <span id="statusText">正在连接...</span>
    </div>
  </header>

  <div class="card" style="margin-bottom: 16px;">
    <div class="label">操作控制</div>
    <div class="toolbar">
      <button class="btn btn-rec-start" id="btnStartRec" onclick="postAction('/api/record/start')">开始记录</button>
      <button class="btn btn-rec-stop" id="btnStopRec" onclick="postAction('/api/record/stop')" disabled>停止记录</button>
      <button class="btn" onclick="postAction('/api/clear')">清空曲线</button>
      <button class="btn btn-accent" onclick="openDeviceDetails()">设备详情</button>
      <button class="btn" onclick="postAction('/api/reconnect')">重新连接</button>
      <button class="btn btn-danger" onclick="confirmShutdown()">停止运行</button>
      <span class="rec-badge">
        <span class="rec-dot" id="recDot"></span>
        <span id="recStatusText">未记录</span>
      </span>
    </div>
  </div>

  <div class="grid">
    <div class="card">
      <div class="label">当前光照度 (Illuminance)</div>
      <div class="value-row">
        <div class="value" id="irrValue">--</div>
        <button type="button" class="unit-toggle" id="luxUnitBtn" onclick="toggleLuxUnit()" title="点击切换 lux 与 fc (lm/ft²)">lux</button>
      </div>
      <div class="sub" id="irrRaw">原始返回 (lm/ft²): -</div>
    </div>
    <div class="card">
      <div class="label">探测器电流 (Current)</div>
      <div class="value-row">
        <div class="value" id="currValue">--</div>
        <span class="unit-static">mA</span>
      </div>
      <div class="sub" id="timestamp">更新时间: -</div>
    </div>
  </div>

  <div class="card" style="margin-bottom: 16px;">
    <div class="label" id="thresholdLabel">阈值报警设置（基准单位: lux，1 lm/ft² = 1 fc ≈ 10.764 lux）</div>
    <div class="controls">
      <label>下限 (lux) <input type="number" step="any" id="lowInput" /></label>
      <label>上限 (lux) <input type="number" step="any" id="highInput" /></label>
      <button class="btn btn-accent" onclick="saveThresholds()">应用阈值</button>
      <span id="saveHint" style="font-size:12px;color:#22c55e;"></span>
    </div>
  </div>

  <div class="card">
    <div class="label" id="chartTitle">光照度实时曲线（自适应缩放，单位: lux）</div>
    <canvas id="chart" width="900" height="280"></canvas>
  </div>

  <div class="footer" id="logInfo">CSV 日志路径: 尚未开始记录</div>
  <div class="footer" id="configInfo" style="margin-top: 4px;">配置文件: 加载中...</div>
</div>

<!-- 设备全部信息弹窗 -->
<div class="modal-backdrop" id="detailsModal" onclick="if(event.target===this) closeDetailsModal()">
  <div class="modal">
    <div class="modal-header">
      <h2>ILT5000 设备全部信息</h2>
      <div>
        <button class="btn btn-accent" onclick="postAction('/api/device/details')">刷新</button>
        <button class="btn" onclick="closeDetailsModal()">关闭</button>
      </div>
    </div>
    <div class="sub" id="detailsTime" style="margin-bottom: 10px;">正在查询...</div>
    <table>
      <tbody id="detailsTableBody">
        <tr><th>提示</th><td>点击“设备详情”开始读取...</td></tr>
      </tbody>
    </table>
  </div>
</div>

<script>
let luxPerFc = 10.764;        // 默认值，随后会同步后端配置里的 lm_ft2_to_lux
let luxUnit = 'lux';          // 'lux' | 'fc'
let latestData = null;
let thresholdsInitialized = false;
let timerId = null;

function convertLuxFromBase(luxVal) {
  if (luxVal === null || luxVal === undefined || Number.isNaN(Number(luxVal))) {
    return null;
  }
  const num = Number(luxVal);
  return luxUnit === 'fc' ? num / luxPerFc : num;
}

function formatAxisNumber(v) {
  if (!Number.isFinite(v)) return '-';
  if (v === 0) return '0.00';
  const absV = Math.abs(v);
  if (absV >= 10000 || absV < 0.01) {
    return v.toExponential(2);
  }
  return v.toFixed(2);
}

function formatMetricNumber(v) {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) {
    return '--';
  }
  const num = Number(v);
  const absV = Math.abs(num);
  if (absV > 0 && (absV >= 100000 || absV < 0.001)) {
    return num.toExponential(3);
  }
  return num.toPrecision(5);
}

function updateUnitTexts() {
  const histLen = (latestData && Array.isArray(latestData.history)) ? latestData.history.length : 0;
  document.getElementById('luxUnitBtn').textContent = luxUnit;
  document.getElementById('chartTitle').textContent =
    `光照度实时曲线（自适应缩放，当前 ${histLen} 点，单位: ${luxUnit}）`;
  document.getElementById('thresholdLabel').textContent =
    `阈值报警设置（基准单位: lux，1 lm/ft² = 1 fc ≈ ${luxPerFc} lux）`;
}

function toggleLuxUnit() {
  luxUnit = luxUnit === 'lux' ? 'fc' : 'lux';
  updateUnitTexts();
  if (latestData) {
    renderMetricsAndChart(latestData);
  }
}

async function postAction(url) {
  try {
    await fetch(url, { method: 'POST' });
    poll();
  } catch (err) {
    console.error(err);
  }
}

function openDeviceDetails() {
  document.getElementById('detailsModal').classList.add('open');
  document.getElementById('detailsTime').textContent = '正在向设备发送只读查询命令，约需 1-2 秒...';
  postAction('/api/device/details');
}

function closeDetailsModal() {
  document.getElementById('detailsModal').classList.remove('open');
}

async function confirmShutdown() {
  if (!confirm('确定要停止运行本地仪表盘服务并释放串口吗？')) return;
  try {
    await fetch('/api/shutdown', { method: 'POST' });
  } catch (e) {}
  if (timerId) clearInterval(timerId);
  document.getElementById('statusLamp').className = 'lamp stopped';
  document.getElementById('statusText').textContent = '服务已停止，可关闭此页面';
  document.querySelectorAll('button').forEach(b => b.disabled = true);
}

async function saveThresholds() {
  const low = parseFloat(document.getElementById('lowInput').value);
  const high = parseFloat(document.getElementById('highInput').value);
  if (Number.isNaN(low) || Number.isNaN(high)) return;
  const res = await fetch('/api/thresholds', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({low, high})
  });
  if (res.ok) {
    const hint = document.getElementById('saveHint');
    hint.textContent = '已更新';
    setTimeout(() => hint.textContent = '', 1500);
  }
}

function drawChart(history, lowThLux, highThLux) {
  const canvas = document.getElementById('chart');
  const ctx = canvas.getContext('2d');
  const W = canvas.width, H = canvas.height;
  ctx.clearRect(0, 0, W, H);

  const padL = 74, padR = 22, padT = 18, padB = 28;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  if (!history || history.length === 0) {
    ctx.fillStyle = '#94a3b8';
    ctx.font = '14px sans-serif';
    ctx.fillText('等待采样数据...', padL + 20, H / 2);
    return;
  }

  const series = history
    .map(p => ({
      t: p.t,
      val: convertLuxFromBase(p.v)
    }))
    .filter(p => p.val !== null && Number.isFinite(p.val));

  if (series.length === 0) {
    ctx.fillStyle = '#94a3b8';
    ctx.font = '14px sans-serif';
    ctx.fillText('暂无有效光照度数据...', padL + 20, H / 2);
    return;
  }

  // 自适应缩放：按当前有效采样点上下限计算并留 8% 边距
  const vals = series.map(p => p.val);
  let minV = Math.min(...vals);
  let maxV = Math.max(...vals);
  if (minV === maxV) {
    const delta = Math.abs(minV) > 0 ? Math.abs(minV) * 0.1 : 1;
    minV -= delta;
    maxV += delta;
  }
  const margin = (maxV - minV) * 0.08;
  minV -= margin;
  maxV += margin;

  const yOf = v => padT + plotH - ((v - minV) / (maxV - minV)) * plotH;
  const xOf = i => padL + (series.length === 1 ? plotW / 2 : (i / (series.length - 1)) * plotW);

  ctx.strokeStyle = '#334155';
  ctx.lineWidth = 1;
  ctx.fillStyle = '#94a3b8';
  ctx.font = '11px sans-serif';
  for (let k = 0; k <= 4; k++) {
    const v = minV + ((maxV - minV) * k) / 4;
    const y = yOf(v);
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
    ctx.fillText(formatAxisNumber(v), 6, y + 4);
  }

  const lowDisp = convertLuxFromBase(lowThLux);
  const highDisp = convertLuxFromBase(highThLux);

  ctx.save();
  ctx.setLineDash([6, 4]);
  ctx.font = '11px sans-serif';
  if (lowDisp !== null && Number.isFinite(lowDisp) && lowDisp >= minV && lowDisp <= maxV) {
    const yLow = yOf(lowDisp);
    ctx.strokeStyle = '#f59e0b';
    ctx.beginPath(); ctx.moveTo(padL, yLow); ctx.lineTo(W - padR, yLow); ctx.stroke();
    ctx.fillStyle = '#f59e0b';
    ctx.fillText(`低限 ${formatAxisNumber(lowDisp)} ${luxUnit}`, padL + 6, yLow - 4);
  }
  if (highDisp !== null && Number.isFinite(highDisp) && highDisp >= minV && highDisp <= maxV) {
    const yHigh = yOf(highDisp);
    ctx.strokeStyle = '#ef4444';
    ctx.beginPath(); ctx.moveTo(padL, yHigh); ctx.lineTo(W - padR, yHigh); ctx.stroke();
    ctx.fillStyle = '#ef4444';
    ctx.fillText(`高限 ${formatAxisNumber(highDisp)} ${luxUnit}`, padL + 6, yHigh - 4);
  }
  ctx.restore();

  ctx.strokeStyle = '#38bdf8';
  ctx.lineWidth = 2.2;
  ctx.beginPath();
  series.forEach((p, i) => {
    const x = xOf(i), y = yOf(p.val);
    if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
  });
  ctx.stroke();

  ctx.fillStyle = '#94a3b8';
  ctx.font = '11px sans-serif';
  ctx.fillText(series[0].t, padL, H - 8);
  const lastT = series[series.length - 1].t;
  ctx.fillText(lastT, W - padR - 52, H - 8);
}

function renderDetails(d) {
  const modal = document.getElementById('detailsModal');
  if (!modal.classList.contains('open')) return;

  if (d.details_loading) {
    document.getElementById('detailsTime').textContent = '正在向设备读取全部信息...';
    return;
  }
  const entries = Object.entries(d.device_details || {});
  if (entries.length === 0) return;

  document.getElementById('detailsTime').textContent = `采集时间: ${d.device_details_time || '-'}`;
  const tbody = document.getElementById('detailsTableBody');
  tbody.innerHTML = entries.map(([k, v]) =>
    `<tr><th>${k}</th><td>${String(v).replace(/</g, '&lt;')}</td></tr>`
  ).join('');
}

function renderMetricsAndChart(d) {
  const dispIrr = convertLuxFromBase(d.irradiance);
  document.getElementById('irrValue').textContent = formatMetricNumber(dispIrr);
  document.getElementById('irrRaw').textContent =
    `原始返回 (lm/ft²): ${d.irr_raw || '-'}`;

  const paToMaFactor = (d.pa_to_ma !== undefined && d.pa_to_ma !== null) ? Number(d.pa_to_ma) : 1e-9;
  const currMa = d.current_mA !== null && d.current_mA !== undefined
    ? Number(d.current_mA)
    : (d.current_pA !== null && d.current_pA !== undefined ? Number(d.current_pA) * paToMaFactor : null);

  document.getElementById('currValue').textContent =
    currMa !== null && Number.isFinite(currMa) ? currMa.toExponential(3) : '--';

  drawChart(d.history, d.low_threshold, d.high_threshold);
}

async function poll() {
  try {
    const res = await fetch('/api/data');
    const d = await res.json();
    latestData = d;

    if (d.lm_ft2_to_lux !== undefined && d.lm_ft2_to_lux !== null && Number(d.lm_ft2_to_lux) > 0) {
      luxPerFc = Number(d.lm_ft2_to_lux);
    }
    updateUnitTexts();

    if (d.version) {
      document.getElementById('appVersion').textContent = d.version;
    }

    document.getElementById('deviceInfo').textContent =
      `型号: ${d.model} | 固件: ${d.fw} | 校准通道: ${d.cal} | 端口: ${d.port || '-'}`;

    const lamp = document.getElementById('statusLamp');
    lamp.className = 'lamp ' + (d.status || '');
    document.getElementById('statusText').textContent = d.status_text;

    document.getElementById('btnStartRec').disabled = d.recording;
    document.getElementById('btnStopRec').disabled = !d.recording;
    document.getElementById('recDot').className = 'rec-dot' + (d.recording ? ' active' : '');
    document.getElementById('recStatusText').textContent =
      d.recording ? `正在记录 (${d.record_count} 条)` : (d.record_count > 0 ? `已停止 (共 ${d.record_count} 条)` : '未记录');

    document.getElementById('timestamp').textContent = `更新时间: ${d.timestamp || '-'}`;
    document.getElementById('logInfo').textContent =
      d.log_path ? `CSV 日志路径: ${d.log_path}` : 'CSV 日志路径: 尚未开始记录';
    document.getElementById('configInfo').textContent =
      d.config_file ? `配置文件: ${d.config_file}` : '配置文件: 内置默认配置';

    if (!thresholdsInitialized) {
      document.getElementById('lowInput').value = d.low_threshold;
      document.getElementById('highInput').value = d.high_threshold;
      thresholdsInitialized = true;
    }

    renderMetricsAndChart(d);
    renderDetails(d);
  } catch (err) {
    document.getElementById('statusLamp').className = 'lamp error';
    document.getElementById('statusText').textContent = '无法连接本地服务';
  }
}

timerId = setInterval(poll, 500);
poll();
</script>
</body>
</html>
"""


# ==================== 6. HTTP 请求处理类（前后端通信桥梁） ====================

class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def _send_json(self, code: int, data: dict):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/":
            body = HTML_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif parsed.path == "/api/data":
            with state_lock:
                payload = {
                    **shared_state,
                    "history": list(shared_state["history"]),
                }
            self._send_json(200, payload)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        global record_desired
        path = urlparse(self.path).path

        if path == "/api/record/start":
            with record_cmd_lock:
                record_desired = True
            self._send_json(200, {"ok": True})
        elif path == "/api/record/stop":
            with record_cmd_lock:
                record_desired = False
            self._send_json(200, {"ok": True})
        elif path == "/api/clear":
            clear_event.set()
            self._send_json(200, {"ok": True})
        elif path == "/api/device/details":
            info_event.set()
            self._send_json(200, {"ok": True})
        elif path == "/api/reconnect":
            reconnect_event.set()
            self._send_json(200, {"ok": True})
        elif path == "/api/shutdown":
            with record_cmd_lock:
                record_desired = False
            stop_event.set()
            self._send_json(200, {"ok": True})
            threading.Timer(0.2, lambda: server_ref.shutdown() if server_ref else None).start()
        elif path == "/api/thresholds":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
                low = float(data["low"])
                high = float(data["high"])
                with state_lock:
                    shared_state["low_threshold"] = low
                    shared_state["high_threshold"] = high
                self._send_json(200, {"ok": True})
            except Exception:
                self._send_json(400, {"ok": False})
        else:
            self.send_response(404)
            self.end_headers()


# ==================== 7. 程序主入口 ====================

def main():
    global server_ref
    t = threading.Thread(target=sensor_worker, daemon=True)
    t.start()

    server_ref = ThreadingHTTPServer((HOST, PORT_HTTP), DashboardHandler)
    url = f"http://{HOST}:{PORT_HTTP}"
    print(f"ILT5000 网页仪表盘 {APP_VERSION} 已启动: {url}", flush=True)
    print(f"当前配置: 采样间隔={POLL_INTERVAL}s, 曲线点数={MAX_POINTS}, 阈值=[{DEFAULT_LOW}, {DEFAULT_HIGH}] lux", flush=True)
    print("提示：点击页面上的「设备详情」可查看全部设备信息，点击「停止运行」退出。", flush=True)
    threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server_ref.serve_forever()
    except KeyboardInterrupt:
        print("\n收到 Ctrl+C，正在关闭服务与串口...", flush=True)
    finally:
        stop_event.set()
        server_ref.server_close()
        t.join(timeout=2.0)
        print("已安全退出。", flush=True)


if __name__ == "__main__":
    main()