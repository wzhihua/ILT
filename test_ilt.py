"""
Copyright (c) 2026 Zhihua Wang. All rights reserved.

项目名称：ILT5000 实时监控与数据分析套件
说明：本脚本仅供授权内部使用，未经许可请勿用于商业分发或公开转载。
"""

import argparse
import copy
import glob
import json
import os
import time
from typing import Any

import serial

# ==================== 1. 基础配置与默认开关 ====================
# 零基础提示：
# 1) CHECK_LIVE_READING 是代码里的默认开关（默认 False）。
# 2) 运行时如果加上 `--read` 参数，就会临时开启“连上后顺便测一次光强和电流”，不用改代码。
# 3) 如果代码里改成了 True，但某次想临时跳过单次读数，可以运行 `python3 test_ilt.py --no-read`。
CHECK_LIVE_READING = False

DEFAULT_BAUDRATE = 115200
DEFAULT_SCALE = 1.0
DEFAULT_LM_FT2_TO_LUX = 10.764
DEFAULT_PA_TO_MA = 1e-9
DEFAULT_LOW_LUX = 1.0
DEFAULT_HIGH_LUX = 3000.0

CONFIG_FILENAME = "ilt5000_config.json"


def parse_cli_args() -> argparse.Namespace:
    """解析命令行参数（如 --read / --no-read）。"""
    parser = argparse.ArgumentParser(
        description="ILT5000 连接体检小助手：检测串口与设备握手，可选顺便读取一次当前光强与电流。"
    )
    # add_mutually_exclusive_group 表示 --read 和 --no-read 二选一，不能同时传
    read_group = parser.add_mutually_exclusive_group()
    read_group.add_argument(
        "--read",
        action="store_true",
        help="连接成功后，顺便读取一次当前光强（lux / fc）和电流（mA）并提示是否正常",
    )
    read_group.add_argument(
        "--no-read",
        action="store_true",
        help="即使代码里将 CHECK_LIVE_READING 设为 True，本次运行也仅检测连接不读数",
    )
    return parser.parse_args()


def load_test_config() -> tuple[dict[str, Any], str]:
    """
    从 ilt5000_config.json 读取连接与读数检查所需参数；
    若文件不存在或某项写错，自动回退到默认值，保证检测脚本稳定运行。
    """
    defaults: dict[str, Any] = {
        "baudrate": DEFAULT_BAUDRATE,
        "scale": DEFAULT_SCALE,
        "lm_ft2_to_lux": DEFAULT_LM_FT2_TO_LUX,
        "pa_to_ma": DEFAULT_PA_TO_MA,
        "low_lux": DEFAULT_LOW_LUX,
        "high_lux": DEFAULT_HIGH_LUX,
    }
    base_dir = os.path.dirname(os.path.abspath(__file__))
    cfg_path = os.path.join(base_dir, CONFIG_FILENAME)

    if not os.path.exists(cfg_path):
        return defaults, f"未找到 {CONFIG_FILENAME}，使用内置默认参数（波特率 {DEFAULT_BAUDRATE}）"

    try:
        with open(cfg_path, mode="r", encoding="utf-8") as f:
            raw_cfg = json.load(f)
        cfg = copy.deepcopy(raw_cfg) if isinstance(raw_cfg, dict) else {}

        serial_cfg = cfg.get("serial", {}) if isinstance(cfg.get("serial"), dict) else {}
        cal_cfg = cfg.get("calibration", {}) if isinstance(cfg.get("calibration"), dict) else {}
        th_cfg = cfg.get("thresholds_lux", {}) if isinstance(cfg.get("thresholds_lux"), dict) else {}

        if "baudrate" in serial_cfg and serial_cfg["baudrate"] is not None:
            b = int(serial_cfg["baudrate"])
            if b > 0:
                defaults["baudrate"] = b

        for key, src, cast in [
            ("scale", cal_cfg.get("scale"), float),
            ("lm_ft2_to_lux", cal_cfg.get("lm_ft2_to_lux"), float),
            ("pa_to_ma", cal_cfg.get("pa_to_ma"), float),
            ("low_lux", th_cfg.get("low"), float),
            ("high_lux", th_cfg.get("high"), float),
        ]:
            if src is not None:
                defaults[key] = cast(src)

        return defaults, f"已加载 {CONFIG_FILENAME}（波特率 {defaults['baudrate']}，阈值 [{defaults['low_lux']}, {defaults['high_lux']}] lux）"
    except Exception as e:
        return defaults, f"读取 {CONFIG_FILENAME} 失败（{e}），改用内置默认参数"


