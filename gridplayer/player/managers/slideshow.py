"""Slideshow mode: randomized 1-4 video screen-filling showcase.

Rules:
- Portrait videos (aspect < 1.0) are shown solo (1 video) to avoid awkward
  mixed grids and keep screen usage clean.
- Multi-video slides (2-4 videos) are exclusively landscape videos, placed
  using the layout that maximizes active video area (minimizing black bars)
  for the current window dimensions.
- Batch size (1-4) is chosen randomly weighted strongly toward counts that
  fill the window cleanly (e.g. 1 or 4 in 2x2 on 16:9 screens; 3 or 4 stacked
  on vertical screens; 2 side-by-side on ultrawide screens).
- Shuffle-bag rotation: every video in the playlist plays once per round
  before a new freshly shuffled round starts.
- Each slide plays each video for a random 30%-80% of its duration before
  advancing to the next slide.
- Pinning/freezing (default Alt+F / Global:Alt+F) locks the current slide
  arrangement to loop continuously without advancing; pressing it again
  resumes cycling. Only turning Slideshow Mode off returns to the full grid.
"""

from __future__ import annotations

import contextlib
import json
import random

from PyQt6.QtCore import QEvent, QPoint, QRect, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import QApplication

from gridplayer.models.video import Video
from gridplayer.player.managers.base import ManagerBase
from gridplayer.settings import Settings
from gridplayer.utils import stream_cache
from gridplayer.utils.layout import FULL_BOX, Box
from gridplayer.utils.layout.flow_layout import DEFAULT_SHAPE
from gridplayer.utils.qt import is_modal_open, translate
from gridplayer.utils.video_library import LibraryVideo, get_video_shape
from gridplayer.widgets.settings_controls import (
    format_duration_seconds,
    parse_range_str,
)
from gridplayer.widgets.slideshow_nav import SlideshowNavButton, SlideshowPinButton
from gridplayer.widgets.slideshow_toast import SlideshowToast

SLIDESHOW_MAX_BATCH = 4
SLIDESHOW_HISTORY_LIMIT = 50
SLIDESHOW_MIN_FRACTION = 0.30
SLIDESHOW_MAX_FRACTION = 0.80
SLIDESHOW_MIN_PLAY_MS = 2500
SLIDESHOW_FALLBACK_MIN_MS = 15_000
SLIDESHOW_FALLBACK_MAX_MS = 35_000
SLIDESHOW_TICK_MS = 250
SLIDESHOW_HOVER_POLL_MS = 200
SLIDESHOW_UNPLAYABLE_GRACE_MS = 3000
SLIDESHOW_STAGGER_BATCH = 4
SLIDESHOW_STAGGER_INTERVAL_MS = 35

AUTO_SLIDE_MIN_S = 20.0
AUTO_SLIDE_MAX_S = 90.0
AUTO_OVERVIEW_MIN_S = 8.0
AUTO_OVERVIEW_MAX_S = 35.0
AUTO_SLIDE_BOUND_MIN = 5
AUTO_SLIDE_BOUND_MAX = 300
AUTO_OVERVIEW_BOUND_MIN = 3
AUTO_OVERVIEW_BOUND_MAX = 120
AUTO_INTERACTION_GRACE_MS = 2500.0

# Candidate normalized Box layouts for 1, 2, or 3 videos
_LAYOUTS_2: tuple[tuple[Box, ...], ...] = (
    # 2 stacked rows (optimal on portrait/vertical monitors)
    (Box(0.0, 0.0, 1.0, 0.5), Box(0.0, 0.5, 1.0, 1.0)),
    # 2 side-by-side columns (optimal on wide monitors)
    (Box(0.0, 0.0, 0.5, 1.0), Box(0.5, 0.0, 1.0, 1.0)),
)

_LAYOUTS_3: tuple[tuple[Box, ...], ...] = (
    # 3 stacked rows (fills ~95% of a 9:16 vertical screen with 3x 16:9 videos)
    (
        Box(0.0, 0.0, 1.0, 1.0 / 3.0),
        Box(0.0, 1.0 / 3.0, 1.0, 2.0 / 3.0),
        Box(0.0, 2.0 / 3.0, 1.0, 1.0),
    ),
    # 3 side-by-side columns (optimal on super-ultrawide screens)
    (
        Box(0.0, 0.0, 1.0 / 3.0, 1.0),
        Box(1.0 / 3.0, 0.0, 2.0 / 3.0, 1.0),
        Box(2.0 / 3.0, 0.0, 1.0, 1.0),
    ),
    # 1 hero top + 2 bottom (optimal on 16:9 landscape screens)
    (
        Box(0.0, 0.0, 1.0, 2.0 / 3.0),
        Box(0.0, 2.0 / 3.0, 0.5, 1.0),
        Box(0.5, 2.0 / 3.0, 1.0, 1.0),
    ),
    # 2 top + 1 hero bottom
    (
        Box(0.0, 0.0, 0.5, 1.0 / 3.0),
        Box(0.5, 0.0, 1.0, 1.0 / 3.0),
        Box(0.0, 1.0 / 3.0, 1.0, 1.0),
    ),
    # 1 hero left + 2 stacked right
    (
        Box(0.0, 0.0, 2.0 / 3.0, 1.0),
        Box(2.0 / 3.0, 0.0, 1.0, 0.5),
        Box(2.0 / 3.0, 0.5, 1.0, 1.0),
    ),
    # 2 stacked left + 1 hero right
    (
        Box(0.0, 0.0, 1.0 / 3.0, 0.5),
        Box(0.0, 0.5, 1.0 / 3.0, 1.0),
        Box(1.0 / 3.0, 0.0, 1.0, 1.0),
    ),
)

_LAYOUTS_4: tuple[tuple[Box, ...], ...] = (
    # 2x2 grid (100% fill with zero black bars on 16:9 screens with 4x 16:9 videos)
    (
        Box(0.0, 0.0, 0.5, 0.5),
        Box(0.5, 0.0, 1.0, 0.5),
        Box(0.0, 0.5, 0.5, 1.0),
        Box(0.5, 0.5, 1.0, 1.0),
    ),
    # 4 stacked rows (good on tall vertical screens)
    (
        Box(0.0, 0.0, 1.0, 0.25),
        Box(0.0, 0.25, 1.0, 0.5),
        Box(0.0, 0.5, 1.0, 0.75),
        Box(0.0, 0.75, 1.0, 1.0),
    ),
    # 4 side-by-side columns (super-ultrawide screens)
    (
        Box(0.0, 0.0, 0.25, 1.0),
        Box(0.25, 0.0, 0.5, 1.0),
        Box(0.5, 0.0, 0.75, 1.0),
        Box(0.75, 0.0, 1.0, 1.0),
    ),
    # 1 hero top + 3 bottom
    (
        Box(0.0, 0.0, 1.0, 0.75),
        Box(0.0, 0.75, 1.0 / 3.0, 1.0),
        Box(1.0 / 3.0, 0.75, 2.0 / 3.0, 1.0),
        Box(2.0 / 3.0, 0.75, 1.0, 1.0),
    ),
    # 1 hero left + 3 right
    (
        Box(0.0, 0.0, 0.75, 1.0),
        Box(0.75, 0.0, 1.0, 1.0 / 3.0),
        Box(0.75, 1.0 / 3.0, 1.0, 2.0 / 3.0),
        Box(0.75, 2.0 / 3.0, 1.0, 1.0),
    ),
)

