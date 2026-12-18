"""Generate an Automobilista 1 (AMS1) .AIW file from an AMS1 .Vcr replay and track .SCN/.GMT files.

Completely independent of any existing .AIW file or Assetto Corsa source files.
Supports drag-and-drop onto ac2ams1.exe or direct CLI invocation:

    ac2ams1.exe "<path to replay.Vcr>"
    ac2ams1.exe vcr_aiw "<path to replay.Vcr>" [--out <output.AIW>] [--slot <N>]
"""
import argparse
import gzip
import math
import os
import re
import shutil
import struct
import sys
import tempfile
import numpy as np

import ams_crypt
import gmt_rf1
import make_aiw
import steam_paths


MAX_VCR_GRID_SPOTS = 36


class _TriBuffer:
    """Minimal triangle buffer compatible with make_aiw.SurfaceProbe / WallProbe."""

    def __init__(self):
        self.data = bytearray()


def parse_vcr(vcr_path):
    """Parse an AMS1 (RAMS) or gMotor2 (IRSR) .Vcr replay file.

    Returns a dict with ``scn_name``, ``aiw_name``, ``cars``, ``n_frames``,
    ``dur``, and ``car_pts`` (``slot -> [(t, x, y, z), ...]``).
    """
    with open(vcr_path, "rb") as f:
        raw = f.read()
    data = gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw

    idx_rams = data.find(b"RAMS", 0, 128)
    idx_irsr = data.find(b"IRSR", 0, 128)

    if idx_rams >= 0:
        pos = idx_rams + 4
        ver, = struct.unpack_from("<f", data, pos)
        pos += 4
        srs_len, = struct.unpack_from("<I", data, pos)
        pos += 4 + srs_len + 5
        scn_len, = struct.unpack_from("<I", data, pos)
        pos += 4
        scn_name = data[pos:pos + scn_len].decode("latin1", "replace").strip("\x00")
        pos += scn_len
        aiw_len, = struct.unpack_from("<I", data, pos)
        pos += 4
        aiw_name = data[pos:pos + aiw_len].decode("latin1", "replace").strip("\x00")
        pos += aiw_len + 4
        num_cars, = struct.unpack_from("<I", data, pos)
        pos += 4
        if num_cars > 256:
            raise ValueError("Corrupt .Vcr car count (%d): %s" % (num_cars, vcr_path))

        cars = []
        for _ in range(num_cars):
            slot = data[pos]
            pos += 1
            l1 = data[pos]
            s1 = data[pos + 1:pos + 1 + l1].decode("latin1", "replace")
            pos += 1 + l1
            l2 = data[pos]
            s2 = data[pos + 1:pos + 1 + l2].decode("latin1", "replace")
            pos += 1 + l2
            veh_file = data[pos:pos + 32].split(b"\x00", 1)[0].decode("latin1", "replace")
            pos += 32 + 32 + 20
            cars.append({"slot": slot, "driver1": s1, "driver2": s2, "car": veh_file})

        pos += 12
        _nf, _ne, _t_off, _t0, _t1, dur = struct.unpack_from("<IIffff", data, pos)
        pos += 24

        car_pts = {}
        frames_read = 0
        while pos + 6 <= len(data):
            t, count = struct.unpack_from("<fH", data, pos)
            pos += 6
            for _ in range(count):
                if pos + 5 > len(data):
                    break
                slot = data[pos]
                sz = data[pos + 1]
                b3 = data[pos + 3]
                if sz == 52 and (b3 & 0xF8) == 0x00 and pos + 45 <= len(data):
                    x, y, z = struct.unpack_from("<3f", data, pos + 33)
                    car_pts.setdefault(slot, []).append((t, x, y, z))
                pos += 5 + sz
            frames_read += 1

        return {
            "ver": ver,
            "scn_name": scn_name,
            "aiw_name": aiw_name,
            "cars": cars,
            "n_frames": frames_read,
            "dur": dur,
            "car_pts": car_pts,
        }

    if idx_irsr >= 0:
        pos = idx_irsr + 4
        ver, = struct.unpack_from("<f", data, pos)
        pos += 4
        scn_len, = struct.unpack_from("<I", data, pos)
        pos += 4
        scn_name = data[pos:pos + scn_len].decode("latin1", "replace").strip("\x00")
        pos += scn_len
        aiw_len, = struct.unpack_from("<I", data, pos)
        pos += 4
        aiw_name = data[pos:pos + aiw_len].decode("latin1", "replace").strip("\x00")
        pos += aiw_len + 11
        num_cars, = struct.unpack_from("<I", data, pos)
        pos += 4
        if num_cars > 256:
            raise ValueError("Corrupt .Vcr car count (%d): %s" % (num_cars, vcr_path))
        cars = []
        for _ in range(num_cars):
            slot = data[pos]
            pos += 1
            l1 = data[pos]
            s1 = data[pos + 1:pos + 1 + l1].decode("latin1", "replace")
            pos += 1 + l1
            l2 = data[pos]
            s2 = data[pos + 1:pos + 1 + l2].decode("latin1", "replace")
            pos += 1 + l2
            car_file = data[pos:pos + 64].split(b"\x00", 1)[0].decode("latin1", "replace")
            pos += 64 + 68 + 4
            cars.append({"slot": slot, "driver1": s1, "driver2": s2, "car": car_file})
        pos += 1
        _nf, _ne, dur = struct.unpack_from("<IIf", data, pos)
        pos += 12
        car_pts = {}
        frames_read = 0
        while pos + 6 <= len(data):
            t, count = struct.unpack_from("<fH", data, pos)
            pos += 6
            for _ in range(count):
                if pos + 4 > len(data):
                    break
                slot = data[pos]
                sz = data[pos + 1]
                b2 = data[pos + 2]
                b3 = data[pos + 3]
                if b2 == 0x00 and (b3 & 0xF8) == 0x20:
                    if pos + 45 <= len(data):
                        x, y, z = struct.unpack_from("<3f", data, pos + 33)
                        car_pts.setdefault(slot, []).append((t, x, y, z))
                    pos += 5 + sz
                else:
                    pos += 4 + sz
            frames_read += 1
        return {
            "ver": ver,
            "scn_name": scn_name,
            "aiw_name": aiw_name,
            "cars": cars,
            "n_frames": frames_read,
            "dur": dur,
            "car_pts": car_pts,
        }

    raise ValueError("Not a valid AMS1/gMotor .Vcr replay file (missing RAMS/IRSR header): %s" % vcr_path)


