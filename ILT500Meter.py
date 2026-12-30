import csv
import glob
import os
import time
import serial

BAUDRATE = 115200
SCALE = 1.0           # 你实测设备返回的是科学计数法真实值，如需 x0.001 可改回 0.001
POLL_INTERVAL = 0.5   # 采样间隔（秒）

# 根据你的实际光强单位调整上下限阈值
LOW_THRESHOLD = 1.0
HIGH_THRESHOLD = 3000.0


def send_ilt_cmd(ser: serial.Serial, cmd: str) -> str:
    """按 ILT 手册时序：先发首字符 -> 停顿 50ms -> 发剩余字符与 \\r"""
    raw = (cmd.strip() + "\r").encode("ascii")
    ser.reset_input_buffer()

    ser.write(raw[:1])
    ser.flush()
    time.sleep(0.05)

    if len(raw) > 1:
        ser.write(raw[1:])
        ser.flush()

    return ser.readline().decode("ascii", errors="ignore").strip()


def open_ilt_serial(baudrate: int = BAUDRATE) -> tuple[serial.Serial, str, str]:
    """自动扫描 /dev/cu.usb* 并找到能正确响应 getmodelname 的 ILT5000 端口"""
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

    raise RuntimeError(f"已扫描端口 {candidates}，但均未收到 ILT 设备响应。请确认已完全退出 DataLight III。")


def parse_number(resp: str, err_map: dict[float, str]) -> tuple[float | None, str | None]:
    if not resp:
        return None, "超时无返回"
    try:
        val = float(resp)
    except ValueError:
        return None, f"非数值返回({resp})"
    if val in err_map:
        return None, err_map[val]
    return val, None


def main():
    ser, port, model = open_ilt_serial()

    log_filename = f"ilt5000_log_{time.strftime('%Y%m%d_%H%M%S')}.csv"
    log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), log_filename)

    try:
        # 仅在启动时读取并显示一次设备信息
        fw = send_ilt_cmd(ser, "getfwversion")
        cal = send_ilt_cmd(ser, "getcalfactor")

        print("=" * 60)
        print(f"串口端口   : {port}")
        print(f"设备型号   : {model}")
        print(f"固件版本   : {fw}")
        print(f"校准通道   : {cal}")
        print(f"阈值区间   : [{LOW_THRESHOLD}, {HIGH_THRESHOLD}]")
        print(f"CSV 日志   : {log_path}")
        print("=" * 60)
        print("开始实时监控（按 Ctrl+C 停止并保存日志）...\n")

        with open(log_path, mode="w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(["时间戳", "电流(pA)", "光亮度原始值", "光亮度换算值", "状态"])

            while True:
                now = time.strftime("%Y-%m-%d %H:%M:%S")

                # 1. 读取电流 (picoamps)
                curr_resp = send_ilt_cmd(ser, "getcurrent")
                curr_val, curr_err = parse_number(
                    curr_resp, {-500.0: "电压饱和(-500)"}
                )

                # 2. 读取校准光亮度 (irradiance)
                irr_resp = send_ilt_cmd(ser, "getirradiance")
                irr_raw, irr_err = parse_number(
                    irr_resp,
                    {
                        -500.0: "未设置校准数据(-500)",
                        -501.0: "电流超出范围(-501)",
                        -502.0: "信号饱和(-502)",
                    },
                )

                curr_str = f"{curr_val:.3e} pA" if curr_val is not None else curr_err
                status = "正常"
                irr_scaled_str = "N/A"

                if irr_raw is not None:
                    irr_scaled = irr_raw * SCALE
                    irr_scaled_str = f"{irr_scaled:.6g}"
                    if irr_scaled < LOW_THRESHOLD:
                        status = f"偏低 (< {LOW_THRESHOLD})"
                        print(f"[{now}] 电流: {curr_str} | 光亮度: {irr_scaled_str} | \a⚠️ {status}")
                    elif irr_scaled > HIGH_THRESHOLD:
                        status = f"偏高 (> {HIGH_THRESHOLD})"
                        print(f"[{now}] 电流: {curr_str} | 光亮度: {irr_scaled_str} | \a⚠️ {status}")
                    else:
                        print(f"[{now}] 电流: {curr_str} | 光亮度: {irr_scaled_str} | {status}")
                else:
                    status = irr_err
                    print(f"[{now}] 电流: {curr_str} | 光亮度异常: {irr_err}")

                writer.writerow([now, curr_resp, irr_resp, irr_scaled_str, status])
                f.flush()
                time.sleep(POLL_INTERVAL)

    except KeyboardInterrupt:
        print(f"\n已停止监控，数据已保存至: {log_path}")
    finally:
        ser.close()


if __name__ == "__main__":
    main()