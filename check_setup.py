"""Check that everything a conversion needs is in place, before it starts.

    python check_setup.py ["<AC track folder>"] [--layout <name>]
                          [--blender <path>] [--ams <folder>] [--ac <folder>]

build_track.py runs the same checks first, so a missing piece is reported in a
few seconds, in plain words, instead of failing minutes into a build.
"""
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ADDON = "io_rf2_gmt_release"
ADDON_PAGE = ("https://forum.studio-397.com/index.php?threads/"
              "blender-rfactor2-export-scripts.74821/")
MIN_FREE_GB = 10

# Ask Blender itself rather than guessing where its add-ons live (installed
# and portable Blenders keep them in different places). Enabling it also
# proves this Blender can load it: it ships compiled for Python 3.10, which
# Blender 4.1 and later no longer use.
PROBE = (
    "import sys, bpy, addon_utils\n"
    "print('AC2AMS VERSION', bpy.app.version_string)\n"
    "m = addon_utils.enable(%r, default_set=False)\n"
    "v = m.bl_info.get('version') if m else None\n"
    "print('AC2AMS ADDON', '.'.join(map(str, v)) if v else ('ok' if m else 'missing'))\n"
    "sys.stdout.flush()\n" % ADDON
)


class Report:
    def __init__(self):
        self.problems = 0

    def ok(self, what):
        print("   ok       %s" % what)

    def note(self, what):
        print("   note     %s" % what)

    def problem(self, what, fix=None):
        self.problems += 1
        print("   PROBLEM  %s" % what)
        if fix:
            for line in fix.splitlines():
                print("            %s" % line)


def layouts(track_dir):
    return sorted(f[len("models_"):-len(".ini")] for f in os.listdir(track_dir)
                  if f.lower().startswith("models_") and f.lower().endswith(".ini"))


def check_track(rep, track_dir, layout):
    if os.path.isfile(track_dir):
        ext = os.path.splitext(track_dir)[1].lower()
        if ext in (".rar", ".7z"):
            rep.problem("%s is a %s archive" % (os.path.basename(track_dir), ext),
                        "Extract it first (7-Zip or WinRAR) and give the converter "
                        "the track folder. Only .zip files are extracted automatically.")
        else:
            rep.problem("%s is a file, not a track folder" % track_dir)
        return
    if not os.path.isdir(track_dir):
        rep.problem("track folder not found: %s" % track_dir)
        return
    name = os.path.basename(os.path.normpath(track_dir))
    if not any(f.lower().endswith(".kn5") for f in os.listdir(track_dir)):
        rep.problem("no .kn5 model files in %s" % track_dir,
                    "Give the track's own folder, e.g. "
                    "...\\assettocorsa\\content\\tracks\\ks_silverstone")
        return
    have = layouts(track_dir)
    if layout:
        if layout not in have:
            rep.problem("track %s has no layout called %r" % (name, layout),
                        "Its layouts: %s" % (", ".join(have) or "none (leave --layout out)"))
            return
        rep.ok("track %s, layout %s" % (name, layout))
        return
    # Without a layout the converter reads models.ini, and the AI line from
    # the track's own ai\ folder. A track whose layouts all live in
    # models_<name>.ini has neither, and would come out as its main model only.
    default = (os.path.exists(os.path.join(track_dir, "models.ini"))
               or os.path.isdir(os.path.join(track_dir, "ai")))
    if have and not default:
        rep.problem("track %s has no default layout: choose one" % name,
                    "Its layouts: %s\n(--layout <name>, or type it when convert.bat asks)"
                    % ", ".join(have))
        return
    rep.ok("track %s" % name)


