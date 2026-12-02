"""
measure.py — what a ruler or a ring on an image reads, in the image's units.

Two tools, each a draggable widget plus a label that follows it:

* **The ruler** (a line) reads the length between its ends.
* **The ring** (a circle) reads its radius. On a power spectrum, centred on
  zero frequency, that radius is a spatial frequency, and the label also gives
  the spacing it belongs to, ``d = 1/r``, which is what DE-MC's ring shows
  (``DEServerGUI/Controls/ImageControl.xaml.cs:850``).

The arithmetic is pure and lives in functions here; :class:`Measurement` ties
one widget to its label on a figure, and ``FigureView.measure_line`` and
``measure_ring`` make them.

**An image without a calibration reads in pixels, never in nm.** What counts
as a calibration is decided once, in :mod:`de_shell.plotting.calibration`.

**Pixels need not be square.** A length is measured along each axis in its own
scale. A ring is a circle in pixels, so with non-square pixels it is an
ellipse in length, and its label gives the two radii as a range rather than
one number that is true along neither axis.

**A spacing needs the origin.** ``d = 1/r`` holds only for a ring centred on
zero frequency, so a ring under a reciprocal unit claims a spacing only when
the calibration names its origin and the ring sits on it.

Everything here runs on the main thread, as the figure it draws on does.
"""
from __future__ import annotations

import logging
import math

from de_shell.plotting.calibration import (
    PIXELS,
    Calibration,
    is_reciprocal,
    reciprocal_of,
    unit_name,
)

log = logging.getLogger(__name__)

#: How far the two radii of a ring may differ, as a fraction, and still be
#: labelled as one number. ``fft.spectrum``'s crop leaves its two scales within
#: one pixel's rounding of each other, well inside this.
ISOTROPIC_TOLERANCE = 0.01

#: How far, in pixels, a ring's centre may sit from the calibration's origin and
#: still be measuring from it.
ORIGIN_TOLERANCE = 0.5

#: The metric lengths a label moves between, in nm. A length is shown in the
#: largest that keeps it at one or more: 3.20 µm rather than 3200 nm, 1.00 m
#: rather than 1000 mm. Below a nanometre it stays in nm — lattice spacings are
#: read as 0.235 nm, not 235 pm — and a pm input is moved up to it. Ångström is
#: not on the ladder: a picture calibrated in Å reads in Å throughout.
METRIC_NM = {"pm": 1e-3, "nm": 1.0, "µm": 1e3, "mm": 1e6, "m": 1e9}
LENGTH_LADDER = ("m", "mm", "µm", "nm")

#: How close to an edge, as a fraction of the image, a label stops reading
#: outward and turns back in, so its text does not run off the canvas.
EDGE_MARGIN = 0.2


def unit_of(calibration: Calibration | None) -> str:
    return calibration.unit if calibration is not None else PIXELS


def line_length(start: tuple[float, float], end: tuple[float, float],
                calibration: Calibration | None) -> float:
    """The length from *start* to *end*, each ``(row, column)``, in the
    calibration's unit, or pixels without one."""
    row_scale, column_scale = calibration.scale if calibration is not None else (1.0, 1.0)
    return math.hypot((end[0] - start[0]) * row_scale, (end[1] - start[1]) * column_scale)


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


def _readable(value: float, unit: str) -> tuple[float, str]:
    """*value* in *unit* moved to a readable metric prefix; other units as given."""
    unit = unit_name(unit)
    if unit not in METRIC_NM:
        return value, unit
    nanometers = value * METRIC_NM[unit]
    shown = next((name for name in LENGTH_LADDER if abs(nanometers) >= METRIC_NM[name]), "nm")
    return nanometers / METRIC_NM[shown], shown


def quantity(value: float, unit: str) -> str:
    """*value* in *unit* as a label."""
    value, unit = _readable(value, unit)
    return f"{three_figures(value)} {unit}"


def quantity_range(low: float, high: float, unit: str) -> str:
    """Two values of one unit as ``low–high unit``, in the prefix of *high*."""
    shown_high, shown_unit = _readable(high, unit)
    factor = shown_high / high if high else 1.0
    return f"{three_figures(low * factor)}–{three_figures(shown_high)} {shown_unit}"


def line_label(length: float, calibration: Calibration | None) -> str:
    return quantity(length, unit_of(calibration))


def ring_label(radii: tuple[float, float], calibration: Calibration | None, *,
               from_origin: bool = False) -> str:
    """The radius, and the spacing ``1/r`` beside it for a ring centred on a
    spectrum's zero frequency (*from_origin*).

    One number when the two radii agree within :data:`ISOTROPIC_TOLERANCE`,
    otherwise both as a range.
    """
    unit = unit_of(calibration)
    low, high = sorted(radii)
    isotropic = high <= low * (1 + ISOTROPIC_TOLERANCE)
    radius = quantity((low + high) / 2, unit) if isotropic else quantity_range(low, high, unit)
    if not (from_origin and is_reciprocal(unit)) or low <= 0:
        return f"r {radius}"
    # The spacing is in the reciprocal of the frequency's own unit: an Å⁻¹
    # spectrum reads its spacings in Å, never in nm.
    spacing_unit = reciprocal_of(unit)
    if isotropic:
        spacing = quantity(2 / (low + high), spacing_unit)
    else:
        spacing = quantity_range(1 / high, 1 / low, spacing_unit)
    return f"{radius} · d {spacing}"


