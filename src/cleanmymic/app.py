"""Application logic shared by the console runner and the tray UI: engine lifecycle, toggle, mode, microphone choice.

The UI never talks to the native engine directly. `FilterApp` owns it, keeps the settings in sync, and watches its health
(restarts it when the capture device disappears and comes back, e.g. a Bluetooth headset switched off and on).
"""

from __future__ import annotations

import contextlib
import csv
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import i18n
from .gate import GateRunner, VoicePrint, find_model, make_voiceprint, record_enrolment
from .i18n import t
from .settings import ACTIVE_MODES, Settings, app_dir

log = logging.getLogger("cleanmymic")

TEST_RECORDING_MAX_S = 600.0  # a test recording stops by itself after this long (two 48 kHz files: about 115 MB)
TEST_RECORDING_FILES = ("_raw.wav", "_out.wav", "_events.csv")  # what one test recording writes (and the only files "delete" touches)

SILENT_CHECKS_BEFORE_RESTART = 8  # health checks (about 1 s each) with only silence-flagged packets
SILENT_RESTART_BACKOFF_S = 30.0
IDLE_GRACE_S = 10.0  # no app on CABLE Output for this long before the microphone is released (calls restart streams briefly)


def mode_label(mode: str) -> str:
    return t("mode.rnnoise") if mode == "rnnoise" else "DeepFilterNet3" if mode == "dfn3" else mode

IGNORED_INPUTS = ("cable", "krisp", "steam")  # virtual devices are never a sensible microphone


@dataclass
class Status:
    running: bool = False
    enabled: bool = True
    mode: str = "dfn3"  # engine mode actually set (bypass when disabled)
    input: str = ""
    error: str = ""
    latency_ms: float = 0.0
    underruns: int = 0
    starved: int = 0
    skipped_ms: float = 0.0
    capture_rate: int = 0
    monitor: str = ""  # playback endpoint of the self-monitor, "" when off
    idle: bool = False  # engine stopped on purpose: no app is using CABLE Output, the microphone is free
    gate: str = ""  # speaker gate: "" off, "open", "closed", "recording NN%", "unavailable"
    gate_score: float | None = None
    warnings: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def summary(self) -> str:
        if self.error:
            return t("status.error", error=self.error)
        if self.idle:
            return t("status.idle")
        state = t("status.off") if not self.enabled else t("status.on", mode=mode_label(self.mode))
        return f"{state} | {self.input} {self.capture_rate} Hz | underruns {self.underruns}, starved {self.starved}"


