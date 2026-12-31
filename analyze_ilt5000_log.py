"""
Copyright (c) 2026 Zhihua Wang. All rights reserved.

项目名称：ILT5000 实时监控与数据分析套件
说明：本脚本仅供授权内部使用，未经许可请勿用于商业分发或公开转载。
"""

import csv
import glob
import math
import os
import sys

# ==================== 1. 基础设置 ====================
# 零基础提示：把要分析的 CSV 文件名填在下面；
# 如果留空 ""，脚本会自动在当前文件夹里找最新生成的 ilt5000_full_log_*.csv。
TARGET_CSV = ""

# 温度换算说明：
# ILT5000 的 getambienttemp 返回的是“华氏温度 × 100”（°F×100），
# 所以先除以 100 得到 °F；如需转摄氏度 °C，公式为 (°F - 32) * 5 / 9。
CONVERT_AMBIENT_TEMP_TO_C = True
# ========================================================


def find_latest_csv(folder: str) -> str:
    """在指定文件夹中查找最新修改的 ilt5000_full_log_*.csv 文件。"""
    pattern = os.path.join(folder, "ilt5000_full_log_*.csv")
    files = glob.glob(pattern)
    if not files:
        raise FileNotFoundError(
            f"在 {folder} 下没有找到 ilt5000_full_log_*.csv 文件。\n"
            "请先运行 data_ILT5000.py 采集数据，或在脚本顶部的 TARGET_CSV 中指定文件路径。"
        )
    # key=os.path.getmtime 表示按“最后修改时间”排序，取最后一个就是最新的
    files.sort(key=os.path.getmtime)
    return files[-1]


def to_float_or_none(raw_val) -> float | None:
    """
    安全地把单元格内容转成浮点数（float）。
    如果格子是空的、"N/A"、文字报错，或者是 NaN / 无穷大，就返回 None（表示这条无效，跳过统计）。
    """
    if raw_val is None:
        return None
    text = str(raw_val).strip()
    if text == "" or text.upper() == "N/A":
        return None
    try:
        num = float(text)
    except ValueError:
        return None
    if not math.isfinite(num):
        return None
    return num


def calc_stats(values: list[float]) -> dict | None:
    """
    计算一组有效数字的：
    - count : 有效数据条数
    - mean  : 均值（总和 / 条数）
    - min   : 最小值
    - max   : 最大值
    如果列表里没有有效数字，返回 None。
    """
    if not values:
        return None
    return {
        "count": len(values),
        "mean": sum(values) / len(values),
        "min": min(values),
        "max": max(values),
    }


def fmt_num(val: float | None, sci: bool = False, decimals: int = 4) -> str:
    """把数字格式化成易读的字符串；如果是 None，显示 N/A。"""
    if val is None:
        return "N/A"
    if sci:
        return f"{val:.{decimals}e}"
    return f"{val:.{decimals}f}"


