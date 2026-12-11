"""The dictation state machine.

Single owner of all mutable session state, driven by a queue of events from the hotkey
thread. Runs on its own thread so nothing here can stall the low-level keyboard hook.

    IDLE -HotkeyDown-> ARMED -(held >= min_hold)-> LISTENING -HotkeyUp-> FINALIZING
                         |                                                   |
                  (released early, or                              POSTPROCESS -> INJECTING
                   another key joined                                              |
                   the combo -> discard)                                        -> IDLE

Exactly one session may be in flight. A second HotkeyDown while busy is dropped rather than
queued: by the time the first finished, focus may have moved to a different window, and
injecting into the wrong app is worse than losing a keypress.
"""

from __future__ import annotations

import os
import queue
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from enum import Enum

from . import events
from . import hotkey as hotkeymod
from .asr.base import AsrError, AsrRequest, AsrUnavailable, TranscriptResult
from .inject import win32
from .util import logging as log
from .util.text import hebrew_ratio

_log = log.get("state")


def _norm(text: str) -> str:
    """Line endings as one character, the way the selection counts them."""
    return text.replace("\r\n", "\n")


class Phase(str, Enum):
    IDLE = "idle"
    ARMED = "armed"
    LISTENING = "listening"
    FINALIZING = "finalizing"
    POSTPROCESS = "postprocess"
    INJECTING = "injecting"
    ERROR = "error"


@dataclass
class Session:
    started: float = field(default_factory=time.perf_counter)
    released: float | None = None
    cancel: threading.Event = field(default_factory=threading.Event)
    audio: bytearray = field(default_factory=bytearray)
    partial: str = ""
    latched: bool = False       # hands-free: keep listening after the keys are released


