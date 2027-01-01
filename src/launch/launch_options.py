"""
launch_options.py — Per-game launch option overrides for VaultPlay

Spec: Notion → Features → Fully Planned → Launch Options.

Storage model
-------------
game_state.launch_options holds a JSON blob containing ONLY the keys that
differ from the STATIC/computed defaults below — never a full snapshot.
NULL = no overrides at all. On read, get_effective_options() computes the
real defaults (some of which are hardware-dependent — GameMode's default
is "ON if installed"), then merges the stored overrides on top.

This module owns three responsibilities:
  1. The option schema + static/computed defaults (OPTION_DEFAULTS,
     resolve_defaults(), get_effective_options())
  2. Hardware/tooling detection used both to compute defaults and to grey
     out / hide options in the UI (gamemode_installed(), etc.)
  3. Turning a resolved options dict into actual launch-command fragments
     (build_command()) — consumed by installer.py at install time and by
     regenerate_launch() when the Cogwheel changes something.

Nothing in here talks to Qt — this is pure data/logic so both
ui/install/cogwheel_menu.py and ui/install/install_dialog.py can share it.
"""

import logging
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import time
from typing import NamedTuple, Optional

import db

log = logging.getLogger(__name__)


# ── Option keys ────────────────────────────────────────────────────────────────
class LaunchSwitch(NamedTuple):
    key: str
    label: str
    variable: str
    value: str
    help: str


# One definition drives the form, defaults, command builder and tooltips.
GRAPHICS_SWITCHES = (
    LaunchSwitch("disable_dxr", "Disable DirectX ray tracing", "VKD3D_CONFIG", "nodxr",
                 "For DirectX 12 games with rendering glitches or crashes when ray tracing is available."),
    LaunchSwitch("disable_dxvk_logs", "Skip DXVK log files", "DXVK_LOG_PATH", "none",
                 "Prevent DXVK from writing separate log files into the game folder."),
)
PROTON_SWITCHES = (
    LaunchSwitch("disable_d3d10", "Disable Direct3D 10", "PROTON_NO_D3D10", "1",
                 "For older games that can fall back to Direct3D 9."),
    LaunchSwitch("xalia", "Enable Xalia gamepad controls", "PROTON_USE_XALIA", "1",
                 "Use gamepad navigation in supported keyboard and mouse interfaces."),
    LaunchSwitch("proton_log", "Write a Proton debug log", "PROTON_LOG", "1",
                 "Save diagnostic output in your home folder. Logs can grow quickly."),
    LaunchSwitch("disable_ntsync", "Disable NTSync", "PROTON_NO_NTSYNC", "1",
                 "Try this if a game freezes when using a runner with NTSync support."),
    LaunchSwitch("disable_nvapi", "Disable NVIDIA NVAPI", "PROTON_DISABLE_NVAPI", "1",
                 "Work around NVIDIA-specific crashes. Features that require NVAPI may stop working."),
    LaunchSwitch("hide_nvidia", "Report NVIDIA as AMD", "PROTON_HIDE_NVIDIA_GPU", "1",
                 "For games that try to use unsupported Windows-only NVIDIA features."),
    LaunchSwitch("dxvk_d3d8", "Use DXVK for Direct3D 8", "PROTON_DXVK_D3D8", "1",
                 "Try DXVK's Direct3D 8 implementation for older games."),
    LaunchSwitch("disable_d3d11", "Disable Direct3D 11", "PROTON_NO_D3D11", "1",
                 "For games that can fall back to Direct3D 9. Games requiring Direct3D 11 may not start."),
    LaunchSwitch("heap_delay", "Delay memory release", "PROTON_HEAP_DELAY_FREE", "1",
                 "Work around crashes caused by games reusing freed memory. May increase memory use."),
    LaunchSwitch("short_gl", "Shorten OpenGL extension list", "PROTON_OLD_GL_STRING", "1",
                 "For older games that crash while reading a long list of OpenGL extensions."),
)
HUD_DETAILS = {
    "frametimes": "Frame times", "compiler": "Shader activity",
    "memory": "VRAM", "devinfo": "GPU and driver",
}


