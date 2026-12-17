"""
test_fft.py — the display spectrum puts a reflection where the lattice says.

The calibration is the part that cannot be checked by eye: a spectrum off by 2
or by 2π looks exactly as good as a right one, and so does one with a
reflection folded in from above Nyquist. So every geometry here builds a
lattice of known spacing in LENGTH units and asks the spectrum where it went.
"""
from __future__ import annotations

import tracemalloc

import numpy as np
import pytest

from de_shell.plotting import fft
from de_shell.plotting.fft import spectrum

#: 0.05 nm pixels under a 0.4 nm lattice: eight pixels a period.
PIXEL_NM = 0.05
SPACING_NM = 0.4


def lattice(shape, *, spacing=SPACING_NM, pixel_size=(PIXEL_NM, PIXEL_NM),
            angle=0.3, mean=1000.0, amplitude=100.0):
    """Two cosine fringes at right angles, *spacing* apart in length units."""
    rows, columns = np.mgrid[:shape[0], :shape[1]].astype(float)
    y, x = rows * pixel_size[0], columns * pixel_size[1]
    u = np.cos(angle) * x + np.sin(angle) * y
    v = -np.sin(angle) * x + np.cos(angle) * y
    wave = 2 * np.pi / spacing
    return mean + amplitude * (np.cos(wave * u) + np.cos(wave * v))


def nm(image, **options):
    return spectrum(image, pixel_size=options.pop("pixel_size", PIXEL_NM), unit="nm",
                    **options)


def frequencies(result):
    rows, columns = np.mgrid[:result.image.shape[0], :result.image.shape[1]]
    return np.hypot((rows - result.center[0]) * result.scale[0],
                    (columns - result.center[1]) * result.scale[1])


def brightest_frequency(result, *, beyond):
    """The frequency of the brightest reflection further than *beyond* from zero.

    Located to a fraction of a pixel by the power-weighted centroid of the
    5 x 5 around the brightest pixel. Without it the TEST would be what misses
    1 %: a reflection 40 pixels out, between pixels, is half a pixel from the
    nearest one.
    """
    image = result.image
    rows, columns = np.mgrid[:image.shape[0], :image.shape[1]]
    masked = np.where(frequencies(result) > beyond, image, -np.inf)
    row, column = np.unravel_index(np.argmax(masked), image.shape)
    window = (slice(max(row - 2, 0), row + 3), slice(max(column - 2, 0), column + 3))
    power = np.expm1(image[window].astype(float)) ** 2
    row = float((rows[window] * power).sum() / power.sum())
    column = float((columns[window] * power).sum() / power.sum())
    return result.frequency(row, column)