class Controller:
    """Owns the dictation lifecycle. Wired to collaborators by app.py."""

    def __init__(
        self,
        cfg,
        audio,
        router,
        injector,
        glossary,
        pipeline_run: Callable,
        llm,
        store,
        foreground,
        on_phase: Callable[[Phase, str], None] | None = None,
        on_partial: Callable[[str], None] | None = None,
        hotkey=None,
        fix_dialog=None,
    ):
        self.cfg = cfg
        self.audio = audio
        self.router = router
        self.injector = injector
        self.glossary = glossary
        self._pipeline_run = pipeline_run
        self.llm = llm
        self.store = store
        self.foreground = foreground
        self.hotkey = hotkey
        self.fix_dialog = fix_dialog
        self._on_phase = on_phase or (lambda p, d: None)
        self._on_partial = on_partial or (lambda t: None)

        self._combo_vks = hotkeymod.combo_vks(cfg.hotkey.combo)
        self.queue: queue.Queue = queue.Queue()
        self.phase = Phase.IDLE
        self.enabled = True
        self._session: Session | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_error = ""
        self._worker: threading.Thread | None = None
        # Where the last text went and exactly what was sent, so the correction flow can
        # restore focus to the right window and select precisely what it typed.
        self._last_hwnd: int = 0
        self._last_typed: str = ""

    # -- lifecycle ----------------------------------------------------------

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="controller", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.queue.put_nowait(events.Shutdown())
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _set_phase(self, phase: Phase, detail: str = "") -> None:
        self.phase = phase
        try:
            self._on_phase(phase, detail)
        except Exception:
            _log.exception("phase callback failed")

    # -- event loop ---------------------------------------------------------

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                event = self.queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self._handle(event)
            except Exception:
                _log.exception("controller error")
                self._abandon("internal error")

    def _handle(self, event: events.Event) -> None:
        if isinstance(event, events.Shutdown):
            self._stop.set()
        elif isinstance(event, events.HotkeyDown):
            self._on_down()
        elif isinstance(event, events.HotkeyUp):
            self._on_up()
        elif isinstance(event, events.DoubleTap):
            self._on_double_tap()
        elif isinstance(event, events.FixRequested):
            self._on_fix()
        elif isinstance(event, events.Ignored):
            _log.info("hotkey press ignored: %s", event.reason)
        elif isinstance(event, (events.Aborted, events.CancelRequested)):
            reason = getattr(event, "reason", "cancelled")
            self._abandon(reason)

    # -- transitions --------------------------------------------------------

    def _on_down(self) -> None:
        if not self.enabled:
            return
        session = self._session
        if session is not None and session.latched:
            # Pressing the combo during hands-free mode stops it, same as a second tap.
            self._log_handsfree_stop(session, "combo press")
            session.released = time.perf_counter()
            self._set_phase(Phase.FINALIZING)
            return
        # ERROR is a resting state (and lapses to IDLE on its own); a new hold while the
        # notice is still on screen is the user moving on, not a conflict.
        if self.phase not in (Phase.IDLE, Phase.ERROR):
            _log.debug("hotkey down ignored, busy in %s", self.phase.value)
            return
        session = Session()
        self._session = session
        self.audio.arm(include_preroll=self.cfg.audio.always_on)
        self._set_phase(Phase.ARMED)

        # Start the worker now, not on release. Streaming providers are realtime APIs:
        # they expect audio to arrive at roughly the speed it was spoken. Buffering the
        # whole utterance and then flushing it in one burst makes the server hang up, and
        # it throws away the latency win of transcribing while the user is still talking.
        self._worker = threading.Thread(
            target=self._finish, args=(session,), name="dictation", daemon=True
        )
        self._worker.start()

    def _on_double_tap(self) -> None:
        """Toggle hands-free dictation: talk without holding the keys down."""
        session = self._session
        if session is not None and session.latched:
            self._log_handsfree_stop(session, "double tap")
            session.released = time.perf_counter()
            self._set_phase(Phase.FINALIZING)
            return

        if self.phase not in (Phase.IDLE, Phase.ARMED, Phase.ERROR):
            return

        # The first of the two taps started a session that was discarded as too short.
        if session is not None:
            session.cancel.set()
            self.audio.disarm()
            self.audio.drain()

        session = Session(latched=True)
        self._session = session
        self.audio.arm(include_preroll=self.cfg.audio.always_on)
        self._set_phase(Phase.LISTENING, "hands-free")
        _log.info("hands-free dictation started - tap the combo again to stop")

        self._worker = threading.Thread(
            target=self._finish, args=(session,), name="dictation", daemon=True
        )
        self._worker.start()

    def _log_handsfree_stop(self, session: Session, how: str) -> None:
        # Record the keys behind every stop: one nobody asked for is otherwise
        # indistinguishable from a deliberate tap.
        trace = getattr(self.hotkey, "trace_text", None)
        _log.info(
            "hands-free dictation stopped after %.0fs by a %s - keys: %s",
            time.perf_counter() - session.started, how, trace() if trace else "?",
        )

    def _on_up(self) -> None:
        session = self._session
        if session is None or self.phase not in (Phase.ARMED, Phase.LISTENING):
            return
        if session.latched:
            return          # hands-free: releasing the keys does not end the session

        session.released = time.perf_counter()
        held_ms = (session.released - session.started) * 1000
        if held_ms < self.cfg.hotkey.min_hold_ms:
            # Too brief to be speech; almost certainly an incidental Ctrl+Shift press.
            _log.debug("discarding %d ms tap", int(held_ms))
            session.cancel.set()
            self._abandon("too short")
            return

        self._set_phase(Phase.FINALIZING)

    def _abandon(self, reason: str) -> None:
        if self._session is not None:
            self._session.cancel.set()
        self.audio.disarm()
        self.audio.drain()
        self._session = None
        if reason not in ("too short", "shortcut"):
            _log.info("session abandoned: %s", reason)
            self._last_error = reason
        self._set_phase(Phase.IDLE, reason)

    # -- the actual work ----------------------------------------------------

    def _frames(self, session: Session) -> Iterator[bytes]:
        """Yield audio while the key is held, then a short tail, then stop."""
        released = False
        tail_deadline = 0.0
        max_s = self.cfg.hotkey.max_utterance_s
        keys_up_samples = 0

        while True:
            if session.cancel.is_set():
                return
            if time.perf_counter() - session.started > max_s:
                _log.warning("utterance exceeded %ds, cutting off", max_s)
                return

            # Failsafe for a lost key-up. Windows silently removes a low-level hook it
            # considers slow, and the release then never arrives: one session streamed
            # for the full 120 s while the user had let go after five words. The OS's
            # own key state keeps answering regardless, so trust it over the hook.
            if not released and session.released is None and not session.latched:
                if self._combo_vks and not hotkeymod.combo_physically_down(self._combo_vks):
                    keys_up_samples += 1
                    if keys_up_samples >= 4:        # ~150 ms of keys physically up
                        _log.warning("key release never arrived - keys are up, ending the hold")
                        session.released = time.perf_counter()
                else:
                    keys_up_samples = 0

            if not released and session.released is not None:
                released = True
                # Soniox wants ~200 ms of trailing audio before finalisation; it also
                # recovers the last word when the user lets go mid-syllable.
                tail_deadline = time.perf_counter() + self.cfg.audio.tail_ms / 1000.0

            try:
                chunk = self.audio.frames.get(timeout=0.05)
            except queue.Empty:
                if released and time.perf_counter() >= tail_deadline:
                    return
                continue

            session.audio.extend(chunk)
            yield chunk

            if released and time.perf_counter() >= tail_deadline:
                return

    def _await_commitment(self, session: Session) -> bool:
        """Hold off until the press looks like real speech rather than a stray tap.

        Returns False if the user let go too quickly. Audio keeps accumulating in the
        pre-roll ring and the frame queue meanwhile, so nothing is lost by waiting.
        """
        if session.latched:
            return True     # hands-free was an explicit choice; no need to prove intent
        min_hold = self.cfg.hotkey.min_hold_ms / 1000.0
        while not session.cancel.is_set():
            if session.released is not None:
                return (session.released - session.started) >= min_hold
            if time.perf_counter() - session.started >= min_hold:
                return True
            time.sleep(0.01)
        return False

    def _finish(self, session: Session) -> None:
        if not self._await_commitment(session):
            return

        target_at_start = self.foreground.current()
        asr_ms = llm_ms = 0
        result: TranscriptResult | None = None

        try:
            self.glossary.reload()
            provider, _ = self.router.select()
            provider_name = provider.name if provider else ""
            terms = self.glossary.terms_for(provider_name) if provider_name else ()

            req = AsrRequest(
                sample_rate=self.cfg.audio.sample_rate,
                language_hints=tuple(self.cfg.asr.language_hints),
                glossary_terms=terms,
                cancel=session.cancel,
            )

            def partial_cb(text: str) -> None:
                session.partial = text
                self._on_partial(text)

            def status_cb(msg: str) -> None:
                self._set_phase(self.phase, msg)

            self._set_phase(Phase.LISTENING)
            started = time.perf_counter()
            result = self.router.run(
                self._frames(session), req, on_partial=partial_cb, on_status=status_cb
            )
            # Time spent waiting *after* release, not the whole streaming duration -
            # audio sent while the user was still speaking cost them nothing.
            asr_ms = int((time.perf_counter() - (session.released or started)) * 1000)

        except AsrUnavailable as exc:
            self._fail(f"speech engine unavailable: {exc}")
            return
        except AsrError:
            self._abandon("cancelled")
            return
        except Exception as exc:
            _log.exception("transcription failed")
            self._fail(f"transcription failed: {exc}")
            return
        finally:
            self.audio.disarm()

        if session.cancel.is_set():
            self._abandon("cancelled")
            return

        if result is None or result.is_empty:
            _log.info("nothing transcribed (%d ms audio)", len(session.audio) // 32)
            if self.audio.system_dead:
                # Say why instead of silently going idle: the microphone is wedged
                # below this process and no amount of retrying will differ.
                self._fail("Mic not responding — restart audio service or reboot")
            else:
                self._set_phase(Phase.IDLE, "no speech")
                self._session = None
            return

        # Resolve the destination now rather than at the start of the session: the user
        # may have clicked into a different field while speaking, and text belongs where
        # the caret is when it arrives.
        target = self.foreground.current()
        if target.is_unknown:
            target = target_at_start

        # -- deterministic transforms --------------------------------------
        self._set_phase(Phase.POSTPROCESS)
        piped = self._pipeline_run(result.text)
        text = piped.text

        # -- optional LLM cleanup ------------------------------------------
        if result.provider == "local_fw":
            # Two reasons to skip. Either the cloud engine was unreachable - so the network
            # is almost certainly down and the cleanup call would just burn its whole
            # timeout, as it did for 5 s on top of a 40 s offline dictation - or the user
            # chose the local engine deliberately, for privacy, in which case sending the
            # transcript to a cloud model would defeat the point.
            skip = "transcribed locally"
        else:
            skip = self.llm.should_skip(text, target.exe) if self.llm else "no formatter"
        if not skip:
            text, llm_ms, note = self.llm.format(text, self.glossary.terms_for("llm", 150))
            if note != "ok":
                _log.debug("llm note: %s", note)
        else:
            _log.debug("llm skipped: %s", skip)

        # -- inject ---------------------------------------------------------
        # The desktop and taskbar accept keystrokes and discard them, so text sent there
        # is simply lost. Hold it on the clipboard instead of dropping it silently.
        if not target.accepts_text:
            _log.warning(
                "focused window (%s / %s) cannot hold text - %d chars kept on the clipboard",
                target.exe or "?", target.win_class or "?", len(text),
            )
            self._offer_clipboard(text, "No text box was focused")
            self._session = None
            time.sleep(2.5)
            self._set_phase(Phase.IDLE)
            return

        self._set_phase(Phase.INJECTING)
        if self.hotkey is not None:
            self.hotkey.mute(True)     # never let our own keystrokes retrigger the hotkey
        try:
            inject = self.injector.inject(text, target)
        finally:
            if self.hotkey is not None:
                self.hotkey.mute(False)

        # Latency is measured from key release, which is when the user starts waiting.
        total_ms = int((time.perf_counter() - (session.released or session.started)) * 1000)
        self.glossary.note_hits(text)

        if inject.ok:
            self._last_hwnd = target.hwnd
            self._last_typed = inject.text or text

        try:
            self.store.add_dictation(
                app_exe=target.exe,
                app_title=target.title[:200],
                provider=result.provider,
                model=result.model,
                asr_text=result.text,
                formatted_text=piped.text,
                injected_text=text,
                detected_lang=result.detected_language,
                hebrew_ratio=hebrew_ratio(text),
                confidence=result.confidence,
                audio_ms=len(session.audio) // 32,
                latency_asr_ms=asr_ms,
                latency_llm_ms=llm_ms,
                latency_total_ms=total_ms,
                inject_strategy=inject.strategy.value,
                inject_ok=int(inject.ok),
            )
            self.store.record_injection(target.exe, inject.strategy.value, inject.ok)
        except Exception:
            _log.exception("could not record dictation")

        _log.info(
            "dictation done: %d chars, asr=%dms llm=%dms total=%dms via %s -> %s",
            len(text), asr_ms, llm_ms, total_ms, result.provider, target.exe or "?",
        )

        self._session = None
        self._set_phase(Phase.IDLE if inject.ok else Phase.ERROR, "" if inject.ok else inject.detail)
        if not inject.ok:
            threading.Thread(
                target=self._clear_notice, args=(4.0,), name="inject-notice", daemon=True
            ).start()

    # -- correction flow ----------------------------------------------------

    def _on_fix(self) -> None:
        """Reopen the last dictation for editing, and learn from the edit."""
        # Logged at INFO deliberately. Every early return here used to be silent, so a
        # correction that never opened was indistinguishable from a dead hotkey.
        _log.info("correction requested (phase=%s)", self.phase.value)

        if self.fix_dialog is None:
            _log.warning("no correction dialog available (overlay disabled in config?)")
            return
        # ERROR is a resting state after a failed injection, and correcting is exactly
        # what the user is likely to want next, so it must not block them.
        if self.phase not in (Phase.IDLE, Phase.ERROR):
            _log.info("correction ignored, busy in %s", self.phase.value)
            return

        # Pressing the hotkey again while the dialog is up used to open a fresh one: the
        # edit already typed was thrown away, and because the window in front was now
        # Diktate's own, the new dialog could no longer replace anything - so the fix went
        # to the clipboard (29.11.2026). Keep the open one and bring it forward instead.
        if getattr(self.fix_dialog, "is_open", False):
            _log.info("correction dialog is already open - bringing it to the front")
            self.fix_dialog.raise_()
            return

        record = self.store.last_dictation()
        if record is None:
            _log.info("nothing to correct yet - no dictation on record")
            self._set_phase(Phase.IDLE, "nothing to correct")
            return

        age = self._record_age_s(record)
        window = self.cfg.learn.fix_window_s
        here = self.foreground.current()
        # Our own window in front (an earlier dialog, the overlay) says nothing about
        # whether the text is still where we typed it.
        same_app = here.exe == record.app_exe or here.pid == os.getpid()

        # Only offer to replace the text if we are confident it is still sitting where we
        # put it: same app, recent enough that the caret has probably not moved.
        too_long = len(self._last_typed) > self.cfg.learn.max_replace_chars
        can_replace = (
            age is not None
            and age <= window
            and bool(self._last_typed)
            and bool(self._last_hwnd)
            and same_app
            and not too_long
        )
        if age is not None:
            subtitle = f"dictated {int(age)}s ago into {record.app_exe}"
        else:
            subtitle = ""
        if too_long:
            subtitle += "  ·  too long to swap in place — use Copy, then paste"
        _log.info(
            "opening correction dialog: %d chars, %s ago, replace=%s",
            len(record.injected_text or record.asr_text),
            f"{int(age)}s" if age is not None else "unknown",
            can_replace,
        )

        self.fix_dialog.show(
            original=record.injected_text or record.asr_text,
            on_submit=lambda text, replace: self._apply_fix(record, text, replace),
            can_replace=can_replace,
            subtitle=subtitle,
        )

    @staticmethod
    def _record_age_s(record) -> float | None:
        from datetime import datetime, timezone

        try:
            ts = datetime.fromisoformat(record.ts_utc)
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            return (datetime.now(timezone.utc) - ts).total_seconds()
        except Exception:
            return None

    def _apply_fix(self, record, corrected: str, replace: bool) -> None:
        original = record.injected_text or record.asr_text
        if not corrected or corrected == original.strip():
            _log.info("correction submitted unchanged - nothing to do")
            return

        from .learn import miner

        # Learn against the raw engine output, not the post-processed text, so the pairs
        # describe what the engine actually got wrong.
        candidates = miner.mine(record.asr_text or original, corrected)
        learned = 0
        for cand in candidates:
            self.store.add_correction(
                observed=cand.observed, corrected=cand.corrected,
                dictation_id=record.id, context=cand.context,
                lang=cand.lang, source="fix_flow", confidence=cand.confidence,
            )
            # Promote once we have seen the same correction often enough to trust it.
            seen = sum(
                n for obs, corr, n in self.store.correction_counts()
                if obs.lower() == cand.observed.lower()
                and corr.lower() == cand.corrected.lower()
            )
            if seen >= self.cfg.learn.promote_at_count:
                self.glossary.add(cand.corrected, alias=cand.observed, source="user_edits")
                self.store.mark_applied(cand.observed, cand.corrected)
                learned += 1
        if learned:
            self.glossary.save()

        _log.info(
            "correction saved: %d candidate(s), %d promoted to vocabulary",
            len(candidates), learned,
        )

        if replace:
            # Off the UI thread: this focuses another window, sends keystrokes and sleeps,
            # none of which can happen while the dialog's own event loop is blocked.
            threading.Thread(
                target=self._replace_last, args=(corrected,), name="fix-replace", daemon=True
            ).start()
        else:
            # Not replacing does not mean doing nothing with the text. Leaving the user to
            # select and copy it by hand is where this went wrong before.
            self._offer_clipboard(corrected, "Correction ready")
            threading.Thread(
                target=self._clear_notice, name="fix-notice", daemon=True
            ).start()

    def _clear_notice(self, delay: float = 2.5) -> None:
        time.sleep(delay)
        if self.phase is Phase.ERROR:
            self._set_phase(Phase.IDLE)

    def _replace_last(self, corrected: str) -> None:
        """Swap the text we previously typed for the corrected version.

        Deliberately cautious. An earlier version simply sent one backspace per character
        and typed the replacement, which went wrong in three ways: the edit dialog still
        held keyboard focus, so the keystrokes landed anywhere; the count ignored the
        separating space the injector adds, so it was off by one; and when the caret had
        moved it silently ate whatever text was there instead.

        Now the old text is selected and copied back before anything is destroyed. If what
        comes back is not what we wrote, nothing is deleted at all.
        """
        from .inject import clipboard, typer

        typed = self._last_typed
        hwnd = self._last_hwnd
        if not typed:
            _log.info("nothing recorded to replace")
            return

        if self.hotkey is not None:
            self.hotkey.mute(True)
        saved: dict = {}
        # When we fall back to handing the text over via the clipboard, the original
        # contents must NOT be restored on the way out - that would wipe the very thing
        # the user is about to paste.
        handed_over = False
        try:
            self._set_phase(Phase.INJECTING)

            if not self.foreground.focus_window(hwnd):
                self._offer_clipboard(corrected, "could not return focus to the text box")
                handed_over = True
                return

            try:
                saved = clipboard.save()
            except clipboard.ClipboardBusy:
                saved = {}

            # The window being in front is not the same as its text box having the
            # caret back: a Chromium app restores focus inside the page a moment later,
            # longer when it is busy rendering. Keystrokes sent into that gap select
            # nothing, the copy comes back empty, and a perfectly good replacement was
            # being abandoned (21.11.2026). So: give it a moment, and if nothing at all
            # comes back, try once more before concluding the text is gone.
            time.sleep(0.25)
            selected = None
            for attempt in range(2):
                win32.drain_modifiers()
                selected = self._select_back(typed)
                if selected:
                    break
                if attempt == 0:
                    _log.info("nothing was selected - waiting for the text box and trying again")
                    typer.collapse_selection()      # undo any partial selection
                    time.sleep(0.5)

            if not selected:
                selected = self._select_via_uia(hwnd, typed)

            if selected is None or _norm(selected).strip() != _norm(typed).strip():
                # Not what we wrote - the caret moved, or the app normalised the text.
                # Leave everything exactly as it was.
                typer.collapse_selection()
                _log.info(
                    "replacement aborted: selection was %r, expected %r",
                    (selected or "")[:60], typed[:60],
                )
                self._offer_clipboard(corrected, "the original text has moved or changed")
                handed_over = True
                return

            # The selection is confirmed, so typing over it is safe and atomic.
            self.injector.inject(corrected, self.foreground.current())
            _log.info("replaced %d chars with %d", len(typed), len(corrected))
            self._last_typed = corrected

        except Exception:
            _log.exception("could not replace dictated text")
            self._offer_clipboard(corrected, "something went wrong inserting the text")
            handed_over = True
        finally:
            if saved and not handed_over:
                try:
                    clipboard.restore(saved)
                except Exception:
                    pass
            if self.hotkey is not None:
                self.hotkey.mute(False)
            if handed_over:
                # Hold the notice on screen long enough to be read. Without this the
                # error was replaced by idle in the same instant and the whole thing
                # looked like nothing had happened at all.
                time.sleep(2.5)
            self._set_phase(Phase.IDLE)

    # Up to this length the text is selected one character at a time, which is exact.
    # Beyond it, a word at a time and then corrected - hundreds of single keystrokes are
    # more than a busy app reliably keeps up with.
    CHAR_SELECT_MAX = 300

    def _select_back(self, typed: str) -> str | None:
        """Select exactly `typed` to the left of the caret and return what was copied.

        Returns None if nothing could be copied, and otherwise the selection as it stands,
        which the caller compares against `typed` before touching anything.
        """
        from .inject import typer

        want = _norm(typed)
        if len(want) <= self.CHAR_SELECT_MAX:
            typer.select_left(len(want))
            return self._copy_selection(len(want))

        # Word stops differ between apps (punctuation is its own stop in some, not in
        # others), so the first pass is only an estimate. Each copy shows how far off it
        # is; the remainder is closed by another word pass while it is large, then by
        # single characters. Overshooting is fixed by pulling the left edge back.
        words = len(want.split())
        typer.select_words_left(words)
        got = self._copy_selection(words)
        for _ in range(4):
            if not got:
                return got
            have = _norm(got)
            short = len(want) - len(have)
            if short == 0:
                return got
            if short > 0 and want.endswith(have):
                rest = want[:short]
                if short > 40:
                    n = max(1, len(rest.split()))
                    typer.select_words_left(n)
                else:
                    n = short
                    typer.select_left(n)
                got = self._copy_selection(n)
            elif short < 0 and have.endswith(want):
                typer.select_right(-short)
                got = self._copy_selection(-short)
            else:
                return got          # not our text at all; the caller aborts
        return got

    def _select_via_uia(self, hwnd: int, typed: str) -> str | None:
        """Second opinion when arrow keys selected nothing at all.

        Seen 21.11, 29.11 and 2.12.2026 in the Claude desktop app: the window was in front,
        yet two rounds of select-and-copy came back empty - the keys reached none of its
        text boxes. UI Automation finds the box that ends with our text, focuses it and
        selects exactly that text, whatever the keyboard focus was doing.
        """
        from .inject import uia

        r = uia.select_text(hwnd, typed)
        if r.ok:
            _log.info("selected the text through UI Automation (focus had been on %s)", r.focus_before)
            return r.selected
        _log.info("UI Automation could not select it either: %s (focus was on %s)",
                  r.reason, r.focus_before or "?")
        return None

    def _copy_selection(self, char_count: int) -> str | None:
        """Copy the current selection, waiting until the copy has actually happened.

        Selecting N characters means N keystrokes, and a busy Electron renderer needs time
        to work through them. Copying too early finds no selection at all, the clipboard
        never changes, and the replacement is abandoned even though nothing was wrong -
        which is exactly the "it just did nothing" case.

        Rather than guessing a delay, this watches the clipboard sequence number, which
        Windows increments on every write, and retries the copy while it stays unchanged.
        """
        from .inject import clipboard

        # Roughly 2 ms per keystroke for the app to catch up, within sane bounds.
        settle = min(0.6, max(0.12, char_count * 0.002))
        time.sleep(settle)

        for attempt in range(3):
            before = win32.clipboard_sequence()
            win32.chord([win32.VK_CONTROL], win32.VK_C)

            deadline = time.perf_counter() + 0.5
            while time.perf_counter() < deadline:
                if win32.clipboard_sequence() != before:
                    time.sleep(0.03)          # let the write finish
                    try:
                        return clipboard.get_text()
                    except clipboard.ClipboardBusy:
                        return None
                time.sleep(0.02)

            if attempt < 2:
                _log.debug("copy did not register, retrying (attempt %d)", attempt + 2)
                time.sleep(0.15)

        _log.info("the selection never reached the clipboard")
        return None

    def _offer_clipboard(self, text: str, reason: str) -> None:
        """Fall back to handing the user the text rather than risking their document."""
        from .inject import clipboard

        try:
            clipboard.set_text(text)
            _log.info("%s - corrected text copied to the clipboard instead", reason)
            self._set_phase(Phase.ERROR, "Couldn't replace it — press Ctrl+V to paste")
        except Exception:
            _log.warning("%s, and the clipboard could not be set either", reason)

    def _fail(self, message: str) -> None:
        _log.warning(message)
        self._last_error = message
        self.audio.disarm()
        self.audio.drain()
        self._session = None
        self._set_phase(Phase.ERROR, message)
        # ERROR must lapse on its own: _on_down only starts a session from IDLE, so
        # a lingering ERROR would block every following dictation (only a double-tap
        # could escape it). Long enough to read, short enough not to lock him out.
        threading.Thread(
            target=self._clear_notice, args=(4.0,), name="fail-notice", daemon=True
        ).start()

    # -- introspection ------------------------------------------------------

    @property
    def last_error(self) -> str:
        return self._last_error

    def toggle_enabled(self) -> bool:
        self.enabled = not self.enabled
        _log.info("dictation %s", "enabled" if self.enabled else "disabled")
        return self.enabled
