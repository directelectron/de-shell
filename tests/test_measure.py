"""
test_measure.py — a ruler or ring reads the right number in the right unit.

Two failures matter and neither looks wrong on screen: a reading in the wrong
units (nm over an image that has no calibration, a spacing from a ring that is
not on zero frequency), and a reading off by the pixel aspect. So the
arithmetic is pinned with known pixel sizes, and the tools are driven on real
figures the way a drag drives them.
"""
from __future__ import annotations

import math

import numpy as np
import pytest

from de_shell.plotting.calibration import Calibration
from de_shell.plotting.fft import spectrum
from de_shell.plotting.figure import FigureView
from de_shell.plotting.measure import (
    label_anchor,
    line_label,
    line_length,
    quantity,
    ring_label,
    ring_radii,
    three_figures,
)


def label_of(view, measurement):
    """The text actually drawn on the figure for *measurement*, and its marker."""
    group = view._plot2d.markers["texts"][measurement.label_name]
    return group._data["texts"][0], group._data


def drawn_labels(view):
    return {name: group._data["texts"] for name, group in view._plot2d.markers["texts"].items()}


def polycrystal_spectrum():
    """The spectrum of 0.4 nm grains at 0.05 nm pixels, and its brightest radius."""
    rng = np.random.default_rng(3)
    rows, columns = np.mgrid[:512, :512] * 0.05
    image = np.zeros((512, 512))
    for angle in rng.uniform(0, np.pi / 2, 24):
        u = np.cos(angle) * columns + np.sin(angle) * rows
        v = -np.sin(angle) * columns + np.cos(angle) * rows
        image += np.cos(2 * np.pi * u / 0.4) + np.cos(2 * np.pi * v / 0.4)
    result = spectrum(image, pixel_size=0.05, unit="nm")
    radius = np.hypot(*(np.mgrid[:512, :512] - np.array(result.center)[:, None, None]))
    profile = (np.bincount(radius.astype(int).ravel(), result.image.ravel())
               / np.bincount(radius.astype(int).ravel()))
    return result, int(np.argmax(profile[30:200])) + 30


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
        assert line_length((20, 10), (20, 110), nm) == pytest.approx(50.0)
        assert line_label(50.0, nm) == "50.0 nm"

    def test_a_long_length_moves_to_micrometers(self):
        nm = Calibration.of(0.5, "nm")
        assert line_label(line_length((0, 0), (0, 4000), nm), nm) == "2.00 µm"

    @pytest.mark.parametrize("value, unit, text", [
        (1.0, "m", "1.00 m"), (2500.0, "mm", "2.50 m"), (0.0004, "µm", "0.400 nm"),
        (0.0004, "nm", "0.000400 nm"), (400.0, "pm", "0.400 nm"), (5.0, "Å", "5.00 Å"), (50000.0, "Å", "50000 Å"),
        (12.0, "mrad", "12.0 mrad"),
    ])
    def test_lengths_take_a_sensible_prefix_and_other_units_stay(self, value, unit, text):
        assert quantity(value, unit) == text

    def test_non_square_pixels_measure_each_axis_in_its_own_scale(self):
        pixels = Calibration.of((0.1, 0.2), "nm")      # rows 0.1 nm, columns 0.2 nm
        # 40 rows and 30 columns: 4 nm down and 6 nm across.
        assert line_length((0, 0), (40, 30), pixels) == pytest.approx(math.hypot(4.0, 6.0))
        assert line_length((0, 0), (30, 40), pixels) == pytest.approx(math.hypot(3.0, 8.0))

    def test_uncalibrated_reads_pixels_and_never_nm(self):
        assert line_length((0, 0), (4, 3), None) == 5.0
        assert line_label(5.0, None) == "5.00 px"
        assert "nm" not in ring_label(ring_radii(12.0, None), None, from_origin=True)

    def test_a_ring_from_zero_frequency_gives_the_frequency_and_the_spacing(self):
        reciprocal = Calibration.of(1 / 25.6, "nm⁻¹")
        radii = ring_radii(64.0, reciprocal)            # 2.5 nm⁻¹
        assert ring_label(radii, reciprocal, from_origin=True) == "2.50 nm⁻¹ · d 0.400 nm"

    def test_a_ring_elsewhere_claims_no_spacing(self):
        reciprocal = Calibration.of(1 / 25.6, "nm⁻¹")
        assert ring_label(ring_radii(64.0, reciprocal), reciprocal) == "r 2.50 nm⁻¹"

    def test_an_angstrom_spectrum_reads_its_spacing_in_angstrom(self):
        reciprocal = Calibration.of(0.05, "Å⁻¹")
        assert ring_label(ring_radii(4.0, reciprocal), reciprocal,
                          from_origin=True) == "0.200 Å⁻¹ · d 5.00 Å"

    def test_a_ring_with_non_square_pixels_reads_as_a_range(self):
        pixels = Calibration.of((0.1, 0.2), "nm")
        assert ring_radii(10.0, pixels) == pytest.approx((1.0, 2.0))
        assert ring_label(ring_radii(10.0, pixels), pixels) == "r 1.00–2.00 nm"

    def test_a_diffraction_ring_reads_in_milliradians(self):
        mrad = Calibration.of(0.25, "mrad")
        assert ring_label(ring_radii(48.0, mrad), mrad) == "r 12.0 mrad"

    def test_an_uncalibrated_spectrum_reads_cycles_per_pixel(self):
        cycles = Calibration.of(1 / 256, "px⁻¹")
        assert ring_label(ring_radii(32.0, cycles), cycles,
                          from_origin=True) == "0.125 px⁻¹ · d 8.00 px"

    @pytest.mark.parametrize("value, text", [
        (0.314159, "0.314"), (12.345, "12.3"), (1234.5, "1234"), (0.0001234, "0.000123"),
        (0.0, "0"), (-2.5, "-2.50"), (float("nan"), "—"),
    ])
    def test_three_significant_figures_never_in_exponent(self, value, text):
        assert three_figures(value) == text


