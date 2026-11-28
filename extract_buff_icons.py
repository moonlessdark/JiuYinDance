#!/usr/bin/env python3
"""从游戏截图中自动提取右上角的 BUFF 图标。

直接在 PyCharm / IDEA 里点运行即可，不需要命令行参数：
1. 在下面【运行配置】里填写要处理的图片路径（单张图片或整个目录）；
2. 如果 INPUT_PATH 留空，运行时会弹出文件选择框；
3. 运行结束后到 OUTPUT_DIR 查看裁剪好的图标。

检测原理：
1. 右上角 BUFF 栏的图标尺寸固定（内容区 32x32），不会随截图分辨率变化；
   横向间距 40 px、纵向间距 56 px，整体以“内容区右边界距画面右侧 215 px、
   顶部距画面顶部 20 px”的方式贴在屏幕右上角。
2. 因此不需要按分辨率做缩放，只需要从右上角按固定网格逐格判断“这一格有没有图标”。
3. 每个格子的判断依据：图标外框是一条完整的方形边线，四条边在固定偏移处都有
   稳定的梯度。取四条边中“最弱的一条”的梯度分位数作为该格得分，背景纹理通常
   只有一两个方向有强边线，因此得分会明显偏低。
"""

from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np

# ============================ 运行配置 ============================

# 输出根目录，每个图片会在下面单独建一个同名文件夹
OUTPUT_DIR = Path("extracted_buffs")

# 是否连图标外围 3px 边框一起裁剪（False 则只裁 32x32 内容区）
WITH_FRAME = False

# 单格图标判定阈值：常规背景用 22；背景是火焰/岩石等强纹理时调高，
# 例如 26~30。调得越高越严格，可能漏掉淡出/闪烁的图标。
THRESHOLD = 22.0

# 最多扫描几行 BUFF（游戏内最多 4 行）
MAX_ROWS = 4

# 网格整体偏移微调 (dx, dy)，个别截图整体偏移 1~2 px 时使用
GRID_OFFSET = (0, 0)

# 是否额外输出 annotated.png（标注图）和 contact_sheet.png（联系表）
DEBUG = True
# =================================================================

# ----------------------------- 固定网格参数 -----------------------------
# 图标内容区尺寸（不含外框），与 Resorces/buff 下的 32x32 模板一致
CONTENT_SIZE = 32
# 横向相邻图标的内容区左边界间距
PITCH_X = 40
# 纵向相邻行的内容区上边界间距
PITCH_Y = 56
# 最右侧图标的内容区左边界 = 画面宽度 - RIGHT_MARGIN
RIGHT_MARGIN = 247
# 第一行图标的内容区上边界
TOP_MARGIN = 20
# 一行最多按 10 个格位扫描（实测一行最多 9 个图标）
MAX_COLS = 10
# 裁剪时外框额外保留的像素（WITH_FRAME 使用）
FRAME_MARGIN = 3
# 中间缺一格淡出图标时，允许用“相邻格仍是图标”来桥接的最低比例
BRIDGE_RATIO = 0.78


def _line_score(grad_x: np.ndarray, grad_y: np.ndarray, kind: str, base: int, start: int) -> float:
    """计算某一条边的“最弱位置”梯度得分。

    参数：
        grad_x / grad_y: 全图 x / y 方向 Sobel 绝对值
        kind: 't' 上边, 'b' 下边, 'l' 左边, 'r' 右边
        base: 边线所在的基准坐标（内容区边界）
        start: 边线起点的另一轴坐标
    返回：
        在 ±4 px 范围内尝试不同边线偏移，取 32 个采样点梯度的 25 分位数，
        再取所有偏移中的最大值。取分位数而不是均值，是为了忽略图标细节
        在边线上的个别干扰点；取最小值而不是均值，是为了要求四条边都存在。
    """
    best = 0.0
    if kind in ("t", "b"):
        # 水平边：沿 x 方向采样，梯度取 y 方向
        for offset in range(-4, 1) if kind == "t" else range(0, 5):
            row = base + offset
            values = np.abs(grad_y[row, start : start + CONTENT_SIZE])
            best = max(best, float(np.percentile(values, 25)))
    else:
        # 垂直边：沿 y 方向采样，梯度取 x 方向
        for offset in range(-4, 1) if kind == "l" else range(0, 5):
            col = base + offset
            values = np.abs(grad_x[start : start + CONTENT_SIZE, col])
            best = max(best, float(np.percentile(values, 25)))
    return best


