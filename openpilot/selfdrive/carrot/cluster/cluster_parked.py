"""The plain screen while the car is parked and no phone navigation is connected (user, 2026-12-22).

A large clock on a soft blue backdrop, the last drive and the comma's readings on the right, and a note that the phone's
navigation is not connected. It never shows while the car can move: any gear but P, or any speed, keeps the driving
dashboard with its speed. Only readings this car really sends are shown (the Bolt sends no outside temperature).
The backdrop is one small picture, so a frame costs a texture and a few lines of text.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass
from pathlib import Path

from cluster_config import DESIGN_HEIGHT, DESIGN_WIDTH, kst_time_tuple

BACKDROP_PATH = Path(__file__).resolve().parent / "assets" / "ambient" / "parked-backdrop.png"
WEEKDAYS = "월화수목금토일"
STATUS_TEXT = "폰 내비 연결 안 됨"
MIN_TRIP_M = 100.0

WHITE = (255, 255, 255)
SOFT = (214, 224, 242)
DIM = (170, 186, 216)
AMBER = (255, 186, 92)
PILL_FILL = (190, 210, 245, 34)

LEFT_X = 96.0
CLOCK_SIZE, AMPM_SIZE, CLOCK_CY = 232.0, 80.0, 222.0
COLON_RAISE = 0.065        # of the clock size: the colon sits on the digits' middle, not on their baseline
DATE_SIZE, DATE_CY = 42.0, 358.0
PILL_CY, PILL_H, PILL_SIZE = 58.0, 50.0, 28.0
# the readings' card: its top and bottom line up with the clock's digits and the date
CARD_X, CARD_W, CARD_TOP, CARD_BOTTOM, CARD_R, CARD_PAD = 1236.0, 588.0, 126.0, 382.0, 36.0, 40.0
CARD_SPLIT = 262.0         # the hairline between the drive and the comma's readings
CARD_SHORT_TOP = 246.0     # no drive to show: only the lower part
CARD_FILL, CARD_EDGE, HAIRLINE = (206, 222, 250, 26), (226, 236, 255, 46), (214, 226, 250, 40)
SHADOW = (10, 18, 40)
BIG_FONT_PX, SMALL_FONT_PX = 220, 84


@dataclass(frozen=True, slots=True)
class ParkedReadings:
    battery_v: float | None = None
    comma_temp_c: float | None = None
    trip_m: float = 0.0
    trip_s: float = 0.0


@dataclass(frozen=True, slots=True)
class ParkedText:
    ampm: str
    clock: str
    date: str
    trip: tuple[str, str] | None          # distance, duration
    readings: tuple[tuple[str, str], ...]   # (label, value), left to right


def _finite(value) -> bool:
    return isinstance(value, (int, float)) and math.isfinite(value)


def parked(state) -> bool:
    """P, or the ignition off with no gear reported; and standing still. Anything unknown means driving."""
    speed = getattr(state, "speed_kph", None)
    if not _finite(speed) or abs(speed) >= 1.0:
        return False
    gear = str(getattr(state, "gear_text", None) or "").strip().upper()
    return gear == "P" or (not gear and not getattr(state, "onroad", False))


def duration_text(seconds: float) -> str:
    minutes = max(1, int(seconds // 60))
    return f"{minutes}분" if minutes < 60 else f"{minutes // 60}시간 {minutes % 60}분"


def parked_text(readings: ParkedReadings, now: float | None = None) -> ParkedText:
    t = kst_time_tuple(time.time() if now is None else now)
    trip = None
    if _finite(readings.trip_m) and readings.trip_m >= MIN_TRIP_M:
        seconds = readings.trip_s if _finite(readings.trip_s) else 0.0
        trip = (f"{readings.trip_m / 1000.0:.1f}km", duration_text(seconds) if seconds > 0.0 else "")
    values = []
    if _finite(readings.comma_temp_c):
        values.append(("comma", f"{readings.comma_temp_c:.0f}°C"))
    if _finite(readings.battery_v):
        values.append(("보조 배터리", f"{readings.battery_v:.1f}V"))
    return ParkedText("오전" if t.tm_hour < 12 else "오후", f"{t.tm_hour % 12 or 12}:{t.tm_min:02d}",
                      f"{t.tm_mon}월 {t.tm_mday}일 {WEEKDAYS[t.tm_wday]}요일", trip, tuple(values))


GLYPHS = "".join(sorted(set("".join(chr(c) for c in range(32, 127)) + "오전오후월일요시간분최근주행보조배터리°" + WEEKDAYS + STATUS_TEXT)))


def card_box(text: ParkedText) -> tuple[float, float] | None:
    """The card's top and bottom, or None with nothing to put on it."""
    if text.trip is not None:
        return CARD_TOP, CARD_BOTTOM if text.readings else CARD_SPLIT
    return (CARD_SHORT_TOP, CARD_BOTTOM) if text.readings else None