# Static defaults — everything EXCEPT gamemode, which is computed (see
# resolve_defaults()) because its default depends on whether it's installed.
_STATIC_DEFAULTS = {
    **{switch.key: False for switch in GRAPHICS_SWITCHES + PROTON_SWITCHES},
    **{"hud_" + detail: False for detail in HUD_DETAILS},
    "limit_fps":             False,
    "fps_limit":             60,
    "engine_override":       "",
    "dxvk":                  False,
    "vkd3d":                False,
    "dxvk_hud":              False,
    "mangohud":              False,
    "fsr":                   False,
    "fsr_sharpness":         2,
    "disable_sync":          False,
    "audio_latency_fix":     False,
    "audio_latency_ms":      60,
    "nvidia_prime":          False,
    "dri_prime":             False,
    "large_address_aware":   False,
    "use_wined3d":           False,
    "engine_args":           {},
    "env_vars":              "",
    "launch_args":           "",
}

OPTION_KEYS = frozenset(_STATIC_DEFAULTS) | {"gamemode"}

# Mutually-exclusive groups — enforced by the UI (checking one unchecks the
# other), documented here so command-building has a single source of truth
# for "what happens if both somehow ended up ON" (first-listed wins).
RENDERER_GROUP = ("dxvk", "vkd3d")
OVERLAY_GROUP  = ("dxvk_hud", "mangohud")

# Engine argument matrix — flag → set of engines it applies to.
# Mirrors the spec's table (Unreal 4/5, Source/Source 2, CryEngine).
ENGINE_ARG_MATRIX = {
    "-nointro":    {"unreal", "source"},
    "-dx9":        {"unreal", "source", "cryengine"},
    "-dx11":       {"unreal", "cryengine"},
    "-dx12":       {"unreal", "cryengine"},
    "-vulkan":     {"unreal", "source"},
    "-windowed":   {"unreal", "source"},
    "-fullscreen": {"unreal"},
    "-noborder":   {"source"},
    "-gl":         {"source"},
    "-force-d3d11": {"unity"},
    "-force-d3d12": {"unity"},
    "-force-vulkan": {"unity"},
}

ENGINE_GROUPS = (
    ("-dx9", "-dx11", "-dx12", "-vulkan", "-gl"),
    ("-windowed", "-fullscreen"),
    ("-force-d3d11", "-force-d3d12", "-force-vulkan"),
)
ENGINES = {"unreal": "Unreal Engine", "unity": "Unity", "source": "Source", "cryengine": "CryEngine"}

_ENGINE_ALIASES = {
    **{key: key for key in ENGINES}, "unity engine": "unity",
    "unreal engine": "unreal", "unreal 4": "unreal", "unreal 5": "unreal",
    "unreal engine 4": "unreal", "unreal engine 5": "unreal", "ue4": "unreal", "ue5": "unreal",
    "source": "source", "source engine": "source", "source 2": "source",
    "cryengine": "cryengine", "cry engine": "cryengine",
}


def normalize_engine(raw: Optional[str]) -> Optional[str]:
    """Map an IGDB-style free-text engine name to one of our matrix keys, or None."""
    if not raw:
        return None
    key = raw.strip().lower()
    return _ENGINE_ALIASES.get(key)


def engine_args_for(engine: Optional[str]) -> list[str]:
    """Return the ordered list of -flag names applicable to this engine."""
    if not engine:
        return []
    return [flag for flag, engines in ENGINE_ARG_MATRIX.items() if engine in engines]


# ── Hardware / tooling detection ─────────────────────────────────────────────
# Cached briefly (process lifetime is short-lived per dialog open, so a
# simple TTL cache avoids re-shelling-out on every widget rebuild without
# risking a stale answer across app restarts).

_detect_cache: dict = {}
_DETECT_TTL = 60.0