# ==================== 2. 串口通信与数值解析 ====================

def send_ilt_cmd(ser: serial.Serial, cmd: str) -> str:
    """
    向 ILT5000 发送一条命令并读取一行返回内容。
    按 ILT 通信时序：先发第 1 个字符 -> 停顿 50ms -> 再发剩余字符与回车符 \\r。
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


def parse_number(resp: str, err_map: dict[float, str]) -> tuple[float | None, str | None]:
    """
    把设备返回的字符串转成浮点数；
    若为空、非数字或命中仪器状态/错误码（如 -500、-501、-502），返回 (None, 说明)。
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


def check_single_reading(ser: serial.Serial, params: dict[str, Any]) -> None:
    """
    可选步骤：连上仪器后顺便读一次当前电流和光照度，并提示是否正常。
    """
    print("\n📏 第 3 步（--read 已开启）- 顺便读取一次当前光强与电流...")

    curr_resp = send_ilt_cmd(ser, "getcurrent")
    curr_pa, curr_err = parse_number(curr_resp, {-500.0: "电压饱和(-500)"})

    irr_resp = send_ilt_cmd(ser, "getirradiance")
    irr_fc_raw, irr_err = parse_number(
        irr_resp,
        {
            -500.0: "未设置校准数据(-500)",
            -501.0: "电流超出范围(-501)",
            -502.0: "信号饱和(-502)",
        },
    )

    scale = params["scale"]
    lm_ft2_to_lux = params["lm_ft2_to_lux"]
    pa_to_ma = params["pa_to_ma"]
    low_lux = params["low_lux"]
    high_lux = params["high_lux"]

    # 1) 电流检查
    if curr_pa is not None:
        curr_ma = curr_pa * scale * pa_to_ma
        print(f"   • 当前电流 : {curr_ma:.3e} mA（原始 {curr_pa:.4g} pA）")
    else:
        print(f"   • 当前电流 : 读取异常（{curr_err or '无返回'}，原始: {curr_resp or '空'}）")

    # 2) 光照度检查与阈值提示
    if irr_fc_raw is not None:
        irr_fc = irr_fc_raw * scale
        irr_lux = irr_fc * lm_ft2_to_lux
        print(f"   • 当前光强 : {irr_lux:.4f} lux（{irr_fc:.4e} fc，原始: {irr_resp}）")

        if irr_lux < low_lux:
            print(f"   ⚠️ 光强提示：当前光强偏低（低于下限 {low_lux} lux）。")
            print("      建议：确认光源是否已打开、光路是否被遮挡，或检查阈值设置是否偏高。")
        elif irr_lux > high_lux:
            print(f"   ⚠️ 光强提示：当前光强偏高（高于上限 {high_lux} lux）。")
            print("      建议：检查当前光照是否过强，或按实际需求调高阈值上限。")
        else:
            print(f"   ✅ 光强提示：正常（落在 [{low_lux}, {high_lux}] lux 阈值区间内）。")
    else:
        print(f"   ⚠️ 光强提示：当前读数异常（{irr_err or '无返回'}，原始: {irr_resp or '空'}）。")
        print("      建议：如果提示未设置校准数据(-500)或信号饱和(-502)，请检查探头校准通道或当前光照强度。")


# ==================== 3. 人性化诊断与建议输出 ====================

def print_suggestions_no_ports() -> None:
    """当电脑上完全找不到 /dev/cu.usb* 串口时的排查建议。"""
    print("\n💡 人性化排查建议（未发现 USB 串口设备）：")
    print("  1. 确认 ILT5000 主机已经通电开机，且 USB 数据线两端都插紧了。")
    print("  2. 若经过 USB 扩展坞（Hub）或转接头，建议改插直连 USB 口，或换一根确认可传输数据的线缆。")
    print("  3. 重新插拔 USB 线后稍等 2 秒，再运行一次 python3 test_ilt.py。")