def locate_scn_from_vcr(vcr_path, scn_name, search_roots=None):
    """Locate the AMS1 .SCN (or .TRK) file referenced by a .Vcr replay.

    Returns ``(scn_path, ams1_root)``. Raises ``FileNotFoundError`` if not found.
    """
    if not scn_name:
        raise FileNotFoundError("VCR header does not contain a .SCN track filename.")

    candidate_roots = []
    if search_roots is not None:
        for r in search_roots:
            if r and os.path.isdir(r):
                candidate_roots.append((os.path.abspath(r), os.path.abspath(r)))
    else:
        # 1. Walk up from VCR path looking for GameData/Locations
        cur = os.path.dirname(os.path.abspath(vcr_path))
        for _ in range(6):
            loc = os.path.join(cur, "GameData", "Locations")
            if os.path.isdir(loc):
                candidate_roots.append((loc, cur))
                break
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent

        # 2. Installed Automobilista 1 directory via Steam
        ams_dir = steam_paths.game_dir("Automobilista")
        if ams_dir:
            loc = os.path.join(ams_dir, "GameData", "Locations")
            if os.path.isdir(loc) and all(
                os.path.normcase(loc) != os.path.normcase(c[0]) for c in candidate_roots
            ):
                candidate_roots.append((loc, ams_dir))

        # 3. Converter's own out/ folder next to ac2ams1.exe
        out_dir = os.path.join(steam_paths.app_dir(), "out")
        if os.path.isdir(out_dir) and all(
            os.path.normcase(out_dir) != os.path.normcase(c[0]) for c in candidate_roots
        ):
            candidate_roots.append((out_dir, out_dir))

    target_lo = scn_name.lower()
    searched = []
    for loc_dir, ams_root in candidate_roots:
        searched.append(loc_dir)
        for root, _dirs, files in os.walk(loc_dir):
            for fn in files:
                if fn.lower() == target_lo:
                    return os.path.join(root, fn), ams_root

    where = ", ".join(searched) if searched else "(no AMS1 Locations folder found)"
    raise FileNotFoundError(
        "Could not locate AMS1 track file '%s' referenced by VCR. Searched: %s"
        % (scn_name, where)
    )


def _gmt_first_material_name(gmt_path):
    """Read the first material name from an unencrypted rF1/AMS1 GMT v2.00 file."""
    try:
        with open(gmt_path, "rb") as f:
            head = f.read(16)
            if len(head) < 4:
                return ""
            mat_off = struct.unpack_from("<I", head, 0)[0] + 4
            f.seek(mat_off)
            mbuf = f.read(68)
            if len(mbuf) < 8:
                return ""
            nmat = struct.unpack_from("<I", mbuf, 0)[0]
            if nmat == 0 or nmat > 512:
                return ""
            raw = mbuf[4:68].split(b"\x00", 1)[0]
            if not raw or any(b < 32 or b >= 127 for b in raw):
                return ""
            return raw.decode("ascii", "replace").strip()
    except OSError:
        return ""


def _is_paved_surface(gmt_name, mat_name=""):
    """Classify an AMS1/rF1 GMT into paved road vs non-paved ground/wall."""
    non_paved_prefixes = (
        "GRAS", "GRVL", "GRAV", "SAND", "DIRT", "RMBL", "CURB", "KERB",
        "RUMBLE", "WALL", "TWAL", "GRDR", "BARR", "FENC", "TYRE", "TIRE",
        "SOIL", "MUD", "VERG", "TERR",
    )
    paved_prefixes = (
        "ROAD", "TARM", "TRM", "ASPH", "CONC", "CMNT", "CBL", "PITS", "PIT",
        "PAVE", "BRCK", "BRICK",
    )
    if mat_name:
        mu = mat_name.upper()
        if any(mu.startswith(p) for p in non_paved_prefixes):
            return False
        if any(mu.startswith(p) for p in paved_prefixes):
            return True

    up = os.path.splitext(os.path.basename(gmt_name))[0].upper()
    non_paved_toks = (
        "GRASS", "SAND", "GRAV", "GRVL", "DIRT", "CURB", "KERB", "RMBL",
        "RUMBLE", "WALL", "BARR", "FENCE", "TIRE", "TYRE", "GUARD", "RAIL",
        "TREE", "BUSH", "SOIL", "MUD", "VERGE", "TERR",
    )
    if any(tok in up for tok in non_paved_toks):
        return False
    paved_toks = (
        "ROAD", "TARM", "TRM", "ASPH", "PITS", "PIT", "CONC", "CNC",
        "TRACK", "RACE", "SURF", "PAVE",
    )
    return any(tok in up for tok in paved_toks)


