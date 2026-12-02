"""
measure.py — what a ruler or a ring on an image reads, in the image's units.

Two tools, each a draggable widget plus a label that follows it:

* **The ruler** (a line) reads the length between its ends.
* **The ring** (a circle) reads its radius. On a power spectrum that radius is
  a spatial frequency, and the label also gives the spacing it belongs to,
  ``d = 1/r``, which is what DE-MC's ring shows
  (``DEServerGUI/Controls/ImageControl.xaml.cs:850``).

The arithmetic is pure and lives in functions here; :class:`Measurement` ties
one widget to its label on a figure, and ``FigureView.measure_line`` and
``measure_ring`` make them.

**An image without a calibration reads in pixels, never in nm.** A
:class:`Calibration` exists only for a finite, positive pixel size with a
unit; anything else — a header never filled in (0.0), a NaN, no unit — is no
calibration, and the label says ``px``. A label in nm over a guessed scale is
worse than one in pixels, because nothing about it looks wrong.

**Pixels need not be square.** A length is measured along each axis in its own
scale. A ring is a circle in pixels, so with non-square pixels it is an
ellipse in length, and its label gives the two radii as a range rather than
one number that is true along neither axis.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass

import numpy as np

log = logging.getLogger(__name__)

#: How far the two radii of a ring may differ, as a fraction, and still be
#: labelled as one number. ``fft.spectrum``'s crop leaves its two scales within one
#: pixel's rounding of each other, well inside this.
ISOTROPIC_TOLERANCE = 0.01

#: Spellings of a unit, folded to the one the labels use.
UNIT_ALIASES = {
    "um": "µm", "μm": "µm", "micron": "µm",
    "A": "Å", "Å": "Å", "angstrom": "Å",
    "1/nm": "nm⁻¹", "nm^-1": "nm⁻¹", "1/um": "µm⁻¹", "um^-1": "µm⁻¹",
    "1/A": "Å⁻¹", "A^-1": "Å⁻¹", "1/px": "px⁻¹",
}

#: Lengths, in nm. A length is relabelled in the largest of nm, µm and mm that
#: keeps it at one or more, so a ruler across a montage reads 3.20 µm rather
#: than 3200 nm.
LENGTHS_NM = {"pm": 1e-3, "Å": 0.1, "nm": 1.0, "µm": 1e3, "mm": 1e6, "m": 1e9}
LENGTH_LADDER = ("nm", "µm", "mm")

#: The superscript that marks a reciprocal unit.
RECIPROCAL = "⁻¹"

#: The unit of an uncalibrated image.
PIXELS = "px"


def unit_name(unit: str) -> str:
    """*unit* in the spelling the labels use."""
    unit = str(unit).strip()
    return UNIT_ALIASES.get(unit, unit)


@dataclass(frozen=True)
class Calibration:
    """The size of one pixel: ``scale`` in ``unit``, ``(along rows, along columns)``."""
    scale: tuple[float, float]
    unit: str

    @classmethod
    def of(cls, scale, unit: str | None) -> Calibration | None:
        """A calibration, or None when *scale* and *unit* do not make one.

        None, zero, negative and non-finite scales are not calibrations; nor is
        a missing unit, nor ``px`` (a pixel per pixel says nothing).
        """
        if scale is None or not unit:
            return None
        name = unit_name(unit)
        if name in ("", PIXELS):
            return None
        try:
            pair = np.broadcast_to(np.asarray(scale, dtype=float), (2,))
        except (TypeError, ValueError):
            return None
        if not np.all(np.isfinite(pair)) or np.any(pair <= 0):
            return None
        return cls((float(pair[0]), float(pair[1])), name)


def unit_of(calibration: Calibration | None) -> str:
    return calibration.unit if calibration is not None else PIXELS


def line_length(x1: float, y1: float, x2: float, y2: float,
                calibration: Calibration | None) -> float:
    """The length from ``(x1, y1)`` to ``(x2, y2)`` (image coordinates), in
    the calibration's unit, or pixels without one."""
    row_scale, column_scale = calibration.scale if calibration is not None else (1.0, 1.0)
    return math.hypot((y2 - y1) * row_scale, (x2 - x1) * column_scale)


def ring_radii(radius: float, calibration: Calibration | None) -> tuple[float, float]:
    """A ring of *radius* pixels, ``(along rows, along columns)`` in the
    calibration's unit, or pixels without one."""
    row_scale, column_scale = calibration.scale if calibration is not None else (1.0, 1.0)
    return abs(radius) * row_scale, abs(radius) * column_scale


def three_figures(value: float) -> str:
    """*value* to three significant figures, never in exponent notation."""
    if not math.isfinite(value):
        return "—"
    if value == 0:
        return "0"
    decimals = max(0, 2 - math.floor(math.log10(abs(value))))
    return f"{value:.{decimals}f}"


def quantity(value: float, unit: str) -> str:
    """*value* in *unit* as a label, a length moved to a readable prefix."""
    unit = unit_name(unit)
    if unit in LENGTHS_NM:
        nanometers = value * LENGTHS_NM[unit]
        unit = next((name for name in reversed(LENGTH_LADDER)
                     if abs(nanometers) >= LENGTHS_NM[name]), LENGTH_LADDER[0])
        value = nanometers / LENGTHS_NM[unit]
    return f"{three_figures(value)} {unit}"