class TestCalibration:
    @pytest.mark.parametrize("shape", [(512, 512), (511, 511), (300, 457),
                                       (733, 389), (1000, 777)])
    def test_a_lattice_lands_at_one_over_its_spacing(self, shape):
        result = nm(lattice(shape))
        found = brightest_frequency(result, beyond=0.5 / SPACING_NM)
        assert found == pytest.approx(1 / SPACING_NM, rel=0.01)
        assert result.unit == "nm⁻¹"

    @pytest.mark.parametrize("size", [64, 128, 200])
    def test_a_capped_spectrum_keeps_the_calibration(self, size):
        result = nm(lattice((512, 512)), size=size)
        assert max(result.image.shape) <= size
        found = brightest_frequency(result, beyond=0.5 / SPACING_NM)
        assert found == pytest.approx(1 / SPACING_NM, rel=0.01)

    def test_a_ring_of_many_grains_sits_at_one_over_the_spacing(self):
        # The ring a ring tool is dragged onto: a polycrystal, whose reflections
        # at every angle average to a circle.
        rng = np.random.default_rng(3)
        image = sum(lattice((512, 512), angle=a, mean=0.0)
                    for a in rng.uniform(0, np.pi / 2, 24))
        result = nm(image)
        rows, columns = np.mgrid[:512, :512]
        radius = np.hypot(rows - result.center[0], columns - result.center[1])
        profile = np.bincount(radius.astype(int).ravel(), result.image.ravel())
        profile /= np.bincount(radius.astype(int).ravel())
        peak = int(np.argmax(profile[30:200])) + 30
        assert peak * result.scale[0] == pytest.approx(1 / SPACING_NM, rel=0.01)

    def test_not_off_by_two_or_two_pi(self):
        # The step is 1/(N·p) in cycles: 512 pixels of 0.05 nm is 1/25.6 nm⁻¹.
        assert nm(np.zeros((512, 512))).scale == pytest.approx((1 / 25.6, 1 / 25.6))

    def test_non_square_pixels_give_an_isotropic_spectrum(self):
        pixels = (0.05, 0.08)
        result = nm(lattice((640, 400), pixel_size=pixels), pixel_size=pixels)
        # The crop is square in length, 32 nm, so both steps are 1/32 nm⁻¹ to
        # within one pixel's rounding.
        assert result.scale[0] == pytest.approx(result.scale[1], rel=0.01)
        assert result.image.shape == (640, 400)
        found = brightest_frequency(result, beyond=0.5 / SPACING_NM)
        assert found == pytest.approx(1 / SPACING_NM, rel=0.01)

    @pytest.mark.parametrize("pixel_size, unit", [
        (None, "nm"), (0.0, "nm"), (-1.0, "nm"), (float("nan"), "nm"), ((0.1, 0.0), "nm"),
        (0.05, None), (0.05, ""), (0.05, "px"),
    ])
    def test_no_calibration_is_cycles_per_pixel_never_nm(self, pixel_size, unit):
        result = spectrum(lattice((256, 256)), pixel_size=pixel_size, unit=unit)
        assert result.unit == "px⁻¹"
        assert result.scale == pytest.approx((1 / 256, 1 / 256))
        # Eight pixels a period: 1/8 cycle per pixel.
        assert brightest_frequency(result, beyond=1 / 16) == pytest.approx(1 / 8, rel=0.01)

    def test_a_pixel_size_without_a_unit_is_not_nm(self):
        # The unit is never guessed: a bare 0.25 could be nm, Å or µm.
        assert spectrum(np.ones((8, 8)), pixel_size=0.25).unit == "px⁻¹"

    @pytest.mark.parametrize("unit, reciprocal", [("µm", "µm⁻¹"), ("um", "µm⁻¹"),
                                                  ("Å", "Å⁻¹"), ("A", "Å⁻¹")])
    def test_the_unit_follows_the_pixel_size_in_one_spelling(self, unit, reciprocal):
        assert spectrum(np.ones((8, 8)), pixel_size=2.0, unit=unit).unit == reciprocal