_LAYOUTS_BY_COUNT: dict[int, tuple[tuple[Box, ...], ...]] = {
    1: ((FULL_BOX,),),
    2: _LAYOUTS_2,
    3: _LAYOUTS_3,
    4: _LAYOUTS_4,
}

_TIE_TOLERANCE = 0.03


def is_portrait_shape(shape: float | None) -> bool:
    """Whether a video's aspect ratio (width / height) is portrait."""
    return shape is not None and shape < 1.0


def _fill_score(
    boxes: tuple[Box, ...], shapes: list[float], width: float, height: float
) -> float:
    area = width * height
    if area <= 0:
        return 0.0

    used = 0.0
    for box, shape in zip(boxes, shapes):
        cw = (box.right - box.left) * width
        ch = (box.bottom - box.top) * height
        if cw <= 0 or ch <= 0:
            continue
        cell_aspect = cw / ch
        if cell_aspect >= shape:
            used += (ch * shape) * ch
        else:
            used += cw * (cw / shape)
    return used / area


def best_fill_score(shapes: list[float], width: int, height: int) -> float:
    """Maximum fraction of the window covered by active video pixels."""
    count = len(shapes)
    candidates = _LAYOUTS_BY_COUNT.get(count)
    if not candidates:
        return 0.0
    w = max(float(width), 1.0)
    h = max(float(height), 1.0)
    return max(_fill_score(boxes, shapes, w, h) for boxes in candidates)


def choose_slideshow_boxes(
    shapes: list[float],
    width: int,
    height: int,
    *,
    variant_seed: int = 0,
) -> tuple[Box, ...]:
    """Pick the screen-filling layout for 1-4 videos at the given window size.

    Among candidate arrangements within _TIE_TOLERANCE of the best active
    video fill ratio, selects deterministically via ``variant_seed`` so
    window resizes do not flicker while each new slide gets fresh variety.
    """
    count = len(shapes)
    if count <= 1:
        return (FULL_BOX,) if count == 1 else ()

    candidates = _LAYOUTS_BY_COUNT.get(count, _LAYOUTS_4)
    w = max(float(width), 1.0)
    h = max(float(height), 1.0)

    scored = [(_fill_score(boxes, shapes, w, h), boxes) for boxes in candidates]
    best_score = max(score for score, _ in scored)
    top = [boxes for score, boxes in scored if score >= best_score - _TIE_TOLERANCE]
    return top[variant_seed % len(top)]


def choose_landscape_batch_size(
    landscape_shapes: list[float], width: int, height: int
) -> int:
    """Pick a random batch size (1-4) strongly preferring minimal black bars.

    Counts whose best fill ratio is far below the best available count (more
    black bars) are excluded when cleaner counts exist; remaining high-fill
    counts are chosen randomly weighted by fill^4 for variety without waste.
    """
    max_batch = min(SLIDESHOW_MAX_BATCH, len(landscape_shapes))
    if max_batch <= 1:
        return max_batch

    scores = [
        (k, best_fill_score(landscape_shapes[:k], width, height))
        for k in range(1, max_batch + 1)
    ]
    best = max(score for _, score in scores)

    # Keep counts within 35% of the best fill (e.g. on 16:9 keeps 1, 4, 3 and
    # drops 2; on 9:16 keeps 3, 4, 2 and drops 1 lone landscape video)
    viable = [(k, s) for k, s in scores if s >= best * 0.65]
    if not viable:
        viable = scores

    ks = [k for k, _ in viable]
    weights = [max(s, 0.05) ** 4 for _, s in viable]
    return random.choices(ks, weights=weights, k=1)[0]


def choose_auto_slide_duration_s(
    min_s: float = AUTO_SLIDE_MIN_S,
    max_s: float = AUTO_SLIDE_MAX_S,
    last_slide_norm: float | None = None,
) -> float:
    """Choose next slideshow phase duration (in seconds) with short/long alternation.

    - After a brief slideshow burst, strongly prefer a longer duration.
    - After a long slideshow burst, strongly prefer a shorter duration.
    - On the first burst, sample around the middle of [min_s, max_s].
    """
    low = max(float(AUTO_SLIDE_BOUND_MIN), float(min_s))
    high = max(low, min(float(AUTO_SLIDE_BOUND_MAX), float(max_s)))
    if high - low < 0.5:
        return round(low, 1)

    if last_slide_norm is None:
        mode = (low + high) / 2.0
    else:
        prev = max(0.0, min(1.0, float(last_slide_norm)))
        target = 1.0 - prev
        mode = low + (high - low) * (0.12 + 0.76 * target)

    return round(max(low, min(high, random.triangular(low, high, mode))), 1)


def choose_overview_duration_s(
    slide_elapsed_s: float,
    slide_min_s: float = AUTO_SLIDE_MIN_S,
    slide_max_s: float = AUTO_SLIDE_MAX_S,
    overview_min_s: float = AUTO_OVERVIEW_MIN_S,
    overview_max_s: float = AUTO_OVERVIEW_MAX_S,
    last_overview_norm: float | None = None,
) -> float:
    """Choose grid overview preview duration proportional to the slideshow burst:

    - Shorter slideshow intervals -> shorter grid preview (lower end of range).
    - Longer slideshow intervals -> longer grid view (upper end of range).
    - Adds light anti-correlation against the previous overview duration for variety.
    """
    ov_low = max(float(AUTO_OVERVIEW_BOUND_MIN), float(overview_min_s))
    ov_high = max(ov_low, min(float(AUTO_OVERVIEW_BOUND_MAX), float(overview_max_s)))
    ov_span = ov_high - ov_low
    if ov_span < 0.5:
        return round(ov_low, 1)

    sl_low = max(float(AUTO_SLIDE_BOUND_MIN), float(slide_min_s))
    sl_high = max(sl_low, float(slide_max_s))
    if sl_high - sl_low < 0.5:
        slide_norm = 0.5
    else:
        slide_norm = max(
            0.0, min(1.0, (float(slide_elapsed_s) - sl_low) / (sl_high - sl_low))
        )

    # Correlate sub-window directly with how long the slideshow phase lasted
    center = ov_low + ov_span * slide_norm
    half = ov_span * 0.25
    sub_low = max(ov_low, center - half)
    sub_high = min(ov_high, max(sub_low + 0.5, center + half))

    if last_overview_norm is None:
        mode = max(sub_low, min(sub_high, center))
    else:
        prev = max(0.0, min(1.0, float(last_overview_norm)))
        # Keep strong correlation to slide duration, gently nudged opposite last overview
        nudge = (0.5 - prev) * (sub_high - sub_low) * 0.35
        mode = max(sub_low, min(sub_high, center + nudge))

    return round(max(ov_low, min(ov_high, random.triangular(sub_low, sub_high, mode))), 1)