class TestLabelPlacement:
    def test_an_anchor_off_the_canvas_is_pulled_back_on(self):
        (row, column), horizontal, vertical = label_anchor(-50.0, 1000.0, (64, 128))
        assert (row, column) == (-0.5, 127.5)
        assert (horizontal, vertical) == ("right", "top")

    def test_a_label_reads_towards_the_middle(self):
        assert label_anchor(5, 5, (64, 64))[1:] == ("left", "top")
        assert label_anchor(60, 60, (64, 64))[1:] == ("right", "bottom")

    def test_a_ring_label_reads_outward_until_an_edge(self):
        assert label_anchor(300, 300, (512, 512), outward=(1, 1))[1:] == ("left", "top")
        assert label_anchor(500, 500, (512, 512), outward=(1, 1))[1:] == ("right", "bottom")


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
        ruler = view.measure_line(start=(20, 10), end=(20, 110))
        assert ruler.value == pytest.approx(50.0) and ruler.unit == "nm"
        assert label_of(view, ruler)[0] == "50.0 nm"

    @pytest.mark.parametrize("scale, unit", [(0.0, "nm"), (0.25, None)])
    def test_an_uncalibrated_figure_reads_pixels(self, scale, unit):
        view = self._open()
        view.set_calibration(scale, unit)
        ruler = view.measure_line(start=(0, 0), end=(40, 30))
        assert ruler.unit == "px" and label_of(view, ruler)[0] == "50.0 px"

    def test_the_calibration_drives_the_scale_bar_without_gutters(self):
        view = self._open()
        view.set_calibration((0.5, 0.25), "nm")
        state = view._plot2d._state
        assert state["units"] == "nm"
        assert (state["scale_x"], state["scale_y"]) == pytest.approx((0.25, 0.5))
        assert state["has_axes"] is False
        view.set_calibration(None)
        assert view._plot2d._state["units"] == "px"

    def test_a_drag_relabels_and_reports(self):
        heard = []
        view = self._open()
        view.set_calibration(0.5, "nm")
        ruler = view.measure_line(start=(20, 10), end=(20, 110), on_change=heard.append)
        ruler.widget._update_from_js({"x2": 30.0}, "pointer_move")
        assert heard == [] and ruler.value == pytest.approx(50.0)
        ruler.widget._update_from_js({"x2": 30.0}, "pointer_up")
        assert heard == [ruler] and label_of(view, ruler)[0] == "10.0 nm"

    def test_a_new_calibration_relabels_every_measurement(self):
        view = self._open()
        ruler = view.measure_line(start=(0, 0), end=(0, 100))
        ring = view.measure_ring(radius=10)
        assert label_of(view, ruler)[0] == "100 px"
        view.set_calibration((0.2, 0.2), "nm")
        assert label_of(view, ruler)[0] == "20.0 nm"
        assert label_of(view, ring)[0] == "r 2.00 nm"
        view.set_calibration(None)
        assert label_of(view, ruler)[0] == "100 px"

    def test_a_label_dragged_off_the_canvas_stays_on_it(self):
        view = self._open((64, 128))
        ruler = view.measure_line(start=(60, 100), end=(300, 400))
        _, data = label_of(view, ruler)
        column, row = data["offsets"][0]
        assert -0.5 <= column <= 127.5 and -0.5 <= row <= 63.5
        assert (data["horizontalalignment"], data["verticalalignment"]) == ("right", "bottom")

    def test_a_ring_label_sits_outside_the_ring(self):
        view = self._open((512, 512))
        ring = view.measure_ring(radius=100)
        _, data = label_of(view, ring)
        column, row = data["offsets"][0]
        # Anchored on the ring at 45°, reading down and to the right: away from it.
        assert math.hypot(row - 256, column - 256) == pytest.approx(100.0)
        assert (data["horizontalalignment"], data["verticalalignment"]) == ("left", "top")

    def test_a_ring_is_centered_on_the_image_and_locked_by_default(self):
        view = self._open((65, 128))
        ring = view.measure_ring()
        assert (ring.widget.cy, ring.widget.cx) == (32.0, 64.0)
        assert ring.widget.lock_center is True

    def test_a_ring_centers_on_the_calibration_origin(self):
        view = self._open((64, 128))
        view.set_calibration(0.1, "nm⁻¹", origin=(10, 20))
        ring = view.measure_ring(radius=5)
        assert (ring.widget.cy, ring.widget.cx) == (10.0, 20.0)

    def test_removing_takes_the_widget_and_label_away(self):
        view = self._open()
        ruler = view.measure_line()
        name = ruler.label_name
        ruler.remove()
        ruler.remove()
        assert name not in view._plot2d.markers["texts"]
        assert view.measurements == ()

    def test_removing_the_widget_removes_the_measurement(self):
        # The generic path must not leave a ghost label that a later
        # calibration brings back.
        view = self._open()
        ruler = view.measure_line(start=(0, 0), end=(0, 100))
        view.remove_widget(ruler.widget)
        assert view.measurements == () and drawn_labels(view) == {}
        view.set_calibration(0.5, "nm")
        assert drawn_labels(view) == {}

    def test_clearing_the_widgets_clears_the_labels(self):
        view = self._open()
        view.measure_line()
        view.measure_ring()
        view.clear_widgets()
        assert view.measurements == () and drawn_labels(view) == {}

    def test_a_new_shape_drops_the_measurements_and_the_calibration(self):
        # A real-space image measured in nm, then its 512² spectrum on the same
        # pane: nothing from the first may read the second.
        view = self._open((1024, 1024))
        view.show(np.zeros((1024, 1024), np.float32))
        view.set_calibration(0.1, "nm")
        ruler = view.measure_line()
        ring = view.measure_ring()
        result = spectrum(np.random.default_rng(0).poisson(50, (1024, 1024)),
                          pixel_size=0.1, unit="nm", size=512)
        view.show(result.image, clim=result.levels)
        assert view.measurements == () and drawn_labels(view) == {}
        assert view.calibration is None and view.shape == (512, 512)
        assert ruler.widget.id not in view._plot2d._widgets
        assert ring.widget.id not in view._plot2d._widgets

    def test_the_same_shape_keeps_them(self):
        view = self._open((64, 64))
        view.set_calibration(0.5, "nm")
        ruler = view.measure_line()
        view.show(np.ones((64, 64)))
        assert view.measurements == (ruler,) and view.calibration is not None

    def test_a_ring_on_a_spectrum_reads_one_over_the_spacing(self):
        result, peak = polycrystal_spectrum()
        view = self._open(result.image.shape)
        view.show(result.image, clim=result.levels)
        view.set_calibration(result.scale, result.unit, origin=result.center)
        ring = view.measure_ring(center=result.center, radius=peak)
        assert ring.value == pytest.approx(1 / 0.4, rel=0.01) and ring.unit == "nm⁻¹"
        assert label_of(view, ring)[0] == "2.50 nm⁻¹ · d 0.400 nm"

    def test_a_ring_off_the_zero_frequency_claims_no_spacing(self):
        result, peak = polycrystal_spectrum()
        view = self._open(result.image.shape)
        view.set_calibration(result.scale, result.unit, origin=result.center)
        ring = view.measure_ring(center=(result.center[0] + 40, result.center[1]),
                                 radius=peak)
        assert "d " not in label_of(view, ring)[0]

    def test_a_reciprocal_unit_without_an_origin_claims_no_spacing(self):
        result, peak = polycrystal_spectrum()
        view = self._open(result.image.shape)
        view.set_calibration(result.scale, result.unit)
        ring = view.measure_ring(center=result.center, radius=peak)
        assert label_of(view, ring)[0] == "r 2.50 nm⁻¹"


