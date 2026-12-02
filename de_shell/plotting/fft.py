"""
fft.py — the power spectrum of an image, and where its frequencies are.

Every Direct Electron app shows one: Ground Crew under Imaging, Calibrate and
Motion, Autopilot beside any image source, SpyDE on a signal. They should all
draw the same picture and, more importantly, all put a reflection at the same
frequency. So the arithmetic lives here, once, as a pure function: an array in,
a display array plus its reciprocal-space scale out. No figure, no thread, no
state.

The method is Ground Crew's SerialEM-style display spectrum
(``workers/_motion_ops.py::_log_fft_math``), kept where it matters and changed
where the shell's job differs:

* **A centred crop of equal physical extent.** Ground Crew crops to a centred
  square so Thon rings stay circular on a non-square sensor. Here the crop is
  square in *length* rather than in pixels, so a frame with non-square pixels
  also gives an isotropic spectrum; with square pixels it is Ground Crew's
  square.
* **The mean is removed, then a 2.5 % cosine taper rolls the edges to zero.**
  The taper stops the frame's edges drawing a bright cross through the
  spectrum. Removing the mean first is what keeps the zero frequency from
  being a spike: a frame of mean 10⁴ otherwise puts its largest value at the
  centre *and* smears the window's own transform over the pixels around it.
* **Log of the magnitude, normalised by the Nyquist edge.** ``log(1 + 5·|F|/
  edge)`` is Ground Crew's scale, and dividing by the edge mean makes the
  picture independent of the frame's exposure.
* **The display range is a statistic of the spectrum without its centre.**
  Ground Crew stretches to 0–255 in place; the shell's figures take a range
  instead (``FigureView.show(clim=...)``), so the spectrum stays a log
  magnitude and the range rides beside it. The pixels within
  :data:`CENTER_EXCLUSION` of zero frequency are left out of it, so the lowest
  frequencies (a ramp in illumination, a vignette) cannot set the contrast.
* **Reduced** is new: the frame is binned to the display size *before* the
  transform. A 4096² frame on a 512-pixel pane costs a 512² FFT instead of a
  4096² one, which is the difference between a spectrum per live frame and one
  per second. The price is the frequencies past the binned Nyquist, which the
  pane could not have shown anyway.

The calibration follows from the transform: an N-point FFT over pixels of size
``p`` has a frequency step of ``1 / (N·p)``, so a lattice of spacing ``d``
lands ``N·p/d`` pixels from the centre, at frequency ``1/d``. Cycles, not
radians: no ``2π`` anywhere. Binning by ``b`` gives ``N/b`` points over pixels
of ``b·p``, the same step.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

#: Fraction of each edge the cosine taper rolls off. Ground Crew's (and
#: SerialEM's) 2.5 %: enough to stop the edge cross, little enough that the
#: lattice being measured keeps nearly all of its area.
TAPER_FRACTION = 0.025

#: Ground Crew's log scale: ``log(1 + LOG_SCALE · |F| / edge mean)``.
LOG_SCALE = 5.0

#: Radius around zero frequency, as a fraction of the spectrum's side, that the
#: display range ignores. Never fewer than three pixels, so a small spectrum
#: still loses its centre.
CENTER_EXCLUSION = 0.01

#: Percentiles of the rest of the spectrum that become the display range. The
#: floor is the noise; the ceiling lets the few brightest pixels — the
#: reflections being looked for — saturate rather than compress everything else.
LEVEL_PERCENTILES = (5.0, 99.9)

#: Subsample any axis longer than this before measuring the range, as
#: ``robust_levels`` does: percentiles over 16 M pixels are tens of ms.
LEVEL_SAMPLE = 1024

#: Reciprocal unit of an image with no pixel size: cycles per pixel.
UNCALIBRATED_UNIT = "px⁻¹"


@dataclass(frozen=True)
class Spectrum:
    """A display power spectrum and what its pixels mean.

    image
        float32 log magnitude, zero frequency at ``center``.
    scale
        Frequency per spectrum pixel, ``(along rows, along columns)``, in
        ``unit``. The two agree to within one pixel's rounding of the crop;
        they differ only when the pixels were not square to begin with.
    unit
        ``"<unit>⁻¹"`` of the pixel size given, or ``"px⁻¹"`` without one.
    center
        ``(row, column)`` of zero frequency. An image coordinate: anyplotlib
        puts coordinate ``i`` at the centre of pixel ``i``.
    levels
        The display range, measured without the centre.
    binning
        Real-space pixels summed along each side before the transform; 1 for a
        full spectrum.
    """
    image: np.ndarray
    scale: tuple[float, float]
    unit: str
    center: tuple[int, int]
    levels: tuple[float, float]
    binning: int

    def frequency(self, row: float, column: float) -> float:
        """The spatial frequency at an image coordinate, in ``unit``."""
        along_rows = (row - self.center[0]) * self.scale[0]
        along_columns = (column - self.center[1]) * self.scale[1]
        return math.hypot(along_rows, along_columns)


def _pixel_size_pair(pixel_size) -> tuple[float, float] | None:
    """``(along rows, along columns)``, or None for an uncalibrated image.

    A size that is not a finite positive number is no calibration at all, never
    a calibration of 1: a header that was never filled in reads 0.0, and a
    spectrum labelled nm⁻¹ over it would be wrong by an unknown factor.
    """
    if pixel_size is None:
        return None
    pair = np.broadcast_to(np.asarray(pixel_size, dtype=float), (2,))
    if not np.all(np.isfinite(pair)) or np.any(pair <= 0):
        return None
    return float(pair[0]), float(pair[1])


def _crop_sides(height: int, width: int,
                pixel_size: tuple[float, float]) -> tuple[int, int]:
    """Rows and columns of the largest centred crop that is square in length."""
    extent = min(height * pixel_size[0], width * pixel_size[1])
    # The small tolerance keeps an exact fit (a square frame of square pixels)
    # from losing a row to floating point.
    rows = min(height, math.floor(extent / pixel_size[0] * (1 + 1e-9)))
    columns = min(width, math.floor(extent / pixel_size[1] * (1 + 1e-9)))
    return max(rows, 1), max(columns, 1)


def _binned(image: np.ndarray, rows: int, columns: int,
            binning: int) -> np.ndarray:
    """The centred ``rows × columns`` region binned by *binning*, as float32.

    The only full-size copy a full spectrum makes is the float32 one here; a
    reduced spectrum makes none at all. Binning sums one axis at a time through
    reshaped VIEWS — splitting an axis never needs a copy — and numpy casts a
    reduction's input in small buffers, so the frame is read once and never
    materialised as float.
    """
    height, width = image.shape
    top = (height - rows * binning) // 2
    left = (width - columns * binning) // 2
    region = image[top:top + rows * binning, left:left + columns * binning]
    if binning == 1:
        return region.astype(np.float32)
    summed_rows = region.reshape(rows, binning, columns * binning).sum(
        axis=1, dtype=np.float32)
    binned = summed_rows.reshape(rows, columns, binning).sum(axis=2, dtype=np.float32)
    binned *= np.float32(1.0 / (binning * binning))
    return binned


def _taper(work: np.ndarray) -> None:
    """Roll each edge to zero with a cosine ramp, in place.

    In place on edge strips only: a full 2-D window would be one more
    full-size array for a multiply that leaves 95 % of the pixels unchanged.
    """
    rows, columns = work.shape
    for axis, length in ((0, rows), (1, columns)):
        ramp_length = max(int(length * TAPER_FRACTION), 1)
        if 2 * ramp_length >= length:
            continue
        ramp = (0.5 * (1.0 - np.cos(np.linspace(0.0, np.pi, ramp_length)))
                ).astype(np.float32)
        if axis == 0:
            work[:ramp_length, :] *= ramp[:, None]
            work[-ramp_length:, :] *= ramp[::-1, None]
        else:
            work[:, :ramp_length] *= ramp[None, :]
            work[:, -ramp_length:] *= ramp[None, ::-1]


#: Rows (then columns) transformed per call by :func:`_transform`.
TRANSFORM_BLOCK = 32


def _transform(work: np.ndarray) -> np.ndarray:
    """The 2-D FFT of float32 *work*, as complex64, in blocks of rows then columns.

    Not ``np.fft.fft2``: numpy's transform allocates working buffers the size of
    its whole input — measured 48 bytes per pixel at peak for a float32 2048²,
    six float64 frames' worth, against the 8 of the complex64 answer. Called a
    block at a time with ``out=``, each call's buffers are the size of one block
    and the peak is the answer itself; the result is identical and no slower.
    A spectrum's whole peak is then 12.5 bytes per transformed pixel: this
    complex64 answer beside the float32 working copy, and no float64 array.
    ``out=`` needs numpy 2, so an older numpy takes ``fft2`` and its peak.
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
    """The display range of *spectrum*, measured without its centre."""
    rows, columns = spectrum.shape
    step = max(1, max(rows, columns) // LEVEL_SAMPLE)
    sample = spectrum[::step, ::step]
    row_index = np.arange(0, rows, step)[:, None] - center[0]
    column_index = np.arange(0, columns, step)[None, :] - center[1]
    exclusion = max(3.0, CENTER_EXCLUSION * min(rows, columns))
    outside = row_index ** 2 + column_index ** 2 > exclusion ** 2
    values = sample[outside] if outside.any() else sample.ravel()
    low, high = (float(v) for v in np.percentile(values, LEVEL_PERCENTILES))
    if not high > low:
        high = float(values.max())
    if not high > low:
        high = low + 1.0
    return low, high


def spectrum(image: np.ndarray, *, pixel_size=None, unit: str = "nm",
             size: int | None = None) -> Spectrum:
    """The windowed log-magnitude spectrum of *image*, and its calibration.

    Parameters
    ----------
    image
        A 2-D array of any real dtype, any shape. It is never modified.
    pixel_size
        Real-space size of one pixel in *unit*: one number, or ``(along rows,
        along columns)`` for non-square pixels. None, zero, negative or
        non-finite means uncalibrated, and the spectrum is in ``px⁻¹``.
    unit
        The unit of *pixel_size*. The spectrum's unit is its reciprocal.
    size
        None for the full spectrum. A number for a reduced one: the frame is
        binned by the smallest whole factor that brings its longer side to at
        most *size* pixels, before the transform.
    """
    frame = np.asarray(image)
    if frame.ndim != 2 or frame.size == 0:
        raise ValueError(f"a spectrum needs a 2-D image, not shape {frame.shape}")
    if not np.issubdtype(frame.dtype, np.number) or np.iscomplexobj(frame):
        raise ValueError(f"a spectrum needs a real image, not {frame.dtype}")
    calibration = _pixel_size_pair(pixel_size)
    lengths = calibration if calibration is not None else (1.0, 1.0)

    rows, columns = _crop_sides(*frame.shape, lengths)
    binning = 1 if size is None else math.ceil(max(rows, columns) / max(int(size), 1))
    # Never past the shorter side, which only pixels of extreme aspect reach:
    # that side would bin to nothing.
    binning = max(1, min(binning, rows, columns))
    rows, columns = rows // binning, columns // binning

    work = _binned(frame, rows, columns, binning)
    work -= np.float32(work.mean(dtype=np.float64))
    _taper(work)

    transform = _transform(work)
    del work
    magnitude = np.abs(transform).astype(np.float32, copy=False)
    del transform
    magnitude = np.fft.fftshift(magnitude)

    edge = np.concatenate((magnitude[0, :], magnitude[-1, :],
                           magnitude[:, 0], magnitude[:, -1]))
    edge_mean = float(edge.mean(dtype=np.float64))
    magnitude *= np.float32(LOG_SCALE / edge_mean if edge_mean > 1e-12 else LOG_SCALE)
    np.log1p(magnitude, out=magnitude)

    center = (rows // 2, columns // 2)
    # The zero frequency is the mean removed above, so its value is rounding
    # noise. Given its neighbours' value it reads as part of the picture rather
    # than a hole, and a range taken over the whole array cannot land on it.
    neighbours = magnitude[max(center[0] - 1, 0):center[0] + 2,
                           max(center[1] - 1, 0):center[1] + 2]
    magnitude[center] = np.float32(
        (float(neighbours.sum(dtype=np.float64)) - float(magnitude[center]))
        / max(neighbours.size - 1, 1))

    scale = (1.0 / (rows * binning * lengths[0]),
             1.0 / (columns * binning * lengths[1]))
    return Spectrum(
        image=magnitude,
        scale=scale,
        unit=f"{unit}⁻¹" if calibration is not None else UNCALIBRATED_UNIT,
        center=center,
        levels=_levels(magnitude, center),
        binning=binning,
    )