def analyze_csv(csv_path: str) -> str:
    """
    读取 CSV 文件，提取光强、电流、温度三类指标的有效数值并计算统计量，
    最后生成一份排版清晰的统计报告文本。
    """
    total_rows = 0
    timestamps: list[str] = []

    # 存放各项有效数值的列表
    lux_vals: list[float] = []        # 光照度 (lux)
    fc_vals: list[float] = []         # 光照度 (fc / lm/ft^2)
    ma_vals: list[float] = []         # 电流 (mA)
    pa_vals: list[float] = []         # 电流原始值 (pA)
    mcu_f_vals: list[float] = []      # MCU 温度 (°F)
    amb_f_vals: list[float] = []      # 环境温度 (°F)
    amb_c_vals: list[float] = []      # 环境温度 (°C)

    # encoding="utf-8-sig" 可以兼容普通 UTF-8 以及带 BOM 的 CSV 文件
    with open(csv_path, mode="r", newline="", encoding="utf-8-sig") as f:
        # DictReader 会把第一行表头当作“列名”，每行变成一个字典，按列名取值不容易搞混列号
        reader = csv.DictReader(f)

        for row in reader:
            total_rows += 1
            ts = (row.get("timestamp") or "").strip()
            if ts:
                timestamps.append(ts)

            # 1) 光照度：优先读 irradiance_lux；若旧日志没有该列，可从 irradiance_fc_raw 折算
            lux = to_float_or_none(row.get("irradiance_lux"))
            fc = to_float_or_none(row.get("irradiance_fc"))
            if fc is None:
                fc_raw = to_float_or_none(row.get("irradiance_fc_raw"))
                # 仪器负数错误码（如 -500/-501/-502）不是正常光强，过滤掉
                if fc_raw is not None and fc_raw >= 0:
                    fc = fc_raw
            if lux is None and fc is not None:
                lux = fc * 10.764

            if lux is not None:
                lux_vals.append(lux)
            if fc is not None:
                fc_vals.append(fc)

            # 2) 电流：优先读 current_mA；若缺失则从 current_pA_raw 换算（1 mA = 1e9 pA）
            ma = to_float_or_none(row.get("current_mA"))
            pa = to_float_or_none(row.get("current_pA_raw"))
            if ma is None and pa is not None and pa != -500.0:
                ma = pa * 1e-9

            if ma is not None:
                ma_vals.append(ma)
            if pa is not None and pa != -500.0:
                pa_vals.append(pa)

            # 3) 温度：gettemp 为 °F；getambienttemp 为 °F×100（需先除以 100）
            mcu_f = to_float_or_none(row.get("mcu_temp_F_raw"))
            if mcu_f is not None:
                mcu_f_vals.append(mcu_f)

            amb_raw = to_float_or_none(row.get("ambient_temp_F_x100_raw"))
            if amb_raw is not None:
                amb_f = amb_raw / 100.0
                amb_c = (amb_f - 32.0) * 5.0 / 9.0
                amb_f_vals.append(amb_f)
                amb_c_vals.append(amb_c)

    # 汇总统计结果
    s_lux = calc_stats(lux_vals)
    s_fc = calc_stats(fc_vals)
    s_ma = calc_stats(ma_vals)
    s_pa = calc_stats(pa_vals)
    s_mcu_f = calc_stats(mcu_f_vals)
    s_amb_f = calc_stats(amb_f_vals)
    s_amb_c = calc_stats(amb_c_vals)

    start_time = timestamps[0] if timestamps else "无"
    end_time = timestamps[-1] if timestamps else "无"

    def format_block(title: str, unit: str, stats: dict | None, sci: bool = False) -> list[str]:
        """把某一项指标的均值、最小值、最大值拼成几行文字。"""
        if stats is None:
            return [f"  [{title}] ({unit}): 无有效数据"]
        return [
            f"  [{title}] ({unit}) | 有效点数: {stats['count']}/{total_rows}",
            f"    均值(Mean) : {fmt_num(stats['mean'], sci=sci)} {unit}",
            f"    最小值(Min)  : {fmt_num(stats['min'], sci=sci)} {unit}",
            f"    最大值(Max)  : {fmt_num(stats['max'], sci=sci)} {unit}",
        ]

    lines: list[str] = [
        "=" * 68,
        "ILT5000 历史日志统计分析报告",
        "=" * 68,
        f"日志文件   : {csv_path}",
        f"总记录行数 : {total_rows}",
        f"时间范围   : {start_time}  -->  {end_time}",
        "-" * 68,
        "一、光照度统计 (Illuminance)",
    ]
    lines.extend(format_block("光照度 lux", "lux", s_lux, sci=False))
    lines.extend(format_block("光照度 fc (lm/ft²)", "fc", s_fc, sci=True))

    lines.append("-" * 68)
    lines.append("二、探测器电流统计 (Current)")
    lines.extend(format_block("电流 mA", "mA", s_ma, sci=True))
    lines.extend(format_block("电流原始值 pA", "pA", s_pa, sci=True))

    lines.append("-" * 68)
    lines.append("三、温度统计 (Temperature)")
    lines.extend(format_block("MCU 温度", "°F", s_mcu_f, sci=False))
    if CONVERT_AMBIENT_TEMP_TO_C:
        lines.extend(format_block("环境温度", "°C", s_amb_c, sci=False))
    lines.extend(format_block("环境温度", "°F", s_amb_f, sci=False))
    lines.append("=" * 68)

    return "\n".join(lines)


def main() -> None:
    base_dir = os.path.dirname(os.path.abspath(__file__))

    # 支持在命令行直接传文件路径，例如：python3 analyze_ilt5000_log.py xxx.csv
    if len(sys.argv) > 1:
        csv_path = sys.argv[1]
    elif TARGET_CSV.strip():
        csv_path = TARGET_CSV.strip() if os.path.isabs(TARGET_CSV.strip()) else os.path.join(base_dir, TARGET_CSV.strip())
    else:
        csv_path = find_latest_csv(base_dir)

    if not os.path.exists(csv_path):
        print(f"找不到文件: {csv_path}")
        sys.exit(1)

    report = analyze_csv(csv_path)
    print(report)

    # 自动把统计报告存成同名的 *_summary.txt，方便日后存档或发给同事
    root, _ = os.path.splitext(csv_path)
    summary_path = f"{root}_summary.txt"
    with open(summary_path, mode="w", encoding="utf-8") as rf:
        rf.write(report + "\n")
    print(f"\n统计报告已保存至: {summary_path}")


if __name__ == "__main__":
    main()