"""Fast, anti-aliased procedural 2D vector face renderer (OpenCV + NumPy).

Zero external dependencies beyond OpenCV and NumPy. Designed to run smoothly at
60+ FPS on both developer workstations and Orange Pi 5 Pro ARM64 boards.

Visual style:
- Cute, semi-human, non-realistic, non-animal companion robot character
  inspired by Moxie, Haru, and Pixar animation principles.
- Warm porcelain/ivory-peach canvas with subtle mood-reactive ambient warmth.
- Luminous sapphire-teal gradient eyes with soft limbal ring, dynamic pupils,
  dual glossy catchlights, optional 4-point star sparkles, watery tear sheen,
  and tapered expressive upper lash lines (no uncanny individual hair lashes).
- Floating tapered curved eyebrows with full asymmetric tilt/arch and furrow.
- Delicate stylized semi-human nose with soft warm tip tint, gentle curved
  underside arc, tiny highlight dot, and subtle scrunch crease.
- Consistent-topology cubic Bezier mouth that smoothly co-blends emotional
  shape with 10 phonetic visemes, clipped teeth, and cute pink tongue.
- Soft airbrushed rosy cheek blushes, 3 delicate freckles per side, 2.5D gaze
  parallax, gentle head-tilt roll, and temple sweat drop for shy/afraid.
"""

from __future__ import annotations

import math
from typing import Any

import cv2
import numpy as np

from gigi.expression.face_rig import FaceParams


def _hex_to_bgr(hex_color: str) -> tuple[int, int, int]:
    """Convert ``#RRGGBB`` hex string to an OpenCV BGR uint8 tuple."""
    h = hex_color.lstrip("#")
    r = int(h[0:2], 16)
    g = int(h[2:4], 16)
    b = int(h[4:6], 16)
    return (b, g, r)


def _hex_to_rgb_f(hex_color: str) -> np.ndarray:
    """Convert ``#RRGGBB`` hex string to a float32 BGR array in ``0..255``."""
    b, g, r = _hex_to_bgr(hex_color)
    return np.array([b, g, r], dtype=np.float32)


FACE_THEMES: dict[str, dict[str, str]] = {
    "gigi": {
        "bg_center": "#FFF6ED",
        "bg_edge": "#F4DAC6",
        "bg_warm_center": "#FFF1E2",
        "bg_warm_edge": "#F4C5AC",
        "bg_cool_center": "#EEF3FA",
        "bg_cool_edge": "#CED9EC",
        "ink": "#2E2030",
        "brow": "#3E2B38",
        "sclera": "#FFFDFB",
        "sclera_shadow": "#E2DCE8",
        "iris_limbal": "#162A4E",
        "iris_top": "#1E5BB8",
        "iris_mid": "#288ED1",
        "iris_glow": "#5CE2D6",
        "pupil": "#151624",
        "blush": "#FF8B9A",
        "freckle": "#C88974",
        "nose_tint": "#F2BFA8",
        "nose_arc": "#B57862",
        "nose_hi": "#FFF7F2",
        "mouth_cavity": "#632438",
        "mouth_line": "#422230",
        "tongue": "#F38598",
        "tongue_hi": "#FFAAB8",
        "teeth": "#FFFDFB",
        "tear": "#9ADDF7",
        "sweat": "#7ECBF5",
        "sparkle": "#FFFDF0",
        "furrow": "#B98F82",
    },
    "fuzzy": {
        "bg_center": "#FFF6ED",
        "bg_edge": "#F4DAC6",
        "bg_warm_center": "#FFF1E2",
        "bg_warm_edge": "#F4C5AC",
        "bg_cool_center": "#EEF3FA",
        "bg_cool_edge": "#CED9EC",
        "ink": "#2E2030",
        "brow": "#3E2B38",
        "sclera": "#FFFDFB",
        "sclera_shadow": "#E2DCE8",
        "iris_limbal": "#162A4E",
        "iris_top": "#1E5BB8",
        "iris_mid": "#288ED1",
        "iris_glow": "#5CE2D6",
        "pupil": "#151624",
        "blush": "#FF8B9A",
        "freckle": "#C88974",
        "nose_tint": "#F2BFA8",
        "nose_arc": "#B57862",
        "nose_hi": "#FFF7F2",
        "mouth_cavity": "#632438",
        "mouth_line": "#422230",
        "tongue": "#F38598",
        "tongue_hi": "#FFAAB8",
        "teeth": "#FFFDFB",
        "tear": "#9ADDF7",
        "sweat": "#7ECBF5",
        "sparkle": "#FFFDF0",
        "furrow": "#B98F82",
    },
    "tutti": {
        "bg_center": "#F8F3FF",
        "bg_edge": "#E5D8F6",
        "bg_warm_center": "#FFF0F5",
        "bg_warm_edge": "#F0C8DF",
        "bg_cool_center": "#EAF1FB",
        "bg_cool_edge": "#C9D4EE",
        "ink": "#2E203A",
        "brow": "#453052",
        "sclera": "#FFFDFB",
        "sclera_shadow": "#E1DAEE",
        "iris_limbal": "#261B4A",
        "iris_top": "#4A3FB5",
        "iris_mid": "#6A6CE0",
        "iris_glow": "#78E4DF",
        "pupil": "#18142B",
        "blush": "#FF90B3",
        "freckle": "#C18A9A",
        "nose_tint": "#EFC0CE",
        "nose_arc": "#AE748B",
        "nose_hi": "#FFF8FC",
        "mouth_cavity": "#5C2240",
        "mouth_line": "#402038",
        "tongue": "#F487A8",
        "tongue_hi": "#FFACC6",
        "teeth": "#FFFDFB",
        "tear": "#9ADDF7",
        "sweat": "#7ECBF5",
        "sparkle": "#FFFDF0",
        "furrow": "#AE8FA8",
    },
}

# Precomputed cubic Bezier basis matrix for fast vectorized curve evaluation.
_BEZ_N = 28
_BEZ_T = np.linspace(0.0, 1.0, _BEZ_N, dtype=np.float32)
_BEZ_OMT = 1.0 - _BEZ_T
_BEZ_BASIS = np.stack(
    [
        _BEZ_OMT ** 3,
        3.0 * (_BEZ_OMT ** 2) * _BEZ_T,
        3.0 * _BEZ_OMT * (_BEZ_T ** 2),
        _BEZ_T ** 3,
    ],
    axis=1,
).astype(np.float32)  # (N, 4)

_SHIFT = 4
_SHIFT_SCALE = float(1 << _SHIFT)


def _eval_cubic(p0: np.ndarray, p1: np.ndarray, p2: np.ndarray, p3: np.ndarray) -> np.ndarray:
    """Evaluate a 2D cubic Bezier curve into an ``(_BEZ_N, 2)`` float32 array."""
    ctrl = np.stack([p0, p1, p2, p3], axis=0).astype(np.float32)
    return _BEZ_BASIS @ ctrl


def _to_subpx(pts: np.ndarray) -> np.ndarray:
    """Convert float ``(N, 2)`` points to OpenCV ``shift=4`` int32 coords safely."""
    safe = np.nan_to_num(pts, nan=0.0, posinf=0.0, neginf=0.0)
    return np.round(safe * _SHIFT_SCALE).astype(np.int32)


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else (hi if v > hi else v)


def _build_radial_bg(w: int, h: int, center_hex: str, edge_hex: str) -> np.ndarray:
    """Precompute a smooth soft radial-gradient BGR background image."""
    c_col = _hex_to_rgb_f(center_hex)
    e_col = _hex_to_rgb_f(edge_hex)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    nx = (xx - w * 0.5) / max(1.0, w * 0.56)
    ny = (yy - h * 0.44) / max(1.0, h * 0.62)
    r = np.sqrt(nx * nx + ny * ny)
    t = np.clip((r - 0.18) / 0.92, 0.0, 1.0)
    # Smoothstep vignette curve
    t = t * t * (3.0 - 2.0 * t)
    bg = c_col[None, None, :] * (1.0 - t[:, :, None]) + e_col[None, None, :] * t[:, :, None]
    return np.clip(np.round(bg), 0, 255).astype(np.uint8)


