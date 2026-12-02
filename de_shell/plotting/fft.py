"""
fft.py — the power spectrum of an image, and where its frequencies are.

Every Direct Electron app shows one: Ground Crew under Imaging, Calibrate and
Motion, Autopilot beside any image source, SpyDE on a signal. They should all
draw the same picture and, more importantly, all put a reflection at the same
frequency. So the arithmetic lives here, once, as a pure function: an array in,
a display array plus its reciprocal-space scale out. No figure, no thread, no
state.

**Full and Reduced are DE-MC's two FFT views.** DE-Server transforms the whole
frame (``CameraServer/DEFrameProcessor/GPUFrameProcessor.cu`` 5826–5897; how
it windows it is below), and the display samples the spectrum about its centre
(``Processor.cpp:1687`` forces ``displayCentered`` for an FFT;
``GPUFrameProcessor.cu:6467-6477``). DE-MC's Reduced FFT only doubles that
display zoom (``DEServerGUI/Controls/ImageControl.xaml.cs:406-407``): it is the
inner half of the frequencies, up to half Nyquist, shown at twice the
magnification. Here:

* *Full* is every frequency up to Nyquist.
* *Reduced* is the centre half of the full spectrum — the same frequencies at
  the same step, cut, never resampled. Nothing is binned before the transform:
  binning folds every frequency above its own Nyquist back inside it, and a
  0.15 nm lattice then draws a saturated reflection at 0.42 nm that is not in
  the specimen.

**``size`` bounds the cost, by cropping.** A 4096² transform is two seconds; a
pane is 512 pixels. With ``size`` the frame is first cut to a centred region:
``size`` pixels across for Full, ``2·size`` for Reduced, so either comes out at
most ``size`` across. A crop keeps the full Nyquist and every frequency in its
true place — the spectrum is that of the centre of the frame, with a coarser
step. Measured on a 4096² uint16 frame (numpy's single-threaded transform):
Full without ``size`` 1.9 s, Full at ``size=512`` about 25 ms, Reduced at
``size=512`` about 100 ms. Reduced transforms twice the side, so at the same
``size`` it costs four times Full: budget for that when offering it on a live
view. None of that belongs on the
thread that paints, nor on every frame of a 400 fps live view: a caller runs it
on a worker, latest frame wins, and drops the frames that arrived while it
worked. It is a spectrum of the newest frame a few times a second, not one per
frame.

The method otherwise follows Ground Crew's display spectrum
(``workers/_motion_ops.py::_log_fft_math``):

* **A centred crop of equal physical extent**, so Thon rings stay circular. It
  is square in length rather than in pixels, so non-square pixels also give an
  isotropic spectrum.
* **The mean is removed, then a Hann window.** Ground Crew used a 2.5 % edge
  taper, which is all but a rectangle: its transform smears a strong
  reflection along its row and column across the whole spectrum. Hann's side
  lobes fall off as the cube of the distance. Removing the mean first keeps
  the zero frequency, and the window's own transform around it, from being a
  spike.

**Where this differs from DE-Server, on purpose.** DE-Server pads a
non-square frame to a square with zeros (``GPUFrameProcessor.cu:5853``,
``GPUOutput.cu:1217-1223``), weights it with a cosine — the square root of a
Hann window (``GPUOutput.cu:1225``) — and keeps the mean. Each choice is
replaced for the same reason, a cleaner picture of the same frequencies:

* the crop puts no edge in the frame, where zero padding puts a step from the
  data to zero along two sides, and the step streaks the spectrum;
* a cosine window falls to zero with a slope, so its side lobes fall off only
  as the square of the distance, and a strong reflection's skirt still shows
  across the spectrum; Hann's fall as the cube;
* with the mean kept, the zero frequency is the brightest pixel by orders of
  magnitude and its window lobe covers the lowest frequencies around it.

The frequencies themselves, and so every calibration and ring, are the same
either way: an N-point transform over pixels of size ``p`` (below).
* **``log(1 + 5·|F| / edge mean)``**, normalised by the Nyquist edge so the
  picture does not change with the exposure.
* **The display range is measured without the low frequencies.** The disc
  within :data:`CENTER_EXCLUSION` of zero frequency — illumination ramps,
  vignettes, the specimen's outline — is left out, so the reflections, not the
  background, decide the contrast.

The calibration follows from the transform: an N-point FFT over pixels of size
``p`` has a frequency step of ``1 / (N·p)``, so a lattice of spacing ``d``
lands ``N·p/d`` pixels from the centre, at frequency ``1/d``. Cycles, not
radians: no ``2π`` anywhere.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from de_shell.plotting.calibration import (
    CYCLES_PER_PIXEL,
    pixel_size_pair,
    reciprocal_of,
)
from de_shell.plotting.levels import robust_levels

#: Ground Crew's log scale: ``log(1 + LOG_SCALE · |F| / edge mean)``.
LOG_SCALE = 5.0

#: Radius around zero frequency, as a fraction of the spectrum's side, that the
#: display range ignores: frequencies with a period longer than a twentieth of
#: the region. Never fewer than three pixels.
CENTER_EXCLUSION = 0.05

#: Percentiles of the rest of the spectrum that become the display range. The
#: floor is the noise; the ceiling lets the few brightest pixels — the
#: reflections being looked for — saturate rather than compress everything else.
LEVEL_PERCENTILES = (5.0, 99.9)

#: Sample any side longer than this when measuring the display range.
LEVEL_SAMPLE = 1024

#: Rows (then columns) transformed per call by :func:`_transform`.
TRANSFORM_BLOCK = 32


@dataclass(frozen=True, eq=False)
class Spectrum:
    """A display power spectrum and what its pixels mean.

    Compared and hashed by identity: two spectra are not equal because their
    pixels are.

    image
        float32 log magnitude, zero frequency at ``center``.
    scale
        Frequency per spectrum pixel, ``(along rows, along columns)``, in
        ``unit``. The two agree to within one pixel's rounding of the crop.
    unit
        The reciprocal of the pixel size's unit, or ``px⁻¹`` without one.
    center
        ``(row, column)`` of zero frequency, as an image coordinate (anyplotlib
        puts coordinate ``i`` at the centre of pixel ``i``).
    levels
        The display range, measured without the low frequencies.
    region
        ``(rows, columns)`` of the frame that was transformed: the centred
        crop. Smaller than the frame when it was not square in length, or when
        ``size`` capped it.
    reduced
        Whether this is the inner half of the frequencies only.
    """
    image: np.ndarray
    scale: tuple[float, float]
    unit: str
    center: tuple[int, int]
    levels: tuple[float, float]
    region: tuple[int, int]
    reduced: bool

    def frequency(self, row: float, column: float) -> float:
        """The spatial frequency at an image coordinate, in ``unit``."""
        along_rows = (row - self.center[0]) * self.scale[0]
        along_columns = (column - self.center[1]) * self.scale[1]
        return math.hypot(along_rows, along_columns)


def _region(height: int, width: int, pixel_size: tuple[float, float],
            limit: int | None) -> tuple[int, int]:
    """Rows and columns of the largest centred crop that is square in length,
    and at most *limit* pixels along its longer side."""
    extent = min(height * pixel_size[0], width * pixel_size[1])
    # The small tolerance keeps an exact fit (a square frame of square pixels)
    # from losing a row to floating point.
    rows = min(height, math.floor(extent / pixel_size[0] * (1 + 1e-9)))
    columns = min(width, math.floor(extent / pixel_size[1] * (1 + 1e-9)))
    if limit is not None and max(rows, columns) > limit:
        shrink = limit / max(rows, columns)
        rows, columns = math.floor(rows * shrink), math.floor(columns * shrink)
    return max(rows, 1), max(columns, 1)


def _window(length: int) -> np.ndarray:
    """A periodic Hann window of *length*, float32; ones below three samples."""
    if length < 3:
        return np.ones(length, dtype=np.float32)
    return (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(length) / length)).astype(np.float32)


def _transform(work: np.ndarray) -> np.ndarray:
    """The 2-D FFT of float32 *work*, as complex64, in blocks of rows then columns.

    Not ``np.fft.fft2``: numpy's transform allocates working buffers the size of
    its whole input — measured 48 bytes per pixel at peak for a float32 2048²,
    six float64 frames' worth, against the 8 of the complex64 answer. Called a
    block at a time with ``out=``, each call's buffers are the size of one block
    and the peak is the answer itself; the result is identical and no slower.
    A spectrum's whole peak is then 12.5 bytes per transformed pixel: this
    complex64 answer beside the float32 working copy, and no float64 array.

    That bound needs numpy 2, which added ``out=``. Under numpy 1 this falls
    back to ``fft2``, which computes in complex128 and peaks near 48 bytes per
    pixel; ``size`` is then what keeps a large frame affordable.
    """
    if np.lib.NumpyVersion(np.__version__) < "2.0.0":
        return np.fft.fft2(work).astype(np.complex64, copy=False)
    rows, columns = work.shape
    transform = np.empty((rows, columns), dtype=np.complex64)
    for start in range(0, rows, TRANSFORM_BLOCK):
        block = slice(start, start + TRANSFORM_BLOCK)
        np.fft.fft(work[block], axis=1, out=transform[block])
    for start in range(0, columns, TRANSFORM_BLOCK):
        block = slice(start, start + TRANSFORM_BLOCK)
        np.fft.fft(transform[:, block], axis=0, out=transform[:, block])
    return transform


def _levels(spectrum: np.ndarray, center: tuple[int, int]) -> tuple[float, float]:
    """The display range of *spectrum*, measured without its low frequencies."""
    rows, columns = spectrum.shape
    # Every step-th pixel, as `robust_levels` samples: the percentiles of a
    # million pixels are those of sixteen million to well within a level, and
    # the mask and the float64 values it measures stay that size.
    step = max(1, max(rows, columns) // LEVEL_SAMPLE)
    sample = spectrum[::step, ::step]
    row_offset = (np.arange(0, rows, step, dtype=np.float32) - center[0])[:, None] ** 2
    column_offset = (np.arange(0, columns, step, dtype=np.float32) - center[1])[None, :] ** 2
    exclusion = max(3.0, CENTER_EXCLUSION * min(rows, columns))
    outside = row_offset + column_offset > exclusion ** 2
    values = sample[outside] if outside.any() else sample.ravel()
    return robust_levels(values, low=LEVEL_PERCENTILES[0], high=LEVEL_PERCENTILES[1],
                         sample=values.size)


def spectrum(image: np.ndarray, *, pixel_size=None, unit: str | None = None,
             size: int | None = None, reduced: bool = False) -> Spectrum:
    """The windowed log-magnitude spectrum of *image*, and its calibration.

    Parameters
    ----------
    image
        A 2-D array of any real dtype, any shape. It is never modified.
    pixel_size
        Real-space size of one pixel in *unit*: one number, or ``(along rows,
        along columns)`` for non-square pixels.
    unit
        The unit of *pixel_size*. Without one — or without a finite, positive
        pixel size — the image is uncalibrated and the spectrum reads ``px⁻¹``;
        a unit is never assumed.
    size
        None to transform the whole frame. A positive number to transform only
        a centred region, so the spectrum is at most *size* pixels across.
    reduced
        DE-MC's Reduced FFT: the inner half of the frequencies only.
    """
    frame = np.asarray(image)
    if frame.ndim != 2 or frame.size == 0:
        raise ValueError(f"a spectrum needs a 2-D image, not shape {frame.shape}")
    if not np.issubdtype(frame.dtype, np.number) or np.iscomplexobj(frame):
        raise ValueError(f"a spectrum needs a real image, not {frame.dtype}")
    if size is not None and int(size) <= 0:
        raise ValueError(f"a spectrum's size must be positive, not {size}")
    calibration = pixel_size_pair(pixel_size, unit)
    lengths = calibration if calibration is not None else (1.0, 1.0)

    limit = None if size is None else int(size) * (2 if reduced else 1)
    rows, columns = _region(*frame.shape, lengths, limit)
    top, left = (frame.shape[0] - rows) // 2, (frame.shape[1] - columns) // 2
    work = frame[top:top + rows, left:left + columns].astype(np.float32)
    work -= np.float32(work.mean(dtype=np.float64))
    work *= _window(rows)[:, None]
    work *= _window(columns)[None, :]

    transform = _transform(work)
    del work
    magnitude = np.abs(transform)
    del transform
    magnitude = np.fft.fftshift(magnitude)
    center = (rows // 2, columns // 2)
    if reduced:
        kept_rows, kept_columns = max(rows // 2, 1), max(columns // 2, 1)
        first_row = center[0] - kept_rows // 2
        first_column = center[1] - kept_columns // 2
        magnitude = magnitude[first_row:first_row + kept_rows,
                              first_column:first_column + kept_columns].copy()
        center = (kept_rows // 2, kept_columns // 2)

    edge = np.concatenate((magnitude[0, :], magnitude[-1, :],
                           magnitude[:, 0], magnitude[:, -1]))
    edge_mean = float(edge.mean(dtype=np.float64))
    magnitude *= np.float32(LOG_SCALE / edge_mean if edge_mean > 1e-12 else LOG_SCALE)
    np.log1p(magnitude, out=magnitude)

    # The zero frequency is the mean removed above, so its value is rounding
    # noise. Given its neighbours' value it reads as part of the picture rather
    # than a hole, and a range taken over the whole array cannot land on it.
    neighbours = magnitude[max(center[0] - 1, 0):center[0] + 2,
                           max(center[1] - 1, 0):center[1] + 2]
    magnitude[center] = np.float32(
        (float(neighbours.sum(dtype=np.float64)) - float(magnitude[center]))
        / max(neighbours.size - 1, 1))

    return Spectrum(
        image=magnitude,
        scale=(1.0 / (rows * lengths[0]), 1.0 / (columns * lengths[1])),
        unit=reciprocal_of(unit) if calibration is not None else CYCLES_PER_PIXEL,
        center=center,
        levels=_levels(magnitude, center),
        region=(rows, columns),
        reduced=bool(reduced),
    )
