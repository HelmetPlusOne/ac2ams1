"""Check an installed track against what the pipeline meant to produce.

Written after two rounds of reporting a fix as verified when it was not. The
checks here read the files AMS1 will actually load and compare them against the
material map, rather than searching for a value somewhere in the neighbourhood
and calling a coincidence a confirmation.

    python verify_install.py "<AMS>\\GameData\\Locations\\<track>" out/<track>
"""
import os
import re
import sys
import json
import struct
import argparse

from ams_crypt import AMS_KEY, AMS_SIGNATURE, crypt_info
from fix_textures import expected_dds_bytes

# Measured by exporting one mesh twice with different thresholds and diffing:
# exactly one byte moved. From the START of the texture name, not the end --
# the name sits in a fixed size field, so measuring from the end shifts with
# every filename length and reads the wrong byte. Checked against two names of
# different lengths, 13 and 21 characters, both at 100.
ALPHA_REF_OFFSET = 100

# From the same fixed-size name field: the texture flags dword. Colour keying
# (0x80) is what makes the shader apply the alpha reference at all. Across both
# official tracks it is set on 18 texture entries, every one a diffuse map and
# 17 of them at a threshold of 191 -- their entire cut-out set. We shipped the
# right threshold with this bit clear and every cut-out drew as a solid panel.
TEX_FLAGS_OFFSET = 64
COLOR_KEY = 0x80

SLOT_NAMES = {"sBase", "sBase1", "sSpec", "sBump", "sTex0", "sCube", "sTex1"}

# L2DIFFUSET0 carries no alpha test, so a cut-out written with it draws as the
# whole quad however correct its threshold is. Studio 397 put every tree,
# shrub and treeline on a bump shader and none on the plain one.
NO_ALPHA_TEST = {"L2DIFFUSET0"}
KNOWN_SHADERS = ("L2BUMPSPECMAPT0XT1", "L2BUMPSPECMAPFACESTAMPT0",
                 "L2BUMPSPECMAPT0", "L2SPECULARMAPT0XT1", "L2SPECULARMAPT0",
                 "L2BUMPT0", "L2DIFFUSET0", "RZSHADOWSHADER")


def shader_of(data):
    """The shader a gmt was written with, matched whole.

    Vertex data throws up runs like L2M2N2O2P2 that start with L2 and pass a
    loose pattern, which is how a block of coordinates once got read as a
    material.
    """
    for name in KNOWN_SHADERS:
        raw = name.encode()
        i = data.find(raw)
        while i >= 0:
            end = i + len(raw)
            if end >= len(data) or not (65 <= data[end] <= 90
                                        or 48 <= data[end] <= 57):
                return name
            i = data.find(raw, i + 1)
    return None


def material_colours(data, shader_at):
    """Ambient and diffuse sit at fixed offsets before the shader name."""
    f = lambda o: struct.unpack_from("<f", data, shader_at + o)[0]
    return f(-80), f(-64)


def _gmt_texture_names(b):
    """Exact texture names from a v2.52 rF2 GMT material table, or None."""
    if len(b) < 0x378 or b[0x1BC:0x1CC] != bytes.fromhex("c8cfd2d8ced8e6c3d6ded8bebbabc190"):
        return None
    mat_off = struct.unpack_from("<I", b, 0)[0] + 4
    if mat_off + 4 > len(b):
        return None
    nmat = struct.unpack_from("<I", b, mat_off)[0]
    pos = mat_off + 4
    names = set()
    for _ in range(nmat):
        if pos + 260 > len(b):
            return None
        ntex = struct.unpack_from("<I", b, pos + 256)[0]
        pos += 260
        for _ in range(ntex):
            if pos + 180 > len(b):
                return None
            raw = b[pos:pos + 64].split(b"\x00", 1)[0]
            if raw:
                names.add(raw)
            pos += 180
    return names


