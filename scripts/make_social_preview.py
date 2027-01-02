#!/usr/bin/env python3
"""Generate the 1280x640 GitHub social preview PNG for Baton Relay (v0.14.0+).

Reproduce the default image (assets/social-preview.png):
    python3 scripts/make_social_preview.py

Write to a custom output path:
    python3 scripts/make_social_preview.py /path/to/output.png
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import dataclass
import math
from pathlib import Path
import sys

from PIL import Image, ImageDraw, ImageFont

WIDTH = 1280
HEIGHT = 640
SCALE = 2

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_OUTPUT = REPO_ROOT / "assets" / "social-preview.png"

FONT_DIR = Path("/usr/share/fonts/truetype/dejavu")
FONT_BOLD_PATH = FONT_DIR / "DejaVuSans-Bold.ttf"
FONT_REGULAR_PATH = FONT_DIR / "DejaVuSans.ttf"
FONT_MONO_PATH = FONT_DIR / "DejaVuSansMono.ttf"
FONT_MONO_BOLD_PATH = FONT_DIR / "DejaVuSansMono-Bold.ttf"

# Rich GitHub/midnight slate palette.
BG_TOP: tuple[int, int, int] = (13, 19, 33)
BG_BOTTOM: tuple[int, int, int] = (10, 14, 21)
FRAME_BORDER: tuple[int, int, int] = (38, 48, 66)
ACCENT_BLUE: tuple[int, int, int] = (88, 166, 255)
ACCENT_CYAN: tuple[int, int, int] = (56, 189, 248)
ACCENT_GREEN: tuple[int, int, int] = (63, 185, 80)
ACCENT_AMBER: tuple[int, int, int] = (227, 179, 65)
ACCENT_VIOLET: tuple[int, int, int] = (188, 140, 255)
TITLE_COLOR: tuple[int, int, int] = (240, 246, 252)
SUBTITLE_COLOR: tuple[int, int, int] = (177, 186, 196)
MUTED_COLOR: tuple[int, int, int] = (139, 148, 158)
ARROW_COLOR: tuple[int, int, int] = (125, 133, 144)

BADGE_TEXT = "v0.14.0  ·  Claude Code Plugin  ·  Zero Dependencies"
TITLE_TEXT = "Baton Relay"
REPO_TEXT = "HSGunes/gemini-baton-for-claude-code"
SUBTITLE_TEXT = "Claude plans & verifies. Gemini implements, sees, listens & generates."
FOOTER_TEXT = "479 Tests   ·   Linux · macOS · Windows   ·   Auto 503 Retry   ·   95.5% Cache Hit"


@dataclass(frozen=True)
class NodeSpec:
    """Visual specification for one step in the flow diagram."""

    label: str
    font_kind: str
    base_width: int
    fill: tuple[int, int, int]
    outline: tuple[int, int, int]
    text_color: tuple[int, int, int]


FLOW_NODES: tuple[NodeSpec, ...] = (
    NodeSpec(
        label="Claude Code",
        font_kind="bold",
        base_width=216,
        fill=(22, 29, 43),
        outline=(72, 86, 112),
        text_color=(240, 246, 252),
    ),
    NodeSpec(
        label="baton · MCP",
        font_kind="mono_bold",
        base_width=210,
        fill=(18, 35, 58),
        outline=(56, 189, 248),
        text_color=(125, 211, 252),
    ),
    NodeSpec(
        label="agy CLI",
        font_kind="mono",
        base_width=156,
        fill=(22, 29, 43),
        outline=(72, 86, 112),
        text_color=(201, 209, 217),
    ),
    NodeSpec(
        label="Gemini + Nano Banana",
        font_kind="bold",
        base_width=318,
        fill=(26, 28, 48),
        outline=(139, 92, 246),
        text_color=(240, 246, 252),
    ),
)

FEATURE_PILLS: tuple[tuple[str, tuple[int, int, int]], ...] = (
    ("Two-Way MCP Q&A", ACCENT_CYAN),
    ("Git Worktrees & Verify", ACCENT_GREEN),
    ("Nano Banana A/B Compare", ACCENT_AMBER),
    ("Audio · Video · PDF", ACCENT_VIOLET),
)


def load_font(path: Path, size: int) -> ImageFont.FreeTypeFont:
    """Load a required TrueType font; raise a clear error instead of falling back."""
    if not path.is_file():
        raise FileNotFoundError(
            f"Required font file not found: {path}. "
            "Install DejaVu TrueType fonts (e.g. fonts-dejavu-core)."
        )
    try:
        return ImageFont.truetype(str(path), size=size)
    except OSError as exc:
        raise RuntimeError(f"Could not load TrueType font '{path}': {exc}") from exc


def fit_font(
    path: Path,
    text: str,
    max_width: int,
    start_size: int,
    min_size: int = 12,
) -> ImageFont.FreeTypeFont:
    """Load a TrueType font at the largest size <= start_size that fits max_width."""
    for size in range(start_size, min_size - 1, -1):
        font = load_font(path, size)
        left, _, right, _ = font.getbbox(text)
        if (right - left) <= max_width:
            return font
    raise ValueError(
        f"Text {text!r} does not fit within {max_width}px even at {min_size}px."
    )


def _make_background(width: int, height: int) -> Image.Image:
    """Create a dark slate gradient with subtle dual radial highlights and faint dot grid."""
    # Render glow at 1/4 res for fast smooth blending, then resize smoothly.
    gw, gh = max(width // 4, 1), max(height // 4, 1)
    top_r, top_g, top_b = BG_TOP
    bot_r, bot_g, bot_b = BG_BOTTOM
    buf = bytearray(gw * gh * 3)

    cx1, cy1, rx1, ry1 = gw * 0.35, gh * 0.14, gw * 0.48, gh * 0.52
    cx2, cy2, rx2, ry2 = gw * 0.78, gh * 0.62, gw * 0.40, gh * 0.48

    idx = 0
    for y in range(gh):
        ty = y / max(gh - 1, 1)
        br = top_r + (bot_r - top_r) * ty
        bg = top_g + (bot_g - top_g) * ty
        bb = top_b + (bot_b - top_b) * ty
        dy1 = (y - cy1) / ry1
        dy2 = (y - cy2) / ry2
        for x in range(gw):
            dx1 = (x - cx1) / rx1
            dx2 = (x - cx2) / rx2
            g1 = math.exp(-(dx1 * dx1 + dy1 * dy1) * 1.9)
            g2 = math.exp(-(dx2 * dx2 + dy2 * dy2) * 2.2)
            r = min(255, round(br + 14 * g1 + 16 * g2))
            g = min(255, round(bg + 34 * g1 + 12 * g2))
            b = min(255, round(bb + 58 * g1 + 38 * g2))
            buf[idx] = r
            buf[idx + 1] = g
            buf[idx + 2] = b
            idx += 3

    bg_img = Image.frombytes("RGB", (gw, gh), bytes(buf)).resize(
        (width, height), Image.Resampling.BICUBIC
    )
    draw = ImageDraw.Draw(bg_img)

    # Subtle architectural dot grid inside frame.
    step = 48 * SCALE
    margin = 64 * SCALE
    dot_r = max(1, SCALE)
    for y in range(margin, height - margin, step):
        for x in range(margin, width - margin, step):
            draw.ellipse(
                [x - dot_r, y - dot_r, x + dot_r, y + dot_r],
                fill=(28, 37, 54),
            )
    return bg_img


def _draw_centered_text(
    draw: ImageDraw.ImageDraw,
    center_x: float,
    center_y: float,
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: tuple[int, int, int],
) -> tuple[float, float, float, float]:
    """Draw text horizontally centered on center_x and cap-height centered on center_y."""
    left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
    _, cap_top, _, cap_bottom = draw.textbbox((0, 0), "H", font=font)
    x = center_x - (left + right) / 2
    y = center_y - (cap_top + cap_bottom) / 2
    draw.text((x, y), text, font=font, fill=fill)
    return (x + left, y + top, x + right, y + bottom)


def _draw_arrow(
    draw: ImageDraw.ImageDraw,
    start_x: float,
    end_x: float,
    center_y: float,
    scale: int,
    *,
    bidirectional: bool = False,
    color: tuple[int, int, int] = ARROW_COLOR,
) -> None:
    """Draw a crisp horizontal arrow (single or bidirectional)."""
    head_len = 10 * scale
    head_half_h = 6 * scale
    shaft_width = 3 * scale
    shaft_start_x = start_x + head_len - 2 * scale if bidirectional else start_x
    shaft_end_x = end_x - head_len + 2 * scale
    draw.line(
        [(shaft_start_x, center_y), (shaft_end_x, center_y)],
        fill=color,
        width=shaft_width,
    )
    draw.polygon(
        [
            (end_x, center_y),
            (end_x - head_len, center_y - head_half_h),
            (end_x - head_len, center_y + head_half_h),
        ],
        fill=color,
    )
    if bidirectional:
        draw.polygon(
            [
                (start_x, center_y),
                (start_x + head_len, center_y - head_half_h),
                (start_x + head_len, center_y + head_half_h),
            ],
            fill=color,
        )


def render_social_preview() -> Image.Image:
    """Render the 1280x640 social preview image using 2x supersampling."""
    s = SCALE
    canvas_w = WIDTH * s
    canvas_h = HEIGHT * s
    image = _make_background(canvas_w, canvas_h)
    draw = ImageDraw.Draw(image)

    # Outer sleek frame.
    frame_margin = 30 * s
    draw.rounded_rectangle(
        [frame_margin, frame_margin, canvas_w - frame_margin, canvas_h - frame_margin],
        radius=20 * s,
        outline=FRAME_BORDER,
        width=2 * s,
    )

    # Top subtle accent bar.
    bar_w = 180 * s
    draw.rounded_rectangle(
        [
            canvas_w / 2 - bar_w / 2,
            frame_margin - 1 * s,
            canvas_w / 2 + bar_w / 2,
            frame_margin + 3 * s,
        ],
        radius=2 * s,
        fill=ACCENT_CYAN,
    )

    # Top version & zero-dep pill badge.
    badge_font = load_font(FONT_MONO_PATH, 16 * s)
    bl, _, br, _ = badge_font.getbbox(BADGE_TEXT)
    badge_w = (br - bl) + 38 * s
    badge_h = 34 * s
    badge_cy = 88 * s
    draw.rounded_rectangle(
        [
            canvas_w / 2 - badge_w / 2,
            badge_cy - badge_h / 2,
            canvas_w / 2 + badge_w / 2,
            badge_cy + badge_h / 2,
        ],
        radius=17 * s,
        fill=(18, 35, 58),
        outline=(42, 92, 148),
        width=1 * s,
    )
    _draw_centered_text(draw, canvas_w / 2, badge_cy, BADGE_TEXT, badge_font, (125, 211, 252))

    # Hero title, repo identifier, and subtitle.
    max_text_w = (WIDTH - 2 * 96) * s
    title_font = fit_font(FONT_BOLD_PATH, TITLE_TEXT, max_text_w, start_size=68 * s, min_size=32 * s)
    repo_font = load_font(FONT_MONO_PATH, 20 * s)
    subtitle_font = fit_font(
        FONT_REGULAR_PATH, SUBTITLE_TEXT, max_text_w, start_size=26 * s, min_size=16 * s
    )

    _draw_centered_text(draw, canvas_w / 2, 164 * s, TITLE_TEXT, title_font, TITLE_COLOR)
    _draw_centered_text(draw, canvas_w / 2, 222 * s, REPO_TEXT, repo_font, ACCENT_BLUE)
    _draw_centered_text(draw, canvas_w / 2, 274 * s, SUBTITLE_TEXT, subtitle_font, SUBTITLE_COLOR)

    # Bidirectional architecture flow diagram.
    mono_bold_path = FONT_MONO_BOLD_PATH if FONT_MONO_BOLD_PATH.is_file() else FONT_MONO_PATH
    node_fonts: dict[str, ImageFont.FreeTypeFont] = {
        "bold": load_font(FONT_BOLD_PATH, 21 * s),
        "mono": load_font(FONT_MONO_PATH, 21 * s),
        "mono_bold": load_font(mono_bold_path, 21 * s),
    }

    min_pad_x = 22 * s
    box_h = 72 * s
    arrow_gap = 56 * s
    arrow_pad = 9 * s
    box_cy = 368 * s
    box_y0 = box_cy - box_h / 2
    box_y1 = box_cy + box_h / 2

    box_widths: list[int] = []
    for node in FLOW_NODES:
        font = node_fonts[node.font_kind]
        left, _, right, _ = font.getbbox(node.label)
        text_w = right - left
        box_widths.append(max(node.base_width * s, int(text_w + 2 * min_pad_x)))

    total_w = sum(box_widths) + arrow_gap * (len(FLOW_NODES) - 1)
    max_diagram_w = (WIDTH - 2 * 64) * s
    if total_w > max_diagram_w:
        raise ValueError(
            f"Flow diagram width ({total_w / s:.0f}px) exceeds safe canvas width "
            f"({max_diagram_w / s:.0f}px)."
        )

    cursor_x = (canvas_w - total_w) / 2
    for index, (node, box_w) in enumerate(zip(FLOW_NODES, box_widths, strict=False)):
        x0 = cursor_x
        x1 = cursor_x + box_w
        draw.rounded_rectangle(
            [x0, box_y0, x1, box_y1],
            radius=14 * s,
            fill=node.fill,
            outline=node.outline,
            width=2 * s,
        )
        font = node_fonts[node.font_kind]
        _draw_centered_text(draw, (x0 + x1) / 2, box_cy, node.label, font, node.text_color)

        if index < len(FLOW_NODES) - 1:
            is_bidir = index in (0, 1)
            arrow_col = ACCENT_CYAN if is_bidir else ARROW_COLOR
            _draw_arrow(
                draw,
                x1 + arrow_pad,
                x1 + arrow_gap - arrow_pad,
                box_cy,
                s,
                bidirectional=is_bidir,
                color=arrow_col,
            )
        cursor_x = x1 + arrow_gap

    # 4 feature capability pills.
    pill_font = load_font(FONT_REGULAR_PATH, 17 * s)
    pill_h = 40 * s
    pill_gap = 16 * s
    pill_pad_x = 18 * s
    dot_r = 5 * s
    dot_gap = 11 * s
    pill_cy = 468 * s

    pill_widths: list[int] = []
    for label, _ in FEATURE_PILLS:
        pl, _, pr, _ = pill_font.getbbox(label)
        pill_widths.append(int((pr - pl) + 2 * pill_pad_x + 2 * dot_r + dot_gap))

    pills_total_w = sum(pill_widths) + pill_gap * (len(FEATURE_PILLS) - 1)
    px = (canvas_w - pills_total_w) / 2
    for (label, dot_col), pw in zip(FEATURE_PILLS, pill_widths, strict=False):
        draw.rounded_rectangle(
            [px, pill_cy - pill_h / 2, px + pw, pill_cy + pill_h / 2],
            radius=10 * s,
            fill=(19, 25, 36),
            outline=(46, 56, 74),
            width=1 * s,
        )
        dot_cx = px + pill_pad_x + dot_r
        draw.ellipse(
            [dot_cx - dot_r, pill_cy - dot_r, dot_cx + dot_r, pill_cy + dot_r],
            fill=dot_col,
        )
        pl, _, pr, _ = pill_font.getbbox(label)
        _, cap_top, _, cap_bot = pill_font.getbbox("H")
        tx = dot_cx + dot_r + dot_gap - pl
        ty = pill_cy - (cap_top + cap_bot) / 2
        draw.text((tx, ty), label, font=pill_font, fill=(224, 231, 240))
        px += pw + pill_gap

    # Divider line + bottom telemetry strip.
    div_y = 524 * s
    draw.line(
        [(120 * s, div_y), (canvas_w - 120 * s, div_y)],
        fill=(32, 41, 56),
        width=1 * s,
    )
    footer_font = fit_font(FONT_MONO_PATH, FOOTER_TEXT, max_text_w, start_size=17 * s, min_size=12 * s)
    _draw_centered_text(draw, canvas_w / 2, 562 * s, FOOTER_TEXT, footer_font, MUTED_COLOR)

    return image.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate the 1280x640 social preview PNG for Baton Relay."
    )
    parser.add_argument(
        "output",
        nargs="?",
        type=Path,
        default=None,
        help="Optional output PNG path (default: assets/social-preview.png relative to the repo root).",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    output_path: Path = args.output if args.output is not None else DEFAULT_OUTPUT

    try:
        image = render_social_preview()
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    output_path.parent.mkdir(parents=True, exist_ok=True)
    image.save(output_path, format="PNG")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
