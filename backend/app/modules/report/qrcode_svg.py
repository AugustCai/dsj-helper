"""纯 Python 二维码（QR Code Model 2）生成器 → SVG（**无第三方依赖**）。

## 为什么自己写

生产/离线环境没有 `qrcode` / `segno` / `Pillow` 等依赖，也不能联网安装；而周报二维码
只需要把**纯文本全文**编成 QR 并渲染成 SVG，所以这里实现 byte 模式 + 自动选版本（1~40）
+ 自动选掩码，输出可直接内联的 SVG。

## 口径

- 纠错等级默认 **L**（最高容量，版本 40 可放 2953 字节 UTF-8）；调用方可显式传入 M/Q/H；
- UTF-8 字节模式（链接是纯 ASCII，等价普通 byte 模式；中文内容也能编码）；
- 版本按数据长度自动选择（放不下时抛 `ValueError`，由调用方给出友好提示）；
- 掩码按 ISO/IEC 18004 的 4 条罚分规则选最优。

算法结构参照 ISO/IEC 18004（与 Nayuki qrcodegen 参考实现同构），无外部状态。
"""
from __future__ import annotations

from typing import Iterable

# 纠错等级 → 格式信息里的 2bit 编码（L=01 / M=00 / Q=11 / H=10）
_FORMAT_BITS = {"L": 1, "M": 0, "Q": 3, "H": 2}

# 每块纠错码字数（下标 = 版本号，0 占位）
_ECC_CODEWORDS_PER_BLOCK = {
    "L": (-1, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18, 20, 24, 26, 30, 22, 24, 28, 30, 28, 28, 28, 28, 30, 30, 26, 28, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30),
    "M": (-1, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26, 30, 22, 22, 24, 24, 28, 28, 26, 26, 26, 26, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28),
    "Q": (-1, 13, 22, 18, 26, 18, 24, 18, 22, 20, 24, 28, 26, 24, 20, 30, 24, 28, 28, 26, 30, 28, 30, 30, 30, 30, 28, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30),
    "H": (-1, 17, 28, 22, 16, 22, 28, 26, 26, 24, 28, 24, 28, 22, 24, 24, 30, 28, 28, 26, 28, 30, 24, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30, 30),
}

# 纠错分块数（下标 = 版本号，0 占位）
_NUM_ECC_BLOCKS = {
    "L": (-1, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4, 4, 4, 4, 4, 6, 6, 6, 6, 7, 8, 8, 9, 9, 10, 12, 12, 12, 13, 14, 15, 16, 17, 18, 19, 19, 20, 21, 22, 24, 25),
    "M": (-1, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 8, 9, 9, 10, 10, 11, 13, 14, 16, 17, 17, 18, 20, 21, 23, 25, 26, 28, 29, 31, 33, 35, 37, 38, 40, 43, 45, 47, 49),
    "Q": (-1, 1, 1, 2, 2, 4, 4, 6, 6, 8, 8, 8, 10, 12, 16, 12, 17, 16, 18, 21, 20, 23, 23, 25, 27, 29, 34, 34, 35, 38, 40, 43, 45, 48, 51, 53, 56, 59, 62, 65, 68),
    "H": (-1, 1, 1, 2, 4, 4, 4, 5, 6, 8, 8, 11, 11, 16, 16, 18, 16, 19, 21, 25, 25, 25, 34, 30, 32, 35, 37, 40, 42, 45, 48, 51, 54, 57, 60, 63, 66, 70, 74, 77, 81),
}

_PENALTY_N1 = 3
_PENALTY_N2 = 3
_PENALTY_N3 = 40
_PENALTY_N4 = 10


# ====================================================================== 工具
def _get_bit(x: int, i: int) -> bool:
    return ((x >> i) & 1) != 0


def _num_raw_data_modules(ver: int) -> int:
    """该版本可放数据的模块数（不含功能图形）。"""
    result = (16 * ver + 128) * ver + 64
    if ver >= 2:
        numalign = ver // 7 + 2
        result -= (25 * numalign - 10) * numalign - 55
        if ver >= 7:
            result -= 36
    return result


def _num_data_codewords(ver: int, ecl: str) -> int:
    return _num_raw_data_modules(ver) // 8 - _ECC_CODEWORDS_PER_BLOCK[ecl][ver] * _NUM_ECC_BLOCKS[ecl][ver]