def cell_score(grad_x: np.ndarray, grad_y: np.ndarray, x: int, y: int) -> float:
    """计算一个 32x32 格位是 BUFF 图标的置信度。"""
    top = _line_score(grad_x, grad_y, "t", y, x)
    bottom = _line_score(grad_x, grad_y, "b", y + CONTENT_SIZE, x)
    left = _line_score(grad_x, grad_y, "l", x, y)
    right = _line_score(grad_x, grad_y, "r", x + CONTENT_SIZE, y)
    return min(top, bottom, left, right)


def prepare_gradients(image: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """把截图转灰度并计算 Sobel 梯度绝对值。"""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    grad_x = np.abs(cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3))
    grad_y = np.abs(cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3))
    return grad_x, grad_y


def detect_icons(
    image: np.ndarray, threshold: float, max_rows: int, offset: tuple[int, int] = (0, 0)
) -> list[list[tuple[int, int, int, int, float]]]:
    """检测所有 BUFF 图标。

    参数：
        image: BGR 截图
        threshold: 单格图标判定阈值
        max_rows: 最多扫描的行数
        offset: 手动微调网格的 (dx, dy)，默认 (0, 0)
    返回：按行分组的列表，每行内按“从右到左”的顺序存放
          (行号, 列号, 内容区左上角 x, 内容区左上角 y, 得分)
    说明：列号 0 表示最右侧，方便和游戏内“新 BUFF 从右往左排”对应。
    """
    height, width = image.shape[:2]
    grad_x, grad_y = prepare_gradients(image)
    base_x = width - RIGHT_MARGIN + offset[0]
    base_y = TOP_MARGIN + offset[1]

    rows: list[list[tuple[int, int, int, int, float]]] = []
    for row in range(max_rows):
        y = base_y + row * PITCH_Y
        if y < 0 or y + CONTENT_SIZE >= height:
            break

        scores = []
        for col in range(MAX_COLS):
            x = base_x - col * PITCH_X
            if x < 0 or x + CONTENT_SIZE >= width:
                scores.append(-1.0)
                continue
            scores.append(cell_score(grad_x, grad_y, x, y))

        # 从最右格开始，向右对齐地连续收集图标；
        # 允许在“左右相邻格都是图标”的情况下跨过中间一格淡出/闪烁的图标。
        row_icons: list[tuple[int, int, int, int, float]] = []
        for col, score in enumerate(scores):
            if score <= 0:
                break
            if score >= threshold:
                row_icons.append((row, col, base_x - col * PITCH_X, y, score))
                continue
            if col == 0:
                break
            # 桥接条件：上一格是图标、下一格也是图标、当前格得分不算太低
            prev_ok = scores[col - 1] >= threshold
            next_ok = col + 1 < len(scores) and scores[col + 1] >= threshold
            if prev_ok and next_ok and score >= threshold * BRIDGE_RATIO:
                row_icons.append((row, col, base_x - col * PITCH_X, y, score))
                continue
            break

        if not row_icons:
            # BUFF 栏是从上往下连续排布的，出现空行后不再有下一行
            break
        rows.append(row_icons)
    return rows