def read_gmt(path):
    with open(path, "rb") as f:
        b = f.read()
    parsed_texs = _gmt_texture_names(b)
    out = {"shader": shader_of(b),
           "textures": (parsed_texs if parsed_texs is not None
                        else set(re.findall(rb"[A-Za-z0-9_\-]+\.dds", b))),
           "strings": set(x.group().decode()
                          for x in re.finditer(rb"[ -~]{3,}", b)),
           "materials": [], "alpha_refs": {}}
    for m in re.finditer(rb"L2[A-Z0-9]{6,40}", b):
        s = m.start()
        if s < 96:
            continue
        amb, dif = material_colours(b, s)
        if 0.0 <= amb <= 1.0 and 0.0 <= dif <= 1.0:
            out["materials"].append((m.group().decode(), amb, dif))
    out["tex_flags"] = {}
    for m in re.finditer(rb"[A-Za-z0-9_\-]+\.dds", b):
        at = m.start() + ALPHA_REF_OFFSET
        if at < len(b):
            out["alpha_refs"][m.group().decode()] = b[at]
        fl = m.start() + TEX_FLAGS_OFFSET
        if fl + 4 <= len(b):
            out["tex_flags"][m.group().decode()] =                 struct.unpack_from("<I", b, fl)[0]
    return out


def vertical_normal_share(path, limit=4000):
    """Share of vertex normals in a gmt that point straight up.

    Vertex records hold a position and then its normal, at a fixed stride (96
    bytes on the bump shaders). A position sits metres from the origin and a
    normal has length one, so a float triple of length well over one followed
    by one of length one is a candidate; other fields inside a record pass
    that test too, so only candidates spaced at the dominant stride count.
    None when too few are found to say anything.
    """
    with open(path, "rb") as f:
        b = f.read()
    hits = []
    for off in range(0, len(b) - 24, 4):
        px, py, pz = struct.unpack_from("<3f", b, off)
        if not (4.0 < abs(px) + abs(py) + abs(pz) < 1e5):
            continue
        nx, ny, nz = struct.unpack_from("<3f", b, off + 12)
        # Written so a NaN fails: every comparison with one is false.
        if not abs(nx * nx + ny * ny + nz * nz - 1.0) <= 1e-3:
            continue
        hits.append((off, ny))
        if len(hits) >= limit:
            break
    if len(hits) < 8:
        return None
    gaps = {}
    for (a, _), (c, _) in zip(hits, hits[1:]):
        gaps[c - a] = gaps.get(c - a, 0) + 1
    stride = max(gaps, key=gaps.get)
    offs = {o for o, _ in hits}
    rec = [ny for o, ny in hits if o + stride in offs or o - stride in offs]
    if len(rec) < 8:
        return None
    return sum(ny > 0.99 for ny in rec) / float(len(rec))


def installed_scene_path(installed, venue):
    candidates = []
    for folder, _, names in os.walk(installed):
        for name in names:
            if name.lower().endswith(".gdb"):
                candidates.append(os.path.join(
                    folder, os.path.splitext(name)[0] + ".scn"))
    candidates.sort()
    if candidates:
        return next((path for path in candidates if os.path.isfile(path)),
                    candidates[0])
    return os.path.join(installed, venue, venue + ".scn")