def check_blender(rep, blender, dist_hint=None):
    if not os.path.isfile(blender):
        rep.problem(
            "Blender not found at %s" % blender,
            dist_hint or "Run 'python build_dist.py' first, or pass --blender \"<path to blender.exe>\"",
        )
        return
    try:
        r = subprocess.run([blender, "--background", "--factory-startup",
                            "--python-expr", PROBE],
                           capture_output=True, text=True, timeout=180)
        out = (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as exc:
        rep.problem("Blender at %s did not start: %s" % (blender, exc))
        return
    found = {}
    for line in out.splitlines():
        if line.startswith("AC2AMS "):
            key, _, value = line[len("AC2AMS "):].partition(" ")
            found[key] = value.strip()
    version = found.get("VERSION")
    if not version:
        rep.problem("Blender at %s did not run the check" % blender,
                    "Its output ended with:\n" + "\n".join(out.splitlines()[-5:]))
        return
    rep.ok("Blender %s" % version)
    if not version.startswith("3.6"):
        rep.note("the converter is tested with Blender 3.6 LTS only; "
                 "the GMT exporter supports 3.3 to 3.6")
    addon = found.get("ADDON", "missing")
    if addon == "missing":
        rep.problem("the GMT exporter add-on (%s) is not installed in this Blender" % ADDON,
                    "Download it from the Studio-397 forum, thread \"Blender rFactor2 "
                    "Export Scripts\":\n%s\nThen in Blender: Edit > Preferences > "
                    "Add-ons > Install..., and pick the downloaded zip." % ADDON_PAGE)
    else:
        rep.ok("GMT exporter %s" % addon)


def check(track_dir=None, layout=None, blender=None, install=None,
          need_blender=True, texture_scale=None, texture_scale_min_size=None,
          road_smoothness=None, use_default_road_bump_amp=None,
          mesh_coarsening=None,
          track_shadows=None, track_time=None, track_brightness=None,
          aiw_narrow_mode=None, track_ai_range=None,
          road_brightness=None, preserve_road_brightness=None,
          tree_brightness=None, grass_brightness=None, surface_albedo=None, cutout_albedo=None,
          grass_card_max_height=None,
          ground_albedo=None, road_albedo=None, tree_albedo=None,
          grass_albedo=None,
          track_split_distance_km=None, track_split_crop_distance_m=None,
          track_split_output_parts=None):
    """Print one line per check; True when nothing is missing."""
    import steam_paths
    rep = Report()
    print("checking setup")

    try:
        cfg = steam_paths.load_config()
    except ValueError as exc:
        rep.problem("config error: %s" % exc)
        cfg = None

    def _is_default(key, val):
        default_val = steam_paths.TRACK_CONFIG_DEFAULTS[key]
        if isinstance(default_val, bool):
            return bool(val) is default_val
        if isinstance(default_val, (int, float)) and isinstance(val, (int, float)):
            return abs(float(val) - float(default_val)) < 1e-9
        return val == default_val

    def _print_grouped(entries):
        groups = {"cli": [], "ini": [], "default": []}
        for key, cli_val in entries:
            cfg_val = cfg[key]
            src = cfg.get(key + "_source", "default")
            if cli_val is not None and cli_val != cfg_val:
                val = cli_val
                grp = "cli"
            else:
                val = cfg_val if cli_val is None else cli_val
                grp = "ini" if src == "ini" else "default"
            label = " (default)" if _is_default(key, val) else ""
            groups[grp].append("  %s=%s%s" % (key, steam_paths.format_ini_value(val), label))
        for grp, heading in (("cli", "(from CLI)"),
                             ("ini", "(from INI)"),
                             ("default", "(defaults)")):
            if not groups[grp]:
                continue
            print("            %s" % heading)
            for line in groups[grp]:
                print("            %s" % line)

    if cfg is not None:
        if cfg["exists"]:
            rep.ok("config         %s" % cfg["path"])
        else:
            rep.note("config         %s not found" % cfg["path"])
        _print_grouped([
            ("texture_scale", texture_scale),
            ("texture_scale_min_size", texture_scale_min_size),
            ("road_smoothness", road_smoothness),
            ("use_default_road_bump_amp", use_default_road_bump_amp),
            ("mesh_coarsening", mesh_coarsening),
            ("track_shadows", track_shadows),
            ("track_time", track_time),
            ("track_brightness", track_brightness),
            ("aiw_narrow_mode", aiw_narrow_mode),
            ("track_ai_range", track_ai_range),
            ("road_brightness", road_brightness),
            ("preserve_road_brightness", preserve_road_brightness),
            ("tree_brightness", tree_brightness),
            ("grass_brightness", grass_brightness),
            ("grass_card_max_height", grass_card_max_height),
            ("surface_albedo", surface_albedo),
            ("cutout_albedo", cutout_albedo),
            ("ground_albedo", ground_albedo),
            ("road_albedo", road_albedo),
            ("tree_albedo", tree_albedo),
            ("grass_albedo", grass_albedo),
            ("track_split_distance_km", track_split_distance_km),
            ("track_split_crop_distance_m", track_split_crop_distance_m),
            ("track_split_output_parts", track_split_output_parts),
        ])

    v = sys.version_info
    if v < (3, 10):
        rep.problem("Python %d.%d is too old" % v[:2],
                    "Install Python 3.10 or newer from python.org")
    else:
        rep.ok("Python %d.%d.%d" % v[:3])
    try:
        import numpy
        rep.ok("NumPy %s" % numpy.__version__)
    except ImportError:
        rep.problem("NumPy is not installed for this Python (%s)" % sys.executable,
                    "Run:  python -m pip install numpy")

    dist_hint = (
        "Ensure the standalone dist folder is complete (missing bundled tool/data)."
        if steam_paths.IS_STANDALONE
        else "Run 'python build_dist.py' first to build %s with bundled tools and data."
        % steam_paths.TOOLS_ROOT
    )
    if not steam_paths.IS_STANDALONE and not steam_paths.dist_ready():
        rep.problem(
            "dist/ tools bundle not found at %s" % steam_paths.TOOLS_ROOT,
            "Run 'python build_dist.py' first before running Python scripts directly.",
        )

    surfaces = os.path.join(steam_paths.AC_DIR, "system", "data", "surfaces.ini")
    if os.path.exists(surfaces):
        rep.ok("Assetto Corsa  %s" % steam_paths.AC_DIR)
    else:
        rep.problem("Assetto Corsa data not found (no %s)" % surfaces, dist_hint)

    if not os.path.isdir(steam_paths.AMS_DIR):
        rep.problem("Automobilista data not found (looked for %s)" % steam_paths.AMS_DIR, dist_hint)
    else:
        rep.ok("Automobilista  %s" % steam_paths.AMS_DIR)
        tdf = os.path.join(steam_paths.LOCATIONS, "terrain.tdf")
        if not os.path.exists(tdf):
            rep.problem("GameData\\Locations\\terrain.tdf is missing from Automobilista (%s)" % tdf,
                        dist_hint)

    if os.path.isfile(steam_paths.TEXCONV):
        rep.ok("texconv.exe    %s" % steam_paths.TEXCONV)
    else:
        rep.problem("texconv.exe not found at %s" % steam_paths.TEXCONV, dist_hint)

    from ams_crypt import encryptor_source
    encryptor = encryptor_source()
    if encryptor:
        rep.ok("AMS1 GMT/DDS encryption tool  %s" % encryptor)
    else:
        rep.problem("AMS1 requires encrypted GMT and DDS files, but no encryptor was found",
                    dist_hint + "\nOr pass --encryptor \"<path to rfactorcrypt.exe>\".")

    if install:
        if os.path.isdir(install):
            rep.ok("install into   %s" % install)
        else:
            rep.problem("install folder not found: %s" % install)

    if track_dir:
        check_track(rep, os.path.abspath(track_dir), layout)

    if need_blender:
        check_blender(rep, blender, dist_hint=dist_hint)

    free = shutil.disk_usage(steam_paths.APP_DIR).free / 1e9
    if free < MIN_FREE_GB:
        rep.note("only %.0f GB free on this drive; a build writes several GB "
                 "into out\\" % free)

    if rep.problems:
        print("\n%d problem(s) found: fix them and run again." % rep.problems)
        return False
    return True


def main():
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("track_dir", nargs="?")
    ap.add_argument("--layout")
    ap.add_argument("--blender")
    ap.add_argument("--ams")
    ap.add_argument("--ac")
    ap.add_argument("--texconv")
    ap.add_argument("--encryptor")
    args = ap.parse_args()
    if args.ams:
        os.environ["AC2AMS_GAME_DIR"] = os.path.abspath(args.ams)
    if args.ac:
        os.environ["AC2AMS_AC_DIR"] = os.path.abspath(args.ac)
    if args.texconv:
        os.environ["AC2AMS_TEXCONV"] = os.path.abspath(args.texconv)
    if args.encryptor:
        os.environ["AC2AMS_ENCRYPTOR"] = os.path.abspath(args.encryptor)
    import steam_paths
    if not args.blender:
        args.blender = steam_paths.BLENDER
    import track_zip
    if args.track_dir and track_zip.is_zip(args.track_dir):
        args.track_dir = track_zip.extract(args.track_dir)
    ok = check(args.track_dir, args.layout, args.blender, steam_paths.INSTALL_LOCATIONS)
    if ok:
        print("\nall good")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