def _build_blush_mask(bw: int, bh: int) -> np.ndarray:
    """Precompute a soft Gaussian airbrushed oval alpha mask in ``0..1``."""
    yy, xx = np.mgrid[0:bh, 0:bw].astype(np.float32)
    nx = (xx - (bw - 1) * 0.5) / max(1.0, bw * 0.5)
    ny = (yy - (bh - 1) * 0.5) / max(1.0, bh * 0.5)
    d2 = nx * nx + ny * ny
    alpha = np.exp(-2.65 * d2) * np.clip(1.0 - d2, 0.0, 1.0) ** 0.35
    return alpha.astype(np.float32)


def _build_iris_texture(size: int, theme: dict[str, str]) -> np.ndarray:
    """Precompute a high-res shaded luminous BGRA iris texture."""
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    c = (size - 1) * 0.5
    nx = (xx - c) / max(1.0, c)
    ny = (yy - c) / max(1.0, c)
    r = np.sqrt(nx * nx + ny * ny)
    ang = np.arctan2(ny, nx)

    limbal = _hex_to_rgb_f(theme["iris_limbal"])
    top_col = _hex_to_rgb_f(theme["iris_top"])
    mid_col = _hex_to_rgb_f(theme["iris_mid"])
    glow_col = _hex_to_rgb_f(theme["iris_glow"])

    # Vertical gradient from deep sapphire top to bright teal lower crescent
    vt = np.clip((ny + 0.85) / 1.7, 0.0, 1.0)
    rgb = top_col * (1.0 - vt[:, :, None]) + mid_col * vt[:, :, None]

    # Subtle radial iris striations for lively depth (still stylized/cute, not uncanny)
    striation = 0.045 * np.sin(ang * 18.0) + 0.025 * np.sin(ang * 31.0 + 0.8)
    stri_mask = np.clip(1.0 - np.abs(r - 0.62) / 0.32, 0.0, 1.0)
    rgb = rgb + (striation * stri_mask)[:, :, None] * 255.0

    # Luminous lower-crescent bounce light (classic Pixar/anime eye charm)
    bounce_dist = np.sqrt((nx * 0.92) ** 2 + ((ny - 0.42) * 1.35) ** 2)
    bounce = np.clip(1.0 - bounce_dist / 0.62, 0.0, 1.0) ** 1.9
    rgb = rgb * (1.0 - bounce[:, :, None] * 0.78) + glow_col * (bounce[:, :, None] * 0.78)

    # Dark limbal outer ring for crisp readability
    limbal_t = np.clip((r - 0.76) / 0.20, 0.0, 1.0)
    limbal_t = limbal_t * limbal_t * (3.0 - 2.0 * limbal_t)
    rgb = rgb * (1.0 - limbal_t[:, :, None]) + limbal * limbal_t[:, :, None]

    # Subtle top interior shadow beneath upper lid
    top_shadow = np.clip((-ny - 0.15) / 0.85, 0.0, 1.0) * 0.36
    rgb = rgb * (1.0 - top_shadow[:, :, None])

    # Soft anti-aliased outer alpha circle
    alpha = np.clip((1.0 - r) * (size * 0.22), 0.0, 1.0) * 255.0

    bgra = np.zeros((size, size, 4), dtype=np.uint8)
    bgra[:, :, :3] = np.clip(np.round(rgb), 0, 255).astype(np.uint8)
    bgra[:, :, 3] = np.clip(np.round(alpha), 0, 255).astype(np.uint8)
    return bgra


def _alpha_blit_bgr(
    canvas: np.ndarray,
    sprite_bgra: np.ndarray,
    x0: int,
    y0: int,
    roi_mask: np.ndarray | None = None,
    opacity: float = 1.0,
) -> None:
    """Alpha-composite a BGRA sprite onto ``canvas`` clipped cleanly to bounds."""
    ch, cw = canvas.shape[:2]
    sh, sw = sprite_bgra.shape[:2]
    dx0 = max(0, x0)
    dy0 = max(0, y0)
    dx1 = min(cw, x0 + sw)
    dy1 = min(ch, y0 + sh)
    if dx1 <= dx0 or dy1 <= dy0:
        return
    sx0 = dx0 - x0
    sy0 = dy0 - y0
    sx1 = sx0 + (dx1 - dx0)
    sy1 = sy0 + (dy1 - dy0)

    src = sprite_bgra[sy0:sy1, sx0:sx1]
    alpha = (src[:, :, 3].astype(np.float32) * (opacity / 255.0))
    if roi_mask is not None:
        alpha = alpha * roi_mask[dy0:dy1, dx0:dx1]
    a3 = alpha[:, :, None]
    dst = canvas[dy0:dy1, dx0:dx1].astype(np.float32)
    blended = src[:, :, :3].astype(np.float32) * a3 + dst * (1.0 - a3)
    canvas[dy0:dy1, dx0:dx1] = np.clip(np.round(blended), 0, 255).astype(np.uint8)


def _blend_color_mask(
    canvas: np.ndarray,
    color_bgr: tuple[int, int, int],
    mask_f: np.ndarray,
    x0: int,
    y0: int,
    opacity: float,
) -> None:
    """Blend a solid BGR color onto ``canvas`` using a float32 ``0..1`` mask."""
    if opacity <= 0.004:
        return
    ch, cw = canvas.shape[:2]
    mh, mw = mask_f.shape[:2]
    dx0 = max(0, x0)
    dy0 = max(0, y0)
    dx1 = min(cw, x0 + mw)
    dy1 = min(ch, y0 + mh)
    if dx1 <= dx0 or dy1 <= dy0:
        return
    sx0 = dx0 - x0
    sy0 = dy0 - y0
    sx1 = sx0 + (dx1 - dx0)
    sy1 = sy0 + (dy1 - dy0)

    a = (mask_f[sy0:sy1, sx0:sx1] * opacity)[:, :, None]
    col = np.array(color_bgr, dtype=np.float32)[None, None, :]
    dst = canvas[dy0:dy1, dx0:dx1].astype(np.float32)
    canvas[dy0:dy1, dx0:dx1] = np.clip(
        np.round(col * a + dst * (1.0 - a)), 0, 255
    ).astype(np.uint8)


def _draw_tapered_stroke(
    canvas: np.ndarray,
    curve: np.ndarray,
    thicknesses: np.ndarray,
    color: tuple[int, int, int],
) -> None:
    """Fill a smooth tapered ribbon polygon centered on a 2D polyline curve."""
    n = len(curve)
    if n < 2:
        return
    tangents = np.zeros_like(curve)
    tangents[0] = curve[1] - curve[0]
    tangents[-1] = curve[-1] - curve[-2]
    tangents[1:-1] = curve[2:] - curve[:-2]
    lengths = np.linalg.norm(tangents, axis=1, keepdims=True)
    lengths = np.maximum(lengths, 1e-4)
    normals = np.stack([-tangents[:, 1], tangents[:, 0]], axis=1) / lengths

    half_w = thicknesses[:, None] * 0.5
    top_edge = curve + normals * half_w
    bot_edge = curve - normals * half_w
    poly = np.concatenate([top_edge, bot_edge[::-1]], axis=0)
    cv2.fillPoly(canvas, [_to_subpx(poly)], color, lineType=cv2.LINE_AA, shift=_SHIFT)
    # Soft round caps
    for idx in (0, -1):
        t_val = float(thicknesses[idx])
        if not math.isfinite(t_val):
            t_val = 1.0
        r = max(1, int(round(t_val * 0.5 * _SHIFT_SCALE)))
        cx = float(curve[idx, 0])
        cy = float(curve[idx, 1])
        if not (math.isfinite(cx) and math.isfinite(cy)):
            continue
        pt = (int(round(cx * _SHIFT_SCALE)), int(round(cy * _SHIFT_SCALE)))
        cv2.circle(canvas, pt, r, color, -1, lineType=cv2.LINE_AA, shift=_SHIFT)