def _cached(key: str, fn):
    entry = _detect_cache.get(key)
    if entry and (time.monotonic() - entry[1]) < _DETECT_TTL:
        return entry[0]
    value = fn()
    _detect_cache[key] = (value, time.monotonic())
    return value


def gamemode_installed() -> bool:
    return _cached("gamemode", lambda: shutil.which("gamemoderun") is not None)


def mangohud_installed() -> bool:
    return _cached("mangohud", lambda: shutil.which("mangohud") is not None)


def _pci_graphics(root=Path("/sys/bus/pci/devices")):
    """Read display controllers even on systems without pciutils."""
    vendors = {"0x10de": "nvidia", "0x1002": "amd", "0x8086": "intel"}
    found = []
    for path in root.glob("*"):
        try:
            if not (path / "class").read_text().strip().startswith("0x03"):
                continue
            code = (path / "vendor").read_text().strip().lower()
            found.append({"vendor": vendors.get(code, "other"), "name": path.name})
        except OSError:
            continue
    return found


def detect_gpus() -> list[dict]:
    """
    Return a list of {'vendor': 'nvidia'|'amd'|'intel'|'other', 'name': str}
    for detected GPUs via lspci or sysfs. Unknown hardware stays selectable.
    """
    def _scan():
        lspci = shutil.which("lspci")
        if not lspci:
            return _pci_graphics()
        try:
            out = subprocess.run([lspci, "-nn"], capture_output=True,
                                 text=True, timeout=5).stdout
        except Exception:
            return _pci_graphics()
        gpus = []
        for line in out.splitlines():
            if not re.search(r"\b(VGA compatible controller|3D controller|Display controller)\b", line):
                continue
            low = line.lower()
            if "nvidia" in low:
                vendor = "nvidia"
            elif re.search(r"\b(?:amd|ati)\b|advanced micro devices", low):
                vendor = "amd"
            elif "intel" in low:
                vendor = "intel"
            else:
                vendor = "other"
            name = line.split(": ", 1)[-1].strip()
            gpus.append({"vendor": vendor, "name": name})
        return gpus or _pci_graphics()
    return _cached("gpus", _scan)


def has_dual_gpu_nvidia() -> bool:
    """True when an Nvidia GPU AND at least one other GPU are both present."""
    gpus = detect_gpus()
    vendors = {g["vendor"] for g in gpus}
    return "nvidia" in vendors and len(gpus) >= 2


def has_dual_gpu_amd_intel() -> bool:
    """True when a discrete AMD GPU AND an Intel integrated GPU are both present."""
    gpus = detect_gpus()
    vendors = {g["vendor"] for g in gpus}
    return "amd" in vendors and "intel" in vendors


def hardware_limits() -> dict:
    """Only return exclusions when the hardware probe provides positive evidence."""
    gpus = detect_gpus()
    if not gpus:
        return {}
    vendors = {gpu["vendor"] for gpu in gpus}
    limits = {}
    if len(gpus) < 2 or not ({"nvidia", "other"} & vendors):
        limits["nvidia_prime"] = "NVIDIA offload requires an NVIDIA GPU and a second GPU."
    if len(gpus) < 2 or ("other" not in vendors and not {"amd", "intel"} <= vendors):
        limits["dri_prime"] = "This preset requires an AMD GPU and Intel graphics."
    if "nvidia" not in vendors and "other" not in vendors:
        for key in ("disable_nvapi", "hide_nvidia"):
            limits[key] = "No NVIDIA GPU was detected."
    return limits


def detect_audio_server() -> str:
    """Return 'pipewire', 'pulseaudio', or 'unknown', via a process scan."""
    def _scan():
        pgrep = shutil.which("pgrep")
        if not pgrep:
            return "unknown"
        try:
            for name, label in (("pipewire", "pipewire"), ("pulseaudio", "pulseaudio")):
                r = subprocess.run([pgrep, "-x", name], capture_output=True,
                                   text=True, timeout=3)
                if r.returncode == 0:
                    return label
        except Exception:
            log.debug("_scan: ignored error", exc_info=True)
        return "unknown"
    return _cached("audio_server", _scan)


