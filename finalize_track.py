"""Assemble an Automobilista 1 track from the converted parts.

AMS1 uses loose encrypted GMT and DDS files beside a layout folder:

  Locations/<venue>/
      <venue>.tdf
      gmt/*.gmt
      maps/*.dds
      <layout>/
          <layout>.scn  .gdb  .AIW  .cam

The scene file is rebuilt from the gmt files that were actually exported rather
than from the pre-export plan.
"""
import os
import json
import shutil
import argparse
import hashlib
import re
import struct
import subprocess
import tempfile

SCN_HEADER = """CUBEASF
// {venue}, converted from Assetto Corsa

SearchPath=.
SearchPath=ReizaCommon
SearchPath=ReizaCommon\\bak
SearchPath={venue_dir}
SearchPath={venue_dir}\\{layout}
SearchPath={venue_dir}\\{gmt_subdir}
SearchPath={venue_dir}\\maps

{mas_files}
MASFile=CloudsDefault.MAS
MASFile=SkyEuro.MAS
MASFile=COMMONMAPS.MAS

View=mainview
{{
  Clear=True
  Color=(145, 185, 230)
  Size=(1.00, 1.00) Center=(0.5, 0.5)
  FOV=(77.75, 31.25)
  ClipPlanes=(0.50, 1000000.00)
  View=rearview
  {{
    Clear=True
    Color=(145, 185, 230)
    Size=(1024.00, 64.00) Center=(512, 32.00)
    FOV=(77.75, 31.25)
    ClipPlanes=(0.30, 400.00)
  }}
}}

GroupMethod=Dynamic
MaxShadowRange=({max_shadow_range:.2f})
AmbientColor=({scn_amb[0]}, {scn_amb[1]}, {scn_amb[2]})
FogMode=LINEAR FogIn=(50.00) FogOut=(5000.00) FogDensity=(0.30) FogColor=(205, 215, 235)

Light=FDirect01
{{
 Type=Directional Pos=(0.0,25000.0,0.0) Dir=({sx:.3f}, {sy:.3f}, {sz:.3f}) Intensity=(1.0) Color=({scn_sun[0]}, {scn_sun[1]}, {scn_sun[2]})
}}

{skybox}
"""

GDB = """{layout}
{{
  Filter Properties = StockV8 *
  Attrition = 30
  Max Vehicles = 32
  TrackName = {display_name}
  EventName = {display_name}
  GrandPrixName = {display_name}
  VenueName = {venue_label}
  Location = converted from Assetto Corsa
  Length = {km:.3f} KM / {mi:.2f} Miles
  TrackType = Permanent Road Course
  TerrainDataFile = ..\{venue_dir}.tdf
  HeadlightsRequired = false
  FormationAndStart = 0
  GarageDepth = 3.5
  NumStartingLights = 2
  RaceLaps = {race_laps}
  RacePitKPH = 60
  NormalPitKPH = 60

  SkyBlendSunAngles=(-20.0,-5.0,10.0,25.0)
  ShadowMinSunAngle=15.0

  // Sun position (Spa-Francorchamps latitude: 50.44 deg N)
  TestDayStart = {hour}
  Practice1Start = {hour}
  Practice2Start = {hour}
  Practice3Start = {hour}
  QualifyStart = {hour}
  WarmupStart = {hour}
  RaceStart = {hour}

  Latitude = {latitude:.2f}
  NorthDirection = 0
  Altitude = 0
  RaceDate = July 1

  SunriseAmbientRGB = ({sunrise_amb[0]},{sunrise_amb[1]},{sunrise_amb[2]})
  SunriseDirectionalRGB = (180,155,145)
  SunriseFogRGB = (113,123,152)
  SunriseFogIn = (0)
  SunriseFogOut = (1000)

  DayAmbientRGB = ({day_amb[0]},{day_amb[1]},{day_amb[2]})
  DayDirectionalRGB = ({day_sun[0]},{day_sun[1]},{day_sun[2]})
  DayFogRGB = (185,211,243)
  DayFogIn = (250)
  DayFogOut = (4000)

  SunsetAmbientRGB = ({sunset_amb[0]},{sunset_amb[1]},{sunset_amb[2]})
  SunsetDirectionalRGB = (223,157,117)
  SunsetFogRGB = (90,85,50)
  SunsetFogIn = (0)
  SunsetFogOut = (1000)

  NightAmbientRGB = (22,30,42)
  NightDirectionalRGB = (10,10,16)
  NightFogRGB = (15,12,10)
  NightFogIn = (0)
  NightFogOut = (750)

  SettingsFolder = {venue_dir}
}}
"""


# Where the light travels, from AC's own sun for the track. Falls back to the
# direction we used before when a track says nothing.
FALLBACK_SUN = (0.25, -0.95, 0.18)


def _lerp_rgb(base, target, t):
    return tuple(
        max(0, min(255, int(round(a + (b - a) * t))))
        for a, b in zip(base, target)
    )


def gdb_lighting_colors(ambient=192, sun=255, brightness=0.0):
    """Compute AMS1 .scn/.gdb scene lighting RGB tuples for ``brightness`` in [-1, 1].

    At ``brightness == 0.0`` returns exact baseline colors. Positive values lift
    daytime, sunrise, and sunset ambient lighting up to full brightness at
    ``1.0`` (``DayAmbientRGB=(255,255,255)``). Negative values gently lower
    daytime ambient (and keep directional sun mostly intact so cars stay
    well-lit). Night lighting always remains dark.
    """
    b = max(-1.0, min(1.0, float(brightness or 0.0)))
    amb = max(0, min(255, int(ambient)))
    sn = max(0, min(255, int(sun)))
    if b >= 0.0:
        t = b
        return {
            "scn_amb": _lerp_rgb((amb, amb, amb), (255, 255, 255), t),
            "scn_sun": _lerp_rgb((sn, sn, sn), (255, 255, 255), t),
            "day_amb": _lerp_rgb((165, 165, 170), (255, 255, 255), t),
            "day_sun": _lerp_rgb((255, 250, 240), (255, 255, 255), t),
            "sunrise_amb": _lerp_rgb((150, 150, 175), (225, 225, 235), t),
            "sunset_amb": _lerp_rgb((171, 172, 190), (230, 230, 238), t),
        }
    t = -b
    amb_lo = int(round(amb * 0.5))
    sn_lo = int(round(sn * 0.8))
    return {
        "scn_amb": _lerp_rgb((amb, amb, amb), (amb_lo, amb_lo, amb_lo), t),
        "scn_sun": _lerp_rgb((sn, sn, sn), (sn_lo, sn_lo, sn_lo), t),
        "day_amb": _lerp_rgb((165, 165, 170), (85, 85, 90), t),
        "day_sun": _lerp_rgb((255, 250, 240), (205, 200, 192), t),
        "sunrise_amb": _lerp_rgb((150, 150, 175), (80, 80, 95), t),
        "sunset_amb": _lerp_rgb((171, 172, 190), (90, 90, 102), t),
    }


def _rgb565_brightness_luts(brightness):
    """Build monotonic RGB565 channel lookup tables (5-bit R/B, 6-bit G)."""
    import numpy as np

    b = max(-1.0, min(1.0, float(brightness)))
    if b >= 0.0:
        gain = 1.0 + 0.80 * b
        gamma = 1.0 - 0.35 * b
    else:
        t = -b
        gain = 1.0 - 0.50 * t
        gamma = 1.0 + 0.50 * t

    def _curve(max_val):
        x = np.arange(max_val + 1, dtype=np.float64) / float(max_val)
        y = np.power(np.clip(x * gain, 0.0, 1.0), gamma)
        return np.clip(np.rint(y * max_val), 0, max_val).astype(np.uint16)

    return _curve(31), _curve(63)


def brighten_dds_rgb565(path, brightness, luts=None):
    """Adjust a DX9 DXT1/DXT3/DXT5 DDS file in-place via its RGB565 endpoints.

    Supports ``brightness`` in [-1.0, 1.0] (0.0 is a no-op). Preserves the
    128-byte DDS header, mipmap chain, DXT3/DXT5 alpha blocks, and DXT1 opaque
    vs 1-bit punch-through alpha semantics bit-for-bit. Returns True when the
    file was modified.
    """
    b = max(-1.0, min(1.0, float(brightness or 0.0)))
    if b == 0.0:
        return False
    import numpy as np

    with open(path, "rb") as f:
        raw = bytearray(f.read())
    if len(raw) < 128 or raw[:4] != b"DDS ":
        return False
    fourcc = bytes(raw[84:88])
    if fourcc == b"DXT1":
        block_size, color_off = 8, 0
    elif fourcc in (b"DXT3", b"DXT5"):
        block_size, color_off = 16, 8
    else:
        return False

    payload_len = len(raw) - 128
    nblocks = payload_len // block_size
    if nblocks <= 0:
        return False

    lut5, lut6 = luts if luts is not None else _rgb565_brightness_luts(b)
    buf = np.frombuffer(raw, dtype=np.uint8, offset=128, count=nblocks * block_size)
    blocks = buf.reshape(nblocks, block_size)
    cbytes = blocks[:, color_off:color_off + 4].view("<u2").reshape(nblocks, 2)
    c0 = cbytes[:, 0].copy()
    c1 = cbytes[:, 1].copy()

    def _map_rgb565(c):
        r = lut5[(c >> 11) & 0x1F]
        g = lut6[(c >> 5) & 0x3F]
        bl = lut5[c & 0x1F]
        return ((r << 11) | (g << 5) | bl).astype(np.uint16)

    nc0 = _map_rgb565(c0)
    nc1 = _map_rgb565(c1)

    if fourcc == b"DXT1":
        idx = blocks[:, 4:8].view("<u4").reshape(nblocks)
        was_opaque = c0 > c1

        # Opaque block whose endpoints crossed (nc0 < nc1): swap + flip 2-bit indices.
        swap_op = was_opaque & (nc0 < nc1)
        if np.any(swap_op):
            tmp = nc0[swap_op].copy()
            nc0[swap_op] = nc1[swap_op]
            nc1[swap_op] = tmp
            idx[swap_op] ^= np.uint32(0x55555555)

        # Opaque block whose endpoints collapsed (nc0 == nc1): keep nc0 > nc1
        # so index 3 never flips to 1-bit transparent black.
        eq_op = was_opaque & (nc0 == nc1)
        if np.any(eq_op):
            gt0 = eq_op & (nc0 > 0)
            nc1[gt0] = nc0[gt0] - np.uint16(1)
            eq0 = eq_op & (nc0 == 0)
            nc0[eq0] = np.uint16(1)

        # 1-bit transparent block (c0 <= c1) whose endpoints crossed (nc0 > nc1):
        # swap endpoints and swap index codes 00 <-> 01 while preserving 10 & 11.
        swap_tr = (~was_opaque) & (nc0 > nc1)
        if np.any(swap_tr):
            tmp = nc0[swap_tr].copy()
            nc0[swap_tr] = nc1[swap_tr]
            nc1[swap_tr] = tmp
            t_idx = idx[swap_tr]
            low_mask = ((~t_idx) >> np.uint32(1)) & np.uint32(0x55555555)
            idx[swap_tr] = t_idx ^ low_mask

    cbytes[:, 0] = nc0
    cbytes[:, 1] = nc1

    with open(path, "wb") as f:
        f.write(raw)
    return True


def brighten_staged_diffuse_textures(stage, brightness, gmt_dirs=None):
    """Adjust all diffuse stage-0 DDS files in ``stage/maps`` for AMS1."""
    b = max(-1.0, min(1.0, float(brightness or 0.0)))
    if b == 0.0:
        return 0
    import gmt_rf1

    map_dir = os.path.join(stage, "maps")
    if not os.path.isdir(map_dir):
        return 0
    if gmt_dirs is None:
        dirs = []
        if os.path.isdir(stage):
            for entry in sorted(os.listdir(stage)):
                low = entry.lower()
                full = os.path.join(stage, entry)
                if os.path.isdir(full) and (low == "gmt" or low.startswith("gmt_")):
                    dirs.append(full)
    else:
        dirs = [d for d in gmt_dirs if d and os.path.isdir(d)]
    diffuse = set()
    for gd in dirs:
        diffuse.update(gmt_rf1.collect_diffuse_textures(gd))
    if not diffuse:
        return 0
    luts = _rgb565_brightness_luts(b)
    changed = 0
    for fname in sorted(os.listdir(map_dir)):
        low = fname.lower()
        if low in (END_BARRIER_TEXTURE.lower(), END_FINISH_TEXTURE.lower()):
            continue
        if low in diffuse and low.endswith(".dds"):
            if brighten_dds_rgb565(os.path.join(map_dir, fname), b, luts=luts):
                changed += 1
    return changed
MAX_LAYOUT_ID_LENGTH = 16
# Cap staged/installed Locations/<dir> folder names at 32 chars so relative
# gMotor 2.0 track, loading-screen, and terrain paths stay within fixed buffers.
MAX_VENUE_DIR_LENGTH = 32
# AMS1's TInstance struct holds a 32-byte name buffer right before a linked-list
# pointer (+0x208). Instance= names > 31 chars overflow into that pointer and
# crash AMS.exe+0x0000b552 inside VidMan::Post() when exiting a track.
MAX_INSTANCE_NAME_LENGTH = 31


def _is_safe_ascii_gmt(name):
    """Return True when a GMT filename is pure ASCII and safe for rfactorcrypt/AMS1."""
    return bool(name) and name.isascii() and all(
        c.isalnum() or c in "_.-" for c in name
    )


def venue_dir_name(venue):
    """Keep AMS1 Locations/<dir> folder names short enough for gMotor 2.0 path buffers."""
    clean = re.sub(r"[^A-Za-z0-9_.-]+", "_", (venue or "").strip()) or "track"
    if len(clean) <= MAX_VENUE_DIR_LENGTH:
        return clean
    suffix = hashlib.sha1(clean.casefold().encode("utf-8")).hexdigest()[:8]
    prefix = clean[:MAX_VENUE_DIR_LENGTH - 9].rstrip("_-.") or "track"
    return "%s_%s" % (prefix, suffix)


def instance_identifier(name, used=None):
    """Keep SCN Instance= names within AMS1's 31-char limit (+ NUL = 32 bytes)."""
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", name) or "inst"
    if len(name) <= MAX_INSTANCE_NAME_LENGTH and (
        used is None or name.casefold() not in used
    ):
        if used is not None:
            used.add(name.casefold())
        return name
    digest = hashlib.sha1(name.casefold().encode("utf-8")).hexdigest()[:8]
    prefix = name[:MAX_INSTANCE_NAME_LENGTH - 9].rstrip("_") or "inst"
    cand = "%s_%s" % (prefix, digest)
    if used is not None:
        counter = 2
        while cand.casefold() in used:
            tag = "_%d_%s" % (counter, digest[:6])
            base = name[:MAX_INSTANCE_NAME_LENGTH - len(tag)].rstrip("_") or "inst"
            cand = base + tag
            counter += 1
        used.add(cand.casefold())
    return cand


def ams1_menu_label(name):
    """Ensure AMS1 GDB menu strings do not start with a lowercase letter or underscore.

    AMS1's track-selection tree comparator breaks on lowercase initial letters
    (ASCII 'a'..'z' > 'Z'), sorting all lowercase-initial tracks unsorted at the
    bottom of the list and splitting multi-layout tracks into multiple entries.
    """
    text = (name or "").strip().lstrip("_") or "Track"
    if "a" <= text[0] <= "z":
        text = text[0].upper() + text[1:]
    return text


def layout_identifier(venue):
    """Keep generated AMS filenames below the measured 23-character SCN limit."""
    clean = re.sub(r"[^A-Za-z0-9_.-]+", "_", (venue or "").strip()) or "track"
    if len(clean) <= MAX_LAYOUT_ID_LENGTH:
        return clean
    prefix = re.sub(r"[^A-Za-z0-9]", "", venue)[:7].lower() or "track"
    suffix = hashlib.sha1(venue.casefold().encode("utf-8")).hexdigest()[:8]
    return "%s_%s" % (prefix, suffix)


def install_location(stage, locations, venue):
    dest = os.path.join(locations, venue)
    os.makedirs(locations, exist_ok=True)
    if os.path.isdir(dest) and not os.listdir(dest):
        shutil.copytree(stage, dest, dirs_exist_ok=True)
        return dest

    swap_root = tempfile.mkdtemp(prefix=".ac2ams-install-", dir=locations)
    candidate = os.path.join(swap_root, venue)
    previous = os.path.join(swap_root, "previous")
    previous_saved = False
    try:
        shutil.copytree(stage, candidate)
        if os.path.exists(dest):
            os.replace(dest, previous)
            previous_saved = True
        try:
            os.replace(candidate, dest)
        except OSError as install_error:
            if previous_saved:
                try:
                    os.replace(previous, dest)
                    previous_saved = False
                except OSError as restore_error:
                    raise RuntimeError(
                        "installation failed and the previous location could "
                        "not be restored; its backup is at %s: %s"
                        % (previous, restore_error)) from install_error
            raise
        if previous_saved:
            try:
                shutil.rmtree(previous)
                previous_saved = False
            except OSError as exc:
                print("installed, but could not remove previous location "
                      "backup %s: %s" % (previous, exc))
        return dest
    finally:
        if not previous_saved:
            try:
                shutil.rmtree(swap_root)
            except OSError as exc:
                print("could not clean temporary install folder %s: %s"
                      % (swap_root, exc))


def sun_direction(out_dir):
    """Turn AC's sun pitch and heading into an AMS light direction.

    Pitch is degrees above the horizon, heading degrees around it. AMS wants
    the direction the light travels, so everything points down and away. The
    X sign carries the AC to AMS mirror; if a track ends up lit from the wrong
    side, that is the term to flip.
    """
    import math
    path = os.path.join(out_dir, "material_map.json")
    lit = {}
    if os.path.exists(path):
        with open(path) as f:
            lit = json.load(f).get("lighting") or {}
    if "sun_pitch_angle" not in lit:
        return FALLBACK_SUN
    pitch = math.radians(float(lit["sun_pitch_angle"]))
    heading = math.radians(float(lit.get("sun_heading_angle", 0.0)))
    flat = math.cos(pitch)
    return (flat * math.sin(heading), -math.sin(pitch), -flat * math.cos(heading))


