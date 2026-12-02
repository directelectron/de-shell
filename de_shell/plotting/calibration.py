"""
calibration.py — what one pixel measures, decided once.

Pure numpy. The spectrum (``fft``) and the measure tools both need to tell a
real pixel size from a missing one and to spell a unit one way; they take the
answer from here so the two can never disagree about it.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

#: Spellings of a unit, folded to the one the labels use.
UNIT_ALIASES = {
    "um": "µm", "μm": "µm", "micron": "µm",
    "A": "Å", "Å": "Å", "angstrom": "Å",
    "1/nm": "nm⁻¹", "nm^-1": "nm⁻¹", "1/um": "µm⁻¹", "um^-1": "µm⁻¹", "μm⁻¹": "µm⁻¹",
    "1/A": "Å⁻¹", "A^-1": "Å⁻¹", "Å⁻¹": "Å⁻¹", "1/px": "px⁻¹",
}

#: The superscript that marks a reciprocal unit.
RECIPROCAL = "⁻¹"

#: The unit of an uncalibrated image, and of its spectrum.
PIXELS = "px"
CYCLES_PER_PIXEL = PIXELS + RECIPROCAL


def unit_name(unit) -> str:
    """*unit* in the spelling the labels use; ``""`` for none."""
    if unit is None:
        return ""
    unit = str(unit).strip()
    return UNIT_ALIASES.get(unit, unit)


def is_reciprocal(unit) -> bool:
    return unit_name(unit).endswith(RECIPROCAL)


def reciprocal_of(unit) -> str:
    """The unit of a frequency in *unit*: ``nm`` → ``nm⁻¹``, ``nm⁻¹`` → ``nm``."""
    name = unit_name(unit)
    if name.endswith(RECIPROCAL):
        return name[:-len(RECIPROCAL)]
    return name + RECIPROCAL


def pixel_size_pair(scale, unit) -> tuple[float, float] | None:
    """``(along rows, along columns)``, or None when *scale* and *unit* are not
    a calibration.

    None, zero, negative and non-finite sizes are not calibrations — a header
    never filled in reads 0.0, and a label in nm over it would be wrong by an
    unknown factor. Nor is a size with no unit, nor one in pixels: a number
    with no unit is not a length, and the unit is never guessed.
    """
    name = unit_name(unit)
    if scale is None or name in ("", PIXELS):
        return None
    try:
        pair = np.broadcast_to(np.asarray(scale, dtype=float), (2,))
    except (TypeError, ValueError):
        return None
    if not np.all(np.isfinite(pair)) or np.any(pair <= 0):
        return None
    return float(pair[0]), float(pair[1])


@dataclass(frozen=True)
class Calibration:
    """What one pixel of a figure measures.

    scale
        ``(along rows, along columns)`` in ``unit`` per pixel.
    unit
        In the labels' spelling.
    origin
        ``(row, column)`` of the coordinate's zero, for a picture that has one
        that matters — a spectrum's zero frequency (``Spectrum.center``). None
        when the coordinate is only a length.
    """
    scale: tuple[float, float]
    unit: str
    origin: tuple[float, float] | None = None

    @classmethod
    def of(cls, scale, unit, origin=None) -> Calibration | None:
        """A calibration, or None when *scale* and *unit* do not make one (see
        :func:`pixel_size_pair`)."""
        pair = pixel_size_pair(scale, unit)
        if pair is None:
            return None
        if origin is not None:
            row, column = (float(value) for value in origin)
            origin = (row, column)
        return cls(pair, unit_name(unit), origin)
