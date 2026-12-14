"""Where Assetto Corsa, Automobilista 1, and bundled tools live.

All runtime tools and template game data resolve strictly from the ``dist``
bundle layout — never from hardcoded machine-local paths:

  <dist>/
      ac2ams1.exe
      tools/blender/blender.exe
      tools/blender_scripts/blender_stage.py
      tools/texconv/texconv.exe
      tools/rfactortools/rfactorcrypt.exe
      data/ac/system/data/surfaces.ini
      data/ams1/GameData/Locations/terrain.tdf
      data/ams1/GameData/Locations/sky/SRPL_SKY3_*.GMT
      work/
      out/

- Running from ``dist`` (frozen ``ac2ams1.exe`` or directly inside a ``dist``
  folder): always uses dist-local paths next to the executable.
- Running from Python directly in the source tree: requires ``build_dist.py``
  to be run first and loads all tools and template data from
  ``<script_path>/dist/``.
"""
import configparser
import math
import os
import re
import sys

INI_NAME = "ac2ams1.ini"
DEFAULT_TEXTURE_SCALE = 1.0
DEFAULT_TEXTURE_SCALE_MIN_SIZE = 1024
DEFAULT_ROAD_SMOOTHNESS = 0.5
DEFAULT_USE_DEFAULT_ROAD_BUMP_AMP = "half"
VALID_USE_DEFAULT_ROAD_BUMP_AMP = ("true", "half", "false")
DEFAULT_MESH_COARSENING = 0.0
DEFAULT_TRACK_SHADOWS = "baked"
VALID_TRACK_SHADOWS = ("baked", "off", "full")
DEFAULT_TRACK_TIME = "08:00"
DEFAULT_TRACK_LATITUDE = 50.44  # Circuit de Spa-Francorchamps latitude (50.44 deg N)
DEFAULT_AIW_NARROW_MODE = "auto"
VALID_AIW_NARROW_MODES = ("auto", "on", "off")
DEFAULT_TRACK_AI_RANGE = 0.1
MAX_TRACK_AI_RANGE = 0.95
DEFAULT_TRACK_SPLIT_DISTANCE_KM = "auto"
MIN_TRACK_SPLIT_DISTANCE_KM = 0.25
DEFAULT_TRACK_SPLIT_CROP_DISTANCE_M = 400.0
MIN_TRACK_SPLIT_CROP_DISTANCE_M = 50.0
DEFAULT_TRACK_SPLIT_OUTPUT_PARTS = "all"


def validate_track_split_distance_km(value):
    """Validate track_split_distance_km: 'auto', 0 (disabled), or >= 0.25 km."""
    if isinstance(value, bool):
        raise ValueError(
            "track_split_distance_km must be 'auto', 0 (disabled), or >= %.2f km, got %r"
            % (MIN_TRACK_SPLIT_DISTANCE_KM, value)
        )
    if isinstance(value, str) and value.strip().lower() == "auto":
        return "auto"
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "track_split_distance_km must be 'auto', 0 (disabled), or a number >= %.2f km, got %r"
            % (MIN_TRACK_SPLIT_DISTANCE_KM, value)
        ) from exc
    if not math.isfinite(num) or num < 0.0 or (0.0 < num < MIN_TRACK_SPLIT_DISTANCE_KM):
        raise ValueError(
            "track_split_distance_km must be 'auto', 0 (disabled), or >= %.2f km, got %r"
            % (MIN_TRACK_SPLIT_DISTANCE_KM, value)
        )
    return 0.0 if num == 0.0 else num


validate_track_split_distance = validate_track_split_distance_km


def validate_track_split_crop_distance_m(value):
    """Validate track_split_crop_distance_m: lateral corridor radius >= 50 m."""
    if isinstance(value, bool):
        raise ValueError(
            "track_split_crop_distance_m must be >= %.0f m, got %r"
            % (MIN_TRACK_SPLIT_CROP_DISTANCE_M, value)
        )
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "track_split_crop_distance_m must be a number >= %.0f m, got %r"
            % (MIN_TRACK_SPLIT_CROP_DISTANCE_M, value)
        ) from exc
    if not math.isfinite(num) or num < MIN_TRACK_SPLIT_CROP_DISTANCE_M:
        raise ValueError(
            "track_split_crop_distance_m must be >= %.0f m, got %r"
            % (MIN_TRACK_SPLIT_CROP_DISTANCE_M, value)
        )
    return num