# ── Defaults resolution + merge ──────────────────────────────────────────────

def resolve_defaults() -> dict:
    """
    Build the actual default dict for THIS machine, right now — static
    defaults plus the one hardware-computed default (GameMode ON iff
    installed). Never mutate the module-level _STATIC_DEFAULTS.
    """
    defaults = dict(_STATIC_DEFAULTS, engine_args={})
    defaults["gamemode"] = gamemode_installed()
    return defaults


def get_effective_options(game_id: int) -> dict:
    """
    Return the fully-resolved options dict for a game: defaults with the
    game's stored overrides merged on top. Unknown/stale keys in the
    stored JSON (e.g. from a removed option in a future version) are
    silently dropped rather than polluting the effective dict.
    """
    effective = resolve_defaults()
    for key, value in db.get_launch_option_overrides(game_id).items():
        if key in OPTION_KEYS and type(value) is type(effective[key]):
            effective[key] = value
    return effective


def option_overrides(effective: dict) -> dict:
    """Compute the diff for the transaction that saves the launcher."""
    defaults = resolve_defaults()
    overrides = {}
    for key in OPTION_KEYS:
        if key not in effective:
            continue
        value = effective[key]
        default_value = defaults.get(key)
        if key == "engine_args":
            # Only store checked flags — an engine_args dict of all-False
            # is equivalent to "no overrides" for this key.
            checked = {k: v for k, v in (value or {}).items() if v}
            if checked:
                overrides[key] = checked
            continue
        if value != default_value:
            overrides[key] = value
    return overrides


def save_effective_options(game_id: int, effective: dict):
    db.set_launch_option_overrides(game_id, option_overrides(effective))


def reset_to_defaults(game_id: int):
    """Wipe all stored overrides for a game."""
    db.set_launch_option_overrides(game_id, {})


# ── Command construction ─────────────────────────────────────────────────────

def _resolve_mutual_exclusion(options: dict, group: tuple) -> dict:
    """Return a shallow copy of options with at most one of `group` truthy."""
    out = dict(options)
    truthy = [k for k in group if out.get(k)]
    if len(truthy) > 1:
        winner = truthy[0]
        for k in truthy:
            if k != winner:
                out[k] = False
    return out


