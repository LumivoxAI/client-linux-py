"""Sample conversation effects on equally spaced RGB zones, independent of USB."""

import math
from typing import Literal
from functools import lru_cache
from dataclasses import dataclass

_PURPLE = 0x9C28FF
_BLUE = 0x26CFFF

# Frame counts at 110 ms. Steady modes repeat; finite effects yield to current state.
PERIOD = 0.11
_PULSE = 9
DURATION = {"wake": 6, "fade": 6, "error": 3 * _PULSE}


@dataclass(frozen=True, slots=True)
class Frame:
    effect: Literal["ring", "solid", "off"]
    colors: tuple[int, ...] = ()


def _scale(color: int, gain: float) -> int:
    return sum(round(((color >> shift) & 255) * gain) << shift for shift in (16, 8, 0))


def render(mode: str, step: int, level: float, zones: int, previous: tuple[int, ...] = ()) -> Frame:
    if mode == "off":
        return Frame("off")
    if mode == "ready":
        gain = 0.825 + 0.175 * math.cos(math.tau * (step % 40) / 40)
        return Frame("solid", (_scale(_PURPLE, gain),))
    if mode == "fade":
        gain = 0.5 + 0.5 * math.cos(math.pi * (step + 1) / (DURATION[mode] + 1))
        return Frame("ring", tuple(_scale(c, gain) for c in previous))
    if mode == "error":
        gain = 0.54 - 0.46 * math.cos(math.tau * (step % _PULSE) / _PULSE)
        return Frame("ring", (_scale(0xFF0000, gain),) * zones)
    if mode == "wake":
        gain = 0.5 - 0.5 * math.cos(math.pi * (step + 1) / DURATION[mode])
        return Frame("ring", (_scale(_PURPLE, gain),) * zones)
    if mode == "waiting":
        head, remainder = divmod((step % 30) * zones, 30)
        fraction = remainder / 30
        sector = _sector(zones)
        return Frame(
            "ring",
            tuple(_mix(sector[(head - i) % zones], sector[(head + 1 - i) % zones], fraction) for i in range(zones)),
        )
    # Widen the highlights with voice level without switching individual pixels on or off.
    lobes = 2 if mode == "speaking" else 1
    reach = 0.24 + 0.52 * level
    base = _scale(_PURPLE, 0.51 + 0.48 * level if mode == "speaking" else 0.55 + 0.40 * level)
    accent = _scale(_BLUE, 0.568 + 0.432 * level if mode == "speaking" else 0.64 + 0.36 * level)
    return Frame(
        "ring", tuple(_mix(base, accent, _blend(abs((2 * i * lobes / zones + 1) % 2 - 1), reach)) for i in range(zones))
    )


@lru_cache(maxsize=2)
def _sector(zones: int) -> tuple[int, ...]:
    return (_BLUE, *(_scale(_PURPLE, max(0.0, 1 - 2 * i / zones) ** 2) for i in range(1, zones)))


def _blend(distance: float, reach: float) -> float:
    x = min(1.0, max(0.0, 0.5 + (reach - distance) / 0.6))
    return x * x * (3 - 2 * x)


def _mix(a: int, b: int, weight: float) -> int:
    return sum(
        round(((a >> shift) & 255) * (1 - weight) + ((b >> shift) & 255) * weight) << shift for shift in (16, 8, 0)
    )