def validate_track_split_output_parts(value):
    """Validate track_split_output_parts: 'all', a part number, or an inclusive range."""
    if isinstance(value, bool):
        raise ValueError(
            "track_split_output_parts must be 'all', a positive part number, or a range such as '2-5', got %r"
            % value
        )
    if isinstance(value, int):
        if value < 1:
            raise ValueError(
                "track_split_output_parts must be 'all', a positive part number, or a range such as '2-5', got %r"
                % value
            )
        return str(value)
    if not isinstance(value, str):
        raise ValueError(
            "track_split_output_parts must be 'all', a positive part number, or a range such as '2-5', got %r"
            % value
        )
    raw = value.strip()
    if raw.lower() == "all":
        return "all"
    if raw.isdigit():
        part = int(raw)
        if part < 1:
            raise ValueError(
                "track_split_output_parts must be 'all', a positive part number, or a range such as '2-5', got %r"
                % value
            )
        return str(part)
    match = re.fullmatch(r"(\d+)\s*-\s*(\d+)", raw)
    if not match:
        raise ValueError(
            "track_split_output_parts must be 'all', a positive part number, or a range such as '2-5', got %r"
            % value
        )
    start = int(match.group(1))
    end = int(match.group(2))
    if start < 1 or end < 1 or start > end:
        raise ValueError(
            "track_split_output_parts must be 'all', a positive part number, or a valid ascending range such as '2-5', got %r"
            % value
        )
    if start == end:
        return str(start)
    return "%d-%d" % (start, end)


def resolve_track_split_output_parts(value, total_parts):
    """Resolve a validated output-part setting to 1-based part numbers."""
    canonical = validate_track_split_output_parts(value)
    total = int(total_parts)
    if total < 1:
        raise ValueError("cannot resolve track_split_output_parts: track produced no split parts")
    if canonical == "all":
        return list(range(1, total + 1))
    if "-" not in canonical:
        part = int(canonical)
        if part > total:
            raise ValueError(
                "track_split_output_parts=%s requests a part outside the generated range 1-%d"
                % (canonical, total)
            )
        return [part]
    start_text, end_text = canonical.split("-", 1)
    start = int(start_text)
    end = int(end_text)
    if start > total or end > total:
        raise ValueError(
            "track_split_output_parts=%s requests parts outside the generated range 1-%d"
            % (canonical, total)
        )
    return list(range(start, end + 1))


DEFAULT_SURFACE_ALBEDO = 115.0
DEFAULT_CUTOUT_ALBEDO = 115.0
DEFAULT_GROUND_ALBEDO = 115.0
DEFAULT_TRACK_BRIGHTNESS = 0.0
DEFAULT_ROAD_BRIGHTNESS = 1.0
DEFAULT_PRESERVE_ROAD_BRIGHTNESS = True
DEFAULT_TREE_BRIGHTNESS = 1.0
DEFAULT_GRASS_BRIGHTNESS = 1.0
DEFAULT_GRASS_CARD_MAX_HEIGHT = 1.0
DEFAULT_ROAD_ALBEDO = 0.0
DEFAULT_TREE_ALBEDO = 0.0
DEFAULT_GRASS_ALBEDO = 0.0

# Canonical [track] defaults in ac2ams1.ini order.
TRACK_CONFIG_DEFAULTS = {
    "texture_scale": DEFAULT_TEXTURE_SCALE,
    "texture_scale_min_size": DEFAULT_TEXTURE_SCALE_MIN_SIZE,
    "road_smoothness": DEFAULT_ROAD_SMOOTHNESS,
    "use_default_road_bump_amp": DEFAULT_USE_DEFAULT_ROAD_BUMP_AMP,
    "mesh_coarsening": DEFAULT_MESH_COARSENING,
    "track_shadows": DEFAULT_TRACK_SHADOWS,
    "track_time": DEFAULT_TRACK_TIME,
    "track_brightness": DEFAULT_TRACK_BRIGHTNESS,
    "aiw_narrow_mode": DEFAULT_AIW_NARROW_MODE,
    "track_ai_range": DEFAULT_TRACK_AI_RANGE,
    "road_brightness": DEFAULT_ROAD_BRIGHTNESS,
    "preserve_road_brightness": DEFAULT_PRESERVE_ROAD_BRIGHTNESS,
    "tree_brightness": DEFAULT_TREE_BRIGHTNESS,
    "grass_brightness": DEFAULT_GRASS_BRIGHTNESS,
    "grass_card_max_height": DEFAULT_GRASS_CARD_MAX_HEIGHT,
    "surface_albedo": DEFAULT_SURFACE_ALBEDO,
    "cutout_albedo": DEFAULT_CUTOUT_ALBEDO,
    "ground_albedo": DEFAULT_GROUND_ALBEDO,
    "road_albedo": DEFAULT_ROAD_ALBEDO,
    "tree_albedo": DEFAULT_TREE_ALBEDO,
    "grass_albedo": DEFAULT_GRASS_ALBEDO,
    "track_split_distance_km": DEFAULT_TRACK_SPLIT_DISTANCE_KM,
    "track_split_crop_distance_m": DEFAULT_TRACK_SPLIT_CROP_DISTANCE_M,
    "track_split_output_parts": DEFAULT_TRACK_SPLIT_OUTPUT_PARTS,
}