class TestReduced:
    """DE-MC's Reduced FFT: the inner half of the frequencies, never folded."""

    def test_reduced_is_the_center_of_the_full_spectrum(self):
        image = lattice((256, 256), spacing=1.0) + np.random.default_rng(0).normal(0, 5, (256, 256))
        full, reduced = nm(image), nm(image, reduced=True)
        assert reduced.image.shape == (128, 128) and reduced.center == (64, 64)
        assert reduced.scale == full.scale
        assert brightest_frequency(reduced, beyond=0.5) == pytest.approx(1.0, rel=0.01)

    def test_a_lattice_above_the_reduced_nyquist_makes_no_peak_inside_it(self):
        # A 0.15 nm lattice, three pixels a period, on a 2048² frame for a 512
        # pane. Binned 4x before the transform, as this once was, it folded to
        # a saturated false reflection at 0.42 nm.
        rng = np.random.default_rng(0)
        noise = rng.normal(0, 30, (2048, 2048))
        with_lattice = lattice((2048, 2048), spacing=0.15) + noise
        reduced = nm(with_lattice, size=512, reduced=True)
        quiet = nm(1000.0 + noise, size=512, reduced=True)
        # Nothing brighter than the noise alone draws, anywhere in the pane...
        outside = frequencies(reduced) > 0.5
        assert reduced.image[outside].max() < quiet.image[outside].max() + 0.5
        assert reduced.image[outside].max() < reduced.levels[1] + 0.5
        # ...and the lattice is where Full puts it.
        full = nm(with_lattice, size=512)
        found = brightest_frequency(full, beyond=0.5 / 0.15)
        assert found == pytest.approx(1 / 0.15, rel=0.01)

    def test_a_4096_frame_is_cut_before_the_transform(self, monkeypatch):
        transformed = []
        real = fft._transform
        monkeypatch.setattr(fft, "_transform",
                            lambda work: transformed.append(work.shape) or real(work))
        frame = np.random.default_rng(0).poisson(50, (4096, 4096)).astype(np.uint16)
        full = spectrum(frame, pixel_size=0.1, unit="nm", size=512)
        reduced = spectrum(frame, pixel_size=0.1, unit="nm", size=512, reduced=True)
        assert transformed == [(512, 512), (1024, 1024)]
        assert full.image.shape == reduced.image.shape == (512, 512)
        assert full.region == (512, 512) and reduced.region == (1024, 1024)
        # A crop keeps Nyquist; the step is 1/(region · p).
        assert full.scale == pytest.approx((1 / 51.2, 1 / 51.2))
        assert reduced.scale == pytest.approx((1 / 102.4, 1 / 102.4))

    def test_a_size_larger_than_the_frame_is_the_whole_frame(self):
        image = lattice((100, 120))
        capped, whole = nm(image, size=4096), nm(image)
        assert capped.region == whole.region and np.array_equal(capped.image, whole.image)

    @pytest.mark.parametrize("size", [0, -5])
    def test_a_size_that_is_not_positive_is_refused(self, size):
        with pytest.raises(ValueError):
            spectrum(np.ones((8, 8)), size=size)


