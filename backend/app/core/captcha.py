"""图形验证码（登录失败后启用）。

设计要点
- **零依赖**：不引入 Pillow / captcha 库，直接用 SVG 手绘字形路径。
  内网离线部署无法保证 Pillow 的字体文件，SVG 由浏览器渲染，字体与平台无关。
- **不落库**：验证码为短时凭证，存 `app.core.cache`（Redis 优先，自动降级进程内 TTL）。
  只存 answer 的 sha256，不存明文。
- **失错即换**：一次性消费，校验后无论成败都删除，避免重放。
- **触发口径**：同一用户名登录失败累计 >= CAPTCHA_TRIGGER_FAILS 次后，登录请求必须带验证码。
  以用户名维度计数（与 `LOGIN_FAIL_KEY` 同窗口），前端拿到 `need_captcha` 后再拉图。
"""
from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass

from app.core.cache import delete, get_json, set_json
from app.core.config import settings

CAPTCHA_KEY = "captcha:{captcha_id}"

# 去掉易混淆字符 0/O/1/I/l
_CHARS = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"

# 5x7 点阵字形（1 = 实心）。手绘点阵比矢量字体更稳，无字体依赖。
_GLYPHS: dict[str, tuple[str, ...]] = {
    "2": ("01110", "10001", "00001", "00010", "00100", "01000", "11111"),
    "3": ("11111", "00010", "00100", "00010", "00001", "10001", "01110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("00110", "01000", "10000", "11110", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00010", "01100"),
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "B": ("11110", "10001", "10001", "11110", "10001", "10001", "11110"),
    "C": ("01110", "10001", "10000", "10000", "10000", "10001", "01110"),
    "D": ("11100", "10010", "10001", "10001", "10001", "10010", "11100"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "F": ("11111", "10000", "10000", "11110", "10000", "10000", "10000"),
    "G": ("01110", "10001", "10000", "10111", "10001", "10001", "01111"),
    "H": ("10001", "10001", "10001", "11111", "10001", "10001", "10001"),
    "J": ("00111", "00010", "00010", "00010", "00010", "10010", "01100"),
    "K": ("10001", "10010", "10100", "11000", "10100", "10010", "10001"),
    "L": ("10000", "10000", "10000", "10000", "10000", "10000", "11111"),
    "M": ("10001", "11011", "10101", "10101", "10001", "10001", "10001"),
    "N": ("10001", "11001", "10101", "10011", "10001", "10001", "10001"),
    "P": ("11110", "10001", "10001", "11110", "10000", "10000", "10000"),
    "Q": ("01110", "10001", "10001", "10001", "10101", "10010", "01101"),
    "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "S": ("01111", "10000", "10000", "01110", "00001", "00001", "11110"),
    "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
    "U": ("10001", "10001", "10001", "10001", "10001", "10001", "01110"),
    "V": ("10001", "10001", "10001", "10001", "10001", "01010", "00100"),
    "W": ("10001", "10001", "10001", "10101", "10101", "11011", "10001"),
    "X": ("10001", "10001", "01010", "00100", "01010", "10001", "10001"),
    "Y": ("10001", "10001", "01010", "00100", "00100", "00100", "00100"),
    "Z": ("11111", "00001", "00010", "00100", "01000", "10000", "11111"),
}

WIDTH, HEIGHT = 120, 40
CELL = 5  # 单点像素尺寸
_PALETTE = ("#2F6BFF", "#1A3FAE", "#0F7B6C", "#7A3FAE", "#B4610A")


@dataclass(frozen=True)
class Captcha:
    captcha_id: str
    answer: str
    svg: str


def _digest(answer: str) -> str:
    return hashlib.sha256(answer.upper().encode("utf-8")).hexdigest()


def _rand_color() -> str:
    return secrets.choice(_PALETTE)


def _render_svg(text: str) -> str:
    """把字符点阵渲染成带轻微倾斜/错位/噪点的 SVG。"""
    rng = secrets.SystemRandom()
    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" '
        f'viewBox="0 0 {WIDTH} {HEIGHT}" role="img" aria-label="captcha">',
        f'<rect width="{WIDTH}" height="{HEIGHT}" fill="#F5F7FA"/>',
    ]
    # 干扰线
    for _ in range(3):
        parts.append(
            f'<line x1="{rng.randint(0, WIDTH)}" y1="{rng.randint(0, HEIGHT)}" '
            f'x2="{rng.randint(0, WIDTH)}" y2="{rng.randint(0, HEIGHT)}" '
            f'stroke="{_rand_color()}" stroke-opacity="0.28" stroke-width="1"/>'
        )

    glyph_w = 5 * CELL
    slot = (WIDTH - 16) / len(text)
    for idx, ch in enumerate(text):
        rows = _GLYPHS.get(ch.upper())
        if rows is None:
            continue
        color = _rand_color()
        x0 = 8 + idx * slot + (slot - glyph_w) / 2 + rng.uniform(-1.5, 1.5)
        y0 = (HEIGHT - 7 * CELL) / 2 + rng.uniform(-2.5, 2.5)
        angle = rng.uniform(-14, 14)
        cx, cy = x0 + glyph_w / 2, y0 + 3.5 * CELL
        parts.append(f'<g transform="rotate({angle:.1f} {cx:.1f} {cy:.1f})" fill="{color}">')
        for ry, row in enumerate(rows):
            run_start = None
            for rx, bit in enumerate(row + "0"):
                if bit == "1" and run_start is None:
                    run_start = rx
                elif bit != "1" and run_start is not None:
                    parts.append(
                        f'<rect x="{x0 + run_start * CELL:.1f}" y="{y0 + ry * CELL:.1f}" '
                        f'width="{(rx - run_start) * CELL}" height="{CELL}"/>'
                    )
                    run_start = None
        parts.append("</g>")

    # 噪点
    for _ in range(18):
        parts.append(
            f'<circle cx="{rng.randint(0, WIDTH)}" cy="{rng.randint(0, HEIGHT)}" '
            f'r="{rng.choice((1, 1, 2))}" fill="{_rand_color()}" fill-opacity="0.35"/>'
        )
    parts.append("</svg>")
    return "".join(parts)


