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
import time
from typing import Any

import serial

# ==================== 1. 默认配置与配置文件加载 ====================
# 零基础提示：
# 1) DEFAULT_CONFIG 是“保底默认值”。就算忘了建 ilt5000_config.json，
#    或者里面某一项写坏了，程序也会用这里的默认值继续跑，不会直接报错退出。
# 2) 推荐把常用参数写在同级目录的 ilt5000_config.json 里，方便同事修改。

CONFIG_FILENAME = "ilt5000_config.json"

DEFAULT_CONFIG: dict[str, dict[str, Any]] = {
    "serial": {
        "baudrate": 115200,      # 串口波特率（每秒传输位数）
        "poll_interval": 1.0,  # 全量采样间隔（秒）
    },
    "calibration": {
        "scale": 1.0,          # 额外校准倍率（默认 1.0 表示不额外乘除）
        "lm_ft2_to_lux": 10.764,  # 照度换算系数：1 lm/ft^2 = 1 fc ≈ 10.764 lux
        "pa_to_ma": 1e-9,      # 电流换算系数：1 mA = 1e9 pA
    },
    "thresholds_lux": {
        "low": 1.0,            # 照度报警下限（基准单位：lux）
        "high": 3000.0,        # 照度报警上限（基准单位：lux）
    },
}


def load_config(filename: str = CONFIG_FILENAME) -> tuple[dict[str, dict[str, Any]], str]:
    """
    读取同级目录下的 ilt5000_config.json，并与 DEFAULT_CONFIG 合并。
    返回：(最终生效的配置字典, 配置文件完整路径)
    """
    # deepcopy 会复制一份全新的字典，避免修改合并结果时意外改动 DEFAULT_CONFIG 原型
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
                # 只更新合法的分组和已定义的键，防止多余或拼错的字段污染配置
                if section in cfg and isinstance(section_vals, dict):
                    for key, val in section_vals.items():
                        if key in cfg[section] and val is not None:
                            default_val = cfg[section][key]
                            try:
                                # 如果默认值是 float（如 1.0、10.764），把用户填的整数或数字转成 float
                                if isinstance(default_val, float):
                                    cfg[section][key] = float(val)
                                elif isinstance(default_val, int) and not isinstance(default_val, bool):
                                    cfg[section][key] = int(val)
                                else:
                                    cfg[section][key] = val
                            except (ValueError, TypeError):
                                print(
                                    f"[配置警告] {section}.{key} 的值 ({val!r}) 无法转换，保留默认值 {default_val!r}。",
                                    flush=True,
                                )
        print(f"[配置] 已加载配置文件: {cfg_path}", flush=True)
    except Exception as e:
        print(f"[配置警告] 读取 {cfg_path} 失败（{e}），将使用内置默认配置。", flush=True)

    return cfg, cfg_path


# 在模块加载时先读取一次配置，让下面的全局参数与外部脚本导入都能拿到最新配置
APP_CONFIG, CONFIG_FILE_PATH = load_config()

BAUDRATE: int = APP_CONFIG["serial"]["baudrate"]
POLL_INTERVAL: float = APP_CONFIG["serial"]["poll_interval"]
SCALE: float = APP_CONFIG["calibration"]["scale"]
LM_FT2_TO_LUX: float = APP_CONFIG["calibration"]["lm_ft2_to_lux"]
PA_TO_MA: float = APP_CONFIG["calibration"]["pa_to_ma"]
LOW_THRESHOLD: float = APP_CONFIG["thresholds_lux"]["low"]
HIGH_THRESHOLD: float = APP_CONFIG["thresholds_lux"]["high"]

# 全量查询命令清单：(终端中文名, 发给仪器的英文命令, CSV/字典里的英文键名)
ALL_COMMANDS: list[tuple[str, str, str]] = [
    ("设备型号", "getmodelname", "model"),
    ("序列号", "getserialnumber", "serial_number"),
    ("硬件代数", "getgeneration", "generation"),
    ("固件版本", "getfwversion", "fw_version"),
    ("校准通道", "getcalfactor", "cal_factor"),
    ("暗电流模式", "getdarkmode", "dark_mode"),
    ("出厂暗值 (uV)", "getfactorydark", "factory_dark_uV"),
    ("用户暗值 (uV)", "getuserdark", "user_dark_uV"),
    ("MCU温度 (°F)", "gettemp", "mcu_temp_F"),
    ("环境温度 (°F×100)", "getambienttemp", "ambient_temp_F_x100"),
    ("设备时钟", "getdatetime", "device_datetime"),
    ("当前电压 (uV)", "getvoltage", "voltage_uV"),
    ("当前电流 (pA)", "getcurrent", "current_pA_raw"),
    ("当前光强 (lm/ft²)", "getirradiance", "irradiance_fc_raw"),
    ("100%参考电压 (uV)", "get100perc", "ref_100perc_uV"),
    ("透射率 (%×10)", "gettrans", "transmittance_x10"),
    ("光密度 (×100)", "getod", "optical_density_x100"),
]