def save_annotated(
    image: np.ndarray,
    rows: list[list[tuple[int, int, int, int, float]]],
    output_path: Path,
) -> None:
    """保存带网格标注的调试图，方便人工核对检测结果。"""
    canvas = image.copy()
    for row_icons in rows:
        for row, col, x, y, score in row_icons:
            cv2.rectangle(
                canvas,
                (x - FRAME_MARGIN, y - FRAME_MARGIN),
                (x + CONTENT_SIZE + FRAME_MARGIN - 1, y + CONTENT_SIZE + FRAME_MARGIN - 1),
                (0, 255, 0),
                1,
            )
            cv2.putText(
                canvas,
                f"{score:.0f}",
                (x, max(y - FRAME_MARGIN - 3, 10)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.35,
                (0, 255, 255),
                1,
                cv2.LINE_AA,
            )
    cv2.imwrite(str(output_path), canvas)


def save_contact_sheet(icons: list[np.ndarray], output_path: Path) -> None:
    """把所有提取到的图标拼成一张联系表，方便快速预览。"""
    if not icons:
        return
    gap = 6
    cell = CONTENT_SIZE + FRAME_MARGIN * 2
    columns = min(10, len(icons))
    rows = (len(icons) + columns - 1) // columns
    canvas = np.full(
        (rows * (cell + gap) + gap, columns * (cell + gap) + gap, 3),
        30,
        dtype=np.uint8,
    )
    for index, icon in enumerate(icons):
        row = index // columns
        col = index % columns
        top = gap + row * (cell + gap)
        left = gap + col * (cell + gap)
        canvas[top : top + icon.shape[0], left : left + icon.shape[1]] = icon
    # 放大 3 倍，方便查看细节
    canvas = cv2.resize(canvas, None, fx=3, fy=3, interpolation=cv2.INTER_NEAREST)
    cv2.imwrite(str(output_path), canvas)


def extract_from_image(image_path: Path, output_dir: Path) -> int:
    """处理单张图片，返回提取到的图标数量。"""
    image = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    if image is None:
        print(f"[跳过] 无法读取图片：{image_path}")
        return 0

    rows = detect_icons(image, THRESHOLD, MAX_ROWS, GRID_OFFSET)
    image_output = output_dir / image_path.stem
    image_output.mkdir(parents=True, exist_ok=True)

    # 同一行内按“从左到右”的阅读顺序命名，方便人工查看
    icons: list[np.ndarray] = []
    for row_icons in rows:
        ordered = sorted(row_icons, key=lambda item: item[1], reverse=True)
        for reading_col, (row, col, x, y, score) in enumerate(ordered):
            if WITH_FRAME:
                left = x - FRAME_MARGIN
                top = y - FRAME_MARGIN
                size = CONTENT_SIZE + FRAME_MARGIN * 2
            else:
                left = x
                top = y
                size = CONTENT_SIZE
            crop = image[top : top + size, left : left + size].copy()
            icons.append(crop)
            filename = f"r{row + 1}_c{reading_col + 1}.png"
            cv2.imwrite(str(image_output / filename), crop)

    if DEBUG:
        save_annotated(image, rows, image_output / "annotated.png")
        save_contact_sheet(icons, image_output / "contact_sheet.png")

    counts = [len(row) for row in rows]
    print(f"[完成] {image_path.name}：共 {len(icons)} 个图标，每行 {counts} -> {image_output}")
    return len(icons)


def collect_images(target: Path) -> list[Path]:
    """把输入路径展开成图片列表。"""
    if target.is_file():
        return [target]
    if target.is_dir():
        suffixes = {".png", ".jpg", ".jpeg", ".bmp"}
        return sorted(
            path for path in target.iterdir() if path.is_file() and path.suffix.lower() in suffixes
        )
    print(f"[错误] 路径不存在：{target}")
    return []


def choose_input_path() -> Path | None:
    """INPUT_PATH 为空时，弹窗让用户选择图片或目录。"""
    try:
        import tkinter as tk
        from tkinter import filedialog
    except ImportError:
        print("[错误] 当前 Python 环境没有 tkinter，无法弹出文件选择框。")
        print("       请直接在脚本顶部的 INPUT_PATH 填写图片/目录路径后重新运行。")
        return None

    root = tk.Tk()
    root.withdraw()
    selected = filedialog.askopenfilename(
        title="选择一张游戏截图（取消则改为选择目录）",
        filetypes=[("图片文件", "*.png *.jpg *.jpeg *.bmp"), ("所有文件", "*.*")],
    )
    if selected:
        root.destroy()
        return Path(selected)
    # 没选图片时，再问一次是否选择整个目录
    selected_dir = filedialog.askdirectory(title="或者选择一个包含多张截图的目录")
    root.destroy()
    return Path(selected_dir) if selected_dir else None


def main() -> int:
    target = INPUT_PATH
    if target is None:
        target = choose_input_path()
    if target is None:
        print("[提示] 未选择图片，程序结束。可在脚本顶部 INPUT_PATH 直接填写路径。")
        return 0

    images = collect_images(target)
    if not images:
        print(f"[错误] 没有找到可处理的图片：{target}")
        return 1

    print(f"[开始] 待处理图片 {len(images)} 张，输出目录：{OUTPUT_DIR.resolve()}")
    total = 0
    for image_path in images:
        total += extract_from_image(image_path, OUTPUT_DIR)

    print(f"[汇总] 共处理 {len(images)} 张图片，提取 {total} 个 BUFF 图标。")
    return 0


if __name__ == "__main__":
    # 要处理的图片路径：可以写单张图片，也可以写整个目录。
    # 例如：Path("Resorces/20_54") 或 Path("Resorces/20_54/20_54_36.png")
    # 留空（None）则运行时会弹出文件选择框。
    INPUT_PATH: Path | None = Path("Resources/21_32_57.png")

    sys.exit(main())