def load_ams1_track_geometry(scn_path, ams1_root):
    """Load collidable/HAT GMT meshes and timing gates from an AMS1 .SCN file."""
    with open(scn_path, "r", encoding="latin1", errors="replace") as f:
        txt = f.read()

    scn_dir = os.path.dirname(os.path.abspath(scn_path))
    search_dirs = [scn_dir]
    for m in re.finditer(r"^\s*SearchPath\s*=\s*(.+)$", txt, re.M | re.I):
        rel = m.group(1).strip().strip('"').replace("\\", os.sep)
        for base in (ams1_root, os.path.join(ams1_root, "GameData", "Locations"),
                     scn_dir, os.path.dirname(scn_dir)):
            cand = os.path.join(base, rel)
            if os.path.isdir(cand) and cand not in search_dirs:
                search_dirs.append(cand)
                break
    gmt_sub = os.path.join(scn_dir, "gmt")
    if os.path.isdir(gmt_sub) and gmt_sub not in search_dirs:
        search_dirs.append(gmt_sub)

    gmt_lut = {}
    for d in search_dirs:
        try:
            for fn in os.listdir(d):
                k = fn.lower()
                if k.endswith(".gmt") and k not in gmt_lut:
                    gmt_lut[k] = os.path.join(d, fn)
        except OSError:
            pass

    gate_names = ("xfinish", "xsector1", "xsector2", "xpitin", "xpitout")
    gate_entries = {}
    mesh_entries = []
    seen_gmts = set()

    for m in re.finditer(r"MeshFile=([^\s]+)(.*)", txt, re.I):
        gmt_name = m.group(1).strip()
        flags_str = m.group(2)
        key_lo = gmt_name.lower()
        base_lo = os.path.splitext(os.path.basename(key_lo))[0]
        gp = gmt_lut.get(key_lo)

        if base_lo in gate_names:
            if gp and base_lo not in gate_entries:
                gate_entries[base_lo] = (key_lo, gp)
            continue

        coll = bool(re.search(r"CollTarget\s*=\s*True", flags_str, re.I))
        hat = bool(re.search(r"HATTarget\s*=\s*True", flags_str, re.I))
        if not (coll or hat):
            continue
        if key_lo in seen_gmts or not gp:
            continue
        seen_gmts.add(key_lo)
        mesh_entries.append((key_lo, gmt_name, gp, hat))

    needed_paths = {}
    for _base_lo, (key_lo, gp) in gate_entries.items():
        needed_paths[key_lo] = gp
    for key_lo, _gmt_name, gp, _hat in mesh_entries:
        needed_paths[key_lo] = gp

    encrypted_keys = [k for k, gp in needed_paths.items() if ams_crypt.is_encrypted(gp)]

    road_tris = _TriBuffer()
    solid_tris = _TriBuffer()
    gates = {}
    road_mesh_cnt = 0
    solid_mesh_cnt = 0

    with tempfile.TemporaryDirectory() as tmp_dir:
        resolved_paths = dict(needed_paths)
        if encrypted_keys:
            to_decrypt = []
            for idx, key_lo in enumerate(encrypted_keys):
                src = needed_paths[key_lo]
                dst = os.path.join(tmp_dir, "%05d_%s" % (idx, os.path.basename(src)))
                shutil.copy2(src, dst)
                resolved_paths[key_lo] = dst
                to_decrypt.append(dst)
            ams_crypt.decrypt_files(to_decrypt, root=tmp_dir)

        for base_lo, (key_lo, _gp) in gate_entries.items():
            bb = gmt_rf1.gmt_bbox_xyz(resolved_paths[key_lo])
            if bb:
                gates[base_lo] = (
                    0.5 * (bb[0] + bb[1]),
                    0.5 * (bb[2] + bb[3]),
                    0.5 * (bb[4] + bb[5]),
                )

        for key_lo, gmt_name, _gp, hat in mesh_entries:
            gp_read = resolved_paths[key_lo]
            res = gmt_rf1.gmt_triangles_xyz(gp_read)
            if res is None:
                continue
            pos_arr, tri_arr = res
            if len(tri_arr) == 0:
                continue

            v0 = pos_arr[tri_arr[:, 0]]
            v1 = pos_arr[tri_arr[:, 1]]
            v2 = pos_arr[tri_arr[:, 2]]
            flat9 = np.empty((len(tri_arr), 9), dtype=np.float64)
            flat9[:, 0] = v0[:, 0]
            flat9[:, 1] = v0[:, 2]
            flat9[:, 2] = v1[:, 0]
            flat9[:, 3] = v1[:, 2]
            flat9[:, 4] = v2[:, 0]
            flat9[:, 5] = v2[:, 2]
            flat9[:, 6] = v0[:, 1]
            flat9[:, 7] = v1[:, 1]
            flat9[:, 8] = v2[:, 1]
            raw_bytes = flat9.tobytes()

            solid_tris.data.extend(raw_bytes)
            solid_mesh_cnt += 1
            if hat and _is_paved_surface(gmt_name, _gmt_first_material_name(gp_read)):
                road_tris.data.extend(raw_bytes)
                road_mesh_cnt += 1

    if len(road_tris.data) == 0 and len(solid_tris.data) > 0:
        road_tris.data.extend(solid_tris.data)
        road_mesh_cnt = solid_mesh_cnt

    if len(solid_tris.data) == 0:
        raise RuntimeError(
            "No collidable/HAT GMT geometry could be loaded from %s" % scn_path
        )

    return road_tris, solid_tris, gates, road_mesh_cnt, solid_mesh_cnt


def _detect_laps_for_slot(pts_list, xfinish_pos=None):
    """Detect all complete laps for one car's pose list ``[(t, x, y, z), ...]``."""
    if not pts_list or len(pts_list) < 20:
        return [], None
    arr = np.asarray(pts_list, dtype=np.float64)
    ts = arr[:, 0]
    xyz = arr[:, 1:4]
    dt = np.diff(ts)
    ds = np.linalg.norm(np.diff(xyz, axis=0), axis=1)
    v_move = ds / np.maximum(np.abs(dt), 0.01)
    v_break = ds / np.maximum(np.abs(dt), 0.05)

    moving = np.where((ds > 0.02) & (v_move > 2.0))[0]
    if not len(moving):
        return [], None
    start_i = int(moving[0])
    breaks = np.where(
        ((ds[start_i:] > 20.0) & (v_break[start_i:] > 150.0))
        | (dt[start_i:] < -0.5)
    )[0]
    end_i = start_i + int(breaks[0]) if len(breaks) else len(xyz) - 1

    xyz = xyz[start_i:end_i + 1]
    ts = ts[start_i:end_i + 1]
    if len(xyz) < 20:
        return [], None

    # Trim trailing stop-and-reverse / end-barrier bounce on open trajectories
    seg_d = np.diff(xyz, axis=0)
    seg_len = np.hypot(seg_d[:, 0], seg_d[:, 2])
    seg_s = np.concatenate([[0.0], np.cumsum(seg_len)])
    last_fwd = None
    trim_end = len(xyz)
    for k in range(len(seg_d)):
        if seg_len[k] < 0.35:
            continue
        ux, uz = seg_d[k, 0] / seg_len[k], seg_d[k, 2] / seg_len[k]
        if last_fwd is not None and seg_s[k] > 300.0:
            if ux * last_fwd[0] + uz * last_fwd[1] < -0.35:
                trim_end = k + 1
                break
        last_fwd = (ux, uz)
    if trim_end < len(xyz):
        xyz = xyz[:trim_end]
        ts = ts[:trim_end]
        if len(xyz) < 20:
            return [], None

    s_cum = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(xyz, axis=0), axis=1))])
    if s_cum[-1] < 200.0:
        return [], None

    if xfinish_pos is not None:
        ref_xz = np.array([xfinish_pos[0], xfinish_pos[2]], dtype=np.float64)
    else:
        ri = int(np.searchsorted(s_cum, min(500.0, s_cum[-1] * 0.1)))
        ref_xz = xyz[ri, [0, 2]]

    d_ref = np.linalg.norm(xyz[:, [0, 2]] - ref_xz, axis=1)
    cross = []
    i = 0
    while i < len(d_ref):
        if d_ref[i] < 30.0:
            j = i
            while j < len(d_ref) and d_ref[j] < 45.0:
                j += 1
            best = i + int(np.argmin(d_ref[i:j]))
            if not cross or (s_cum[best] - s_cum[cross[-1]]) > 400.0:
                cross.append(best)
            i = j
        else:
            i += 1

    raw_laps = []
    for k in range(len(cross) - 1):
        seg = xyz[cross[k]:cross[k + 1] + 1]
        lap_len = float(s_cum[cross[k + 1]] - s_cum[cross[k]])
        lap_dt = float(ts[cross[k + 1]] - ts[cross[k]])
        if lap_len > 300.0 and lap_dt > 5.0:
            raw_laps.append((lap_dt, lap_len, seg))

    return raw_laps, (xyz, float(s_cum[-1]))


