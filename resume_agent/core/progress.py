"""Zero-dependency, Windows cmd.exe-safe and log-safe progress & ETA reporter."""

from __future__ import annotations

import math
import sys
import threading
from time import monotonic as _monotonic
from typing import Callable, Optional, TextIO


def _to_ascii(text: str, max_len: Optional[int] = None) -> str:
    """Normalizes text to printable single-line ASCII so Windows cp1252 consoles never fail."""
    cleaned = " ".join(str(text or "").splitlines()).strip()
    ascii_text = cleaned.encode("ascii", errors="replace").decode("ascii")
    if max_len is not None and max_len > 3 and len(ascii_text) > max_len:
        return ascii_text[: max_len - 3] + "..."
    return ascii_text


def format_duration(seconds: Optional[float]) -> str:
    """Formats seconds as MM:SS or HH:MM:SS, returning '--:--' for invalid/unknown values."""
    if seconds is None or isinstance(seconds, bool):
        return "--:--"
    try:
        val = float(seconds)
    except (TypeError, ValueError):
        return "--:--"
    if not math.isfinite(val) or val < 0:
        return "--:--"

    total_secs = int(round(val))
    hours, rem = divmod(total_secs, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


class ProgressReporter:
    """Thread-safe, throttled, ASCII-only progress and rolling-ETA reporter."""

    def __init__(
        self,
        stage: str,
        total: int,
        *,
        stream: Optional[TextIO] = None,
        min_interval_sec: float = 0.25,
        ewma_alpha: float = 0.3,
        enabled: bool = True,
        clock: Callable[[], float] = _monotonic,
    ) -> None:
        self.stage = _to_ascii(stage, 32) or "Progress"
        self.total = max(0, int(total))
        self.stream = stream if stream is not None else sys.stdout
        self.min_interval_sec = max(0.0, float(min_interval_sec))
        self.ewma_alpha = min(1.0, max(0.05, float(ewma_alpha)))
        self.enabled = bool(enabled)
        self._clock = clock

        self._lock = threading.Lock()
        now = self._clock()
        self._started_at = now
        self._last_tick_at = now
        self._last_emit_at = 0.0
        self._completed = 0
        self._ewma_per_item: Optional[float] = None
        self._finished_emitted = False
        self._is_tty = bool(getattr(self.stream, "isatty", lambda: False)())

    @property
    def completed(self) -> int:
        with self._lock:
            return self._completed

    def _compute_eta_locked(self, now: float) -> Optional[float]:
        if self.total <= 0:
            return 0.0
        if self._completed >= self.total:
            return 0.0
        if self._completed <= 0:
            return None
        remaining = self.total - self._completed
        elapsed = max(0.0, now - self._started_at)
        overall_per_item = elapsed / self._completed
        if self._ewma_per_item is None:
            rate_sec = overall_per_item
        else:
            rate_sec = 0.6 * self._ewma_per_item + 0.4 * overall_per_item
        return max(0.0, remaining * rate_sec)

    def format_line(self, detail: str = "", *, now: Optional[float] = None) -> str:
        """Formats a single clean ASCII progress line with stage, counts, percent, elapsed, and ETA."""
        ts = self._clock() if now is None else now
        with self._lock:
            completed = self._completed
            total = self.total
            elapsed = max(0.0, ts - self._started_at)
            eta = self._compute_eta_locked(ts)

        pct = 100.0 if total == 0 else min(100.0, (completed / total) * 100.0)
        line = (
            f"[{self.stage}] [{completed}/{total}] {pct:5.1f}% "
            f"| elapsed {format_duration(elapsed)} | ETA {format_duration(eta)}"
        )
        clean_detail = _to_ascii(detail, 72)
        if clean_detail:
            line += f" | {clean_detail}"
        return line

    def _write_line_locked(self, line: str) -> None:
        if not self.enabled:
            return
        safe_line = _to_ascii(line)
        self.stream.write(safe_line + "\n")
        self.stream.flush()

    def start(self, detail: str = "") -> None:
        """Emits an initial [0/total] progress line when total > 0."""
        if not self.enabled or self.total <= 0:
            return
        now = self._clock()
        with self._lock:
            self._started_at = now
            self._last_tick_at = now
            self._last_emit_at = now
            elapsed = 0.0
            eta = self._compute_eta_locked(now)
            pct = 0.0
            line = (
                f"[{self.stage}] [0/{self.total}] {pct:5.1f}% "
                f"| elapsed {format_duration(elapsed)} | ETA {format_duration(eta)}"
            )
            clean_detail = _to_ascii(detail, 72)
            if clean_detail:
                line += f" | {clean_detail}"
            self._write_line_locked(line)

    def advance(self, n: int = 1, detail: str = "", force: bool = False) -> None:
        """Advances completion count, updates rolling ETA, and prints throttled progress."""
        step = max(0, int(n))
        now = self._clock()
        with self._lock:
            if step > 0:
                prev_completed = self._completed
                self._completed = min(self.total, self._completed + step) if self.total > 0 else (self._completed + step)
                delta_items = self._completed - prev_completed
                if delta_items > 0:
                    dt = max(0.0, now - self._last_tick_at)
                    sample = dt / delta_items
                    if self._ewma_per_item is None:
                        self._ewma_per_item = sample
                    else:
                        self._ewma_per_item = (
                            self.ewma_alpha * sample + (1.0 - self.ewma_alpha) * self._ewma_per_item
                        )
                    self._last_tick_at = now

            if not self.enabled or self.total <= 0:
                return

            done_now = self._completed >= self.total
            should_emit = (
                force
                or done_now
                or self.total <= 20
                or (now - self._last_emit_at) >= self.min_interval_sec
            )
            if not should_emit:
                return

            self._last_emit_at = now
            if done_now:
                self._finished_emitted = True
            elapsed = max(0.0, now - self._started_at)
            eta = self._compute_eta_locked(now)
            pct = min(100.0, (self._completed / self.total) * 100.0)
            line = (
                f"[{self.stage}] [{self._completed}/{self.total}] {pct:5.1f}% "
                f"| elapsed {format_duration(elapsed)} | ETA {format_duration(eta)}"
            )
            clean_detail = _to_ascii(detail, 72)
            if clean_detail:
                line += f" | {clean_detail}"
            self._write_line_locked(line)

    def log(self, message: str) -> None:
        """Emits a clean standalone ASCII line under the reporter lock with flush=True."""
        if not self.enabled:
            return
        with self._lock:
            self._write_line_locked(message)

    def finish(self, detail: str = "") -> None:
        """Ensures a final 100% summary line is flushed when the stage completes."""
        if not self.enabled or self.total <= 0:
            return
        now = self._clock()
        with self._lock:
            if self._finished_emitted and self._completed >= self.total and not detail:
                return
            self._completed = self.total
            self._finished_emitted = True
            self._last_emit_at = now
            elapsed = max(0.0, now - self._started_at)
            line = (
                f"[{self.stage}] [{self._completed}/{self.total}] 100.0% "
                f"| elapsed {format_duration(elapsed)} | ETA 00:00"
            )
            clean_detail = _to_ascii(detail, 72)
            if clean_detail:
                line += f" | {clean_detail}"
            self._write_line_locked(line)