class ParkedScreenMixin:
    parked_readings = ParkedReadings()
    _parked_fonts = None
    _parked_backdrop = None
    _parked_failed = False

    def _parked_load(self, rl) -> bool:
        if self._parked_fonts is not None:
            return True
        from cluster_layout2_draw import release_cluster_glyphs   # needs pyray, which the tests do not have

        points = rl.ffi.new("int[]", [ord(c) for c in GLYPHS])
        fonts = {}
        for name, weight, size in (("big", "bold", BIG_FONT_PX), ("small", "semibold", SMALL_FONT_PX)):
            path = self._AMBIENT_FONT_PATHS[weight]
            font = rl.load_font_ex(str(path), size, rl.ffi.cast("int *", points), len(GLYPHS))
            if font.texture.id <= 0 or font.glyphCount < len(GLYPHS):
                raise RuntimeError(f"font {path.name}")
            release_cluster_glyphs(font)
            rl.set_texture_filter(font.texture, rl.TextureFilter.TEXTURE_FILTER_BILINEAR)
            fonts[name] = font
        self._text_measure_cache.clear()
        self._parked_backdrop = self._load_icon_texture(BACKDROP_PATH, "Parked backdrop")
        if self._parked_backdrop is None:
            raise RuntimeError("parked backdrop missing")
        rl.set_texture_wrap(self._parked_backdrop, rl.TextureWrap.TEXTURE_WRAP_CLAMP)
        self._parked_fonts = fonts
        return True

    def _close_parked_resources(self, rl) -> None:
        fonts, self._parked_fonts = self._parked_fonts, None
        backdrop, self._parked_backdrop = self._parked_backdrop, None
        for font in (fonts or {}).values():
            rl.unload_font(font)
        if backdrop is not None:
            rl.unload_texture(backdrop)

    def _draw_parked_card(self, rl, top: float, bottom: float) -> None:
        """A pane of frosted glass: a soft shadow below it, a faint fill and a lit edge."""
        def pane(grow, drop, color):
            rect = rl.Rectangle(CARD_X - grow, top - grow + drop, CARD_W + 2.0 * grow, bottom - top + 2.0 * grow)
            rl.draw_rectangle_rounded(rect, min(1.0, 2.0 * (CARD_R + grow) / rect.height), 12, rl.Color(*color))

        for grow in (18.0, 12.0, 6.0, 1.0):
            pane(grow, 10.0, (*SHADOW, 11))
        pane(0.0, 0.0, CARD_FILL)
        rect = rl.Rectangle(CARD_X, top, CARD_W, bottom - top)
        self._draw_rounded_rect_lines_safe(rect, min(1.0, 2.0 * CARD_R / rect.height), 12, 1.5, rl.Color(*CARD_EDGE))

    def _draw_parked_screen(self, rl, state) -> bool:
        """True once drawn. Any failure leaves the usual dashboard in its place from then on."""
        if self._parked_failed or not parked(state):
            return False
        try:
            self._parked_load(rl)
            text = parked_text(self.parked_readings)
            tex, origin, white = self._parked_backdrop, rl.Vector2(0.0, 0.0), rl.Color(255, 255, 255, 255)
            rl.draw_texture_pro(tex, rl.Rectangle(0.0, 0.0, float(tex.width), float(tex.height)),
                                rl.Rectangle(0.0, 0.0, float(DESIGN_WIDTH), float(DESIGN_HEIGHT)), origin, 0.0, white)
            big, small = self._parked_fonts["big"], self._parked_fonts["small"]
            width = lambda font, s, size: self._measure_text_with_font(font, s, size, 0.0)[0]

            def put(font, s, x, cy, size, color, right=False, shadow=0.0):
                if right:
                    x -= width(font, s, size)
                for spread, alpha in ((1.0, 30), (0.55, 34)) if shadow else ():
                    rl.draw_text_ex(font, s, rl.Vector2(x + shadow * spread * 0.4, cy - size * 0.5 + shadow * spread), size, 0.0,
                                    rl.Color(*SHADOW, alpha))
                rl.draw_text_ex(font, s, rl.Vector2(x, cy - size * 0.5), size, 0.0, rl.Color(*color, 255))
                return x + width(font, s, size)

            hour, minute = text.clock.split(":")
            x = put(big, text.ampm, LEFT_X, CLOCK_CY + (CLOCK_SIZE - AMPM_SIZE) * 0.30, AMPM_SIZE, SOFT, shadow=5.0) + 28.0
            x = put(big, hour, x, CLOCK_CY, CLOCK_SIZE, WHITE, shadow=10.0)
            x = put(big, ":", x, CLOCK_CY - CLOCK_SIZE * COLON_RAISE, CLOCK_SIZE, WHITE, shadow=10.0)
            put(big, minute, x, CLOCK_CY, CLOCK_SIZE, WHITE, shadow=10.0)
            put(small, text.date, LEFT_X + 4.0, DATE_CY, DATE_SIZE, SOFT)

            box = card_box(text)
            if box is not None:
                self._draw_parked_card(rl, *box)
                left, right_x = CARD_X + CARD_PAD, CARD_X + CARD_W - CARD_PAD
                if text.trip is not None:
                    distance, duration = text.trip
                    mid = (CARD_TOP + CARD_SPLIT) * 0.5
                    put(small, "최근 주행", left, mid - (23.0 if duration else 0.0), 36.0, WHITE)
                    if duration:
                        put(small, duration, left, mid + 24.0, 34.0, DIM)
                    put(big, distance, right_x, mid, 92.0, WHITE, right=True)
                    if text.readings:
                        rl.draw_rectangle_rec(rl.Rectangle(left, CARD_SPLIT - 1.0, CARD_W - 2.0 * CARD_PAD, 2.0), rl.Color(*HAIRLINE))
                top = CARD_SPLIT if text.trip is not None else CARD_SHORT_TOP
                for k, (label, value) in enumerate(text.readings):
                    x = left + k * (CARD_W - 2.0 * CARD_PAD) * 0.5
                    put(small, label, x, (top + CARD_BOTTOM) * 0.5 - 24.0, 28.0, DIM)
                    put(small, value, x, (top + CARD_BOTTOM) * 0.5 + 16.0, 46.0, WHITE)

            w = width(small, STATUS_TEXT, PILL_SIZE) + 82.0
            x = DESIGN_WIDTH * 0.5 - w * 0.5
            rl.draw_rectangle_rounded(rl.Rectangle(x, PILL_CY - PILL_H * 0.5, w, PILL_H), 1.0, 16, rl.Color(*PILL_FILL))
            rl.draw_circle_v(rl.Vector2(x + 32.0, PILL_CY), 8.0, rl.Color(*AMBER, 255))
            put(small, STATUS_TEXT, x + 54.0, PILL_CY, PILL_SIZE, WHITE)
            return True
        except Exception as exc:
            self._parked_failed = True
            print(f"parked screen off, using the dashboard: {exc}", flush=True)
            return False