# ==================== 2. 串口通信与数值解析 ====================

def send_ilt_cmd(ser: serial.Serial, cmd: str) -> str:
    """
    向 ILT5000 发送一条命令并读取一行返回文本。
    严格按 ILT 手册时序：先发第 1 个字节 -> 停顿 50ms -> 再发剩余字节和回车符 \\r。
    """
    raw = (cmd.strip() + "\r").encode("ascii")
    ser.reset_input_buffer()  # 清理历史残留字节，避免串扰

    ser.write(raw[:1])
    ser.flush()
    time.sleep(0.05)

    if len(raw) > 1:
        ser.write(raw[1:])
        ser.flush()

    return ser.readline().decode("ascii", errors="ignore").strip()


def open_ilt_serial(baudrate: int = BAUDRATE) -> tuple[serial.Serial, str, str]:
    """
    扫描 macOS 下的 /dev/cu.usb* 串口，逐个发送 getmodelname，
    找到能正常回应且型号里包含 "ILT" 的端口，返回 (串口对象, 端口号, 型号名称)。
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
        f"已扫描端口 {candidates}，但均未收到 ILT5000 响应。请确认已完全退出 DataLight III。"
    )


def parse_number(resp: str, err_map: dict[float, str]) -> tuple[float | None, str | None]:
    """
    把串口返回的文本转成浮点数（float）。
    若为空、非数字或命中仪器错误码，则返回 (None, 错误说明)。
    """
    if not resp:
        return None, "超时无返回"
    try:
        val = float(resp)
    except ValueError:
        return None, f"非数值返回({resp})"
    if val in err_map:
        return None, err_map[val]
    return val, None


# ==================== 3. 全量数据采集与换算 ====================

def collect_all_data(
    ser: serial.Serial,
    port: str = "",
    scale: float = SCALE,
    lm_ft2_to_lux: float = LM_FT2_TO_LUX,
    pa_to_ma: float = PA_TO_MA,
    low_threshold: float = LOW_THRESHOLD,
    high_threshold: float = HIGH_THRESHOLD,
) -> dict[str, Any]:
    """
    执行一轮全量查询并按配置中的换算系数与阈值做计算。
    函数参数都给了默认值，直接调用 collect_all_data(ser, port=port) 就会自动用配置文件里的参数。
    """
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    raw_fields: dict[str, str] = {}
    labeled_fields: dict[str, str] = {}

    for label, cmd, key in ALL_COMMANDS:
        try:
            resp = send_ilt_cmd(ser, cmd)
            clean_resp = resp if resp != "" else "N/A"
        except Exception as e:
            clean_resp = f"ERR:{e}"
        raw_fields[key] = clean_resp
        labeled_fields[f"{label} [{cmd}]"] = clean_resp

    # 1) 电流换算：pA -> mA
    curr_val, curr_err = parse_number(
        raw_fields["current_pA_raw"], {-500.0: "电压饱和(-500)"}
    )
    curr_ma = (curr_val * scale * pa_to_ma) if curr_val is not None else None

    # 2) 光照度换算：lm/ft^2 (fc) -> lux（1 lm/ft^2 = 1 fc ≈ 10.764 lux）
    irr_raw, irr_err = parse_number(
        raw_fields["irradiance_fc_raw"],
        {
            -500.0: "未设置校准数据(-500)",
            -501.0: "电流超出范围(-501)",
            -502.0: "信号饱和(-502)",
        },
    )
    irr_fc = (irr_raw * scale) if irr_raw is not None else None
    irr_lux = (irr_fc * lm_ft2_to_lux) if irr_fc is not None else None

    # 3) 阈值状态判定（基准单位：lux）
    if irr_lux is not None:
        if irr_lux < low_threshold:
            status = f"偏低 (< {low_threshold} lux)"
        elif irr_lux > high_threshold:
            status = f"偏高 (> {high_threshold} lux)"
        else:
            status = "正常"
    else:
        status = f"光强异常: {irr_err}"

    return {
        "timestamp": now,
        "port": port,
        "status": status,
        "current_pA": curr_val,
        "current_mA": curr_ma,
        "current_mA_sci": f"{curr_ma:.3e}" if curr_ma is not None else (curr_err or "N/A"),
        "irradiance_fc": irr_fc,
        "irradiance_lux": irr_lux,
        "raw": raw_fields,
        "labeled": labeled_fields,
    }


# ==================== 4. 终端显示、CSV 导出与 JSON 快照 ====================

def print_snapshot(data: dict[str, Any], index: int) -> None:
    """在终端打印单次全量采样的核心读数与各通道详情。"""
    lux_str = f"{data['irradiance_lux']:.4f} lux" if data["irradiance_lux"] is not None else "N/A"
    fc_str = f"{data['irradiance_fc']:.4e} fc" if data["irradiance_fc"] is not None else "N/A"
    ma_str = f"{data['current_mA_sci']} mA" if data["current_mA"] is not None else data["current_mA_sci"]

    alert_prefix = "\a⚠️ " if ("偏低" in data["status"] or "偏高" in data["status"]) else ""
    print(f"\n--- 第 {index} 次采样 | {data['timestamp']} | {alert_prefix}{data['status']} ---")
    print(f"  核心读数: 光照度 = {lux_str} ({fc_str}) | 电流 = {ma_str}")

    parts = [f"{k}={v}" for k, v in data["labeled"].items()]
    for i in range(0, len(parts), 3):
        print("  " + " | ".join(parts[i : i + 3]))


def build_csv_headers() -> list[str]:
    """生成 CSV 表头：汇总换算列 + 各命令原始返回列。"""
    cmd_cols = [f"{key}_raw" for _, _, key in ALL_COMMANDS]
    return [
        "timestamp",
        "port",
        "status",
        "current_mA",
        "irradiance_lux",
        "irradiance_fc",
        *cmd_cols,
    ]


def data_to_csv_row(data: dict[str, Any]) -> list[Any]:
    """把单次采集结果转换成与 CSV 表头对应的行数据。"""
    raw = data["raw"]
    return [
        data["timestamp"],
        data["port"],
        data["status"],
        f"{data['current_mA']:.6e}" if data["current_mA"] is not None else "N/A",
        f"{data['irradiance_lux']:.6g}" if data["irradiance_lux"] is not None else "N/A",
        f"{data['irradiance_fc']:.6e}" if data["irradiance_fc"] is not None else "N/A",
        *[raw[key] for _, _, key in ALL_COMMANDS],
    ]


def save_latest_json(data: dict[str, Any], json_path: str) -> None:
    """保存最新一帧完整数据快照到 JSON 文件，供外部脚本读取。"""
    with open(json_path, mode="w", encoding="utf-8") as jf:
        json.dump(data, jf, ensure_ascii=False, indent=2)


# ==================== 5. 脚本主流程 ====================

def main() -> None:
    # 每次直接运行主程序时重新调用一次 load_config()，确保拿到最新保存的配置文件
    cfg, cfg_path = load_config()
    baudrate = cfg["serial"]["baudrate"]
    poll_interval = cfg["serial"]["poll_interval"]
    scale = cfg["calibration"]["scale"]
    lm_ft2_to_lux = cfg["calibration"]["lm_ft2_to_lux"]
    pa_to_ma = cfg["calibration"]["pa_to_ma"]
    low_th = cfg["thresholds_lux"]["low"]
    high_th = cfg["thresholds_lux"]["high"]

    ser, port, model = open_ilt_serial(baudrate=baudrate)

    base_dir = os.path.dirname(os.path.abspath(__file__))
    stamp = time.strftime("%Y%m%d_%H%M%S")
    log_path = os.path.join(base_dir, f"ilt5000_full_log_{stamp}.csv")
    latest_json_path = os.path.join(base_dir, "ilt5000_latest.json")

    print("=" * 72)
    print("ILT5000 全量数据采集脚本 (data_ILT5000.py)")
    print(f"配置文件 : {cfg_path}")
    print(f"串口端口 : {port} | 波特率 : {baudrate} | 采样间隔 : {poll_interval}s")
    print(f"设备型号 : {model}")
    print(f"换算与阈值: scale={scale}, 1 fc={lm_ft2_to_lux} lux, 阈值=[{low_th}, {high_th}] lux")
    print(f"CSV 日志 : {log_path}")
    print(f"最新快照 : {latest_json_path}")
    print("=" * 72)
    print("开始全量采集（按 Ctrl+C 停止并保存）...")

    sample_idx = 0
    try:
        with open(log_path, mode="w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(build_csv_headers())
            f.flush()

            while True:
                sample_idx += 1
                snapshot = collect_all_data(
                    ser,
                    port=port,
                    scale=scale,
                    lm_ft2_to_lux=lm_ft2_to_lux,
                    pa_to_ma=pa_to_ma,
                    low_threshold=low_th,
                    high_threshold=high_th,
                )
                print_snapshot(snapshot, sample_idx)

                writer.writerow(data_to_csv_row(snapshot))
                f.flush()
                save_latest_json(snapshot, latest_json_path)

                time.sleep(poll_interval)
    except KeyboardInterrupt:
        print(f"\n已停止采集，共 {sample_idx} 条记录已保存至:\n  {log_path}")
    finally:
        ser.close()


if __name__ == "__main__":
    main()