def format_ini_value(value):
    """Format a Python config value cleanly for ac2ams1.ini output."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value)) if abs(value) >= 10.0 or value == 0.0 else "%.1f" % value
        return "%g" % value
    return str(value)


def write_effective_config(path, values):
    """Write the effective [track] settings to ``path`` as an INI file."""
    lines = [
        "# Effective ac2ams1.ini settings applied to this track conversion.",
        "[track]",
    ]
    for key, default_val in TRACK_CONFIG_DEFAULTS.items():
        val = values.get(key, default_val)
        lines.append("%s=%s" % (key, format_ini_value(val)))
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path


def validate_tree_brightness(value):
    """Validate tree_brightness multiplier in [0.1, 3.0] and return float."""
    if isinstance(value, bool):
        raise ValueError("tree_brightness must be between 0.1 and 3.0, got %r" % (value,))
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("tree_brightness must be a number, got %r" % (value,)) from exc
    if not math.isfinite(num) or not (0.1 <= num <= 3.0):
        raise ValueError("tree_brightness must be between 0.1 and 3.0, got %r" % (value,))
    return num


def validate_grass_brightness(value):
    """Validate grass_brightness multiplier in [0.1, 3.0] and return float."""
    if isinstance(value, bool):
        raise ValueError("grass_brightness must be between 0.1 and 3.0, got %r" % (value,))
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("grass_brightness must be a number, got %r" % (value,)) from exc
    if not math.isfinite(num) or not (0.1 <= num <= 3.0):
        raise ValueError("grass_brightness must be between 0.1 and 3.0, got %r" % (value,))
    return num


def validate_grass_card_max_height(value):
    """Validate grass_card_max_height in metres and return float."""
    if isinstance(value, bool):
        raise ValueError("grass_card_max_height must be >= 0 metres, got %r" % (value,))
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("grass_card_max_height must be a number, got %r" % (value,)) from exc
    if not math.isfinite(num) or num < 0.0:
        raise ValueError("grass_card_max_height must be >= 0 metres, got %r" % (value,))
    return num


def validate_tree_albedo(value):
    """Validate tree_albedo cap in [0.0, 255.0] (0 disables) and return float."""
    if isinstance(value, bool):
        raise ValueError("tree_albedo must be between 0 and 255, got %r" % (value,))
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("tree_albedo must be a number, got %r" % (value,)) from exc
    if not math.isfinite(num) or not (0.0 <= num <= 255.0):
        raise ValueError("tree_albedo must be between 0 and 255, got %r" % (value,))
    return num


def validate_grass_albedo(value):
    """Validate grass_albedo cap in [0.0, 255.0] (0 disables) and return float."""
    if isinstance(value, bool):
        raise ValueError("grass_albedo must be between 0 and 255, got %r" % (value,))
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("grass_albedo must be a number, got %r" % (value,)) from exc
    if not math.isfinite(num) or not (0.0 <= num <= 255.0):
        raise ValueError("grass_albedo must be between 0 and 255, got %r" % (value,))
    return num


def validate_track_brightness(brightness):
    """Validate normalized track_brightness in [-1.0, 1.0] and return float."""
    if isinstance(brightness, bool):
        raise ValueError(
            "track_brightness must be between -1.0 and 1.0, got %r"
            % (brightness,)
        )
    try:
        num = float(brightness)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "track_brightness must be a number, got %r" % (brightness,)
        ) from exc
    if not math.isfinite(num) or not (-1.0 <= num <= 1.0):
        raise ValueError(
            "track_brightness must be between -1.0 and 1.0, got %r"
            % (brightness,)
        )
    return num


def validate_road_brightness(value):
    """Validate tarmac road_brightness multiplier in [0.1, 10.0] and return float."""
    if isinstance(value, bool):
        raise ValueError("road_brightness must be between 0.1 and 10.0, got %r" % (value,))
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("road_brightness must be a number, got %r" % (value,)) from exc
    if not math.isfinite(num) or not (0.1 <= num <= 10.0):
        raise ValueError("road_brightness must be between 0.1 and 10.0, got %r" % (value,))
    return num


def validate_road_albedo(value):
    """Validate tarmac road_albedo floor in [0.0, 255.0] (0 disables) and return float."""
    if isinstance(value, bool):
        raise ValueError("road_albedo must be between 0 and 255, got %r" % (value,))
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("road_albedo must be a number, got %r" % (value,)) from exc
    if not math.isfinite(num) or not (0.0 <= num <= 255.0):
        raise ValueError("road_albedo must be between 0 and 255, got %r" % (value,))
    return num


def validate_albedo(value, name="albedo"):
    """Validate sRGB albedo cap in [1.0, 255.0] and return float."""
    if isinstance(value, bool):
        raise ValueError("%s must be between 1 and 255, got %r" % (name, value))
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("%s must be a number, got %r" % (name, value)) from exc
    if not math.isfinite(num) or not (1.0 <= num <= 255.0):
        raise ValueError("%s must be between 1 and 255, got %r" % (name, value))
    return num


def validate_aiw_narrow_mode(mode):
    """Validate aiw_narrow_mode ('auto', 'on', or 'off')."""
    val = str(mode).strip().lower()
    if val not in VALID_AIW_NARROW_MODES:
        raise ValueError(
            "aiw_narrow_mode must be one of %s, got %r"
            % (", ".join(VALID_AIW_NARROW_MODES), mode)
        )
    return val


def validate_track_ai_range(value):
    """Validate track_ai_range in [0.0, 0.95] for AIW AIRange."""
    if isinstance(value, bool):
        raise ValueError(
            "track_ai_range must be between 0.0 and %.2f, got %r"
            % (MAX_TRACK_AI_RANGE, value)
        )
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("track_ai_range must be a number, got %r" % (value,)) from exc
    if not math.isfinite(num) or not (0.0 <= num <= MAX_TRACK_AI_RANGE):
        raise ValueError(
            "track_ai_range must be between 0.0 and %.2f, got %r"
            % (MAX_TRACK_AI_RANGE, value)
        )
    return num


def validate_track_shadows(mode):
    """Validate track_shadows mode ('baked', 'off', or 'full')."""
    val = str(mode).strip().lower()
    if val not in VALID_TRACK_SHADOWS:
        raise ValueError(
            "track_shadows must be one of %s, got %r"
            % (", ".join(VALID_TRACK_SHADOWS), mode)
        )
    return val


def validate_track_time(value):
    """Validate track_time in ``HH:MM`` 24-hour format (e.g. ``08:00``, ``15:30``)."""
    raw = str(value).strip()
    m = re.match(r"^(\d{1,2}):(\d{2})$", raw)
    if not m:
        raise ValueError(
            "track_time must be in HH:MM format (e.g. 08:00), got %r" % (value,)
        )
    hour, minute = int(m.group(1)), int(m.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(
            "track_time hour must be 00..23 and minute 00..59, got %r" % (value,)
        )
    return "%02d:%02d" % (hour, minute)


def parse_bool_option(raw, name):
    """Parse an INI boolean (true/false, 1/0, yes/no, on/off)."""
    low = str(raw).strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    raise ValueError("%s must be a boolean (true/false), got %r" % (name, raw))


def validate_use_default_road_bump_amp(value, name="use_default_road_bump_amp"):
    """Validate use_default_road_bump_amp ('true', 'half', or 'false')."""
    if isinstance(value, bool):
        return "true" if value else "false"
    low = str(value).strip().lower()
    if low in ("1", "true", "yes", "on"):
        return "true"
    if low == "half":
        return "half"
    if low in ("0", "false", "no", "off"):
        return "false"
    raise ValueError(
        "%s must be one of %s, got %r"
        % (name, ", ".join(VALID_USE_DEFAULT_ROAD_BUMP_AMP), value)
    )


def validate_mesh_coarsening(coarsening):
    """Validate normalized mesh_coarsening in [0.0, 1.0] and return float."""
    value = float(coarsening)
    if not math.isfinite(value) or not (0.0 <= value <= 1.0):
        raise ValueError(
            "mesh_coarsening must be between 0.0 and 1.0, got %r" % (coarsening,)
        )
    return value


def road_smoothness_to_sigma(smoothness):
    """Map normalized road_smoothness in [0.0, 1.0] uniformly to sigma in [0.0, 8.0] m.

      0.0 -> 0.0m (disabled)
      0.5 -> 4.0m (default)
      1.0 -> 8.0m (max)
    """
    value = float(smoothness)
    if not math.isfinite(value) or not (0.0 <= value <= 1.0):
        raise ValueError(
            "road_smoothness must be between 0.0 and 1.0, got %r" % (smoothness,)
        )
    if value == 0.0:
        return 0.0
    return round(value * 8.0, 6)


def app_dir():
    """Directory containing the running EXE (frozen) or repository scripts."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _steam_default():
    pf = os.environ.get("ProgramFiles(x86)") or os.environ.get("ProgramFiles") or ""
    return os.path.join(pf, "Steam") if pf else ""