class FilterApp:
    def __init__(self, settings: Settings, core: Any = None, save: bool = True) -> None:
        if core is None:
            import cleanmymic_core as core
        self.core = core
        self.s = settings
        self._save = save
        i18n.set_language(i18n.resolve(settings.language))
        self.engine: Any = None
        self.error = ""
        self._last_packets = -1
        self._stalled_checks = 0
        self._next_retry = 0.0
        self._last_silent, self._silent_checks, self.silent_input = -1, 0, False
        self._next_silent_restart = 0.0
        self._warnings: list[str] = []
        self._warnings_at = -1e9
        self.idle = False
        self._idle_since: float | None = None
        self.gate: GateRunner | None = None
        self.gate_error = ""
        self._embedder: Any = None
        self.enrol_progress: float | None = None  # fraction while recording the voiceprint, None otherwise
        self.enrol_message = ""
        self.enrol_ok = False  # the last recording produced a voiceprint
        self.model_progress: float | None = None  # fraction while the speaker model downloads, None otherwise
        self.model_message = ""
        self._enrol_stop = threading.Event()
        # Opt-in test recording (what the microphone hears, what goes out, what the gate decided): local files only.
        self.rec_started: float | None = None  # monotonic time it began; None when not recording
        self.rec_files: tuple[str, str, str] = ("", "", "")  # raw wav, processed wav, events csv of the current/last recording
        self.rec_message = ""  # last thing worth telling the user (saved / failed / deleted)
        self._rec_deadline = 0.0
        self._rec_csv: Any = None
        self._rec_writer: Any = None
        self._rec_lock = threading.Lock()
        self._rec_stats_tick = 0

    # ---- devices ----------------------------------------------------------------------------
    def input_choices(self) -> list[str]:
        names = []
        for d in self.core.list_devices(True):
            n = d["name"]
            if d.get("error") or any(w in n.lower() for w in IGNORED_INPUTS):
                continue
            names.append(n)
        return names

    def _auto_input(self) -> str:
        choices = self.input_choices()
        for pref in ("zone vibe", "headset", "microphone"):
            for n in choices:
                if pref in n.lower():
                    return n
        return choices[0] if choices else ""

    # ---- lifecycle --------------------------------------------------------------------------
    def effective_mode(self) -> str:
        return self.s.mode if self.s.enabled else "bypass"

    def cable_capture_name(self) -> str:
        """The capture side of the virtual cable ("CABLE Input" -> "CABLE Output"): what call apps open as their microphone."""
        out = self.s.output
        return out.replace("Input", "Output").replace("input", "output") if "input" in out.lower() else "CABLE Output"

    def cable_consumers(self) -> int | None:
        """Apps with an active capture session on the virtual cable; None when that cannot be told."""
        try:
            return int(self.core.capture_active_sessions(self.cable_capture_name()))
        except Exception:  # noqa: BLE001 - old native core, cable missing...: behave as before (always on)
            return None

    def _wants_engine(self) -> bool:
        """False only when it is certain that nobody uses CABLE Output and nothing else (a test, a recording) needs the microphone."""
        if not self.s.release_mic_when_idle or self.s.monitor or self.enrol_progress is not None or self.recording:
            return True
        n = self.cable_consumers()
        return n is None or n > 0

    def start(self, force: bool = False) -> bool:
        """Create and start the engine (unless nobody uses CABLE Output yet: then the microphone stays free and
        `health_check` starts the engine when an app opens it). On failure the error is kept and `health_check` retries."""
        self.stop()
        self._idle_since = None
        if not force and not self._wants_engine():
            self.idle, self.error = True, ""
            log.info("no app is using %s: microphone not opened", self.cable_capture_name())
            return True
        self.idle = False
        name = self.s.input or self._auto_input()
        if not name:
            self.error = t("error.no_mic")
            return False
        try:
            extra = {"monitor": mon} if (mon := self.monitor_device()) else {}
            eng = self.core.PyEngine(input=name, output=self.s.output, target_ms=self.s.target_ms,
                                     mode=self.effective_mode(), period_frames=self.s.render_period_frames,
                                     queue_periods=self.s.render_queue_periods,
                                     atten_db=float(min(max(self.s.atten_db, 0.0), 100.0)), **extra)
            eng.start()
        except Exception as e:  # noqa: BLE001 - surfaced to the UI as a status
            self.error = str(e)
            log.warning("engine start failed: %s", e)
            self.engine = None
            return False
        self.engine = eng
        self.error = ""
        self._last_packets, self._stalled_checks = -1, 0
        self._last_silent, self._silent_checks, self.silent_input = -1, 0, False
        log.info("engine started: input=%r mode=%s", name, self.effective_mode())
        self.start_gate()
        return True

    def stop(self) -> None:
        self._enrol_stop.set()
        self.stop_test_recording()  # before the engine goes: the writer finishes the files only when told to
        self.stop_gate()
        if self.engine is not None:
            try:
                self.engine.stop()
            except Exception as e:  # noqa: BLE001
                log.warning("engine stop failed: %s", e)
            self.engine = None

    def restart(self) -> bool:
        return self.start()

    # ---- user actions -----------------------------------------------------------------------
    def _persist(self) -> None:
        if self._save:
            try:
                self.s.save()
            except OSError as e:
                log.warning("could not save settings: %s", e)

    def set_enabled(self, on: bool) -> None:
        self.s.enabled = bool(on)
        self._persist()
        if self.engine is not None:
            self.engine.set_mode(self.effective_mode())
        log.info("cancellation %s", "ON" if self.s.enabled else "OFF")
        self._rec_event("cancellation", note="ON" if self.s.enabled else "OFF")

    def toggle(self) -> bool:
        self.set_enabled(not self.s.enabled)
        return self.s.enabled

    def set_mode(self, mode: str) -> None:
        if mode not in ACTIVE_MODES:
            raise ValueError(f"mode must be one of {ACTIVE_MODES}")
        self.s.mode = mode
        self._persist()
        if self.engine is not None:
            self.engine.set_mode(self.effective_mode())

    def monitor_device(self) -> str:
        """Playback device name for the self-monitor ("" = off)."""
        m = self.s.monitor.strip()
        if m.lower() == "default":
            try:
                return str(self.core.default_devices().get("playback_default", ""))
            except Exception:  # noqa: BLE001
                return ""
        return m

    def set_language(self, code: str) -> str:
        """Switch the interface language ("" = follow Windows); returns the language now in use."""
        self.s.language = code if code in i18n.LANGUAGES else ""
        self._persist()
        self._warnings_at = -1e9  # cached warnings are in the old language
        return i18n.set_language(i18n.resolve(self.s.language))

    def set_monitor(self, on: bool | str) -> bool:
        """Turn the self-monitor on (True / "default" / a device name) or off; restarts the engine (about a second)."""
        self.s.monitor = "" if on is False or on == "" else ("default" if on is True else str(on))
        self._persist()
        return self.restart()

    def set_input(self, name: str) -> bool:
        self.s.input = name
        self._persist()
        return self.restart()

    # ---- speaker gate -----------------------------------------------------------------------
    def gate_unavailable_reason(self) -> str:
        """"" when the gate can run, otherwise what is missing (optional dependency or model file)."""
        try:
            import onnxruntime  # noqa: F401
        except ImportError:
            return t("gate.reason.onnx")
        if find_model(self.s.speaker_model) is None:
            return t("gate.reason.model")
        return ""

    def model_missing(self) -> bool:
        """The voice filter could run but its model file has not been downloaded yet."""
        try:
            import onnxruntime  # noqa: F401
        except ImportError:
            return False
        return find_model(self.s.speaker_model) is None

    def start_model_download(self) -> bool:
        """Download the speaker model in a helper thread (the caller has already asked the user). False if one is running."""
        if self.model_progress is not None:
            return False
        self.model_progress = 0.0
        self.model_message = ""
        threading.Thread(target=self._model_worker, name="cmm-model", daemon=True).start()
        return True

    def _model_worker(self) -> None:
        from .models import download_speaker_model

        try:
            download_speaker_model(progress=lambda f: setattr(self, "model_progress", f))
            self.model_message = t("model.done")
            log.info("speaker model downloaded")
        except Exception as e:  # noqa: BLE001 - shown to the user
            self.model_message = t("model.failed", error=e)
            log.warning("speaker model download failed: %s", e)
        finally:
            self.model_progress = None
            self.start_gate()

    def has_voiceprint(self) -> bool:
        return VoicePrint.path().exists()

    def _get_embedder(self):
        if self._embedder is None:
            from .speaker import SpeakerEmbedder

            self._embedder = SpeakerEmbedder(find_model(self.s.speaker_model), threads=1)
        return self._embedder

    def start_gate(self) -> bool:
        """(Re)start the gate on the running engine if it is switched on and everything it needs is there."""
        self.stop_gate()
        self.gate_error = ""  # only what went wrong while starting; "can't run" reasons are worked out live by gate_problem()
        if not self.s.gate or self.engine is None or self.enrol_progress is not None:
            return False
        if self.gate_unavailable_reason():
            return False
        vp = VoicePrint.load()
        if vp is None:
            return False
        try:
            runner = GateRunner(self.engine, self._get_embedder(), vp)
            runner.start()
        except Exception as e:  # noqa: BLE001 - the gate is optional: the call goes on without it
            self.gate_error = str(e)
            log.warning("speaker gate not started: %s", e)
            return False
        self.gate = runner
        if self.recording:
            runner.on_hop = self._rec_hop
        # The thresholds in use (an older voiceprint is capped by the runner), not the ones stored in the voiceprint.
        log.info("speaker gate on (thresholds close %.2f / open %.2f)", runner.p.close_thr, runner.p.open_thr)
        self._rec_event("gate_on", note=f"close {runner.p.close_thr:.2f} open {runner.p.open_thr:.2f}")
        return True

    def gate_problem(self) -> str:
        """Why the gate is switched on but not running (translated), "" if there is no problem."""
        if self.gate is not None or not self.s.gate or self.enrol_progress is not None:
            return ""
        if reason := self.gate_unavailable_reason():
            return reason
        if not self.has_voiceprint():
            return t("gate.reason.voiceprint")
        return self.gate_error

    def stop_gate(self) -> None:
        if self.gate is not None:
            self.gate.stop()
            self.gate = None

    def set_gate(self, on: bool) -> bool:
        self.s.gate = bool(on)
        self._persist()
        return self.start_gate() if on else (self.stop_gate() or True)

    def delete_voiceprint(self) -> bool:
        self.stop_gate()
        ok = VoicePrint.delete()
        self.enrol_message = t("enrol.deleted") if ok else t("enrol.none")
        return ok

    def start_enrolment(self) -> bool:
        """Record the user's voice in a helper thread (about 30 s of speech) and store the voiceprint. False if it cannot start."""
        if self.enrol_progress is not None:
            return False
        if reason := self.gate_unavailable_reason():
            self.enrol_message = t("enrol.cannot", reason=reason)
            return False
        if self.engine is None and self.idle:
            self.start(force=True)  # recording the voiceprint needs the microphone even when no call app is open
        if self.engine is None:
            self.enrol_message = t("enrol.no_mic")
            return False
        self._enrol_stop.clear()
        self.enrol_ok = False
        self.enrol_progress = 0.0
        threading.Thread(target=self._enrol_worker, name="cmm-enrol", daemon=True).start()
        return True

    def cancel_enrolment(self) -> None:
        self._enrol_stop.set()

    def _enrol_worker(self) -> None:
        try:
            self.stop_gate()  # the analysis ring has one reader
            audio = record_enrolment(self.engine, progress=lambda f: setattr(self, "enrol_progress", f), stop=self._enrol_stop)
            if self._enrol_stop.is_set():
                self.enrol_message = t("enrol.cancelled")
                return
            vp = make_voiceprint(audio, self._get_embedder())
            vp.save()
            self.enrol_ok = True
            self.s.gate = True
            self._persist()
            self.enrol_message = t("enrol.done", seconds=f"{vp.seconds:.0f}")
            log.info("voiceprint saved: %.0f s of speech, thresholds close %.2f / open %.2f", vp.seconds, vp.close_thr, vp.open_thr)
        except Exception as e:  # noqa: BLE001 - shown to the user, not fatal
            self.enrol_message = t("enrol.failed", error=e)
            log.warning("enrolment failed: %s", e)
        finally:
            self.enrol_progress = None
            self.start_gate()

    # ---- test recording ---------------------------------------------------------------------
    # Opt-in, local only: the engine's tap writes the raw microphone and the processed output as two 48 kHz WAV files, and this
    # class writes a CSV beside them with what the gate decided, so a real situation can be replayed and the filter tuned on it.
    @property
    def recording(self) -> bool:
        return self.rec_started is not None

    def recordings_dir(self) -> Path:
        return app_dir() / "recordings"

    def recording_elapsed(self) -> float:
        return 0.0 if self.rec_started is None else max(0.0, time.monotonic() - self.rec_started)

    def list_recordings(self) -> list[Path]:
        d = self.recordings_dir()
        return sorted(p for p in d.glob("tap_*") if p.name.endswith(TEST_RECORDING_FILES)) if d.is_dir() else []

    def delete_recordings(self) -> int:
        """Delete the files of earlier test recordings (only the ones this feature wrote); returns how many."""
        if self.recording:
            return 0
        n = 0
        for p in self.list_recordings():
            with contextlib.suppress(OSError):
                p.unlink()
                n += 1
        self.rec_message = t("rec.deleted", count=n)
        log.info("test recordings deleted: %d files", n)
        return n

    def start_test_recording(self, max_seconds: float = TEST_RECORDING_MAX_S) -> bool:
        """Start recording the microphone (raw and processed) and the gate's decisions. False if it cannot start."""
        if self.recording:
            return False
        if self.engine is None and self.idle:
            self.start(force=True)  # the microphone is free while no call app is open: a test needs it anyway
        if self.engine is None:
            self.rec_message = t("rec.no_mic")
            return False
        try:
            d = self.recordings_dir()
            raw, out = self.engine.tap_start(str(d), float(max_seconds))
            events = raw.replace("_raw.wav", "_events.csv")
            f = open(events, "w", encoding="utf-8", newline="")  # noqa: SIM115 - closed in stop_test_recording
        except Exception as e:  # noqa: BLE001 - shown to the user, not fatal
            self.rec_message = t("rec.failed", error=e)
            log.warning("test recording failed to start: %s", e)
            with contextlib.suppress(Exception):
                self.engine.tap_stop()
            return False
        with self._rec_lock:
            self._rec_csv, self._rec_writer = f, csv.writer(f)
            self._rec_writer.writerow(["t_s", "kind", "score", "level_db", "window_db", "closed", "gain", "note"])
            self.rec_files = (raw, out, events)
            self.rec_started = time.monotonic()
            self._rec_deadline = self.rec_started + max_seconds + 1.0
            self._rec_stats_tick = 0
        self._rec_event("start", note=f"mode {self.effective_mode()} cancellation {'ON' if self.s.enabled else 'OFF'} "
                                      f"input {self.s.input or '(auto)'}")
        if self.gate is not None:
            self.gate.on_hop = self._rec_hop
            self._rec_event("gate_on", note=f"close {self.gate.p.close_thr:.2f} open {self.gate.p.open_thr:.2f}")
        log.info("test recording started (max %.0f s): %s", max_seconds, raw)
        return True

    def stop_test_recording(self) -> tuple[str, str, str] | None:
        """Finish the files; returns their paths (raw, processed, events) or None if nothing was being recorded."""
        with self._rec_lock:
            if self.rec_started is None:
                return None
            seconds = time.monotonic() - self.rec_started
            self.rec_started = None
            f, self._rec_csv, self._rec_writer = self._rec_csv, None, None
        if self.gate is not None:
            self.gate.on_hop = None
        if self.engine is not None:
            with contextlib.suppress(Exception):
                self.engine.tap_stop()
        if f is not None:
            with contextlib.suppress(OSError):
                f.close()
        self.rec_message = t("rec.saved", folder=str(self.recordings_dir()))
        log.info("test recording finished after %.0f s: %s", seconds, self.rec_files[0])
        return self.rec_files

    def _rec_event(self, kind: str, score: float | None = None, level: float | None = None, window: float | None = None,
                   closed: bool | None = None, gain: float | None = None, note: str = "") -> None:
        """One row in the events file (no-op when not recording); safe to call from any thread."""
        with self._rec_lock:
            if self._rec_writer is None or self.rec_started is None:
                return

            def num(v: float | None, fmt: str) -> str:
                return "" if v is None else format(v, fmt)

            with contextlib.suppress(OSError, ValueError):
                self._rec_writer.writerow([f"{time.monotonic() - self.rec_started:.3f}", kind, num(score, ".3f"),
                                           num(level, ".1f"), num(window, ".1f"),
                                           "" if closed is None else int(closed), num(gain, ".3f"), note])

    def _rec_hop(self, score: float | None, level: float | None, window: float | None, closed: bool, gain: float) -> None:
        self._rec_event("hop", score, level, window, closed, gain)

    # ---- monitoring -------------------------------------------------------------------------
    def device_warnings(self, now: float | None = None, max_age: float = 15.0) -> list[str]:
        """Configuration problems worth telling the user about (cached, refreshed every `max_age` seconds)."""
        now = time.monotonic() if now is None else now
        if now - self._warnings_at < max_age:
            return self._warnings
        self._warnings_at = now
        out: list[str] = []
        try:
            d = self.core.default_devices()
        except Exception:  # noqa: BLE001
            d = {}
        for key, msg in (("playback_default", "warn.cable_playback"), ("playback_communications", "warn.cable_comms")):
            if "cable input" in str(d.get(key, "")).lower():
                out.append(t(msg))
        self._warnings = out
        return out

    def status(self) -> Status:
        st = Status(running=self.engine is not None, idle=self.idle, enabled=self.s.enabled, mode=self.s.mode,
                    input=self.s.input or "(auto)", error=self.error, warnings=list(self.device_warnings()))
        if self.silent_input:
            st.warnings.append(t("warn.silence"))
        if self.enrol_progress is not None:
            st.gate = f"recording {100 * self.enrol_progress:.0f}%"
        elif self.gate is not None:
            st.gate = "closed" if self.gate.closed else "open"
            st.gate_score = self.gate.score
            if self.gate.error:
                st.warnings.append(t("warn.gate_stopped", error=self.gate.error))
        elif problem := self.gate_problem():
            st.gate = "unavailable"
            st.warnings.append(t("warn.gate_off", reason=problem))
        if self.engine is not None:
            try:
                d = self.engine.stats()
                st.input = d.get("capture_endpoint", st.input)
                st.capture_rate = int(d.get("capture_rate", 0))
                st.latency_ms = float(d.get("internal_latency_ms", 0.0))
                st.underruns = int(d.get("underruns", 0))
                st.starved = int(d.get("render_starved", 0))
                st.skipped_ms = float(d.get("starve_skipped_ms", 0.0))
                st.extra = d
                st.monitor = str(d.get("monitor_endpoint", ""))
                if d.get("monitor_error"):
                    st.warnings.append(t("warn.monitor_off", error=d["monitor_error"]))
            except Exception as e:  # noqa: BLE001
                st.error = str(e)
        return st

    def health_check(self, now: float | None = None) -> None:
        """Call about once a second: restarts the engine if the microphone stopped delivering (or never started)."""
        now = time.monotonic() if now is None else now
        if self.recording and now >= self._rec_deadline:
            self.stop_test_recording()  # the engine's writer already stopped at the time limit; this closes the events file
        if self.engine is None:
            if self.idle:
                if self._wants_engine():
                    log.info("an app is using %s: starting the microphone", self.cable_capture_name())
                    self.start(force=True)
                return
            if now >= self._next_retry:
                self._next_retry = now + 3.0
                if self.start():
                    log.info("engine (re)started after a failure")
            return
        if self._wants_engine():
            self._idle_since = None
        elif self._idle_since is None:
            self._idle_since = now
        elif now - self._idle_since >= IDLE_GRACE_S:
            log.info("no app has used %s for %.0f s: releasing the microphone", self.cable_capture_name(), IDLE_GRACE_S)
            self.stop()
            self.idle, self._idle_since = True, None
            return
        try:
            st = self.engine.stats()
            packets = int(st.get("capture_packets", 0))
            silent = int(st.get("capture_silent_packets", 0))
        except Exception as e:  # noqa: BLE001
            self.error = str(e)
            return
        if packets == self._last_packets:
            self._stalled_checks += 1
        else:
            self._stalled_checks = 0
        # Packets keep arriving but every one is flagged silent: the device was taken over or muted (seen in a real call:
        # the Bluetooth headset microphone switched to another app and the output stayed at digital zero for minutes).
        new_packets, new_silent = packets - self._last_packets, silent - self._last_silent
        if self._last_packets >= 0 and new_packets > 0 and new_silent >= new_packets:
            self._silent_checks += 1
        elif new_packets > 0:
            self._silent_checks = 0
            self.silent_input = False
        self._last_packets, self._last_silent = packets, silent
        if self.recording:
            self._rec_stats_tick += 1
            if self._rec_stats_tick % 5 == 0:  # every ~5 s: lets a stall or a burst of underruns be lined up with the audio
                self._rec_event("stats", note=f"packets={packets} silent={silent} underruns={st.get('underruns', 0)} "
                                              f"starved={st.get('render_starved', 0)} skipped_ms={st.get('starve_skipped_ms', 0.0):.0f} "
                                              f"capture_gap_max_ms={st.get('capture_gap_max_ms', 0.0):.0f}")
        if self._stalled_checks >= 3:
            log.warning("capture stalled for %d checks: restarting the engine", self._stalled_checks)
            self.error = t("error.stalled")
            self.stop()
            self._next_retry = now  # try immediately
        elif self._silent_checks >= SILENT_CHECKS_BEFORE_RESTART:
            self.silent_input = True
            if now >= self._next_silent_restart:
                # Reopening the capture stream often cures it; if the mic is really muted this repeats at most every 30 s.
                self._next_silent_restart = now + SILENT_RESTART_BACKOFF_S
                log.warning("microphone delivering only silence for %d s: reopening it", self._silent_checks)
                self.start()
                self.silent_input = True  # start() cleared it: keep warning until real audio arrives