def extract_averaged_lap(vcr, xfinish_pos=None, preferred_slot=0):
    """Extract and average complete laps from the VCR (preferring PLAYER slot 0)."""
    car_map = {c["slot"]: c for c in vcr["cars"]}
    car_pts = vcr["car_pts"]

    chosen_slot = None
    chosen_laps = []
    best_open = None

    cand_slots = []
    if preferred_slot is not None and preferred_slot in car_pts:
        cand_slots.append(preferred_slot)
    for c in vcr["cars"]:
        s = c["slot"]
        if s < 100 and s in car_pts and s not in cand_slots:
            cand_slots.append(s)

    for s in cand_slots:
        laps, active = _detect_laps_for_slot(car_pts[s], xfinish_pos=xfinish_pos)
        if active is not None:
            axyz, adist = active
            if best_open is None or adist > best_open[0]:
                best_open = (adist, s, axyz)
        if s == preferred_slot and laps:
            chosen_slot = s
            chosen_laps = laps
            break
        if len(laps) > len(chosen_laps):
            chosen_slot = s
            chosen_laps = laps

    if chosen_laps:
        ordered = sorted(chosen_laps, key=lambda item: item[0])
        base_seg = ordered[0][2]
        base_s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(base_seg, axis=0), axis=1))])
        n_base = max(120, int(round(base_s[-1] / 3.0)))
        u = np.linspace(0.0, base_s[-1], n_base, endpoint=False)
        base_pts = np.column_stack([np.interp(u, base_s, base_seg[:, c]) for c in range(3)])

        aligned = [base_pts]
        for _dt, _L, seg in ordered[1:]:
            ss = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(seg, axis=0), axis=1))])
            u_dense = np.linspace(0.0, ss[-1], n_base * 4, endpoint=False)
            dense = np.column_stack([np.interp(u_dense, ss, seg[:, c]) for c in range(3)])
            proj = np.empty_like(base_pts)
            win = max(60, n_base // 8)
            n_d = len(dense)
            for bi in range(n_base):
                c_idx = (bi * 4) % n_d
                idxs = (np.arange(c_idx - win, c_idx + win + 1)) % n_d
                cand = dense[idxs]
                d2 = (cand[:, 0] - base_pts[bi, 0]) ** 2 + (cand[:, 2] - base_pts[bi, 2]) ** 2
                best = int(np.argmin(d2))
                proj[bi] = cand[best] if d2[best] <= 12.0 ** 2 else base_pts[bi]
            aligned.append(proj)

        stacked = np.stack(aligned, axis=0)
        avg = np.median(stacked, axis=0) if len(aligned) >= 3 else np.mean(stacked, axis=0)

        k_rad = 4
        w = np.exp(-0.5 * (np.arange(-k_rad, k_rad + 1) / 1.2) ** 2)
        w /= w.sum()
        padded = np.vstack([avg[-k_rad:], avg, avg[:k_rad]])
        smooth = np.empty_like(avg)
        for c in range(3):
            smooth[:, c] = np.convolve(padded[:, c], w, mode="valid")

        pts_out = [(float(p[0]), float(p[1]), float(p[2])) for p in smooth]
        cinfo = car_map.get(chosen_slot, {})
        meta = {
            "slot": chosen_slot,
            "driver": cinfo.get("driver1", "slot %d" % chosen_slot),
            "car": cinfo.get("car", ""),
            "n_laps": len(chosen_laps),
            "laps": [(dt, L) for dt, L, _ in chosen_laps],
            "is_closed": True,
        }
        return pts_out, meta

    if best_open is not None:
        adist, chosen_slot, axyz = best_open
        ss = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(axyz, axis=0), axis=1))])
        n_base = max(60, int(round(ss[-1] / 3.0)))
        u = np.linspace(0.0, ss[-1], n_base)
        resampled = np.column_stack([np.interp(u, ss, axyz[:, c]) for c in range(3)])
        if len(resampled) >= 12:
            k_rad = 4
            w = np.exp(-0.5 * (np.arange(-k_rad, k_rad + 1) / 1.2) ** 2)
            w /= w.sum()
            padded = np.vstack([
                np.repeat(resampled[:1], k_rad, axis=0),
                resampled,
                np.repeat(resampled[-1:], k_rad, axis=0),
            ])
            smooth = np.empty_like(resampled)
            for c in range(3):
                smooth[:, c] = np.convolve(padded[:, c], w, mode="valid")
            resampled = smooth
        pts_out = [(float(p[0]), float(p[1]), float(p[2])) for p in resampled]
        cinfo = car_map.get(chosen_slot, {})
        meta = {
            "slot": chosen_slot,
            "driver": cinfo.get("driver1", "slot %d" % chosen_slot),
            "car": cinfo.get("car", ""),
            "n_laps": 0,
            "laps": [],
            "open_dist": adist,
            "is_closed": False,
        }
        return pts_out, meta

    raise ValueError("No moving car trajectory found in VCR replay.")