def _draw_sparkle(
    canvas: np.ndarray,
    cx: float,
    cy: float,
    radius: float,
    color: tuple[int, int, int],
) -> None:
    """Draw a cute 4-point star glint sparkle centered at ``(cx, cy)``."""
    r_out = radius
    r_in = radius * 0.28
    pts = []
    for k in range(8):
        ang = k * (math.pi * 0.25) - math.pi * 0.5
        r = r_out if k % 2 == 0 else r_in
        pts.append([cx + math.cos(ang) * r, cy + math.sin(ang) * r])
    arr = np.array(pts, dtype=np.float32)
    cv2.fillPoly(canvas, [_to_subpx(arr)], color, lineType=cv2.LINE_AA, shift=_SHIFT)


class ProceduralFaceRenderer:
    """High-speed anti-aliased renderer for Gigi's cute semi-human face."""

    def __init__(self, width: int = 800, height: int = 480, theme: str = "gigi") -> None:
        self.width = int(width)
        self.height = int(height)
        self.theme_name = theme if theme in FACE_THEMES else "gigi"
        self._cache_key: tuple[int, int, str] | None = None
        self._bg_neutral: np.ndarray | None = None
        self._bg_warm: np.ndarray | None = None
        self._bg_cool: np.ndarray | None = None
        self._blush_mask: np.ndarray | None = None
        self._nose_blush_mask: np.ndarray | None = None
        self._iris_tex: np.ndarray | None = None
        self._palette: dict[str, tuple[int, int, int]] = {}
        self._ensure_cache(self.width, self.height, self.theme_name)

    def _ensure_cache(self, width: int, height: int, theme_name: str) -> None:
        key = (width, height, theme_name)
        if self._cache_key == key:
            return
        self._cache_key = key
        self.width = width
        self.height = height
        self.theme_name = theme_name if theme_name in FACE_THEMES else "gigi"
        theme = FACE_THEMES[self.theme_name]
        self._palette = {k: _hex_to_bgr(v) for k, v in theme.items()}

        self._bg_neutral = _build_radial_bg(width, height, theme["bg_center"], theme["bg_edge"])
        self._bg_warm = _build_radial_bg(width, height, theme["bg_warm_center"], theme["bg_warm_edge"])
        self._bg_cool = _build_radial_bg(width, height, theme["bg_cool_center"], theme["bg_cool_edge"])

        scale = min(width / 800.0, height / 480.0)
        bw = max(24, int(round(138 * scale)))
        bh = max(18, int(round(82 * scale)))
        self._blush_mask = _build_blush_mask(bw, bh)

        nbw = max(14, int(round(46 * scale)))
        nbh = max(10, int(round(30 * scale)))
        self._nose_blush_mask = _build_blush_mask(nbw, nbh)

        iris_px = max(64, int(round(176 * scale)))
        self._iris_tex = _build_iris_texture(iris_px, theme)

    def _xf(
        self,
        pts: np.ndarray,
        cx: float,
        cy: float,
        cos_a: float,
        sin_a: float,
        tx: float = 0.0,
        ty: float = 0.0,
    ) -> np.ndarray:
        """Apply head-tilt rotation around ``(cx, cy)`` plus translation to points."""
        dx = pts[:, 0] - cx
        dy = pts[:, 1] - cy
        rx = dx * cos_a - dy * sin_a + cx + tx
        ry = dx * sin_a + dy * cos_a + cy + ty
        return np.stack([rx, ry], axis=1)

    def _xf_pt(
        self,
        x: float,
        y: float,
        cx: float,
        cy: float,
        cos_a: float,
        sin_a: float,
        tx: float = 0.0,
        ty: float = 0.0,
    ) -> tuple[float, float]:
        dx = x - cx
        dy = y - cy
        return (dx * cos_a - dy * sin_a + cx + tx, dx * sin_a + dy * cos_a + cy + ty)

    def render(
        self,
        params: FaceParams,
        t: float = 0.0,
        size: tuple[int, int] | None = None,
        theme: str | None = None,
    ) -> np.ndarray:
        """Render a single anti-aliased BGR uint8 frame for ``params``."""
        w, h = size if size is not None else (self.width, self.height)
        t_name = theme if theme is not None else self.theme_name
        self._ensure_cache(w, h, t_name)
        pal = self._palette

        # 1. Mood-reactive ambient warm/cool radial background
        warmth = _clamp(params.bg_warmth, -1.0, 1.0)
        if warmth >= 0.02:
            canvas = cv2.addWeighted(self._bg_neutral, 1.0 - warmth * 0.85, self._bg_warm, warmth * 0.85, 0)
        elif warmth <= -0.02:
            cw = -warmth
            canvas = cv2.addWeighted(self._bg_neutral, 1.0 - cw * 0.85, self._bg_cool, cw * 0.85, 0)
        else:
            canvas = self._bg_neutral.copy()

        # Face layout metrics (cute, slightly low-set semi-human proportions)
        s = min(w / 800.0, h / 480.0)
        fcx = w * 0.5
        fcy = h * 0.51

        angle = math.radians(params.head_tilt * 9.0)
        cos_a = math.cos(angle)
        sin_a = math.sin(angle)
        bob_y = params.head_bob_y * 20.0 * s

        # Subtle 2.5D head parallax shift from gaze
        par_x = params.gaze_x * 16.0 * s
        par_y = params.gaze_y * 10.0 * s

        eye_sep_x = 142.0 * s
        eye_base_y = fcy - 50.0 * s + bob_y
        eye_base_w = 138.0 * s * params.eye_scale
        eye_base_h = 124.0 * s * params.eye_scale

        # 2. Soft airbrushed cheek blushes + cute freckles
        cheek_lift = max(0.0, params.mouth_smile) * 14.0 * s + max(
            params.left_lower_lid, params.right_lower_lid
        ) * 10.0 * s
        cheek_y = fcy + 46.0 * s - cheek_lift + bob_y + par_y * 0.45
        cheek_off_x = 196.0 * s
        blush_alpha = _clamp(params.blush * params.blush_intensity * 0.72, 0.0, 0.80)

        assert self._blush_mask is not None
        bh, bw = self._blush_mask.shape[:2]
        for side in (-1.0, 1.0):
            cx_r, cy_r = self._xf_pt(
                fcx + side * cheek_off_x + par_x * 0.45,
                cheek_y,
                fcx, fcy, cos_a, sin_a,
            )
            if blush_alpha > 0.01:
                _blend_color_mask(
                    canvas,
                    pal["blush"],
                    self._blush_mask,
                    int(round(cx_r - bw * 0.5)),
                    int(round(cy_r - bh * 0.5)),
                    blush_alpha,
                )
            # 3 delicate warm cheek freckles per side
            if params.freckles > 0.05:
                fr_alpha = _clamp(params.freckles * 0.68, 0.0, 0.75)
                fr_offsets = [
                    (-15.0 * side, -3.0, 3.1),
                    (2.0 * side, 8.0, 2.8),
                    (19.0 * side, -2.0, 2.6),
                ]
                for fx, fy, fr in fr_offsets:
                    px, py = self._xf_pt(
                        fcx + side * cheek_off_x + fx * s + par_x * 0.55,
                        cheek_y + fy * s,
                        fcx, fcy, cos_a, sin_a,
                    )
                    # Alpha-blend tiny soft circle for delicate look
                    rad = max(1, int(round(fr * s)))
                    r_pad = rad + 1
                    ix, iy = int(round(px)), int(round(py))
                    x0, y0 = max(0, ix - r_pad), max(0, iy - r_pad)
                    x1, y1 = min(w, ix + r_pad + 1), min(h, iy + r_pad + 1)
                    if x1 > x0 and y1 > y0:
                        patch = canvas[y0:y1, x0:x1].copy()
                        cv2.circle(
                            patch,
                            (ix - x0, iy - y0),
                            rad,
                            pal["freckle"],
                            -1,
                            lineType=cv2.LINE_AA,
                        )
                        canvas[y0:y1, x0:x1] = cv2.addWeighted(
                            patch, fr_alpha, canvas[y0:y1, x0:x1], 1.0 - fr_alpha, 0
                        )

        # 3. Expressive Left & Right Eyes
        for side, e_open, u_lid, u_tilt, l_lid, h_arc in (
            (
                -1.0,
                params.left_eye_open,
                params.left_upper_lid,
                params.left_upper_lid_tilt,
                params.left_lower_lid,
                params.left_happy_arc,
            ),
            (
                1.0,
                params.right_eye_open,
                params.right_upper_lid,
                params.right_upper_lid_tilt,
                params.right_lower_lid,
                params.right_happy_arc,
            ),
        ):
            self._draw_eye(
                canvas=canvas,
                side=side,
                raw_cx=fcx + side * eye_sep_x + par_x * 0.55,
                raw_cy=eye_base_y + par_y * 0.45,
                eye_w=eye_base_w,
                eye_h=eye_base_h,
                eye_open=e_open,
                upper_lid=u_lid,
                upper_lid_tilt=u_tilt,
                lower_lid=l_lid,
                happy_arc=h_arc,
                params=params,
                t=t,
                s=s,
                fcx=fcx,
                fcy=fcy,
                cos_a=cos_a,
                sin_a=sin_a,
            )

        # 4. Delicate Stylized Semi-Human Nose (2.5D parallax, warm tint, tiny highlight)
        self._draw_nose(
            canvas=canvas,
            raw_cx=fcx + par_x * 0.85,
            raw_cy=fcy + 26.0 * s + bob_y + par_y * 0.68 - params.nose_scrunch * 11.0 * s,
            params=params,
            s=s,
            fcx=fcx,
            fcy=fcy,
            cos_a=cos_a,
            sin_a=sin_a,
        )

        # 5. Expressive Mouth (Emotion + Viseme co-blend)
        self._draw_mouth(
            canvas=canvas,
            raw_cx=fcx + par_x * 0.65,
            raw_cy=fcy + 96.0 * s + bob_y + par_y * 0.52,
            params=params,
            s=s,
            fcx=fcx,
            fcy=fcy,
            cos_a=cos_a,
            sin_a=sin_a,
        )

        # 6. Floating Tapered Curved Eyebrows (independent L/R + furrow)
        for side, by, in_t, out_t, arch in (
            (
                -1.0,
                params.left_brow_y,
                params.left_brow_inner_tilt,
                params.left_brow_outer_tilt,
                params.left_brow_arch,
            ),
            (
                1.0,
                params.right_brow_y,
                params.right_brow_inner_tilt,
                params.right_brow_outer_tilt,
                params.right_brow_arch,
            ),
        ):
            self._draw_eyebrow(
                canvas=canvas,
                side=side,
                raw_cx=fcx + side * eye_sep_x + par_x * 0.65,
                raw_cy=eye_base_y - 84.0 * s + par_y * 0.35,
                brow_y=by,
                inner_tilt=in_t,
                outer_tilt=out_t,
                arch=arch,
                s=s,
                fcx=fcx,
                fcy=fcy,
                cos_a=cos_a,
                sin_a=sin_a,
            )

        if params.brow_furrow > 0.25:
            self._draw_brow_furrow(
                canvas=canvas,
                raw_cx=fcx + par_x * 0.65,
                raw_cy=eye_base_y - 68.0 * s + par_y * 0.35,
                strength=params.brow_furrow,
                s=s,
                fcx=fcx,
                fcy=fcy,
                cos_a=cos_a,
                sin_a=sin_a,
            )

        # 7. Cute minimalist temple sweat drop (shy / embarrassed / afraid)
        if params.sweat_drop > 0.14:
            self._draw_sweat_drop(
                canvas=canvas,
                raw_cx=fcx + 252.0 * s + par_x * 0.3,
                raw_cy=eye_base_y - 46.0 * s + math.sin(t * 3.8) * 3.5 * s + par_y * 0.2,
                strength=params.sweat_drop,
                s=s,
                fcx=fcx,
                fcy=fcy,
                cos_a=cos_a,
                sin_a=sin_a,
            )

        return canvas

    def _draw_eye(
        self,
        canvas: np.ndarray,
        side: float,
        raw_cx: float,
        raw_cy: float,
        eye_w: float,
        eye_h: float,
        eye_open: float,
        upper_lid: float,
        upper_lid_tilt: float,
        lower_lid: float,
        happy_arc: float,
        params: FaceParams,
        t: float,
        s: float,
        fcx: float,
        fcy: float,
        cos_a: float,
        sin_a: float,
    ) -> None:
        pal = self._palette
        hw = eye_w * 0.5
        hh = eye_h * 0.5

        # Joyful ^ ^ curved crescent eye (proud / wink / happy arc)
        if happy_arc > 0.65:
            lift = _lerp(18.0, 32.0, _clamp((happy_arc - 0.65) / 0.35, 0.0, 1.0)) * s
            p0 = np.array([raw_cx - hw * 0.88, raw_cy + lift * 0.38])
            p3 = np.array([raw_cx + hw * 0.88, raw_cy + lift * 0.38])
            p1 = np.array([raw_cx - hw * 0.38, raw_cy - lift * 1.15])
            p2 = np.array([raw_cx + hw * 0.38, raw_cy - lift * 1.15])
            curve = self._xf(_eval_cubic(p0, p1, p2, p3), fcx, fcy, cos_a, sin_a)
            # Tapered playful arch thickness
            profile = np.sin(np.linspace(0.18, math.pi - 0.18, _BEZ_N, dtype=np.float32))
            thick = (7.5 + 11.5 * profile) * s
            _draw_tapered_stroke(canvas, curve, thick, pal["ink"])
            # Cute outer lash flick
            outer_tip = np.array([raw_cx + side * hw * 0.99, raw_cy + lift * 0.06])
            outer_base = np.array([raw_cx + side * hw * 0.80, raw_cy + lift * 0.34])
            flick = self._xf(np.stack([outer_base, outer_tip]), fcx, fcy, cos_a, sin_a)
            cv2.line(
                canvas,
                (int(round(flick[0, 0] * _SHIFT_SCALE)), int(round(flick[0, 1] * _SHIFT_SCALE))),
                (int(round(flick[1, 0] * _SHIFT_SCALE)), int(round(flick[1, 1] * _SHIFT_SCALE))),
                pal["ink"],
                max(2, int(round(8.0 * s))),
                cv2.LINE_AA,
                _SHIFT,
            )
            return

        # Compute closed-eye line gracefully when blinking shut
        effective_open = max(0.0, eye_open * (1.0 - upper_lid * 0.62) * (1.0 - lower_lid * 0.36))
        if effective_open < 0.10:
            sag = (8.0 + 4.0 * max(0.0, -params.mouth_smile)) * s
            p0 = np.array([raw_cx - hw * 0.88, raw_cy + 4.0 * s])
            p3 = np.array([raw_cx + hw * 0.88, raw_cy + 4.0 * s])
            p1 = np.array([raw_cx - hw * 0.35, raw_cy + sag])
            p2 = np.array([raw_cx + hw * 0.35, raw_cy + sag])
            curve = self._xf(_eval_cubic(p0, p1, p2, p3), fcx, fcy, cos_a, sin_a)
            profile = np.sin(np.linspace(0.2, math.pi - 0.2, _BEZ_N, dtype=np.float32))
            _draw_tapered_stroke(canvas, curve, (6.0 + 7.5 * profile) * s, pal["ink"])
            return

        # Construct eye aperture polygon from upper and lower cubic Bezier lids.
        # Tilt semantics: positive = inner corner lower (angry/smug),
        #                 negative = outer corner lower (sad/shy).
        inner_sign = -side  # points toward nose
        outer_sign = side   # points away from nose

        open_h = hh * min(1.30, eye_open)
        upper_drop = upper_lid * open_h * 1.12
        lower_raise = lower_lid * open_h * 0.72 + happy_arc * open_h * 0.55

        y_inner_corner = raw_cy + 4.0 * s + upper_lid_tilt * 18.0 * s
        y_outer_corner = raw_cy - 3.0 * s - upper_lid_tilt * 14.0 * s

        p_in = np.array([raw_cx + inner_sign * hw * 0.96, y_inner_corner])
        p_out = np.array([raw_cx + outer_sign * hw * 1.00, y_outer_corner])

        # Upper peak is clamped above lower rim to avoid inverted polygons.
        upper_peak_y = min(raw_cy - open_h * 1.16 + upper_drop, raw_cy + open_h * 0.25)
        u_in_tilt_y = upper_lid_tilt * 26.0 * s
        u_out_tilt_y = -upper_lid_tilt * 16.0 * s

        p_u1 = np.array([
            raw_cx + inner_sign * hw * 0.58,
            upper_peak_y + u_in_tilt_y,
        ])
        p_u2 = np.array([
            raw_cx + outer_sign * hw * 0.58,
            upper_peak_y + u_out_tilt_y,
        ])

        lower_peak_y = max(raw_cy + open_h * 0.96 - lower_raise, upper_peak_y + 14.0 * s)
        # Keep lower lid gently convex upward during Duchenne smile (lower_lid > 0.25)
        p_l1 = np.array([raw_cx + outer_sign * hw * 0.56, lower_peak_y])
        p_l2 = np.array([raw_cx + inner_sign * hw * 0.56, lower_peak_y])

        upper_raw = _eval_cubic(p_in, p_u1, p_u2, p_out)
        lower_raw = _eval_cubic(p_out, p_l1, p_l2, p_in)

        upper_pts = self._xf(upper_raw, fcx, fcy, cos_a, sin_a)
        lower_pts = self._xf(lower_raw, fcx, fcy, cos_a, sin_a)
        aperture_pts = np.concatenate([upper_pts, lower_pts[1:-1]], axis=0)

        ch, cw = canvas.shape[:2]
        min_xy = np.floor(aperture_pts.min(axis=0)).astype(int) - 6
        max_xy = np.ceil(aperture_pts.max(axis=0)).astype(int) + 6
        rx0 = max(0, int(min_xy[0]))
        ry0 = max(0, int(min_xy[1]))
        rx1 = min(cw, int(max_xy[0]))
        ry1 = min(ch, int(max_xy[1]))
        if rx1 <= rx0 or ry1 <= ry0:
            return

        # Anti-aliased aperture mask in local ROI (super-crisp clipping)
        local_poly = aperture_pts - np.array([rx0, ry0], dtype=np.float32)
        mask_u8 = np.zeros((ry1 - ry0, rx1 - rx0), dtype=np.uint8)
        cv2.fillPoly(mask_u8, [_to_subpx(local_poly)], 255, lineType=cv2.LINE_AA, shift=_SHIFT)
        mask_f = mask_u8.astype(np.float32) * (1.0 / 255.0)
        mask_3 = mask_f[:, :, None]

        # Build eye interior inside local ROI
        roi_bg = canvas[ry0:ry1, rx0:rx1].copy()
        eye_layer = np.empty_like(roi_bg)
        eye_layer[:] = pal["sclera"]

        # Subtle sclera top shadow directly under upper lid
        local_u_shadow = (upper_pts - np.array([rx0, ry0], dtype=np.float32)).copy()
        local_u_shadow[:, 1] += 10.0 * s
        shadow_band = np.concatenate([
            upper_pts - np.array([rx0, ry0], dtype=np.float32),
            local_u_shadow[::-1],
        ], axis=0)
        cv2.fillPoly(eye_layer, [_to_subpx(shadow_band)], pal["sclera_shadow"], lineType=cv2.LINE_AA, shift=_SHIFT)

        # Iris center tracks gaze inside the eye socket
        max_gx = hw * 0.28
        max_gy = hh * 0.20
        iris_raw_x = raw_cx + params.gaze_x * max_gx
        iris_raw_y = raw_cy + params.gaze_y * max_gy + 2.0 * s
        iris_cx, iris_cy = self._xf_pt(iris_raw_x, iris_raw_y, fcx, fcy, cos_a, sin_a)
        lx = iris_cx - rx0
        ly = iris_cy - ry0

        # Composite cached luminous iris texture resized to current eye scale
        iris_diam = max(24, int(round(eye_h * 0.80)))
        iris_r = iris_diam * 0.5
        assert self._iris_tex is not None
        iris_sprite = cv2.resize(
            self._iris_tex, (iris_diam, iris_diam), interpolation=cv2.INTER_LINEAR
        )
        _alpha_blit_bgr(
            eye_layer,
            iris_sprite,
            int(round(lx - iris_r)),
            int(round(ly - iris_r)),
        )

        # Dynamic pupil
        pupil_r = max(3.0, iris_r * 0.45 * params.pupil_scale)
        cv2.circle(
            eye_layer,
            (int(round(lx * _SHIFT_SCALE)), int(round(ly * _SHIFT_SCALE))),
            int(round(pupil_r * _SHIFT_SCALE)),
            pal["pupil"],
            -1,
            cv2.LINE_AA,
            _SHIFT,
        )

        # Dual glossy catchlights (anchored upper-left for consistent soft studio lighting)
        hi1_x = lx - iris_r * 0.34
        hi1_y = ly - iris_r * 0.36
        hi1_r = max(2.0, iris_r * 0.25)
        cv2.circle(
            eye_layer,
            (int(round(hi1_x * _SHIFT_SCALE)), int(round(hi1_y * _SHIFT_SCALE))),
            int(round(hi1_r * _SHIFT_SCALE)),
            pal["sclera"],
            -1,
            cv2.LINE_AA,
            _SHIFT,
        )
        hi2_x = lx + iris_r * 0.30
        hi2_y = ly + iris_r * 0.28
        hi2_r = max(1.5, iris_r * 0.11)
        cv2.circle(
            eye_layer,
            (int(round(hi2_x * _SHIFT_SCALE)), int(round(hi2_y * _SHIFT_SCALE))),
            int(round(hi2_r * _SHIFT_SCALE)),
            pal["sclera"],
            -1,
            cv2.LINE_AA,
            _SHIFT,
        )

        # Optional animated 4-point star glint sparkle (happy / excited / love / playful)
        if params.sparkle > 0.28:
            sp_strength = (params.sparkle - 0.28) / 0.72
            twinkle = 0.88 + 0.12 * math.sin(t * 7.2 + side * 1.4)
            sp_r = iris_r * (0.20 + 0.24 * sp_strength) * twinkle
            _draw_sparkle(eye_layer, lx + iris_r * 0.34, ly - iris_r * 0.34, sp_r, pal["sparkle"])
            if params.sparkle > 0.68:
                _draw_sparkle(
                    eye_layer,
                    lx - iris_r * 0.42,
                    ly + iris_r * 0.26,
                    sp_r * 0.56,
                    pal["sparkle"],
                )

        # Watery tear sheen along bottom rim when sad / afraid
        if params.tear_sheen > 0.10:
            tear_pts = lower_pts - np.array([rx0, ry0], dtype=np.float32)
            tear_thick = max(2, int(round((5.0 + 7.5 * params.tear_sheen) * s)))
            tear_overlay = eye_layer.copy()
            cv2.polylines(
                tear_overlay,
                [_to_subpx(tear_pts[3:-3])],
                False,
                pal["tear"],
                tear_thick,
                cv2.LINE_AA,
                _SHIFT,
            )
            eye_layer = cv2.addWeighted(
                tear_overlay, min(0.75, params.tear_sheen * 0.8),
                eye_layer, 1.0 - min(0.75, params.tear_sheen * 0.8),
                0,
            )

        # Composite eye aperture cleanly onto canvas
        blended_roi = eye_layer.astype(np.float32) * mask_3 + roi_bg.astype(np.float32) * (1.0 - mask_3)
        canvas[ry0:ry1, rx0:rx1] = np.clip(np.round(blended_roi), 0, 255).astype(np.uint8)

        # Warm tapered upper lash-line framing the eye (signature cute Pixar look)
        u_pos = np.linspace(0.0, 1.0, _BEZ_N, dtype=np.float32)
        # Thicker toward outer edge (index 1.0 since curve goes inner -> outer)
        upper_thick = (4.8 + 10.5 * np.maximum(0.0, np.sin(u_pos * math.pi)) ** 0.72 + 4.2 * (u_pos ** 2.2)) * s
        _draw_tapered_stroke(canvas, upper_pts, upper_thick, pal["ink"])

        # Cute subtle winged lash tip at outer corner
        wing_raw = np.stack([
            p_out - np.array([outer_sign * 4.0 * s, -0.5 * s]),
            p_out + np.array([outer_sign * 13.0 * s, -9.5 * s + upper_lid * 5.0 * s]),
        ])
        wing_pts = self._xf(wing_raw, fcx, fcy, cos_a, sin_a)
        _draw_tapered_stroke(canvas, wing_pts, np.array([8.5 * s, 2.0 * s], dtype=np.float32), pal["ink"])

        # Delicate lower-lid contour line
        lower_mid = lower_pts[5:-5]
        cv2.polylines(
            canvas,
            [_to_subpx(lower_mid)],
            False,
            pal["brow"],
            max(1, int(round(2.6 * s))),
            cv2.LINE_AA,
            _SHIFT,
        )

        # Tiny shimmering teardrop at outer corner for strong sadness
        if params.tear_sheen > 0.55:
            drop_t = (params.tear_sheen - 0.55) / 0.45
            dx_r, dy_r = self._xf_pt(
                raw_cx + outer_sign * hw * 0.55,
                raw_cy + hh * 0.88 + drop_t * 6.0 * s,
                fcx, fcy, cos_a, sin_a,
            )
            dr = max(2, int(round((5.0 + 4.0 * drop_t) * s)))
            drop_pts = np.array([
                [dx_r, dy_r - dr * 1.45],
                [dx_r + dr * 0.95, dy_r + dr * 0.2],
                [dx_r, dy_r + dr * 1.15],
                [dx_r - dr * 0.95, dy_r + dr * 0.2],
            ], dtype=np.float32)
            cv2.fillPoly(canvas, [_to_subpx(drop_pts)], pal["tear"], lineType=cv2.LINE_AA, shift=_SHIFT)
            cv2.circle(
                canvas,
                (int(round((dx_r - dr * 0.25) * _SHIFT_SCALE)), int(round((dy_r - dr * 0.1) * _SHIFT_SCALE))),
                max(1, int(round(dr * 0.28 * _SHIFT_SCALE))),
                pal["sclera"],
                -1,
                cv2.LINE_AA,
                _SHIFT,
            )

    def _draw_eyebrow(
        self,
        canvas: np.ndarray,
        side: float,
        raw_cx: float,
        raw_cy: float,
        brow_y: float,
        inner_tilt: float,
        outer_tilt: float,
        arch: float,
        s: float,
        fcx: float,
        fcy: float,
        cos_a: float,
        sin_a: float,
    ) -> None:
        pal = self._palette
        inner_sign = -side
        outer_sign = side
        half_span = 54.0 * s
        base_y = raw_cy - brow_y * 30.0 * s

        # Positive inner_tilt lifts inner end (sad/shy/afraid); negative lowers (angry/smug)
        p_in = np.array([raw_cx + inner_sign * half_span, base_y - inner_tilt * 22.0 * s])
        p_out = np.array([raw_cx + outer_sign * half_span * 1.08, base_y - outer_tilt * 16.0 * s])
        arch_off = arch * 26.0 * s
        p1 = np.array([
            raw_cx + inner_sign * half_span * 0.36,
            (p_in[1] * 0.55 + p_out[1] * 0.45) - arch_off * 1.05,
        ])
        p2 = np.array([
            raw_cx + outer_sign * half_span * 0.40,
            (p_in[1] * 0.35 + p_out[1] * 0.65) - arch_off * 0.85,
        ])

        curve = self._xf(_eval_cubic(p_in, p1, p2, p_out), fcx, fcy, cos_a, sin_a)
        u = np.linspace(0.0, 1.0, _BEZ_N, dtype=np.float32)
        # Tapered: fuller rounded head on inner side, gracefully thinner tail outward
        thick = (14.5 * (1.0 - 0.56 * (u ** 1.15)) + 2.0 * np.sin(u * math.pi)) * s
        _draw_tapered_stroke(canvas, curve, thick, pal["brow"])

    def _draw_brow_furrow(
        self,
        canvas: np.ndarray,
        raw_cx: float,
        raw_cy: float,
        strength: float,
        s: float,
        fcx: float,
        fcy: float,
        cos_a: float,
        sin_a: float,
    ) -> None:
        pal = self._palette
        t_w = max(1, int(round((1.5 + 2.2 * strength) * s)))
        h_len = (10.0 + 10.0 * strength) * s
        for side in (-1.0, 1.0):
            pts_raw = np.array([
                [raw_cx + side * 12.0 * s, raw_cy - h_len * 0.6],
                [raw_cx + side * 9.0 * s, raw_cy + h_len * 0.6],
            ])
            pts = self._xf(pts_raw, fcx, fcy, cos_a, sin_a)
            cv2.polylines(canvas, [_to_subpx(pts)], False, pal["furrow"], t_w, cv2.LINE_AA, _SHIFT)

    def _draw_nose(
        self,
        canvas: np.ndarray,
        raw_cx: float,
        raw_cy: float,
        params: FaceParams,
        s: float,
        fcx: float,
        fcy: float,
        cos_a: float,
        sin_a: float,
    ) -> None:
        """Draw a cute, delicate semi-human stylized nose (not realistic, not animal)."""
        pal = self._palette
        assert self._nose_blush_mask is not None
        nbh, nbw = self._nose_blush_mask.shape[:2]

        # Soft warm coral-peach nose tip tint
        cx_r, cy_r = self._xf_pt(raw_cx, raw_cy - 4.0 * s, fcx, fcy, cos_a, sin_a)
        _blend_color_mask(
            canvas,
            pal["nose_tint"],
            self._nose_blush_mask,
            int(round(cx_r - nbw * 0.5)),
            int(round(cy_r - nbh * 0.5)),
            _clamp(0.42 + params.nose_blush * 0.34, 0.25, 0.78),
        )

        # Tiny delicate highlight dot on upper-left of button tip
        hx, hy = self._xf_pt(raw_cx - 4.5 * s, raw_cy - 7.5 * s, fcx, fcy, cos_a, sin_a)
        cv2.circle(
            canvas,
            (int(round(hx * _SHIFT_SCALE)), int(round(hy * _SHIFT_SCALE))),
            max(1, int(round(3.6 * s * _SHIFT_SCALE))),
            pal["nose_hi"],
            -1,
            cv2.LINE_AA,
            _SHIFT,
        )

        # Minimal curved underside shadow arc
        nw = (16.0 + params.nose_scrunch * 3.0) * s
        nh = (6.0 - params.nose_scrunch * 2.5) * s
        p0 = np.array([raw_cx - nw, raw_cy + 1.0 * s])
        p1 = np.array([raw_cx - nw * 0.45, raw_cy + nh + 5.0 * s])
        p2 = np.array([raw_cx + nw * 0.45, raw_cy + nh + 5.0 * s])
        p3 = np.array([raw_cx + nw, raw_cy + 1.0 * s])
        arc = self._xf(_eval_cubic(p0, p1, p2, p3), fcx, fcy, cos_a, sin_a)
        u = np.linspace(0.0, 1.0, _BEZ_N, dtype=np.float32)
        thick = (1.6 + 2.8 * np.sin(u * math.pi)) * s
        _draw_tapered_stroke(canvas, arc, thick, pal["nose_arc"])

        # Cute horizontal scrunch creases on bridge when disgusted / angry
        if params.nose_scrunch > 0.35:
            sc = (params.nose_scrunch - 0.35) / 0.65
            for k, dy in enumerate((-15.0, -21.0)):
                w_line = (12.0 - k * 3.0) * s
                c_raw = np.array([
                    [raw_cx - w_line, raw_cy + dy * s],
                    [raw_cx, raw_cy + (dy + 2.5) * s],
                    [raw_cx + w_line, raw_cy + dy * s],
                ])
                c_pts = self._xf(c_raw, fcx, fcy, cos_a, sin_a)
                cv2.polylines(
                    canvas,
                    [_to_subpx(c_pts)],
                    False,
                    pal["nose_arc"],
                    max(1, int(round((1.4 + 1.4 * sc) * s))),
                    cv2.LINE_AA,
                    _SHIFT,
                )

    def _draw_mouth(
        self,
        canvas: np.ndarray,
        raw_cx: float,
        raw_cy: float,
        params: FaceParams,
        s: float,
        fcx: float,
        fcy: float,
        cos_a: float,
        sin_a: float,
    ) -> None:
        """Draw consistent-topology Bezier mouth co-blending emotion and viseme."""
        pal = self._palette
        vw = _clamp(params.viseme_weight, 0.0, 1.0)

        # Co-blend emotional mouth with active phonetic viseme
        openness = _lerp(params.mouth_open, params.viseme_open, vw)
        width_f = _lerp(params.mouth_width, params.viseme_width * (0.85 + 0.15 * params.mouth_width), vw)
        roundness = _lerp(params.mouth_round, params.viseme_round, vw)
        teeth = _lerp(params.mouth_upper_teeth, params.viseme_teeth, vw)
        tongue = _lerp(params.mouth_tongue, params.viseme_tongue, vw)
        lip_tuck = max(params.mouth_lip_tuck, params.viseme_lip_tuck * vw)
        closed_press = params.viseme_closed_press * vw
        smile = params.mouth_smile * (1.0 - vw * 0.52)
        skew = params.mouth_skew * (1.0 - vw * 0.65)
        wave = params.mouth_wave * (1.0 - vw * 0.85)
        dimple = params.mouth_dimple * (1.0 - vw * 0.65)

        half_w = 58.0 * s * width_f * (1.0 - 0.18 * roundness)
        open_h = (52.0 * s) * openness * (1.0 + 0.24 * roundness)
        cx = raw_cx + skew * 18.0 * s

        corner_lift_l = smile * 24.0 * s - skew * 11.0 * s
        corner_lift_r = smile * 24.0 * s + skew * 18.0 * s

        # Closed / narrow mouth path (smile, frown, smirk, wavy shy/confused, MBP pressed, FV tuck)
        if open_h < 6.0 * s:
            p0 = np.array([cx - half_w, raw_cy - corner_lift_l])
            p3 = np.array([cx + half_w, raw_cy - corner_lift_r])
            mid_drop = smile * 18.0 * s
            if wave > 0.15:
                # Charming wavy line for shy / confused / afraid
                pts_raw = []
                n = _BEZ_N
                for idx in range(n):
                    u = idx / (n - 1)
                    x = _lerp(p0[0], p3[0], u)
                    base_y = _lerp(p0[1], p3[1], u) + math.sin(u * math.pi) * mid_drop * 0.55
                    ripple = math.sin(u * math.pi * 3.0) * 6.8 * s * wave * math.sin(u * math.pi)
                    pts_raw.append([x, base_y + ripple])
                curve = self._xf(np.array(pts_raw, dtype=np.float32), fcx, fcy, cos_a, sin_a)
            else:
                p1 = np.array([cx - half_w * 0.42, raw_cy + mid_drop * 0.92])
                p2 = np.array([cx + half_w * 0.42, raw_cy + mid_drop * 0.92])
                curve = self._xf(_eval_cubic(p0, p1, p2, p3), fcx, fcy, cos_a, sin_a)

            u = np.linspace(0.0, 1.0, _BEZ_N, dtype=np.float32)
            base_t = 4.6 + 2.6 * closed_press
            thick = (base_t + 2.8 * np.sin(u * math.pi)) * s
            _draw_tapered_stroke(canvas, curve, thick, pal["mouth_line"])

            # Optional tiny teeth peek if FV / lip tuck is active
            if lip_tuck > 0.35 and teeth > 0.25:
                tw = half_w * 0.62
                th = 7.0 * s * teeth
                tp_raw = np.array([
                    [cx - tw, raw_cy - 1.0 * s],
                    [cx + tw, raw_cy - 1.0 * s],
                    [cx + tw * 0.85, raw_cy + th],
                    [cx - tw * 0.85, raw_cy + th],
                ], dtype=np.float32)
                tp = self._xf(tp_raw, fcx, fcy, cos_a, sin_a)
                cv2.fillPoly(canvas, [_to_subpx(tp)], pal["teeth"], lineType=cv2.LINE_AA, shift=_SHIFT)
                cv2.polylines(canvas, [_to_subpx(tp)], True, pal["mouth_line"], max(1, int(round(2.0 * s))), cv2.LINE_AA, _SHIFT)

            # Cute smile dimple ticks at corners (or pressed lip ticks for MBP)
            if closed_press > 0.45:
                for side in (-1.0, 1.0):
                    d_raw = np.array([
                        [cx + side * (half_w + 3.0 * s), raw_cy - 5.0 * s],
                        [cx + side * (half_w + 3.0 * s), raw_cy + 5.0 * s],
                    ], dtype=np.float32)
                    dp = self._xf(d_raw, fcx, fcy, cos_a, sin_a)
                    cv2.polylines(
                        canvas,
                        [_to_subpx(dp)],
                        False,
                        pal["mouth_line"],
                        max(1, int(round(2.4 * s))),
                        cv2.LINE_AA,
                        _SHIFT,
                    )
            elif dimple > 0.22 and smile > 0.25:
                for side, lift in ((-1.0, corner_lift_l), (1.0, corner_lift_r)):
                    if lift > 5.0 * s:
                        d_raw = np.array([
                            [cx + side * (half_w + 5.0 * s), raw_cy - lift - 6.0 * s],
                            [cx + side * (half_w + 9.0 * s), raw_cy - lift + 1.5 * s],
                        ], dtype=np.float32)
                        dp = self._xf(d_raw, fcx, fcy, cos_a, sin_a)
                        cv2.polylines(
                            canvas,
                            [_to_subpx(dp)],
                            False,
                            pal["mouth_line"],
                            max(1, int(round((2.0 + 1.6 * dimple) * s))),
                            cv2.LINE_AA,
                            _SHIFT,
                        )
            return

        # Open mouth path (consistent Bezier upper + lower lips)
        p_l = np.array([cx - half_w, raw_cy - corner_lift_l * 0.52])
        p_r = np.array([cx + half_w, raw_cy - corner_lift_r * 0.52])

        upper_arch = (open_h * (0.48 * roundness - 0.14 * max(0.0, smile)) + 4.0 * s)
        # Keep top edge slightly bowed upward on O/OO/surprise, flatter on happy grin
        top_y_l = raw_cy - upper_arch - corner_lift_l * 0.16
        top_y_r = raw_cy - upper_arch - corner_lift_r * 0.16
        if smile < -0.25:
            # Tense/sad open mouth arches higher in the center
            top_y_l -= (-smile) * 8.0 * s
            top_y_r -= (-smile) * 8.0 * s

        p_u1 = np.array([cx - half_w * _lerp(0.45, 0.72, roundness), top_y_l])
        p_u2 = np.array([cx + half_w * _lerp(0.45, 0.72, roundness), top_y_r])

        bot_drop = open_h * (1.02 + 0.20 * roundness) + max(0.0, smile) * 14.0 * s
        if smile < -0.25:
            bot_drop = open_h * 0.78
        p_d1 = np.array([cx + half_w * _lerp(0.48, 0.74, roundness), raw_cy + bot_drop])
        p_d2 = np.array([cx - half_w * _lerp(0.48, 0.74, roundness), raw_cy + bot_drop])

        upper_raw = _eval_cubic(p_l, p_u1, p_u2, p_r)
        lower_raw = _eval_cubic(p_r, p_d1, p_d2, p_l)

        upper_pts = self._xf(upper_raw, fcx, fcy, cos_a, sin_a)
        lower_pts = self._xf(lower_raw, fcx, fcy, cos_a, sin_a)
        cavity_pts = np.concatenate([upper_pts, lower_pts[1:-1]], axis=0)

        ch, cw = canvas.shape[:2]
        min_xy = np.floor(cavity_pts.min(axis=0)).astype(int) - 6
        max_xy = np.ceil(cavity_pts.max(axis=0)).astype(int) + 6
        rx0 = max(0, int(min_xy[0]))
        ry0 = max(0, int(min_xy[1]))
        rx1 = min(cw, int(max_xy[0]))
        ry1 = min(ch, int(max_xy[1]))
        if rx1 <= rx0 or ry1 <= ry0:
            return

        local_poly = cavity_pts - np.array([rx0, ry0], dtype=np.float32)
        mask_u8 = np.zeros((ry1 - ry0, rx1 - rx0), dtype=np.uint8)
        cv2.fillPoly(mask_u8, [_to_subpx(local_poly)], 255, lineType=cv2.LINE_AA, shift=_SHIFT)
        mask_f = mask_u8.astype(np.float32) * (1.0 / 255.0)
        mask_3 = mask_f[:, :, None]

        roi_bg = canvas[ry0:ry1, rx0:rx1].copy()
        mouth_layer = np.empty_like(roi_bg)
        mouth_layer[:] = pal["mouth_cavity"]

        # Clipped cute pink tongue nestled at the bottom of the cavity
        if tongue > 0.08:
            angle = math.atan2(sin_a, cos_a)
            t_rx = half_w * (0.64 + 0.14 * tongue)
            t_ry = max(6.0 * s, open_h * (0.48 + 0.24 * tongue))
            tc_raw = np.array([[cx, raw_cy + open_h * 0.86 + 6.0 * s]], dtype=np.float32)
            tc_pt = self._xf(tc_raw, fcx, fcy, cos_a, sin_a)[0]
            tx = int(round((tc_pt[0] - rx0) * _SHIFT_SCALE))
            ty = int(round((tc_pt[1] - ry0) * _SHIFT_SCALE))
            cv2.ellipse(
                mouth_layer,
                (tx, ty),
                (max(2, int(round(t_rx * _SHIFT_SCALE))), max(2, int(round(t_ry * _SHIFT_SCALE)))),
                math.degrees(angle),
                0, 360,
                pal["tongue"],
                -1,
                cv2.LINE_AA,
                _SHIFT,
            )
            # Soft tongue highlight crest
            cv2.ellipse(
                mouth_layer,
                (tx, int(round((tc_pt[1] - ry0 - t_ry * 0.26) * _SHIFT_SCALE))),
                (max(1, int(round(t_rx * 0.56 * _SHIFT_SCALE))), max(1, int(round(t_ry * 0.22 * _SHIFT_SCALE)))),
                math.degrees(angle),
                0, 360,
                pal["tongue_hi"],
                -1,
                cv2.LINE_AA,
                _SHIFT,
            )

        # Clipped crisp white upper teeth strip
        if teeth > 0.12 and roundness < 0.72:
            th_depth = min(open_h * (0.62 if lip_tuck > 0.5 else 0.50), (10.0 + 11.0 * teeth) * s)
            tw_half = half_w * 0.90
            t_raw = np.array([
                [cx - tw_half, min(top_y_l, raw_cy) - 10.0 * s],
                [cx + tw_half, min(top_y_r, raw_cy) - 10.0 * s],
                [cx + tw_half * 0.90, (top_y_r * 0.5 + raw_cy * 0.5) + th_depth],
                [cx - tw_half * 0.90, (top_y_l * 0.5 + raw_cy * 0.5) + th_depth],
            ], dtype=np.float32)
            t_pts = self._xf(t_raw, fcx, fcy, cos_a, sin_a) - np.array([rx0, ry0], dtype=np.float32)
            cv2.fillPoly(mouth_layer, [_to_subpx(t_pts)], pal["teeth"], lineType=cv2.LINE_AA, shift=_SHIFT)
            if lip_tuck > 0.5:
                # Subtle lower lip tuck highlight edge for unmistakable FV sound
                cv2.polylines(
                    mouth_layer,
                    [_to_subpx(t_pts[2:4])],
                    False,
                    pal["mouth_line"],
                    max(1, int(round(2.2 * s))),
                    cv2.LINE_AA,
                    _SHIFT,
                )

        blended_roi = mouth_layer.astype(np.float32) * mask_3 + roi_bg.astype(np.float32) * (1.0 - mask_3)
        canvas[ry0:ry1, rx0:rx1] = np.clip(np.round(blended_roi), 0, 255).astype(np.uint8)

        # Clean warm lip outline
        cv2.polylines(
            canvas,
            [_to_subpx(cavity_pts)],
            True,
            pal["mouth_line"],
            max(2, int(round(4.6 * s))),
            cv2.LINE_AA,
            _SHIFT,
        )

        # Soft lower-lip highlight crescent beneath open mouth
        hi_raw = np.array([
            [cx - half_w * 0.34, raw_cy + bot_drop * 0.82 + 9.0 * s],
            [cx, raw_cy + bot_drop * 0.82 + 12.0 * s],
            [cx + half_w * 0.34, raw_cy + bot_drop * 0.82 + 9.0 * s],
        ], dtype=np.float32)
        hi_pts = self._xf(hi_raw, fcx, fcy, cos_a, sin_a)
        cv2.polylines(
            canvas,
            [_to_subpx(hi_pts)],
            False,
            pal["nose_hi"],
            max(1, int(round(2.4 * s))),
            cv2.LINE_AA,
            _SHIFT,
        )

    def _draw_sweat_drop(
        self,
        canvas: np.ndarray,
        raw_cx: float,
        raw_cy: float,
        strength: float,
        s: float,
        fcx: float,
        fcy: float,
        cos_a: float,
        sin_a: float,
    ) -> None:
        pal = self._palette
        cx, cy = self._xf_pt(raw_cx, raw_cy, fcx, fcy, cos_a, sin_a)
        r = (9.0 + 6.0 * strength) * s
        drop = np.array([
            [cx, cy - r * 1.55],
            [cx + r * 0.92, cy + r * 0.15],
            [cx + r * 0.65, cy + r * 0.95],
            [cx, cy + r * 1.15],
            [cx - r * 0.65, cy + r * 0.95],
            [cx - r * 0.92, cy + r * 0.15],
        ], dtype=np.float32)
        overlay = canvas.copy()
        cv2.fillPoly(overlay, [_to_subpx(drop)], pal["sweat"], lineType=cv2.LINE_AA, shift=_SHIFT)
        cv2.polylines(overlay, [_to_subpx(drop)], True, pal["iris_top"], max(1, int(round(1.6 * s))), cv2.LINE_AA, _SHIFT)
        cv2.circle(
            overlay,
            (int(round((cx - r * 0.28) * _SHIFT_SCALE)), int(round((cy + r * 0.10) * _SHIFT_SCALE))),
            max(1, int(round(r * 0.24 * _SHIFT_SCALE))),
            pal["sclera"],
            -1,
            cv2.LINE_AA,
            _SHIFT,
        )
        alpha = _clamp(strength * 0.85, 0.2, 0.9)
        canvas[:] = cv2.addWeighted(overlay, alpha, canvas, 1.0 - alpha, 0)