def build_command(options: dict, *, is_proton: bool, engine: Optional[str] = None) -> dict:
    """Translate saved options to environment, wrapper and argument tokens."""
    if any(options.get(k) for k in ("nvidia_prime", "dri_prime", "disable_nvapi", "hide_nvidia")):
        options = {**options, **dict.fromkeys(hardware_limits(), False)}
    options = _resolve_mutual_exclusion(options, RENDERER_GROUP)
    options = _resolve_mutual_exclusion(options, OVERLAY_GROUP)
    env = {}
    args = []
    wined3d = is_proton and options.get("use_wined3d")

    # Plain Wine can prefer native DLLs if installed. Proton manages these itself.
    if not is_proton:
        if options.get("dxvk"):
            env["WINEDLLOVERRIDES"] = "d3d9,d3d10core,d3d11,dxgi=n,b"
        elif options.get("vkd3d"):
            env["WINEDLLOVERRIDES"] = "d3d12,d3d12core=n,b"
    for switch in GRAPHICS_SWITCHES + (PROTON_SWITCHES if is_proton else ()):
        if options.get(switch.key):
            env[switch.variable] = switch.value

    if options.get("limit_fps"):
        fps = max(1, min(1000, int(options.get("fps_limit", 60))))
        if not wined3d:
            env["DXVK_CONFIG"] = f"dxgi.maxFrameRate = {fps}; d3d9.maxFrameRate = {fps}"
        env["VKD3D_FRAME_RATE"] = str(fps)

    if options.get("dxvk_hud") and not wined3d:
        details = [k for k in HUD_DETAILS if options.get("hud_" + k)]
        env["DXVK_HUD"] = ",".join(["fps", "gpuload", "version", *details])
    if options.get("mangohud") and mangohud_installed():
        env["MANGOHUD"] = "1"

    # ── GameMode ──────────────────────────────────────────────────────────
    wrap_gamemode = bool(options.get("gamemode")) and gamemode_installed()

    # ── FSR ───────────────────────────────────────────────────────────────
    if options.get("fsr"):
        env["WINE_FULLSCREEN_FSR"] = "1"
        sharpness = options.get("fsr_sharpness", 2)
        env["WINE_FULLSCREEN_FSR_STRENGTH"] = str(sharpness)

    # ── Sync ──────────────────────────────────────────────────────────────
    if options.get("disable_sync"):
        env["WINEFSYNC"] = "0"
        env["WINEESYNC"] = "0"
        if is_proton:
            env["PROTON_NO_FSYNC"] = "1"
            env["PROTON_NO_ESYNC"] = "1"

    # ── Audio latency ─────────────────────────────────────────────────────
    if options.get("audio_latency_fix"):
        ms = options.get("audio_latency_ms", 60)
        server = detect_audio_server()
        if server == "pipewire":
            env["PIPEWIRE_LATENCY"] = f"{ms * 48}/48000"  # frames at 48 kHz
        else:
            env["STAGING_AUDIO_LATENCY"] = str(ms)

    # ── GPU selection ─────────────────────────────────────────────────────
    if options.get("nvidia_prime"):
        env["__NV_PRIME_RENDER_OFFLOAD"] = "1"
        env["__GLX_VENDOR_LIBRARY_NAME"] = "nvidia"
    elif options.get("dri_prime"):
        env["DRI_PRIME"] = "1"

    # ── Proton-only ───────────────────────────────────────────────────────
    if is_proton:
        if options.get("large_address_aware"):
            env["PROTON_FORCE_LARGE_ADDRESS_AWARE"] = "1"
        if options.get("use_wined3d"):
            env["PROTON_USE_WINED3D"] = "1"

    # ── Engine args ───────────────────────────────────────────────────────
    engine = normalize_engine(options.get("engine_override")) or normalize_engine(engine)
    engine_args = options.get("engine_args") or {}
    for group in ENGINE_GROUPS:
        engine_args = _resolve_mutual_exclusion(engine_args, group)
    for flag in engine_args_for(engine):  # preserve matrix order
        if engine_args.get(flag):
            args.append(flag)

    # Explicit user settings take precedence over generated options.
    custom_env, custom_args = parse_advanced(options)
    env.update(custom_env)
    args.extend(custom_args)
    return {"env": env, "wrap_gamemode": wrap_gamemode, "args": args}


def parse_advanced(options: dict) -> tuple[dict, list]:
    """Parse once using shell-style quotes, never evaluate expansions."""
    def tokens(key, label):
        text = options.get(key) or ""
        if any(c in text for c in ("\n", "\r", "\x00")):
            raise ValueError(f"{label} must be a single line.")
        try:
            return shlex.split(text)
        except ValueError as exc:
            raise ValueError(f"Check the quotes and escapes in {label}.") from exc

    env = {}
    for token in tokens("env_vars", "Environment Variables"):
        key, sep, value = token.partition("=")
        if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError('Use NAME=value for each environment variable. Quote values containing spaces.')
        env[key] = value
    return env, tokens("launch_args", "Launch Arguments")


def apply_to_launch_cmd(base_cmd: str, options: dict, *, is_proton: bool,
                        engine: Optional[str] = None) -> str:
    """Quote every new token, including arguments that start with a dash."""
    frags = build_command(options, is_proton=is_proton, engine=engine)
    cmd = base_cmd
    if frags["args"]:
        cmd += " " + shlex.join(frags["args"])
    if frags["env"]:
        assignments = shlex.join([f"{k}={v}" for k, v in frags["env"].items()])
        cmd = f"env {assignments} {cmd.lstrip().removeprefix('env ')}"
    if frags["wrap_gamemode"]:
        cmd = f"gamemoderun {cmd}"
    return cmd
