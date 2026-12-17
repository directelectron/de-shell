"""
figure.py — a single image pane, created once and repainted in place.

The smallest correct anyplotlib figure a shell app can own. Creating one emits
its HTML to the renderer, which mounts it in an iframe keyed by ``fig_id``;
every later frame is a ``set_data`` push down the same channel, so the iframe is
never rebuilt and the user's zoom survives the next frame.

**This is deliberately the small shape, not SpyDE's.** SpyDE's ``Plot`` carries
the array cache, the tiered navigator read, overlay layers and tile mode — all
of which exist because it displays multi-gigabyte lazy datasets on disk. A live
camera hands over a frame that is already in RAM, so none of it applies. The
shared wrapper is the in-memory core; an app that needs the out-of-core
machinery layers it on top rather than the shell carrying it for everyone.

It satisfies the WindowController protocol (a ``window_id`` and a ``close()``),
so a session's window registry can own its lifetime.

Two things here are easy to get wrong and cost a debugging session each; both
are enforced rather than documented-and-hoped:

* **Registration mints the fig_id.** ``_electron.register(fig)`` attaches the
  trait observers that turn a later ``set_data`` into a push, and returns the id
  the renderer routes those pushes by. Inventing an id instead leaves the figure
  unregistered: it mounts, sizes and titles correctly, and then never updates,
  with no error anywhere.
* **Levels are robust by default.** One hot pixel — which every real detector
  has — sets the ceiling under a plain min/max and renders the whole image
  black.
"""
from __future__ import annotations

import dataclasses
import functools
import logging
import warnings
from collections.abc import Sequence

import numpy as np

import anyplotlib as apl
import anyplotlib._electron as _electron
from anyplotlib.embed import build_standalone_html

from de_shell.ipc import emit
from de_shell.plotting.colormaps import DEFAULT_COLORMAP
# Re-exported: apps import the display range from here.
from de_shell.plotting.levels import LEVEL_SAMPLE, robust_levels  # noqa: F401
from de_shell.plotting.calibration import Calibration
from de_shell.plotting.measure import Measurement

log = logging.getLogger(__name__)


#: Figure chrome background. The apps are dark; anyplotlib's template is not.
FIGURE_BACKGROUND = "#1e1e2e"

#: Injected into every figure frame: the figure document must never SCROLL.
#:
#: anyplotlib lays its panel out at the size the app reports and then wraps it
#: in ~16 px of its own chrome, so the figure document is always a little taller
#: than the frame it lives in. Nothing shows that — the overflow is clipped —
#: until something inside gets FOCUS: the first pointer entry focuses the plot
#: canvas, the browser scrolls that focused element into view, and the whole
#: picture jumps up by half the overflow. Once. On the first hover of a fresh
#: pane, which is exactly what an operator reads as "the FFT moved".
#:
#: CSS cannot stop it. `overflow: hidden` still leaves a programmatically
#: scrollable box, and `overflow: clip` on the root propagates to the viewport,
#: which Chromium scrolls anyway (measured, both).
#:
#: So the scroll is UNDONE, on the capture phase, the moment it happens. The
#: figure's own pan and zoom never touch document scroll — they are canvas
#: transforms — so a scrolled figure document is always this artefact and never
#: something a user asked for. Assigning 0 to an already-0 offset does not
#: re-fire, so this settles rather than loops.
#: BOTH boxes, deliberately: which one actually scrolls depends on the overflow
#: cascade — with `html` hidden the viewport cannot scroll and `body` keeps a
#: scroll box of its own, and the focus scroll lands on whichever it is
#: (measured: `body` under the style above, `html` when the root is `clip`).
PIN_SCROLL = (
    "<script>addEventListener('scroll',function(){"
    "var d=document,b=[d.documentElement,d.body,d.scrollingElement];"
    "for(var i=0;i<b.length;i++){var e=b[i];if(!e)continue;"
    "if(e.scrollTop)e.scrollTop=0;if(e.scrollLeft)e.scrollLeft=0}"
    "},{capture:true,passive:true})</script>"
)