DRIVABLE_PREFIXES = ("road", "cem", "conc", "rmbl", "gras", "grvl", "dstg", "dirt")
ROAD_RECEIVER_PREFIXES = ("road", "cem", "conc", "rmbl")
DEFAULT_MAX_SHADOW_RANGE = 500.0
FULL_SHADOW_MAX_RADIUS = 200.0
BAKED_BRIDGE_SHADOW_MAX_CASTERS = 30
BAKED_DYNAMIC_SHADOW_MAX_CASTERS = 50
FULL_SHADOW_MAX_CASTERS = 300
MAX_SHADOW_RECEIVERS = 600
NEAR_TRACK_TREE_SHADOW_DIST = 50.0
OVERHEAD_BRIDGE_MIN_HEIGHT = 2.5
OVERHEAD_BRIDGE_MAX_HEIGHT = 25.0
OVERHEAD_BRIDGE_MIN_SPAN = 6.0
OVERHEAD_BRIDGE_MIN_AREA = 20.0
OVERHEAD_BRIDGE_MAX_RADIUS = 120.0
OVERHEAD_BRIDGE_MAX_TRIS = 200000
NEAR_TRACK_STRUCTURE_MIN_HEIGHT = 2.5
NEAR_TRACK_STRUCTURE_MIN_SPAN_Y = 2.0
NEAR_TRACK_STRUCTURE_MAX_DIST = 40.0
NEAR_TRACK_STRUCTURE_MAX_RADIUS = 120.0
NEAR_TRACK_STRUCTURE_MAX_TRIS = 200000
SHADOW_PROXY_MIN_TRIS = 2500
SHADOW_PROXY_TARGET_TRIS = 600
SHADOW_PROXY_SUFFIX = "_shobj"


def ams_shadow_map_size(radius, kind="Solid", min_size=64):
    """Return size-adaptive AMS1 shadow-map resolution for ``radius`` (meters).

    AMS1's DX9 ``L2ShadowProject`` (``PS20_SHADOWPROJECT.PSH``) applies a 5-tap
    cross filter during projection, so low 64x64 maps blur badly on wide
    structures and alpha-tested cutouts. Scales resolutions to match stock
    Reiza tracks (64-512 Solid, 128-256 Texture).
    """
    r = float(radius or 0.0)
    if str(kind).strip().lower() == "texture":
        size = 256 if r >= 30.0 else 128
        return max(128, int(min_size), size)
    if r >= 70.0:
        size = 512
    elif r >= 30.0:
        size = 256
    elif r >= 15.0:
        size = 128
    else:
        size = 64
    return max(int(min_size), size)


def _is_dynamic_shadow(sc):
    return bool(sc and len(sc) >= 3 and str(sc[2]).strip().lower() == "dynamic")


_RZ_SHADOW_POS_RE = re.compile(
    r"(?:shadow|(?:^|[_\-\s])(?:shad|ao|ambient)(?:$|[_\-\s\d]))",
    re.I,
)
_RZ_SHADOW_NEG_TOKENS = (
    "skid", "groove", "rubber", "line", "mark", "logo", "paint",
    "crack", "oil", "water", "puddle", "mud", "dirt", "tire", "tyre",
    "kerb", "curb", "number", "grid", "start", "finish", "stripe",
    "zebra", "arrow", "sponsor",
)


def is_rz_shadow_decal(meta, row=None):
    """Return True when an alpha-blended AC decal is a baked shadow/AO overlay.

    Matches non-physical, non-cutout blended ground/wall shadow decals so
    ``gmt_rf1`` can assign Reiza's native ``RZSHADOWSHADER`` (``PS20_RZSHADOW``),
    which tints shadows with ``ambientColor`` and fades them naturally at dusk,
    night, and under trackside ``Omni`` lights.
    """
    if not meta:
        return False
    if row is not None:
        if not row.get("render", True) or row.get("timing") or row.get("physical"):
            return False
    if not meta.get("render", True):
        return False
    if not meta.get("decal") or not meta.get("needs_blend"):
        return False
    if meta.get("alpha_test") or meta.get("backdrop"):
        return False
    fields = (
        str(meta.get("ac_material") or ""),
        str(meta.get("rf2_material") or ""),
        str(((meta.get("textures") or {}).get("txDiffuse")) or ""),
        str(meta.get("mesh") or (row.get("mesh") if row else "") or ""),
    )
    joined = " ".join(f for f in fields if f)
    if not joined:
        return False
    low = joined.lower()
    if any(tok in low for tok in _RZ_SHADOW_NEG_TOKENS):
        return False
    return bool(_RZ_SHADOW_POS_RE.search(joined))


def is_shadow_receiver(meta, row, mode="baked"):
    """Return True when this AMS1 instance should receive projected shadows.

    AMS1 (gMotor 2.0) projects every active ShadowCaster/ShadowObject texture
    onto every overlapping ShadowReceiver mesh in a separate pass. Stock AMS1
    tracks set ShadowReceiver=True only on road/ground surfaces rather than on
    trees, poles, barriers, grandstands, and props, keeping AMS1's soft
    ``L2ShadowProjectAmbient`` car shadows intact while preventing
    N_casters * N_receivers pass exhaustion.
    """
    if not row.get("render", True) or row.get("timing"):
        return False
    if meta is None:
        return bool(row.get("physical"))
    if meta.get("decal") or meta.get("backdrop"):
        return False
    if meta.get("alpha_test") or meta.get("needs_blend"):
        return False
    if meta.get("shader") in ("ksTree", "ksGrass"):
        return False
    mat_prefix = str(meta.get("rf2_material", "")).split("_", 1)[0].lower()
    if row.get("physical") and mat_prefix in DRIVABLE_PREFIXES:
        return True
    if meta.get("ground_like"):
        return True
    upward = float(meta.get("upward", 0.0))
    if upward >= 0.7 and mat_prefix in DRIVABLE_PREFIXES:
        return True
    # ``track_surface`` in convert_track.py means "near the racing line" (so
    # vertical bridges, gantries, billboards, guardrails, and walls carry it
    # with ground_like=False). Only treat bare track_surface as a receiver when
    # ground_like wasn't explicitly cleared and the mesh faces upward.
    if meta.get("track_surface") and meta.get("ground_like") is None and upward >= 0.7:
        return True
    return False


_TREE_GRASS_TOKENS = (
    "tree", "bush", "shrub", "foliage", "leaf", "leaves", "branch",
    "pine", "oak", "birch", "forest", "hedge", "alber", "cespugl",
    "fogl", "canopy", "spruce", "cypress", "palm",
    "grass", "weed", "fern", "plant", "veget", "ivy", "vine",
    "reed", "moss", "erba",
)


def is_tree_or_grass_object(meta, row=None):
    """Return True when ``meta``/``row`` is a tree, bush, or grass-like object."""
    if not meta or not meta.get("render", True):
        return False
    if meta.get("decal") or meta.get("backdrop"):
        return False
    if meta.get("ground_like") or (meta.get("track_surface") and float(meta.get("upward", 0.0)) >= 0.7):
        return False
    if row is not None and row.get("physical"):
        return False
    if float(meta.get("upward", 0.0)) >= 0.9:
        return False
    sh = meta.get("shader") or ""
    if sh in ("ksTree", "ksGrass"):
        return True
    ac = (meta.get("ac_material") or "").lower()
    rf2 = (meta.get("rf2_material") or "").lower()
    tx = ((meta.get("textures") or {}).get("txDiffuse") or "").lower()
    mesh = (meta.get("mesh") or (row.get("mesh") if row else "") or "").lower()
    if "shadow" in ac or "shadow" in tx:
        return False
    haystack = (ac, rf2, tx, mesh)
    return any(tok in s for tok in _TREE_GRASS_TOKENS for s in haystack if s)


def shadow_caster(meta, cutouts, mode="baked", radius=0.0, tris=0, row=None):
    """Return ``(kind, map_size)`` for AMS1 ShadowCaster, or None.

    Modes:
      - ``baked`` (default): static track shadows (trees, grass, fences, walls,
        distant buildings, props) are baked into vertex colors, road/ground has
        ``ShadowReceiver=True`` (keeping road ``FaceData`` for live AMS1 car
        shadows on the road), and overhead bridges/gantries (prioritized first,
        up to 30) plus near-track opaque buildings/structures (filling remaining
        slots up to 50 total) receive live size-adaptive ``Dynamic, Solid``
        casters (using low-poly ``ShadowObject`` proxies for heavy meshes) and
        are skipped from static baking to avoid double-darkening tarmac.
      - ``off``: no track ShadowCaster/ShadowObject entries.
      - ``full``: live opaque and alpha-tested cutouts up to 200 m radius with
        size-adaptive maps (64-512 Solid, 128-256 Texture); overhead bridges
        and major near-track structures are additionally promoted to Dynamic
        Solid casters (with low-poly ShadowObject proxies for heavy meshes).
    """
    if mode in ("off", "baked") or meta is None:
        return None
    if not meta.get("render", True) or not meta.get("cast_shadows"):
        return None
    if meta.get("decal") or meta.get("backdrop"):
        return None
    if meta.get("needs_blend") and not meta.get("alpha_test"):
        return None
    if float(meta.get("upward", 0.0)) >= 0.9:
        return None

    r = float(radius or meta.get("radius", 0.0) or 0.0)

    # mode == "full"
    if r > FULL_SHADOW_MAX_RADIUS:
        return None
    if meta.get("alpha_test"):
        if meta.get("rf2_material") in cutouts:
            return ("Texture", ams_shadow_map_size(r, kind="Texture"))
        return None
    return ("Solid", ams_shadow_map_size(r, kind="Solid"))


def _shadow_caster_cap(mode):
    if mode == "off":
        return 0
    if mode == "baked":
        return BAKED_DYNAMIC_SHADOW_MAX_CASTERS
    return FULL_SHADOW_MAX_CASTERS


def _load_aiw_main_waypoints_xyz_width(aiw_path):
    """Return ``(xyz_Nx3, half_width_N)`` numpy arrays for main AIW waypoints."""
    if not aiw_path or not os.path.isfile(aiw_path):
        return None, None
    import numpy as np

    with open(aiw_path, encoding="utf-8", errors="replace") as f:
        txt = f.read()

    main_pts = []
    main_hw = []
    all_pts = []
    all_hw = []
    for blk in txt.split("wp_pos=")[1:]:
        pm = re.match(r"\(([-\d.]+),([-\d.]+),([-\d.]+)\)", blk)
        if not pm:
            continue
        pt = (float(pm.group(1)), float(pm.group(2)), float(pm.group(3)))
        wm = re.search(r"wp_width=\(([-\d.]+),([-\d.]+),", blk)
        hw = max(float(wm.group(1)), float(wm.group(2))) if wm else 6.0
        hw = max(4.0, min(14.0, hw))
        all_pts.append(pt)
        all_hw.append(hw)
        if "wp_branchID=(0)" in blk:
            main_pts.append(pt)
            main_hw.append(hw)

    pts = main_pts if main_pts else all_pts
    hws = main_hw if main_hw else all_hw
    if not pts:
        return None, None
    return np.asarray(pts, dtype=np.float64), np.asarray(hws, dtype=np.float64)


def apply_overhead_bridge_casters(exported, gmt_dir=None, aiw_path=None,
                                  src_name_map=None,
                                  max_casters=BAKED_BRIDGE_SHADOW_MAX_CASTERS):
    """Assign live size-adaptive ``(Dynamic, Solid, W, H)`` casters to overhead bridges.

    Used in ``track_shadows=baked`` and ``track_shadows=full`` modes so bridges,
    overpasses, tunnel roofs, and large sponsor/start gantries hanging over the
    track surface cast real-time shadows onto moving cars driving underneath
    (in gMotor 2.0, ``Static`` casters do not project onto cars; stock AMS1
    start gantries and overhead structures use ``Dynamic``). Heavy meshes
    exceeding ``SHADOW_PROXY_MIN_TRIS`` are subsequently offloaded to low-poly
    ``ShadowObject`` proxy GMTs by ``stage_shadow_proxies``.
    """
    cap = max(0, int(max_casters))
    if not gmt_dir or not aiw_path or cap <= 0:
        return {"bridges": 0, "dropped": 0}
    wps, hws = _load_aiw_main_waypoints_xyz_width(aiw_path)
    if wps is None or len(wps) == 0:
        return {"bridges": 0, "dropped": 0}

    import gmt_rf1
    import numpy as np

    src_map = src_name_map or {}
    wpx = wps[:, 0]
    wpy = wps[:, 1]
    wpz = wps[:, 2]
    max_hw = float(np.max(hws))

    detected = []
    for idx, row in enumerate(exported):
        if not row.get("render", True) or row.get("timing"):
            continue
        meta = row.get("_meta")
        if meta is None or not meta.get("render", True) or not meta.get("cast_shadows"):
            continue
        if meta.get("decal") or meta.get("backdrop"):
            continue
        if meta.get("alpha_test") or meta.get("needs_blend"):
            continue
        if is_tree_or_grass_object(meta, row=row):
            continue

        r = float(row.get("radius") or meta.get("radius") or 0.0)
        t = int(row.get("tris") or meta.get("tris") or 0)
        if r > OVERHEAD_BRIDGE_MAX_RADIUS or t > OVERHEAD_BRIDGE_MAX_TRIS:
            continue

        gmt_name = row.get("gmt") or ""
        src_file = src_map.get(gmt_name.lower(), gmt_name)
        if not src_file:
            continue
        src_path = os.path.join(gmt_dir, src_file)
        bbox = gmt_rf1.gmt_bbox_xyz(src_path)
        if bbox is None:
            continue
        xmin, xmax, ymin, ymax, zmin, zmax = bbox
        est_r = 0.5 * ((xmax - xmin) ** 2 + (ymax - ymin) ** 2 + (zmax - zmin) ** 2) ** 0.5
        eff_r = r if r > 0.0 else est_r
        if eff_r > OVERHEAD_BRIDGE_MAX_RADIUS:
            continue

        near_mask = (
            (wpx >= xmin - max_hw) & (wpx <= xmax + max_hw)
            & (wpz >= zmin - max_hw) & (wpz <= zmax + max_hw)
            & (ymax >= wpy + OVERHEAD_BRIDGE_MIN_HEIGHT)
            & (ymin <= wpy + OVERHEAD_BRIDGE_MAX_HEIGHT)
        )
        if not np.any(near_mask):
            continue

        geom = gmt_rf1.gmt_triangles_xyz(src_path)
        if geom is None:
            continue
        pos, tris = geom
        if len(tris) == 0 or len(tris) > OVERHEAD_BRIDGE_MAX_TRIS:
            continue

        nw = wps[near_mask]
        nhw = hws[near_mask]
        p0 = pos[tris[:, 0]].astype(np.float64)
        p1 = pos[tris[:, 1]].astype(np.float64)
        p2 = pos[tris[:, 2]].astype(np.float64)
        tc = (p0 + p1 + p2) / 3.0
        areas = 0.5 * np.linalg.norm(np.cross(p1 - p0, p2 - p0), axis=1)

        ov_mask = np.zeros(len(tc), dtype=bool)
        for s0 in range(0, len(tc), 4096):
            c = tc[s0:s0 + 4096]
            d2 = (c[:, None, 0] - nw[None, :, 0]) ** 2 + (c[:, None, 2] - nw[None, :, 2]) ** 2
            j = np.argmin(d2, axis=1)
            dist = np.sqrt(d2[np.arange(len(c)), j])
            dy = c[:, 1] - nw[j, 1]
            ov_mask[s0:s0 + 4096] = (
                (dist <= nhw[j])
                & (dy >= OVERHEAD_BRIDGE_MIN_HEIGHT)
                & (dy <= OVERHEAD_BRIDGE_MAX_HEIGHT)
            )
        if not np.any(ov_mask):
            continue

        ov_area = float(areas[ov_mask].sum())
        if ov_area < OVERHEAD_BRIDGE_MIN_AREA:
            continue
        ov_verts = pos[tris[ov_mask]].reshape(-1, 3)
        span_xz = float(np.hypot(
            float(ov_verts[:, 0].max() - ov_verts[:, 0].min()),
            float(ov_verts[:, 2].max() - ov_verts[:, 2].min()),
        ))
        if span_xz < OVERHEAD_BRIDGE_MIN_SPAN:
            continue

        map_size = ams_shadow_map_size(eff_r, kind="Solid", min_size=128)
        detected.append((-ov_area, -span_xz, idx, row, map_size))

    detected.sort(key=lambda item: (item[0], item[1], item[2]))
    kept = detected[:cap]
    for _neg_area, _neg_span, _idx, row, map_size in kept:
        row["shadow"] = ("Solid", map_size, "Dynamic")
        row["shadow_receiver"] = False
        row["_bridge_caster"] = True
    return {"bridges": len(kept), "dropped": max(0, len(detected) - len(kept))}


