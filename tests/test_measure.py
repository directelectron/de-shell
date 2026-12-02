"""
test_measure.py — a ruler or ring reads the right number in the right unit.

Two failures matter and neither looks wrong on screen: a reading in the wrong
units (nm over an image that has no calibration), and a reading off by the
pixel aspect. So the arithmetic is pinned with known pixel sizes, and the tools
are driven on real figures the way a drag drives them.
"""
from __future__ import annotations

import math

import numpy as np
import pytest

from de_shell.plotting.fft import spectrum
from de_shell.plotting.figure import FigureView
from de_shell.plotting.measure import (
    Calibration,
    label_anchor,
    line_label,
    line_length,
    quantity,
    ring_label,
    ring_radii,
    three_figures,
)


def label_of(view, measurement):
    """The text actually drawn on the figure for *measurement*."""
    group = view._plot2d.markers["texts"][measurement.label_name]
    return group._data["texts"][0], group._data


class TestCalibration:
    @pytest.mark.parametrize("scale, unit", [
        (None, "nm"), (0.0, "nm"), (-0.1, "nm"), (float("nan"), "nm"),
        (float("inf"), "nm"), ((0.1, 0.0), "nm"), (0.1, ""), (0.1, None),
        (1.0, "px"), ("abc", "nm"),
    ])
    def test_anything_short_of_a_real_pixel_size_is_no_calibration(self, scale, unit):
        assert Calibration.of(scale, unit) is None

    def test_one_number_is_a_square_pixel(self):
        assert Calibration.of(0.5, "nm") == Calibration((0.5, 0.5), "nm")

    def test_spellings_fold_to_one(self):
        assert Calibration.of(1.0, "um").unit == "µm"
        assert Calibration.of(1.0, "1/nm").unit == "nm⁻¹"


class TestArithmetic:
    def test_a_known_pixel_size_gives_a_known_length(self):
        nm = Calibration.of(0.5, "nm")
        assert line_length(10, 20, 110, 20, nm) == pytest.approx(50.0)
        assert line_label(50.0, nm) == "50.0 nm"

    def test_a_long_length_moves_to_micrometers(self):
        nm = Calibration.of(0.5, "nm")
        length = line_length(0, 0, 4000, 0, nm)
        assert line_label(length, nm) == "2.00 µm"

    def test_non_square_pixels_measure_each_axis_in_its_own_scale(self):
        pixels = Calibration.of((0.1, 0.2), "nm")      # rows 0.1 nm, columns 0.2 nm
        # 30 columns and 40 rows: 6 nm across and 4 nm down.
        assert line_length(0, 0, 30, 40, pixels) == pytest.approx(math.hypot(6.0, 4.0))
        # The same pixel count the other way round is a different length.
        assert line_length(0, 0, 40, 30, pixels) == pytest.approx(math.hypot(8.0, 3.0))

    def test_uncalibrated_reads_pixels_and_never_nm(self):
        assert line_length(0, 0, 3, 4, None) == 5.0
        assert line_label(5.0, None) == "5.00 px"
        assert "nm" not in ring_label(ring_radii(12.0, None), None)

    def test_a_ring_on_a_spectrum_gives_the_frequency_and_the_spacing(self):
        reciprocal = Calibration.of(1 / 25.6, "nm⁻¹")
        radii = ring_radii(64.0, reciprocal)            # 2.5 nm⁻¹
        assert ring_label(radii, reciprocal) == "2.50 nm⁻¹ · d 0.400 nm"

    def test_a_ring_with_non_square_pixels_reads_as_a_range(self):
        pixels = Calibration.of((0.1, 0.2), "nm")
        assert ring_radii(10.0, pixels) == pytest.approx((1.0, 2.0))
        assert ring_label(ring_radii(10.0, pixels), pixels) == "r 1.00–2.00 nm"

    def test_a_diffraction_ring_reads_in_milliradians(self):
        mrad = Calibration.of(0.25, "mrad")
        assert ring_label(ring_radii(48.0, mrad), mrad) == "r 12.0 mrad"

    def test_an_uncalibrated_spectrum_reads_cycles_per_pixel(self):
        cycles = Calibration.of(1 / 256, "px⁻¹")
        assert ring_label(ring_radii(32.0, cycles), cycles) == "0.125 px⁻¹ · d 8.00 px"

    @pytest.mark.parametrize("value, text", [
        (0.314159, "0.314"), (12.345, "12.3"), (1234.5, "1234"), (0.0001234, "0.000123"),
        (0.0, "0"), (-2.5, "-2.50"), (float("nan"), "—"),
    ])
    def test_three_significant_figures_never_in_exponent(self, value, text):
        assert three_figures(value) == text

    def test_a_tiny_length_stays_in_nm(self):
        assert quantity(0.0004, "µm") == "0.400 nm"