def build_vcr_starting_grid(wps, wp_meta, ground, wall_probe,
                            is_open=False, narrow=False,
                            max_spots=MAX_VCR_GRID_SPOTS):
    """Synthesize up to ``max_spots`` (default 36) road/wall-checked grid spots."""
    n = len(wps)
    if n < 4 or max_spots <= 0:
        return []

    cum = [0.0]
    seg_count = n - 1 if is_open else n
    for i in range(seg_count):
        a = wps[i]
        b = wps[(i + 1) % n]
        cum.append(cum[-1] + math.hypot(b[0] - a[0], b[2] - a[2]))
    total_len = cum[-1]
    if total_len < 15.0:
        return []

    def _sample_at_s(s_val):
        s_clamped = max(0.0, min(total_len - 1e-4, s_val)) if is_open else (s_val % total_len)
        lo, hi = 0, seg_count - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if cum[mid] <= s_clamped:
                lo = mid
            else:
                hi = mid - 1
        i0 = lo
        i1 = (i0 + 1) % n
        seg_l = cum[i0 + 1] - cum[i0]
        t = (s_clamped - cum[i0]) / seg_l if seg_l > 1e-6 else 0.0
        a, b = wps[i0], wps[i1]
        cx = a[0] + (b[0] - a[0]) * t
        cy = a[1] + (b[1] - a[1]) * t
        cz = a[2] + (b[2] - a[2]) * t
        fx, fz = b[0] - a[0], b[2] - a[2]
        fl = math.hypot(fx, fz) or 1.0
        fx, fz = fx / fl, fz / fl
        rx, rz = make_aiw.ams1_right_xz(fx, fz)
        yaw = math.atan2(fx, fz)
        wm = wp_meta[i0] if i0 < len(wp_meta) else {}
        return cx, cy, cz, rx, rz, yaw, wm

    def _try_spot(s_val, lat_off, placed):
        cx, cy, cz, rx, rz, yaw, _wm = _sample_at_s(s_val)
        px = cx + rx * lat_off
        pz = cz + rz * lat_off
        if not ground.on_road(px, pz):
            return None
        py = ground.probe.below(px, cy + 1.5, pz, reach=1.5)
        if py is None or abs(py - cy) > 1.8:
            return None
        if wall_probe is not None:
            if abs(lat_off) > 0.1 and make_aiw._wall_crosses_move(
                wall_probe, cx, cy, cz, px, pz, min_clear=0.25
            ):
                return None
            wl = wall_probe.raycast(px, py, pz, -rx, -rz, max_dist=2.0)
            wr = wall_probe.raycast(px, py, pz, rx, rz, max_dist=2.0)
            if wl < 1.2 or wr < 1.2:
                return None
        for (ox, oy, oz), _oyaw, _oname in placed:
            if (px - ox) ** 2 + (pz - oz) ** 2 + 4.0 * (py - oy) ** 2 < 4.5 ** 2:
                return None
        return ((px, py + 0.05, pz), yaw, "VCR_GRID_%d" % len(placed))

    starts = []
    if is_open:
        s_front = min(total_len - 15.0, max(50.0, min(total_len * 0.4, 260.0)))
        max_back = max(0.0, s_front - 8.0)
    else:
        s_front = total_len - 16.0
        max_back = max(0.0, total_len - 45.0)

    back = 0.0
    row = 0
    while len(starts) < max_spots and back <= max_back:
        s_cur = s_front - back
        _cx, _cy, _cz, _rx, _rz, _yaw, wm = _sample_at_s(s_cur)
        rl = wm.get("road_l", 4.0)
        rr = wm.get("road_r", 4.0)
        cl = wm.get("coll_l", rl)
        cr = wm.get("coll_r", rr)
        lat_off = 2.0
        can_two_wide = (
            not narrow
            and (rl + rr) >= 7.8
            and rl >= lat_off + 1.1
            and rr >= lat_off + 1.1
            and cl >= lat_off + 1.3
            and cr >= lat_off + 1.3
        )
        if can_two_wide:
            sp_a = _try_spot(s_cur, -lat_off, starts)
            if sp_a is not None:
                starts.append(sp_a)
            if len(starts) < max_spots and (back + 4.0) <= max_back:
                sp_b = _try_spot(s_cur - 4.0, lat_off, starts)
                if sp_b is not None:
                    starts.append(sp_b)
            back += 8.0
        else:
            sp = _try_spot(s_cur, 0.0, starts)
            if sp is not None:
                starts.append(sp)
            back += 7.0
        row += 1
        if row > 500:
            break

    return starts