def apply_near_track_structure_casters(exported, gmt_dir=None, aiw_path=None,
                                       src_name_map=None,
                                       max_casters=BAKED_DYNAMIC_SHADOW_MAX_CASTERS):
    """Assign live size-adaptive ``(Dynamic, Solid, W, H)`` casters to near-track buildings.

    Used in ``track_shadows=baked`` and ``track_shadows=full`` modes after
    ``apply_overhead_bridge_casters`` so pit buildings, grandstands, marshal
    towers, and tall trackside walls close to the road cast dynamic shadows
    onto both moving cars and the tarmac. In ``baked`` mode these promoted
    structures are skipped from static vertex-color baking to avoid
    double-darkening the tarmac.
    """
    cap = max(0, int(max_casters))
    existing = sum(
        1 for row in exported
        if _is_dynamic_shadow(row.get("shadow"))
        and row.get("render", True)
        and not row.get("timing")
    )
    remaining = max(0, cap - existing)
    if not gmt_dir or not aiw_path or remaining <= 0:
        return {"structures": 0, "dropped": 0, "existing": existing, "cap": cap}

    wps, hws = _load_aiw_main_waypoints_xyz_width(aiw_path)
    if wps is None or len(wps) == 0:
        return {"structures": 0, "dropped": 0, "existing": existing, "cap": cap}

    import gmt_rf1
    import numpy as np

    src_map = src_name_map or {}
    wpx = wps[:, 0]
    wpy = wps[:, 1]
    wpz = wps[:, 2]

    detected = []
    for idx, row in enumerate(exported):
        if _is_dynamic_shadow(row.get("shadow")):
            continue
        if not row.get("render", True) or row.get("timing"):
            continue
        meta = row.get("_meta")
        if meta is None or not meta.get("render", True) or not meta.get("cast_shadows"):
            continue
        if meta.get("decal") or meta.get("backdrop"):
            continue
        if meta.get("alpha_test") or meta.get("needs_blend"):
            continue
        if is_tree_or_grass_object(meta, row=row):
            continue
        if meta.get("ground_like"):
            continue
        if float(meta.get("upward", 0.0)) >= 0.7:
            continue
        mat_prefix = str(meta.get("rf2_material", "")).split("_", 1)[0].lower()
        if mat_prefix in DRIVABLE_PREFIXES:
            continue

        r = float(row.get("radius") or meta.get("radius") or 0.0)
        t = int(row.get("tris") or meta.get("tris") or 0)
        if r > NEAR_TRACK_STRUCTURE_MAX_RADIUS or t > NEAR_TRACK_STRUCTURE_MAX_TRIS:
            continue

        gmt_name = row.get("gmt") or ""
        src_file = src_map.get(gmt_name.lower(), gmt_name)
        if not src_file:
            continue
        src_path = os.path.join(gmt_dir, src_file)
        bbox = gmt_rf1.gmt_bbox_xyz(src_path)
        if bbox is None:
            continue
        xmin, xmax, ymin, ymax, zmin, zmax = bbox
        est_r = 0.5 * ((xmax - xmin) ** 2 + (ymax - ymin) ** 2 + (zmax - zmin) ** 2) ** 0.5
        eff_r = r if r > 0.0 else est_r
        if eff_r > NEAR_TRACK_STRUCTURE_MAX_RADIUS:
            continue

        span_y = ymax - ymin
        if span_y < NEAR_TRACK_STRUCTURE_MIN_SPAN_Y:
            continue

        dx = np.maximum(0.0, np.maximum(xmin - wpx, wpx - xmax))
        dz = np.maximum(0.0, np.maximum(zmin - wpz, wpz - zmax))
        center_dists = np.sqrt(dx * dx + dz * dz)
        edge_dists = np.maximum(0.0, center_dists - hws)
        best_j = int(np.argmin(edge_dists))
        edge_dist = float(edge_dists[best_j])
        if edge_dist > NEAR_TRACK_STRUCTURE_MAX_DIST:
            continue

        road_y = float(wpy[best_j])
        height_above_road = ymax - road_y
        if height_above_road < NEAR_TRACK_STRUCTURE_MIN_HEIGHT:
            continue
        if ymin > road_y + OVERHEAD_BRIDGE_MAX_HEIGHT:
            continue

        max_reach = min(NEAR_TRACK_STRUCTURE_MAX_DIST, max(10.0, height_above_road * 2.5))
        if edge_dist > max_reach:
            continue

        horiz_extent = float(np.hypot(xmax - xmin, zmax - zmin))
        score = (
            min(height_above_road, 25.0) * (min(max(horiz_extent, 2.0), 60.0) ** 0.5)
        ) / (edge_dist + 6.0)
        map_size = ams_shadow_map_size(eff_r, kind="Solid", min_size=128)
        detected.append((-score, edge_dist, idx, row, map_size))

    detected.sort(key=lambda item: (item[0], item[1], item[2]))
    kept = detected[:remaining]
    for _neg_score, _edge_dist, _idx, row, map_size in kept:
        row["shadow"] = ("Solid", map_size, "Dynamic")
        row["shadow_receiver"] = False
        row["_structure_caster"] = True
    return {
        "structures": len(kept),
        "dropped": max(0, len(detected) - len(kept)),
        "existing": existing,
        "cap": cap,
    }


def format_shadow_caster(sc):
    """Format a ``row["shadow"]`` tuple into an AMS1 ``ShadowCaster=(...)`` tag."""
    if not sc:
        return ""
    if len(sc) >= 3:
        kind, size, cast_mode = sc[0], sc[1], sc[2]
    else:
        kind, size = sc[0], sc[1]
        cast_mode = "Static"
    return "ShadowCaster=(%s, %s, %d, %d)" % (cast_mode, kind, size, size)


def format_shadow_object(sc):
    """Format a shadow tuple into an AMS1 invisible ``ShadowObject=(...)`` tag."""
    if not sc:
        return ""
    if len(sc) >= 3:
        kind, size, cast_mode = sc[0], sc[1], sc[2]
    else:
        kind, size = sc[0], sc[1]
        cast_mode = "Static"
    return "ShadowObject=(%s, %s, %d, %d)" % (cast_mode, kind, size, size)


def stage_shadow_proxies(exported, gmt_dir, stage_gmts_dir, used_instances,
                         src_name_map=None,
                         min_tris=SHADOW_PROXY_MIN_TRIS,
                         target_tris=SHADOW_PROXY_TARGET_TRIS,
                         max_shadow_range=DEFAULT_MAX_SHADOW_RANGE):
    """Build low-poly ``ShadowObject`` proxy GMTs for heavy ``Solid`` casters.

    Heavy bridges, grandstands, and pit buildings (> ``min_tris`` triangles)
    are decimated into lightweight invisible AMS1/rF1 v2.20 proxy GMTs named
    ``<stem>_shobj.gmt``. The visual mesh drops its ``ShadowCaster`` tag (so
    its CPU ``FaceData``/``NormalData`` can be stripped), while the proxy emits
    a ``ShadowObject=(...)`` `.scn` block aligned to ``max_shadow_range``.
    Returns ``(scn_blocks, stats)``.
    """
    blocks = []
    stats = {"proxies": 0, "orig_tris": 0, "proxy_tris": 0}
    if not gmt_dir or not stage_gmts_dir:
        return blocks, stats

    import gmt_rf1

    src_map = src_name_map or {}
    threshold = max(0, int(min_tris))
    lod_out = float(max_shadow_range)
    used_files = {r["gmt"].lower() for r in exported if r.get("gmt")}

    for row in exported:
        sc = row.get("shadow")
        if not sc or str(sc[0]).strip().lower() != "solid":
            continue
        if not row.get("render", True) or row.get("timing"):
            continue
        meta = row.get("_meta") or {}
        tri_count = int(row.get("tris") or meta.get("tris") or 0)
        gmt_name = row.get("gmt") or ""
        src_file = src_map.get(gmt_name.lower(), gmt_name)
        if not src_file:
            continue
        src_path = os.path.join(gmt_dir, src_file)
        if not os.path.isfile(src_path):
            continue
        if tri_count <= threshold:
            if tri_count > 0:
                continue
            geom = gmt_rf1.gmt_triangles_xyz(src_path)
            if geom is None or len(geom[1]) <= threshold:
                continue
            tri_count = len(geom[1])

        base_stem = os.path.splitext(gmt_name)[0]
        # Reserve space for _shobj suffix inside AMS1's 31-char Instance= limit.
        max_prefix = 31 - len(SHADOW_PROXY_SUFFIX)
        raw_stem = (
            re.sub(r"[^A-Za-z0-9_]", "_", base_stem).strip("_")[:max_prefix]
            or "shadow"
        )
        cand_inst = instance_identifier(raw_stem + SHADOW_PROXY_SUFFIX, used_instances)
        if not cand_inst.endswith(SHADOW_PROXY_SUFFIX):
            h = hashlib.sha1(base_stem.encode("utf-8")).hexdigest()[:8]
            cand_inst = instance_identifier(
                "%s_%s%s" % (raw_stem[:max(1, max_prefix - 9)], h, SHADOW_PROXY_SUFFIX),
                used_instances,
            )
        proxy_gmt = cand_inst + ".gmt"
        idx = 2
        while proxy_gmt.lower() in used_files:
            tag = "_%d%s" % (idx, SHADOW_PROXY_SUFFIX)
            cand_inst = instance_identifier(
                raw_stem[:max(1, 31 - len(tag))] + tag, used_instances
            )
            proxy_gmt = cand_inst + ".gmt"
            idx += 1
        used_files.add(proxy_gmt.lower())

        built = gmt_rf1.build_shadow_proxy_rf1_gmt(
            src_path,
            cand_inst,
            target_max_tris=target_tris,
            lod_out=lod_out,
        )
        if built is None:
            continue
        proxy_bytes, proxy_tris = built
        os.makedirs(stage_gmts_dir, exist_ok=True)
        with open(os.path.join(stage_gmts_dir, proxy_gmt), "wb") as f:
            f.write(proxy_bytes)

        row["shadow_proxy"] = {
            "gmt": proxy_gmt,
            "instance": cand_inst,
            "shadow": sc,
            "orig_tris": tri_count,
            "tris": proxy_tris,
        }
        row["shadow"] = None
        row["shadow_receiver"] = False
        blocks.append(
            "Instance=%s\n{\n"
            "  MeshFile=%s CollTarget=False HATTarget=False %s LODIn=(0.0) LODOut=(%.1f)\n}\n"
            % (cand_inst, proxy_gmt, format_shadow_object(sc), lod_out)
        )
        stats["proxies"] += 1
        stats["orig_tris"] += tri_count
        stats["proxy_tris"] += proxy_tris

    return blocks, stats


def _bbox_aiw_dist_xz(bbox, wpx, wpz):
    """Minimum 2D XZ distance in meters from an axis-aligned bbox to AIW waypoints."""
    import numpy as np

    x0, x1, z0, z1 = bbox
    dx = np.maximum(0.0, np.maximum(x0 - wpx, wpx - x1))
    dz = np.maximum(0.0, np.maximum(z0 - wpz, wpz - z1))
    return float(np.sqrt(np.min(dx * dx + dz * dz)))