# ====================================================================== Reed-Solomon（GF(256)/0x11D）
def _gf_mul(x: int, y: int) -> int:
    z = 0
    for i in range(7, -1, -1):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree: int) -> list[int]:
    """生成多项式（最高次项系数 1 省略，按高→低存）。"""
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _gf_mul(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _gf_mul(root, 0x02)
    return result


def _rs_remainder(data: Iterable[int], divisor: list[int]) -> list[int]:
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= _gf_mul(coef, factor)
    return result


# ====================================================================== 编码
def _encode_data(text: str, ecl: str) -> tuple[int, list[int]]:
    """选版本 + byte 模式编码 + 补齐数据码字。返回 `(version, data_codewords)`。"""
    data = text.encode("utf-8")
    version = None
    for v in range(1, 41):
        # 模式指示符 4bit + 字符计数（1~9 版 8bit，10~40 版 16bit）
        capacity_bits = _num_data_codewords(v, ecl) * 8
        needed_bits = 4 + (8 if v <= 9 else 16) + len(data) * 8
        if needed_bits <= capacity_bits:
            version = v
            break
    if version is None:
        raise ValueError("内容过长，无法生成二维码")

    bits: list[int] = []

    def append_bits(val: int, length: int) -> None:
        for i in range(length - 1, -1, -1):
            bits.append((val >> i) & 1)

    append_bits(0x4, 4)  # byte 模式
    append_bits(len(data), 8 if version <= 9 else 16)
    for b in data:
        append_bits(b, 8)

    capacity_bits = _num_data_codewords(version, ecl) * 8
    # 终止符（最多 4 个 0）+ 补到字节边界
    append_bits(0, min(4, capacity_bits - len(bits)))
    append_bits(0, (-len(bits)) % 8)
    # 交替填充字节 0xEC / 0x11
    pad = 0xEC
    while len(bits) < capacity_bits:
        append_bits(pad, 8)
        pad ^= 0xEC ^ 0x11

    codewords = []
    for i in range(0, len(bits), 8):
        byte = 0
        for b in bits[i : i + 8]:
            byte = (byte << 1) | b
        codewords.append(byte)
    return version, codewords


def _add_ecc_and_interleave(data: list[int], version: int, ecl: str) -> list[int]:
    numblocks = _NUM_ECC_BLOCKS[ecl][version]
    blockecclen = _ECC_CODEWORDS_PER_BLOCK[ecl][version]
    rawcodewords = _num_raw_data_modules(version) // 8
    numshortblocks = numblocks - rawcodewords % numblocks
    shortblocklen = rawcodewords // numblocks

    divisor = _rs_divisor(blockecclen)
    blocks: list[list[int]] = []
    k = 0
    for i in range(numblocks):
        datlen = shortblocklen - blockecclen + (0 if i < numshortblocks else 1)
        dat = list(data[k : k + datlen])
        k += datlen
        ecc = _rs_remainder(dat, divisor)
        if i < numshortblocks:
            dat.append(0)  # 短块占位，交错时跳过
        blocks.append(dat + ecc)

    result: list[int] = []
    for i in range(len(blocks[0])):
        for j in range(numblocks):
            if i != shortblocklen - blockecclen or j >= numshortblocks:
                result.append(blocks[j][i])
    return result


# ====================================================================== 矩阵
class QrCode:
    """二维码矩阵（`modules[y][x]` 为 True = 黑点）。"""

    def __init__(self, version: int, ecl: str, codewords: list[int], mask: int) -> None:
        self.version = version
        self.ecl = ecl
        self.size = version * 4 + 17
        self.modules = [[False] * self.size for _ in range(self.size)]
        self.is_function = [[False] * self.size for _ in range(self.size)]
        self._draw_function_patterns()
        self._draw_codewords(codewords)
        self._apply_mask(mask)
        self._draw_format_bits(mask)

    def _set_function_module(self, x: int, y: int, isdark: bool) -> None:
        self.modules[y][x] = isdark
        self.is_function[y][x] = True

    def _draw_function_patterns(self) -> None:
        # 定时图形（第 6 行 / 第 6 列）
        for i in range(self.size):
            self._set_function_module(6, i, i % 3 == 0)
            self._set_function_module(i, 6, i % 3 == 0)
        # 三个定位图形（会覆盖部分定时图形）
        self._draw_finder_pattern(3, 3)
        self._draw_finder_pattern(self.size - 4, 3)
        self._draw_finder_pattern(3, self.size - 4)
        # 校正图形
        pos = self._alignment_positions()
        n = len(pos)
        for i in range(n):
            for j in range(n):
                if (i, j) in ((0, 0), (0, n - 1), (n - 1, 0)):
                    continue
                self._draw_alignment_pattern(pos[i], pos[j])
        # 先占位格式信息（真实掩码在构造末尾画）
        self._draw_format_bits(0)
        self._draw_version()

    def _draw_finder_pattern(self, x: int, y: int) -> None:
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                xx, yy = x + dx, y + dy
                if 0 <= xx < self.size and 0 <= yy < self.size:
                    self._set_function_module(xx, yy, max(abs(dx), abs(dy)) not in (2, 4))

    def _draw_alignment_pattern(self, x: int, y: int) -> None:
        for dy in range(-2, 3):
            for dx in range(-2, 3):
                self._set_function_module(x + dx, y + dy, max(abs(dx), abs(dy)) != 1)

    def _alignment_positions(self) -> list[int]:
        if self.version == 1:
            return []
        numalign = self.version // 7 + 2
        step = 26 if self.version == 32 else (self.version * 4 + numalign * 2 + 1) // (numalign * 2 - 2) * 2
        result = [6]
        pos = self.size - 7
        for _ in range(numalign - 1):
            result.insert(1, pos)
            pos -= step
        return result

    def _draw_format_bits(self, mask: int) -> None:
        data = _FORMAT_BITS[self.ecl] << 3 | mask
        rem = data
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = (data << 10 | rem) ^ 0x5412
        # 第一份（左上角）
        for i in range(0, 6):
            self._set_function_module(8, i, _get_bit(bits, i))
        self._set_function_module(8, 7, _get_bit(bits, 6))
        self._set_function_module(8, 8, _get_bit(bits, 7))
        self._set_function_module(7, 8, _get_bit(bits, 8))
        for i in range(9, 15):
            self._set_function_module(14 - i, 8, _get_bit(bits, i))
        # 第二份（右上 + 左下）
        for i in range(0, 8):
            self._set_function_module(self.size - 1 - i, 8, _get_bit(bits, i))
        for i in range(8, 15):
            self._set_function_module(8, self.size - 15 + i, _get_bit(bits, i))
        self._set_function_module(8, self.size - 8, True)  # 固定黑点

    def _draw_version(self) -> None:
        if self.version < 7:
            return
        rem = self.version
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        bits = self.version << 12 | rem
        for i in range(18):
            bit = _get_bit(bits, i)
            a = self.size - 11 + i % 3
            b = i // 3
            self._set_function_module(a, b, bit)
            self._set_function_module(b, a, bit)

    def _draw_codewords(self, data: list[int]) -> None:
        i = 0
        for right in range(self.size - 1, 0, -2):
            if right <= 6:
                right -= 1
            for vert in range(self.size):
                for j in range(2):
                    x = right - j
                    upward = ((right + 1) & 2) == 0
                    y = self.size - 1 - vert if upward else vert
                    if not self.is_function[y][x] and i < len(data) * 8:
                        self.modules[y][x] = _get_bit(data[i >> 3], 7 - (i & 7))
                        i += 1

    def _apply_mask(self, mask: int) -> None:
        for y in range(self.size):
            for x in range(self.size):
                if self.is_function[y][x]:
                    continue
                if mask == 0:
                    invert = (x + y) % 2 == 0
                elif mask == 1:
                    invert = y % 2 == 0
                elif mask == 2:
                    invert = x % 3 == 0
                elif mask == 3:
                    invert = (x + y) % 3 == 0
                elif mask == 4:
                    invert = (x // 3 + y // 2) % 2 == 0
                elif mask == 5:
                    invert = x * y % 2 + x * y % 3 == 0
                elif mask == 6:
                    invert = (x * y % 2 + x * y % 3) % 2 == 0
                else:
                    invert = ((x + y) % 2 + x * y % 3) % 2 == 0
                if invert:
                    self.modules[y][x] = not self.modules[y][x]

    # ------------------------------------------------------------ 罚分
    def penalty_score(self) -> int:
        result = 0
        size = self.size
        modules = self.modules

        for y in range(size):
            runcolor = False
            runx = 0
            runhistory = [0] * 7
            for x in range(size):
                if modules[y][x] == runcolor:
                    runx += 1
                    if runx == 5:
                        result += _PENALTY_N1
                    elif runx > 5:
                        result += 1
                else:
                    self._finder_penalty_add_history(runx, runhistory)
                    if not runcolor:
                        result += self._finder_penalty_count_patterns(runhistory) * _PENALTY_N3
                    runcolor = modules[y][x]
                    runx = 1
            result += self._finder_penalty_terminate_and_count(runcolor, runx, runhistory) * _PENALTY_N3

        for x in range(size):
            runcolor = False
            runy = 0
            runhistory = [0] * 7
            for y in range(size):
                if modules[y][x] == runcolor:
                    runy += 1
                    if runy == 5:
                        result += _PENALTY_N1
                    elif runy > 5:
                        result += 1
                else:
                    self._finder_penalty_add_history(runy, runhistory)
                    if not runcolor:
                        result += self._finder_penalty_count_patterns(runhistory) * _PENALTY_N3
                    runcolor = modules[y][x]
                    runy = 1
            result += self._finder_penalty_terminate_and_count(runcolor, runy, runhistory) * _PENALTY_N3

        for y in range(size - 1):
            for x in range(size - 1):
                if modules[y][x] == modules[y][x + 1] == modules[y + 1][x] == modules[y + 1][x + 1]:
                    result += _PENALTY_N2

        dark = sum(sum(1 for m in row if m) for row in modules)
        total = size * size
        k = (abs(dark * 20 - total * 10) + total - 1) // total - 1
        result += k * _PENALTY_N4
        return result

    def _finder_penalty_count_patterns(self, runhistory: list[int]) -> int:
        n = runhistory[1]
        core = n > 0 and runhistory[2] == n and runhistory[3] == n * 3 and runhistory[4] == n and runhistory[5] == n
        return (1 if (core and runhistory[0] >= n * 4 and runhistory[6] >= n) else 0) + (
            1 if (core and runhistory[6] >= n * 4 and runhistory[0] >= n) else 0
        )

    def _finder_penalty_terminate_and_count(self, currentcolor: bool, currentrunlength: int, runhistory: list[int]) -> int:
        if currentcolor:
            self._finder_penalty_add_history(currentrunlength, runhistory)
            currentrunlength = 0
        currentrunlength += self.size  # 末尾补浅色边框终止连段
        self._finder_penalty_add_history(currentrunlength, runhistory)
        return self._finder_penalty_count_patterns(runhistory)

    def _finder_penalty_add_history(self, currentrunlength: int, runhistory: list[int]) -> None:
        if runhistory[0] == 0:
            currentrunlength += self.size  # 开头补浅色边框
        runhistory[1:] = runhistory[:-1]
        runhistory[0] = currentrunlength


# ====================================================================== 入口
def capacity_bytes(ecl: str = "L") -> int:
    """版本 40 byte 模式最大可编码的 UTF-8 字节数（扣除 4bit 模式 + 16bit 长度头）。"""
    if ecl not in _FORMAT_BITS:
        raise ValueError(f"不支持的纠错等级：{ecl}")
    return _num_data_codewords(40, ecl) - 3


def encode(text: str, *, ecl: str = "M") -> QrCode:
    """把文本编码为二维码矩阵（自动选版本与掩码）。"""
    if ecl not in _FORMAT_BITS:
        raise ValueError(f"不支持的纠错等级：{ecl}")
    if not text:
        raise ValueError("二维码内容不能为空")
    version, data = _encode_data(text, ecl)
    codewords = _add_ecc_and_interleave(data, version, ecl)

    best: QrCode | None = None
    best_score = -1
    for mask in range(8):
        qr = QrCode(version, ecl, codewords, mask)
        score = qr.penalty_score()
        if best is None or score < best_score:
            best, best_score = qr, score
    assert best is not None
    return best


def to_svg(qr: QrCode, *, border: int = 4, scale: int = 8, dark: str = "#111827", light: str = "#ffffff") -> str:
    """矩阵 → 内联 SVG（四边留 `border` 个模块的静区）。"""
    size = qr.size
    dim = (size + border * 2) * scale
    parts: list[str] = []
    for y in range(size):
        row = qr.modules[y]
        for x in range(size):
            if row[x]:
                parts.append(f"M{(x + border) * scale},{(y + border) * scale}h{scale}v{scale}h-{scale}z")
    path = "".join(parts)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" width="{dim}" height="{dim}" '
        f'shape-rendering="crispEdges" role="img" aria-label="QR Code">'
        f'<rect width="100%" height="100%" fill="{light}"/>'
        f'<path d="{path}" fill="{dark}"/></svg>'
    )


def svg_for_text(text: str, *, ecl: str = "L", border: int = 4, scale: int = 8) -> str:
    """文本 → 二维码 SVG 字符串（最常用入口；默认 L 以容纳更长的周报正文）。"""
    return to_svg(encode(text, ecl=ecl), border=border, scale=scale)


__all__ = ["QrCode", "encode", "to_svg", "svg_for_text", "capacity_bytes"]
