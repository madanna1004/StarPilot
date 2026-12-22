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
PILL_FILL = (235, 242, 255, 36)

LEFT_X, RIGHT_X = 96.0, 1824.0
CLOCK_SIZE, AMPM_SIZE, CLOCK_CY, AMPM_GAP = 290.0, 96.0, 212.0, 30.0
COLON_RAISE = 0.065        # of the clock size: the colon sits on the digits' middle, not on their baseline
DATE_SIZE, DATE_CY = 46.0, 392.0
PILL_CY, PILL_H, PILL_SIZE = 58.0, 50.0, 28.0
TRIP_LABEL_CY, TRIP_CY, TRIP_TIME_CY = 140.0, 216.0, 292.0
TRIP_SIZE, TRIP_LABEL_SIZE = 112.0, 38.0
VALUE_SIZE, LABEL_SIZE, VALUE_CY, LABEL_GAP, VALUE_GAP = 40.0, 28.0, 390.0, 14.0, 52.0
SHADOW = (20, 32, 62)
BIG_FONT_PX, SMALL_FONT_PX = 300, 84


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
BIG_GLYPHS = "0123456789:.km오전후"      # the clock and the distance: a small set, since each glyph is large


class ParkedScreenMixin:
    parked_readings = ParkedReadings()
    _parked_fonts = None
    _parked_backdrop = None
    _parked_failed = False

    def _parked_load(self, rl) -> bool:
        if self._parked_fonts is not None:
            return True
        from cluster_layout2_draw import release_cluster_glyphs   # needs pyray, which the tests do not have

        fonts = {}
        for name, weight, size, glyphs in (("big", "bold", BIG_FONT_PX, BIG_GLYPHS), ("small", "semibold", SMALL_FONT_PX, GLYPHS)):
            path = self._AMBIENT_FONT_PATHS[weight]
            points = rl.ffi.new("int[]", [ord(c) for c in glyphs])
            font = rl.load_font_ex(str(path), size, rl.ffi.cast("int *", points), len(glyphs))
            if font.texture.id <= 0 or font.glyphCount < len(glyphs):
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
                for spread, alpha in ((1.0, 26), (0.55, 30)) if shadow else ():
                    rl.draw_text_ex(font, s, rl.Vector2(x + shadow * spread * 0.4, cy - size * 0.5 + shadow * spread), size, 0.0,
                                    rl.Color(*SHADOW, alpha))
                rl.draw_text_ex(font, s, rl.Vector2(x, cy - size * 0.5), size, 0.0, rl.Color(*color, 255))
                return x + width(font, s, size)

            hour, minute = text.clock.split(":")
            x = put(big, text.ampm, LEFT_X, CLOCK_CY + (CLOCK_SIZE - AMPM_SIZE) * 0.30, AMPM_SIZE, SOFT, shadow=5.0) + AMPM_GAP
            x = put(big, hour, x, CLOCK_CY, CLOCK_SIZE, WHITE, shadow=9.0)
            x = put(big, ":", x, CLOCK_CY - CLOCK_SIZE * COLON_RAISE, CLOCK_SIZE, WHITE, shadow=9.0)
            put(big, minute, x, CLOCK_CY, CLOCK_SIZE, WHITE, shadow=9.0)
            put(small, text.date, LEFT_X + 4.0, DATE_CY, DATE_SIZE, SOFT)

            if text.trip is not None:
                distance, duration = text.trip
                put(small, "최근 주행", RIGHT_X, TRIP_LABEL_CY, TRIP_LABEL_SIZE, SOFT, right=True)
                put(big, distance, RIGHT_X, TRIP_CY, TRIP_SIZE, WHITE, right=True)
                if duration:
                    put(small, duration, RIGHT_X, TRIP_TIME_CY, TRIP_LABEL_SIZE, SOFT, right=True)
            x = RIGHT_X
            for label, value in reversed(text.readings):
                put(small, value, x, VALUE_CY, VALUE_SIZE, WHITE, right=True)
                x -= width(small, value, VALUE_SIZE) + LABEL_GAP
                put(small, label, x, VALUE_CY + 2.0, LABEL_SIZE, DIM, right=True)
                x -= width(small, label, LABEL_SIZE) + VALUE_GAP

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