def quantity_range(low: float, high: float, unit: str) -> str:
    """Two values of one unit as ``low–high unit``, in the prefix of *high*."""
    unit = unit_name(unit)
    label = quantity(high, unit)
    shown_unit = label.split(" ", 1)[1]
    factor = LENGTHS_NM.get(unit, 1.0) / LENGTHS_NM.get(shown_unit, 1.0)
    return f"{three_figures(low * factor)}–{label}"


def is_reciprocal(unit: str) -> bool:
    return unit_name(unit).endswith(RECIPROCAL)


def line_label(length: float, calibration: Calibration | None) -> str:
    return quantity(length, unit_of(calibration))


def ring_label(radii: tuple[float, float], calibration: Calibration | None) -> str:
    """The radius, and on a spectrum the spacing ``1/r`` beside it.

    One number when the two radii agree within :data:`ISOTROPIC_TOLERANCE`,
    otherwise both as a range.
    """
    unit = unit_of(calibration)
    low, high = sorted(radii)
    isotropic = high <= low * (1 + ISOTROPIC_TOLERANCE)
    if isotropic:
        radius = quantity((low + high) / 2, unit)
    else:
        radius = quantity_range(low, high, unit)
    if not is_reciprocal(unit):
        return f"r {radius}"
    if low <= 0:
        return radius
    spacing_unit = unit[:-len(RECIPROCAL)]
    if isotropic:
        spacing = quantity(2 / (low + high), spacing_unit)
    else:
        spacing = quantity_range(1 / high, 1 / low, spacing_unit)
    return f"{radius} · d {spacing}"


def label_anchor(x: float, y: float, shape: tuple[int, int] | None
                 ) -> tuple[tuple[float, float], str, str]:
    """Where a label at ``(x, y)`` goes, and which way it reads.

    The anchor is held inside the image, and the text extends from it towards
    the image's centre, so a ruler dragged to an edge or a ring larger than
    the frame still has its label on the canvas. Image coordinate ``i`` is the
    centre of pixel ``i``, so the image spans ``-0.5 … n - 0.5``.

    Returns ``((x, y), horizontal alignment, vertical alignment)``.
    """
    if shape is None:
        return (x, y), "left", "top"
    height, width = shape
    x = min(max(x, -0.5), width - 0.5)
    y = min(max(y, -0.5), height - 0.5)
    horizontal = "left" if x < (width - 1) / 2 else "right"
    vertical = "top" if y < (height - 1) / 2 else "bottom"
    return (x, y), horizontal, vertical


class Measurement:
    """One ruler or ring on a figure: its widget, its label and its reading.

    Made by ``FigureView.measure_line`` / ``measure_ring``, not directly. The
    label follows the widget when a drag settles, and :meth:`relabel` redraws it
    when the figure's calibration changes. ``on_change(measurement)`` hears
    each settled drag.
    """

    LABEL_COLOR = "#ffffff"
    LABEL_OUTLINE = "#000000"
    LABEL_FONT_SIZE = 13

    def __init__(self, kind: str, view, widget, on_change=None) -> None:
        self.kind = kind
        self.widget = widget
        self._view = view
        self._on_change = on_change
        self._label_group = None
        self.value = 0.0
        self.radii: tuple[float, float] | None = None
        self.unit = PIXELS
        self.label = ""

    @property
    def label_name(self) -> str:
        return f"measure-{self.widget.id}"

    def relabel(self) -> None:
        """Re-read the widget against the figure's calibration, and redraw the label."""
        calibration = self._view.calibration
        self.unit = unit_of(calibration)
        widget = self.widget
        if self.kind == "line":
            x1, y1, x2, y2 = (float(widget.x1), float(widget.y1),
                              float(widget.x2), float(widget.y2))
            self.value = line_length(x1, y1, x2, y2, calibration)
            self.label = line_label(self.value, calibration)
            anchor = ((x1 + x2) / 2, (y1 + y2) / 2)
        else:
            cx, cy, radius = float(widget.cx), float(widget.cy), float(widget.r)
            self.radii = ring_radii(radius, calibration)
            self.value = sum(self.radii) / 2
            self.label = ring_label(self.radii, calibration)
            # Below and to the right of the ring, where DE-MC puts it.
            diagonal = radius / math.sqrt(2)
            anchor = (cx + diagonal, cy + diagonal)
        (x, y), horizontal, vertical = label_anchor(*anchor, self._view.shape)
        self._label_group = self._view.add_texts(
            [[x, y]], [self.label], name=self.label_name,
            color=self.LABEL_COLOR, fontsize=self.LABEL_FONT_SIZE,
            outline_color=self.LABEL_OUTLINE,
            horizontalalignment=horizontal, verticalalignment=vertical)

    def _settled(self, *_geometry) -> None:
        self.relabel()
        if self._on_change is not None:
            try:
                self._on_change(self)
            except Exception as e:
                log.debug("measurement callback failed: %s", e)

    def remove(self) -> None:
        """Take the widget and its label off the figure. Idempotent."""
        self._view._forget_measurement(self)
        self._view.remove_widget(self._label_group)
        self._view.remove_widget(self.widget)
        self._label_group = None