def issue(length: int = 4) -> Captcha:
    """生成验证码并存缓存（只存 sha256），返回可直接作为 img src 的 SVG。"""
    answer = "".join(secrets.choice(_CHARS) for _ in range(length))
    captcha_id = secrets.token_urlsafe(16)
    set_json(CAPTCHA_KEY.format(captcha_id=captcha_id), {"digest": _digest(answer)}, settings.CAPTCHA_TTL_SECONDS)
    return Captcha(captcha_id=captcha_id, answer=answer, svg=_render_svg(answer))


def to_data_uri(svg: str) -> str:
    """SVG 内联为 data URI，避免额外一次鉴权请求（登录前无 token）。"""
    from urllib.parse import quote

    return "data:image/svg+xml;charset=utf-8," + quote(svg, safe="")


def consume(captcha_id: str | None, answer: str | None) -> bool:
    """校验并消费验证码。无论成败都删除，防止同一图片重复试错。"""
    return consume_reason(captcha_id, answer) is None


def consume_reason(captcha_id: str | None, answer: str | None) -> str | None:
    """校验并消费验证码，返回失败原因（供上层给出准确提示）。

    返回 `None` 表示校验通过；否则返回下列之一：
    - `MISSING`：请求没带 captcha_id（前端旧图被刷新/提交空表单）；
    - `EXPIRED`：缓存里已经没有这条记录（超过 CAPTCHA_TTL_SECONDS，或已被消费过）；
    - `MISMATCH`：记录还在但答案填错。

    区分 `EXPIRED` 与 `MISMATCH` 很重要：两者都曾统一报"验证码错误或已过期"，
    用户填错时会误以为图片过期，反复刷新图片而找不到真正原因。
    无论成败都删除，防止同一张图重复试错。
    """
    if not captcha_id:
        return "MISSING"
    key = CAPTCHA_KEY.format(captcha_id=captcha_id)
    stored = get_json(key)
    delete(key)
    if not stored:
        return "EXPIRED"
    if not answer:
        return "MISMATCH"
    ok = secrets.compare_digest(str(stored.get("digest") or ""), _digest(answer.strip()))
    return None if ok else "MISMATCH"