class TestShape:
    @pytest.mark.parametrize("shape", [(1, 1), (1, 9), (2, 2), (3, 5), (17, 4)])
    @pytest.mark.parametrize("reduced", [False, True])
    def test_tiny_and_thin_frames_do_not_raise(self, shape, reduced):
        image = np.arange(np.prod(shape), dtype=float).reshape(shape)
        result = spectrum(image, reduced=reduced)
        assert result.image.dtype == np.float32
        assert np.all(np.isfinite(result.image))
        assert result.levels[1] > result.levels[0]

    @pytest.mark.parametrize("shape", [(255, 255), (256, 256)])
    def test_zero_frequency_is_the_center_and_the_spectrum_is_symmetric(self, shape):
        result = nm(lattice(shape, angle=0.0))
        assert result.center == (shape[0] // 2, shape[1] // 2)
        # A real image's spectrum is point-symmetric about zero frequency.
        row, column = result.center
        span = min(row, shape[0] - 1 - row)
        patch = result.image[row - span:row + span + 1, column - span:column + span + 1]
        assert np.allclose(patch, patch[::-1, ::-1], rtol=1e-4, atol=1e-4)

    def test_the_input_is_not_modified(self):
        image = lattice((64, 64))
        before = image.copy()
        nm(image)
        nm(image, size=16, reduced=True)
        assert np.array_equal(image, before)

    @pytest.mark.parametrize("bad", [np.zeros(8), np.zeros((2, 2, 2)), np.zeros((0, 4)),
                                     np.zeros((4, 4), complex), np.array([["a"]])])
    def test_not_a_real_2d_image_is_refused(self, bad):
        with pytest.raises(ValueError):
            spectrum(bad)

    @pytest.mark.parametrize("dtype", [np.uint8, np.uint16, np.int32, np.float32, np.float64])
    def test_every_detector_dtype_gives_the_same_picture(self, dtype):
        # Mean 120 and amplitude 50 keep every value inside uint8's range, so
        # each dtype holds the same lattice rather than a wrapped one.
        image = np.round(lattice((128, 128), mean=120.0, amplitude=50.0))
        assert image.min() >= 0 and image.max() <= 255
        result = nm(image.astype(dtype))
        reference = nm(image)
        assert np.allclose(result.image, reference.image, atol=1e-3)
        found = brightest_frequency(result, beyond=0.5 / SPACING_NM)
        assert found == pytest.approx(1 / SPACING_NM, rel=0.01)

    def test_a_spectrum_is_compared_by_identity(self):
        # A dataclass over an array would otherwise raise on ==, and not hash.
        result = spectrum(np.ones((8, 8)))
        assert result == result  # noqa: PLR0124 - identity is the point
        assert result != spectrum(np.ones((8, 8)))
        assert {result: 1}[result] == 1


@pytest.mark.skipif(np.lib.NumpyVersion(np.__version__) < "2.0.0",
                    reason="blocked transforms need numpy 2's out=")
class TestMemory:
    """Copies of a full frame, counted by numpy's own allocations."""

    @staticmethod
    def _peak_bytes(call):
        tracemalloc.start()
        try:
            call()
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    def test_a_full_spectrum_makes_no_float64_copy(self):
        # The float32 working copy (4 B/px) and the complex64 transform (8) are
        # the floor, 1.5 float64 frames' worth with no float64 array among
        # them; numpy's fft2 alone would peak at ~48.
        frame = np.random.default_rng(0).poisson(50, (2048, 2048)).astype(np.uint16)
        peak = self._peak_bytes(lambda: spectrum(frame, pixel_size=0.1, unit="nm"))
        assert peak / frame.size < 13.0, f"{peak / frame.size:.1f} bytes per pixel"

    def test_a_capped_spectrum_never_copies_the_frame(self):
        frame = np.random.default_rng(0).poisson(50, (4096, 4096)).astype(np.uint16)
        peak = self._peak_bytes(
            lambda: spectrum(frame, pixel_size=0.1, unit="nm", size=512, reduced=True))
        # Less than the frame's own 2 bytes a pixel: it was read, never copied.
        assert peak / frame.size < 1.0, f"{peak / frame.size:.2f} bytes per pixel"


class TestContrast:
    def test_the_zero_frequency_is_not_the_brightest_pixel(self):
        result = nm(lattice((256, 256), mean=30000.0))
        assert result.image[result.center] < result.image.max()

    def test_the_mean_does_not_change_the_display_range(self):
        # Detector counts, so both frames are exact in float32 and differ only
        # by their mean.
        noise = np.random.default_rng(0).poisson(20, (256, 256))
        frame = (lattice((256, 256), mean=200.0) + noise).astype(np.uint16)
        assert nm(frame + np.uint16(30000)).levels == pytest.approx(nm(frame).levels, rel=1e-4)

    @staticmethod
    def _vignetted():
        # A vignette 20 px wide: its power reaches well past the first few
        # pixels of the spectrum, and is far brighter than the lattice.
        rows, columns = np.mgrid[:256, :256]
        vignette = 2e4 * np.exp(-((rows - 128) ** 2 + (columns - 128) ** 2) / (2 * 20.0 ** 2))
        noise = np.random.default_rng(0).normal(0, 30, (256, 256))
        return lattice((256, 256)) + vignette + noise

    @staticmethod
    def _spot(result):
        k = result.image.shape[0] * PIXEL_NM / SPACING_NM
        row = round(result.center[0] + k * np.sin(0.3))
        column = round(result.center[1] + k * np.cos(0.3))
        return float(result.image[row - 2:row + 3, column - 2:column + 3].max())

    def test_a_bright_low_frequency_does_not_set_the_ceiling(self):
        result = nm(self._vignetted())
        # The lattice reflections saturate: the ceiling is theirs, not the
        # background's.
        assert self._spot(result) >= result.levels[1]

    def test_without_the_exclusion_the_background_would_set_it(self, monkeypatch):
        # The control for the test above: a three-pixel exclusion lets the
        # vignette's halo set the ceiling, and the lattice no longer saturates.
        monkeypatch.setattr(fft, "CENTER_EXCLUSION", 0.0)
        result = nm(self._vignetted())
        assert self._spot(result) < result.levels[1]

    def test_the_exposure_does_not_change_the_picture(self):
        # Normalised by the Nyquist edge: twice the dose, the same spectrum.
        image = lattice((128, 128)) + np.random.default_rng(0).normal(0, 5, (128, 128))
        assert np.allclose(nm(image).image, nm(2 * image).image, atol=1e-4)