class SlideshowManager(ManagerBase):
    mode_changed = pyqtSignal()
    state_changed = pyqtSignal()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        self._ctx.is_slideshow_mode = False
        self._ctx.is_slideshow_pool_mode = False

        self._is_frozen = False
        self._deck: list[str] = []
        self._current_ids: list[str] = []
        self._current_keys: list[str] = []
        self._last_batch_ids: set[str] = set()
        self._layout_seed = 0
        self._history: list[tuple[list[str], int]] = []
        self._history_index = -1
        self._resume_batch: tuple[list[str], int] | None = None
        self._round_known_ids: set[str] = set()

        # Lazy library pool mode: only 1-4 VideoBlocks instantiated at a time
        self._pool_entries: dict[str, LibraryVideo] = {}
        self._pool_shapes: dict[str, float] = {}
        self._pool_block_to_key: dict[str, str] = {}
        self._pool_transitioning = False

        # Pre-slideshow pause state per block instance id (same pattern as SingleMode)
        self._pre_pause_states: dict[str, bool] = {}

        # Per-video target fraction (0.30..0.80) and accumulated play time in ms
        self._target_fractions: dict[str, float] = {}
        self._fallback_targets_ms: dict[str, int] = {}
        self._elapsed_ms: dict[str, float] = {}
        self._unplayable_ms = 0

        self._toast: SlideshowToast | None = None
        self._prev_btn: SlideshowNavButton | None = None
        self._next_btn: SlideshowNavButton | None = None
        self._pin_btn: SlideshowPinButton | None = None
        self._nav_buttons_visible = False
        self._last_hover_pos: QPoint | None = None

        # Staggered unpause queue when returning from slideshow to a dense grid
        # so 10-20+ decoders don't spike CPU/GPU simultaneously.
        self._unpause_queue: list = []
        self._unpause_timer = QTimer(self)
        self._unpause_timer.setInterval(SLIDESHOW_STAGGER_INTERVAL_MS)
        self._unpause_timer.timeout.connect(self._flush_unpause_batch)

        # Random Slideshow Mode: auto-alternates between timed slideshow phases
        # (default 20s-90s) and proportional grid overview previews (default 8s-35s).
        self._auto_cycle_enabled = False
        self._auto_phase = "idle"  # "idle" | "slideshow" | "overview"
        self._auto_slide_min_s = AUTO_SLIDE_MIN_S
        self._auto_slide_max_s = AUTO_SLIDE_MAX_S
        self._auto_overview_min_s = AUTO_OVERVIEW_MIN_S
        self._auto_overview_max_s = AUTO_OVERVIEW_MAX_S
        self._auto_slide_target_ms = 45_000.0
        self._auto_slide_phase_ms = 0.0
        self._auto_overview_target_ms = 16_000.0
        self._auto_overview_elapsed_ms = 0.0
        self._auto_last_slide_norm: float | None = None
        self._auto_last_overview_norm: float | None = None
        self.reload_auto_settings()

        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(SLIDESHOW_TICK_MS)
        self._tick_timer.timeout.connect(self._on_tick)

        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(SLIDESHOW_TICK_MS)
        self._auto_timer.timeout.connect(self._on_auto_overview_tick)

        self._hover_timer = QTimer(self)
        self._hover_timer.setInterval(SLIDESHOW_HOVER_POLL_MS)
        self._hover_timer.timeout.connect(self._sync_nav_buttons)

    @property
    def event_map(self):
        return {
            QEvent.Type.Enter: self._sync_nav_buttons,
            QEvent.Type.Leave: self._sync_nav_buttons,
            QEvent.Type.Move: self._sync_nav_buttons,
            QEvent.Type.Resize: self._sync_nav_buttons,
            QEvent.Type.Show: self._sync_nav_buttons,
            QEvent.Type.Hide: self._hide_nav_buttons,
            QEvent.Type.WindowStateChange: self._sync_nav_buttons,
            QEvent.Type.WindowActivate: self._sync_nav_buttons,
            QEvent.Type.WindowDeactivate: self._sync_nav_buttons,
        }

    @property
    def commands(self):
        return {
            "toggle_slideshow": self.toggle_slideshow,
            "toggle_auto_slideshow": self.toggle_auto_slideshow,
            "slideshow_on": self.slideshow_on,
            "slideshow_off": self.slideshow_off,
            "start_library_random": self.start_library_random,
            "slideshow_next": self.next_slide,
            "slideshow_previous": self.previous_slide,
            "toggle_slideshow_pin": self.toggle_pin,
            "is_slideshow_mode": lambda: self._ctx.is_slideshow_mode,
            "is_auto_slideshow_mode": lambda: self._auto_cycle_enabled,
            "auto_slideshow_status_text": self.auto_slideshow_status_text,
            "is_slideshow_pool_mode": lambda: self._ctx.is_slideshow_pool_mode,
            "is_slideshow_pinned": lambda: (
                self._ctx.is_slideshow_mode and self._is_frozen
            ),
            "slideshow_videos": self.current_blocks,
            "place_slideshow": self.place_slideshow,
        }

    def current_blocks(self) -> list:
        if not self._ctx.is_slideshow_mode:
            return []
        return self._ctx.video_blocks.blocks_for_ids(self._current_ids)

    def place_slideshow(self, width: int, height: int) -> list[tuple[object, Box]]:
        blocks = self.current_blocks()
        if not blocks:
            return []
        shapes = [vb.picture_shape or DEFAULT_SHAPE for vb in blocks]
        boxes = choose_slideshow_boxes(
            shapes, width, height, variant_seed=self._layout_seed
        )
        return list(zip(blocks, boxes))

    def toggle_slideshow(self) -> None:
        if self._ctx.is_slideshow_mode:
            self.slideshow_off()
        else:
            self.slideshow_on()

    def reload_auto_settings(self) -> None:
        """Refresh cached Random Slideshow duration ranges from Settings."""
        store = Settings()
        sl_low, sl_high = parse_range_str(
            store.get("player/auto_slideshow_slide_range"),
            AUTO_SLIDE_BOUND_MIN,
            AUTO_SLIDE_BOUND_MAX,
            (int(AUTO_SLIDE_MIN_S), int(AUTO_SLIDE_MAX_S)),
        )
        ov_low, ov_high = parse_range_str(
            store.get("player/auto_slideshow_overview_range"),
            AUTO_OVERVIEW_BOUND_MIN,
            AUTO_OVERVIEW_BOUND_MAX,
            (int(AUTO_OVERVIEW_MIN_S), int(AUTO_OVERVIEW_MAX_S)),
        )
        self._auto_slide_min_s = float(sl_low)
        self._auto_slide_max_s = float(sl_high)
        self._auto_overview_min_s = float(ov_low)
        self._auto_overview_max_s = float(ov_high)

        # Clamp any currently active countdown to the updated bounds immediately
        if self._auto_phase == "slideshow":
            self._auto_slide_target_ms = max(
                self._auto_slide_min_s * 1000.0,
                min(self._auto_slide_max_s * 1000.0, self._auto_slide_target_ms),
            )
        elif self._auto_phase == "overview":
            self._auto_overview_target_ms = max(
                self._auto_overview_min_s * 1000.0,
                min(
                    self._auto_overview_max_s * 1000.0,
                    self._auto_overview_target_ms,
                ),
            )

    def _norm_in_range(self, value_s: float, low_s: float, high_s: float) -> float:
        if high_s - low_s < 0.5:
            return 0.5
        return max(0.0, min(1.0, (value_s - low_s) / (high_s - low_s)))

    def toggle_auto_slideshow(self) -> None:
        """Toggle between full-grid view and Random Slideshow Mode.

        - Turning ON always enters an active slideshow view (1-4 videos) with
          auto-alternation enabled.
        - Turning OFF always stops auto-alternation and returns to the full grid.
        """
        if self._auto_cycle_enabled:
            self._stop_auto_cycle(notify=False)
            if self._ctx.is_slideshow_mode:
                self.slideshow_off()
            self._flash_toast(
                translate("Slideshow", "Random Slideshow Off"),
                is_pinned=False,
            )
            return

        if not self._ctx.video_blocks:
            return

        if self._ctx.is_slideshow_pool_mode:
            self._flash_toast(
                translate(
                    "Slideshow", "Random Slideshow requires an open playlist"
                ),
                is_pinned=False,
            )
            return

        self.reload_auto_settings()
        self._auto_cycle_enabled = True
        self._auto_last_slide_norm = None
        self._auto_last_overview_norm = None

        self._begin_auto_slideshow_phase(
            already_in_slideshow=bool(self._ctx.is_slideshow_mode)
        )

        self._flash_toast(
            translate("Slideshow", "Random Slideshow On"),
            is_pinned=False,
        )
        self.state_changed.emit()

    def auto_slideshow_status_text(self) -> str:
        if not self._auto_cycle_enabled:
            return ""
        if self._auto_phase == "slideshow":
            if self._is_frozen:
                return translate("Window Controls", "Paused (Pinned)")
            rem_s = max(
                1,
                int(
                    (
                        self._auto_slide_target_ms
                        - self._auto_slide_phase_ms
                        + 999.0
                    )
                    // 1000.0
                ),
            )
            return format_duration_seconds(rem_s)
        if self._auto_phase == "overview":
            rem_s = max(
                1,
                int(
                    (
                        self._auto_overview_target_ms
                        - self._auto_overview_elapsed_ms
                        + 999.0
                    )
                    // 1000.0
                ),
            )
            return format_duration_seconds(rem_s)
        return ""

    def _stop_auto_cycle(self, *, notify: bool = False) -> None:
        was_enabled = self._auto_cycle_enabled
        self._auto_cycle_enabled = False
        self._auto_phase = "idle"
        self._auto_timer.stop()
        self._auto_slide_phase_ms = 0.0
        self._auto_overview_elapsed_ms = 0.0
        if was_enabled:
            if notify:
                self._flash_toast(
                    translate("Slideshow", "Random Slideshow Off"),
                    is_pinned=False,
                )
            self.state_changed.emit()

    def _begin_auto_slideshow_phase(self, *, already_in_slideshow: bool) -> None:
        self._auto_timer.stop()
        self._auto_phase = "slideshow"
        self._auto_slide_phase_ms = 0.0
        target_s = choose_auto_slide_duration_s(
            self._auto_slide_min_s,
            self._auto_slide_max_s,
            self._auto_last_slide_norm,
        )
        self._auto_slide_target_ms = target_s * 1000.0
        if not already_in_slideshow:
            self.slideshow_on(_from_auto=True)
        self.state_changed.emit()

    def _enter_auto_overview_phase(
        self,
        overview_s: float,
        *,
        already_in_overview: bool = False,
        clear_resume_batch: bool = False,
    ) -> None:
        self._auto_phase = "overview"
        self._auto_overview_target_ms = max(
            self._auto_overview_min_s * 1000.0,
            min(self._auto_overview_max_s * 1000.0, float(overview_s) * 1000.0),
        )
        self._auto_overview_elapsed_ms = 0.0

        if not already_in_overview:
            self.slideshow_off(
                _from_auto=True, clear_resume_batch=clear_resume_batch
            )

        if self._auto_cycle_enabled and self._ctx.video_blocks:
            self._auto_timer.start()
        self.state_changed.emit()

    def _is_overview_paused_by_user(self) -> bool:
        window = self.parent()
        if window is not None and (not window.isVisible() or window.isMinimized()):
            return True
        if is_modal_open():
            return True
        if QApplication.activePopupWidget() is not None:
            return True
        if QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            return True
        if getattr(self._ctx, "is_drag_ui", False):
            return True
        if getattr(self._ctx, "is_single_mode", False):
            return True
        blocks = list(self._ctx.video_blocks)
        if not blocks:
            return True
        if all(bool(vb.video_params.is_paused) for vb in blocks):
            return True
        return False

    def _on_auto_overview_tick(self) -> None:
        if not self._auto_cycle_enabled or self._auto_phase != "overview":
            self._auto_timer.stop()
            return

        if not self._ctx.video_blocks:
            self._stop_auto_cycle(notify=False)
            return

        if self._ctx.is_slideshow_mode:
            self._auto_timer.stop()
            return

        if self._is_overview_paused_by_user():
            remaining = self._auto_overview_target_ms - self._auto_overview_elapsed_ms
            if remaining < AUTO_INTERACTION_GRACE_MS:
                self._auto_overview_elapsed_ms = max(
                    0.0, self._auto_overview_target_ms - AUTO_INTERACTION_GRACE_MS
                )
            return

        self._auto_overview_elapsed_ms += SLIDESHOW_TICK_MS
        if self._auto_overview_elapsed_ms >= self._auto_overview_target_ms:
            self._auto_last_overview_norm = self._norm_in_range(
                self._auto_overview_target_ms / 1000.0,
                self._auto_overview_min_s,
                self._auto_overview_max_s,
            )
            self._begin_auto_slideshow_phase(already_in_slideshow=False)

    def start_library_random(self, entries: list[LibraryVideo]) -> None:
        """Start full-random library slideshow lazily (only 1-4 players open at once).

        Uses the exact same orientation rules (portrait = 1 solo, 2-4 = all
        landscape minimizing black bars), visits every video once per round,
        and persists the remaining deck across exits and restarts.
        """
        valid_entries = [e for e in entries if e.path.is_file()]
        if not valid_entries:
            return

        if self._auto_cycle_enabled:
            self._stop_auto_cycle(notify=False)

        if self._ctx.is_slideshow_mode:
            self.slideshow_off()

        self._pool_entries = {e.key: e for e in valid_entries}
        self._pool_shapes.clear()
        self._pool_block_to_key.clear()
        self._ctx.is_slideshow_pool_mode = True
        self._cancel_staggered_unpause()
        self._ctx.is_slideshow_mode = True
        self._is_frozen = False
        self._history.clear()
        self._history_index = -1
        self._current_ids = []
        self._current_keys = []

        self._load_pool_state()

        resumed = False
        if self._resume_batch is not None:
            saved_keys, saved_seed = self._resume_batch
            valid_keys = [k for k in saved_keys if k in self._pool_entries]
            if valid_keys:
                self._history.append((list(valid_keys), saved_seed))
                self._history_index = 0
                self._activate_pool_batch(valid_keys, saved_seed)
                resumed = True

        if not resumed:
            self._advance_slide()

        if self._ctx.is_slideshow_mode:
            self._tick_timer.start()
            self._hover_timer.start()
            self._sync_nav_buttons()
            self.state_changed.emit()

    def _load_pool_state(self) -> None:
        raw = Settings().get("library/slideshow_state") or ""
        state = {}
        if raw:
            with contextlib.suppress(ValueError, TypeError):
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    state = parsed

        live_keys = set(self._pool_entries)
        saved_deck = [
            k for k in state.get("deck", []) if isinstance(k, str) and k in live_keys
        ]
        saved_known = {
            k for k in state.get("known", []) if isinstance(k, str) and k in live_keys
        }
        saved_last = {
            k for k in state.get("last", []) if isinstance(k, str) and k in live_keys
        }

        resume_raw = state.get("resume")
        resume_batch: tuple[list[str], int] | None = None
        if isinstance(resume_raw, dict):
            r_keys = [
                k
                for k in resume_raw.get("batch", [])
                if isinstance(k, str) and k in live_keys
            ]
            r_seed = int(resume_raw.get("seed", 0))
            if r_keys:
                resume_batch = (r_keys, r_seed)

        # Insert any newly added library videos randomly into the remaining deck
        if saved_known:
            new_keys = [k for k in self._pool_entries if k not in saved_known]
            for k in new_keys:
                pos = random.randint(0, len(saved_deck))
                saved_deck.insert(pos, k)
                saved_known.add(k)

        self._deck = saved_deck
        self._round_known_ids = saved_known
        self._last_batch_ids = saved_last
        self._resume_batch = resume_batch

    def _save_pool_state(self) -> None:
        if not self._pool_entries:
            return
        resume = None
        if self._current_keys:
            resume = {"batch": list(self._current_keys), "seed": self._layout_seed}
        elif self._resume_batch is not None:
            resume = {
                "batch": list(self._resume_batch[0]),
                "seed": self._resume_batch[1],
            }
        payload = {
            "deck": list(self._deck),
            "known": list(self._round_known_ids),
            "last": list(self._last_batch_ids),
            "resume": resume,
        }
        Settings().set("library/slideshow_state", json.dumps(payload))
        Settings().sync()

    def slideshow_on(self, *, _from_auto: bool = False) -> None:
        if self._ctx.is_slideshow_mode:
            return

        if not self._ctx.video_blocks:
            return

        # If Random Slideshow Mode is active and the user manually switches back
        # into Slideshow during the grid overview phase, honor their gesture and
        # start a fresh slideshow burst instead of turning auto-cycle off.
        if not _from_auto and self._auto_cycle_enabled:
            if self._auto_phase == "overview":
                self._auto_timer.stop()
                self._auto_last_overview_norm = self._norm_in_range(
                    self._auto_overview_elapsed_ms / 1000.0,
                    self._auto_overview_min_s,
                    self._auto_overview_max_s,
                )
            self._auto_phase = "slideshow"
            self._auto_slide_phase_ms = 0.0
            target_s = choose_auto_slide_duration_s(
                self._auto_slide_min_s,
                self._auto_slide_max_s,
                self._auto_last_slide_norm,
            )
            self._auto_slide_target_ms = target_s * 1000.0

        # If currently viewing a single video full-window, start slideshow from it
        start_video_id: str | None = None
        if getattr(self._ctx, "is_single_mode", False):
            single_vb = (
                self._ctx.commands.single_mode_video()
                if hasattr(self._ctx.commands, "single_mode_video")
                else None
            )
            if single_vb is not None:
                start_video_id = single_vb.video_id
            self._ctx.commands.toggle_single_video()

        self._cancel_staggered_unpause()
        self._ctx.is_slideshow_mode = True
        self._is_frozen = False
        self._pre_pause_states.clear()

        for vb in self._ctx.video_blocks:
            self._pre_pause_states[vb.id] = bool(vb.video_params.is_paused)

        live_ids = set(self._ctx.video_blocks.video_ids)
        self._deck = [vid for vid in self._deck if vid in live_ids]

        # Insert any newly added videos into the remaining deck
        if self._round_known_ids:
            for vid in self._ctx.video_blocks.video_ids:
                if vid not in self._round_known_ids:
                    pos = random.randint(0, len(self._deck))
                    self._deck.insert(pos, vid)
                    self._round_known_ids.add(vid)

        resumed = False
        if start_video_id is not None and start_video_id in live_ids:
            if not self._deck:
                self._refill_deck()
            self._deck = [vid for vid in self._deck if vid != start_video_id]
            self._round_known_ids.add(start_video_id)
            self._push_and_activate([start_video_id])
            resumed = True
        elif self._resume_batch is not None:
            saved_batch, saved_seed = self._resume_batch
            valid_batch = [vid for vid in saved_batch if vid in live_ids]
            if valid_batch:
                self._activate_batch(valid_batch, saved_seed)
                resumed = True

        if not resumed:
            self._advance_slide()

        self._tick_timer.start()
        self._hover_timer.start()
        self._sync_nav_buttons()
        self.state_changed.emit()

    def slideshow_off(
        self, *, _from_auto: bool = False, clear_resume_batch: bool = False
    ) -> None:
        if not self._ctx.is_slideshow_mode:
            return

        self._tick_timer.stop()
        self._hover_timer.stop()
        was_pool = self._ctx.is_slideshow_pool_mode
        self._ctx.is_slideshow_mode = False
        self._ctx.is_slideshow_pool_mode = False
        self._is_frozen = False

        if was_pool:
            if self._current_keys:
                self._resume_batch = (list(self._current_keys), self._layout_seed)
            self._save_pool_state()
            old_ids = list(self._current_ids)
            self._current_ids.clear()
            self._current_keys.clear()
            self._pool_block_to_key.clear()
            self._pool_entries.clear()
            self._pool_shapes.clear()
            self._target_fractions.clear()
            self._fallback_targets_ms.clear()
            self._elapsed_ms.clear()
            self._unplayable_ms = 0
            self._dismiss_toast()
            self._hide_nav_buttons()
            if old_ids and hasattr(self._ctx.commands, "remove_video_blocks"):
                self._pool_transitioning = True
                try:
                    self._ctx.commands.remove_video_blocks(old_ids)
                finally:
                    self._pool_transitioning = False
            self.mode_changed.emit()
            self.state_changed.emit()
            return

        # Remember current slide & remaining deck so re-entering resumes seamlessly
        if clear_resume_batch:
            self._resume_batch = None
        elif self._current_ids:
            self._resume_batch = (list(self._current_ids), self._layout_seed)
        self._current_ids.clear()
        self._target_fractions.clear()
        self._fallback_targets_ms.clear()
        self._elapsed_ms.clear()
        self._unplayable_ms = 0

        to_unpause = []
        for vb in self._ctx.video_blocks:
            prev_paused = self._pre_pause_states.pop(vb.id, None)
            if prev_paused is True:
                if not vb.video_params.is_paused:
                    vb.set_pause(True)
            elif prev_paused is False and vb.video_params.is_paused:
                to_unpause.append(vb)
        self._pre_pause_states.clear()
        self._dismiss_toast()
        self._hide_nav_buttons()

        # Lay out and show the full grid BEFORE unpausing decoders so cells decode
        # directly at their grid size instead of old enlarged slideshow size.
        self.mode_changed.emit()

        if len(to_unpause) <= SLIDESHOW_STAGGER_BATCH:
            for vb in to_unpause:
                vb.set_pause(False)
        else:
            for vb in to_unpause[:SLIDESHOW_STAGGER_BATCH]:
                vb.set_pause(False)
            self._unpause_queue = list(to_unpause[SLIDESHOW_STAGGER_BATCH:])
            self._unpause_timer.start()

        # If Random Slideshow Mode is active and the user manually exited to the
        # grid view early, seamlessly transition into the overview preview phase.
        if not _from_auto and self._auto_cycle_enabled:
            if self._ctx.video_blocks:
                elapsed_s = self._auto_slide_phase_ms / 1000.0
                self._auto_last_slide_norm = self._norm_in_range(
                    elapsed_s,
                    self._auto_slide_min_s,
                    self._auto_slide_max_s,
                )
                overview_s = choose_overview_duration_s(
                    elapsed_s,
                    self._auto_slide_min_s,
                    self._auto_slide_max_s,
                    self._auto_overview_min_s,
                    self._auto_overview_max_s,
                    self._auto_last_overview_norm,
                )
                self._enter_auto_overview_phase(
                    overview_s, already_in_overview=True
                )
                return
            self._stop_auto_cycle(notify=False)
            return

        self.state_changed.emit()

    def on_playlist_closed(self) -> None:
        self._stop_auto_cycle(notify=False)
        self.slideshow_off()
        self._deck.clear()
        self._history.clear()
        self._history_index = -1
        self._last_batch_ids.clear()
        self._resume_batch = None
        self._round_known_ids.clear()

    def next_slide(self) -> None:
        """Advance to the next slide (follows forward history or draws a new batch)."""
        if not self._ctx.is_slideshow_mode:
            return

        live_ids = (
            set(self._pool_entries)
            if self._ctx.is_slideshow_pool_mode
            else set(self._ctx.video_blocks.video_ids)
        )
        while self._history_index + 1 < len(self._history):
            self._history_index += 1
            hist_batch, hist_seed = self._history[self._history_index]
            valid = [vid for vid in hist_batch if vid in live_ids]
            if valid:
                if self._ctx.is_slideshow_pool_mode:
                    self._activate_pool_batch(valid, hist_seed)
                else:
                    self._activate_batch(valid, hist_seed)
                return

        self._advance_slide()

    def previous_slide(self) -> None:
        """Step back to the previous slide in history."""
        if not self._ctx.is_slideshow_mode:
            return

        live_ids = (
            set(self._pool_entries)
            if self._ctx.is_slideshow_pool_mode
            else set(self._ctx.video_blocks.video_ids)
        )
        idx = self._history_index - 1
        while idx >= 0:
            hist_batch, hist_seed = self._history[idx]
            valid = [vid for vid in hist_batch if vid in live_ids]
            if valid:
                self._history_index = idx
                if self._ctx.is_slideshow_pool_mode:
                    self._activate_pool_batch(valid, hist_seed)
                else:
                    self._activate_batch(valid, hist_seed)
                return
            idx -= 1

    def _can_go_previous(self) -> bool:
        if self._history_index <= 0:
            return False
        live_ids = (
            set(self._pool_entries)
            if self._ctx.is_slideshow_pool_mode
            else set(self._ctx.video_blocks.video_ids)
        )
        for idx in range(self._history_index - 1, -1, -1):
            if any(vid in live_ids for vid in self._history[idx][0]):
                return True
        return False

    def toggle_pin(self) -> None:
        """Pin/unpin the current 1-3 video slide (loops indefinitely when pinned)."""
        if not self._ctx.is_slideshow_mode:
            return

        self._is_frozen = not self._is_frozen
        self._sync_nav_buttons()
        self.state_changed.emit()

        if self._is_frozen:
            self._flash_toast(
                translate("Slideshow", "Slideshow Pinned"),
                is_pinned=True,
            )
        else:
            self._flash_toast(
                translate("Slideshow", "Slideshow Resumed"),
                is_pinned=False,
            )

    def on_video_count_changed(self, video_count: int) -> None:
        if not self._ctx.is_slideshow_mode or self._pool_transitioning:
            return

        if self._ctx.is_slideshow_pool_mode:
            live_block_ids = set(self._ctx.video_blocks.video_ids)
            removed_block_ids = [
                vid for vid in self._current_ids if vid not in live_block_ids
            ]
            for vid in removed_block_ids:
                key = self._pool_block_to_key.pop(vid, None)
                if key is not None:
                    entry = self._pool_entries.get(key)
                    if entry is not None and not entry.path.is_file():
                        self._pool_entries.pop(key, None)
                        self._deck = [k for k in self._deck if k != key]
                        self._round_known_ids.discard(key)
                    self._current_keys = [k for k in self._current_keys if k != key]
            self._current_ids = [
                vid for vid in self._current_ids if vid in live_block_ids
            ]
            self._save_pool_state()
            if not self._pool_entries:
                self.slideshow_off()
                return
            if not self._current_ids:
                self._advance_slide()
            else:
                self.mode_changed.emit()
            return

        if video_count <= 0:
            self._stop_auto_cycle(notify=False)
            self.slideshow_off()
            return

        live_ids = set(self._ctx.video_blocks.video_ids)
        self._deck = [vid for vid in self._deck if vid in live_ids]
        self._current_ids = [vid for vid in self._current_ids if vid in live_ids]

        known = set(self._deck) | set(self._current_ids)
        for vb in self._ctx.video_blocks:
            if vb.id not in self._pre_pause_states:
                self._pre_pause_states[vb.id] = bool(vb.video_params.is_paused)
            if vb.video_id not in known:
                pos = random.randint(0, len(self._deck))
                self._deck.insert(pos, vb.video_id)
                vb.set_pause(True)
                vb.hide()

        if not self._current_ids:
            self._advance_slide()
        else:
            self.mode_changed.emit()

    def cleanup(self) -> None:
        self._tick_timer.stop()
        self._auto_timer.stop()
        self._hover_timer.stop()
        self._cancel_staggered_unpause()
        self._auto_cycle_enabled = False
        self._auto_phase = "idle"
        self._dismiss_toast()
        self._hide_nav_buttons()
        if self._toast is not None:
            self._toast.deleteLater()
            self._toast = None
        if self._prev_btn is not None:
            self._prev_btn.deleteLater()
            self._prev_btn = None
        if self._next_btn is not None:
            self._next_btn.deleteLater()
            self._next_btn = None
        if self._pin_btn is not None:
            self._pin_btn.deleteLater()
            self._pin_btn = None

    def _refill_deck(self) -> None:
        ids = (
            list(self._pool_entries)
            if self._ctx.is_slideshow_pool_mode
            else list(self._ctx.video_blocks.video_ids)
        )
        if not ids:
            self._deck = []
            return

        random.shuffle(ids)

        # Avoid starting the new round with a video that was just on screen
        if len(ids) > 1 and ids[0] in self._last_batch_ids:
            for idx in range(1, len(ids)):
                if ids[idx] not in self._last_batch_ids:
                    ids[0], ids[idx] = ids[idx], ids[0]
                    break

        self._deck = ids
        self._round_known_ids = set(ids)

    def _is_portrait(self, item_id: str) -> bool:
        shape = self._shape_of(item_id, fallback=None)
        return is_portrait_shape(shape)

    def _shape_of(self, item_id: str, *, fallback: float | None = DEFAULT_SHAPE):
        if self._ctx.is_slideshow_pool_mode:
            if item_id in self._pool_shapes:
                return self._pool_shapes[item_id]
            entry = self._pool_entries.get(item_id)
            if entry is not None:
                shape = get_video_shape(entry.path, probe=True)
                if shape is not None:
                    self._pool_shapes[item_id] = shape
                    return shape
            return fallback

        vb = self._ctx.video_blocks.by_video_id(item_id)
        if vb is None:
            return fallback
        if vb.picture_shape is not None:
            return float(vb.picture_shape)
        if getattr(vb, "is_local_file", False) and vb.video_params is not None:
            shape = get_video_shape(vb.video_params.uri, probe=True)
            if shape is not None:
                return shape
        return fallback

    def _window_size(self) -> tuple[int, int]:
        window = self.parent()
        if window is not None and window.width() > 0 and window.height() > 0:
            return window.width(), window.height()
        return 1920, 1080

    def _pick_next_batch(self) -> list[str]:
        live_ids = (
            set(self._pool_entries)
            if self._ctx.is_slideshow_pool_mode
            else set(self._ctx.video_blocks.video_ids)
        )
        self._deck = [vid for vid in self._deck if vid in live_ids]

        if not self._deck:
            self._refill_deck()

        if not self._deck:
            return []

        first = self._deck.pop(0)
        if self._is_portrait(first):
            return [first]

        # Landscape starter: lazily inspect only up to 3 more landscape candidates
        extras: list[str] = []
        for vid in self._deck:
            if not self._is_portrait(vid):
                extras.append(vid)
                if len(extras) >= SLIDESHOW_MAX_BATCH - 1:
                    break

        candidates = [first, *extras]
        candidate_shapes = [
            self._shape_of(vid, fallback=DEFAULT_SHAPE) or DEFAULT_SHAPE
            for vid in candidates
        ]
        width, height = self._window_size()
        batch_size = choose_landscape_batch_size(candidate_shapes, width, height)

        batch = candidates[:batch_size]
        if batch_size > 1:
            extras_set = set(batch[1:])
            self._deck = [vid for vid in self._deck if vid not in extras_set]

        random.shuffle(batch)
        return batch

    def _advance_slide(self) -> None:
        batch = self._pick_next_batch()
        if not batch:
            self.slideshow_off()
            return

        self._push_and_activate(batch)

    def _push_and_activate(self, batch: list[str]) -> None:
        seed = random.randint(0, 1000)

        # Truncate any forward history if branching after stepping backward
        if self._history_index < len(self._history) - 1:
            self._history = self._history[: self._history_index + 1]

        self._history.append((list(batch), seed))
        if len(self._history) > SLIDESHOW_HISTORY_LIMIT:
            overflow = len(self._history) - SLIDESHOW_HISTORY_LIMIT
            del self._history[:overflow]
        self._history_index = len(self._history) - 1

        if self._ctx.is_slideshow_pool_mode:
            self._activate_pool_batch(batch, seed)
        else:
            self._activate_batch(batch, seed)

    def _activate_pool_batch(self, keys: list[str], layout_seed: int) -> None:
        old_ids = list(self._current_ids)
        videos: list[Video] = []
        kept_keys: list[str] = []

        for key in keys:
            entry = self._pool_entries.get(key)
            if entry is None or not entry.path.is_file():
                continue
            with contextlib.suppress(Exception):
                uri = (
                    entry.open_uri
                    if entry.source_url
                    and stream_cache.has_valid_entry(entry.source_url)
                    else entry.path
                )
                videos.append(Video(uri=uri))
                kept_keys.append(key)

        if not videos:
            if not self._deck and not self._pool_entries:
                self.slideshow_off()
            else:
                self._advance_slide()
            return

        self._pool_transitioning = True
        try:
            with self._ctx.commands.video_count_batch():
                if old_ids:
                    self._ctx.commands.remove_video_blocks(old_ids)
                added = self._ctx.commands.add_video_blocks(videos)
        finally:
            self._pool_transitioning = False

        self._pool_block_to_key = {
            vb.video_id: key for vb, key in zip(added, kept_keys)
        }
        self._current_keys = list(kept_keys)
        self._last_batch_ids = set(kept_keys)
        self._activate_batch([vb.video_id for vb in added], layout_seed)
        self._save_pool_state()

    def _activate_batch(self, batch: list[str], layout_seed: int) -> None:
        self._current_ids = list(batch)
        self._last_batch_ids = set(batch)
        self._layout_seed = layout_seed

        self._target_fractions.clear()
        self._fallback_targets_ms.clear()
        self._elapsed_ms.clear()
        self._unplayable_ms = 0

        shown_set = set(batch)

        for vb in self._ctx.video_blocks:
            if vb.video_id not in shown_set:
                if not vb.video_params.is_paused:
                    vb.set_pause(True)
                if not (hasattr(vb, "isHidden") and vb.isHidden()):
                    vb.hide()

        for vid in batch:
            vb = self._ctx.video_blocks.by_video_id(vid)
            if vb is None:
                continue
            self._target_fractions[vid] = random.uniform(
                SLIDESHOW_MIN_FRACTION, SLIDESHOW_MAX_FRACTION
            )
            self._fallback_targets_ms[vid] = random.randint(
                SLIDESHOW_FALLBACK_MIN_MS, SLIDESHOW_FALLBACK_MAX_MS
            )
            self._elapsed_ms[vid] = 0.0

        # Lay out and show the new slide BEFORE unpausing so mpv renders directly
        # at the slide's target geometry instead of old small-grid dimensions.
        self.mode_changed.emit()

        for vid in batch:
            vb = self._ctx.video_blocks.by_video_id(vid)
            if vb is None:
                continue
            # Keep each video's current playback progress instead of restarting from 0.
            # Never call set_pause(False) while a newly added block is still loading,
            # or VideoBlock would trigger a second overlapping _start_load().
            if vb.is_video_initialized or vb.is_stopped:
                vb.set_pause(False)

        self._sync_nav_buttons(force=True)

    def _target_ms_for(self, vb) -> float:
        vid = vb.video_id
        driver = vb.video_driver
        length = getattr(driver, "length", 0) if driver is not None else 0
        if length and length > 0 and not vb.is_live:
            fraction = self._target_fractions.get(vid, SLIDESHOW_MIN_FRACTION)
            return max(float(SLIDESHOW_MIN_PLAY_MS), float(length) * fraction)
        return float(self._fallback_targets_ms.get(vid, SLIDESHOW_FALLBACK_MIN_MS))

    def _enforce_background_paused(self) -> None:
        """Ensure every video not in the active slide stays hidden and paused."""
        shown_set = set(self._current_ids)
        for vb in self._ctx.video_blocks:
            if vb.video_id in shown_set:
                continue
            if hasattr(vb, "isHidden") and not vb.isHidden():
                vb.hide()
            if not vb.video_params.is_paused:
                vb.set_pause(True)

    def _on_tick(self) -> None:
        if not self._ctx.is_slideshow_mode:
            return

        self._enforce_background_paused()

        if self._is_frozen:
            return

        window = self.parent()
        if window is not None and (not window.isVisible() or window.isMinimized()):
            return

        blocks = self.current_blocks()
        if not blocks:
            self._advance_slide()
            return

        playable = [vb for vb in blocks if vb.is_playable]
        if not playable:
            self._unplayable_ms += SLIDESHOW_TICK_MS
            if self._unplayable_ms >= SLIDESHOW_UNPLAYABLE_GRACE_MS:
                self._advance_slide()
            return

        self._unplayable_ms = 0
        any_still_loading = False
        all_done = True

        any_playing = False
        for vb in playable:
            if not vb.is_video_initialized:
                any_still_loading = True
                all_done = False
                continue

            vid = vb.video_id
            if not vb.video_params.is_paused:
                any_playing = True
                rate = max(float(getattr(vb.video_params, "rate", 1.0) or 1.0), 0.1)
                self._elapsed_ms[vid] = (
                    self._elapsed_ms.get(vid, 0.0) + SLIDESHOW_TICK_MS * rate
                )

            if self._elapsed_ms.get(vid, 0.0) < self._target_ms_for(vb):
                all_done = False

        if any_playing and self._auto_cycle_enabled and self._auto_phase == "slideshow":
            self._auto_slide_phase_ms += SLIDESHOW_TICK_MS
            if self._auto_slide_phase_ms >= self._auto_slide_target_ms:
                elapsed_s = self._auto_slide_phase_ms / 1000.0
                self._auto_last_slide_norm = self._norm_in_range(
                    elapsed_s,
                    self._auto_slide_min_s,
                    self._auto_slide_max_s,
                )
                overview_s = choose_overview_duration_s(
                    elapsed_s,
                    self._auto_slide_min_s,
                    self._auto_slide_max_s,
                    self._auto_overview_min_s,
                    self._auto_overview_max_s,
                    self._auto_last_overview_norm,
                )
                self._enter_auto_overview_phase(
                    overview_s, clear_resume_batch=True
                )
                return

        if all_done and not any_still_loading:
            self.next_slide()

    def _ensure_nav_buttons(
        self,
    ) -> tuple[SlideshowNavButton, SlideshowNavButton, SlideshowPinButton]:
        if self._prev_btn is None:
            self._prev_btn = SlideshowNavButton("left", self.parent())
            self._prev_btn.clicked.connect(self.previous_slide)
        if self._next_btn is None:
            self._next_btn = SlideshowNavButton("right", self.parent())
            self._next_btn.clicked.connect(self.next_slide)
        if self._pin_btn is None:
            self._pin_btn = SlideshowPinButton(self.parent())
            self._pin_btn.clicked.connect(self.toggle_pin)
        return self._prev_btn, self._next_btn, self._pin_btn

    def _cancel_staggered_unpause(self) -> None:
        self._unpause_timer.stop()
        self._unpause_queue.clear()

    def _flush_unpause_batch(self) -> None:
        if self._ctx.is_slideshow_mode or not self._unpause_queue:
            self._cancel_staggered_unpause()
            return

        live_ids = set(self._ctx.video_blocks.video_ids)
        batch = self._unpause_queue[:SLIDESHOW_STAGGER_BATCH]
        del self._unpause_queue[:SLIDESHOW_STAGGER_BATCH]

        for vb in batch:
            if vb.video_id in live_ids:
                vb.set_pause(False)

        if not self._unpause_queue:
            self._unpause_timer.stop()

    def _is_pointer_inside_window(self) -> bool:
        window = self.parent()
        if window is None or not window.isVisible() or window.isMinimized():
            return False

        pos = QCursor.pos()
        for btn in (self._prev_btn, self._next_btn, self._pin_btn):
            if btn is not None and btn.isVisible():
                if btn.rect().contains(btn.mapFromGlobal(pos)):
                    return True

        win_rect = QRect(window.mapToGlobal(QPoint(0, 0)), window.size())
        return win_rect.contains(pos)

    def _sync_nav_buttons(self, *_, force: bool = False) -> None:
        window = self.parent()
        if (
            not self._ctx.is_slideshow_mode
            or window is None
            or not window.isVisible()
            or window.isMinimized()
            or is_modal_open()
        ):
            self._hide_nav_buttons()
            return

        pos = QCursor.pos()
        if not force and self._last_hover_pos == pos and self._nav_buttons_visible:
            # Pointer hasn't moved and buttons are already visible; still
            # reposition if the window moved/resized via event_map.
            if self._prev_btn is not None:
                self._prev_btn.reposition()
            if self._next_btn is not None:
                self._next_btn.reposition()
            if self._pin_btn is not None:
                self._pin_btn.set_pinned(self._is_frozen)
                self._pin_btn.reposition()
            return

        self._last_hover_pos = pos
        if not self._is_pointer_inside_window():
            self._hide_nav_buttons()
            return

        prev_btn, next_btn, pin_btn = self._ensure_nav_buttons()
        prev_btn.set_nav_enabled(self._can_go_previous())
        next_btn.set_nav_enabled(True)
        prev_btn.show_over_parent()
        next_btn.show_over_parent()
        pin_btn.show_over_parent(self._is_frozen)
        self._nav_buttons_visible = True

    def _hide_nav_buttons(self, *_) -> None:
        self._nav_buttons_visible = False
        if self._prev_btn is not None:
            self._prev_btn.hide_button()
        if self._next_btn is not None:
            self._next_btn.hide_button()
        if self._pin_btn is not None:
            self._pin_btn.hide_button()

    def _flash_toast(self, text: str, *, is_pinned: bool) -> None:
        window = self.parent()
        if window is None or not window.isVisible():
            return
        if self._toast is None:
            self._toast = SlideshowToast(window)
        self._toast.flash(text, is_pinned=is_pinned)

    def _dismiss_toast(self) -> None:
        if self._toast is not None:
            self._toast.dismiss()