#: Relays anyplotlib's hover readout (`apl:readout`, which fires whether or not
#: the pill is shown) to the host page, for `FigureFrame`'s `onReadout`.
#: `info` is null when the cursor leaves the image.
RELAY_READOUT = (
    "<script>document.addEventListener('apl:readout',function(e){"
    "if(parent!==window)parent.postMessage({type:'apl_readout',info:e.detail},'*')"
    "})</script>"
)


def fill_iframe_html(html: str, *, background: str = FIGURE_BACKGROUND,
                     extra_head: str = "") -> str:
    """Make a standalone figure FILL its iframe, and match the app's theme.

    Load-bearing for any app that drives figure size with
    ``_electron.resize_figure``. anyplotlib's standalone template pins
    ``html``/``body`` to the figure's INITIAL pixel size with
    ``overflow:hidden`` — correct for a fixed docs or notebook embed. A shell app
    resizes the figure live, so once the pane is larger than that initial size
    the grown figure is CLIPPED to the old body box: the image spills past the
    panel and the bottom is cut off, while everything around it looks fine.

    ``extra_head`` is injected alongside, for an app that needs its own script in
    the frame (SpyDE relays a pointerdown to bring its subwindow to the front).
    """
    style = (f"<style>html,body{{background:{background} !important;color-scheme:dark;"
             "width:100% !important;height:100% !important;overflow:hidden}"
             f"#widget-root{{background:{background} !important;"
             "width:100% !important;height:100% !important;display:block !important}"
             "</style>")
    return html.replace("<body>",
                        style + PIN_SCROLL + RELAY_READOUT + extra_head + "<body>", 1)