def label_anchor(row: float, column: float, shape: tuple[int, int] | None, *,
                 outward: tuple[float, float] | None = None
                 ) -> tuple[tuple[float, float], str, str]:
    """Where a label at ``(row, column)`` goes, and which way it reads.

    The anchor is held inside the image (image coordinate ``i`` is the centre
    of pixel ``i``, so the image spans ``-0.5 … n - 0.5``). The text reads in
    the *outward* direction ``(rows, columns)`` — away from a ring, so it sits
    outside it — except within :data:`EDGE_MARGIN` of the edge it would run
    into, where it turns back in. Without *outward* it reads towards the
    image's centre.

    Returns ``((row, column), horizontal alignment, vertical alignment)``.
    """
    if shape is None:
        return (row, column), "left", "top"
    height, width = shape
    row = min(max(row, -0.5), height - 0.5)
    column = min(max(column, -0.5), width - 0.5)
    if outward is None:
        outward = ((height - 1) / 2 - row, (width - 1) / 2 - column)
    reads_down = outward[0] >= 0
    reads_right = outward[1] >= 0
    if reads_down and row > height * (1 - EDGE_MARGIN):
        reads_down = False
    elif not reads_down and row < height * EDGE_MARGIN:
        reads_down = True
    if reads_right and column > width * (1 - EDGE_MARGIN):
        reads_right = False
    elif not reads_right and column < width * EDGE_MARGIN:
        reads_right = True
    return ((row, column), "left" if reads_right else "right",
            "top" if reads_down else "bottom")


class Measurement:
    """One ruler or ring on a figure: its widget, its label and its reading.

    Made by ``FigureView.measure_line`` / ``measure_ring``, not directly, and
    taken off by :meth:`remove` or ``FigureView.remove_widget`` — the same
    path. The label follows the widget when a drag settles, and
    :meth:`relabel` redraws it when the figure's calibration changes.
    ``on_change(measurement)`` hears each settled drag. Main thread only.
    """

    LABEL_COLOR = "#ffffff"
    LABEL_OUTLINE = "#000000"
    LABEL_FONT_SIZE = 13

    def __init__(self, kind: str, view, widget, on_change=None) -> None:
        self.kind = kind
        self.widget = widget
        self.label_group = None
        self._view = view
        self._on_change = on_change
        self.value = 0.0
        self.radii: tuple[float, float] | None = None
        self.unit = PIXELS
        self.label = ""

    @property
    def label_name(self) -> str:
        return f"measure-{self.widget.id}"

    @property
    def from_origin(self) -> bool:
        """Whether this ring is centred on the calibration's origin."""
        calibration = self._view.calibration
        if self.kind != "ring" or calibration is None or calibration.origin is None:
            return False
        return (abs(float(self.widget.cy) - calibration.origin[0]) <= ORIGIN_TOLERANCE
                and abs(float(self.widget.cx) - calibration.origin[1]) <= ORIGIN_TOLERANCE)

    def relabel(self) -> None:
        """Re-read the widget against the figure's calibration, and redraw the label."""
        calibration = self._view.calibration
        self.unit = unit_of(calibration)
        widget = self.widget
        if self.kind == "line":
            start = (float(widget.y1), float(widget.x1))
            end = (float(widget.y2), float(widget.x2))
            self.value = line_length(start, end, calibration)
            self.label = line_label(self.value, calibration)
            anchor = ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2)
            outward = None
        else:
            row, column, radius = float(widget.cy), float(widget.cx), float(widget.r)
            self.radii = ring_radii(radius, calibration)
            self.value = sum(self.radii) / 2
            self.label = ring_label(self.radii, calibration, from_origin=self.from_origin)
            # Below and to the right of the ring, reading away from it.
            diagonal = radius / math.sqrt(2)
            anchor = (row + diagonal, column + diagonal)
            outward = (1.0, 1.0)
        (row, column), horizontal, vertical = label_anchor(
            *anchor, self._view.shape, outward=outward)
        self.label_group = self._view.add_texts(
            [[column, row]], [self.label], name=self.label_name,
            color=self.LABEL_COLOR, fontsize=self.LABEL_FONT_SIZE,
            outline_color=self.LABEL_OUTLINE,
            horizontalalignment=horizontal, verticalalignment=vertical)

    def _settled(self) -> None:
        self.relabel()
        if self._on_change is not None:
            try:
                self._on_change(self)
            except Exception as e:
                log.debug("measurement callback failed: %s", e)

    def remove(self) -> None:
        """Take the widget and its label off the figure. Idempotent."""
        self._view.remove_widget(self)