class TestLabelPlacement:
    def test_an_anchor_off_the_canvas_is_pulled_back_on(self):
        (x, y), horizontal, vertical = label_anchor(1000.0, -50.0, (64, 128))
        assert (x, y) == (127.5, -0.5)
        # Reading back into the image from the right edge, down from the top.
        assert (horizontal, vertical) == ("right", "top")

    def test_a_label_reads_towards_the_middle(self):
        assert label_anchor(5, 5, (64, 64))[1:] == ("left", "top")
        assert label_anchor(60, 60, (64, 64))[1:] == ("right", "bottom")


class TestOnAFigure:
    @staticmethod
    def _open(shape=(64, 128)):
        view = FigureView(0, title="t")
        view.open(shape)
        return view

    def test_a_closed_figure_measures_nothing(self):
        assert FigureView(0).measure_line() is None
        assert FigureView(0).measure_ring() is None

    def test_a_ruler_reads_its_length_in_the_calibration(self):
        view = self._open()
        view.set_calibration(0.5, "nm")
        ruler = view.measure_line(x1=10, y1=20, x2=110, y2=20)
        assert ruler.value == pytest.approx(50.0) and ruler.unit == "nm"
        assert label_of(view, ruler)[0] == "50.0 nm"

    def test_an_uncalibrated_figure_reads_pixels(self):
        view = self._open()
        view.set_calibration(0.0, "nm")                 # a header never filled in
        ruler = view.measure_line(x1=0, y1=0, x2=30, y2=40)
        assert ruler.unit == "px" and label_of(view, ruler)[0] == "50.0 px"

    def test_a_drag_relabels_and_reports(self):
        heard = []
        view = self._open()
        view.set_calibration(0.5, "nm")
        ruler = view.measure_line(x1=10, y1=20, x2=110, y2=20, on_change=heard.append)
        ruler.widget._update_from_js({"x2": 30.0}, "pointer_move")
        assert heard == [] and ruler.value == pytest.approx(50.0)
        ruler.widget._update_from_js({"x2": 30.0}, "pointer_up")
        assert heard == [ruler] and label_of(view, ruler)[0] == "10.0 nm"

    def test_a_new_calibration_relabels_every_measurement(self):
        view = self._open()
        ruler = view.measure_line(x1=0, y1=0, x2=100, y2=0)
        ring = view.measure_ring(r=10)
        assert label_of(view, ruler)[0] == "100 px"
        view.set_calibration((0.2, 0.2), "nm")
        assert label_of(view, ruler)[0] == "20.0 nm"
        assert label_of(view, ring)[0] == "r 2.00 nm"
        view.set_calibration(None)
        assert label_of(view, ruler)[0] == "100 px"

    def test_a_label_dragged_off_the_canvas_stays_on_it(self):
        view = self._open((64, 128))
        ruler = view.measure_line(x1=100, y1=60, x2=400, y2=300)
        _, data = label_of(view, ruler)
        x, y = data["offsets"][0]
        assert -0.5 <= x <= 127.5 and -0.5 <= y <= 63.5
        assert data["horizontalalignment"] == "right"
        assert data["verticalalignment"] == "bottom"

    def test_a_ring_is_centered_and_locked_by_default(self):
        view = self._open((65, 128))
        ring = view.measure_ring()
        assert (ring.widget.cx, ring.widget.cy) == (64.0, 32.0)
        assert ring.widget.lock_center is True

    def test_removing_takes_the_widget_and_label_away(self):
        view = self._open()
        ruler = view.measure_line()
        name = ruler.label_name
        ruler.remove()
        ruler.remove()
        assert name not in view._plot2d.markers["texts"]
        assert view.measurements == ()

    def test_a_ring_on_a_spectrum_reads_one_over_the_spacing(self):
        # The spectrum of a polycrystal of 0.4 nm spacing at 0.05 nm pixels,
        # with the ring dragged onto the brightest radius.
        rng = np.random.default_rng(3)
        rows, columns = np.mgrid[:512, :512] * 0.05
        image = np.zeros((512, 512))
        for angle in rng.uniform(0, np.pi / 2, 24):
            u = np.cos(angle) * columns + np.sin(angle) * rows
            v = -np.sin(angle) * columns + np.cos(angle) * rows
            image += np.cos(2 * np.pi * u / 0.4) + np.cos(2 * np.pi * v / 0.4)
        result = spectrum(image, pixel_size=0.05)
        radius = np.hypot(*(np.mgrid[:512, :512] - np.array(result.center)[:, None, None]))
        profile = (np.bincount(radius.astype(int).ravel(), result.image.ravel())
                   / np.bincount(radius.astype(int).ravel()))
        peak = int(np.argmax(profile[10:200])) + 10

        view = self._open(result.image.shape)
        view.show(result.image, clim=result.levels)
        view.set_calibration(result.scale, result.unit)
        ring = view.measure_ring(cx=result.center[1], cy=result.center[0], r=peak)
        assert ring.value == pytest.approx(1 / 0.4, rel=0.01) and ring.unit == "nm⁻¹"
        assert label_of(view, ring)[0] == "2.50 nm⁻¹ · d 0.400 nm"