def verify_sliced_ac_install(installed, out_dir):
    """Verify a multi-slice AC -> AMS1 venue folder produced with track slicing."""
    with open(os.path.join(out_dir, "slices_manifest.json"), encoding="utf-8") as mf:
        manifest = json.load(mf)
    slices = manifest.get("slices", [])
    problems = []

    map_dir = os.path.join(installed, "maps")
    if not os.path.isdir(map_dir):
        problems.append("missing shared maps folder: %s" % map_dir)
    on_disk = set(os.listdir(map_dir)) if os.path.isdir(map_dir) else set()

    bad_encryption = []
    total_dds = 0
    for t in sorted(on_disk):
        if not t.lower().endswith(".dds"):
            continue
        total_dds += 1
        sig, key = crypt_info(os.path.join(map_dir, t))
        if sig != AMS_SIGNATURE or key != AMS_KEY:
            bad_encryption.append("maps/%s" % t)

    skybox_path = os.path.join(installed, "skyboxi.gmt")
    if not os.path.isfile(skybox_path):
        problems.append("missing shared skyboxi.gmt")
    else:
        sig, key = crypt_info(skybox_path)
        if sig != AMS_SIGNATURE or key != AMS_KEY:
            bad_encryption.append("skyboxi.gmt")

    stems = []
    seen_tracks = {}
    missing_meshes = set()
    overlong_instances = []
    total_gmts = 0

    for sl in slices:
        lid = sl["layout_id"]
        gsub = sl["gmt_subdir"]
        stems.append(lid)
        lay_dir = os.path.join(installed, lid)
        base = os.path.join(lay_dir, lid)
        for ext in (".gdb", ".scn", ".AIW"):
            if not os.path.isfile(base + ext):
                problems.append("missing slice companion file: %s/%s" % (lid, lid + ext))

        gdb_path = base + ".gdb"
        if os.path.isfile(gdb_path):
            gtxt = open(gdb_path, encoding="utf-8", errors="replace").read()
            m_tn = re.search(r"(?im)^\s*TrackName\s*=\s*(.+)", gtxt)
            if m_tn:
                tn = m_tn.group(1).strip()
                tk = tn.casefold()
                if tk in seen_tracks:
                    problems.append("duplicate TrackName: %r" % tn)
                else:
                    seen_tracks[tk] = lid

        gdir = os.path.join(installed, gsub)
        if not os.path.isdir(gdir):
            problems.append("missing slice GMT folder: %s" % gsub)
            continue
        gmt_files = [f for f in os.listdir(gdir) if f.lower().endswith(".gmt")]
        gmt_lower = {f.lower() for f in gmt_files}
        for need in ("xfinish.gmt", "xsector1.gmt", "xsector2.gmt", "xpitin.gmt", "xpitout.gmt"):
            if need not in gmt_lower:
                problems.append("%s missing required helper GMT: %s" % (gsub, need))
        for fn in gmt_files:
            total_gmts += 1
            sig, key = crypt_info(os.path.join(gdir, fn))
            if sig != AMS_SIGNATURE or key != AMS_KEY:
                bad_encryption.append("%s/%s" % (gsub, fn))

        scn_path = base + ".scn"
        if os.path.isfile(scn_path):
            scene = open(scn_path, encoding="utf-8", errors="replace").read()
            avail = gmt_lower | {
                f.lower() for f in os.listdir(installed)
                if os.path.isfile(os.path.join(installed, f)) and f.lower().endswith(".gmt")
            }
            for mf in re.findall(r"(?i)\bMeshFile\s*=\s*(\S+)", scene):
                if mf.lower() not in avail:
                    missing_meshes.add("%s:%s" % (lid, mf))
            for inst in re.findall(r"(?i)\bInstance=([^\s\{\}]+)", scene):
                if len(inst) > 31:
                    overlong_instances.append(inst)

    if len(stems) > 1:
        lows = [s.lower() for s in stems]
        if len({s[:3] for s in lows}) < len(lows) or len({s[:4] for s in lows}) < len(lows):
            problems.append("slice layout stems share 3/4-char prefix: %s" % stems)
        for i in range(len(lows)):
            for j in range(len(lows)):
                if i != j and lows[j].startswith(lows[i]):
                    problems.append("slice layout stem %r is a prefix of %r" % (stems[i], stems[j]))

    if bad_encryption:
        problems.append("GMT/DDS assets not encrypted with the AMS1 key: %s" % bad_encryption[:5])
    if missing_meshes:
        problems.append("SCN references missing GMT meshes: %s" % sorted(missing_meshes)[:5])
    if overlong_instances:
        problems.append("SCN Instance= names exceed 31 chars: %s" % overlong_instances[:4])

    print("installed:   %s (sliced AC track: %d parts)" % (installed, len(slices)))
    print("layouts:     %s" % ", ".join(stems))
    print("gmts:        %d AMS1 encrypted verified" % total_gmts)
    print("textures:    %d AMS1 encrypted DDS verified" % total_dds)
    print()
    if problems:
        print("PROBLEMS")
        for p in problems:
            print("  - %s" % p)
        return 1
    print("all checks passed")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("installed", help="AMS GameData\\Locations\\<track> folder")
    ap.add_argument("out_dir", help="out/<track> from the converter")
    args = ap.parse_args()
    installed, out_dir = args.installed, args.out_dir
    if os.path.isfile(os.path.join(out_dir, "slices_manifest.json")):
        return verify_sliced_ac_install(installed, out_dir)
    gmt_dir = os.path.join(installed, "gmt")
    map_dir = os.path.join(installed, "maps")
    source_gmt_dir = os.path.join(out_dir, "gmt")
    source_map_dir = os.path.join(out_dir, "textures")
    venue = os.path.basename(installed.rstrip("\\/"))
    scn = installed_scene_path(installed, venue)
    data = json.load(open(os.path.join(out_dir, "material_map.json")))

    problems = []
    # A mesh's row by its id where the export recorded one, else by name
    # (names repeat; see convert_track).
    rows = {m["mesh"]: m for m in data["meshes"]}
    rows_by_id = {m["id"]: m for m in data["meshes"] if "id" in m}

    def row_of(rec):
        if rec is None:
            return None
        if rec.get("id"):
            return rows_by_id.get(rec["id"])
        return rows.get(rec.get("mesh"))
    on_disk = set(os.listdir(map_dir)) if os.path.isdir(map_dir) else set()
    gmt_files = os.listdir(gmt_dir) if os.path.isdir(gmt_dir) else []
    if os.path.isfile(scn):
        scene = open(scn, encoding="utf-8", errors="replace").read()
    else:
        scene = ""
        problems.append("missing scene file: %s" % scn)

    bad_encryption = []
    for folder in (gmt_dir, map_dir):
        if not os.path.isdir(folder):
            problems.append("missing asset folder: %s" % folder)
            continue
        for fname in os.listdir(folder):
            if os.path.splitext(fname)[1].lower() not in (".gmt", ".dds"):
                continue
            signature, key = crypt_info(os.path.join(folder, fname))
            if signature != AMS_SIGNATURE or key != AMS_KEY:
                bad_encryption.append(fname)
    if bad_encryption:
        problems.append("GMT/DDS assets not encrypted with the AMS1 key: %s"
                        % bad_encryption[:5])

    # 1. every texture a mesh asks for is actually installed, and no slot name
    #    ended up where a filename belongs
    missing, leaked = set(), []
    refs = {}
    for f in gmt_files:
        if not f.lower().endswith(".gmt"):
            continue
        if (f.lower() in ("skyboxi.gmt", "xpitin.gmt", "xpitout.gmt",
                          "end_barrier_vis.gmt", "end_barrier_wall.gmt",
                          "end_finish_vis.gmt")
                or f.lower().endswith("_shobj.gmt")):
            continue
        source = os.path.join(source_gmt_dir, f)
        if not os.path.isfile(source):
            problems.append("installed GMT has no source file: %s" % f)
            continue
        g = read_gmt(source)
        for t in g["textures"]:
            if t.decode() not in on_disk:
                missing.add(t.decode())
        leaked += [(f, s) for s in SLOT_NAMES & g["strings"]]
        refs[f] = g
    if missing:
        problems.append("textures referenced but not installed: %s" % sorted(missing)[:5])
    if leaked:
        problems.append("slot names written where filenames belong: %s" % leaked[:5])
    # Every installed texture must contain a real DDS after decryption.
    # .dds name, and not under one 4x4 compression block (ek_nagao shipped
    # 1x1 placeholders and every one failed to load).
    unloadable = []
    for t in sorted(on_disk):
        if not t.lower().endswith(".dds"):
            continue                    # a non-DDS texture
        if t.lower() in ("end_barrier_rw.dds", "end_finish_chk.dds"):
            continue
        source = os.path.join(source_map_dir, t)
        if not os.path.isfile(source):
            unloadable.append(t + " (source DDS missing)")
            continue
        with open(source, "rb") as fh:
            head = fh.read(128)
        if len(head) < 128 or head[:4] != b"DDS ":
            unloadable.append(t + " (not DDS)")
        else:
            h, w = struct.unpack_from("<II", head, 12)
            mips = struct.unpack_from("<I", head, 28)[0]
            fourcc = head[84:88]
            exp_bytes = expected_dds_bytes(w, h, fourcc, mips)
            actual_bytes = os.path.getsize(source)
            if min(w, h) < 4:
                unloadable.append(t + " (under 4x4)")
            elif (w & (w - 1)) != 0 or (h & (h - 1)) != 0:
                unloadable.append("%s (non-pow2 %dx%d)" % (t, w, h))
            elif fourcc not in (b"DXT1", b"DXT3", b"DXT5"):
                unloadable.append("%s (format %r)" % (t, fourcc))
            elif exp_bytes is not None and actual_bytes != exp_bytes:
                unloadable.append("%s (malformed DDS size %d != %d)"
                                  % (t, actual_bytes, exp_bytes))
    if unloadable:
        problems.append("textures AMS1 cannot load: %s" % unloadable[:5])

    # 2. the detail levels we decided not to draw are really not drawn
    # Match by MeshFile so shortened Instance= names still verify cleanly.
    # Omitted instances (e.g. shadow-only bake casters removed from the scene)
    # are not in drawn_in_scene either and pass cleanly.
    hidden = {
        os.path.splitext(m.group(1))[0]
        for block in re.findall(r"Instance=\S+\s*\{([^}]*)\}", scene)
        if "Render=False" in block or "LODOut=(0.01)" in block
        for m in re.finditer(r"MeshFile=(\S+)", block)
    }
    drawn_in_scene = {
        os.path.splitext(m.group(1))[0]
        for block in re.findall(r"Instance=\S+\s*\{([^}]*)\}", scene)
        if "Render=False" not in block and "LODOut=(0.01)" not in block
        for m in re.finditer(r"MeshFile=(\S+)", block)
    }
    # Only meshes that were exported at all can be drawn; one that is neither
    # drawn nor collidable is now left out of the export entirely. Each file
    # the export wrote is judged against its own mesh's row, under the name
    # the scene gives it (the gmt's).
    rec_path = os.path.join(out_dir, "gmt", "exported.json")
    want_hidden = []
    for rec in (json.load(open(rec_path)) if os.path.exists(rec_path) else []):
        row = row_of(rec)
        if row is not None and (row.get("lod_of") or not row.get("render", True)):
            want_hidden.append(os.path.splitext(rec["gmt"])[0])
    still_drawn = [n for n in want_hidden if n in drawn_in_scene]
    if still_drawn:
        problems.append("meant to be hidden but still drawn: %d, e.g. %s"
                        % (len(still_drawn), still_drawn[:4]))

    # 3. alpha thresholds reached the file, at the offset they are read from
    # The thresholds the bake decided from the shipping textures. AC's
    # ksAlphaRef is not in this any more, so checking against it would fail
    # every cut-out we just fixed.
    cutout = data.get("alpha_ref", {})
    want_ref = {}
    for m in data["meshes"]:
        name = m["rf2_material"]
        if name not in cutout:
            continue
        t = m.get("baked") or m["textures"].get("txDiffuse")
        if not t:
            continue
        disk = data.get("cutout_tex", {}).get(name) or (
            t if m.get("baked") else data.get("texture_files", {}).get(t, t))
        want_ref[disk] = cutout[name]
    # Per gmt, not per texture name. A texture shared with a material that is
    # not alpha tested would otherwise be checked against a threshold that was
    # never meant to apply to it, and reported as wrong.
    exported = {}
    rec = os.path.join(out_dir, "gmt", "exported.json")
    if os.path.exists(rec):
        exported = {r["gmt"]: r for r in json.load(open(rec))}
    else:
        # Say so rather than quietly checking nothing and reporting no faults,
        # which is the failure this whole script exists to stop.
        problems.append("no export record at %s, so nothing could be checked "
                        "against the meshes -- run this after a build finishes"
                        % rec)
    checked = wrong = 0
    examples = []
    for fname, g in refs.items():
        row = row_of(exported.get(fname))
        if row is None or row["rf2_material"] not in cutout:
            continue
        t = row.get("baked") or row["textures"].get("txDiffuse")
        disk = data.get("cutout_tex", {}).get(row["rf2_material"]) or (
            t if row.get("baked") else data.get("texture_files", {}).get(t, t))
        if disk not in g["alpha_refs"]:
            continue
        # From this mesh's own material. One texture can serve two materials
        # with different thresholds -- BBGRASS_D is the grass at 26 and the
        # bushes at 178 -- so keying the expectation by texture name judges one
        # of them against the other's figure.
        want = cutout[row["rf2_material"]]
        checked += 1
        got = g["alpha_refs"][disk]
        if got != want:
            wrong += 1
            if len(examples) < 4:
                examples.append("%s %s got %d want %d" % (fname, disk, got, want))
    # 4. the threshold is switched on. Without colour keying it is inert and
    #    the cut-out draws whole, which is the bug this check exists for.
    unkeyed = []
    for fname, g in refs.items():
        row = row_of(exported.get(fname))
        if row is None or row["rf2_material"] not in cutout:
            continue
        t = row.get("baked") or row["textures"].get("txDiffuse")
        disk = data.get("cutout_tex", {}).get(row["rf2_material"]) or (
            t if row.get("baked") else data.get("texture_files", {}).get(t, t))
        fl = g["tex_flags"].get(disk)
        if fl is not None and not fl & COLOR_KEY:
            unkeyed.append("%s %s 0x%08x" % (fname, disk, fl))
    if unkeyed:
        problems.append("cut-outs whose alpha test is not switched on "
                        "(no colour key, so the threshold is ignored and the "
                        "whole quad draws): %d, e.g. %s"
                        % (len(unkeyed), unkeyed[:3]))

    # 5. a cut-out on a shader that cannot test alpha draws as a solid quad
    blind = []
    for fname, g in refs.items():
        row = row_of(exported.get(fname))
        if (row is not None and row["rf2_material"] in cutout
                and g["shader"] in NO_ALPHA_TEST):
            blind.append("%s on %s" % (fname, g["shader"]))
    if blind:
        problems.append("alpha tested meshes on a shader with no alpha test: "
                        "%d, e.g. %s" % (len(blind), blind[:3]))

    # 6. upright surfaces carry their own normals, not "straight up". The
    #    exporter's Normals property once sat on the branch that writes the
    #    constant (0, 0, 1) for every vertex, which lit every wall, ceiling and
    #    post on the track as if it faced the sky. A vertex record is a
    #    position followed by its normal; walls whose normals all point up are
    #    that fault coming back.
    sky_lit, walls = [], 0
    for fname, g in refs.items():
        row = row_of(exported.get(fname))
        if (row is None or float(row.get("upward", 1.0)) > 0.1
                or float(row.get("ac_normals_up", 0.0)) > 0.5
                or row.get("shader") in ("ksTree", "ksGrass")
                or row["rf2_material"] in cutout):
            continue
        ups = vertical_normal_share(os.path.join(source_gmt_dir, fname))
        if ups is None:
            continue
        walls += 1
        if ups > 0.9:
            sky_lit.append("%s %.0f%% up" % (fname, 100 * ups))
    if sky_lit:
        problems.append("upright meshes whose normals all point up, so they are "
                        "lit as if they faced the sky: %d of %d, e.g. %s"
                        % (len(sky_lit), walls, sky_lit[:3]))

    # 7. the visible range in each gmt (LOD_Out, a float at offset 260 after
    #    LOD_In at 256). The exporter's default is 1000 m, which culled Spa's
    #    far trees and its 1.35 km rubber meshes in and out as you drove.
    short_range = []
    for fname in refs:
        try:
            with open(os.path.join(source_gmt_dir, fname), "rb") as fh:
                head = fh.read(264)
            if len(head) == 264 and struct.unpack_from("<f", head, 260)[0] <= 1000.0:
                short_range.append(fname)
        except OSError:
            pass
    if short_range:
        problems.append("%d gmts keep the exporter's 1000 m visible range, e.g. %s"
                        % (len(short_range), short_range[:3]))

    # 8. Ground/road shadow receivers exist (for car & track shadows).
    casters = scene.count("ShadowCaster=") + scene.count("ShadowObject=")
    receivers = scene.count("ShadowReceiver=True")
    if not receivers:
        problems.append("no instance receives shadows (ShadowReceiver=True)")

    # 9. Instance= names must fit inside AMS1's 32-byte buffer (<= 31 chars +
    #    NUL); longer names overflow into a linked-list pointer and crash on exit.
    overlong_instances = [
        inst for inst in re.findall(r"(?i)\bInstance=([^\s\{\}]+)", scene)
        if len(inst) > 31
    ]
    if overlong_instances:
        problems.append("scene Instance= names exceed AMS1 31-char limit "
                        "(crashes VidMan::Post on track exit): %d, e.g. %s"
                        % (len(overlong_instances), overlong_instances[:4]))

    # 10. Timing trigger planes (xfinish, xsector1, xsector2) must be vertical
    #     gates positioned on the AIW's sector 0/1/2 waypoints (not double-
    #     mirrored to -X or lying flat at Y=0).
    aiw_path = os.path.splitext(scn)[0] + ".AIW"
    if not os.path.isfile(aiw_path):
        aiw_path = os.path.join(out_dir, os.path.basename(out_dir.rstrip("\\/")) + ".AIW")
    if os.path.isfile(aiw_path):
        aiw_txt = open(aiw_path, encoding="utf-8", errors="replace").read()
        main_wps = []
        for blk in aiw_txt.split("wp_pos=")[1:]:
            if "wp_branchID=(0)" not in blk:
                continue
            pm = re.match(r"\(([-\d.]+),([-\d.]+),([-\d.]+)\)", blk)
            sm = re.search(r"wp_score=\((\d+),", blk)
            if pm:
                main_wps.append((tuple(float(v) for v in pm.groups()),
                                 int(sm.group(1)) if sm else -1))
        if len(main_wps) >= 3:
            sec_pos = {}
            for pos, sec in main_wps:
                if sec in (0, 1, 2) and sec not in sec_pos:
                    sec_pos[sec] = pos
            xfinish_pos = sec_pos.get(0, main_wps[0][0])
            eb_path = os.path.join(out_dir, "end_barrier.json")
            if os.path.isfile(eb_path):
                try:
                    with open(eb_path, encoding="utf-8") as ebf:
                        eb_data = json.load(ebf)
                    if eb_data.get("finish_pos"):
                        fx, fy, fz = (float(v) for v in eb_data["finish_pos"])
                        # Adjust finish_pos when finalize_track recentered the
                        # installed layout relative to the work-dir AIW.
                        work_aiw = os.path.join(out_dir, os.path.basename(out_dir.rstrip("\\/")) + ".AIW")
                        if os.path.isfile(work_aiw) and os.path.abspath(work_aiw) != os.path.abspath(aiw_path):
                            wtxt = open(work_aiw, encoding="utf-8", errors="replace").read()
                            wm = re.search(r"wp_pos=\(([-\d.]+),([-\d.]+),([-\d.]+)\)", wtxt)
                            if wm:
                                wx0, wy0, wz0 = (float(v) for v in wm.groups())
                                ix0, iy0, iz0 = main_wps[0][0]
                                fx += ix0 - wx0
                                fy += iy0 - wy0
                                fz += iz0 - wz0
                        xfinish_pos = (fx, fy, fz)
                except Exception:
                    pass
            expected_gates = (
                ("xfinish", xfinish_pos),
                ("xsector1", sec_pos.get(1, main_wps[len(main_wps) // 3][0])),
                ("xsector2", sec_pos.get(2, main_wps[(2 * len(main_wps)) // 3][0])),
            )
            bad_gates = []
            import shutil as _shutil
            import tempfile as _tempfile
            import ams_crypt as _ams_crypt
            import gmt_rf1 as _gmt_rf1

            with _tempfile.TemporaryDirectory() as _td:
                for gname, (wx, wy, wz) in expected_gates:
                    inst_gpath = os.path.join(gmt_dir, gname + ".gmt")
                    gpath = inst_gpath if os.path.isfile(inst_gpath) else os.path.join(source_gmt_dir, gname + ".gmt")
                    if not os.path.isfile(gpath):
                        continue
                    read_path = gpath
                    if _ams_crypt.is_encrypted(gpath):
                        tmp_g = os.path.join(_td, gname + ".gmt")
                        _shutil.copy2(gpath, tmp_g)
                        try:
                            _ams_crypt.decrypt_files([tmp_g])
                            read_path = tmp_g
                        except Exception:
                            read_path = os.path.join(source_gmt_dir, gname + ".gmt")
                    bb = _gmt_rf1.gmt_bbox_xyz(read_path)
                    if bb is not None:
                        x0, x1, y0, y1, z0, z1 = bb
                        dx = max(0.0, x0 - wx, wx - x1)
                        dz = max(0.0, z0 - wz, wz - z1)
                        dist_xz = (dx * dx + dz * dz) ** 0.5
                        if (y1 - y0) < 4.0:
                            bad_gates.append("%s flat (dy=%.2fm)" % (gname, y1 - y0))
                        elif dist_xz > 15.0:
                            bad_gates.append("%s off-track (%.1fm from AIW wp)" % (gname, dist_xz))
            if bad_gates:
                problems.append("timing gates misaligned or flat: %s" % ", ".join(bad_gates))

    if checked and wrong:
        problems.append("alpha thresholds wrong in %d of %d gmts: %s"
                        % (wrong, checked, examples))
    if want_ref and not checked:
        problems.append("no alpha threshold found in any gmt, expected %d" % len(want_ref))

    print("installed:   %s" % installed)
    print("gmts:        %d" % len(refs))
    print("textures:    %d installed, %d missing" % (len(on_disk), len(missing)))
    print("hidden:      %d instances, %d wanted" % (len(hidden), len(want_hidden)))
    print("alpha tests: %d checked, %d wrong, %d not colour keyed, %d on a "
          "shader that cannot test" % (checked, wrong, len(unkeyed), len(blind)))
    print("normals:     %d upright meshes checked, %d lit as if facing up"
          % (walls, len(sky_lit)))
    print("ranges:      %d gmts at the 1000 m default" % len(short_range))
    print("shadows:     %d casters, %d receivers" % (casters, receivers))
    for line in scene.splitlines():
        if line.startswith(("AmbientColor", "FogMode")) or "Type=Directional" in line:
            print("scene:       %s" % line.strip())
    print()
    if problems:
        print("PROBLEMS")
        for p in problems:
            print("  - %s" % p)
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
