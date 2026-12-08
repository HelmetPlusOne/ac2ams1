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
SearchPath={venue_dir}\\gmt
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
  ClipPlanes=(0.05, 5000.00)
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
AmbientColor=({amb}, {amb}, {amb})
FogMode=LINEAR FogIn=(50.00) FogOut=(5000.00) FogDensity=(0.30) FogColor=(205, 215, 235)

Light=FDirect01
{{
 Type=Directional Pos=(0.0,25000.0,0.0) Dir=({sx:.3f}, {sy:.3f}, {sz:.3f}) Intensity=(1.0) Color=({sun}, {sun}, {sun})
}}

{skybox}
"""

GDB = """{layout}
{{
  Filter Properties = * StockV8
  Attrition = 30
  Max Vehicles = 32
  TrackName = {venue}
  EventName = {venue}
  GrandPrixName = {venue}
  VenueName = {venue}
  Location = converted from Assetto Corsa
  Length = {km:.3f} KM / {mi:.2f} Miles
  TrackType = Permanent Road Course
  TerrainDataFile = ..\{venue_dir}.tdf
  HeadlightsRequired = false
  FormationAndStart = 0
  GarageDepth = 3.5
  NumStartingLights = 2
  RaceLaps = 10
  RacePitKPH = 60
  NormalPitKPH = 60

  SkyBlendSunAngles=(-20.0,-5.0,10.0,25.0)
  ShadowMinSunAngle=15.0

  // Sun high overhead. Change these to move the sun.
  TestDayStart = {hour}
  Practice1Start = {hour}
  Practice2Start = {hour}
  Practice3Start = {hour}
  QualifyStart = {hour}
  WarmupStart = {hour}
  RaceStart = {hour}

  Latitude = -25.0
  NorthDirection = 0
  Altitude = 0
  RaceDate = March 17

  SunriseAmbientRGB = (150,150,175)
  SunriseDirectionalRGB = (180,155,145)
  SunriseFogRGB = (113,123,152)
  SunriseFogIn = (0)
  SunriseFogOut = (1000)

  DayAmbientRGB = (165,165,170)
  DayDirectionalRGB = (255,250,240)
  DayFogRGB = (185,211,243)
  DayFogIn = (250)
  DayFogOut = (4000)

  SunsetAmbientRGB = (171,172,190)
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
COMPACT_SHADOW_MAX_RADIUS = 60.0
COMPACT_SHADOW_MAX_TRIS = 8000
FULL_SHADOW_MAX_RADIUS = 150.0


def is_shadow_receiver(meta, row, mode="compact"):
    """Return True when this AMS1 instance should receive projected shadows.

    AMS1 (gMotor 2.0) projects every active ShadowCaster texture onto every
    overlapping ShadowReceiver mesh in a separate pass. Stock AMS1 tracks set
    ShadowReceiver=True only on road/ground surfaces (~6-23% of instances)
    rather than on trees, fences, and props, keeping car shadows intact while
    preventing N_casters * N_receivers pass explosions.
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
    if mode == "full":
        return True
    mat_prefix = str(meta.get("rf2_material", "")).split("_", 1)[0].lower()
    if row.get("physical") and mat_prefix in DRIVABLE_PREFIXES:
        return True
    if meta.get("ground_like") or meta.get("track_surface"):
        return True
    return float(meta.get("upward", 0.0)) >= 0.5


def shadow_caster(meta, cutouts, mode="compact", radius=0.0, tris=0):
    """Return ``(kind, map_size)`` for AMS1 ShadowCaster, or None.

    Modes:
      - ``off``: no track ShadowCaster entries (cars still cast shadows onto
        ShadowReceiver=True ground/road surfaces).
      - ``compact`` (default): only compact opaque structures (radius <= 60 m,
        <= 8000 tris) at 32x32 or 64x64; skips foliage/alpha-tested Texture
        shadow maps to match stock AMS1 shadow budgets.
      - ``full``: opaque and alpha-tested cutouts up to 150 m radius at 64x64.
    """
    if mode == "off" or meta is None:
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
    t = int(tris or meta.get("tris", 0) or 0)

    if mode == "compact":
        if meta.get("alpha_test") or meta.get("shader") in ("ksTree", "ksGrass"):
            return None
        if r > COMPACT_SHADOW_MAX_RADIUS or t > COMPACT_SHADOW_MAX_TRIS:
            return None
        size = 32 if r <= 25.0 else 64
        return ("Solid", size)

    # mode == "full"
    if r > FULL_SHADOW_MAX_RADIUS:
        return None
    if meta.get("alpha_test"):
        return ("Texture", 64) if meta.get("rf2_material") in cutouts else None
    return ("Solid", 64)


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
    if meta.get("ground_like") or meta.get("track_surface"):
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

RESERVED_HELPER_GMTS = frozenset({"skyboxi.gmt", "xpitin.gmt", "xpitout.gmt"})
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


def stage_skybox(stage_dir, locations, venue):
    """Stage AMS1's required skyboxi / CLOUDS / Sky hierarchy.

    Every stock AMS1 scene defines Instance=skyboxi; without it AMS1 crashes
    dereferencing a null Instance pointer on the first render frame and leaves
    daytime lighting at midnight black.
    """
    import gmt_rf1

    with open(os.path.join(stage_dir, "skyboxi.gmt"), "wb") as f:
        f.write(gmt_rf1.make_minimal_rf1_gmt("skyboxi", "_invisible.dds"))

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
        src = found.get(asset)
        if src:
            shutil.copy2(src, os.path.join(stage_dir, asset))
            sky_meshes.append(
                "      MeshFile=%s CollTarget=False HATTarget=False ShadowReceiver=False"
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


def stage_timing_gates(gmts_dir, aiw_path):
    """Generate vertical double-sided xfinish/xsector1/xsector2 RF1 GMTs from the AIW.

    Building timing planes directly in AMS1 world space from the AIW's
    ``wp_score`` sector transitions guarantees exact placement (no double-X
    mirroring), vertical double-sided collision geometry that car bodies
    reliably cross, wide ``xfinish`` coverage across both the main straight and
    same-level adjacent pit lane, and multi-level deck clamping so gates never
    bleed across stacked indoor/overpass decks.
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
    targets = (
        ("xfinish", sec_idx.get(0, 0)),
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
        if name == "xfinish" and pit_pts:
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


def zero_tdf_road_bump_amp(tdf_text):
    """Zero RoadBumpAmp and RumbleBumpAmp [TRACKVARS] in a copied AMS1 .tdf."""
    tdf_text = re.sub(
        r"(?im)^(\s*RoadBumpAmp\s*=\s*)([^\s#;/]+)", r"\g<1>0.000", tdf_text
    )
    tdf_text = re.sub(
        r"(?im)^(\s*RumbleBumpAmp\s*=\s*)([^\s#;/]+)", r"\g<1>0.000", tdf_text
    )
    return tdf_text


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
    ap.add_argument("--hour", default="12:00",
                    help="time of day for every session, e.g. 12:00")
    ap.add_argument("--install", default=None,
                    help="AMS GameData\\Locations folder to copy into")
    ap.add_argument("--preview",
                    help="AC track map or UI preview image for AMS menu/loading screens")
    ap.add_argument("--texconv", default=None,
                    help="path to texconv.exe for converting menu images (defaults to bundled dist texconv.exe)")
    ap.add_argument("--road-smoothness", type=float, default=None,
                    help="road surface smoothing in [0.0, 1.0] mapped uniformly to sigma in [0m, 8m] (0 disables, 0.5 -> 4m default, 1.0 -> 8m max; default from ac2ams1.ini / 0.5)")
    ap.add_argument("--use-default-road-bump-amp",
                    action=argparse.BooleanOptionalAction, default=None,
                    help="keep AMS1 default RoadBumpAmp/RumbleBumpAmp from terrain.tdf (default from ac2ams1.ini / true; false zeroes RoadBumpAmp and RumbleBumpAmp in the copied .tdf)")
    ap.add_argument("--mesh-coarsening", type=float, default=None,
                    help="mesh coarsening strength in [0.0, 1.0] (controls rF1 vertex normal dedup tolerance; default from ac2ams1.ini / 0.0)")
    ap.add_argument("--strip-unused-gmt-data",
                    action=argparse.BooleanOptionalAction, default=None,
                    help="strip unused collision FaceData/NormalData on CollTarget=False GMTs and dummy UVTangents on flat-normal cutouts (default from ac2ams1.ini / true)")
    ap.add_argument("--track-shadows", choices=("compact", "off", "full"), default=None,
                    help="AMS1 track shadow casting mode: compact (default), off, or full (overrides ac2ams1.ini [track] track_shadows)")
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
    if args.mesh_coarsening is None:
        args.mesh_coarsening = _cfg["mesh_coarsening"]
    try:
        args.mesh_coarsening = steam_paths.validate_mesh_coarsening(args.mesh_coarsening)
    except ValueError as exc:
        raise SystemExit("--mesh-coarsening: %s" % exc)
    if args.strip_unused_gmt_data is None:
        args.strip_unused_gmt_data = _cfg["strip_unused_gmt_data"]
    if args.track_shadows is None:
        args.track_shadows = _cfg["track_shadows"]
    else:
        args.track_shadows = steam_paths.validate_track_shadows(args.track_shadows)

    out_dir = os.path.abspath(args.out_dir)
    venue = os.path.basename(out_dir)
    venue_dir = venue_dir_name(venue)
    layout = layout_identifier(venue)
    gmt_dir = os.path.join(out_dir, "gmt")
    with open(os.path.join(gmt_dir, "exported.json")) as f:
        exported = json.load(f)

    # Take the draw flags from the mapping rather than the export record, so
    # changing what is drawn does not mean re-exporting every mesh.
    mapping = os.path.join(out_dir, "material_map.json")
    mdata = None
    cutouts = {}
    if os.path.exists(mapping):
        with open(mapping) as f:
            mdata = json.load(f)
        cutouts = mdata.get("alpha_ref", {})
        # By id where the export recorded one; by name for meshes exported
        # before ids existed (--skip-geometry over an older build).
        flags = {m["mesh"]: m for m in mdata["meshes"]}
        by_id = {m["id"]: m for m in mdata["meshes"] if "id" in m}
        for row in exported:
            cur = (by_id.get(row["id"]) if row.get("id")
                   else flags.get(row.get("mesh")))
            if cur is not None:
                row["render"] = cur.get("render", True)
                # AC's switching distances come from here too, for the same
                # reason: they decide what the scene says, not what the
                # geometry stage happened to record an hour earlier.
                row["lod_in"] = cur.get("lod_in", 0.0)
                row["lod_out"] = cur.get("lod_out", 0.0)
                row["shadow"] = shadow_caster(
                    cur, cutouts, mode=args.track_shadows,
                    radius=row.get("radius", 0.0), tris=row.get("tris", 0),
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

    stage = os.path.join(out_dir, "ams1", venue_dir)
    if os.path.isdir(stage):
        shutil.rmtree(stage)
    lay_dir = os.path.join(stage, layout)
    gmts = os.path.join(stage, "gmt")
    maps = os.path.join(stage, "maps")
    for d in (lay_dir, gmts, maps):
        os.makedirs(d)
    mas_files = stage_mas_archives(out_dir, stage, venue, dest_stem=venue_dir)

    aiw_src = os.path.join(out_dir, venue + ".AIW")
    lap_km = 0.0
    if os.path.exists(aiw_src):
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

    skybox = stage_skybox(stage, args.install, venue_dir)
    sx, sy, sz = sun_direction(out_dir)
    max_shadow_range = 250.0 if args.track_shadows == "full" else 200.0
    lines = [SCN_HEADER.format(venue=venue, venue_dir=venue_dir, layout=layout,
                               mas_files=mas_files,
                               amb=args.ambient, sun=args.sun,
                               sx=sx, sy=sy, sz=sz,
                               max_shadow_range=max_shadow_range,
                               skybox=skybox)]
    used_instances = {"skyboxi", "clouds", "sky", "xpitin", "xpitout"}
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
            kind, size = sc
            extra += " ShadowCaster=(Static, %s, %d, %d)" % (kind, size, size)
            casters += 1
        lines.append("Instance=%s\n{\n  MeshFile=%s CollTarget=%s HATTarget=%s%s\n}\n"
                     % (name, row["gmt"], coll, hat, extra))
    if not args.minimal:
        lines.extend(stage_pit_gates(stage, aiw_src))
    write(os.path.join(lay_dir, layout + ".scn"), "\n".join(lines))
    write(os.path.join(lay_dir, layout + ".gdb"),
          GDB.format(venue=venue, venue_dir=venue_dir, layout=layout, km=lap_km,
                     mi=lap_km * 0.621371, hour=args.hour))
    menu_images = stage_menu_images(args.preview, lay_dir, layout, args.texconv)
    if menu_images:
        print("  menu images %d (thumbnail and loading screen)" % menu_images)

    tdf = os.path.join(out_dir, venue + ".tdf")
    if not os.path.exists(tdf):
        raise SystemExit("refusing to stage track without its terrain file: %s" % tdf)
    stage_tdf = os.path.join(stage, venue_dir + ".tdf")
    if args.use_default_road_bump_amp:
        shutil.copy2(tdf, stage_tdf)
    else:
        with open(tdf, "r", encoding="utf-8", errors="replace") as f:
            tdf_text = f.read()
        write(stage_tdf, zero_tdf_road_bump_amp(tdf_text))

    aiw = os.path.join(out_dir, venue + ".AIW")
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
    if os.path.isdir(tex_dir):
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

    print("staged %s" % stage)
    print("  instances   %d  (%d collidable)" % (len(exported), phys))
    print("  shadows     mode=%s, %d casters, %d receivers (MaxShadowRange=%.0fm)"
          % (args.track_shadows, casters, receivers, max_shadow_range))
    print("  gmt files   %d" % n_gmt)
    print("  textures    %d" % n_tex)
    print("  waypoints   %s" % ("yes" if has_aiw else "MISSING"))

    cam = os.path.join(out_dir, venue + ".cam")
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
        stage_timing_gates(gmts, aiw)

    if args.strip_unused_gmt_data:
        collidable_gmts = {
            row["gmt"].lower()
            for row in exported
            if (row.get("physical") and row["gmt"].lower() not in far_offroad)
            or row.get("timing")
        }
        collidable_gmts.update({"xfinish.gmt", "xsector1.gmt", "xsector2.gmt",
                                "xpitin.gmt", "xpitout.gmt"})
    else:
        collidable_gmts = None
    offroad_gmts = {
        row["gmt"].lower()
        for row in exported
        if is_offroad_terrain_row(row) and row["gmt"].lower() not in far_offroad
    }
    if far_offroad:
        print("  far terrain disabled %d unreachable off-road HAT instances (>%.0fm from AIW)"
              % (len(far_offroad), FAR_OFFROAD_AIW_DIST))
    empty_offroad = set()
    from ams_crypt import encrypt_assets
    encrypted = encrypt_assets(
        stage,
        mesh_coarsening=args.mesh_coarsening,
        collidable_gmts=collidable_gmts,
        drop_flat_tangents=bool(args.strip_unused_gmt_data),
        max_face_span_gmts=offroad_gmts,
        max_face_span=MAX_TERRAIN_HAT_SPAN,
        empty_face_gmts=empty_offroad,
    )
    if empty_offroad:
        disabled = disable_empty_hat_instances(
            os.path.join(lay_dir, layout + ".scn"), empty_offroad
        )
        if disabled:
            print("  hat trim    disabled %d empty far-terrain HAT instances (>%.0fm tris)"
                  % (disabled, MAX_TERRAIN_HAT_SPAN))
    if collidable_gmts is not None:
        print("  encrypted   %d GMT/DDS assets for AMS1 (stripped unused faces on %d visual GMTs + flat-normal tangents)"
              % (encrypted, max(0, n_gmt - len(collidable_gmts - {"xpitin.gmt", "xpitout.gmt"}))))
    else:
        print("  encrypted   %d GMT/DDS assets for AMS1 (unused GMT data stripping disabled)" % encrypted)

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