def _write_ams1_aiw_file(out_path, wps, wp_meta, starts, pl, pit_boxes, pit_teams,
                         solid_probe, length, sec1_len, sec2_len, lap_time,
                         groove_w, eff_lane_spacing, grid_path_offsets, start_wp,
                         narrow_active=False, ai_range=make_aiw.DEFAULT_AI_RANGE):
    n = len(wps)
    total_wp = n + (len(pl["lane"]) + len(pit_teams) if pl else 0)
    L = []
    a = L.append
    a("//[[gMa1.002f (c)2007    ]] [[ generated from VCR replay ]]")
    a("[Features]")
    a("pitlanes=%d" % (1 if pl else 0))
    a("startinggrid=%d" % max(1, len(starts)))
    a("pitspots=%d" % max(1, len(pit_teams)))
    a("garagespots=3")
    a("auxspots=2")
    a("")

    def spots(tag, items):
        a("[%s]" % tag)
        for i, (pos, yaw, _name) in enumerate(items):
            a("GridIndex=%d" % i)
            a("Pos=(%.3f,%.3f,%.3f)" % pos)
            a("Ori=(0.000,%.3f,0.000)" % make_aiw.face_out(yaw))
        a("")

    spots("GRID", starts)
    spots("ALTGRID", starts)
    spots("TELEPORT", starts)

    a("[PITS]")
    for i, ((bx, by, bz, byaw), gar_slots) in enumerate(pit_teams):
        a("TeamIndex=%d" % i)
        a("PitPos=(%.3f,%.3f,%.3f)" % (bx, by, bz))
        a("PitOri=(0.000,%.3f,0.000)" % make_aiw.face_out(byaw))
        for gslot, (gx, gy, gz, gyaw) in enumerate(gar_slots):
            a("GarPos=(%d,%.3f,%.3f,%.3f)" % (gslot, gx, gy, gz))
            a("GarOri=(%d,0.000,%.3f,0.000)" % (gslot, make_aiw.face_out(gyaw)))
    a("")

    ax0, ay0, az0, ayaw0 = make_aiw.pick_aux_spot(wps, starts, pit_boxes, pl, solid_probe)
    a("[AUX]")
    for idx in range(2):
        a("LocationIndex=%d" % idx)
        a("Pos=(%.3f,%.3f,%.3f)" % (ax0, ay0, az0))
        a("Ori=(0.000,%.3f,0.000)" % make_aiw.face_out(ayaw0))
    a("")

    a("[Waypoint]")
    a("trackstate=4507")
    a("drivinglines=1")
    a("autogengrid=(-1,13)")
    a("autogenaltgrid=(-1,13)")
    a("teleportwp=(%d)" % start_wp)
    if pl:
        a("pitlanepaths=(1,1)")
    a("times=(%.4f,340282346638528860000000000000000000000.0000)" % lap_time)
    a("multilinetimes=(%.4f,340282346638528860000000000000000000000.0000)" % lap_time)
    a("number_waypoints=%d" % total_wp)
    a("lap_length=%.6f" % length)
    a("sector_1_length=%.6f" % sec1_len)
    a("sector_2_length=%.6f" % sec2_len)
    a("LeftHandedPits=%d" % (1 if pl and pl["side"] < 0 else 0))
    a("FuelUse=%.6f" % max(10000.0, length * 15.0))
    a("AIBrakingStiffness=(1.0000,1.0000,0.9000)")
    a("slowwhenpushed=0.35")
    a("LaneSpacing=%.2f" % eff_lane_spacing)
    a("GrooveWidth=%.6f" % groove_w)
    a("GrooveWidthWet=%.6f" % (groove_w * 0.72))
    a("IntermediateFogLevel=(0.1250)")
    a("IntermediateFogPlanes=(175.0,675.0)")
    a("RainyFogPlanes=(0.0,150.0)")
    a("IntermediateFogColor=(191.3,191.3,191.3)")
    a("RainyFogColor=(127.5,127.5,127.5)")
    a("FogDensity=(0.00125,0.01000)")
    a("RainyDarkness=(0.50000,0.00000)")
    a("GarageDepth=(3.5000)")
    a("WorstTime=(0.0000)")
    a("MidTime=(0.0000)")
    a("BestTime=(0.0000)")
    a("WorstAdjust=(0.8400)")
    a("MidAdjust=(1.0500)")
    a("BestAdjust=(1.2000)")
    a("AIRange=(%.4f)" % ai_range)
    a("AISpec=(0.0000,0.0000,1.0000,0.0000)")
    a("AIDraftStickiness=(3.0000)")

    main_scores = []
    dist = 0.0
    for i in range(n):
        x, y, z, _half = wps[i]
        nx, ny, nz, _ = wps[(i + 1) % n]
        vx, vy, vz = nx - x, ny - y, nz - z
        wm = wp_meta[i]
        px, py, pz = wm["perp"]
        nxn, nyn, nzn = wm["normal"]
        lane_left, lane_right = grid_path_offsets[i]
        a("wp_pos=(%.4f,%.4f,%.4f)" % (x, y, z))
        a("wp_perp=(%.4f,%.4f,%.4f)" % (px, py, pz))
        a("wp_normal=(%.4f,%.4f,%.4f)" % (nxn, nyn, nzn))
        a("wp_vect=(%.4f,%.4f,%.4f)" % (vx, vy, vz))
        a("wp_width=(%.3f,%.3f,%.3f,%.3f)" % (wm["road_l"], wm["road_r"], wm["far_l"], wm["far_r"]))
        a("wp_dwidth=(%.3f,%.3f,0.000,0.000)" % (wm["coll_l"], wm["coll_r"]))
        a("wp_path=(%.4f,%.4f)" % (wm["dry_lat"], wm["wet_lat"]))
        a("wp_lockedAlpha=(0)")
        a("wp_galpha=(%.4f)" % wm.get("galpha", 0.0))
        a("wp_groove_lat=(%.6f)" % wm["groove_lat"])
        tspeed = float(wm.get("test_speed", 25.0))
        a("wp_test_speed=(%.6f)" % tspeed)
        sector = 0 if dist < sec1_len else (1 if dist < sec2_len else 2)
        main_scores.append((sector, dist))
        a("wp_score=(%d,%.3f)" % (sector, dist))
        a("wp_cheat=(%.4f)" % tspeed)
        a("wp_wpse=(0,0)")
        a("wp_branchID=(0)")
        a("wp_bitfields=(0)")
        a("wp_lockedLats=(0)")
        a("wp_multipathlat=(%.4f, %.4f)" % (lane_left, lane_right))
        a("wp_pitlane=(%d)" % (1 if pl and i == pl["entry"] else 0))
        if pl and i == pl["entry"]:
            a("WP_PTRS=(%d,%d,%d,0)" % ((i - 1) % n, (i + 1) % n, n))
        else:
            a("WP_PTRS=(%d,%d,-1,0)" % ((i - 1) % n, (i + 1) % n))
        dist += math.hypot(vx, vz)

    if pl:
        lane = pl["lane"]
        m = len(lane)
        base = n + m
        pit_box_plan = []
        lane_to_box = {}
        for bi, ((bx, by, bz, byaw), _gar_slots) in enumerate(pit_teams):
            near = min(
                range(m),
                key=lambda j: (lane[j][0] - bx) ** 2 + (lane[j][2] - bz) ** 2 + 9.0 * (lane[j][1] - by) ** 2,
            )
            cand_in = max(0, near - 1)
            chosen_in = cand_in
            if (n + chosen_in) in lane_to_box:
                for dk in (1, -1, 2, -2):
                    alt = cand_in + dk
                    if 0 <= alt < m and (n + alt) not in lane_to_box:
                        chosen_in = alt
                        break
            lane_in = n + chosen_in
            lane_out = n + min(m - 1, max(chosen_in + 1, near + 1))
            box_idx = base + bi
            lane_to_box.setdefault(lane_in, box_idx)
            pit_box_plan.append((bi, bx, by, bz, byaw, lane_in, lane_out, box_idx))

        for j, (x, y, z, yaw) in enumerate(lane):
            prev = pl["entry"] if j == 0 else n + j - 1
            nxt = pl["exit"] if j == m - 1 else n + j + 1
            nx_, ny_, nz_, _ = lane[j + 1] if j < m - 1 else wps[pl["exit"]]
            vx, vy, vz = nx_ - x, ny_ - y, nz_ - z
            if j < m - 1 and math.hypot(vx, vz) > 1e-3:
                tx_, tz_ = vx, vz
            elif j > 0 and math.hypot(x - lane[j - 1][0], z - lane[j - 1][2]) > 1e-3:
                tx_, tz_ = x - lane[j - 1][0], z - lane[j - 1][2]
            else:
                tx_, tz_ = math.sin(yaw), math.cos(yaw)
            px, pz = make_aiw.ams1_right_xz(tx_, tz_)
            near_main = make_aiw._nearest_main_wp((x, y, z), wps)
            p_sec, p_dist = main_scores[near_main]
            pw = 2.0 if narrow_active else 4.0
            pfw = 2.5 if narrow_active else 6.0
            alt_ptr = lane_to_box.get(n + j, near_main)
            a("wp_pos=(%.4f,%.4f,%.4f)" % (x, y, z))
            a("wp_perp=(%.4f,0.0000,%.4f)" % (px, pz))
            a("wp_normal=(0.0000,1.0000,0.0000)")
            a("wp_vect=(%.4f,%.4f,%.4f)" % (vx, vy, vz))
            a("wp_width=(%.3f,%.3f,%.3f,%.3f)" % (pw, pw, pfw, pfw))
            a("wp_dwidth=(%.3f,%.3f,0.000,0.000)" % (pfw, pfw))
            a("wp_path=(0.0000,0.0000)")
            a("wp_lockedAlpha=(0)")
            a("wp_galpha=(0.0000)")
            a("wp_groove_lat=(0.000000)")
            a("wp_test_speed=(15.000000)")
            a("wp_score=(%d,%.3f)" % (p_sec, p_dist))
            a("wp_cheat=(15.0000)")
            a("wp_wpse=(0,0)")
            a("wp_branchID=(1)")
            a("wp_bitfields=(0)")
            a("wp_lockedLats=(0)")
            a("wp_multipathlat=(-1.5000, 1.5000)")
            a("wp_pitlane=(1)")
            a("WP_PTRS=(%d,%d,%d,1)" % (prev, nxt, alt_ptr))

        for bi, bx, by, bz, byaw, lane_in, lane_out, box_idx in pit_box_plan:
            bid = 106 + bi
            near_main = make_aiw._nearest_main_wp((bx, by, bz), wps)
            b_sec, b_dist = main_scores[near_main]
            fx, fz = math.sin(byaw), math.cos(byaw)
            px, pz = make_aiw.ams1_right_xz(fx, fz)
            a("wp_pos=(%.4f,%.4f,%.4f)" % (bx, by, bz))
            a("wp_perp=(%.4f,0.0000,%.4f)" % (px, pz))
            a("wp_normal=(0.0000,1.0000,0.0000)")
            a("wp_vect=(%.4f,0.0000,%.4f)" % (fx * 5.0, fz * 5.0))
            a("wp_width=(3.000,3.000,3.000,3.000)")
            a("wp_dwidth=(3.000,3.000,0.000,0.000)")
            a("wp_path=(0.0000,0.0000)")
            a("wp_lockedAlpha=(0)")
            a("wp_galpha=(0.0000)")
            a("wp_groove_lat=(0.000000)")
            a("wp_test_speed=(0.000000)")
            a("wp_score=(%d,%.3f)" % (b_sec, b_dist))
            a("wp_cheat=(0.0000)")
            a("wp_wpse=(0,0)")
            a("wp_branchID=(%d)" % bid)
            a("wp_bitfields=(1)")
            a("wp_lockedLats=(0)")
            a("wp_multipathlat=(0.0000, 0.0000)")
            a("wp_pitlane=(1)")
            a("WP_PTRS=(%d,%d,%d,%d)" % (lane_in, box_idx, lane_out, bid))

    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")


