"""
test_fft.py — the display spectrum puts a reflection where the lattice says.

The calibration is the part that cannot be checked by eye: a spectrum off by 2
or by 2π looks exactly as good as a right one. So every geometry here builds a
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
            angle=0.3, mean=1000.0):
    """Two cosine fringes at right angles, *spacing* apart in length units."""
    rows, columns = np.mgrid[:shape[0], :shape[1]].astype(float)
    y, x = rows * pixel_size[0], columns * pixel_size[1]
    u = np.cos(angle) * x + np.sin(angle) * y
    v = -np.sin(angle) * x + np.cos(angle) * y
    wave = 2 * np.pi / spacing
    return mean + 100 * np.cos(wave * u) + 100 * np.cos(wave * v)


def brightest_frequency(result, *, beyond):
    """The frequency of the brightest reflection further than *beyond* from zero.

    Located to a fraction of a pixel by the power-weighted centroid of the
    5 x 5 around the brightest pixel. Without it the TEST would be what misses
    1 %: a reflection 40 pixels out, between pixels, is half a pixel from the
    nearest one.
    """
    image = result.image
    rows, columns = np.mgrid[:image.shape[0], :image.shape[1]]
    frequency = np.hypot((rows - result.center[0]) * result.scale[0],
                         (columns - result.center[1]) * result.scale[1])
    masked = np.where(frequency > beyond, image, -np.inf)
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
        result = spectrum(lattice(shape), pixel_size=PIXEL_NM)
        found = brightest_frequency(result, beyond=0.5 / SPACING_NM)
        assert found == pytest.approx(1 / SPACING_NM, rel=0.01)
        assert result.unit == "nm⁻¹"

    @pytest.mark.parametrize("size", [64, 128, 200])
    def test_a_reduced_spectrum_keeps_the_calibration(self, size):
        # Binning halves Nyquist, so the lattice must stay inside it: 0.4 nm at
        # 0.05 nm/px binned 4x is 2 px a period — exactly Nyquist. Use 1 nm.
        result = spectrum(lattice((512, 512), spacing=1.0), pixel_size=PIXEL_NM,
                          size=size)
        assert max(result.image.shape) <= size and result.binning > 1
        assert brightest_frequency(result, beyond=0.5) == pytest.approx(1.0, rel=0.01)

    def test_a_ring_of_many_grains_sits_at_one_over_the_spacing(self):
        # The ring the B2 ring tool is dragged onto: a polycrystal, whose
        # reflections at every angle average to a circle.
        rng = np.random.default_rng(3)
        image = sum(lattice((512, 512), angle=a, mean=0.0)
                    for a in rng.uniform(0, np.pi / 2, 24))
        result = spectrum(image, pixel_size=PIXEL_NM)
        rows, columns = np.mgrid[:512, :512]
        radius = np.hypot(rows - result.center[0], columns - result.center[1])
        profile = np.bincount(radius.astype(int).ravel(), result.image.ravel())
        profile /= np.bincount(radius.astype(int).ravel())
        peak = int(np.argmax(profile[10:200])) + 10
        assert peak * result.scale[0] == pytest.approx(1 / SPACING_NM, rel=0.01)

    def test_not_off_by_two_or_two_pi(self):
        # The step is 1/(N·p) in cycles: 512 pixels of 0.05 nm is 1/25.6 nm⁻¹.
        result = spectrum(np.zeros((512, 512)), pixel_size=PIXEL_NM)
        assert result.scale == pytest.approx((1 / 25.6, 1 / 25.6))

    def test_non_square_pixels_give_an_isotropic_spectrum(self):
        pixels = (0.05, 0.08)
        image = lattice((640, 400), pixel_size=pixels)
        result = spectrum(image, pixel_size=pixels)
        # The crop is square in length, 32 nm, so both steps are 1/32 nm⁻¹ to
        # within one pixel's rounding.
        assert result.scale[0] == pytest.approx(result.scale[1], rel=0.01)
        assert result.image.shape == (640, 400)
        found = brightest_frequency(result, beyond=0.5 / SPACING_NM)
        assert found == pytest.approx(1 / SPACING_NM, rel=0.01)

    @pytest.mark.parametrize("pixel_size", [None, 0.0, -1.0, float("nan"), (0.1, 0.0)])
    def test_no_pixel_size_is_cycles_per_pixel_never_nm(self, pixel_size):
        result = spectrum(lattice((256, 256)), pixel_size=pixel_size)
        assert result.unit == "px⁻¹"
        assert result.scale == pytest.approx((1 / 256, 1 / 256))
        # Eight pixels a period: 1/8 cycle per pixel.
        assert brightest_frequency(result, beyond=1 / 16) == pytest.approx(1 / 8, rel=0.01)

    def test_the_unit_follows_the_pixel_size(self):
        assert spectrum(np.ones((8, 8)), pixel_size=2.0, unit="µm").unit == "µm⁻¹"


class TestShape:
    @pytest.mark.parametrize("shape", [(1, 1), (1, 9), (2, 2), (3, 5), (17, 4)])
    def test_tiny_and_thin_frames_do_not_raise(self, shape):
        result = spectrum(np.arange(np.prod(shape), dtype=float).reshape(shape))
        assert result.image.dtype == np.float32
        assert np.all(np.isfinite(result.image))
        assert result.levels[1] > result.levels[0]

    @pytest.mark.parametrize("shape", [(255, 255), (256, 256)])
    def test_zero_frequency_is_the_center_and_the_spectrum_is_symmetric(self, shape):
        result = spectrum(lattice(shape, angle=0.0), pixel_size=PIXEL_NM)
        assert result.center == (shape[0] // 2, shape[1] // 2)
        # A real image's spectrum is point-symmetric about zero frequency.
        row, column = result.center
        span = min(row, shape[0] - 1 - row)
        patch = result.image[row - span:row + span + 1, column - span:column + span + 1]
        assert np.allclose(patch, patch[::-1, ::-1], rtol=1e-4, atol=1e-4)

    def test_the_input_is_not_modified(self):
        image = lattice((64, 64))
        before = image.copy()
        spectrum(image, pixel_size=PIXEL_NM)
        spectrum(image, pixel_size=PIXEL_NM, size=16)
        assert np.array_equal(image, before)

    @pytest.mark.parametrize("bad", [np.zeros(8), np.zeros((2, 2, 2)), np.zeros((0, 4)),
                                     np.zeros((4, 4), complex), np.array([["a"]])])
    def test_not_a_real_2d_image_is_refused(self, bad):
        with pytest.raises(ValueError):
            spectrum(bad)

    @pytest.mark.parametrize("dtype", [np.uint8, np.uint16, np.int32, np.float32, np.float64])
    def test_every_detector_dtype_gives_the_same_picture(self, dtype):
        image = lattice((128, 128)).astype(dtype)
        result = spectrum(image, pixel_size=PIXEL_NM)
        reference = spectrum(image.astype(np.float64), pixel_size=PIXEL_NM)
        assert np.allclose(result.image, reference.image, atol=1e-3)


class TestReduced:
    def test_a_4096_frame_is_binned_before_the_transform(self, monkeypatch):
        transformed = []
        real = fft._transform
        monkeypatch.setattr(fft, "_transform",
                            lambda work: transformed.append(work.shape) or real(work))
        frame = np.random.default_rng(0).poisson(50, (4096, 4096)).astype(np.uint16)
        result = spectrum(frame, pixel_size=0.1, size=512)
        assert transformed == [(512, 512)]
        assert result.binning == 8 and result.image.shape == (512, 512)
        # Binned 8x, the step is still 1/(4096 · 0.1 nm).
        assert result.scale == pytest.approx((1 / 409.6, 1 / 409.6))

    def test_a_size_larger_than_the_frame_is_the_full_spectrum(self):
        image = lattice((100, 120))
        reduced = spectrum(image, pixel_size=PIXEL_NM, size=4096)
        full = spectrum(image, pixel_size=PIXEL_NM)
        assert reduced.binning == 1 and np.array_equal(reduced.image, full.image)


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
        peak = self._peak_bytes(lambda: spectrum(frame, pixel_size=0.1))
        assert peak / frame.size < 13.0, f"{peak / frame.size:.1f} bytes per pixel"

    def test_a_reduced_spectrum_never_copies_the_frame(self):
        frame = np.random.default_rng(0).poisson(50, (4096, 4096)).astype(np.uint16)
        peak = self._peak_bytes(lambda: spectrum(frame, pixel_size=0.1, size=512))
        # Less than the frame's own 2 bytes a pixel: it was read, never copied.
        assert peak / frame.size < 1.0, f"{peak / frame.size:.2f} bytes per pixel"


class TestContrast:
    def test_the_zero_frequency_is_not_the_brightest_pixel(self):
        result = spectrum(lattice((256, 256), mean=30000.0), pixel_size=PIXEL_NM)
        assert result.image[result.center] < result.image.max()

    def test_the_mean_does_not_change_the_display_range(self):
        # Detector counts, so both frames are exact in float32 and differ only
        # by their mean.
        noise = np.random.default_rng(0).poisson(20, (256, 256))
        frame = (lattice((256, 256), mean=200.0) + noise).astype(np.uint16)
        quiet = spectrum(frame, pixel_size=PIXEL_NM)
        bright = spectrum(frame + np.uint16(30000), pixel_size=PIXEL_NM)
        assert bright.levels == pytest.approx(quiet.levels, rel=1e-4)

    def test_a_bright_low_frequency_does_not_set_the_ceiling(self):
        # A vignette: the lowest frequencies hold far more power than the
        # lattice. The range is measured without them, so the lattice still
        # saturates rather than being compressed into the bottom of the scale.
        rows, columns = np.mgrid[:256, :256]
        vignette = 2e4 * np.exp(-((rows - 128) ** 2 + (columns - 128) ** 2) / (2 * 60.0 ** 2))
        result = spectrum(lattice((256, 256)) + vignette, pixel_size=PIXEL_NM)
        center_value = float(result.image[result.center[0], result.center[1] + 1])
        assert center_value > result.levels[1]
        spot = result.image.max()
        assert spot >= result.levels[1]

    def test_the_exposure_does_not_change_the_picture(self):
        # Normalised by the Nyquist edge: twice the dose, the same spectrum.
        image = lattice((128, 128)) + np.random.default_rng(0).normal(0, 5, (128, 128))
        once = spectrum(image, pixel_size=PIXEL_NM)
        twice = spectrum(2 * image, pixel_size=PIXEL_NM)
        assert np.allclose(once.image, twice.image, atol=1e-4)
