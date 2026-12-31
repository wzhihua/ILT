"""
Copyright (c) 2026 Zhihua Wang. All rights reserved.

项目名称：ILT5000 实时监控与数据分析套件
说明：本脚本仅供授权内部使用，未经许可请勿用于商业分发或公开转载。
"""

import time
import serial
from serial.tools import list_ports


def scan_usb_serial_ports(only_usb: bool = True) -> list[dict[str, str]]:
    """
    自动扫描当前系统的串口设备。
    - only_usb=True：优先筛选包含 USB 特征（如 hwid 含 USB / VID:PID 或路径含 usb）的设备
    - only_usb=False：列出系统识别到的全部串口
    """
    results: list[dict[str, str]] = []

    for info in sorted(list_ports.comports(), key=lambda p: p.device or ""):
        device = info.device or ""
        hwid = info.hwid or ""
        desc = info.description or "未知设备"
        manufacturer = info.manufacturer or "未知厂商"

        is_usb = (
            "USB" in hwid.upper()
            or "VID:PID" in hwid.upper()
            or "USB" in device.upper()
        )
        if only_usb and not is_usb:
            continue

        # macOS 下若出现成对的 /dev/tty.*，通常 /dev/cu.* 更适合主动连接
        role_hint = "推荐连接(/dev/cu.*)" if "/dev/cu." in device else "串口节点"

        results.append(
            {
                "device": device,
                "description": desc,
                "manufacturer": manufacturer,
                "hwid": hwid,
                "hint": role_hint,
            }
        )

    return results


def probe_ilt5000_on_port(port: str, baudrate: int = 115200, timeout: float = 0.8) -> str | None:
    """
    可选辅助函数：测试指定串口是否能收到 ILT5000 的 getmodelname 响应。
    返回型号字符串表示疑似/确认是 ILT 设备，返回 None 表示未响应。
    """
    ser = None
    try:
        ser = serial.Serial(
            port=port,
            baudrate=baudrate,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=timeout,
            xonxoff=False,
            rtscts=False,
            dsrdtr=False,
        )
        time.sleep(0.15)

        raw = b"getmodelname\r"
        ser.reset_input_buffer()
        ser.write(raw[:1])
        ser.flush()
        time.sleep(0.05)
        if len(raw) > 1:
            ser.write(raw[1:])
            ser.flush()

        resp = ser.readline().decode("ascii", errors="ignore").strip()
        if "ILT" in resp.upper():
            return resp
        return None
    except Exception:
        return None
    finally:
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass


def main() -> None:
    print("=" * 64)
    print("自动扫描 USB 串口工具")
    print("=" * 64)

    ports = scan_usb_serial_ports(only_usb=True)
    if not ports:
        print("❌ 未检测到 USB 串口设备。")
        print("💡 建议：检查 USB 线是否插好、设备是否开机，或尝试换一根支持数据传输的线缆。")
        print("=" * 64)
        return

    print(f"✅ 共发现 {len(ports)} 个 USB 串口设备：\n")
    for idx, item in enumerate(ports, start=1):
        print(f"[{idx}] 端口路径 : {item['device']}  ({item['hint']})")
        print(f"    设备描述 : {item['description']}")
        print(f"    厂商信息 : {item['manufacturer']}")
        print(f"    硬件标识 : {item['hwid']}")

        # 如需顺便识别是不是 ILT5000，可取消下面两行注释：
        model = probe_ilt5000_on_port(item["device"])
        if model:
             print(f"    仪器识别 : 匹配到 ILT 设备 -> {model}")
        print()

    print("=" * 64)


if __name__ == "__main__":
    main()