def print_suggestions_no_ilt_response(ports: list[str], port_notes: list[str], baudrate: int) -> None:
    """当扫描到了串口，但都没收到 ILT5000 有效回复时的排查建议。"""
    print("\n💡 人性化排查建议（扫到了串口，但未确认到 ILT5000）：")
    print("  1. 最常见原因：DataLight III 等上位机软件正在占着串口。请先完全退出它们再测试。")
    print(f"  2. 核对波特率：当前使用的是 {baudrate}。若仪器配置过其他波特率，请检查 ilt5000_config.json 中的 serial.baudrate。")
    print("  3. 仪器刚开机自检时可能短暂无响应，可等几秒后再跑一次 test_ilt.py。")

    joined = " ".join(port_notes).lower()
    if "permission" in joined or "resource busy" in joined or "拒绝访问" in joined or "busy" in joined:
        print("  4. 检测到端口正忙或权限受限：请关闭可能占用串口的程序，或拔插 USB 线后重试。")


def print_suggestions_success(check_live_reading: bool) -> None:
    """当成功连上 ILT5000 后的下一步建议。"""
    print("\n🎉 连接体检通过！接下来你可以这样继续：")
    print("  • 实时看数与曲线：运行  python3 -u ILT5000Dashboard.py")
    print("  • 全量通道采集存 CSV：运行  python3 -u data_ILT5000.py")
    if not check_live_reading:
        print("  • 想顺便看一眼当前光强和电流：运行  python3 test_ilt.py --read")


# ==================== 4. 连接检测主流程 ====================

def run_connection_test(check_live_reading: bool = CHECK_LIVE_READING) -> bool:
    """
    执行连接检测流程；若 check_live_reading=True，则在连上后顺便读一次当前光强与电流。
    返回 True 表示连接检测通过，False 表示未连上。
    """
    params, cfg_msg = load_test_config()
    baudrate = params["baudrate"]

    print("=" * 64)
    print("ILT5000 连接检测小助手 (test_ilt.py)")
    print("=" * 64)
    print(f"配置说明 : {cfg_msg}")
    print(f"顺便读数 : {'已开启（连上后测一次光强与电流）' if check_live_reading else '未开启（可用 --read 临时开启）'}\n")

    ports = sorted(glob.glob("/dev/cu.usb*"))
    if not ports:
        print("❌ 检测结果：未在电脑上找到任何 /dev/cu.usb* 串口设备。")
        print_suggestions_no_ports()
        print("=" * 64)
        return False

    print(f"🔍 第 1 步 - 发现 {len(ports)} 个候选串口: {', '.join(ports)}")
    print(f"🔌 第 2 步 - 正在以 {baudrate} 波特率逐个发送握手命令 (getmodelname)...\n")

    port_notes: list[str] = []

    for port in ports:
        ser = None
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
                fw = send_ilt_cmd(ser, "getfwversion") or "未知"
                cal = send_ilt_cmd(ser, "getcalfactor") or "未知"

                print("✅ 连接成功！已确认 ILT5000 仪器在线：")
                print(f"   • 串口路径 : {port}")
                print(f"   • 仪器型号 : {model}")
                print(f"   • 固件版本 : {fw}")
                print(f"   • 校准通道 : {cal}")

                if check_live_reading:
                    check_single_reading(ser, params)

                print_suggestions_success(check_live_reading)
                print("=" * 64)
                return True

            note = f"{port}: 收到非 ILT 回复「{model}」" if model else f"{port}: 超时无回复"
            print(f"   - {note}")
            port_notes.append(note)

        except Exception as e:
            note = f"{port}: 打开或通信失败（{e}）"
            print(f"   - {note}")
            port_notes.append(note)
        finally:
            if ser is not None:
                try:
                    ser.close()
                except Exception:
                    pass

    print("\n❌ 检测结果：已扫描全部候选串口，但尚未确认到 ILT5000 响应。")
    print_suggestions_no_ilt_response(ports, port_notes, baudrate)
    print("=" * 64)
    return False


if __name__ == "__main__":
    args = parse_cli_args()
    # 命令行T优先级高于代码里的默认值：传 --read 为 True，传 --no-read 为 False，否则用 CHECK_LIVE_READING
    if args.read:
        effective_read = True
    elif args.no_read:
        effective_read = False
    else:
        effective_read = CHECK_LIVE_READING

    ok = run_connection_test(check_live_reading=effective_read)
    raise SystemExit(0 if ok else 1)