def apply_shadow_receiver_budget(exported, gmt_dir=None, aiw_path=None,
                                 src_name_map=None,
                                 max_receivers=MAX_SHADOW_RECEIVERS):
    """Cap ``ShadowReceiver=True`` instances to AMS1-tuned limits (<= 600)."""
    cap = max(0, int(max_receivers))
    candidates = [
        row for row in exported
        if row.get("shadow_receiver")
        and row.get("render", True)
        and not row.get("timing")
    ]
    total = len(candidates)
    if total <= cap:
        return {"candidates": total, "kept": total, "dropped": 0, "cap": cap}

    if cap <= 0:
        for row in candidates:
            row["shadow_receiver"] = False
        return {"candidates": total, "kept": 0, "dropped": total, "cap": 0}

    wpx = wpz = None
    wps = load_aiw_waypoints_xz(aiw_path) if aiw_path else []
    if wps:
        import numpy as np

        step = max(1, len(wps) // 600)
        wp_arr = np.asarray(wps[::step], dtype=np.float64)
        wpx = wp_arr[:, 0]
        wpz = wp_arr[:, 1]

    src_map = src_name_map or {}
    gmt_rf1_mod = None
    if wpx is not None and gmt_dir:
        import gmt_rf1 as gmt_rf1_mod

    scored = []
    for idx, row in enumerate(candidates):
        meta = row.get("_meta") or {}
        mat_prefix = str(meta.get("rf2_material", "")).split("_", 1)[0].lower()
        is_road = (
            mat_prefix in ROAD_RECEIVER_PREFIXES
            or (
                bool(meta.get("track_surface"))
                and (bool(meta.get("ground_like")) or float(meta.get("upward", 0.0)) >= 0.7)
            )
        )
        is_phys = bool(row.get("physical"))
        tier = 0 if is_road else (1 if is_phys else 2)

        dist = row.get("aiw_dist")
        if dist is None and wpx is not None and gmt_rf1_mod is not None:
            gmt_name = row.get("gmt") or ""
            src_file = src_map.get(gmt_name.lower(), gmt_name)
            if src_file:
                bbox = gmt_rf1_mod.gmt_bbox_xz(os.path.join(gmt_dir, src_file))
                if bbox is not None:
                    dist = _bbox_aiw_dist_xz(bbox, wpx, wpz)

        if dist is not None:
            key = (tier, 0, float(dist), idx)
        else:
            key = (tier, 1, -float(row.get("radius") or 0.0), idx)
        scored.append((key, row))

    scored.sort(key=lambda item: item[0])
    for _key, row in scored[cap:]:
        row["shadow_receiver"] = False
    return {"candidates": total, "kept": cap, "dropped": total - cap, "cap": cap}


def apply_shadow_caster_budget(exported, mode="baked", gmt_dir=None,
                               aiw_path=None, src_name_map=None,
                               max_casters=None):
    """Prioritize and cap ``row["shadow"]`` entries to fit gMotor 2.0's shadow pool."""
    cap = _shadow_caster_cap(mode) if max_casters is None else max(0, int(max_casters))
    candidates = [
        row for row in exported
        if row.get("shadow") is not None
        and row.get("render", True)
        and not row.get("timing")
    ]
    total_candidates = len(candidates)
    if total_candidates == 0:
        return {"candidates": 0, "kept": 0, "dropped": 0, "dropped_far_trees": 0, "cap": cap}

    if cap <= 0:
        for row in candidates:
            row["shadow"] = None
        return {
            "candidates": total_candidates,
            "kept": 0,
            "dropped": total_candidates,
            "dropped_far_trees": 0,
            "cap": 0,
        }

    wpx = wpz = None
    wps = load_aiw_waypoints_xz(aiw_path) if aiw_path else []
    if wps:
        import numpy as np

        step = max(1, len(wps) // 600)
        wp_arr = np.asarray(wps[::step], dtype=np.float64)
        wpx = wp_arr[:, 0]
        wpz = wp_arr[:, 1]

    src_map = src_name_map or {}
    gmt_rf1_mod = None
    if wpx is not None and gmt_dir:
        import gmt_rf1 as gmt_rf1_mod

    scored = []
    dropped_far_trees = 0
    for idx, row in enumerate(candidates):
        sc = row["shadow"]
        meta = row.get("_meta") or {}
        is_tree = (
            sc[0] == "Texture"
            or is_tree_or_grass_object(meta, row=row)
            or bool(meta.get("alpha_test"))
        )
        dist = row.get("aiw_dist")
        if dist is None and wpx is not None and gmt_rf1_mod is not None:
            gmt_name = row.get("gmt") or ""
            src_file = src_map.get(gmt_name.lower(), gmt_name)
            if src_file:
                bbox = gmt_rf1_mod.gmt_bbox_xz(os.path.join(gmt_dir, src_file))
                if bbox is not None:
                    dist = _bbox_aiw_dist_xz(bbox, wpx, wpz)

        if is_tree and dist is not None and float(dist) > NEAR_TRACK_TREE_SHADOW_DIST:
            row["shadow"] = None
            dropped_far_trees += 1
            continue

        r = max(1.0, float(row.get("radius") or meta.get("radius") or 0.0))
        if row.get("_bridge_caster"):
            priority_tier = 0
        elif _is_dynamic_shadow(sc):
            priority_tier = 1
        else:
            priority_tier = 2
        if dist is not None:
            eff_r = min(r, 25.0) if is_tree else min(r, 80.0)
            kind_weight = 0.70 if is_tree else 1.0
            score = kind_weight * (eff_r ** 0.7) / (float(dist) + 15.0)
            key = (priority_tier, 0, -score, float(dist), -r, idx)
        else:
            key = (priority_tier, 1, 1 if is_tree else 0, -min(r, 80.0), 0.0, idx)
        scored.append((key, row))

    scored.sort(key=lambda item: item[0])
    kept = len(scored)
    if kept > cap:
        for _key, row in scored[cap:]:
            row["shadow"] = None
        kept = cap

    return {
        "candidates": total_candidates,
        "kept": kept,
        "dropped": total_candidates - kept,
        "dropped_far_trees": dropped_far_trees,
        "cap": cap,
    }


def ams_lod_range(meta, row):
    """Return ``(lod_in, lod_out)`` for an AMS1 .scn instance to aid distance culling.

    Preserves AC's explicit LODIn/LODOut when set; otherwise applies stock-like
    distance culling to grass, foliage cutouts, and small non-ground props
    while keeping roads, terrain, and backdrops visible to the horizon.
    """
    lin = float(row.get("lod_in") or 0.0)
    lout = float(row.get("lod_out") or 0.0)
    if lout > 0.0:
        return lin, lout
    if meta is None or row.get("physical") or meta.get("backdrop"):
        return 0.0, 0.0
    if meta.get("ground_like") or (meta.get("track_surface") and float(meta.get("upward", 0.0)) >= 0.7):
        return 0.0, 0.0
    shader = meta.get("shader") or ""
    r = float(row.get("radius") or meta.get("radius") or 0.0)
    if shader == "ksGrass":
        return 0.0, 250.0
    if (shader == "ksTree" or meta.get("alpha_test")) and 0.0 < r <= 300.0:
        return 0.0, 800.0
    if 0.0 < r <= 30.0:
        return 0.0, 600.0
    return 0.0, 0.0


LOADING_SIZE = (1920, 1080)
LOADING_FIT = (1536, 820)
MINI_SIZE = (252, 249)
MINI_FIT = (216, 213)
MAX_DECODE_DIM = 2048


def _png_dimensions(path):
    try:
        with open(path, "rb") as f:
            head = f.read(24)
    except OSError:
        return None
    if len(head) >= 24 and head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR":
        return struct.unpack_from(">II", head, 16)
    return None


def _run_texconv(command, description):
    result = subprocess.run(
        command, capture_output=True, text=True, errors="replace"
    )
    if result.returncode:
        details = (result.stdout or "") + (result.stderr or "")
        raise RuntimeError("texconv failed %s:\n%s" % (description, details[-2000:]))


def _read_tga_bgra(path):
    import numpy as np

    with open(path, "rb") as f:
        data = f.read()
    if len(data) < 18:
        raise RuntimeError("truncated TGA image: %s" % path)
    id_len = data[0]
    img_type = data[2]
    width, height = struct.unpack_from("<HH", data, 12)
    bpp = data[16]
    descriptor = data[17]
    if img_type != 2 or bpp not in (24, 32) or not width or not height:
        raise RuntimeError(
            "unsupported TGA format in %s (type=%d, bpp=%d, %dx%d)"
            % (path, img_type, bpp, width, height)
        )
    channels = bpp // 8
    start = 18 + id_len
    need = width * height * channels
    if len(data) < start + need:
        raise RuntimeError("truncated TGA pixel data: %s" % path)
    pixels = np.frombuffer(
        data, dtype=np.uint8, count=need, offset=start
    ).reshape(height, width, channels)
    if (descriptor & 0x20) == 0:
        pixels = pixels[::-1]
    if channels == 3:
        bgra = np.empty((height, width, 4), dtype=np.uint8)
        bgra[:, :, :3] = pixels
        bgra[:, :, 3] = 255
        return bgra
    return pixels.copy()


def _write_tga_bgra(path, bgra, bottom_up=True):
    import numpy as np

    height, width, channels = bgra.shape
    if channels != 4:
        raise ValueError("expected 4-channel BGRA image, got %d" % channels)
    descriptor = 8 if bottom_up else 40
    header = struct.pack(
        "<BBBHHBHHHHBB", 0, 0, 2, 0, 0, 0, 0, 0, width, height, 32, descriptor
    )
    body = bgra[::-1] if bottom_up else bgra
    with open(path, "wb") as f:
        f.write(header)
        f.write(np.ascontiguousarray(body, dtype=np.uint8).tobytes())


def _dilate_track(bgra, radius):
    """Slightly thicken thin transparent track maps so they survive downscaling."""
    import numpy as np

    if radius <= 0:
        return bgra
    out = bgra.copy()
    height, width, _ = bgra.shape
    for _ in range(radius):
        padded = np.pad(out, ((1, 1), (1, 1), (0, 0)), mode="edge")
        best = out.copy()
        best_score = (
            best[:, :, 3].astype(np.int32) * 768
            + best[:, :, 0].astype(np.int32)
            + best[:, :, 1].astype(np.int32)
            + best[:, :, 2].astype(np.int32)
        )
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dy == 0 and dx == 0:
                    continue
                nb = padded[1 + dy:1 + dy + height, 1 + dx:1 + dx + width]
                nb_score = (
                    nb[:, :, 3].astype(np.int32) * 768
                    + nb[:, :, 0].astype(np.int32)
                    + nb[:, :, 1].astype(np.int32)
                    + nb[:, :, 2].astype(np.int32)
                )
                mask = nb_score > best_score
                best[mask] = nb[mask]
                best_score[mask] = nb_score[mask]
        out = best
    return out


def _resize_tga_bgra(bgra, width, height, texconv, temp_dir, tag):
    src_path = os.path.join(temp_dir, tag + "_src.tga")
    out_dir = os.path.join(temp_dir, tag + "_out")
    os.makedirs(out_dir, exist_ok=True)
    _write_tga_bgra(src_path, bgra, bottom_up=False)
    _run_texconv(
        [texconv, "-y", "-ft", "tga", "-f", "B8G8R8A8_UNORM",
         "-w", str(width), "-h", str(height), "-o", out_dir, src_path],
        "resizing %s" % tag,
    )
    resized_path = os.path.join(out_dir, tag + "_src.TGA")
    if not os.path.isfile(resized_path):
        raise RuntimeError("texconv did not produce %s" % resized_path)
    return _read_tga_bgra(resized_path)


def _loading_background(width=LOADING_SIZE[0], height=LOADING_SIZE[1]):
    """Dark charcoal radial-gradient canvas matching AMS1's loading screen style."""
    import numpy as np

    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    dist = np.sqrt(
        ((xx - width * 0.5) / (width * 0.55)) ** 2
        + ((yy - height * 0.5) / (height * 0.65)) ** 2
    )
    val = np.clip(32.0 - 22.0 * np.clip(dist, 0.0, 1.0), 10.0, 32.0).astype(np.uint8)
    canvas = np.empty((height, width, 4), dtype=np.uint8)
    canvas[:, :, 0] = val
    canvas[:, :, 1] = val
    canvas[:, :, 2] = val
    canvas[:, :, 3] = 255
    return canvas


def stage_menu_images(preview, layout_dir, layout, texconv):
    """Create the 252x249 TGA minimap and 1920x1080 JPEG loading screen for AMS.

    Preserves the aspect ratio of AC track maps (``map.png`` / ``outline.png``)
    and previews, crops transparent borders, composites onto an AMS1-style dark
    16:9 canvas for ``<layout>_loading.jpg``, and keeps transparency for
    ``<layout>mini.tga``.
    """
    import numpy as np

    if not preview:
        return 0
    if not os.path.isfile(preview):
        raise FileNotFoundError("track preview image not found: %s" % preview)

    with tempfile.TemporaryDirectory() as temp_dir:
        decode_cmd = [texconv, "-y", "-ft", "tga", "-f", "B8G8R8A8_UNORM"]
        dims = _png_dimensions(preview)
        if dims and max(dims) > MAX_DECODE_DIM:
            scale = MAX_DECODE_DIM / float(max(dims))
            decode_cmd += [
                "-w", str(max(1, int(round(dims[0] * scale)))),
                "-h", str(max(1, int(round(dims[1] * scale)))),
            ]
        decode_cmd += ["-o", temp_dir, preview]
        _run_texconv(decode_cmd, "decoding %s" % os.path.basename(preview))

        decoded = os.path.join(
            temp_dir, os.path.splitext(os.path.basename(preview))[0] + ".TGA"
        )
        if not os.path.isfile(decoded):
            raise RuntimeError("texconv did not produce %s" % decoded)

        bgra = _read_tga_bgra(decoded)
        alpha = bgra[:, :, 3]
        has_alpha = bool((alpha < 250).any() and (alpha > 16).any())
        if has_alpha:
            ys, xs = np.where(alpha > 8)
            if len(xs):
                bgra = bgra[ys.min():ys.max() + 1, xs.min():xs.max() + 1].copy()
            visible = bgra[bgra[:, :, 3] > 32]
            if len(visible):
                luma = (
                    0.114 * visible[:, 0]
                    + 0.587 * visible[:, 1]
                    + 0.299 * visible[:, 2]
                )
                if np.percentile(luma, 90) < 40.0:
                    bgra[:, :, :3] = 255 - bgra[:, :, :3]

        src_h, src_w = bgra.shape[:2]

        # 1. Loading screen: 1920x1080 JPEG on dark charcoal background.
        load_w, load_h = LOADING_SIZE
        fit_w, fit_h = LOADING_FIT
        load_scale = min(fit_w / float(src_w), fit_h / float(src_h))
        dst_w = max(1, int(round(src_w * load_scale)))
        dst_h = max(1, int(round(src_h * load_scale)))
        load_src = bgra
        if has_alpha and load_scale < 0.6:
            radius = min(3, max(1, int(round(0.7 / load_scale)) // 2))
            load_src = _dilate_track(bgra, radius)
        load_resized = _resize_tga_bgra(
            load_src, dst_w, dst_h, texconv, temp_dir, "loading"
        )
        canvas = _loading_background(load_w, load_h)
        x0 = (load_w - dst_w) // 2
        y0 = (load_h - dst_h) // 2
        if has_alpha:
            a = load_resized[:, :, 3:4].astype(np.float32) / 255.0
            bg = canvas[y0:y0 + dst_h, x0:x0 + dst_w, :3].astype(np.float32)
            fg = load_resized[:, :, :3].astype(np.float32)
            canvas[y0:y0 + dst_h, x0:x0 + dst_w, :3] = np.clip(
                fg * a + bg * (1.0 - a), 0.0, 255.0
            ).astype(np.uint8)
        else:
            canvas[y0:y0 + dst_h, x0:x0 + dst_w, :3] = load_resized[:, :, :3]

        load_tga = os.path.join(temp_dir, "loading_canvas.tga")
        _write_tga_bgra(load_tga, canvas, bottom_up=False)
        _run_texconv(
            [texconv, "-y", "-ft", "jpg", "-wicq", "0.92", "-o", temp_dir, load_tga],
            "creating %s_loading.jpg" % layout,
        )
        load_jpg = os.path.join(temp_dir, "loading_canvas.JPG")
        if not os.path.isfile(load_jpg):
            raise RuntimeError("texconv did not produce %s" % load_jpg)
        shutil.copy2(load_jpg, os.path.join(layout_dir, layout + "_loading.jpg"))

        # 2. Menu minimap: 252x249 32-bit bottom-up uncompressed TGA matching stock AMS1.
        mini_w, mini_h = MINI_SIZE
        mfit_w, mfit_h = MINI_FIT
        mini_scale = min(mfit_w / float(src_w), mfit_h / float(src_h))
        mdst_w = max(1, int(round(src_w * mini_scale)))
        mdst_h = max(1, int(round(src_h * mini_scale)))
        mini_src = bgra
        if has_alpha and mini_scale < 0.5:
            radius = min(4, max(1, int(round(1.0 / (mini_scale * 2.5)))))
            mini_src = _dilate_track(bgra, radius)
        mini_resized = _resize_tga_bgra(
            mini_src, mdst_w, mdst_h, texconv, temp_dir, "mini"
        )
        mini_canvas = np.zeros((mini_h, mini_w, 4), dtype=np.uint8)
        mx0 = (mini_w - mdst_w) // 2
        my0 = (mini_h - mdst_h) // 2
        mini_canvas[my0:my0 + mdst_h, mx0:mx0 + mdst_w] = mini_resized
        _write_tga_bgra(
            os.path.join(layout_dir, layout + "mini.tga"),
            mini_canvas,
            bottom_up=True,
        )
    return 2


def stage_mas_archives(source_dir, stage_dir, venue, dest_stem=None):
    src_names = (venue + ".mas", venue + "MAP.mas")
    sources = [os.path.join(source_dir, name) for name in src_names]
    present = [os.path.isfile(path) for path in sources]
    if any(present) and not all(present):
        raise RuntimeError("both %s and %s are required for MAS packaging" % src_names)
    if not all(present):
        return ""
    stem = dest_stem or venue
    dst_names = (stem + ".mas", stem + "MAP.mas")
    for source, name in zip(sources, dst_names):
        shutil.copy2(source, os.path.join(stage_dir, name))
    return "\n".join("MASFile=" + name for name in
                     (stem + ".MAS", stem + "MAP.MAS"))


SKY_ASSETS = (
    "SRPL_SKY3_DOME1.GMT",
    "SRPL_SKY3_SUN1.GMT",
)

RESERVED_HELPER_GMTS = frozenset({
    "skyboxi.gmt", "xpitin.gmt", "xpitout.gmt",
    "end_barrier_vis.gmt", "end_barrier_wall.gmt", "end_finish_vis.gmt",
})
END_BARRIER_TEXTURE = "end_barrier_rw.dds"
END_FINISH_TEXTURE = "end_finish_chk.dds"
BARRIER_MAT_PREFIXES = ("wall_", "twal_", "twall_", "grdr_", "safer_", "cwal_", "cmwl_", "cema_")
BARRIER_SURFACE_KEYS = ("WALL", "TYREWALL", "GUARDRAIL", "SAFER")
OFFROAD_MAT_PREFIXES = ("gras_", "grvl_", "dstg_", "dirt_", "sand_")
OFFROAD_SURFACE_KEYS = ("GRASS", "TERRAIN", "GRAVEL", "SAND", "DIRT")
# Oversized outer-terrain triangles (>50m) in AC 1GRASS_* / 1TERRAIN_* meshes
# and unreachable background terrain (>200m from the AIW racing line) bloat
# gMotor 2.0's 2D XZ HTree quadtree and can crash track loading on large tracks.
MAX_TERRAIN_HAT_SPAN = 50.0
FAR_OFFROAD_AIW_DIST = 200.0


def load_aiw_waypoints_xz(aiw_path):
    """Read ``(x, z)`` coordinates of all ``wp_pos`` waypoints from an AIW file."""
    if not aiw_path or not os.path.isfile(aiw_path):
        return []
    with open(aiw_path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    return [
        (float(m.group(1)), float(m.group(2)))
        for m in re.finditer(r"wp_pos=\(([-\d.]+),[-\d.]+,([-\d.]+)\)", text)
    ]


def far_offroad_gmts(gmt_dir, exported, aiw_path, max_dist=FAR_OFFROAD_AIW_DIST,
                     src_name_map=None):
    """Return lowercased staged GMT names of off-road terrain >``max_dist`` from AIW."""
    wps = load_aiw_waypoints_xz(aiw_path)
    if not wps or max_dist is None or max_dist <= 0.0:
        return set()
    import gmt_rf1
    try:
        import numpy as np
    except ImportError:
        np = None

    step = max(1, len(wps) // 600)
    sampled = wps[::step]
    thresh2 = float(max_dist) * float(max_dist)
    src_map = src_name_map or {}
    if np is not None:
        wp_arr = np.asarray(sampled, dtype=np.float64)
        wpx = wp_arr[:, 0]
        wpz = wp_arr[:, 1]
    far = set()
    for row in exported:
        if not is_offroad_terrain_row(row):
            continue
        staged_low = row["gmt"].lower()
        src_file = src_map.get(staged_low, row["gmt"])
        bbox = gmt_rf1.gmt_bbox_xz(os.path.join(gmt_dir, src_file))
        if bbox is None:
            continue
        x0, x1, z0, z1 = bbox
        if np is not None:
            dx = np.maximum(0.0, np.maximum(x0 - wpx, wpx - x1))
            dz = np.maximum(0.0, np.maximum(z0 - wpz, wpz - z1))
            min_d2 = float(np.min(dx * dx + dz * dz))
        else:
            min_d2 = min(
                (max(0.0, x0 - px, px - x1) ** 2 + max(0.0, z0 - pz, pz - z1) ** 2)
                for px, pz in sampled
            )
        if min_d2 > thresh2:
            far.add(staged_low)
    return far


def _surface_stem(row):
    meta = row.get("_meta") or {}
    surf = (meta.get("surface") or "").strip().upper()
    if surf:
        return re.sub(r"[^A-Z].*$", "", surf)
    raw = os.path.splitext(row.get("mesh") or row.get("gmt") or "")[0]
    return raw.lstrip("0123456789").upper()


def is_barrier_row(row):
    """Return True for vertical collision barriers (walls/guardrails/tyrewalls).

    Barriers stay CollTarget=True for vehicle impacts, but must be HATTarget=False
    so they never bloat AMS1's 2D XZ HTree or sit above pit stalls as fake ground.
    """
    if not row.get("physical") or row.get("timing"):
        return False
    meta = row.get("_meta") or {}
    rf2_mat = (meta.get("rf2_material") or "").lower()
    if rf2_mat.startswith(BARRIER_MAT_PREFIXES):
        return True
    stem = _surface_stem(row)
    return any(stem.startswith(k) for k in BARRIER_SURFACE_KEYS)


def is_offroad_terrain_row(row):
    """Return True for physical off-road terrain (grass/gravel/sand/dirt)."""
    if not row.get("physical") or row.get("timing") or is_barrier_row(row):
        return False
    meta = row.get("_meta") or {}
    rf2_mat = (meta.get("rf2_material") or "").lower()
    if rf2_mat.startswith(OFFROAD_MAT_PREFIXES):
        return True
    stem = _surface_stem(row)
    return any(stem.startswith(k) for k in OFFROAD_SURFACE_KEYS)


def disable_empty_hat_instances(scn_path, empty_gmts):
    """Clear CollTarget/HATTarget on instances whose GMT has 0 collision faces."""
    if not empty_gmts:
        return 0
    empty_low = {name.lower() for name in empty_gmts}
    with open(scn_path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    changed = 0

    def _patch(match):
        nonlocal changed
        head, body = match.group(1), match.group(2)
        if "Response=VEHICLE," in body:
            return match.group(0)
        mf = re.search(r"MeshFile=([^\s]+)", body)
        if mf and mf.group(1).lower() in empty_low and (
            "CollTarget=True" in body or "HATTarget=True" in body
        ):
            body = body.replace("CollTarget=True", "CollTarget=False")
            body = body.replace("HATTarget=True", "HATTarget=False")
            changed += 1
        return head + body + "}"

    updated = re.sub(r"(Instance=[^\r\n]+\r?\n\{)([^}]*)\}", _patch, text)
    if changed:
        write(scn_path, updated)
    return changed


def stage_skybox(stage_dir, locations, venue, skip_existing=False):
    """Stage AMS1's required skyboxi / CLOUDS / Sky hierarchy.

    Every stock AMS1 scene defines Instance=skyboxi; without it AMS1 crashes
    dereferencing a null Instance pointer on the first render frame and leaves
    daytime lighting at midnight black.
    """
    import gmt_rf1

    skybox_path = os.path.join(stage_dir, "skyboxi.gmt")
    if not (skip_existing and os.path.isfile(skybox_path)):
        with open(skybox_path, "wb") as f:
            f.write(gmt_rf1.make_skybox_rf1_gmt("skyboxi", "_invisible.dds"))

    import steam_paths

    found = {}
    search_roots = []
    for root in (locations, steam_paths.LOCATIONS):
        if root and os.path.isdir(root):
            norm = os.path.normcase(os.path.abspath(root))
            if norm not in {os.path.normcase(os.path.abspath(r)) for r in search_roots}:
                search_roots.append(root)

    wanted = {name.lower(): name for name in SKY_ASSETS}
    for root in search_roots:
        for entry in sorted(os.listdir(root)):
            if entry.casefold() == venue.casefold():
                continue
            folder = os.path.join(root, entry)
            if not os.path.isdir(folder):
                continue
            for name in os.listdir(folder):
                key = name.lower()
                if key in wanted and wanted[key] not in found:
                    src = os.path.join(folder, name)
                    if os.path.isfile(src):
                        found[wanted[key]] = src
            if len(found) == len(SKY_ASSETS):
                break
        if len(found) == len(SKY_ASSETS):
            break

    sky_meshes = []
    for asset in SKY_ASSETS:
        dst_asset = os.path.join(stage_dir, asset)
        if skip_existing and os.path.isfile(dst_asset):
            sky_meshes.append(
                "      MeshFile=%s CollTarget=False HATTarget=False ShadowReceiver=False LODIn=(0.0) LODOut=(1000000.0)"
                % asset
            )
            continue
        src = found.get(asset)
        if src:
            shutil.copy2(src, dst_asset)
            sky_meshes.append(
                "      MeshFile=%s CollTarget=False HATTarget=False ShadowReceiver=False LODIn=(0.0) LODOut=(1000000.0)"
                % asset
            )

    if not sky_meshes:
        sky_meshes.append(
            "      MeshFile=skyboxi.gmt CollTarget=False HATTarget=False Render=False"
        )

    return (
        "Instance=skyboxi\n"
        "{\n"
        "  Moveable=True\n"
        "  MeshFile=skyboxi.gmt CollTarget=False HATTarget=False Render=False\n"
        "  Instance=CLOUDS\n"
        "  {\n"
        "    Moveable=True\n"
        "    MeshFile=skyboxi.gmt CollTarget=False HATTarget=False Render=False\n"
        "    Instance=Sky\n"
        "    {\n"
        "      Moveable=True\n"
        + "\n".join(sky_meshes) + "\n"
        "    }\n"
        "  }\n"
        "}\n"
    )


RECENTER_MAX_ABS_Y = 400.0
RECENTER_MAX_CENTER_XZ = 1000.0

_AIW_POS3_RE = re.compile(
    r"(?<![A-Za-z_])(wp_pos|PitPos|Pos)=\(\s*([-+]?\d+(?:\.\d+)?)\s*,\s*([-+]?\d+(?:\.\d+)?)\s*,\s*([-+]?\d+(?:\.\d+)?)\s*\)"
)
_AIW_GARPOS_RE = re.compile(
    r"(?<![A-Za-z_])GarPos=\(\s*(\d+)\s*,\s*([-+]?\d+(?:\.\d+)?)\s*,\s*([-+]?\d+(?:\.\d+)?)\s*,\s*([-+]?\d+(?:\.\d+)?)\s*\)"
)
_CAM_POS3_RE = re.compile(
    r"(?<![A-Za-z_])(Position|ActivationLocation)=\(\s*([-+]?\d+(?:\.\d+)?)\s*,\s*([-+]?\d+(?:\.\d+)?)\s*,\s*([-+]?\d+(?:\.\d+)?)\s*\)"
)


def compute_origin_recenter_offset(aiw_path=None, gmt_dir=None,
                                   max_abs_y=RECENTER_MAX_ABS_Y,
                                   max_center_xz=RECENTER_MAX_CENTER_XZ):
    """Return ``(dx, dy, dz, stats)`` to recenter a far-off-origin or high-altitude layout.

    AMS1's ``SRPL_SKY3_DOME1.GMT`` is a 1000m-radius sphere centered at
    ``(0, 0, 0)`` with ``LODOut=10000m``, and gMotor 2.0's 32-bit float world
    transforms lose precision several kilometres from the origin. Tracks or
    sliced stages sitting far from ``(0, 0, 0)`` or beyond ``|Y| > 400m``
    (e.g. mountain passes like Fluela Pass at ``(7639, -1092, -4773)``) are
    shifted so their waypoint bounding-box center lies at ``(0, 0, 0)``.
    Returns ``(0.0, 0.0, 0.0, None)`` when no recentering is needed.
    """
    xs, ys, zs = [], [], []
    if aiw_path and os.path.isfile(aiw_path):
        try:
            with open(aiw_path, "r", encoding="utf-8", errors="replace") as f:
                txt = f.read()
            for m in _AIW_POS3_RE.finditer(txt):
                xs.append(float(m.group(2)))
                ys.append(float(m.group(3)))
                zs.append(float(m.group(4)))
        except OSError:
            pass
    if not xs and gmt_dir and os.path.isdir(gmt_dir):
        import gmt_rf1
        for fn in os.listdir(gmt_dir):
            if not fn.lower().endswith(".gmt"):
                continue
            bb = gmt_rf1.gmt_bbox_xyz(os.path.join(gmt_dir, fn))
            if bb:
                xs.extend((bb[0], bb[1]))
                ys.extend((bb[2], bb[3]))
                zs.extend((bb[4], bb[5]))
    if not xs:
        return (0.0, 0.0, 0.0, None)

    xmin, xmax = min(xs), max(xs)
    ymin, ymax = min(ys), max(ys)
    zmin, zmax = min(zs), max(zs)
    cx = 0.5 * (xmin + xmax)
    cy = 0.5 * (ymin + ymax)
    cz = 0.5 * (zmin + zmax)
    orig_max_y = max(abs(ymin), abs(ymax))
    orig_center_xz = (cx * cx + cz * cz) ** 0.5
    if orig_max_y <= float(max_abs_y) and orig_center_xz <= float(max_center_xz):
        return (0.0, 0.0, 0.0, None)

    dx = round(-cx, 3)
    dy = round(-cy, 3)
    dz = round(-cz, 3)
    new_max_y = max(abs(ymin + dy), abs(ymax + dy))
    return (
        dx, dy, dz,
        {
            "orig_center": (cx, cy, cz),
            "orig_max_y": orig_max_y,
            "new_max_y": new_max_y,
            "orig_center_xz": orig_center_xz,
        },
    )


def translate_aiw_text(text, dx, dy, dz):
    """Translate all world-space positions in an AMS1 ``.AIW`` text."""
    if dx == 0.0 and dy == 0.0 and dz == 0.0:
        return text

    def _sub_pos3(m):
        key = m.group(1)
        x = float(m.group(2)) + dx
        y = float(m.group(3)) + dy
        z = float(m.group(4)) + dz
        fmt = "%.4f" if key == "wp_pos" else "%.3f"
        return ("%s=(" + fmt + "," + fmt + "," + fmt + ")") % (key, x, y, z)

    def _sub_gar(m):
        slot = m.group(1)
        x = float(m.group(2)) + dx
        y = float(m.group(3)) + dy
        z = float(m.group(4)) + dz
        return "GarPos=(%s,%.3f,%.3f,%.3f)" % (slot, x, y, z)

    text = _AIW_POS3_RE.sub(_sub_pos3, text)
    text = _AIW_GARPOS_RE.sub(_sub_gar, text)
    return text


def translate_cam_text(text, dx, dy, dz):
    """Translate world positions in an AMS1 ``.cam`` text.

    AMS1/rF1 ``.cam`` files store world ``(x, y, z)`` as ``(x, -y, -z)``
    (see ``make_cam.to_cam_space``), so a world translation ``(dx, dy, dz)``
    shifts camera ``Position`` and ``ActivationLocation`` by ``(dx, -dy, -dz)``.
    """
    if dx == 0.0 and dy == 0.0 and dz == 0.0:
        return text

    def _sub_cam(m):
        key = m.group(1)
        x = float(m.group(2)) + dx
        y = float(m.group(3)) - dy
        z = float(m.group(4)) - dz
        return "%s=(%.6f, %.6f, %.6f)" % (key, x, y, z)

    return _CAM_POS3_RE.sub(_sub_cam, text)


def recenter_staged_layout(stage_root, gmt_subdir, layout):
    """Recenter a staged unencrypted layout near ``(0, 0, 0)`` if far off-origin.

    Only translates GMTs inside ``stage_root/<gmt_subdir>/`` plus
    ``stage_root/<layout>/<layout>.AIW`` and ``.cam``; shared root skybox GMTs
    (``skyboxi.gmt``, ``SRPL_SKY3_*.GMT``) remain centered at ``(0, 0, 0)``.
    """
    import gmt_rf1

    lay_dir = os.path.join(stage_root, layout)
    gmts_dir = os.path.join(stage_root, gmt_subdir)
    aiw_path = os.path.join(lay_dir, layout + ".AIW")
    cam_path = os.path.join(lay_dir, layout + ".cam")
    dx, dy, dz, stats = compute_origin_recenter_offset(
        aiw_path=aiw_path if os.path.isfile(aiw_path) else None,
        gmt_dir=gmts_dir if os.path.isdir(gmts_dir) else None,
    )
    if stats is None:
        return None

    n_gmts = 0
    if os.path.isdir(gmts_dir):
        for fn in os.listdir(gmts_dir):
            if not fn.lower().endswith(".gmt"):
                continue
            fpath = os.path.join(gmts_dir, fn)
            if gmt_rf1.translate_rf1_gmt_file(fpath, dx, dy, dz):
                n_gmts += 1

    if os.path.isfile(aiw_path):
        with open(aiw_path, "r", encoding="utf-8", errors="replace") as f:
            aiw_txt = f.read()
        write(aiw_path, translate_aiw_text(aiw_txt, dx, dy, dz))

    if os.path.isfile(cam_path):
        with open(cam_path, "r", encoding="utf-8", errors="replace") as f:
            cam_txt = f.read()
        write(cam_path, translate_cam_text(cam_txt, dx, dy, dz))

    stats["shift"] = (dx, dy, dz)
    stats["gmts"] = n_gmts
    return stats


def _pit_gate_corners(pos, perp, half_width=8.0, height=8.0,
                      left_width=None, right_width=None, below=1.0):
    x, y, z = pos
    px, _py, pz = perp
    plen = (px * px + pz * pz) ** 0.5 or 1.0
    px, pz = px / plen, pz / plen
    lw = half_width if left_width is None else left_width
    rw = half_width if right_width is None else right_width
    y0 = y - below
    y1 = y + height
    return (
        (x - px * lw, y0, z - pz * lw),
        (x + px * rw, y0, z + pz * rw),
        (x + px * rw, y1, z + pz * rw),
        (x - px * lw, y1, z - pz * lw),
    )


def _safe_gate_dims(pos, perp, main_wps, base_lw, base_rw, base_height, base_below,
                    min_w=1.8, exclude_idx=None, exclude_span=6):
    """Clamp gate left/right width and vertical span against nearby main-track lanes/decks.

    Prevents ``xpitin``/``xpitout`` (and multi-level ``xsector``) planes from
    extending sideways into an adjacent main track or poking vertically through
    an overhead/underlying bridge deck.
    """
    x, y, z = pos
    px, _py, pz = perp
    plen = (px * px + pz * pz) ** 0.5 or 1.0
    px, pz = px / plen, pz / plen
    fx, fz = -pz, px  # tangent perpendicular to perp=(px, pz)
    lw, rw = float(base_lw), float(base_rw)
    n = len(main_wps)
    for i, (mpos, mhalf) in enumerate(main_wps):
        if exclude_idx is not None and n > 0:
            diff = abs(i - exclude_idx)
            if min(diff, n - diff) <= exclude_span:
                continue
        mx, my, mz = mpos
        dx, dz = mx - x, mz - z
        if abs(my - y) <= 2.0:
            along = abs(dx * fx + dz * fz)
            if along <= 10.0:
                lat = dx * px + dz * pz
                # Stop at least (mhalf + 0.8 m) short of the main-track center.
                avail = abs(lat) - (float(mhalf) + 0.8)
                if lat < 0.0:
                    lw = min(lw, max(min_w, avail))
                else:
                    rw = min(rw, max(min_w, avail))
    reach_xz = max(lw, rw) + 3.0
    height = float(base_height)
    below = float(base_below)
    for i, (mpos, _mhalf) in enumerate(main_wps):
        if exclude_idx is not None and n > 0:
            diff = abs(i - exclude_idx)
            if min(diff, n - diff) <= exclude_span:
                continue
        mx, my, mz = mpos
        if ((mx - x) ** 2 + (mz - z) ** 2) ** 0.5 > reach_xz:
            continue
        dy = my - y
        if dy > 1.2:
            height = min(height, max(1.8, dy - 0.5))
        elif dy < -1.2:
            below = min(below, max(0.3, -dy - 0.5))
    return lw, rw, height, below


def stage_timing_gates(gmts_dir, aiw_path, end_barrier_path=None):
    """Generate vertical double-sided xfinish/xsector1/xsector2 RF1 GMTs from the AIW.

    On open point-to-point stages (when ``end_barrier_path`` carries
    ``finish_wp_idx`` / ``finish_pos``), ``xfinish.gmt`` is placed at the
    stage's finish line instead of ``wp[0]`` so a standing-start 1-lap race
    completes Lap 1 and records the stage finish time upon crossing the line.
    """
    if not aiw_path or not os.path.isfile(aiw_path):
        return 0
    import gmt_rf1

    with open(aiw_path, encoding="utf-8", errors="replace") as f:
        txt = f.read()
    main_wps = []   # (pos, perp, half_w, sector)
    pit_pts = []    # (x, y, z)
    for blk in txt.split("wp_pos=")[1:]:
        pm = re.match(r"\(([-\d.]+),([-\d.]+),([-\d.]+)\)", blk)
        if not pm:
            continue
        pos = tuple(float(v) for v in pm.groups())
        if "wp_branchID=(1)" in blk:
            pit_pts.append(pos)
            continue
        if "wp_branchID=(0)" not in blk:
            continue
        rm = re.search(r"wp_perp=\(([-\d.]+),([-\d.]+),([-\d.]+)\)", blk)
        wm = re.search(r"wp_width=\(([-\d.]+),([-\d.]+),", blk)
        sm = re.search(r"wp_score=\((\d+),", blk)
        perp = tuple(float(v) for v in rm.groups()) if rm else (1.0, 0.0, 0.0)
        half = max(float(wm.group(1)), float(wm.group(2))) if wm else 6.0
        sec = int(sm.group(1)) if sm else -1
        main_wps.append((pos, perp, half, sec))

    n = len(main_wps)
    if n < 3:
        return 0

    sec_idx = {}
    for i, (_pos, _perp, _half, sec) in enumerate(main_wps):
        if sec in (0, 1, 2) and sec not in sec_idx:
            sec_idx[sec] = i

    xfinish_idx = sec_idx.get(0, 0)
    is_open_finish = False
    if end_barrier_path and os.path.isfile(end_barrier_path):
        try:
            with open(end_barrier_path, "r", encoding="utf-8") as ef:
                eb = json.load(ef)
        except Exception:
            eb = {}
        f_idx = eb.get("finish_wp_idx")
        if f_idx is not None and 0 <= int(f_idx) < n:
            xfinish_idx = int(f_idx)
            is_open_finish = True
        elif eb.get("finish_pos"):
            fp = eb["finish_pos"]
            xfinish_idx = min(
                range(n),
                key=lambda k: (main_wps[k][0][0] - fp[0]) ** 2
                + (main_wps[k][0][2] - fp[2]) ** 2,
            )
            is_open_finish = True

    targets = (
        ("xfinish", xfinish_idx),
        ("xsector1", sec_idx.get(1, n // 3)),
        ("xsector2", sec_idx.get(2, (2 * n) // 3)),
    )
    main_pos_half = [(pos, half) for pos, _perp, half, _sec in main_wps]

    written = 0
    for name, idx in targets:
        pos, perp, half, _sec = main_wps[idx]
        x, y, z = pos
        px, _py, pz = perp
        plen = (px * px + pz * pz) ** 0.5 or 1.0
        px, pz = px / plen, pz / plen
        fx, fz = -pz, px  # track forward tangent perpendicular to perp
        left_w = max(20.0, half + 10.0)
        right_w = max(20.0, half + 10.0)
        if name == "xfinish" and not is_open_finish and pit_pts:
            for lx, ly, lz in pit_pts:
                if abs(ly - y) > 2.0:
                    continue
                dx, dz = lx - x, lz - z
                if abs(dx * fx + dz * fz) <= 30.0:
                    lat = dx * px + dz * pz
                    if lat < 0.0:
                        left_w = max(left_w, min(60.0, abs(lat) + 12.0))
                    else:
                        right_w = max(right_w, min(60.0, abs(lat) + 12.0))
        left_w, right_w, height, below = _safe_gate_dims(
            pos, (px, 0.0, pz), main_pos_half, left_w, right_w, 15.0, 3.0,
            min_w=max(2.5, half + 1.0), exclude_idx=idx, exclude_span=max(6, n // 30),
        )
        corners = _pit_gate_corners(
            pos, (px, 0.0, pz),
            left_width=left_w, right_width=right_w, below=below, height=height,
        )
        with open(os.path.join(gmts_dir, name + ".gmt"), "wb") as f:
            f.write(gmt_rf1.make_quad_rf1_gmt(name, corners, "_invisible.dds"))
        written += 1
    return written


def stage_pit_gates(stage_dir, aiw_path):
    """Stage AMS1's required xpitin.gmt and xpitout.gmt trigger gates.

    All 77 stock AMS1 tracks define Instance=xpitin and Instance=xpitout;
    without them AMS1 logs 'No pit-in/pit-out poly found' and crashes when
    spawning vehicles in the garage/pitlane. Places gates clear of the main
    track bracketing the pit boxes and clamps their width and vertical height
    so main-track or upper-deck cars never trigger false pit-entry events.
    """
    import gmt_rf1

    main_wps = []   # (pos, half_w)
    pit_wps = []    # (pos, perp)
    pit_boxes = []  # (x, y, z)
    if aiw_path and os.path.isfile(aiw_path):
        with open(aiw_path, encoding="utf-8", errors="replace") as f:
            txt = f.read()
        for pm in re.finditer(r"PitPos=\(([-\d.]+),([-\d.]+),([-\d.]+)\)", txt):
            pit_boxes.append(tuple(float(v) for v in pm.groups()))
        blocks = txt.split("wp_pos=")[1:]
        for blk in blocks:
            pm = re.match(r"\(([-\d.]+),([-\d.]+),([-\d.]+)\)", blk)
            if not pm:
                continue
            pos = tuple(float(v) for v in pm.groups())
            if "wp_branchID=(1)" in blk:
                rm = re.search(r"wp_perp=\(([-\d.]+),([-\d.]+),([-\d.]+)\)", blk)
                if rm:
                    perp = tuple(float(v) for v in rm.groups())
                    pit_wps.append((pos, perp))
            elif "wp_branchID=(0)" in blk:
                wm = re.search(r"wp_width=\(([-\d.]+),([-\d.]+),", blk)
                half = max(float(wm.group(1)), float(wm.group(2))) if wm else 4.0
                main_wps.append((pos, half))

    def _same_level_main_dist(pos):
        if not main_wps:
            return 999.0
        px, py, pz = pos
        best = 999.0
        for (mx, my, mz), mhalf in main_wps:
            if abs(my - py) <= 2.0:
                d = ((mx - px) ** 2 + (mz - pz) ** 2) ** 0.5 - mhalf
                if d < best:
                    best = d
        return best

    if len(pit_wps) >= 2:
        in_idx, out_idx = 0, len(pit_wps) - 1
        if pit_boxes and len(pit_wps) >= 4:
            box_idxs = [
                min(
                    range(len(pit_wps)),
                    key=lambda j: (pit_wps[j][0][0] - bx) ** 2
                    + (pit_wps[j][0][2] - bz) ** 2
                    + 9.0 * (pit_wps[j][0][1] - by) ** 2,
                )
                for bx, by, bz in pit_boxes
            ]
            b_lo, b_hi = min(box_idxs), max(box_idxs)
            # Choose xpitin before Pit Box 0 with good clearance from main track.
            in_cands = list(range(0, b_lo + 1))
            clear_in = [j for j in in_cands if _same_level_main_dist(pit_wps[j][0]) >= 2.0]
            if clear_in:
                pref_in = max(0, b_lo - 2)
                in_idx = min(clear_in, key=lambda j: abs(j - pref_in))
            elif in_cands:
                in_idx = max(in_cands, key=lambda j: _same_level_main_dist(pit_wps[j][0]))
            # Choose xpitout after the last pit box with good clearance from main track.
            out_cands = list(range(b_hi, len(pit_wps)))
            clear_out = [j for j in out_cands if _same_level_main_dist(pit_wps[j][0]) >= 2.0]
            if clear_out:
                pref_out = min(len(pit_wps) - 1, b_hi + 2)
                out_idx = min(clear_out, key=lambda j: abs(j - pref_out))
            elif out_cands:
                out_idx = max(out_cands, key=lambda j: _same_level_main_dist(pit_wps[j][0]))
            if out_idx <= in_idx and len(pit_wps) >= 2:
                in_idx, out_idx = 0, len(pit_wps) - 1
        in_pos, in_perp = pit_wps[in_idx]
        out_pos, out_perp = pit_wps[out_idx]
    elif pit_wps:
        in_pos, in_perp = pit_wps[0]
        out_pos, out_perp = pit_wps[0]
    else:
        in_pos, in_perp = (0.0, 0.0, 0.0), (1.0, 0.0, 0.0)
        out_pos, out_perp = (0.0, 0.0, 10.0), (1.0, 0.0, 0.0)

    blocks = []
    for name, pos, perp in (("xpitin", in_pos, in_perp),
                            ("xpitout", out_pos, out_perp)):
        lw, rw, height, below = _safe_gate_dims(
            pos, perp, main_wps, 8.0, 8.0, 8.0, 1.0, min_w=1.8,
        )
        corners = _pit_gate_corners(
            pos, perp, left_width=lw, right_width=rw, height=height, below=below,
        )
        with open(os.path.join(stage_dir, name + ".gmt"), "wb") as f:
            f.write(gmt_rf1.make_quad_rf1_gmt(name, corners, "_invisible.dds"))
        blocks.append(
            "Instance=%s\n"
            "{\n"
            "  Render=False Change=False VisGroups=(32)\n"
            "  MeshFile=%s.gmt CollTarget=True HATTarget=False\n"
            "  Response=VEHICLE,PITSTOP\n"
            "}\n" % (name, name)
        )
    return blocks


def _write_fallback_rw_barrier_dds(path):
    """Write a crisp 128x128 mipmapped DX9 DXT1 white/red tyre-barrier DDS."""
    size = 128
    mips = 8  # 128..1
    c_white = ((238 >> 3) << 11) | ((238 >> 2) << 5) | (238 >> 3)
    c_wshade = ((188 >> 3) << 11) | ((188 >> 2) << 5) | (188 >> 3)
    c_red = ((216 >> 3) << 11) | ((24 >> 2) << 5) | (24 >> 3)
    c_rshade = ((150 >> 3) << 11) | ((16 >> 2) << 5) | (16 >> 3)
    white_blk = struct.pack("<HHI", c_white, c_wshade, 0x55AA5500)
    red_blk = struct.pack("<HHI", c_red, c_rshade, 0x55AA5500)
    mix_blk = struct.pack("<HHI", c_white, c_red, 0x55550000)

    h = bytearray(128)
    h[0:4] = b"DDS "
    struct.pack_into("<I", h, 4, 124)
    struct.pack_into("<I", h, 8, 0x1 | 0x2 | 0x4 | 0x1000 | 0x20000 | 0x80000)
    struct.pack_into("<I", h, 12, size)
    struct.pack_into("<I", h, 16, size)
    struct.pack_into("<I", h, 20, (size // 4) * (size // 4) * 8)
    struct.pack_into("<I", h, 28, mips)
    struct.pack_into("<I", h, 76, 32)
    struct.pack_into("<I", h, 80, 0x4)
    h[84:88] = b"DXT1"
    struct.pack_into("<I", h, 108, 0x8 | 0x1000 | 0x400000)

    body = bytearray()
    cur = size
    for _ in range(mips):
        bw = max(1, (cur + 3) // 4)
        bh = max(1, (cur + 3) // 4)
        for by in range(bh):
            blk = (white_blk if by < bh // 2 else red_blk) if bh >= 2 else mix_blk
            body.extend(blk * bw)
        cur = max(1, cur // 2)
    with open(path, "wb") as f:
        f.write(bytes(h))
        f.write(bytes(body))


def stage_end_barrier_texture(maps_dir):
    """Stage a crisp white-red tyre barrier texture into ``maps_dir``."""
    dst = os.path.join(maps_dir, END_BARRIER_TEXTURE)
    if os.path.isfile(dst):
        return END_BARRIER_TEXTURE, "cached"
    _write_fallback_rw_barrier_dds(dst)
    return END_BARRIER_TEXTURE, "procedural"


def stage_end_barrier(gmt_dir, maps_dir, barrier_json_path):
    """Stage a visual white-red tyre barrier + invisible undrivable wall.

    Placed past the finish line on open point-to-point stages so players see a
    clear racing barrier across the road and cannot drive off the end of the
    track geometry into the void.
    """
    if not barrier_json_path or not os.path.isfile(barrier_json_path):
        return [], None
    import gmt_rf1

    with open(barrier_json_path, "r", encoding="utf-8") as f:
        spec = json.load(f)
    pos = spec.get("pos")
    fwd = spec.get("fwd")
    right = spec.get("right")
    if not (pos and fwd and right):
        return [], None

    cx, cy, cz = float(pos[0]), float(pos[1]), float(pos[2])
    fx, fz = float(fwd[0]), float(fwd[1])
    flen = (fx * fx + fz * fz) ** 0.5 or 1.0
    fx, fz = fx / flen, fz / flen
    rx, rz = float(right[0]), float(right[1])
    rlen = (rx * rx + rz * rz) ** 0.5 or 1.0
    rx, rz = rx / rlen, rz / rlen

    road_l = max(2.5, float(spec.get("road_l", 3.5)))
    road_r = max(2.5, float(spec.get("road_r", 3.5)))

    tex_name, tex_src = stage_end_barrier_texture(maps_dir)

    left_span = max(road_l + 3.5, 6.5)
    right_span = max(road_r + 3.5, 6.5)
    total_w = left_span + right_span
    seg_count = max(6, int(round(total_w / 1.5)))
    seg_w = total_w / float(seg_count)
    half_depth = 0.55
    y_bot = cy - 0.20
    y_top = cy + 1.05

    verts, vnorms, uvs, tris = [], [], [], []

    def _add_quad(p0, p1, p2, p3, want_n, uv0, uv1, uv2, uv3):
        base = len(verts)
        verts.extend((p0, p1, p2, p3))
        vnorms.extend((want_n, want_n, want_n, want_n))
        uvs.extend((uv0, uv1, uv2, uv3))
        ux, uy, uz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
        vx, vy, vz = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
        nx = -(uy * vz - uz * vy)
        ny = -(uz * vx - ux * vz)
        nz = -(ux * vy - uy * vx)
        if nx * want_n[0] + ny * want_n[1] + nz * want_n[2] >= 0.0:
            tris.extend(((base, base + 1, base + 2), (base, base + 2, base + 3)))
        else:
            tris.extend(((base, base + 2, base + 1), (base, base + 3, base + 2)))

    def _pt(lat, along, y):
        return (cx + rx * lat + fx * along, y, cz + rz * lat + fz * along)

    n_front = (-fx, 0.0, -fz)
    n_back = (fx, 0.0, fz)
    n_up = (0.0, 1.0, 0.0)
    n_left = (-rx, 0.0, -rz)
    n_right = (rx, 0.0, rz)

    for si in range(seg_count):
        lat0 = -left_span + si * seg_w
        lat1 = lat0 + seg_w
        is_white = (si % 2 == 0)
        v0, v1 = (0.02, 0.47) if is_white else (0.52, 0.97)
        u_t0, u_t1 = 0.01, 0.44
        u_r0, u_r1 = 0.47, 0.98

        flb = _pt(lat0, -half_depth, y_bot)
        frb = _pt(lat1, -half_depth, y_bot)
        frt = _pt(lat1, -half_depth, y_top)
        flt = _pt(lat0, -half_depth, y_top)

        blb = _pt(lat0, +half_depth, y_bot)
        brb = _pt(lat1, +half_depth, y_bot)
        brt = _pt(lat1, +half_depth, y_top)
        blt = _pt(lat0, +half_depth, y_top)

        _add_quad(flb, frb, frt, flt, n_front,
                  (u_t0, v0), (u_t0, v1), (u_t1, v1), (u_t1, v0))
        _add_quad(brb, blb, blt, brt, n_back,
                  (u_t0, v0), (u_t0, v1), (u_t1, v1), (u_t1, v0))
        _add_quad(flt, frt, brt, blt, n_up,
                  (u_r0, v0), (u_r0, v1), (u_r1, v1), (u_r1, v0))
        if si == 0:
            _add_quad(blb, flb, flt, blt, n_left,
                      (u_t0, v0), (u_t0, v1), (u_t1, v1), (u_t1, v0))
        if si == seg_count - 1:
            _add_quad(frb, brb, brt, frt, n_right,
                      (u_t0, v0), (u_t0, v1), (u_t1, v1), (u_t1, v0))

    vis_bytes = gmt_rf1.make_mesh_rf1_gmt(
        "end_barrier_vis", verts, vnorms, uvs, tris,
        texture=tex_name, mat_name="twall_end_barrier",
        include_faces=False,
        diffuse=(0.88, 0.88, 0.88, 1.0),
        ambient=(0.65, 0.65, 0.65, 1.0),
        lod_out=800.0,
    )
    with open(os.path.join(gmt_dir, "end_barrier_vis.gmt"), "wb") as f:
        f.write(vis_bytes)

    wall_half_w = max(28.0, left_span + 15.0, right_span + 15.0)
    wall_corners = (
        _pt(-wall_half_w, -half_depth, cy - 3.0),
        _pt(+wall_half_w, -half_depth, cy - 3.0),
        _pt(+wall_half_w, -half_depth, cy + 6.0),
        _pt(-wall_half_w, -half_depth, cy + 6.0),
    )
    wall_bytes = gmt_rf1.make_quad_rf1_gmt(
        "end_barrier_wall", wall_corners,
        texture="_invisible.dds", mat_name="cwal_end_barrier",
    )
    with open(os.path.join(gmt_dir, "end_barrier_wall.gmt"), "wb") as f:
        f.write(wall_bytes)

    blocks = [
        "Instance=end_barrier_vis\n"
        "{\n"
        "  MeshFile=end_barrier_vis.gmt CollTarget=False HATTarget=False"
        " LODIn=(0.0) LODOut=(800.0) ShadowReceiver=False\n"
        "}\n",
        "Instance=end_barrier_wall\n"
        "{\n"
        "  Render=False Change=False\n"
        "  MeshFile=end_barrier_wall.gmt CollTarget=True HATTarget=False\n"
        "}\n",
    ]
    info = {
        "width_m": round(total_w, 1),
        "segments": seg_count,
        "offset_m": round(float(spec.get("s_barrier", 0.0)) - float(spec.get("s_finish", 0.0)), 1),
        "texture_source": tex_src,
    }
    return blocks, info


def _encode_dxt1_mip_blocks(rgb):
    """Encode an (H, W, 3) uint8 RGB image to opaque DX9 DXT1 4x4 blocks."""
    import numpy as np

    h, w = rgb.shape[:2]
    pad_h = ((h + 3) // 4) * 4
    pad_w = ((w + 3) // 4) * 4
    if pad_h != h or pad_w != w:
        padded = np.empty((pad_h, pad_w, 3), dtype=np.uint8)
        padded[:h, :w] = rgb
        padded[h:, :w] = rgb[h - 1:h, :w]
        padded[:, w:] = padded[:, w - 1:w]
        rgb = padded

    bh, bw = pad_h // 4, pad_w // 4
    blocks = rgb.reshape(bh, 4, bw, 4, 3).transpose(0, 2, 1, 3, 4).reshape(bh * bw, 16, 3)
    bf = blocks.astype(np.float32)

    lum = bf[:, :, 0] * 0.299 + bf[:, :, 1] * 0.587 + bf[:, :, 2] * 0.114
    i_max = np.argmax(lum, axis=1)
    i_min = np.argmin(lum, axis=1)
    n_blk = bh * bw
    row = np.arange(n_blk)
    p_hi = blocks[row, i_max]
    p_lo = blocks[row, i_min]

    def _to565(c):
        return (
            ((c[:, 0].astype(np.uint16) >> 3) << 11)
            | ((c[:, 1].astype(np.uint16) >> 2) << 5)
            | (c[:, 2].astype(np.uint16) >> 3)
        )

    def _from565(c):
        r = ((c >> 11) & 0x1F).astype(np.float32) * (255.0 / 31.0)
        g = ((c >> 5) & 0x3F).astype(np.float32) * (255.0 / 63.0)
        b = (c & 0x1F).astype(np.float32) * (255.0 / 31.0)
        return np.stack((r, g, b), axis=-1)

    c0 = _to565(p_hi)
    c1 = _to565(p_lo)
    swap = c0 < c1
    if np.any(swap):
        tmp = c0[swap].copy()
        c0[swap] = c1[swap]
        c1[swap] = tmp

    pal0 = _from565(c0)
    pal1 = _from565(c1)
    pal2 = (2.0 * pal0 + pal1) * (1.0 / 3.0)
    pal3 = (pal0 + 2.0 * pal1) * (1.0 / 3.0)
    pal = np.stack((pal0, pal1, pal2, pal3), axis=1)

    diff = bf[:, :, None, :] - pal[:, None, :, :]
    dist2 = np.sum(diff * diff, axis=3)
    best = np.argmin(dist2, axis=2).astype(np.uint32)
    same = (c0 == c1)
    if np.any(same):
        best[same] = 0

    shifts = (np.arange(16, dtype=np.uint32) * 2)[None, :]
    bits = np.bitwise_or.reduce(best << shifts, axis=1)

    out = np.empty((n_blk, 8), dtype=np.uint8)
    out[:, 0:2] = c0.view(np.uint8).reshape(n_blk, 2)
    out[:, 2:4] = c1.view(np.uint8).reshape(n_blk, 2)
    out[:, 4:8] = bits.view(np.uint8).reshape(n_blk, 4)
    return out.tobytes()


def _write_finish_line_dds(path):
    """Write a 256x256 mipmapped DX9 DXT1 checkered road finish line DDS."""
    import numpy as np

    size = 256
    img = np.zeros((size, size, 3), dtype=np.uint8)
    white = np.array([242, 242, 242], dtype=np.uint8)
    black = np.array([22, 22, 22], dtype=np.uint8)

    yy, xx = np.mgrid[0:size, 0:size]
    row_idx = np.clip((yy - 12) // 58, 0, 3)
    col_idx = xx // 16
    chk = ((row_idx + col_idx) & 1) == 0
    img[chk] = white
    img[~chk] = black
    img[:12, :] = white
    img[244:, :] = white

    mips = 9
    h = bytearray(128)
    h[0:4] = b"DDS "
    struct.pack_into("<I", h, 4, 124)
    struct.pack_into("<I", h, 8, 0x1 | 0x2 | 0x4 | 0x1000 | 0x20000 | 0x80000)
    struct.pack_into("<I", h, 12, size)
    struct.pack_into("<I", h, 16, size)
    struct.pack_into("<I", h, 20, (size // 4) * (size // 4) * 8)
    struct.pack_into("<I", h, 28, mips)
    struct.pack_into("<I", h, 76, 32)
    struct.pack_into("<I", h, 80, 0x4)
    h[84:88] = b"DXT1"
    struct.pack_into("<I", h, 108, 0x8 | 0x1000 | 0x400000)

    body = bytearray()
    cur = img
    for _ in range(mips):
        body.extend(_encode_dxt1_mip_blocks(cur))
        if cur.shape[0] > 1 and cur.shape[1] > 1:
            nh, nw = cur.shape[0] // 2, cur.shape[1] // 2
            cur = cur.reshape(nh, 2, nw, 2, 3).mean(axis=(1, 3)).astype(np.uint8)
        else:
            break

    with open(path, "wb") as f:
        f.write(bytes(h))
        f.write(bytes(body))


def stage_end_finish(gmt_dir, maps_dir, barrier_json_path):
    """Stage a clearly visible checkered finish line painted on the road surface."""
    if not barrier_json_path or not os.path.isfile(barrier_json_path):
        return [], None
    with open(barrier_json_path, "r", encoding="utf-8") as f:
        spec = json.load(f)
    if not spec.get("show_finish_line"):
        return [], None
    fpos = spec.get("finish_pos")
    ffwd = spec.get("finish_fwd")
    fright = spec.get("finish_right")
    if not (fpos and ffwd and fright):
        return [], None
    import gmt_rf1

    cx, cy, cz = float(fpos[0]), float(fpos[1]), float(fpos[2])
    fx, fz = float(ffwd[0]), float(ffwd[1])
    flen = (fx * fx + fz * fz) ** 0.5 or 1.0
    fx, fz = fx / flen, fz / flen
    rx, rz = float(fright[0]), float(fright[1])
    rlen = (rx * rx + rz * rz) ** 0.5 or 1.0
    rx, rz = rx / rlen, rz / rlen

    road_l = max(2.5, float(spec.get("finish_road_l", 3.5)))
    road_r = max(2.5, float(spec.get("finish_road_r", 3.5)))
    y_left = float(spec.get("finish_y_left", cy))
    y_right = float(spec.get("finish_y_right", cy))

    tex_path = os.path.join(maps_dir, END_FINISH_TEXTURE)
    if not os.path.isfile(tex_path):
        _write_finish_line_dds(tex_path)

    verts, vnorms, uvs, tris = [], [], [], []

    def _add_quad(p0, p1, p2, p3, want_n, uv0, uv1, uv2, uv3):
        base = len(verts)
        verts.extend((p0, p1, p2, p3))
        vnorms.extend((want_n, want_n, want_n, want_n))
        uvs.extend((uv0, uv1, uv2, uv3))
        ux, uy, uz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
        vx, vy, vz = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
        nx = -(uy * vz - uz * vy)
        ny = -(uz * vx - ux * vz)
        nz = -(ux * vy - uy * vx)
        if nx * want_n[0] + ny * want_n[1] + nz * want_n[2] >= 0.0:
            tris.extend(((base, base + 1, base + 2), (base, base + 2, base + 3)))
        else:
            tris.extend(((base, base + 2, base + 1), (base, base + 3, base + 2)))

    def _pt(lat, along, y):
        return (cx + rx * lat + fx * along, y, cz + rz * lat + fz * along)

    n_up = (0.0, 1.0, 0.0)
    strip_l = -(road_l + 0.35)
    strip_r = +(road_r + 0.35)
    half_d = 1.50
    lift = 0.045
    yl = y_left + lift
    yc = cy + lift
    yr = y_right + lift
    _add_quad(
        _pt(strip_l, -half_d, yl), _pt(0.0, -half_d, yc),
        _pt(0.0, +half_d, yc), _pt(strip_l, +half_d, yl),
        n_up, (0.0, 1.0), (0.5, 1.0), (0.5, 0.0), (0.0, 0.0),
    )
    _add_quad(
        _pt(0.0, -half_d, yc), _pt(strip_r, -half_d, yr),
        _pt(strip_r, +half_d, yr), _pt(0.0, +half_d, yc),
        n_up, (0.5, 1.0), (1.0, 1.0), (1.0, 0.0), (0.5, 0.0),
    )

    vis_bytes = gmt_rf1.make_mesh_rf1_gmt(
        "end_finish_vis", verts, vnorms, uvs, tris,
        texture=END_FINISH_TEXTURE, mat_name="fgan_end_finish",
        include_faces=False,
        diffuse=(0.92, 0.92, 0.92, 1.0),
        ambient=(0.72, 0.72, 0.72, 1.0),
        lod_out=1000.0,
    )
    with open(os.path.join(gmt_dir, "end_finish_vis.gmt"), "wb") as f:
        f.write(vis_bytes)

    blocks = [
        "Instance=end_finish_vis\n"
        "{\n"
        "  MeshFile=end_finish_vis.gmt CollTarget=False HATTarget=False"
        " LODIn=(0.0) LODOut=(1000.0) ShadowReceiver=False\n"
        "}\n",
    ]
    info = {
        "s_finish": round(float(spec.get("s_finish", 0.0)), 1),
        "width_m": round(strip_r - strip_l, 1),
    }
    return blocks, info


HALF_ROAD_BUMP_AMP = "0.004"
HALF_ROAD_BUMP_LEN = "6.0"
HALF_RUMBLE_BUMP_AMP = "0.008"


def patch_tdf_road_bump_amp(tdf_text, mode):
    """Apply ``use_default_road_bump_amp`` mode ('true', 'half', 'false') to a copied AMS1 .tdf.

    - ``true``: keep AMS1's default ``terrain.tdf`` values untouched
      (``RoadBumpAmp=0.010``, ``RoadBumpLen=13.0``, ``RumbleBumpAmp=0.015``).
    - ``half``: tone down AMS1's synthetic rolling bumps closer to GTR2's subtle
      tarmac feel (``RoadBumpAmp=0.004``, ``RoadBumpLen=6.0``,
      ``RumbleBumpAmp=0.008``).
    - ``false``: zero ``RoadBumpAmp`` and ``RumbleBumpAmp`` (``0.000``).
    """
    if isinstance(mode, bool):
        mode = "true" if mode else "false"
    mode = str(mode).strip().lower()
    if mode == "true":
        return tdf_text
    if mode == "half":
        tdf_text = re.sub(
            r"(?im)^(\s*RoadBumpAmp\s*=\s*)([^\s#;/]+)",
            r"\g<1>" + HALF_ROAD_BUMP_AMP, tdf_text,
        )
        tdf_text = re.sub(
            r"(?im)^(\s*RoadBumpLen\s*=\s*)([^\s#;/]+)",
            r"\g<1>" + HALF_ROAD_BUMP_LEN, tdf_text,
        )
        tdf_text = re.sub(
            r"(?im)^(\s*RumbleBumpAmp\s*=\s*)([^\s#;/]+)",
            r"\g<1>" + HALF_RUMBLE_BUMP_AMP, tdf_text,
        )
        return tdf_text
    if mode == "false":
        tdf_text = re.sub(
            r"(?im)^(\s*RoadBumpAmp\s*=\s*)([^\s#;/]+)", r"\g<1>0.000", tdf_text
        )
        tdf_text = re.sub(
            r"(?im)^(\s*RumbleBumpAmp\s*=\s*)([^\s#;/]+)", r"\g<1>0.000", tdf_text
        )
        return tdf_text
    raise ValueError("Unsupported use_default_road_bump_amp mode: %r" % (mode,))


def zero_tdf_road_bump_amp(tdf_text):
    """Zero RoadBumpAmp and RumbleBumpAmp [TRACKVARS] in a copied AMS1 .tdf."""
    return patch_tdf_road_bump_amp(tdf_text, "false")


def gmt_face_keep_set(exported, far_offroad=(), mode="baked"):
    """Return lowercased GMT basenames that must keep CPU FaceData/NormalData.

    AMS1 (gMotor 2.0) uses per-GMT FaceData/NormalData for:
      - physics/HAT collision (``CollTarget=True`` / ``HATTarget=True``),
      - timing gate crossings (``timing=True``),
      - live ``ShadowCaster`` and ``ShadowObject`` proxy geometry in
        ``baked`` / ``full`` modes, and
      - projected shadow clipping onto ``ShadowReceiver=True`` road/ground
        surfaces in ``baked`` / ``full`` modes (for live AMS1 car shadows on
        visual-only AC road/kerb meshes).

    Heavy visual structures offloaded to a ``ShadowObject`` proxy drop their
    own ``shadow`` tag so their bulky ``FaceData``/``NormalData`` is stripped
    while the tiny low-poly proxy GMT keeps its own ``FaceData``. In ``off``
    mode, ``FaceData``/``NormalData`` is kept only on collidable/physical and
    timing GMTs.
    """
    keep_receivers = mode in ("baked", "full")
    keep_casters = mode in ("baked", "full")
    far = {name.lower() for name in far_offroad}
    keep = {
        row["gmt"].lower()
        for row in exported
        if (
            (row.get("physical") or (keep_receivers and row.get("shadow_receiver")))
            and row["gmt"].lower() not in far
        )
        or row.get("timing")
        or (keep_casters and row.get("shadow") is not None)
    }
    if keep_casters:
        for row in exported:
            proxy = row.get("shadow_proxy")
            if proxy and proxy.get("gmt"):
                keep.add(proxy["gmt"].lower())
    keep.update({"xfinish.gmt", "xsector1.gmt", "xsector2.gmt",
                 "xpitin.gmt", "xpitout.gmt", "skyboxi.gmt"})
    return keep


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out_dir", help="out/<track> from convert_track.py")
    ap.add_argument("--minimal", action="store_true",
                    help="diagnostic: only collidable meshes, no scenery")
    # Measured against AC the ground ran between 0.65 and 0.92 of its
    # brightness, so both go up. The sun goes up further than the ambient:
    # lifting the two together flattens a scene, and AC's is the crisper of
    # the two, not merely the brighter.
    ap.add_argument("--ambient", type=int, default=192,
                    help="scene ambient level, 0-255; lower if surfaces blow out")
    ap.add_argument("--sun", type=int, default=255,
                    help="directional light level, 0-255")
    ap.add_argument("--hour", default=None,
                    help="alias for --track-time (time of day for every session, e.g. 08:00)")
    ap.add_argument("--track-time", default=None,
                    help="default session start time in HH:MM (default 08:00 from ac2ams1.ini; sets .gdb session start on July 1 at Spa-Francorchamps latitude 50.44 N and drives baked shadow sun angle)")
    ap.add_argument("--install", default=None,
                    help="AMS GameData\\Locations folder to copy into")
    ap.add_argument("--preview",
                    help="AC track map or UI preview image for AMS menu/loading screens")
    ap.add_argument("--texconv", default=None,
                    help="path to texconv.exe for converting menu images (defaults to bundled dist texconv.exe)")
    ap.add_argument("--road-smoothness", type=float, default=None,
                    help="road surface smoothing in [0.0, 1.0] mapped uniformly to sigma in [0m, 8m] (0 disables, 0.5 -> 4m default, 1.0 -> 8m max; default from ac2ams1.ini / 0.5)")
    ap.add_argument("--use-default-road-bump-amp", type=str, default=None,
                    metavar="{true,half,false}",
                    help="AMS1 terrain.tdf procedural bump mode: true (AMS1 default), half (default from ac2ams1.ini; toned down closer to GTR2: RoadBumpAmp=0.004, RoadBumpLen=6.0, RumbleBumpAmp=0.008), or false (0.000)")
    ap.add_argument("--no-use-default-road-bump-amp",
                    dest="use_default_road_bump_amp", action="store_const",
                    const="false", help=argparse.SUPPRESS)
    ap.add_argument("--mesh-coarsening", type=float, default=None,
                    help="mesh coarsening strength in [0.0, 1.0] (controls rF1 vertex normal dedup tolerance; default from ac2ams1.ini / 0.0)")
    ap.add_argument("--track-shadows", choices=("baked", "off", "full"), default=None,
                    help="AMS1 track shadow mode: baked (default), off, or full (overrides ac2ams1.ini [track] track_shadows)")
    ap.add_argument("--track-brightness", type=float, default=None,
                    help="track brightness adjustment in [-1.0, 1.0] (-1.0 max darkening, 0.0 default disabled, 1.0 max brightness; overrides ac2ams1.ini [track] track_brightness)")
    ap.add_argument("--defer-brighten", action="store_true",
                    help="defer shared stage/maps diffuse DDS brightening and encryption until the final split part")
    ap.add_argument("--layout-id", default=None,
                    help="override AMS1 layout stem (<=16 chars; used for multi-slice layouts)")
    ap.add_argument("--venue-name", default=None,
                    help="override TrackName/EventName in .gdb (used for multi-slice layouts)")
    ap.add_argument("--venue-dir", default=None,
                    help="override Locations/<venue_dir> folder name")
    ap.add_argument("--gmt-subdir", default="gmt",
                    help="GMT subdirectory inside staged venue (default: gmt; e.g. gmt_p1)")
    ap.add_argument("--gmt-dir", default=None,
                    help="override source GMT folder containing exported.json")
    ap.add_argument("--aiw-path", default=None,
                    help="override source .AIW file path")
    ap.add_argument("--cam-path", default=None,
                    help="override source .cam file path")
    ap.add_argument("--stage-dir", default=None,
                    help="override staging venue directory")
    ap.add_argument("--length-km", type=float, default=None,
                    help="override stage length (km) written to .gdb")
    ap.add_argument("--no-clean-stage", action="store_true",
                    help="preserve existing staged files when adding another layout to the same venue")
    ap.add_argument("--skip-maps", action="store_true",
                    help="skip copying textures into stage/maps (already staged by an earlier layout)")
    ap.add_argument("--end-barrier-path", default=None,
                    help="optional end_barrier.json for open-stage red-white barrier + invisible wall")
    args = ap.parse_args()

    import steam_paths
    try:
        _cfg = steam_paths.load_config()
    except ValueError as exc:
        raise SystemExit("config error: %s" % exc)
    if not args.texconv:
        args.texconv = steam_paths.TEXCONV
    if args.road_smoothness is None:
        args.road_smoothness = _cfg["road_smoothness"]
    try:
        eff_road_smooth_sigma = steam_paths.road_smoothness_to_sigma(args.road_smoothness)
    except ValueError as exc:
        raise SystemExit("--road-smoothness: %s" % exc)
    if args.use_default_road_bump_amp is None:
        args.use_default_road_bump_amp = _cfg["use_default_road_bump_amp"]
    else:
        try:
            args.use_default_road_bump_amp = steam_paths.validate_use_default_road_bump_amp(
                args.use_default_road_bump_amp, "--use-default-road-bump-amp"
            )
        except ValueError as exc:
            raise SystemExit(str(exc))
    if args.mesh_coarsening is None:
        args.mesh_coarsening = _cfg["mesh_coarsening"]
    try:
        args.mesh_coarsening = steam_paths.validate_mesh_coarsening(args.mesh_coarsening)
    except ValueError as exc:
        raise SystemExit("--mesh-coarsening: %s" % exc)
    if args.track_shadows is None:
        args.track_shadows = _cfg["track_shadows"]
    else:
        args.track_shadows = steam_paths.validate_track_shadows(args.track_shadows)
    raw_time = args.track_time if args.track_time is not None else args.hour
    if raw_time is None:
        args.track_time = _cfg["track_time"]
    else:
        try:
            args.track_time = steam_paths.validate_track_time(raw_time)
        except ValueError as exc:
            raise SystemExit("--track-time: %s" % exc)
    args.hour = args.track_time
    if args.track_brightness is None:
        args.track_brightness = _cfg["track_brightness"]
    else:
        try:
            args.track_brightness = steam_paths.validate_track_brightness(args.track_brightness)
        except ValueError as exc:
            raise SystemExit("--track-brightness: %s" % exc)

    out_dir = os.path.abspath(args.out_dir)
    venue = os.path.basename(out_dir)
    venue_dir = args.venue_dir or venue_dir_name(venue)
    layout = args.layout_id or layout_identifier(venue)
    venue_label = ams1_menu_label(venue)
    display_name = ams1_menu_label(args.venue_name or venue)
    gmt_subdir = args.gmt_subdir or "gmt"
    gmt_dir = os.path.abspath(args.gmt_dir) if args.gmt_dir else os.path.join(out_dir, "gmt")
    with open(os.path.join(gmt_dir, "exported.json")) as f:
        exported = json.load(f)

    # Take the draw flags from the mapping rather than the export record, so
    # changing what is drawn does not mean re-exporting every mesh.
    mapping = os.path.join(out_dir, "material_map.json")
    mdata = None
    cutouts = {}
    shadow_cutouts = {}
    if os.path.exists(mapping):
        with open(mapping) as f:
            mdata = json.load(f)
        cutouts = mdata.get("alpha_ref", {})
        shadow_cutouts = mdata.get("shadow_alpha_ref", {})
        # By id where the export recorded one; by name for meshes exported
        # before ids existed (--skip-geometry over an older build).
        flags = {m["mesh"]: m for m in mdata["meshes"]}
        by_id = {m["id"]: m for m in mdata["meshes"] if "id" in m}
        for row in exported:
            cur = (by_id.get(row["id"]) if row.get("id")
                   else flags.get(row.get("mesh")))
            if cur is not None:
                row["render"] = cur.get("render", True)
                row["shadow_only"] = bool(cur.get("shadow_only", False))
                # AC's switching distances come from here too, for the same
                # reason: they decide what the scene says, not what the
                # geometry stage happened to record an hour earlier.
                row["lod_in"] = cur.get("lod_in", 0.0)
                row["lod_out"] = cur.get("lod_out", 0.0)
                row["shadow"] = shadow_caster(
                    cur, cutouts, mode=args.track_shadows,
                    radius=row.get("radius", 0.0), tris=row.get("tris", 0),
                    row=row,
                )
                row["shadow_receiver"] = is_shadow_receiver(cur, row, mode=args.track_shadows)
                row["_meta"] = cur
            else:
                row["shadow"] = None
                row["shadow_receiver"] = is_shadow_receiver(None, row, mode=args.track_shadows)
                row["_meta"] = None
    else:
        for row in exported:
            row["shadow"] = None
            row["shadow_receiver"] = is_shadow_receiver(None, row, mode=args.track_shadows)
            row["_meta"] = None

    stage = os.path.abspath(args.stage_dir) if args.stage_dir else os.path.join(out_dir, "ams1", venue_dir)
    if os.path.isdir(stage) and not args.no_clean_stage:
        shutil.rmtree(stage)
    lay_dir = os.path.join(stage, layout)
    if os.path.isdir(lay_dir) and args.no_clean_stage:
        shutil.rmtree(lay_dir)
    gmts = os.path.join(stage, gmt_subdir)
    if os.path.isdir(gmts) and args.no_clean_stage:
        shutil.rmtree(gmts)
    maps = os.path.join(stage, "maps")
    for d in (lay_dir, gmts, maps):
        os.makedirs(d, exist_ok=True)
    mas_files = stage_mas_archives(out_dir, stage, venue, dest_stem=venue_dir)

    aiw_src = os.path.abspath(args.aiw_path) if args.aiw_path else os.path.join(out_dir, venue + ".AIW")
    lap_km = float(args.length_km) if args.length_km is not None else 0.0
    if lap_km <= 0.0 and os.path.exists(aiw_src):
        import re as _re
        with open(aiw_src, encoding="utf-8", errors="replace") as f:
            m = _re.search(r"lap_length=([\d.]+)", f.read())
        if m:
            lap_km = float(m.group(1)) / 1000.0

    if args.minimal:
        keep = [r for r in exported if r["physical"]]
        print("MINIMAL build: %d of %d instances" % (len(keep), len(exported)))
        exported = keep

    # Opaque geometry first, then transparent, biggest first. Blended surfaces
    # do not write depth, so a huge backdrop drawn after the trees paints over
    # them.
    exported.sort(key=lambda r: (bool(r.get("blend")), -float(r.get("radius", 0.0))))

    # Prevent AC meshes named skyboxi/xpitin/xpitout from colliding with AMS1's
    # required helper GMTs staged by stage_skybox() / stage_pit_gates(), and
    # sanitize any non-ASCII GMT filenames (e.g. from older exports or accented
    # AC node names like 'señal') that break rfactorcrypt.exe's ANSI argv.
    existing_gmts = {r["gmt"].lower() for r in exported}
    gmt_rename_map = {}
    staged_to_src = {}
    for row in exported:
        src_name = row["gmt"]
        src_low = src_name.lower()
        is_reserved = src_low in RESERVED_HELPER_GMTS and not row.get("timing")
        if is_reserved or not _is_safe_ascii_gmt(src_name):
            dst = gmt_rename_map.get(src_low)
            if dst is None:
                base, ext = os.path.splitext(src_name)
                clean_base = re.sub(r"[^A-Za-z0-9_.-]", "_", base) or "mesh"
                clean_ext = ext if _is_safe_ascii_gmt(ext) else ".gmt"
                prefix = "track_" if is_reserved else ""
                cand = prefix + clean_base + clean_ext
                idx = 2
                while (cand.lower() in existing_gmts
                       or cand.lower() in RESERVED_HELPER_GMTS):
                    cand = "%s%s_%d%s" % (prefix, clean_base, idx, clean_ext)
                    idx += 1
                dst = cand
                gmt_rename_map[src_low] = dst
                existing_gmts.add(dst.lower())
            row["gmt"] = dst
            staged_to_src[dst.lower()] = src_name

    # Disable collision/HAT on unreachable outer-countryside off-road GMTs
    # (>200m from the AIW racing line) so background mountains don't expand
    # AMS1's HTree root bounding box across tens of kilometers.
    far_offroad = far_offroad_gmts(
        gmt_dir, exported, aiw_src, max_dist=FAR_OFFROAD_AIW_DIST,
        src_name_map=staged_to_src,
    )

    # In baked and full modes, promote overhead bridges/gantries (up to 30) and
    # near-track opaque buildings/structures (filling up to 50 Dynamic slots)
    # to live size-adaptive Dynamic Solid casters so cars darken realistically
    # alongside pit buildings, grandstands, and under bridges. In baked mode,
    # these promoted structures are skipped from static vertex-color baking to
    # prevent double-darkening the tarmac.
    if args.track_shadows in ("baked", "full"):
        apply_overhead_bridge_casters(
            exported,
            gmt_dir=gmt_dir,
            aiw_path=aiw_src,
            src_name_map=staged_to_src,
        )
        apply_near_track_structure_casters(
            exported,
            gmt_dir=gmt_dir,
            aiw_path=aiw_src,
            src_name_map=staged_to_src,
        )

    # Prioritize and cap ShadowCaster and ShadowReceiver instances for AMS1's
    # Shadow Cache and DX9 projected shadow pass. Never allow any live caster
    # (or ShadowObject source mesh) to also be ShadowReceiver=True, since
    # gMotor 2.0's depthless L2ShadowProject causes flickering black self-shadows
    # on bridges, gantries, and trackside structures.
    shadow_budget = apply_shadow_caster_budget(
        exported,
        mode=args.track_shadows,
        gmt_dir=gmt_dir,
        aiw_path=aiw_src,
        src_name_map=staged_to_src,
    )
    for row in exported:
        if row.get("shadow") is not None or row.get("shadow_proxy") is not None:
            row["shadow_receiver"] = False
    receiver_budget = apply_shadow_receiver_budget(
        exported,
        gmt_dir=gmt_dir,
        aiw_path=aiw_src,
        src_name_map=staged_to_src,
    )

    skybox = stage_skybox(stage, args.install, venue_dir, skip_existing=args.no_clean_stage)
    import shadow_bake
    sun_to, _elev, _azim, _raw = shadow_bake.sun_direction(
        track_time=args.track_time,
        latitude=steam_paths.DEFAULT_TRACK_LATITUDE,
    )
    sx, sy, sz = (-sun_to[0], -sun_to[1], -sun_to[2])
    max_shadow_range = DEFAULT_MAX_SHADOW_RANGE
    lighting = gdb_lighting_colors(
        ambient=args.ambient, sun=args.sun, brightness=args.track_brightness
    )
    lines = [SCN_HEADER.format(venue=display_name, venue_dir=venue_dir, layout=layout,
                               gmt_subdir=gmt_subdir,
                               mas_files=mas_files,
                               scn_amb=lighting["scn_amb"],
                               scn_sun=lighting["scn_sun"],
                               sx=sx, sy=sy, sz=sz,
                               max_shadow_range=max_shadow_range,
                               skybox=skybox)]
    end_barrier_info = None
    end_finish_info = None
    barrier_json = (
        os.path.abspath(args.end_barrier_path)
        if args.end_barrier_path
        else os.path.join(os.path.dirname(aiw_src), "end_barrier.json")
    )
    is_open_stage = (not args.minimal) and os.path.isfile(barrier_json)
    used_instances = {
        "skyboxi", "clouds", "sky", "xpitin", "xpitout",
        "end_barrier_vis", "end_barrier_wall", "end_finish_vis",
    }
    proxy_blocks, proxy_stats = (
        stage_shadow_proxies(
            exported,
            gmt_dir=gmt_dir,
            stage_gmts_dir=gmts,
            used_instances=used_instances,
            src_name_map=staged_to_src,
            max_shadow_range=max_shadow_range,
        )
        if args.track_shadows in ("baked", "full")
        else ([], {"proxies": 0, "orig_tris": 0, "proxy_tris": 0})
    )
    phys = 0
    casters = 0
    receivers = 0
    for row in exported:
        name = instance_identifier(os.path.splitext(row["gmt"])[0], used_instances)
        is_phys = bool(row["physical"]) and (row["gmt"].lower() not in far_offroad)
        coll = "True" if is_phys else "False"
        if is_phys:
            phys += 1
        # Timing strips and vertical collision barriers must not act as ground
        # in AMS1's 2D XZ HTree, or the car sits on them instead of the road.
        hat = "False" if (row.get("timing") or is_barrier_row(row)) else coll
        # Timing gates and collision-only shells must never be rendered. Check
        # timing first because blender_stage records timing rows without a
        # "render" key (so row.get("render", True) is True).
        if row.get("timing"):
            lines.append(
                "Instance=%s\n{\n"
                "  Render=False Change=False VisGroups=(32)\n"
                "  MeshFile=%s CollTarget=True HATTarget=False\n"
                "  Response=VEHICLE,TIMING\n}\n"
                % (name, row["gmt"])
            )
            continue
        if not row.get("render", True):
            if row.get("shadow_only") and not is_phys:
                continue
            lines.append(
                "Instance=%s\n{\n"
                "  Render=False Change=False\n"
                "  MeshFile=%s CollTarget=%s HATTarget=%s\n}\n"
                % (name, row["gmt"], coll, hat)
            )
            continue

        lin, lout = ams_lod_range(row.get("_meta"), row)
        extra = (" LODIn=(%.1f) LODOut=(%.1f)" % (lin, lout)) if lout > 0.0 else ""
        if row.get("shadow_receiver"):
            extra += " ShadowReceiver=True"
            receivers += 1
        else:
            extra += " ShadowReceiver=False"
        sc = row.get("shadow")
        if sc:
            # AMS1/rF1 requires 4-argument ShadowCaster with shadow map size
            # (width, height); 2-argument rF2 syntax crashes on shadow pass.
            extra += " " + format_shadow_caster(sc)
            casters += 1
        lines.append("Instance=%s\n{\n  MeshFile=%s CollTarget=%s HATTarget=%s%s\n}\n"
                     % (name, row["gmt"], coll, hat, extra))
    if proxy_blocks:
        lines.extend(proxy_blocks)
        casters += proxy_stats["proxies"]
    if not args.minimal:
        lines.extend(stage_pit_gates(gmts, aiw_src))
    if is_open_stage:
        try:
            with open(barrier_json, "r", encoding="utf-8") as ebf:
                eb_meta = json.load(ebf)
            if float(eb_meta.get("s_finish", 0.0)) > 50.0:
                lap_km = float(eb_meta["s_finish"]) / 1000.0
        except Exception:
            pass
        eb_blocks, end_barrier_info = stage_end_barrier(gmts, maps, barrier_json)
        lines.extend(eb_blocks)
        ef_blocks, end_finish_info = stage_end_finish(gmts, maps, barrier_json)
        lines.extend(ef_blocks)
    write(os.path.join(lay_dir, layout + ".scn"), "\n".join(lines))
    write(os.path.join(lay_dir, layout + ".gdb"),
          GDB.format(venue_label=venue_label, display_name=display_name, venue_dir=venue_dir,
                     layout=layout, km=lap_km, mi=lap_km * 0.621371,
                     hour=args.track_time,
                     race_laps=1 if is_open_stage else 10,
                     latitude=steam_paths.DEFAULT_TRACK_LATITUDE,
                     sunrise_amb=lighting["sunrise_amb"],
                     day_amb=lighting["day_amb"],
                     day_sun=lighting["day_sun"],
                     sunset_amb=lighting["sunset_amb"]))
    menu_images = stage_menu_images(args.preview, lay_dir, layout, args.texconv)
    if menu_images:
        print("  menu images %d (thumbnail and loading screen)" % menu_images)

    tdf = os.path.join(out_dir, venue + ".tdf")
    if not os.path.exists(tdf):
        raise SystemExit("refusing to stage track without its terrain file: %s" % tdf)
    stage_tdf = os.path.join(stage, venue_dir + ".tdf")
    if not (args.no_clean_stage and os.path.isfile(stage_tdf)):
        if args.use_default_road_bump_amp == "true":
            shutil.copy2(tdf, stage_tdf)
        else:
            with open(tdf, "r", encoding="utf-8", errors="replace") as f:
                tdf_text = f.read()
            write(stage_tdf, patch_tdf_road_bump_amp(tdf_text, args.use_default_road_bump_amp))

    aiw = aiw_src
    has_aiw = os.path.exists(aiw)
    if has_aiw:
        shutil.copy2(aiw, os.path.join(lay_dir, layout + ".AIW"))

    wanted = {r["gmt"].lower() for r in exported}
    n_gmt = 0
    for f in os.listdir(gmt_dir):
        if not f.lower().endswith(".gmt"):
            continue
        dst_name = gmt_rename_map.get(f.lower(), f)
        if dst_name.lower() in RESERVED_HELPER_GMTS:
            continue
        if not _is_safe_ascii_gmt(dst_name) and dst_name.lower() not in wanted:
            continue
        if args.minimal and dst_name.lower() not in wanted:
            continue
        shutil.copy2(os.path.join(gmt_dir, f), os.path.join(gmts, dst_name))
        n_gmt += 1

    n_tex = 0
    tex_dir = os.path.join(out_dir, "textures")
    if not args.skip_maps and os.path.isdir(tex_dir):
        for f in os.listdir(tex_dir):
            src = os.path.join(tex_dir, f)
            if not os.path.isfile(src):
                continue
            shutil.copy2(src, maps)
            n_tex += 1

    # AMS needs these timing meshes for sectors and collision.
    names = {os.path.splitext(r["gmt"])[0].lower() for r in exported}
    need = {"xfinish", "xsector1", "xsector2"}
    missing = sorted(need - names)
    if missing and not args.minimal:
        raise SystemExit("refusing to install: timing strips missing (%s). "
                         "Re-run the geometry stage." % ", ".join(missing))

    trim_note = (
        " (capped from %d)" % shadow_budget["candidates"]
        if shadow_budget["dropped"]
        else ""
    )
    rec_note = (
        " (capped from %d)" % receiver_budget["candidates"]
        if receiver_budget["dropped"]
        else ""
    )
    proxy_note = (
        " (%d proxies: %d->%d tris)" % (
            proxy_stats["proxies"], proxy_stats["orig_tris"], proxy_stats["proxy_tris"]
        )
        if proxy_stats["proxies"]
        else ""
    )
    rz_shadow_gmts = {
        row["gmt"].lower()
        for row in exported
        if is_rz_shadow_decal(row.get("_meta"), row)
    }
    rz_note = (", %d RZShadow decals" % len(rz_shadow_gmts)) if rz_shadow_gmts else ""
    print("staged %s" % stage)
    print("  instances   %d  (%d collidable)" % (len(exported), phys))
    print("  shadows     mode=%s, %d casters%s%s, %d receivers%s%s (MaxShadowRange=%.0fm, time=%s @ lat=%.2fN)"
          % (args.track_shadows, casters, proxy_note, trim_note, receivers, rec_note,
             rz_note, max_shadow_range, args.track_time, steam_paths.DEFAULT_TRACK_LATITUDE))
    print("  gmt files   %d" % n_gmt)
    print("  textures    %d" % n_tex)
    print("  waypoints   %s" % ("yes" if has_aiw else "MISSING"))
    if end_finish_info:
        print("  finish line at %.0fm (checkered road strip, %.1fm wide)"
              % (end_finish_info["s_finish"], end_finish_info["width_m"]))
    if end_barrier_info:
        print("  end barrier +%.0fm past finish, %.1fm wide (%d blocks, %s) + invisible wall"
              % (end_barrier_info["offset_m"], end_barrier_info["width_m"],
                 end_barrier_info["segments"], end_barrier_info["texture_source"]))

    cam = os.path.abspath(args.cam_path) if args.cam_path else os.path.join(out_dir, venue + ".cam")
    if os.path.exists(cam):
        shutil.copy2(cam, os.path.join(lay_dir, layout + ".cam"))
        print("  cameras     converted from AC")
    elif args.install:
        fallback = os.path.join(args.install, "default.cam")
        if os.path.exists(fallback):
            shutil.copy2(fallback, os.path.join(lay_dir, layout + ".cam"))
            print("  cameras     placeholder (default.cam)")

    if eff_road_smooth_sigma > 0.0:
        import road_smooth
        rs = road_smooth.smooth_staged_road_gmts(
            gmts, exported, mdata=mdata, sigma=eff_road_smooth_sigma)
        if rs["meshes"]:
            print("  road smooth %d meshes, %d/%d verts (road_smoothness=%s, effective road_smooth_sigma=%sm, dY rms=%.2fmm, max=%.1fmm)"
                  % (rs["meshes"], rs["smoothed"], rs["verts"],
                     args.road_smoothness, eff_road_smooth_sigma,
                     rs["dy_rms_mm"], rs["dy_max_mm"]))
    else:
        print("  road smooth disabled (road_smoothness=%s, effective road_smooth_sigma=0.0m)"
              % (args.road_smoothness,))

    if has_aiw and not args.minimal:
        stage_timing_gates(gmts, aiw, end_barrier_path=barrier_json if is_open_stage else None)

    collidable_gmts = gmt_face_keep_set(
        exported, far_offroad=far_offroad, mode=args.track_shadows,
    )
    offroad_gmts = {
        row["gmt"].lower()
        for row in exported
        if is_offroad_terrain_row(row) and row["gmt"].lower() not in far_offroad
    }
    if far_offroad:
        print("  far terrain disabled %d unreachable off-road HAT instances (>%.0fm from AIW)"
              % (len(far_offroad), FAR_OFFROAD_AIW_DIST))
    empty_offroad = set()

    kept_gmts = {
        row["gmt"].lower()
        for row in exported
        if row.get("render", True) or row.get("physical") or row.get("timing")
    }
    shadow_only_gmts = {
        row["gmt"].lower()
        for row in exported
        if row.get("shadow_only") and row["gmt"].lower() not in kept_gmts
    }

    def _pre_encrypt_stage(stage_root):
        if args.track_shadows == "baked":
            raw_maps = os.path.join(out_dir, "textures")
            bs = shadow_bake.bake_staged_shadows(
                stage_root,
                exported,
                mode=args.track_shadows,
                track_time=args.track_time,
                latitude=steam_paths.DEFAULT_TRACK_LATITUDE,
                cutouts=cutouts,
                shadow_cutouts=shadow_cutouts,
                is_tree_fn=is_tree_or_grass_object,
                aiw_path=aiw if has_aiw else None,
                gmt_subdir=gmt_subdir,
                maps_dir=raw_maps if os.path.isdir(raw_maps) else None,
            )
            print("  baked shad  mode=%s, time=%s @ lat=%.2fN (sun elev=%.1fdeg, azim=%.1fdeg): "
                  "%d casters -> %d/%d shadowed verts across %d receivers (%d subdivided, %d alpha maps)"
                  % (bs["mode"], bs["track_time"], bs["latitude"], bs["sun_elev_deg"],
                     bs["sun_azim_deg"], bs["casters"], bs["verts_shadowed"],
                     bs["verts_total"], bs["receivers"], bs["subdivided_gmts"],
                     bs["alpha_textures"]))
        if shadow_only_gmts:
            stage_gmt_dir = os.path.join(stage_root, gmt_subdir)
            if os.path.isdir(stage_gmt_dir):
                for fn in list(os.listdir(stage_gmt_dir)):
                    if fn.lower() in shadow_only_gmts:
                        try:
                            os.remove(os.path.join(stage_gmt_dir, fn))
                        except OSError:
                            pass
        rc = recenter_staged_layout(stage_root, gmt_subdir, layout)
        if rc is not None:
            sx_, sy_, sz_ = rc["shift"]
            print("  recenter    shifted (%+.1f, %+.1f, %+.1f)m across %d GMTs + AIW/CAM "
                  "(max|Y| %.0fm->%.0fm, centerXZ %.0fm->0m)"
                  % (sx_, sy_, sz_, rc["gmts"], rc["orig_max_y"],
                     rc["new_max_y"], rc["orig_center_xz"]))
        if args.track_brightness != 0.0 and not args.defer_brighten:
            bright_tex = brighten_staged_diffuse_textures(stage_root, args.track_brightness)
            verb = "lifted" if args.track_brightness > 0.0 else "darkened"
            print("  brightness  track_brightness=%.2f (DayAmbient=%s, %s %d diffuse DDS textures + GMT materials)"
                  % (args.track_brightness, lighting["day_amb"], verb, bright_tex))

    from ams_crypt import encrypt_assets, prepare_gmts_for_ams1
    if args.defer_brighten and args.track_brightness != 0.0:
        prepared = prepare_gmts_for_ams1(
            stage,
            mesh_coarsening=args.mesh_coarsening,
            collidable_gmts=collidable_gmts,
            drop_flat_tangents=True,
            max_face_span_gmts=offroad_gmts,
            max_face_span=MAX_TERRAIN_HAT_SPAN,
            empty_face_gmts=empty_offroad,
            rz_shadow_gmts=rz_shadow_gmts,
            track_brightness=args.track_brightness,
        )
        _pre_encrypt_stage(stage)
        encrypted = None
    else:
        encrypted = encrypt_assets(
            stage,
            mesh_coarsening=args.mesh_coarsening,
            collidable_gmts=collidable_gmts,
            drop_flat_tangents=True,
            max_face_span_gmts=offroad_gmts,
            max_face_span=MAX_TERRAIN_HAT_SPAN,
            empty_face_gmts=empty_offroad,
            pre_encrypt_hook=_pre_encrypt_stage,
            rz_shadow_gmts=rz_shadow_gmts,
            track_brightness=args.track_brightness,
        )
    if empty_offroad:
        disabled = disable_empty_hat_instances(
            os.path.join(lay_dir, layout + ".scn"), empty_offroad
        )
        if disabled:
            print("  hat trim    disabled %d empty far-terrain HAT instances (>%.0fm tris)"
                  % (disabled, MAX_TERRAIN_HAT_SPAN))
    proxy_gmts = {
        row["shadow_proxy"]["gmt"].lower()
        for row in exported
        if row.get("shadow_proxy") and row["shadow_proxy"].get("gmt")
    }
    visual_stripped = max(
        0, n_gmt - len(collidable_gmts - {"xpitin.gmt", "xpitout.gmt", "skyboxi.gmt"} - proxy_gmts)
    )
    if encrypted is not None:
        print("  encrypted   %d GMT/DDS assets for AMS1 (stripped unused faces on %d visual GMTs + flat-normal tangents)"
              % (encrypted, visual_stripped))
    else:
        print("  prepared    %d GMTs (deferring diffuse DDS brightening and AMS1 encryption to final split part)"
              % (prepared,))

    eff_ini = os.path.join(out_dir, steam_paths.INI_NAME)
    if os.path.isfile(eff_ini):
        shutil.copy2(eff_ini, os.path.join(stage, steam_paths.INI_NAME))

    if args.install:
        try:
            dest = install_location(stage, args.install, venue_dir)
            print("installed -> %s" % dest)
        except (OSError, RuntimeError) as exc:
            print("could not install: %s" % exc)
            print("staged copy: %s" % stage)
            raise SystemExit(1)


def write(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


if __name__ == "__main__":
    main()