def build_aiw_from_vcr(vcr_path, out_path=None, preferred_slot=0, search_roots=None,
                       ai_range=None):
    """End-to-end AMS1 .Vcr -> .AIW generator."""
    if ai_range is None:
        ai_range = steam_paths.load_config()["track_ai_range"]
    else:
        ai_range = steam_paths.validate_track_ai_range(ai_range)
    vcr_path = os.path.abspath(vcr_path)
    if not os.path.isfile(vcr_path):
        raise FileNotFoundError("VCR replay file not found: %s" % vcr_path)

    out_path = os.path.splitext(vcr_path)[0] + ".AIW" if out_path is None else os.path.abspath(out_path)

    vcr = parse_vcr(vcr_path)
    scn_path, ams1_root = locate_scn_from_vcr(
        vcr_path, vcr["scn_name"], search_roots=search_roots
    )
    track_dir = os.path.dirname(scn_path)
    target_aiw_name = vcr["aiw_name"] or (os.path.splitext(vcr["scn_name"])[0] + ".AIW")

    road_tris, solid_tris, gates, road_cnt, solid_cnt = load_ams1_track_geometry(
        scn_path, ams1_root
    )
    avg_pts, lap_meta = extract_averaged_lap(
        vcr, xfinish_pos=gates.get("xfinish"), preferred_slot=preferred_slot
    )

    print("=== VCR Replay Summary ===")
    print("  VCR file    : %s" % vcr_path)
    print("  Track (.SCN): %s" % vcr["scn_name"])
    print("  Target AIW  : %s" % target_aiw_name)
    print("  Track folder: %s" % track_dir)
    print("  Duration    : %.1f s (%d frames, %d cars)" % (vcr["dur"], vcr["n_frames"], len(vcr["cars"])))
    print("  Source car  : slot %d - %s (%s)" % (lap_meta["slot"], lap_meta["driver"], lap_meta["car"]))
    if lap_meta["n_laps"] > 0:
        lap_desc = ", ".join(
            "Lap %d: %.0f m / %.2f s" % (i + 1, L, dt)
            for i, (dt, L) in enumerate(lap_meta["laps"])
        )
        print("  Laps found  : %d complete lap(s) (%s)" % (lap_meta["n_laps"], lap_desc))
    else:
        print("  Laps found  : 0 closed laps (open trajectory: %.0f m)" % lap_meta.get("open_dist", 0.0))
    print("  Track meshes: %d paved road GMTs, %d solid/wall GMTs" % (road_cnt, solid_cnt))
    print("\nGenerating AIW from averaged replay trajectory...", flush=True)

    road_probe = make_aiw.SurfaceProbe(road_tris, corridor_pts=avg_pts, corridor_pad=45.0)
    solid_probe = make_aiw.SurfaceProbe(solid_tris, corridor_pts=avg_pts, corridor_pad=45.0)
    wall_probe = make_aiw.WallProbe(solid_tris, corridor_pts=avg_pts, corridor_pad=45.0)
    ground = make_aiw.ProbeGround(road_probe, solid_probe)

    snapped = []
    for x, y, z in avg_pts:
        h = road_probe.nearest(x, y, z, max_dy=2.5)
        if h is None:
            h = solid_probe.below(x, y + 1.5, z, reach=1.5)
        snapped.append((x, h if h is not None else (y - 0.31), z))

    narrow_info = make_aiw.analyze_track_narrowness(
        snapped, road_probe, wall_probe=wall_probe
    )
    narrow_active = bool(narrow_info.get("is_narrow"))
    if narrow_active:
        print("  Narrow mode : auto-activated (med_width=%.2fm)" % narrow_info.get("med_width", 0.0))

    wps, wp_meta, _total_len, is_open, groove_w = make_aiw.build_track_waypoints(
        snapped, road_probe, solid_probe, wall_probe,
        spacing=narrow_info.get("spacing", make_aiw.SPACING) if narrow_active else make_aiw.SPACING,
        narrow=narrow_active, ac_fast_data=None,
    )
    eff_lane_spacing = (
        max(1.8, min(make_aiw.LANE_SPACING, narrow_info.get("med_width", 6.0) * 0.35))
        if narrow_active
        else make_aiw.LANE_SPACING
    )

    n = len(wps)
    if not is_open and "xfinish" in gates:
        xf = gates["xfinish"]
        i0 = min(range(n), key=lambda i: (wps[i][0] - xf[0]) ** 2 + (wps[i][2] - xf[2]) ** 2)
        if i0 != 0:
            wps = wps[i0:] + wps[:i0]
            wp_meta = wp_meta[i0:] + wp_meta[:i0]

    starts = build_vcr_starting_grid(
        wps, wp_meta, ground, wall_probe,
        is_open=is_open, narrow=narrow_active, max_spots=MAX_VCR_GRID_SPOTS,
    )
    if not starts:
        starts, _ = make_aiw.synthesize_slice_spawns(wps, wp_meta, ground, count=6)
    if len(starts) < MAX_VCR_GRID_SPOTS:
        print(
            "WARNING: Only %d/%d starting grid spots fit safely on the track "
            "(limited by track length/width)." % (len(starts), MAX_VCR_GRID_SPOTS)
        )

    pl = make_aiw.build_pitlane(wps, ground)
    if pl:
        pit_boxes = pl["boxes"]
        pit_garages = (
            [(p[0], p[1], p[2], y) for p, y, _nm in (starts[i % len(starts)] for i in range(len(pit_boxes)))]
            if starts
            else pl["garages"]
        )
    else:
        pit_boxes = [(p[0], p[1], p[2], y) for p, y, _nm in starts]
        pit_garages = pit_boxes
    pit_teams = make_aiw.assign_pit_team_garages(pit_boxes, pit_garages)
    make_aiw.blend_start_grid_center(wps, starts, wp_meta, narrow=narrow_active)
    grid_path_offsets, start_wp = make_aiw.start_grid_path_offsets(
        wps, starts, wp_meta=wp_meta, narrow=narrow_active,
        lane_spacing=eff_lane_spacing,
    )

    cum = [0.0]
    for i in range(n):
        nx, _, nz, _ = wps[(i + 1) % n]
        cum.append(cum[-1] + math.hypot(nx - wps[i][0], nz - wps[i][2]))
    length = cum[-1]
    if not is_open and "xsector1" in gates and "xsector2" in gates:
        s1_i = min(range(n), key=lambda i: (wps[i][0] - gates["xsector1"][0]) ** 2 + (wps[i][2] - gates["xsector1"][2]) ** 2)
        s2_i = min(range(n), key=lambda i: (wps[i][0] - gates["xsector2"][0]) ** 2 + (wps[i][2] - gates["xsector2"][2]) ** 2)
        sec1_len = cum[s1_i] if 0 < s1_i < s2_i else length / 3.0
        sec2_len = cum[s2_i] if 0 < s1_i < s2_i else length * 2.0 / 3.0
    else:
        sec1_len = length / 3.0
        sec2_len = length * 2.0 / 3.0

    drive_pts = []
    ev_list = []
    for i in range(n):
        if wp_meta[i].get("is_return"):
            continue
        drive_pts.append((
            wps[i][0] + wp_meta[i]["perp"][0] * wp_meta[i]["dry_lat"],
            wps[i][1],
            wps[i][2] + wp_meta[i]["perp"][2] * wp_meta[i]["dry_lat"],
        ))
        ev_list.append(wp_meta[i]["ev_mult"])
    lap_time = make_aiw.estimate_lap_time(
        drive_pts, ev_mult=ev_list, closed=(not is_open), narrow=narrow_active
    )

    _write_ams1_aiw_file(
        out_path, wps, wp_meta, starts, pl, pit_boxes, pit_teams,
        solid_probe, length, sec1_len, sec2_len, lap_time, groove_w,
        eff_lane_spacing, grid_path_offsets, start_wp,
        narrow_active=narrow_active, ai_range=ai_range,
    )

    dest_aiw_path = os.path.join(track_dir, target_aiw_name)
    print("\n=== AIW Generated Successfully ===")
    print("  Output file : %s" % out_path)
    print("  Waypoints   : %d main (lap_length=%.1f m, est_lap=%.2f s)" % (n, length, lap_time))
    print("  Grid / Pits : %d grid spots, %d pit spots" % (len(starts), len(pit_teams)))
    print("\n=== How to Install ===")
    print("  1. Back up the existing AIW file (if present):")
    print("       %s" % dest_aiw_path)
    print("  2. Copy the generated AIW file into the track folder and rename it to '%s':" % target_aiw_name)
    print("       From: %s" % out_path)
    print("       To  : %s" % dest_aiw_path)

    return {
        "out_path": out_path,
        "dest_aiw_path": dest_aiw_path,
        "scn_path": scn_path,
        "waypoints": n,
        "length": length,
        "lap_time": lap_time,
        "n_laps": lap_meta["n_laps"],
    }


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Generate an AMS1 .AIW file from an AMS1 .Vcr replay."
    )
    ap.add_argument("vcr", help="Path to AMS1 .Vcr replay file")
    ap.add_argument("--out", default=None, help="Output .AIW path (default: next to .Vcr with .AIW extension)")
    ap.add_argument("--slot", type=int, default=0, help="Preferred car slot index (default: 0 = PLAYER)")
    ap.add_argument("--ai-range", type=float, default=None, help="AIW AIRange in [0.0, 0.95] (default from ac2ams1.ini [track] track_ai_range)")
    args = ap.parse_args(argv)
    try:
        build_aiw_from_vcr(args.vcr, out_path=args.out, preferred_slot=args.slot,
                           ai_range=args.ai_range)
        return 0
    except Exception as exc:
        print("Error: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