class TestPointerEventsAndAxes:
    """The calibration feeds anyplotlib's axes; clicks must still arrive in pixels."""

    @staticmethod
    def _click(view, *, column, row):
        """Fire a pointer_down as the renderer would: data coordinates read
        from the panel's axes, image pixels beside them."""
        from anyplotlib.callbacks import Event

        state = view._plot2d._state

        def along(axis, index, count):
            # figure_esm.js `_imgToAxisVal2d`, for an imshow panel.
            last = len(axis) - 1
            position = index * last / (count - 1) if count > 1 else 0.0
            low = max(0, min(last - 1, int(position)))
            return axis[low] + (position - low) * (axis[low + 1] - axis[low])

        view._plot2d.callbacks.fire(Event(
            "pointer_down", img_x=float(column), img_y=float(row),
            xdata=along(state["x_axis"], column, state["image_width"]),
            ydata=along(state["y_axis"], row, state["image_height"])))

    def test_a_click_on_a_calibrated_pane_reports_pixels(self):
        view = FigureView(0, title="t")
        view.open((64, 128))
        heard = []
        view.on_event("pointer_down")(heard.append)
        view.set_calibration(0.5, "nm")
        self._click(view, column=100, row=20)
        event = heard[0]
        assert (event.xdata, event.ydata) == (100.0, 20.0)
        assert (event.calibrated_x, event.calibrated_y) == pytest.approx((50.0, 10.0))

    def test_a_click_after_a_new_shape_reports_the_new_frame_pixels(self):
        # anyplotlib keeps the old frame's axes across a new shape: a pane
        # opened 128 wide and shown 512 wide read column 400 as 99.4.
        view = FigureView(0, title="t")
        view.open((64, 128))
        view.show(np.zeros((512, 512), np.float32))
        heard = []
        view.on_event("pointer_down")(heard.append)
        self._click(view, column=400, row=300)
        assert heard[0].calibrated_x == pytest.approx(400.0)
        assert len(view._plot2d._state["x_axis"]) == 512

    def test_a_calibration_reaches_the_renderer_in_one_push_without_gutters(self, monkeypatch):
        view = FigureView(0, title="t")
        view.open((64, 128))
        figure = view._fig
        real = figure._push
        seen = []

        def recording(panel_id, **options):
            if not figure._batching:
                seen.append(view._plot2d._state["has_axes"])
            return real(panel_id, **options)

        monkeypatch.setattr(figure, "_push", recording)
        view.set_calibration(0.5, "nm")
        assert seen == [False]
