"""Configuration: defaults, TOML overlay, and disk locations.

The app only ever *reads* config.toml. Everything the app writes (glossary, history,
per-app injection stats) lives in the glossary JSONL and SQLite, so a crash can never
mangle the user's settings.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any

# Deliberately NOT under %APPDATA%.
#
# Programs launched from inside a packaged (MSIX) app - the Claude desktop app, for one -
# have their writes to AppData silently redirected into a private per-package copy. So
# Diktate started at login and Diktate started from such a shell each saw a different
# config, vocabulary and history: settings edited in one context never reached the other.
# That produced an app loading 1 vocabulary term from a file holding 19, a rotated API key
# that kept being rejected after it had been fixed, and history that looked empty.
# The home directory is not redirected, so every context shares one copy.
APP_DIR = Path.home() / ".diktate"
LEGACY_APP_DIR = Path(os.environ.get("APPDATA", Path.home())) / "Diktate"
CONFIG_PATH = APP_DIR / "config.toml"
GLOSSARY_PATH = APP_DIR / "glossary.jsonl"
DB_PATH = APP_DIR / "diktate.db"
LOG_DIR = APP_DIR / "logs"
AUDIO_DIR = APP_DIR / "audio"
MODEL_DIR = APP_DIR / "models"


@dataclass
class HotkeyConfig:
    # ctrl+shift: no AltGr clash on Hebrew layouts, and leaves Wispr Flow's ctrl+win free.
    combo: list[str] = field(default_factory=lambda: ["ctrl", "shift"])
    match_side: str = "either"          # either | left | right
    min_hold_ms: int = 250              # ctrl+shift is pressed incidentally all day
    max_utterance_s: int = 120
    cancel_key: str = "esc"
    fix_last_combo: list[str] = field(default_factory=lambda: ["ctrl", "shift", "z"])
    # Tap the combo twice this quickly to latch hands-free mode, so you can talk without
    # holding the keys. Tap again to stop.
    double_tap_ms: int = 450
    # Ignore key presses synthesised by other programs. Turn off only if the combo keys
    # themselves come from a remapping tool (AutoHotkey, PowerToys Keyboard Manager).
    ignore_synthetic_keys: bool = True


@dataclass
class AudioConfig:
    device_index: int | None = None     # None = system default input
    sample_rate: int = 16000
    blocksize: int = 512                # exactly one Silero VAD frame at 16 kHz
    channels: int = 1
    preroll_ms: int = 600               # covers speech that starts before the key registers
    always_on: bool = True              # false: no preroll, mic indicator off when idle
    tail_ms: int = 200                  # keep streaming after release (Soniox finalize rule)


@dataclass
class VadConfig:
    enabled: bool = True
    threshold: float = 0.5
    min_silence_ms: int = 200
    speech_pad_ms: int = 100
    drop_if_no_speech: bool = True


@dataclass
class SonioxConfig:
    api_key_env: str = "SONIOX_API_KEY"
    model: str = "stt-rt-v6"
    url: str = "wss://stt-rt.soniox.com/transcribe-websocket"
    max_context_terms: int = 200
    # Who is speaking and about what, as short key/value pairs ("domain", "people",
    # "topic"...). Soniox reads these as background for the whole session; they are the
    # documented way to tell it the field and the names it should expect. Personal, so
    # it lives in the user's config.toml under [asr.soniox.context], never in defaults.
    context: dict[str, str] = field(default_factory=dict)
    # Generous on purpose. This connection goes through an SSL-inspecting filter, and
    # on the filter's bad evenings a TLS handshake alone was measured at 1.5-4 s. A
    # genuinely dead network fails instantly rather than waiting out the timeout, so
    # patience here costs nothing when truly offline.
    connect_timeout_s: float = 5.0
    finalize_timeout_s: float = 8.0


@dataclass
class GroqConfig:
    api_key_env: str = "GROQ_API_KEY"
    model: str = "whisper-large-v3"     # better Hebrew than turbo; 10s minimum billing either way
    url: str = "https://api.groq.com/openai/v1/audio/transcriptions"
    prompt_token_budget: int = 200      # API hard cap is 224
    timeout_s: float = 30.0


@dataclass
class LocalFwConfig:
    # Measured on this machine (Core Ultra 7 258V, int8, 4.4 s of speech). Whisper pads
    # every clip to 30 s, so these are roughly per-utterance costs regardless of length:
    #   base            2.5 s  - misheard "Kubernetes" as "Cabernet's"
    #   small           6.0 s  - "Kubernets"
    #   medium         10.2 s  - fully correct
    #   large-v3-turbo 13.2 s  - fully correct
    # None of these is interactive. Local is an offline fallback, not a daily driver;
    # `small` is the least-bad compromise. Raise to "medium" if accuracy matters more
    # than the wait.
    model: str = "small"
    compute_type: str = "int8"
    device: str = "cpu"
    # 8 threads beat 4 in every measurement here, contrary to the usual advice about
    # keeping CTranslate2 off Lunar Lake's low-power E-cores.
    cpu_threads: int = 8
    beam_size: int = 1
    preload_on_start: bool = False


@dataclass
class LocalOvConfig:
    model_dir: str = ""                 # set once the OpenVINO export has been produced
    device: str = "GPU"                 # NPU is blocked in code: large-v3-turbo hangs on it


@dataclass
class AsrConfig:
    chain: list[str] = field(default_factory=lambda: ["soniox", "groq", "local_fw"])
    language_hints: list[str] = field(default_factory=lambda: ["en", "he"])
    cooldown_s: int = 120
    soniox: SonioxConfig = field(default_factory=SonioxConfig)
    groq: GroqConfig = field(default_factory=GroqConfig)
    local_fw: LocalFwConfig = field(default_factory=LocalFwConfig)
    local_ov: LocalOvConfig = field(default_factory=LocalOvConfig)


@dataclass
class PostConfig:
    strip_fillers: bool = True
    fillers_en: list[str] = field(default_factory=lambda: ["um", "uh", "erm"])
    # Soniox spells the Hebrew "umm" several ways; "אממ" is the one it uses most.
    fillers_he: list[str] = field(default_factory=lambda: ["אהה", "אמם", "אממ", "אמ", "אה"])
    apply_aliases: bool = True
    min_alias_len: int = 4


@dataclass
class LlmConfig:
    enabled: bool = True
    api_key_env: str = "ANTHROPIC_API_KEY"
    model: str = "claude-haiku-4-5"
    # Cleaning up a sentence needs no reasoning, and newer models think by default when
    # this is left unset - which would add seconds to every dictation. "disabled" is
    # ignored by models that have no thinking mode, so it is safe to leave on.
    thinking: str = "disabled"          # disabled | auto
    effort: str = "low"                 # low | medium | high  (ignored where unsupported)
    max_tokens: int = 1024
    # Measured with haiku-4-5 on real transcripts: p50 ~1.0 s, but with occasional
    # multi-second outliers, so this needs generous headroom. A timeout is not a failure -
    # the raw transcript is inserted instead, and modern engines already punctuate well.
    # The cleanup pass must never be able to lose or delay a dictation indefinitely.
    timeout_ms: int = 3000
    skip_if_chars_lt: int = 40
    skip_apps: list[str] = field(
        default_factory=lambda: [
            "code.exe", "windowsterminal.exe", "cmd.exe", "powershell.exe", "pwsh.exe",
        ]
    )


@dataclass
class InjectConfig:
    strategy: str = "hybrid"            # hybrid | type | paste
    # Dictating twice in a row leaves the caret against the previous full stop, so the
    # next utterance arrives as "...sentence.Next one". "auto" adds the separating space
    # when this insertion continues the previous one in the same app.
    space_between: str = "auto"         # auto | always | never
    continue_window_s: int = 600
    type_threshold: int = 25
    chunk_chars: int = 25
    chunk_delay_ms: int = 2
    paste_settle_ms: int = 60
    clipboard_retries: int = 10
    verify_clipboard: bool = True
    rtl_mark: str = "auto"              # auto | always | never
    force_type: list[str] = field(default_factory=list)
    force_paste: list[str] = field(default_factory=list)


@dataclass
class LearnConfig:
    enabled: bool = True
    fix_window_s: int = 120
    # Longest dictation that can be swapped in place. Long ones are selected a word at a
    # time (see Controller._select_back); past this the correction goes to the clipboard.
    # It was 300 until 29.11.2026, which ruled out most of his corrections.
    max_replace_chars: int = 2000
    promote_at_count: int = 2
    max_weight: float = 5.0
    decay_per_week: float = 0.98


@dataclass
class StorageConfig:
    keep_audio: bool = False            # unlike Wispr Flow, which retained 396 MB of voice
    audio_ttl_days: int = 7
    keep_history_days: int = 365


@dataclass
class UiConfig:
    overlay: bool = True
    overlay_partials: bool = True
    sounds: bool = False


@dataclass
class Config:
    version: int = 1
    log_level: str = "INFO"
    hotkey: HotkeyConfig = field(default_factory=HotkeyConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    vad: VadConfig = field(default_factory=VadConfig)
    asr: AsrConfig = field(default_factory=AsrConfig)
    post: PostConfig = field(default_factory=PostConfig)
    llm: LlmConfig = field(default_factory=LlmConfig)
    inject: InjectConfig = field(default_factory=InjectConfig)
    learn: LearnConfig = field(default_factory=LearnConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    ui: UiConfig = field(default_factory=UiConfig)


def _merge(target: Any, data: dict[str, Any], path: str = "") -> list[str]:
    """Overlay a parsed TOML dict onto a dataclass instance. Returns unknown-key warnings."""
    warnings: list[str] = []
    known = {f.name: f for f in fields(target)}
    for key, value in data.items():
        if key not in known:
            warnings.append(f"unknown config key: {path}{key}")
            continue
        current = getattr(target, key)
        if is_dataclass(current) and isinstance(value, dict):
            warnings.extend(_merge(current, value, f"{path}{key}."))
        else:
            setattr(target, key, value)
    return warnings


def load(path: Path | None = None) -> tuple[Config, list[str]]:
    cfg = Config()
    path = path or CONFIG_PATH
    warnings: list[str] = []
    if path.exists():
        try:
            # utf-8-sig: Windows editors and PowerShell write a BOM, which tomllib rejects
            # at line 1, column 1 - silently dropping every setting back to defaults.
            data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
            warnings = _merge(cfg, data)
        except Exception as exc:
            warnings.append(f"could not read {path}: {exc} - using defaults")
    return cfg, warnings


def _user_env_from_registry(name: str) -> str | None:
    """Read a persistent user environment variable straight from the registry.

    A process only inherits the environment that existed when it started, so a key set
    with `setx` is invisible to anything already running - including this app and any
    terminal opened beforehand. Consulting HKCU\\Environment means a newly added key works
    without hunting for which windows need restarting.
    """
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            value, _ = winreg.QueryValueEx(key, name)
        return str(value)
    except (OSError, ImportError, ValueError):
        return None


def api_key(env_name: str) -> str | None:
    """Resolve an API key, preferring the value persisted by `setx`.

    The registry is checked first on purpose. A terminal keeps whatever environment it
    started with, so correcting a mistyped key with `setx` leaves every already-open shell
    - and anything launched from one - holding the old value. Preferring the persisted
    value means a corrected key takes effect without hunting for stale windows. An
    explicitly exported variable still wins when nothing is stored.
    """
    val = _user_env_from_registry(env_name)
    if not (val and val.strip()):
        val = os.environ.get(env_name)
    if not (val and val.strip()):
        return None
    val = val.strip()
    # setx silently truncates past 1024 characters, which produces a key that looks
    # present but fails to authenticate.
    if len(val) >= 1024:
        from .util import logging as log

        log.get("config").warning(
            "%s is %d chars - setx truncates at 1024, so this key may be incomplete",
            env_name, len(val),
        )
    return val


def ensure_dirs() -> None:
    for d in (APP_DIR, LOG_DIR, MODEL_DIR):
        d.mkdir(parents=True, exist_ok=True)
    _migrate_legacy()


def _migrate_legacy() -> None:
    """One-time carry-over from the old %APPDATA% location.

    Copy-if-missing only: an existing file in the new location is never overwritten, so
    this is inert once the move has happened and safe to run on every start.
    """
    import shutil

    if not LEGACY_APP_DIR.exists() or LEGACY_APP_DIR.resolve() == APP_DIR.resolve():
        return
    for name in ("config.toml", "glossary.jsonl", "diktate.db"):
        src, dst = LEGACY_APP_DIR / name, APP_DIR / name
        if src.exists() and not dst.exists():
            try:
                shutil.copy2(src, dst)
            except OSError:
                pass