def steam_root():
    """Steam's own folder: from the Windows registry, else ProgramFiles\\Steam."""
    default = _steam_default()
    try:
        import winreg
    except ImportError:
        return default
    keys = (
        (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
    )
    for hive, key, value in keys:
        try:
            with winreg.OpenKey(hive, key) as k:
                path = winreg.QueryValueEx(k, value)[0]
        except OSError:
            continue
        if path and os.path.isdir(path):
            # Steam stores it lower case; realpath gives the folder's own case.
            return os.path.realpath(path)
    return default


def libraries():
    """Every Steam library folder, Steam's own first."""
    root = steam_root()
    out = [root] if root else []
    default = _steam_default()
    if default and os.path.normcase(default) not in (os.path.normcase(p) for p in out):
        out.append(default)
    if not root:
        return out
    vdf = os.path.join(root, "steamapps", "libraryfolders.vdf")
    try:
        with open(vdf, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return out
    for path in re.findall(r'"path"\s+"([^"]+)"', text):
        path = os.path.normpath(path.replace("\\\\", "\\"))
        if os.path.normcase(path) not in (os.path.normcase(p) for p in out):
            out.append(path)
    return out


def game_dir(folder):
    """steamapps/common/<folder> in whichever Steam library has it, else empty."""
    for lib in libraries():
        p = os.path.join(lib, "steamapps", "common", folder)
        if os.path.isdir(p):
            return p
    root = steam_root()
    return os.path.join(root, "steamapps", "common", folder) if root else ""


def _has_dist_layout(root):
    """Return True when ``root`` itself is a standalone dist directory."""
    return (
        os.path.isdir(os.path.join(root, "tools"))
        and os.path.isdir(os.path.join(root, "data"))
    )


def dist_ready(tools_root=None):
    """Return True when the dist tools/ and data/ directories exist."""
    root = TOOLS_ROOT if tools_root is None else tools_root
    return _has_dist_layout(root)


def resolve_paths(app_root=None, frozen=None, env=None):
    """Resolve all tool, data, work, and install paths.

    - Running from ``dist`` (frozen EXE or directly inside a ``dist`` folder):
      always uses dist-local paths under ``app_root``.
    - Running from Python directly: requires ``build_dist.py`` to be run first
      and resolves all tools and template data from ``<app_root>/dist/``
      (honoring explicit ``AC2AMS_*`` CLI overrides when set).
    """
    is_frozen = getattr(sys, "frozen", False) if frozen is None else bool(frozen)
    root = os.path.abspath(app_root) if app_root is not None else app_dir()
    environ = os.environ if env is None else env

    is_standalone = bool(is_frozen or _has_dist_layout(root))
    dist_dir = root if is_standalone else os.path.join(root, "dist")
    tools_root = dist_dir

    bundled_blender = os.path.join(tools_root, "tools", "blender", "blender.exe")
    bundled_blender_stage = os.path.join(tools_root, "tools", "blender_scripts", "blender_stage.py")
    bundled_texconv = os.path.join(tools_root, "tools", "texconv", "texconv.exe")
    bundled_encryptor = os.path.join(tools_root, "tools", "rfactortools", "rfactorcrypt.exe")
    bundled_ac_dir = os.path.join(tools_root, "data", "ac")
    bundled_ams_dir = os.path.join(tools_root, "data", "ams1")

    if is_standalone:
        # Running from dist: always use dist-local tool and data paths.
        ams_dir = bundled_ams_dir
        ac_dir = bundled_ac_dir
        texconv = bundled_texconv
        blender = bundled_blender
        blender_stage = bundled_blender_stage
        encryptor = bundled_encryptor
    else:
        # Running from Python directly: get all tools from <script_path>/dist/
        # (with explicit CLI overrides passed via AC2AMS_* env vars).
        ams_dir = environ.get("AC2AMS_GAME_DIR") or bundled_ams_dir
        ac_dir = environ.get("AC2AMS_AC_DIR") or bundled_ac_dir
        texconv = environ.get("AC2AMS_TEXCONV") or bundled_texconv
        blender = environ.get("AC2AMS_BLENDER") or bundled_blender
        encryptor = environ.get("AC2AMS_ENCRYPTOR") or bundled_encryptor
        local_stage = os.path.join(root, "blender_stage.py")
        blender_stage = local_stage if os.path.isfile(local_stage) else bundled_blender_stage

    locations = os.path.join(ams_dir, "GameData", "Locations")
    if is_standalone:
        install_locations = os.path.join(root, "out")
        work_root = os.path.join(root, "work")
    else:
        work_root = os.path.join(root, "out")
        install_locations = (
            locations
            if os.path.normcase(ams_dir) != os.path.normcase(bundled_ams_dir)
            else os.path.join(dist_dir, "out")
        )

    return {
        "APP_DIR": root,
        "DIST_DIR": dist_dir,
        "TOOLS_ROOT": tools_root,
        "IS_STANDALONE": is_standalone,
        "BUNDLED_BLENDER": bundled_blender,
        "BUNDLED_BLENDER_STAGE": bundled_blender_stage,
        "BUNDLED_TEXCONV": bundled_texconv,
        "BUNDLED_ENCRYPTOR": bundled_encryptor,
        "BUNDLED_AC_DIR": bundled_ac_dir,
        "BUNDLED_AMS_DIR": bundled_ams_dir,
        "AMS_DIR": ams_dir,
        "AC_DIR": ac_dir,
        "TEXCONV": texconv,
        "BLENDER": blender,
        "BLENDER_STAGE": blender_stage,
        "ENCRYPTOR": encryptor,
        "LOCATIONS": locations,
        "INSTALL_LOCATIONS": install_locations,
        "WORK_ROOT": work_root,
    }


_RESOLVED = resolve_paths()
APP_DIR = _RESOLVED["APP_DIR"]
DIST_DIR = _RESOLVED["DIST_DIR"]
TOOLS_ROOT = _RESOLVED["TOOLS_ROOT"]
IS_STANDALONE = _RESOLVED["IS_STANDALONE"]
BUNDLED_BLENDER = _RESOLVED["BUNDLED_BLENDER"]
BUNDLED_BLENDER_STAGE = _RESOLVED["BUNDLED_BLENDER_STAGE"]
BUNDLED_TEXCONV = _RESOLVED["BUNDLED_TEXCONV"]
BUNDLED_ENCRYPTOR = _RESOLVED["BUNDLED_ENCRYPTOR"]
BUNDLED_AC_DIR = _RESOLVED["BUNDLED_AC_DIR"]
BUNDLED_AMS_DIR = _RESOLVED["BUNDLED_AMS_DIR"]
AMS_DIR = _RESOLVED["AMS_DIR"]
AC_DIR = _RESOLVED["AC_DIR"]
TEXCONV = _RESOLVED["TEXCONV"]
BLENDER = _RESOLVED["BLENDER"]
BLENDER_STAGE = _RESOLVED["BLENDER_STAGE"]
ENCRYPTOR = _RESOLVED["ENCRYPTOR"]
LOCATIONS = _RESOLVED["LOCATIONS"]
INSTALL_LOCATIONS = _RESOLVED["INSTALL_LOCATIONS"]
WORK_ROOT = _RESOLVED["WORK_ROOT"]


def load_config(base_dir=None):
    """Read optional ``ac2ams1.ini`` from the script/EXE directory."""
    root = base_dir if base_dir is not None else APP_DIR
    ini_path = os.path.join(root, INI_NAME)
    result = {
        "path": ini_path,
        "exists": False,
        "texture_scale": DEFAULT_TEXTURE_SCALE,
        "texture_scale_source": "default",
        "texture_scale_min_size": DEFAULT_TEXTURE_SCALE_MIN_SIZE,
        "texture_scale_min_size_source": "default",
        "road_smoothness": DEFAULT_ROAD_SMOOTHNESS,
        "road_smoothness_source": "default",
        "road_smooth_sigma": road_smoothness_to_sigma(DEFAULT_ROAD_SMOOTHNESS),
        "use_default_road_bump_amp": DEFAULT_USE_DEFAULT_ROAD_BUMP_AMP,
        "use_default_road_bump_amp_source": "default",
        "mesh_coarsening": DEFAULT_MESH_COARSENING,
        "mesh_coarsening_source": "default",
        "track_shadows": DEFAULT_TRACK_SHADOWS,
        "track_shadows_source": "default",
        "track_time": DEFAULT_TRACK_TIME,
        "track_time_source": "default",
        "track_brightness": DEFAULT_TRACK_BRIGHTNESS,
        "track_brightness_source": "default",
        "aiw_narrow_mode": DEFAULT_AIW_NARROW_MODE,
        "aiw_narrow_mode_source": "default",
        "track_ai_range": DEFAULT_TRACK_AI_RANGE,
        "track_ai_range_source": "default",
        "surface_albedo": DEFAULT_SURFACE_ALBEDO,
        "surface_albedo_source": "default",
        "cutout_albedo": DEFAULT_CUTOUT_ALBEDO,
        "cutout_albedo_source": "default",
        "ground_albedo": DEFAULT_GROUND_ALBEDO,
        "ground_albedo_source": "default",
        "road_brightness": DEFAULT_ROAD_BRIGHTNESS,
        "road_brightness_source": "default",
        "preserve_road_brightness": DEFAULT_PRESERVE_ROAD_BRIGHTNESS,
        "preserve_road_brightness_source": "default",
        "tree_brightness": DEFAULT_TREE_BRIGHTNESS,
        "tree_brightness_source": "default",
        "grass_brightness": DEFAULT_GRASS_BRIGHTNESS,
        "grass_brightness_source": "default",
        "grass_card_max_height": DEFAULT_GRASS_CARD_MAX_HEIGHT,
        "grass_card_max_height_source": "default",
        "road_albedo": DEFAULT_ROAD_ALBEDO,
        "road_albedo_source": "default",
        "tree_albedo": DEFAULT_TREE_ALBEDO,
        "tree_albedo_source": "default",
        "grass_albedo": DEFAULT_GRASS_ALBEDO,
        "grass_albedo_source": "default",
        "track_split_distance_km": DEFAULT_TRACK_SPLIT_DISTANCE_KM,
        "track_split_distance_km_source": "default",
        "track_split_crop_distance_m": DEFAULT_TRACK_SPLIT_CROP_DISTANCE_M,
        "track_split_crop_distance_m_source": "default",
        "track_split_output_parts": DEFAULT_TRACK_SPLIT_OUTPUT_PARTS,
        "track_split_output_parts_source": "default",
    }
    if not os.path.isfile(ini_path):
        return result

    parser = configparser.ConfigParser(inline_comment_prefixes=("#", ";"))
    try:
        with open(ini_path, encoding="utf-8-sig") as f:
            parser.read_file(f)
    except (OSError, configparser.Error) as exc:
        raise ValueError("could not parse %s: %s" % (ini_path, exc)) from exc

    result["exists"] = True
    if parser.has_option("track", "texture_scale"):
        raw = parser.get("track", "texture_scale").strip()
        try:
            scale = float(raw)
        except ValueError as exc:
            raise ValueError(
                "[track] texture_scale must be a number, got %r" % (raw,)
            ) from exc
        if not (0.0 < scale <= 1.0):
            raise ValueError(
                "[track] texture_scale must be between 0 and 1, got %r" % (scale,)
            )
        result["texture_scale"] = scale
        result["texture_scale_source"] = "ini"
    if parser.has_option("track", "texture_scale_min_size"):
        raw = parser.get("track", "texture_scale_min_size").strip()
        try:
            min_size = int(raw)
        except ValueError as exc:
            raise ValueError(
                "[track] texture_scale_min_size must be an integer, got %r" % (raw,)
            ) from exc
        if min_size < 0:
            raise ValueError(
                "[track] texture_scale_min_size must be >= 0, got %r" % (min_size,)
            )
        result["texture_scale_min_size"] = min_size
        result["texture_scale_min_size_source"] = "ini"
    if parser.has_option("track", "road_smoothness"):
        raw = parser.get("track", "road_smoothness").strip()
        try:
            smoothness = float(raw)
        except ValueError as exc:
            raise ValueError(
                "[track] road_smoothness must be a number, got %r" % (raw,)
            ) from exc
        if not math.isfinite(smoothness) or not (0.0 <= smoothness <= 1.0):
            raise ValueError(
                "[track] road_smoothness must be between 0.0 and 1.0, got %r"
                % (smoothness,)
            )
        result["road_smoothness"] = smoothness
        result["road_smoothness_source"] = "ini"
        result["road_smooth_sigma"] = road_smoothness_to_sigma(smoothness)
    if parser.has_option("track", "use_default_road_bump_amp"):
        raw = parser.get("track", "use_default_road_bump_amp").strip()
        result["use_default_road_bump_amp"] = validate_use_default_road_bump_amp(
            raw, "[track] use_default_road_bump_amp"
        )
        result["use_default_road_bump_amp_source"] = "ini"
    if parser.has_option("track", "mesh_coarsening"):
        raw = parser.get("track", "mesh_coarsening").strip()
        try:
            coarsening = float(raw)
        except ValueError as exc:
            raise ValueError(
                "[track] mesh_coarsening must be a number, got %r" % (raw,)
            ) from exc
        if not math.isfinite(coarsening) or not (0.0 <= coarsening <= 1.0):
            raise ValueError(
                "[track] mesh_coarsening must be between 0.0 and 1.0, got %r"
                % (coarsening,)
            )
        result["mesh_coarsening"] = coarsening
        result["mesh_coarsening_source"] = "ini"
    if parser.has_option("track", "track_shadows"):
        raw = parser.get("track", "track_shadows").strip()
        result["track_shadows"] = validate_track_shadows(raw)
        result["track_shadows_source"] = "ini"
    if parser.has_option("track", "track_time"):
        raw = parser.get("track", "track_time").strip()
        try:
            norm_time = validate_track_time(raw)
        except ValueError as exc:
            raise ValueError("[track] %s" % exc) from exc
        result["track_time"] = norm_time
        result["track_time_source"] = "ini"
    if parser.has_option("track", "track_brightness"):
        raw = parser.get("track", "track_brightness").strip()
        try:
            brightness = validate_track_brightness(raw)
        except ValueError as exc:
            raise ValueError("[track] %s" % exc) from exc
        result["track_brightness"] = brightness
        result["track_brightness_source"] = "ini"
    if parser.has_option("track", "aiw_narrow_mode"):
        raw = parser.get("track", "aiw_narrow_mode").strip()
        result["aiw_narrow_mode"] = validate_aiw_narrow_mode(raw)
        result["aiw_narrow_mode_source"] = "ini"
    if parser.has_option("track", "track_ai_range"):
        raw = parser.get("track", "track_ai_range").strip()
        try:
            ai_range = validate_track_ai_range(raw)
        except ValueError as exc:
            raise ValueError("[track] %s" % exc) from exc
        result["track_ai_range"] = ai_range
        result["track_ai_range_source"] = "ini"
    if parser.has_option("track", "road_brightness"):
        raw = parser.get("track", "road_brightness").strip()
        try:
            road_bright = validate_road_brightness(raw)
        except ValueError as exc:
            raise ValueError("[track] %s" % exc) from exc
        result["road_brightness"] = road_bright
        result["road_brightness_source"] = "ini"
    if parser.has_option("track", "preserve_road_brightness"):
        raw = parser.get("track", "preserve_road_brightness").strip()
        result["preserve_road_brightness"] = parse_bool_option(
            raw, "[track] preserve_road_brightness"
        )
        result["preserve_road_brightness_source"] = "ini"
    if parser.has_option("track", "tree_brightness"):
        raw = parser.get("track", "tree_brightness").strip()
        try:
            tree_bright = validate_tree_brightness(raw)
        except ValueError as exc:
            raise ValueError("[track] %s" % exc) from exc
        result["tree_brightness"] = tree_bright
        result["tree_brightness_source"] = "ini"
    if parser.has_option("track", "grass_brightness"):
        raw = parser.get("track", "grass_brightness").strip()
        try:
            grass_bright = validate_grass_brightness(raw)
        except ValueError as exc:
            raise ValueError("[track] %s" % exc) from exc
        result["grass_brightness"] = grass_bright
        result["grass_brightness_source"] = "ini"
    if parser.has_option("track", "grass_card_max_height"):
        raw = parser.get("track", "grass_card_max_height").strip()
        try:
            grass_card_max_height = validate_grass_card_max_height(raw)
        except ValueError as exc:
            raise ValueError("[track] %s" % exc) from exc
        result["grass_card_max_height"] = grass_card_max_height
        result["grass_card_max_height_source"] = "ini"
    for key in ("surface_albedo", "cutout_albedo", "ground_albedo"):
        if parser.has_option("track", key):
            raw = parser.get("track", key).strip()
            try:
                val = validate_albedo(raw, key)
            except ValueError as exc:
                raise ValueError("[track] %s" % exc) from exc
            result[key] = val
            result[key + "_source"] = "ini"
    if parser.has_option("track", "road_albedo"):
        raw = parser.get("track", "road_albedo").strip()
        try:
            road_alb = validate_road_albedo(raw)
        except ValueError as exc:
            raise ValueError("[track] %s" % exc) from exc
        result["road_albedo"] = road_alb
        result["road_albedo_source"] = "ini"
    if parser.has_option("track", "tree_albedo"):
        raw = parser.get("track", "tree_albedo").strip()
        try:
            tree_alb = validate_tree_albedo(raw)
        except ValueError as exc:
            raise ValueError("[track] %s" % exc) from exc
        result["tree_albedo"] = tree_alb
        result["tree_albedo_source"] = "ini"
    if parser.has_option("track", "grass_albedo"):
        raw = parser.get("track", "grass_albedo").strip()
        try:
            grass_alb = validate_grass_albedo(raw)
        except ValueError as exc:
            raise ValueError("[track] %s" % exc) from exc
        result["grass_albedo"] = grass_alb
        result["grass_albedo_source"] = "ini"
    for split_key in ("track_split_distance_km", "track_split_distance", "split_distance"):
        if parser.has_option("track", split_key):
            raw = parser.get("track", split_key).strip()
            try:
                split_val = validate_track_split_distance_km(raw)
            except ValueError as exc:
                raise ValueError("[track] %s" % exc) from exc
            result["track_split_distance_km"] = split_val
            result["track_split_distance_km_source"] = "ini"
            break
    if parser.has_option("track", "track_split_crop_distance_m"):
        raw = parser.get("track", "track_split_crop_distance_m").strip()
        try:
            crop_val = validate_track_split_crop_distance_m(raw)
        except ValueError as exc:
            raise ValueError("[track] %s" % exc) from exc
        result["track_split_crop_distance_m"] = crop_val
        result["track_split_crop_distance_m_source"] = "ini"
    if parser.has_option("track", "track_split_output_parts"):
        raw = parser.get("track", "track_split_output_parts").strip()
        try:
            output_val = validate_track_split_output_parts(raw)
        except ValueError as exc:
            raise ValueError("[track] %s" % exc) from exc
        result["track_split_output_parts"] = output_val
        result["track_split_output_parts_source"] = "ini"
    return result


if __name__ == "__main__":
    if "--locations" in sys.argv:       # for scripts that only need this
        print(INSTALL_LOCATIONS)
        sys.exit(0)
    print("Standalone:    %s" % IS_STANDALONE)
    print("App dir:       %s" % APP_DIR)
    print("Automobilista: %s" % AMS_DIR)
    print("Assetto Corsa: %s" % AC_DIR)
    print("Blender:       %s (%s)" % (BLENDER, "found" if os.path.exists(BLENDER) else "MISSING"))
    print("texconv:       %s (%s)" % (TEXCONV, "found" if os.path.exists(TEXCONV) else "MISSING"))
    print("encryptor:     %s (%s)" % (ENCRYPTOR, "found" if os.path.exists(ENCRYPTOR) else "MISSING"))
    print("work root:     %s" % WORK_ROOT)
    print("install into:  %s" % INSTALL_LOCATIONS)