class FigureView:
    """One always-on image pane.

    Parameters
    ----------
    window_id
        The window this figure belongs to, as minted by the session.
    title
        Shown above the image and used as the window title.
    colormap
        Initial colormap name.
    gpu
        Passed through to ``imshow``. ``"auto"`` renders large scalar images on
        the GPU and falls back to Canvas2D for small ones, RGB, and machines
        without it; ``"off"`` forces Canvas2D (what a CPU-reference screenshot
        test wants).
    """

    def __init__(self, window_id: int, title: str = "", *,
                 colormap: str = DEFAULT_COLORMAP, gpu: str = "auto") -> None:
        self.window_id = window_id
        self.title = title
        #: Assigned by `open()` from `_electron.register` — see the module note.
        self.fig_id: str | None = None
        self._fig = None
        self._axes = None
        self._plot2d = None
        self._colormap = colormap
        self._gpu = gpu
        self._closed = False
        self._tiled = False
        #: The last frame `show` painted, for `auto_clim`. One reference, not a
        #: copy; None while tiled, since `show` is not on that path.
        self._last_frame = None
        #: (rows, columns) of the image on screen, for placing labels inside it.
        self._shape: tuple[int, int] | None = None
        #: What one pixel measures; None reads in pixels. See `set_calibration`.
        self._calibration: Calibration | None = None
        self._measurements: list[Measurement] = []

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    @property
    def is_open(self) -> bool:
        return self._plot2d is not None and not self._closed

    def open(self, shape: tuple[int, int], *, is_navigator: bool = False) -> str | None:
        """Create the figure and send it to the renderer. Idempotent.

        *shape* is the frame size to lay out for. Passing the REAL size (rather
        than a small stand-in) matters: a placeholder of a different shape makes
        the pane resize the moment the first frame lands, which reads as the
        window jumping.

        Returns the fig_id.
        """
        if self._fig is not None:
            return self.fig_id
        h, w = int(shape[0]), int(shape[1])
        self._shape = (h, w)
        self._fig, axes_obj = apl.subplots(1, 1)
        self._axes = axes_obj[0][0] if isinstance(axes_obj, list) else axes_obj
        self._plot2d = self._axes.imshow(
            np.zeros((h, w), dtype=np.float32), cmap=self._colormap, gpu=self._gpu)
        if self.title:
            self._plot2d.set_title(self.title)

        # Register BEFORE building the HTML: registration attaches the trait
        # observers AND mints the id, so the HTML must be built with that id.
        self.fig_id = _electron.register(self._fig)
        html = fill_iframe_html(
            build_standalone_html(self._fig, fig_id=self.fig_id, resizable=False))

        emit({
            "type": "figure",
            "fig_id": self.fig_id,
            "window_id": self.window_id,
            "html": html,
            "title": self.title,
            "is_navigator": is_navigator,
            "aspect": (w / h) if h else None,
        })
        return self.fig_id

    def close(self) -> None:
        """WindowController.close — idempotent, and never raises during teardown."""
        if self._closed:
            return
        self._closed = True
        self._tiled = False
        self._plot2d = None
        self._axes = None
        self._fig = None
        self._last_frame = None      # a closed figure must not pin a 4096² frame
        self._measurements = []

    # ── Painting ──────────────────────────────────────────────────────────────

    def show(self, frame: np.ndarray, *,
             clim: tuple[float, float] | None = None) -> bool:
        """Paint one frame. **Main thread only** — see the threading contract in
        ``de_shell.actions.lifecycle``.

        ``clim=None`` re-derives a robust range per frame, which is what a live
        scene wants; pass an explicit range to hold contrast steady across
        frames. Returns whether the paint landed, so a caller that must know
        (a live preview, a test) is not left inferring it from a counter that
        increments either way.

        A frame of a different shape is a different picture — a source switch,
        an image replaced by its spectrum — so the rulers and rings on the old
        one are dropped and the calibration with them, rather than left reading
        the new picture in the old one's pixels and units. The caller sets the
        new calibration and measures again.
        """
        if not self.is_open:
            return False
        shape = tuple(int(n) for n in np.shape(frame)[:2])
        reshaped = shape != self._shape
        if reshaped:
            self._drop_measurements()
            self._shape = shape
            self._calibration = None
        try:
            # Pin BEFORE set_data when the plot is already tiled (a figure
            # opened at a large shape tiles on its zeros placeholder), so the
            # frame is encoded over a valid band in the same push. The
            # after-call catches the other route: this set_data being the one
            # that swaps the plot into tile mode.
            pinned = self._pin_tile_band(frame)
            self._plot2d.set_data(
                frame, clim=clim if clim is not None else robust_levels(frame))
            if not pinned and self._pin_tile_band(frame):
                # Swapped mid-call: the push above quantised over the encoder's
                # display-window fallback; re-encode once over the real band.
                self._plot2d.update_tile_source()
            if reshaped:
                # AFTER set_data: anyplotlib keeps the old frame's axes across a
                # new shape, so a click at column 400 of a 512-wide frame shown
                # on a pane opened 128 wide would read 99.4.
                self._apply_extent()
            # Kept so Auto can re-derive a range later. A live scene re-derives
            # per frame and never needs it, but a STILL figure — a calibration
            # image, a motion average — has no next frame to hand the job to,
            # so without this its Auto button has nothing to compute from.
            self._last_frame = frame
            return True
        except Exception as e:
            log.debug("painting figure %s failed: %s", self.fig_id, e)
            return False

    def _pin_tile_band(self, frame: np.ndarray) -> bool:
        """Give a tiled plot a valid quantisation band, from *frame* itself.

        anyplotlib auto-tiles any frame over its size threshold and derives the
        raw_min/raw_max band ONCE — from whatever the tile source holds at
        enable time. A figure opened at a large shape tiles on its ZEROS
        placeholder, so the band comes out (0, 0), and `_set_data_tiled` never
        re-derives it. The two ends of the protocol then disagree about that
        degenerate band: the Python encoder falls back to the display window,
        but the frontend LUT honours (0, 0) — every byte maps below the display
        floor and the pane renders black however good the data. (`set_tile_band`
        documents the same failure for the explicit-tile live path, which is
        why the camera view survived while every large STILL — Calibrate, the
        FFT panels, Motion sums — went black.)

        Returns whether the band was already valid or has been pinned; False
        means the plot is not in tile mode (nothing to do). Upstream fix worth
        proposing (CSSFrancis/anyplotlib): derive the band in `_set_data_tiled`,
        and treat raw_max <= raw_min as unset in the frontend LUT.
        """
        st = getattr(self._plot2d, "_state", None)
        if not isinstance(st, dict) or not st.get("tile_enabled"):
            return False
        lo, hi = st.get("raw_min"), st.get("raw_max")
        if lo is not None and hi is not None and hi > lo:
            return True
        arr = np.asarray(frame)
        if arr.size == 0:
            return False
        if arr.dtype.kind == "f":
            # nanmin/nanmax rather than a finite mask: the mask materialises a
            # copy of the frame (~½ GB transient on an 8k float), this doesn't.
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)  # all-NaN frame
                lo, hi = float(np.nanmin(arr)), float(np.nanmax(arr))
            if not (np.isfinite(lo) and np.isfinite(hi)):
                finite = arr[np.isfinite(arr)]      # rare: ±inf in the frame
                if finite.size == 0:
                    return False
                lo, hi = float(finite.min()), float(finite.max())
        else:
            lo, hi = float(arr.min()), float(arr.max())
        if not hi > lo:
            hi = lo + 1.0
        st["raw_min"], st["raw_max"] = lo, hi
        return True

    @property
    def last_frame(self):
        """The last frame painted by :meth:`show`, or None.

        For a caller that needs to recompute something ABOUT the displayed
        pixels — a histogram to re-send after the range changed, say — rather
        than re-deriving it from wherever the frame originally came from.
        """
        return self._last_frame

    def auto_clim(self) -> tuple[float, float] | None:
        """Re-derive the robust display range from the last painted frame.

        Returns the range applied, or None when there is nothing to derive it
        from — a figure that has only ever been tiled (``show`` is never called
        in tile mode) or one that has not painted yet.
        """
        frame = self._last_frame
        if frame is None:
            return None
        lo, hi = robust_levels(frame)
        return (float(lo), float(hi)) if self.set_clim(lo, hi) else None

    # ── Tiled display ─────────────────────────────────────────────────────────

    def enable_tile(self, backend, *, integration_method: str = "mean") -> bool:
        """Render through a :class:`TileBackend` instead of pushed frames.

        anyplotlib then owns the loop: it shows a downsampled overview as the
        base and, on its own debounced ``view_changed``, asks the backend for a
        hi-res tile of just the visible region at panel resolution. So the
        source can be larger than anything worth sending whole — an 8192²
        detector, or a camera that is only ever asked for the crop on screen.

        Backends are duck-typed (``full_shape``, ``dtype``, ``origin``,
        ``extent()``, ``sample()``); the shell requires no particular class.

        Returns whether tiling was enabled — an anyplotlib without the tile API
        is a soft failure, and the caller can fall back to :meth:`show`.
        """
        if not self.is_open or not hasattr(self._plot2d, "enable_tile"):
            return False
        try:
            self._plot2d.enable_tile(backend, integration_method=integration_method)
            self._tiled = True
            return True
        except Exception as e:
            log.warning("enable_tile failed, falling back to pushed frames: %s", e)
            return False

    @property
    def is_tiled(self) -> bool:
        return self._tiled

    def refresh_tile(self) -> bool:
        """Re-read the CURRENT view from the backend — the live-data path.

        The zoom and pan persist across the refresh, which is the contract that
        matters for a live camera: new pixels arrive without the user's
        viewport being reset out from under them.
        """
        if not self.is_open or not self._tiled:
            return False
        try:
            self._plot2d.update_tile_source()
            return True
        except Exception as e:
            log.debug("refresh_tile failed: %s", e)
            return False

    def set_tile_band(self, lo: float, hi: float) -> bool:
        """Fix the tile QUANTISATION band (raw_min/raw_max) and re-encode.

        anyplotlib derives this band once, at `enable_tile`, by sampling the
        backend — which cannot work for a source that has no data yet (a real
        DE Server serves no frame before an acquisition, and the tile source
        deliberately answers zeros until then). With the band unset, tile
        bytes are quantised over fallback guesses and the display window then
        re-windows THOSE — on real hardware that rendered a healthy frame as
        a black pane. The caller knows the true whole-frame range (the
        server's histogram rides along with every read) and pins the band
        here the moment data exists, or when the range outgrows it.

        Reaches into `_plot2d._state` because anyplotlib has no public
        band-setter yet — worth an upstream API (CSSFrancis/anyplotlib);
        until then this is the one sanctioned touch point.
        """
        if not self.is_open or not self._tiled:
            return False
        try:
            st = self._plot2d._state
            st["raw_min"], st["raw_max"] = float(lo), float(hi)
            self._plot2d.update_tile_source()   # re-encode over the new band
            return True
        except Exception as e:
            log.debug("set_tile_band(%s, %s) failed: %s", lo, hi, e)
            return False

    def set_clim(self, vmin: float, vmax: float) -> bool:
        """Set the display range without touching the pixels.

        The separate call matters in tile mode: :meth:`show` is never called
        there, so there is no ``clim=`` argument to ride along with. Left
        unset, a tiled plot keeps whatever range the placeholder passed to
        ``imshow`` established — which renders real data as a uniform white or
        black panel.
        """
        if not self.is_open:
            return False
        try:
            self._plot2d.set_clim(float(vmin), float(vmax))
            return True
        except Exception as e:
            log.debug("set_clim(%s, %s) failed: %s", vmin, vmax, e)
            return False

    def set_readout_visible(self, visible: bool) -> bool:
        """Show or hide the on-image hover pill. Hidden, the readout still reaches
        the host through `FigureFrame`'s `onReadout`, so an app can print it in
        its own units."""
        if not self.is_open:
            return False
        try:
            self._plot2d.set_readout_visible(bool(visible))
            return True
        except Exception as e:
            log.debug("set_readout_visible(%s) failed: %s", visible, e)
            return False

    def on_event(self, *event_types: str):
        """Register a handler for anyplotlib pointer/key events on this figure.

        A decorator, matching anyplotlib's own API::

            @view.on_event("pointer_down")
            def clicked(event): ...

        The handler receives an `Event` whose ``xdata``/``ydata`` are IMAGE
        PIXELS (column, row; integer ``i`` the centre of pixel ``i``), whatever
        the calibration — what a caller indexing the frame wants, not canvas
        pixels and not nm. anyplotlib reports its data coordinates in the
        calibrated axes that `set_calibration` gives it, so the handler is
        handed a copy with the pixels put back, and the calibrated values in
        ``calibrated_x``/``calibrated_y``.

        Handlers fire on the asyncio main thread (the stdin reader dispatches
        them), so a slow one blocks every other message: hand real work to a
        worker rather than doing it inline.

        Returns a no-op decorator when the figure is not open, so registration
        at construction time is safe.
        """
        def _in_pixels(event, _fn=None):
            pixel_x, pixel_y = getattr(event, "img_x", None), getattr(event, "img_y", None)
            if pixel_x is None or pixel_y is None:
                return _fn(event)
            copy = dataclasses.replace(event, xdata=pixel_x, ydata=pixel_y)
            copy.calibrated_x, copy.calibrated_y = event.xdata, event.ydata
            try:
                return _fn(copy)
            finally:
                event.stop_propagation = getattr(copy, "stop_propagation", False)

        def _register(fn):
            if self.is_open:
                try:
                    self._plot2d.add_event_handler(
                        functools.partial(_in_pixels, _fn=fn), *event_types)
                except Exception as e:
                    log.warning("could not register %s handler: %s", event_types, e)
            return fn
        return _register

    def add_circle_widget(self, *, cx: float, cy: float, r: float,
                          color: str = "#00e5ff", on_change=None,
                          lock_center: bool = False,
                          linewidth: float = 2, show_handles: bool = True):
        """A draggable circle overlay. Returns the widget, or None.

        WIDGETS are the way to get DRAGGED geometry out of an anyplotlib
        figure: the plot owns the hit-testing and pushes the new state back.
        A plain click does arrive as `pointer_down` (anyplotlib >= 0.7.3
        separates a click from a pan), so use `on_event` for click-to-mark.

        `on_change(cx, cy, r)` fires on ``pointer_up`` — when the drag settles —
        not on every frame, so a callback that recomputes something expensive
        does not run sixty times a second.

        `lock_center` pins the centre and lets only the radius change. On a
        power spectrum the centre IS the DC term, so a draggable one is a
        control that can only ever be wrong — and a ring nudged off-centre
        silently corrupts every radius measured from it. anyplotlib enforces it
        in the HIT-TEST: a grab on the ring body is refused outright, so the
        centre never moves at all.

        `linewidth` and `show_handles` are anyplotlib's own, passed through at
        its own defaults. They matter for a circle used as an ANNOTATION rather
        than a control: a set of them drawn at the default 2 px with grab
        handles reads as a cluster of filled discs and a row of dots, which
        obscures the very image it is marking up. A caller drawing many should
        thin them and drop the handles — a handle on something nothing reads
        back is an affordance that promises an effect it does not have.
        """
        if not self.is_open:
            return None
        try:
            w = self._plot2d.add_circle_widget(
                cx=float(cx), cy=float(cy), r=float(r), color=color,
                lock_center=bool(lock_center), linewidth=float(linewidth),
                show_handles=bool(show_handles))
        except Exception as e:
            log.warning("could not add circle widget: %s", e)
            return None

        def _settled(_event, _w=w):
            try:
                if on_change is not None:
                    on_change(float(_w.cx), float(_w.cy), float(_w.r))
            except Exception as e:
                log.debug("circle widget callback failed: %s", e)

        if on_change is not None:
            try:
                w.add_event_handler(_settled, "pointer_up")
            except Exception as e:
                log.warning("could not observe circle widget: %s", e)
        return w

    def add_line_widget(self, *, x1: float, y1: float, x2: float, y2: float,
                        color: str = "#00e5ff", on_change=None):
        """A draggable two-endpoint line overlay. Returns the widget, or None.

        The measuring counterpart to the circle: drag either end onto a feature
        and the length between them is the measurement. A LINE widget rather
        than two clicks because the plot owns the hit-testing of a drag and
        pushes the geometry back; clicks themselves do arrive as
        `pointer_down` on anyplotlib >= 0.7.3.

        `on_change(x1, y1, x2, y2)` fires when a drag settles.
        """
        if not self.is_open:
            return None
        try:
            w = self._plot2d.add_line_widget(
                x1=float(x1), y1=float(y1), x2=float(x2), y2=float(y2),
                color=color)
        except Exception as e:
            log.warning("could not add line widget: %s", e)
            return None

        def _settled(_event, _w=w):
            try:
                if on_change is not None:
                    on_change(float(_w.x1), float(_w.y1),
                              float(_w.x2), float(_w.y2))
            except Exception as e:
                log.debug("line widget callback failed: %s", e)

        if on_change is not None:
            try:
                w.add_event_handler(_settled, "pointer_up")
            except Exception as e:
                log.warning("could not observe line widget: %s", e)
        return w

    def add_rectangle_widget(self, *, x: float, y: float, w: float, h: float,
                             color: str = "#00e5ff", on_change=None,
                             max_extent=None, show_handles: bool = True,
                             linewidth: float = 2):
        """A draggable rectangle overlay. Returns the widget, or None.

        `x, y` is the top-left corner. `max_extent` (a scalar, or
        `(max_w, max_h)`) stops growth at the cap while a corner is dragged.
        `on_change(x, y, w, h)` fires when a drag settles.
        """
        if not self.is_open:
            return None
        try:
            rect = self._plot2d.add_rectangle_widget(
                x=float(x), y=float(y), w=float(w), h=float(h), color=color,
                linewidth=float(linewidth), show_handles=bool(show_handles),
                max_extent=max_extent)
        except Exception as e:
            log.warning("could not add rectangle widget: %s", e)
            return None

        def _settled(_event, _w=rect):
            try:
                if on_change is not None:
                    on_change(float(_w.x), float(_w.y),
                              float(_w.w), float(_w.h))
            except Exception as e:
                log.debug("rectangle widget callback failed: %s", e)

        if on_change is not None:
            try:
                rect.add_event_handler(_settled, "pointer_up")
            except Exception as e:
                log.warning("could not observe rectangle widget: %s", e)
        return rect

    def add_texts(self, offsets, texts, *, name: str | None = None,
                  color: str | Sequence[str] = "#ffffff", fontsize: int = 12,
                  fontweight: str = "normal", outline_color: str | None = None,
                  horizontalalignment: str = "left",
                  verticalalignment: str = "top"):
        """Text labels at image-pixel positions (top-left anchors by default).
        Returns the group, or None. The same `name` again replaces it in place;
        `remove_widget` drops it. `color` is one colour or one per text.
        `outline_color` draws a legibility halo. The alignments say which side
        of its anchor a text extends from, as anyplotlib's do.
        """
        if not self.is_open:
            return None
        try:
            return self._plot2d.add_texts(
                offsets, [str(t) for t in texts], name=name, color=color,
                fontsize=fontsize, fontweight=fontweight,
                outline_color=outline_color,
                horizontalalignment=horizontalalignment,
                verticalalignment=verticalalignment)
        except Exception as e:
            log.warning("could not add texts: %s", e)
            return None

    @staticmethod
    def set_widget_geometry(widget, **geometry) -> bool:
        """Move an overlay from Python. Returns whether it landed.

        `_notify=False` is the whole point: a `set()` is otherwise
        indistinguishable from a user drag, so the widget's own `on_change`
        fires on it — and a handler that recomputes a measurement from the
        widget would then be recomputing from a value it was just given. The
        caller already knows what it set.
        """
        if widget is None:
            return False
        try:
            widget.set(_notify=False, **{k: float(v)
                                         for k, v in geometry.items()})
            return True
        except Exception as e:
            log.debug("set_widget_geometry(%s) failed: %s", geometry, e)
            return False

    def remove_widget(self, widget) -> None:
        """Drop ONE overlay. Tolerates None and an already-removed widget, so a
        caller swapping overlays does not have to track which it still holds.

        A measurement, or a measurement's widget, takes its label and its place
        in `measurements` with it: there is one way to take a ruler off.
        """
        if widget is None:
            return
        measurement = next((m for m in self._measurements
                            if widget is m or widget is m.widget), None)
        if measurement is None and isinstance(widget, Measurement):
            return              # already removed
        if measurement is not None:
            self._measurements.remove(measurement)
            self._remove_overlay(measurement.label_group)
            self._remove_overlay(measurement.widget)
            measurement.label_group = None
            return
        self._remove_overlay(widget)

    def _remove_overlay(self, widget) -> None:
        if widget is None or not self.is_open:
            return
        try:
            widget.remove()
        except Exception as e:
            log.debug("remove_widget failed: %s", e)

    def clear_widgets(self) -> None:
        """Drop every overlay widget, and every measurement with its label.
        Idempotent, never raises in teardown."""
        self._drop_measurements()
        if not self.is_open:
            return
        try:
            self._plot2d.clear_widgets()
        except Exception as e:
            log.debug("clear_widgets failed: %s", e)

    # ── Measuring ─────────────────────────────────────────────────────────────
    #
    # Main thread only, like every call that pushes to the figure — see the
    # threading contract in ``de_shell.actions.lifecycle``.

    @property
    def shape(self) -> tuple[int, int] | None:
        """(rows, columns) of the image on screen, or None before `open`."""
        return self._shape

    @property
    def calibration(self) -> Calibration | None:
        return self._calibration

    @property
    def measurements(self) -> tuple[Measurement, ...]:
        return tuple(self._measurements)

    def set_calibration(self, scale=None, unit: str | None = None, *,
                        origin: tuple[float, float] | None = None) -> Calibration | None:
        """Say what one pixel of the image on screen measures, and relabel.

        *scale* is one number, or ``(along rows, along columns)`` for
        non-square pixels, in *unit*: ``(pixel size, "nm")`` for an image,
        ``(spectrum.scale, spectrum.unit, origin=spectrum.center)`` for its
        FFT, ``(step, "mrad")`` for a diffraction pattern. *origin* is the
        ``(row, column)`` of the coordinate's zero; on a spectrum it is what
        lets a ring centred there read its spacing. No unit, or a zero,
        negative or non-finite scale, is no calibration, and every measurement
        reads in pixels: the unit is never guessed. Returns the calibration
        that took effect.

        The same calibration drives anyplotlib's own: the axes, the hover
        readout and the scale bar read in it, so the ruler and the scale bar
        can never disagree. The tick gutters anyplotlib would reserve for
        calibrated axes are left off, so a calibration arriving does not
        shrink the image under the user.

        The figure keeps it rather than each measurement, because a pane that
        switches source changes what every ruler and ring on it reads, and they
        must all change together.
        """
        self._calibration = Calibration.of(scale, unit, origin)
        self._apply_extent()
        for measurement in self._measurements:
            measurement.relabel()
        return self._calibration

    def _apply_extent(self) -> None:
        if not self.is_open or self._shape is None:
            return
        height, width = self._shape
        calibration = self._calibration
        if calibration is None:
            row_axis, column_axis, units = np.arange(height), np.arange(width), "px"
        else:
            row_origin, column_origin = calibration.origin or (0.0, 0.0)
            row_axis = (np.arange(height) - row_origin) * calibration.scale[0]
            column_axis = (np.arange(width) - column_origin) * calibration.scale[1]
            units = calibration.unit
        try:
            # One push: set_extent turns the gutters on, and the override below
            # turns them off again; batched, no frame ever draws them.
            with self._fig.batch():
                self._plot2d.set_extent(column_axis, row_axis, units=units)
                # anyplotlib has no public switch for the gutters; this is the
                # sanctioned touch point, as `set_tile_band` is for the band.
                self._plot2d._state["has_axes"] = False
                self._plot2d._push()
        except Exception as e:
            log.debug("set_extent for %s failed: %s", calibration, e)

    def measure_line(self, *, start: tuple[float, float] | None = None,
                     end: tuple[float, float] | None = None,
                     color: str = "#f9e2af", on_change=None) -> Measurement | None:
        """A ruler: a line widget labelled with its length. Returns it, or None.

        *start* and *end* are ``(row, column)`` image coordinates; left out, the
        ruler spans the middle half of the image at its middle row. The label
        reads in the figure's calibration (see `set_calibration`) and follows
        the line when a drag settles. `on_change(measurement)` hears each
        settled drag.
        """
        if not self.is_open:
            return None
        height, width = self._shape
        start = start if start is not None else ((height - 1) / 2, (width - 1) * 0.25)
        end = end if end is not None else ((height - 1) / 2, (width - 1) * 0.75)
        widget = self.add_line_widget(x1=start[1], y1=start[0], x2=end[1], y2=end[0],
                                      color=color)
        return self._measure("line", widget, on_change)

    def measure_ring(self, *, center: tuple[float, float] | None = None,
                     radius: float | None = None, lock_center: bool = True,
                     color: str = "#89b4fa", on_change=None) -> Measurement | None:
        """A ring: a circle widget labelled with its radius. Returns it, or None.

        *center* is ``(row, column)`` — the order of ``Spectrum.center``, so a
        spectrum's centre is passed as it is. Left out, it is the calibration's
        origin, else the image's centre pixel (where ``fft.spectrum`` puts zero
        frequency). It is locked by default, so only the radius drags. A ring
        on the calibration's origin under a reciprocal unit reads the frequency
        and the spacing ``d = 1/r``; anywhere else it reads its radius only.
        `on_change(measurement)` hears each settled drag.
        """
        if not self.is_open:
            return None
        height, width = self._shape
        if center is None:
            origin = self._calibration.origin if self._calibration is not None else None
            center = origin if origin is not None else (height // 2, width // 2)
        widget = self.add_circle_widget(
            cx=center[1], cy=center[0],
            r=min(height, width) / 4 if radius is None else radius,
            color=color, lock_center=lock_center)
        return self._measure("ring", widget, on_change)

    def _measure(self, kind: str, widget, on_change) -> Measurement | None:
        if widget is None:
            return None
        measurement = Measurement(kind, self, widget, on_change)
        try:
            widget.add_event_handler(lambda _event: measurement._settled(), "pointer_up")
        except Exception as e:
            log.warning("could not observe the %s measurement: %s", kind, e)
        self._measurements.append(measurement)
        measurement.relabel()
        return measurement

    def _drop_measurements(self) -> None:
        for measurement in list(self._measurements):
            self.remove_widget(measurement)

    def set_colormap(self, name: str) -> None:
        self._colormap = name
        if not self.is_open:
            return
        try:
            self._plot2d.set_colormap(name)
        except Exception as e:
            log.debug("set_colormap(%s) failed: %s", name, e)

    def set_title(self, title: str) -> None:
        self.title = title
        if not self.is_open:
            return
        try:
            self._plot2d.set_title(title)
        except Exception as e:
            log.debug("set_title(%s) failed: %s", title, e)
