"""Static sun-shadow baking into AMS1 / rF1 v2.20 GMT vertex diffuse colors.

Bakes shadows from trackside objects (all ``cast_shadows`` meshes not already
emitting a live ``ShadowCaster`` or ``ShadowObject`` proxy in ``baked`` mode)
directly into receiver ``TVertex.dcolor`` (BGRA) using the exact solar
direction for ``track_time`` on July 1 at Spa-Francorchamps latitude
(50.44 deg N).

Because AMS1's DX9 shaders (``L2DIFFUSET0``, ``L2BUMPSPECMAPT0``,
``L2BUMPSPECMAPT0MULT1CUSTOM``) multiply final surface color by
``TVertex.dcolor`` (``Input.Color.rgb``), baked shadows work across every
track material (including two-stage tiled roads) with zero extra textures,
zero runtime FPS cost, and minimal gMotor 2.0 shadow render-target usage —
leaving AMS1's Shadow Cache for cars and live Dynamic bridge/structure casters.
"""
import math
import os
import re
import struct

import numpy as np

import gmt_rf1
import steam_paths

DEFAULT_LATITUDE = steam_paths.DEFAULT_TRACK_LATITUDE  # 50.44 deg N (Spa-Francorchamps)
DEFAULT_NORTH_DIR = 0.0
JULY_1_DAY_OF_YEAR = 182
MIN_BAKE_SUN_ELEV_DEG = 15.0

SHADOW_DARKNESS = 0.45
SOFT_TAP_RADIUS = 0.45
SOFT_TAPS = (
    (0.0, 0.0),
    (SOFT_TAP_RADIUS, 0.15),
    (-SOFT_TAP_RADIUS, -0.15),
    (-0.15, SOFT_TAP_RADIUS),
    (0.15, -SOFT_TAP_RADIUS),
)
GRID_CELL_SIZE = 8.0
SAME_MESH_BIAS = 0.60
OTHER_MESH_BIAS = 0.25
SUBDIVIDE_MAX_EDGE = 2.5
SUBDIVIDE_OFFTRACK_MAX_EDGE = 5.0
SUBDIVIDE_OFFTRACK_MAX_DIST = 40.0
SUBDIVIDE_MAX_VERTS = 30000
SUBDIVIDE_MAX_TRIS = 20000
SUBDIVIDE_MAX_PASSES = 4
SUBDIVIDE_MAX_ADDED_VERTS = 600000
TRACK_CORRIDOR_CELL_SIZE = 16.0
PAIR_CHUNK_BUDGET = 65536


def sun_direction(track_time=steam_paths.DEFAULT_TRACK_TIME,
                  latitude=DEFAULT_LATITUDE,
                  north_dir=DEFAULT_NORTH_DIR,
                  day_of_year=JULY_1_DAY_OF_YEAR,
                  min_elevation_deg=MIN_BAKE_SUN_ELEV_DEG):
    """Compute unit world vector pointing toward the sun in AMS1 coordinates.

    Uses standard solar geometry for ``track_time`` (``HH:MM``) on
    ``day_of_year`` (182 = July 1) at ``latitude`` (default 50.44 deg N,
    Circuit de Spa-Francorchamps) and ``north_dir`` (default 0 deg, matching
    AMS1's ``SRPL_SKY3_DOME1.GMT`` / ``SRPL_SKY02.VSH`` baked ``NORTH=0``).

    Returns ``(sun_vec_xyz, eff_elev_deg, azim_deg, raw_elev_deg)``.
    """
    norm_time = steam_paths.validate_track_time(track_time)
    hh, mm = (int(p) for p in norm_time.split(":"))
    hours = hh + mm / 60.0

    # Solar declination for day_of_year (July 1 -> +23.12 deg).
    decl = math.radians(23.44 * math.sin(2.0 * math.pi * (284 + day_of_year) / 365.0))
    lat = math.radians(float(latitude))
    hour_angle = math.radians((hours - 12.0) * 15.0)

    sin_alt = (
        math.sin(lat) * math.sin(decl)
        + math.cos(lat) * math.cos(decl) * math.cos(hour_angle)
    )
    sin_alt = max(-1.0, min(1.0, sin_alt))
    raw_alt = math.asin(sin_alt)
    raw_elev_deg = math.degrees(raw_alt)

    cos_alt = math.cos(raw_alt)
    denom = math.cos(lat) * cos_alt
    if abs(denom) < 1e-6:
        azim = math.pi if float(latitude) >= 0.0 else 0.0
    else:
        cos_az = (math.sin(decl) - math.sin(lat) * sin_alt) / denom
        cos_az = max(-1.0, min(1.0, cos_az))
        azim = math.acos(cos_az)
        if hour_angle > 0.0:
            azim = 2.0 * math.pi - azim
    azim_deg = math.degrees(azim) % 360.0

    eff_elev_deg = max(float(min_elevation_deg), raw_elev_deg)
    eff_alt = math.radians(eff_elev_deg)

    # AMS1 / gMotor 2.0 world (DirectX left-handed): +Y up, +Z North, +X East at
    # NorthDirection=0. NorthDirection rotates geographic North clockwise around
    # +Y looking down from +Y (0 -> North=+Z, East=+X; 270 -> North=-X, East=+Z).
    theta = math.radians(float(north_dir)) + azim
    sx = math.cos(eff_alt) * math.sin(theta)
    sy = math.sin(eff_alt)
    sz = math.cos(eff_alt) * math.cos(theta)
    norm = math.sqrt(sx * sx + sy * sy + sz * sz) or 1.0
    return (sx / norm, sy / norm, sz / norm), eff_elev_deg, azim_deg, raw_elev_deg


def _sun_basis(sun_vec):
    s = np.asarray(sun_vec, dtype=np.float64)
    s = s / (np.linalg.norm(s) or 1.0)
    ref = np.array([0.0, 0.0, 1.0]) if abs(s[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
    u = np.cross(ref, s)
    u = u / (np.linalg.norm(u) or 1.0)
    v = np.cross(s, u)
    v = v / (np.linalg.norm(v) or 1.0)
    return u.astype(np.float32), v.astype(np.float32), s.astype(np.float32)


def load_dds_alpha(path):
    """Decode the top-mip alpha channel of an unencrypted DX9 DDS into ``(H, W)`` uint8."""
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError:
        return None
    if len(raw) < 128 or raw[:4] != b"DDS ":
        return None
    height, width = struct.unpack_from("<2I", raw, 12)
    if width <= 0 or height <= 0 or width > 8192 or height > 8192:
        return None
    pf_flags = struct.unpack_from("<I", raw, 80)[0]
    fourcc = raw[84:88]
    rgb_bits = struct.unpack_from("<I", raw, 88)[0]

    bw = max(1, (width + 3) // 4)
    bh = max(1, (height + 3) // 4)
    nblk = bw * bh

    if fourcc == b"DXT5":
        need = 128 + nblk * 16
        if len(raw) < need:
            return None
        blks = np.frombuffer(raw, dtype=np.uint8, offset=128, count=nblk * 16).reshape(nblk, 16)
        a0 = blks[:, 0].astype(np.int32)
        a1 = blks[:, 1].astype(np.int32)
        pal = np.empty((nblk, 8), dtype=np.uint8)
        pal[:, 0] = a0
        pal[:, 1] = a1
        gt = a0 > a1
        for k in range(2, 8):
            v_gt = ((8 - k) * a0 + (k - 1) * a1) // 7
            if k < 6:
                v_le = ((6 - k) * a0 + (k - 1) * a1) // 5
            elif k == 6:
                v_le = np.zeros_like(a0)
            else:
                v_le = np.full_like(a0, 255)
            pal[:, k] = np.where(gt, v_gt, v_le).astype(np.uint8)
        bits = (
            blks[:, 2].astype(np.uint64)
            | (blks[:, 3].astype(np.uint64) << 8)
            | (blks[:, 4].astype(np.uint64) << 16)
            | (blks[:, 5].astype(np.uint64) << 24)
            | (blks[:, 6].astype(np.uint64) << 32)
            | (blks[:, 7].astype(np.uint64) << 40)
        )
        shifts = np.arange(0, 48, 3, dtype=np.uint64)[None, :]
        idx = ((bits[:, None] >> shifts) & np.uint64(7)).astype(np.int32)
        row_ids = np.arange(nblk, dtype=np.int32)[:, None]
        alpha = pal[row_ids, idx].reshape(bh, bw, 4, 4).transpose(0, 2, 1, 3)
        return np.ascontiguousarray(alpha.reshape(bh * 4, bw * 4)[:height, :width])

    if fourcc == b"DXT3":
        need = 128 + nblk * 16
        if len(raw) < need:
            return None
        blks = np.frombuffer(raw, dtype=np.uint8, offset=128, count=nblk * 16).reshape(nblk, 16)
        ab = blks[:, :8]
        lo = (ab & 0x0F) * 17
        hi = ((ab >> 4) & 0x0F) * 17
        pix = np.empty((nblk, 16), dtype=np.uint8)
        pix[:, 0::2] = lo
        pix[:, 1::2] = hi
        alpha = pix.reshape(bh, bw, 4, 4).transpose(0, 2, 1, 3)
        return np.ascontiguousarray(alpha.reshape(bh * 4, bw * 4)[:height, :width])

    if fourcc == b"DXT1":
        need = 128 + nblk * 8
        if len(raw) < need:
            return None
        blks = np.frombuffer(raw, dtype=np.uint8, offset=128, count=nblk * 8).reshape(nblk, 8)
        c0 = blks[:, 0:2].view("<u2").reshape(nblk)
        c1 = blks[:, 2:4].view("<u2").reshape(nblk)
        idx32 = blks[:, 4:8].view("<u4").reshape(nblk)
        has_punch = c0 <= c1
        shifts = np.arange(0, 32, 2, dtype=np.uint32)[None, :]
        codes = (idx32[:, None] >> shifts) & np.uint32(3)
        transparent = has_punch[:, None] & (codes == 3)
        alpha = np.where(transparent, np.uint8(0), np.uint8(255))
        alpha = alpha.reshape(bh, bw, 4, 4).transpose(0, 2, 1, 3)
        return np.ascontiguousarray(alpha.reshape(bh * 4, bw * 4)[:height, :width])

    if (pf_flags & 0x40) and rgb_bits == 32:
        need = 128 + width * height * 4
        if len(raw) < need:
            return None
        img = np.frombuffer(raw, dtype=np.uint8, offset=128, count=width * height * 4)
        return np.ascontiguousarray(img.reshape(height, width, 4)[:, :, 3])

    return None


def _gmt_material_diffuse_textures(data):
    """Map material index -> lowercased stage-0 diffuse DDS filename in an rF1 GMT."""
    result = {}
    if len(data) < gmt_rf1.RF1_HEADER_SIZE or not gmt_rf1.is_rf1_gmt(data):
        return result
    mat_off = struct.unpack_from("<I", data, 0)[0] + 4
    if mat_off + 4 > len(data):
        return result
    nmat = struct.unpack_from("<I", data, mat_off)[0]
    pos = mat_off + 4
    for mi in range(nmat):
        need = (
            gmt_rf1.RF1_MAT_HEADER_SIZE
            + 3 * gmt_rf1.RF1_SHADER_INFO_SIZE
            + gmt_rf1.RF1_MAT_POST_SHADERS_PAD
            + 4
        )
        if pos + need > len(data):
            break
        pos += gmt_rf1.RF1_MAT_HEADER_SIZE
        l2_first = 0
        l2_count = 0
        for lv in range(3):
            ft, tc = struct.unpack_from("<2I", data, pos)
            if lv == 2:
                l2_first, l2_count = ft, tc
            pos += gmt_rf1.RF1_SHADER_INFO_SIZE
        pos += gmt_rf1.RF1_MAT_POST_SHADERS_PAD
        ntex = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        tex_names = []
        for _ in range(ntex):
            if pos + gmt_rf1.RF1_TEXTURE_SIZE > len(data):
                break
            tname = data[pos:pos + 64].split(b"\x00", 1)[0].decode(
                "ascii", errors="replace"
            ).strip().lower()
            tex_names.append(tname)
            pos += gmt_rf1.RF1_TEXTURE_SIZE
        if l2_count > 0 and l2_first < len(tex_names):
            result[mi] = tex_names[l2_first]
        elif tex_names:
            result[mi] = tex_names[0]
    return result


def _parse_rf1_gmt(path):
    """Parse mesh streams and material diffuse map names from an AMS1/rF1 v2.20 GMT."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    if len(data) < gmt_rf1.RF1_HEADER_SIZE or not gmt_rf1.is_rf1_gmt(data):
        return None
    nmesh, moff_r, nface, _foff_r, _nnorm, _noff_r, _b0, _fv_r = struct.unpack_from(
        "<8I", data, 0x174
    )
    moff = moff_r + 4
    if moff + nmesh * gmt_rf1.RF1_MESH_SIZE > len(data):
        return None
    mat_tex = _gmt_material_diffuse_textures(data)
    meshes = []
    for mi in range(nmesh):
        mbase = moff + mi * gmt_rf1.RF1_MESH_SIZE
        (mflags, voff_r, _u0, uvoff_r, _u1, tanoff_r,
         vcount, _u2, tcount, trioff_r) = struct.unpack_from("<10I", data, mbase)
        m_mat = struct.unpack_from("<I", data, mbase + 0x38)[0]
        if vcount == 0 or tcount < 3:
            continue
        voff = voff_r + 4
        uvoff = uvoff_r + 4
        trioff = trioff_r + 4
        if (voff + vcount * gmt_rf1.RF1_VERTEX_SIZE > len(data)
                or uvoff + vcount * gmt_rf1.RF1_UV_SIZE > len(data)
                or trioff + tcount * 2 > len(data)):
            continue
        vraw = np.frombuffer(
            data, dtype=np.uint8, offset=voff, count=vcount * gmt_rf1.RF1_VERTEX_SIZE
        ).reshape(vcount, gmt_rf1.RF1_VERTEX_SIZE)
        pos = vraw[:, 0:12].view("<f4").reshape(vcount, 3).copy()
        norm = vraw[:, 12:24].view("<f4").reshape(vcount, 3).copy()
        dcolor = vraw[:, 24:28].copy()
        uvs = np.frombuffer(
            data, dtype="<f4", offset=uvoff, count=vcount * 8
        ).reshape(vcount, 8)
        uv0 = uvs[:, 0:2].copy()
        tris = np.frombuffer(
            data, dtype="<u2", offset=trioff, count=(tcount // 3) * 3
        ).reshape(-1, 3).copy()
        meshes.append({
            "mi": mi,
            "mflags": mflags,
            "m_mat": m_mat,
            "vcount": vcount,
            "voff": voff,
            "pos": pos,
            "norm": norm,
            "dcolor": dcolor,
            "uv0": uv0,
            "tris": tris,
            "diffuse_dds": mat_tex.get(m_mat, ""),
        })
    return {"data": data, "nface": nface, "meshes": meshes}


def _build_caster_sun_cells(gmt_dir, caster_rows, u_axis, v_axis, s_axis,
                            cell_size=GRID_CELL_SIZE,
                            pad=SOFT_TAP_RADIUS + 0.5):
    """Build 2D sun-space cell map ``cell_key -> max_caster_d`` from caster GMTs."""
    inv_cell = 1.0 / float(cell_size)
    cells = {}
    for row in caster_rows:
        gp = os.path.join(gmt_dir, row["gmt"])
        parsed = _parse_rf1_gmt(gp)
        if not parsed or not parsed["meshes"]:
            continue
        for m in parsed["meshes"]:
            pos = m["pos"]
            tris = m["tris"]
            if len(tris) == 0:
                continue
            cu_v = pos @ u_axis
            cv_v = pos @ v_axis
            cd_v = pos @ s_axis
            i0, i1, i2 = tris[:, 0], tris[:, 1], tris[:, 2]
            umin = np.minimum(np.minimum(cu_v[i0], cu_v[i1]), cu_v[i2]) - pad
            umax = np.maximum(np.maximum(cu_v[i0], cu_v[i1]), cu_v[i2]) + pad
            vmin = np.minimum(np.minimum(cv_v[i0], cv_v[i1]), cv_v[i2]) - pad
            vmax = np.maximum(np.maximum(cv_v[i0], cv_v[i1]), cv_v[i2]) + pad
            dmax = np.maximum(np.maximum(cd_v[i0], cd_v[i1]), cd_v[i2])
            finite = (
                np.isfinite(umin) & np.isfinite(umax)
                & np.isfinite(vmin) & np.isfinite(vmax)
                & np.isfinite(dmax)
            )
            if not np.all(finite):
                if not np.any(finite):
                    continue
                umin, umax = umin[finite], umax[finite]
                vmin, vmax = vmin[finite], vmax[finite]
                dmax = dmax[finite]
            t_cu0 = np.floor(umin * inv_cell).astype(np.int64)
            t_cu1 = np.floor(umax * inv_cell).astype(np.int64)
            t_cv0 = np.floor(vmin * inv_cell).astype(np.int64)
            t_cv1 = np.floor(vmax * inv_cell).astype(np.int64)

            single = (t_cu0 == t_cu1) & (t_cv0 == t_cv1)
            if np.any(single):
                skeys = (t_cu0[single] << 32) ^ (t_cv0[single] & 0xFFFFFFFF)
                sd = dmax[single]
                order = np.argsort(skeys)
                sk_s = skeys[order]
                sd_s = sd[order]
                uk, idx = np.unique(sk_s, return_index=True)
                max_d = np.maximum.reduceat(sd_s, idx)
                for k, dval in zip(uk.tolist(), max_d.tolist()):
                    prev = cells.get(k)
                    if prev is None or dval > prev:
                        cells[k] = dval

            multi_idx = np.nonzero(~single)[0]
            for ti in multi_idx.tolist():
                c_u0 = int(t_cu0[ti])
                c_u1 = int(t_cu1[ti])
                c_v0 = int(t_cv0[ti])
                c_v1 = int(t_cv1[ti])
                if (c_u1 - c_u0) > 128 or (c_v1 - c_v0) > 128:
                    continue
                dval = float(dmax[ti])
                for cx in range(c_u0, c_u1 + 1):
                    cx_sh = cx << 32
                    for cy in range(c_v0, c_v1 + 1):
                        k = cx_sh ^ (cy & 0xFFFFFFFF)
                        prev = cells.get(k)
                        if prev is None or dval > prev:
                            cells[k] = dval
    return cells


def _load_track_xz_points(stage_dir, aiw_path=None):
    """Load AIW waypoint XZ coordinates from ``aiw_path`` or ``stage_dir`` (incl. layout subdir)."""
    cand_path = None
    if aiw_path and os.path.isfile(aiw_path):
        cand_path = aiw_path
    elif stage_dir and os.path.isdir(stage_dir):
        aiw_files = sorted(
            os.path.join(stage_dir, fn)
            for fn in os.listdir(stage_dir)
            if fn.lower().endswith(".aiw")
        )
        if not aiw_files:
            for entry in sorted(os.listdir(stage_dir)):
                sub = os.path.join(stage_dir, entry)
                if not os.path.isdir(sub):
                    continue
                for fn in sorted(os.listdir(sub)):
                    if fn.lower().endswith(".aiw"):
                        aiw_files.append(os.path.join(sub, fn))
        if aiw_files:
            cand_path = aiw_files[0]
    if not cand_path:
        return None
    try:
        with open(cand_path, encoding="utf-8", errors="replace") as f:
            txt = f.read()
    except OSError:
        return None
    pts = []
    for blk in txt.split("wp_pos=")[1:]:
        pm = re.match(r"\(([-\d.]+),([-\d.]+),([-\d.]+)\)", blk)
        if pm:
            pts.append((float(pm.group(1)), float(pm.group(3))))
    if not pts:
        return None
    return np.asarray(pts, dtype=np.float32)


def _build_track_corridor_cells(track_xz, max_dist=SUBDIVIDE_OFFTRACK_MAX_DIST,
                                cell_size=TRACK_CORRIDOR_CELL_SIZE):
    """Build sorted 1D int64 array of XZ grid cell keys within ``max_dist`` of track."""
    if track_xz is None or len(track_xz) == 0:
        return None
    inv_cell = 1.0 / float(cell_size)
    margin = float(max_dist)
    cx0 = np.floor((track_xz[:, 0] - margin) * inv_cell).astype(np.int64)
    cx1 = np.floor((track_xz[:, 0] + margin) * inv_cell).astype(np.int64)
    cz0 = np.floor((track_xz[:, 1] - margin) * inv_cell).astype(np.int64)
    cz1 = np.floor((track_xz[:, 1] + margin) * inv_cell).astype(np.int64)
    key_set = set()
    for x0, x1, z0, z1 in zip(cx0.tolist(), cx1.tolist(), cz0.tolist(), cz1.tolist()):
        for cx in range(x0, x1 + 1):
            cx_sh = cx << 32
            for cz in range(z0, z1 + 1):
                key_set.add(cx_sh ^ (cz & 0xFFFFFFFF))
    if not key_set:
        return None
    arr = np.fromiter(key_set, dtype=np.int64, count=len(key_set))
    arr.sort()
    return arr


def _bbox_dist_to_track_xz(bbox_xz, track_xz):
    """Minimum horizontal XZ distance from ``(xmin, xmax, zmin, zmax)`` to ``track_xz``."""
    if bbox_xz is None or track_xz is None or len(track_xz) == 0:
        return 0.0
    xmin, xmax, zmin, zmax = bbox_xz
    if xmax - xmin < 1e-4 and zmax - zmin < 1e-4 and abs(xmin) < 1e-4 and abs(zmin) < 1e-4:
        return 0.0
    dx = np.maximum(np.float32(0.0), np.maximum(np.float32(xmin) - track_xz[:, 0], track_xz[:, 0] - np.float32(xmax)))
    dz = np.maximum(np.float32(0.0), np.maximum(np.float32(zmin) - track_xz[:, 1], track_xz[:, 1] - np.float32(zmax)))
    return float(np.sqrt(np.min(dx * dx + dz * dz)))


def _mesh_overlaps_caster_cells(pos, u_axis, v_axis, s_axis, caster_cells,
                                cell_size=GRID_CELL_SIZE,
                                pad=SOFT_TAP_RADIUS + 0.5,
                                bias=OTHER_MESH_BIAS):
    """Return True if mesh sun-space bbox overlaps any caster cell above it."""
    if not caster_cells or len(pos) == 0:
        return False
    finite = np.all(np.isfinite(pos), axis=1)
    if not np.any(finite):
        return False
    p = pos if np.all(finite) else pos[finite]
    inv_cell = 1.0 / float(cell_size)
    u = p @ u_axis
    v = p @ v_axis
    d = p @ s_axis
    dmin = float(np.min(d)) + float(bias)
    cu0 = int(math.floor((float(np.min(u)) - pad) * inv_cell))
    cu1 = int(math.floor((float(np.max(u)) + pad) * inv_cell))
    cv0 = int(math.floor((float(np.min(v)) - pad) * inv_cell))
    cv1 = int(math.floor((float(np.max(v)) + pad) * inv_cell))
    for cx in range(cu0, cu1 + 1):
        cx_sh = cx << 32
        for cy in range(cv0, cv1 + 1):
            cd = caster_cells.get(cx_sh ^ (cy & 0xFFFFFFFF))
            if cd is not None and cd > dmin:
                return True
    return False


def _active_triangles_for_subdivision(pos, tris, u_axis, v_axis, s_axis,
                                      caster_cells, track_cells=None,
                                      cell_size=GRID_CELL_SIZE,
                                      pad=SOFT_TAP_RADIUS + 0.5,
                                      bias=OTHER_MESH_BIAS):
    """Return boolean mask of triangles overlapping caster cells (and track corridor)."""
    nt = len(tris)
    if nt == 0 or not caster_cells:
        return np.zeros(nt, dtype=bool)
    inv_cell = 1.0 / float(cell_size)
    u = pos @ u_axis
    v = pos @ v_axis
    d = pos @ s_axis
    i0, i1, i2 = tris[:, 0], tris[:, 1], tris[:, 2]
    umin = np.minimum(np.minimum(u[i0], u[i1]), u[i2]) - pad
    umax = np.maximum(np.maximum(u[i0], u[i1]), u[i2]) + pad
    vmin = np.minimum(np.minimum(v[i0], v[i1]), v[i2]) - pad
    vmax = np.maximum(np.maximum(v[i0], v[i1]), v[i2]) + pad
    dmin = np.minimum(np.minimum(d[i0], d[i1]), d[i2]) + bias

    finite = np.isfinite(umin) & np.isfinite(umax) & np.isfinite(vmin) & np.isfinite(vmax) & np.isfinite(dmin)
    if not np.any(finite):
        return np.zeros(nt, dtype=bool)

    m_cu0 = int(math.floor(float(np.min(umin[finite])) * inv_cell))
    m_cu1 = int(math.floor(float(np.max(umax[finite])) * inv_cell))
    m_cv0 = int(math.floor(float(np.min(vmin[finite])) * inv_cell))
    m_cv1 = int(math.floor(float(np.max(vmax[finite])) * inv_cell))
    m_dmin = float(np.min(dmin[finite]))

    mesh_cells = []
    for cx in range(m_cu0, m_cu1 + 1):
        cx_sh = cx << 32
        for cy in range(m_cv0, m_cv1 + 1):
            cd = caster_cells.get(cx_sh ^ (cy & 0xFFFFFFFF))
            if cd is not None and cd > m_dmin:
                mesh_cells.append((cx, cy, np.float32(cd)))
    if not mesh_cells:
        return np.zeros(nt, dtype=bool)

    t_cu0 = np.where(finite, np.floor(np.where(finite, umin, 0.0) * inv_cell), 1).astype(np.int64)
    t_cu1 = np.where(finite, np.floor(np.where(finite, umax, 0.0) * inv_cell), -1).astype(np.int64)
    t_cv0 = np.where(finite, np.floor(np.where(finite, vmin, 0.0) * inv_cell), 1).astype(np.int64)
    t_cv1 = np.where(finite, np.floor(np.where(finite, vmax, 0.0) * inv_cell), -1).astype(np.int64)

    active = np.zeros(nt, dtype=bool)
    for cx, cy, cd in mesh_cells:
        active |= (
            (t_cu0 <= cx) & (t_cu1 >= cx)
            & (t_cv0 <= cy) & (t_cv1 >= cy)
            & (dmin < cd)
        )

    if track_cells is not None and len(track_cells) > 0 and np.any(active):
        inv_tc = np.float32(1.0 / float(TRACK_CORRIDOR_CELL_SIZE))
        p0 = pos[i0]
        p1 = pos[i1]
        p2 = pos[i2]
        pm = (p0 + p1 + p2) * np.float32(1.0 / 3.0)
        e01 = (p0 + p1) * np.float32(0.5)
        e12 = (p1 + p2) * np.float32(0.5)
        e20 = (p2 + p0) * np.float32(0.5)
        near_track = np.zeros(nt, dtype=bool)
        n_tc = len(track_cells)
        for pts in (p0, p1, p2, pm, e01, e12, e20):
            cx = np.floor(pts[:, 0] * inv_tc).astype(np.int64)
            cz = np.floor(pts[:, 2] * inv_tc).astype(np.int64)
            ks = (cx << 32) ^ (cz & 0xFFFFFFFF)
            idx = np.searchsorted(track_cells, ks)
            near_track |= (idx < n_tc) & (track_cells[np.minimum(idx, n_tc - 1)] == ks)
        active &= near_track

    return active


def _subdivide_mesh_arrays(pos, norm, dcolor, scolor, uvs, tans, tris,
                           max_edge=SUBDIVIDE_MAX_EDGE,
                           max_verts=SUBDIVIDE_MAX_VERTS,
                           max_tris=SUBDIVIDE_MAX_TRIS,
                           max_passes=SUBDIVIDE_MAX_PASSES,
                           caster_cells=None,
                           sun_basis=None,
                           selective_tris=False,
                           track_cells=None):
    """Crack-free deterministic 1-2-3-4 midpoint subdivision for edges > ``max_edge``."""
    max_edge2 = float(max_edge) * float(max_edge)
    changed = False
    for _pass in range(max_passes):
        if len(tris) == 0 or len(pos) >= max_verts or len(tris) >= max_tris:
            break
        pa = pos[tris[:, 0]]
        pb = pos[tris[:, 1]]
        pc = pos[tris[:, 2]]
        lab2 = np.sum((pb - pa) ** 2, axis=1)
        lbc2 = np.sum((pc - pb) ** 2, axis=1)
        lca2 = np.sum((pa - pc) ** 2, axis=1)
        sab = lab2 > max_edge2
        sbc = lbc2 > max_edge2
        sca = lca2 > max_edge2
        if selective_tris and caster_cells is not None and sun_basis is not None:
            tri_active = _active_triangles_for_subdivision(
                pos, tris, sun_basis[0], sun_basis[1], sun_basis[2],
                caster_cells, track_cells=track_cells,
            )
            sab = sab & tri_active
            sbc = sbc & tri_active
            sca = sca & tri_active
        any_split = sab | sbc | sca
        if not np.any(any_split):
            break

        e_parts = []
        if np.any(sab):
            e_parts.append(tris[sab][:, [0, 1]])
        if np.any(sbc):
            e_parts.append(tris[sbc][:, [1, 2]])
        if np.any(sca):
            e_parts.append(tris[sca][:, [2, 0]])
        edges = np.concatenate(e_parts, axis=0)
        lo = np.minimum(edges[:, 0], edges[:, 1]).astype(np.int64)
        hi = np.maximum(edges[:, 0], edges[:, 1]).astype(np.int64)
        ekeys = (lo << 32) | hi
        ukeys, first_idx = np.unique(ekeys, return_index=True)

        # Propagate split edges to adjacent inactive triangles so selective
        # subdivision stays 100% crack-free (zero T-junctions).
        if selective_tris and caster_cells is not None and sun_basis is not None:
            n_uk = len(ukeys)

            def _edge_in_ukeys(i0, i1):
                ea = np.minimum(i0, i1).astype(np.int64)
                eb = np.maximum(i0, i1).astype(np.int64)
                ek = (ea << 32) | eb
                idx = np.searchsorted(ukeys, ek)
                return (idx < n_uk) & (ukeys[np.minimum(idx, n_uk - 1)] == ek)

            sab = sab | _edge_in_ukeys(tris[:, 0], tris[:, 1])
            sbc = sbc | _edge_in_ukeys(tris[:, 1], tris[:, 2])
            sca = sca | _edge_in_ukeys(tris[:, 2], tris[:, 0])

        n_new = len(ukeys)
        predicted_tris = (
            len(tris)
            + int(np.count_nonzero(sab))
            + int(np.count_nonzero(sbc))
            + int(np.count_nonzero(sca))
        )
        if len(pos) + n_new > max_verts or predicted_tris > max_tris:
            break

        u_lo = lo[first_idx]
        u_hi = hi[first_idx]
        base_v = len(pos)
        mid_pos = 0.5 * (pos[u_lo] + pos[u_hi])
        mid_norm = 0.5 * (norm[u_lo] + norm[u_hi])
        nlen = np.linalg.norm(mid_norm, axis=1, keepdims=True)
        mid_norm = np.where(nlen > 1e-6, mid_norm / np.maximum(nlen, 1e-6), norm[u_lo])
        mid_dcol = ((dcolor[u_lo].astype(np.uint16) + dcolor[u_hi].astype(np.uint16)) >> 1).astype(np.uint8)
        mid_scol = ((scolor[u_lo].astype(np.uint16) + scolor[u_hi].astype(np.uint16)) >> 1).astype(np.uint8)
        mid_uvs = 0.5 * (uvs[u_lo] + uvs[u_hi])
        if tans is not None:
            mid_tans = 0.5 * (tans[u_lo] + tans[u_hi])
            for sl in (slice(0, 3), slice(3, 6)):
                tl = np.linalg.norm(mid_tans[:, sl], axis=1, keepdims=True)
                mid_tans[:, sl] = np.where(
                    tl > 1e-6, mid_tans[:, sl] / np.maximum(tl, 1e-6), tans[u_lo, sl]
                )
            tans = np.concatenate([tans, mid_tans], axis=0)

        pos = np.concatenate([pos, mid_pos], axis=0)
        norm = np.concatenate([norm, mid_norm], axis=0)
        dcolor = np.concatenate([dcolor, mid_dcol], axis=0)
        scolor = np.concatenate([scolor, mid_scol], axis=0)
        uvs = np.concatenate([uvs, mid_uvs], axis=0)

        def _lookup_mid(i0, i1, mask):
            out = np.full(len(tris), -1, dtype=np.int32)
            if not np.any(mask):
                return out
            a = np.minimum(i0[mask], i1[mask]).astype(np.int64)
            b = np.maximum(i0[mask], i1[mask]).astype(np.int64)
            k = (a << 32) | b
            pos_idx = np.searchsorted(ukeys, k)
            out[mask] = base_v + pos_idx.astype(np.int32)
            return out

        m0 = _lookup_mid(tris[:, 0], tris[:, 1], sab)
        m1 = _lookup_mid(tris[:, 1], tris[:, 2], sbc)
        m2 = _lookup_mid(tris[:, 2], tris[:, 0], sca)

        a = tris[:, 0].astype(np.int32)
        b = tris[:, 1].astype(np.int32)
        c = tris[:, 2].astype(np.int32)
        code = (
            sab.astype(np.int32)
            | (sbc.astype(np.int32) << 1)
            | (sca.astype(np.int32) << 2)
        )
        out_tris = []

        sel = code == 0
        if np.any(sel):
            out_tris.append(np.stack([a[sel], b[sel], c[sel]], axis=1))

        for bit, (v0, v1, v2, mv) in (
            (1, (a, b, c, m0)),
            (2, (b, c, a, m1)),
            (4, (c, a, b, m2)),
        ):
            sel = code == bit
            if np.any(sel):
                out_tris.append(np.stack([v0[sel], mv[sel], v2[sel]], axis=1))
                out_tris.append(np.stack([mv[sel], v1[sel], v2[sel]], axis=1))

        for bits, (v0, v1, v2, ma, mb) in (
            (3, (a, b, c, m0, m1)),
            (6, (b, c, a, m1, m2)),
            (5, (c, a, b, m2, m0)),
        ):
            sel = code == bits
            if np.any(sel):
                out_tris.append(np.stack([ma[sel], v1[sel], mb[sel]], axis=1))
                out_tris.append(np.stack([v0[sel], ma[sel], mb[sel]], axis=1))
                out_tris.append(np.stack([v0[sel], mb[sel], v2[sel]], axis=1))

        sel = code == 7
        if np.any(sel):
            out_tris.append(np.stack([a[sel], m0[sel], m2[sel]], axis=1))
            out_tris.append(np.stack([m0[sel], b[sel], m1[sel]], axis=1))
            out_tris.append(np.stack([m2[sel], m1[sel], c[sel]], axis=1))
            out_tris.append(np.stack([m0[sel], m1[sel], m2[sel]], axis=1))

        tris = np.concatenate(out_tris, axis=0).astype(np.uint16)
        changed = True

    return changed, pos, norm, dcolor, scolor, uvs, tans, tris


def _build_rf1_faces_and_normals(mesh_records):
    """Build AMS1/rF1 32-byte FaceData (global vertex indices) and 16-byte NormalData."""
    face_dt = np.dtype([
        ("v0", "<u2"), ("v1", "<u2"), ("v2", "<u2"), ("flg", "<u2"),
        ("mesh", "<u4"), ("ni", "<u4"),
        ("cx", "<f4"), ("cy", "<f4"), ("cz", "<f4"), ("radius", "<f4"),
    ])
    norm_dt = np.dtype([
        ("nx", "<f4"), ("ny", "<f4"), ("nz", "<f4"), ("sg", "<u4"),
    ])
    face_parts = []
    norm_parts = []
    ni_base = 0
    v_base = 0
    for mi, rec in enumerate(mesh_records):
        pos = rec[4]
        tris = rec[10]
        nv = len(pos)
        if len(tris) == 0:
            v_base += nv
            continue
        p0 = pos[tris[:, 0]].astype(np.float64)
        p1 = pos[tris[:, 1]].astype(np.float64)
        p2 = pos[tris[:, 2]].astype(np.float64)
        cross = -np.cross(p1 - p0, p2 - p0)
        lengths = np.linalg.norm(cross, axis=1)
        keep = lengths > 1e-6
        n_kept = int(np.count_nonzero(keep))
        if n_kept == 0:
            v_base += nv
            continue
        kt = tris[keep]
        kp0 = p0[keep]
        kp1 = p1[keep]
        kp2 = p2[keep]
        kcross = cross[keep]
        inv_len = 1.0 / lengths[keep]
        nx = kcross[:, 0] * inv_len
        ny = kcross[:, 1] * inv_len
        nz = kcross[:, 2] * inv_len
        centroid = (kp0 + kp1 + kp2) / 3.0
        r0 = np.linalg.norm(kp0 - centroid, axis=1)
        r1 = np.linalg.norm(kp1 - centroid, axis=1)
        r2 = np.linalg.norm(kp2 - centroid, axis=1)
        radius = np.maximum(np.maximum(r0, r1), r2)
        ax, ay, az = np.abs(nx), np.abs(ny), np.abs(nz)
        is_x = (ax >= ay) & (ax >= az)
        is_y = (~is_x) & (ay >= ax) & (ay >= az)
        flg = np.where(
            is_x,
            np.where(nx >= 0.0, 0, 1),
            np.where(is_y, np.where(ny >= 0.0, 2, 3), np.where(nz >= 0.0, 4, 5)),
        ).astype(np.uint16)

        fa = np.zeros(n_kept, dtype=face_dt)
        na = np.zeros(n_kept, dtype=norm_dt)
        fa["v0"] = (kt[:, 0].astype(np.uint32) + v_base).astype(np.uint16)
        fa["v1"] = (kt[:, 1].astype(np.uint32) + v_base).astype(np.uint16)
        fa["v2"] = (kt[:, 2].astype(np.uint32) + v_base).astype(np.uint16)
        fa["flg"] = flg
        fa["mesh"] = mi
        fa["ni"] = np.arange(ni_base, ni_base + n_kept, dtype=np.uint32)
        fa["cx"] = centroid[:, 0].astype(np.float32)
        fa["cy"] = centroid[:, 1].astype(np.float32)
        fa["cz"] = centroid[:, 2].astype(np.float32)
        fa["radius"] = radius.astype(np.float32)
        na["nx"] = nx.astype(np.float32)
        na["ny"] = ny.astype(np.float32)
        na["nz"] = nz.astype(np.float32)
        face_parts.append(fa)
        norm_parts.append(na)
        ni_base += n_kept
        v_base += nv

    if not face_parts:
        return b"", b"", 0
    return (
        np.concatenate(face_parts).tobytes(),
        np.concatenate(norm_parts).tobytes(),
        ni_base,
    )


def subdivide_visual_rf1_gmt(path, max_edge=SUBDIVIDE_MAX_EDGE,
                             max_verts=SUBDIVIDE_MAX_VERTS,
                             max_tris=SUBDIVIDE_MAX_TRIS,
                             max_passes=SUBDIVIDE_MAX_PASSES,
                             allow_faces=False,
                             caster_cells=None,
                             sun_basis=None,
                             selective_tris=False,
                             track_cells=None,
                             max_added_verts=None):
    """Subdivide coarse visual AMS1/rF1 v2.20 GMT meshes in-place.

    When ``allow_faces`` is False (default), GMTs carrying ``FaceData``
    (``nface > 0``) are left untouched. When ``allow_faces`` is True (used for
    non-physical ``ShadowReceiver=True`` visual road GMTs that retain
    ``FaceData`` for AMS1 projected car shadows), ``FaceData`` and
    ``NormalData`` are rebuilt from the subdivided triangles with global
    ``uint16`` vertex indices.
    Returns ``(changed, old_verts, new_verts)``.
    """
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return False, 0, 0
    if len(data) < gmt_rf1.RF1_HEADER_SIZE or not gmt_rf1.is_rf1_gmt(data):
        return False, 0, 0

    mat_off_r = struct.unpack_from("<I", data, 0)[0]
    mat_off = mat_off_r + 4
    nmesh, moff_r, nface, _foff_r, _nnorm, _noff_r, _b0, _fv_r = struct.unpack_from(
        "<8I", data, 0x174
    )
    if (nface != 0 and not allow_faces) or nmesh == 0:
        return False, 0, 0
    moff = moff_r + 4
    if moff != gmt_rf1.RF1_HEADER_SIZE:
        return False, 0, 0
    if moff + nmesh * gmt_rf1.RF1_MESH_SIZE > len(data) or mat_off > len(data):
        return False, 0, 0

    # Pre-scan total original vertex count so rF1 FaceData uint16 global indices
    # can never exceed 65535 when nface > 0 on a multi-mesh GMT.
    orig_vcounts = [
        struct.unpack_from("<I", data, moff + mi * gmt_rf1.RF1_MESH_SIZE + 0x18)[0]
        for mi in range(nmesh)
    ]
    orig_total_verts = sum(orig_vcounts)

    any_changed = False
    old_total = 0
    new_total = 0
    added_so_far = 0
    mesh_records = []
    for mi in range(nmesh):
        mbase = moff + mi * gmt_rf1.RF1_MESH_SIZE
        raw_desc = bytearray(data[mbase:mbase + gmt_rf1.RF1_MESH_SIZE])
        (mflags, voff_r, _u0, uvoff_r, _u1, tanoff_r,
         vcount, _u2, tcount, trioff_r) = struct.unpack_from("<10I", raw_desc, 0)
        m_mat = struct.unpack_from("<I", raw_desc, 0x38)[0]
        voff = voff_r + 4
        uvoff = uvoff_r + 4
        trioff = trioff_r + 4
        has_tan = bool((mflags & gmt_rf1.MESH_FLAG_TANGENTS) and tanoff_r)
        tanoff = (tanoff_r + 4) if has_tan else None

        vraw = np.frombuffer(
            data, dtype=np.uint8, offset=voff, count=vcount * gmt_rf1.RF1_VERTEX_SIZE
        ).reshape(vcount, gmt_rf1.RF1_VERTEX_SIZE)
        pos = vraw[:, 0:12].view("<f4").reshape(vcount, 3).copy()
        norm = vraw[:, 12:24].view("<f4").reshape(vcount, 3).copy()
        dcolor = vraw[:, 24:28].copy()
        scolor = vraw[:, 28:32].copy()
        uvs = np.frombuffer(
            data, dtype="<f4", offset=uvoff, count=vcount * 8
        ).reshape(vcount, 8).copy()
        tans = (
            np.frombuffer(data, dtype="<f4", offset=tanoff, count=vcount * 6)
            .reshape(vcount, 6).copy()
            if has_tan else None
        )
        tris = np.frombuffer(
            data, dtype="<u2", offset=trioff, count=(tcount // 3) * 3
        ).reshape(-1, 3).copy()

        old_total += vcount
        eff_max_verts = int(max_verts)
        if max_added_verts is not None:
            rem = max(0, int(max_added_verts) - added_so_far)
            eff_max_verts = min(eff_max_verts, vcount + rem)
        if nface > 0:
            # Keep total vertices across all meshes <= 65535 for uint16 FaceData.
            global_room = max(0, 65535 - (orig_total_verts + added_so_far))
            eff_max_verts = min(eff_max_verts, vcount + global_room)

        can_subdivide = eff_max_verts > vcount and len(tris) < int(max_tris)
        if can_subdivide and caster_cells is not None and sun_basis is not None:
            can_subdivide = _mesh_overlaps_caster_cells(
                pos, sun_basis[0], sun_basis[1], sun_basis[2], caster_cells,
            )

        if can_subdivide:
            ch, pos, norm, dcolor, scolor, uvs, tans, tris = _subdivide_mesh_arrays(
                pos, norm, dcolor, scolor, uvs, tans, tris,
                max_edge=max_edge, max_verts=eff_max_verts, max_tris=max_tris,
                max_passes=max_passes,
                caster_cells=caster_cells, sun_basis=sun_basis,
                selective_tris=selective_tris, track_cells=track_cells,
            )
            if ch:
                any_changed = True
                added_so_far += max(0, len(pos) - vcount)
        new_total += len(pos)
        mesh_records.append((raw_desc, mflags, m_mat, has_tan, pos, norm, dcolor, scolor, uvs, tans, tris))

    if not any_changed:
        return False, old_total, old_total

    out = bytearray(data[:gmt_rf1.RF1_HEADER_SIZE + nmesh * gmt_rf1.RF1_MESH_SIZE])
    out_nface = 0
    face_off = 0
    norm_off = 0
    if nface > 0:
        faces_bytes, norms_bytes, out_nface = _build_rf1_faces_and_normals(mesh_records)
        if out_nface > 0:
            face_off = len(out)
            out.extend(faces_bytes)
            norm_off = len(out)
            out.extend(norms_bytes)

    first_vert_off = None
    for mi, (raw_desc, mflags, _m_mat, has_tan, pos, norm, dcolor, scolor, uvs, tans, tris) in enumerate(mesh_records):
        nv = len(pos)
        nt = len(tris) * 3
        vbuf = np.empty((nv, gmt_rf1.RF1_VERTEX_SIZE), dtype=np.uint8)
        vbuf[:, 0:12] = np.ascontiguousarray(pos, dtype="<f4").view(np.uint8).reshape(nv, 12)
        vbuf[:, 12:24] = np.ascontiguousarray(norm, dtype="<f4").view(np.uint8).reshape(nv, 12)
        vbuf[:, 24:28] = dcolor
        vbuf[:, 28:32] = scolor

        m_voff = len(out)
        if first_vert_off is None:
            first_vert_off = m_voff
        out.extend(vbuf.tobytes())

        m_uvoff = len(out)
        out.extend(np.ascontiguousarray(uvs, dtype="<f4").tobytes())

        if has_tan and tans is not None:
            m_tanoff = len(out)
            out.extend(np.ascontiguousarray(tans, dtype="<f4").tobytes())
            tan_rel = m_tanoff - 4
        else:
            tan_rel = 0

        m_trioff = len(out)
        out.extend(np.ascontiguousarray(tris, dtype="<u2").tobytes())

        struct.pack_into(
            "<10I", raw_desc, 0,
            mflags, m_voff - 4, 0, m_uvoff - 4, 0, tan_rel, nv, 0, nt, m_trioff - 4,
        )
        mbase = gmt_rf1.RF1_HEADER_SIZE + mi * gmt_rf1.RF1_MESH_SIZE
        out[mbase:mbase + gmt_rf1.RF1_MESH_SIZE] = raw_desc

    new_mat_off = len(out)
    out.extend(data[mat_off:])
    struct.pack_into("<I", out, 0, new_mat_off - 4)
    struct.pack_into(
        "<8I", out, 0x174,
        nmesh, gmt_rf1.RF1_HEADER_SIZE - 4,
        out_nface, (face_off - 4) if out_nface else 0,
        out_nface, (norm_off - 4) if out_nface else 0,
        0,
        (first_vert_off - 4) if first_vert_off is not None else 0,
    )

    with open(path, "wb") as f:
        f.write(out)
    return True, old_total, new_total


_ROAD_SUBDIVIDE_PREFIXES = ("road", "cem", "conc", "rmbl", "asph", "tarm", "curb", "kerb", "pave", "pit")
_GROUND_SUBDIVIDE_PREFIXES = ("gras", "grvl", "grav", "dstg", "dirt", "sand", "terr", "mud", "snow")


def _subdivide_surface_tier(meta, row):
    """Classify a receiver surface for shadow-bake subdivision.

    Returns ``"road"`` for upward-facing drivable track surfaces/kerbs/road
    decals, ``"ground"`` for upward-facing opaque off-track grass/gravel/terrain,
    or ``None`` for vertical/non-ground/alpha-tested/backdrop geometry
    (guardrails, fences, signs, grandstands, trees, walls).
    """
    if meta is None:
        return None
    if meta.get("backdrop") or meta.get("shader") in ("ksTree", "ksGrass"):
        return None
    if float(meta.get("upward", 0.0)) < 0.7:
        return None
    rf2_prefix = str(meta.get("rf2_material", "")).split("_", 1)[0].lower()
    if meta.get("decal"):
        if (meta.get("track_surface")
                or meta.get("ground_like")
                or rf2_prefix.startswith(_ROAD_SUBDIVIDE_PREFIXES)):
            return "road"
        return None
    if meta.get("alpha_test"):
        return None
    if rf2_prefix.startswith(_GROUND_SUBDIVIDE_PREFIXES):
        return "ground"
    if meta.get("track_surface") or rf2_prefix.startswith(_ROAD_SUBDIVIDE_PREFIXES):
        return "road"
    if meta.get("ground_like"):
        return "ground"
    return None


def _is_subdividable_surface(meta, row):
    """Return True for upward-facing visual road/ground/kerb surfaces."""
    return _subdivide_surface_tier(meta, row) is not None


def _is_bake_caster(meta, row, mode, is_tree_fn):
    if meta is None or row.get("timing"):
        return False
    is_shadow_only = bool(meta.get("shadow_only") or row.get("shadow_only"))
    if not is_shadow_only:
        if not row.get("render", True) or not meta.get("render", True):
            return False
    if not meta.get("cast_shadows"):
        return False
    # In baked mode, overhead bridges and near-track buildings/structures that
    # emit live AMS1 Dynamic ShadowCaster or ShadowObject proxies project
    # real-time shadows onto both cars and ShadowReceiver=True road/ground;
    # skip baking them to prevent double-darkening the tarmac underneath.
    if mode == "baked" and (row.get("shadow") is not None or row.get("shadow_proxy") is not None):
        return False
    if meta.get("decal") or (meta.get("backdrop") and not is_shadow_only):
        return False
    if meta.get("needs_blend") and not meta.get("alpha_test"):
        return False
    if not is_shadow_only and float(meta.get("upward", 0.0)) >= 0.9:
        return False
    return True


def _is_bake_receiver(meta, row, is_tree_fn):
    if not row.get("render", True) or row.get("timing"):
        return False
    if meta is None:
        return bool(row.get("physical"))
    if meta.get("backdrop"):
        return False
    # RZShadowShader decals compute their own ambient/sun shadow color in PS20.
    try:
        import finalize_track
        if finalize_track.is_rz_shadow_decal(meta, row):
            return False
    except Exception:
        pass
    return True


def _is_external_only_receiver(meta, row, is_tree_fn):
    """Return True for foliage/cutout objects that receive only external shadows.

    Prevents intersecting cross-quad trees, bushes, 3D grass tufts, and
    alpha-tested fences from self-shadowing while still shadowing them cleanly
    when they sit inside a grandstand's, building's, or taller tree's shadow.
    """
    if meta is None:
        return False
    if is_tree_fn(meta, row):
        return True
    if meta.get("alpha_test") and not meta.get("decal"):
        return True
    return False


def bake_staged_shadows(stage_dir, exported, mode="baked",
                        track_time=steam_paths.DEFAULT_TRACK_TIME,
                        latitude=DEFAULT_LATITUDE,
                        north_dir=DEFAULT_NORTH_DIR,
                        cutouts=None,
                        shadow_cutouts=None,
                        is_tree_fn=None,
                        subdivide_max_edge=SUBDIVIDE_MAX_EDGE,
                        shadow_darkness=SHADOW_DARKNESS,
                        max_added_verts=SUBDIVIDE_MAX_ADDED_VERTS,
                        offtrack_max_dist=SUBDIVIDE_OFFTRACK_MAX_DIST,
                        aiw_path=None,
                        gmt_subdir="gmt",
                        maps_dir=None):
    """Bake static sun shadows into staged unencrypted AMS1/rF1 GMT ``TVertex.dcolor`` in-place.

    Must run BEFORE ``ams_crypt.encrypt_assets()`` while staged GMTs and DDS
    textures are unencrypted. Active in ``baked`` mode.
    """
    sun_vec, eff_elev, azim_deg, raw_elev = sun_direction(
        track_time=track_time, latitude=latitude, north_dir=north_dir,
    )
    stats = {
        "mode": mode,
        "track_time": steam_paths.validate_track_time(track_time),
        "latitude": float(latitude),
        "sun_elev_deg": eff_elev,
        "sun_azim_deg": azim_deg,
        "raw_elev_deg": raw_elev,
        "casters": 0,
        "receivers": 0,
        "subdivided_gmts": 0,
        "subdivided_verts_added": 0,
        "verts_total": 0,
        "verts_shadowed": 0,
        "alpha_textures": 0,
    }
    if mode != "baked":
        return stats

    if is_tree_fn is None:
        import finalize_track
        is_tree_fn = finalize_track.is_tree_or_grass_object

    gmt_dir = os.path.join(stage_dir, gmt_subdir or "gmt")
    maps_dir = maps_dir or os.path.join(stage_dir, "maps")
    if not os.path.isdir(gmt_dir):
        return stats

    cutouts_map = cutouts or {}
    shadow_cutouts_map = shadow_cutouts or {}
    u_axis, v_axis, s_axis = _sun_basis(sun_vec)

    caster_rows = []
    receiver_rows = []
    seen_casters = set()
    seen_receivers = set()
    for row in exported:
        gmt = row.get("gmt") or ""
        if not gmt:
            continue
        low = gmt.lower()
        meta = row.get("_meta")
        if low not in seen_casters and _is_bake_caster(meta, row, mode, is_tree_fn):
            seen_casters.add(low)
            caster_rows.append(row)
        if low not in seen_receivers and _is_bake_receiver(meta, row, is_tree_fn):
            seen_receivers.add(low)
            receiver_rows.append(row)

    if not caster_rows or not receiver_rows:
        return stats

    # Step 1: Adaptively subdivide coarse visual-only road/ground/kerb GMTs
    # that actually overlap caster shadow footprints, respecting per-mesh AMS1
    # limits (<= 30k verts, <= 20k tris) and a track-wide vertex budget so huge
    # tracks stay safely inside AMS1's 32-bit VAS limit.
    # Physical/timing GMTs are never subdivided so physics/HAT stay untouched.
    if subdivide_max_edge and subdivide_max_edge > 0.0 and (max_added_verts is None or int(max_added_verts) > 0):
        caster_cells = _build_caster_sun_cells(gmt_dir, caster_rows, u_axis, v_axis, s_axis)
        if caster_cells:
            sun_basis = (u_axis, v_axis, s_axis)
            track_xz = _load_track_xz_points(stage_dir, aiw_path=aiw_path)
            track_cells = (
                _build_track_corridor_cells(track_xz, max_dist=offtrack_max_dist)
                if track_xz is not None and offtrack_max_dist is not None and offtrack_max_dist > 0.0
                else None
            )
            road_candidates = []
            ground_candidates = []
            for row in receiver_rows:
                if row.get("physical") or row.get("timing"):
                    continue
                tier = _subdivide_surface_tier(row.get("_meta"), row)
                if tier is None:
                    continue
                gp = os.path.join(gmt_dir, row["gmt"])
                if tier == "road":
                    road_candidates.append(gp)
                else:
                    dist = 0.0
                    if track_xz is not None and offtrack_max_dist is not None and offtrack_max_dist > 0.0:
                        bbox = gmt_rf1.gmt_bbox_xz(gp)
                        dist = _bbox_dist_to_track_xz(bbox, track_xz)
                        if dist > float(offtrack_max_dist):
                            continue
                    ground_candidates.append((dist, gp))
            ground_candidates.sort(key=lambda item: item[0])

            budget_rem = int(max_added_verts) if max_added_verts is not None else None
            offtrack_edge = max(float(subdivide_max_edge) * 2.0, SUBDIVIDE_OFFTRACK_MAX_EDGE)

            for gp in road_candidates:
                if budget_rem is not None and budget_rem <= 0:
                    break
                ch, ov, nv = subdivide_visual_rf1_gmt(
                    gp,
                    max_edge=subdivide_max_edge,
                    allow_faces=True,
                    caster_cells=caster_cells,
                    sun_basis=sun_basis,
                    selective_tris=False,
                    max_added_verts=budget_rem,
                )
                if ch:
                    added = max(0, nv - ov)
                    stats["subdivided_gmts"] += 1
                    stats["subdivided_verts_added"] += added
                    if budget_rem is not None:
                        budget_rem = max(0, budget_rem - added)

            for _dist, gp in ground_candidates:
                if budget_rem is not None and budget_rem <= 0:
                    break
                ch, ov, nv = subdivide_visual_rf1_gmt(
                    gp,
                    max_edge=offtrack_edge,
                    allow_faces=True,
                    caster_cells=caster_cells,
                    sun_basis=sun_basis,
                    selective_tris=True,
                    track_cells=track_cells,
                    max_added_verts=budget_rem,
                )
                if ch:
                    added = max(0, nv - ov)
                    stats["subdivided_gmts"] += 1
                    stats["subdivided_verts_added"] += added
                    if budget_rem is not None:
                        budget_rem = max(0, budget_rem - added)

    # Step 2: Load all receiver vertices and project to sun-space (u, v, d).
    rec_records = []
    ru_list = []
    rv_list = []
    rd_list = []
    rfacing_list = []
    rext_only_list = []
    rgid_list = []

    gmt_id_map = {}
    next_gid = 0
    total_verts = 0
    up_fallback = np.array([0.0, 1.0, 0.0], dtype=np.float32)
    for row in receiver_rows:
        gp = os.path.join(gmt_dir, row["gmt"])
        parsed = _parse_rf1_gmt(gp)
        if not parsed or not parsed["meshes"]:
            continue
        low = row["gmt"].lower()
        gid = gmt_id_map.get(low)
        if gid is None:
            gid = next_gid
            gmt_id_map[low] = gid
            next_gid += 1
        ext_only = _is_external_only_receiver(row.get("_meta"), row, is_tree_fn)
        mesh_slices = []
        for m in parsed["meshes"]:
            pos = m["pos"]
            norm = m["norm"]
            nv = len(pos)
            u = pos @ u_axis
            v = pos @ v_axis
            d = pos @ s_axis
            finite = np.all(np.isfinite(norm), axis=1)
            safe_raw = np.where(finite[:, None], norm, np.float32(0.0))
            nlen = np.linalg.norm(safe_raw, axis=1)
            valid_n = finite & (nlen > 1e-6)
            safe_norm = np.where(
                valid_n[:, None],
                safe_raw / np.maximum(nlen[:, None], np.float32(1e-6)),
                up_fallback,
            )
            ndotl = safe_norm @ s_axis
            # On solid opaque surfaces (guardrails, walls, barriers, buildings),
            # AMS1's real-time directional light already drops to 0 (ambient-only)
            # whenever ndotl <= 0, so baked shadows fade out via ``facing`` to
            # avoid double-darkening already-shaded back-facing sides.
            facing = np.clip(ndotl / np.float32(0.20), np.float32(0.0), np.float32(1.0)).astype(np.float32)
            start = total_verts
            total_verts += nv
            ru_list.append(u)
            rv_list.append(v)
            rd_list.append(d)
            rfacing_list.append(facing)
            rext_only_list.append(np.full(nv, ext_only, dtype=bool))
            rgid_list.append(np.full(nv, gid, dtype=np.int32))
            mesh_slices.append((m["voff"], nv, start, total_verts))
        rec_records.append((gp, mesh_slices))

    if total_verts == 0:
        return stats

    stats["receivers"] = len(rec_records)
    stats["verts_total"] = total_verts

    ru = np.concatenate(ru_list)
    rv = np.concatenate(rv_list)
    rd = np.concatenate(rd_list)
    rfacing = np.concatenate(rfacing_list)
    rext_only = np.concatenate(rext_only_list)
    rgid = np.concatenate(rgid_list)

    inv_cell = 1.0 / GRID_CELL_SIZE
    rcu = np.floor(ru * inv_cell).astype(np.int64)
    rcv = np.floor(rv * inv_cell).astype(np.int64)
    rkeys = (rcu << 32) ^ (rcv & 0xFFFFFFFF)
    order = np.argsort(rkeys)
    skeys = rkeys[order]
    ukeys, starts, counts = np.unique(skeys, return_index=True, return_counts=True)

    ru_s = ru[order]
    rv_s = rv[order]
    rd_s = rd[order]
    rfacing_s = rfacing[order]
    rext_only_s = rext_only[order]
    rgid_s = rgid[order]

    cell_info = {}
    for k, s, c in zip(ukeys, starts, counts):
        e = int(s + c)
        si = int(s)
        cell_info[int(k)] = (si, e, float(np.min(rd_s[si:e])))

    n_taps = len(SOFT_TAPS)
    occ_other = np.zeros((n_taps, total_verts), dtype=bool)
    occ_self = np.zeros((n_taps, total_verts), dtype=bool)
    tap_du = np.array([t[0] for t in SOFT_TAPS], dtype=np.float32)
    tap_dv = np.array([t[1] for t in SOFT_TAPS], dtype=np.float32)

    alpha_cache = {}
    maps_lookup = {}
    if os.path.isdir(maps_dir):
        for fn in os.listdir(maps_dir):
            maps_lookup[fn.lower()] = os.path.join(maps_dir, fn)

    def _get_alpha_map(dds_low):
        if not dds_low:
            return None
        if dds_low in alpha_cache:
            return alpha_cache[dds_low]
        p = maps_lookup.get(dds_low)
        amap = load_dds_alpha(p) if p else None
        alpha_cache[dds_low] = amap
        if amap is not None:
            stats["alpha_textures"] += 1
        return amap

    # Step 3: Raycast all caster meshes against occupied sun-space receiver cells.
    pad = SOFT_TAP_RADIUS + 0.05
    casters_used = 0
    for row in caster_rows:
        gp = os.path.join(gmt_dir, row["gmt"])
        parsed = _parse_rf1_gmt(gp)
        if not parsed or not parsed["meshes"]:
            continue
        casters_used += 1
        low = row["gmt"].lower()
        cgid = gmt_id_map.get(low, -1)
        meta = row.get("_meta") or {}
        is_at = bool(meta.get("alpha_test"))
        is_shadow_only = bool(meta.get("shadow_only") or row.get("shadow_only"))
        rf2_mat = meta.get("rf2_material") or ""
        if is_at:
            if is_shadow_only:
                if rf2_mat in shadow_cutouts_map:
                    alpha_ref = int(shadow_cutouts_map[rf2_mat])
                else:
                    raw_aref = float((meta.get("props") or {}).get("ksAlphaRef", 0.0) or 0.0)
                    alpha_ref = (
                        max(1, min(255, int(math.ceil(raw_aref * 255.0))))
                        if raw_aref > 0.0
                        else 1
                    )
            else:
                alpha_ref = int(cutouts_map.get(rf2_mat, 128))
        else:
            alpha_ref = 0

        for m in parsed["meshes"]:
            pos = m["pos"]
            tris = m["tris"]
            if len(tris) == 0:
                continue
            cu_v = pos @ u_axis
            cv_v = pos @ v_axis
            cd_v = pos @ s_axis

            m_cu0 = int(math.floor((float(np.min(cu_v)) - pad) * inv_cell))
            m_cu1 = int(math.floor((float(np.max(cu_v)) + pad) * inv_cell))
            m_cv0 = int(math.floor((float(np.min(cv_v)) - pad) * inv_cell))
            m_cv1 = int(math.floor((float(np.max(cv_v)) + pad) * inv_cell))

            hit_cells = []
            for cx in range(m_cu0, m_cu1 + 1):
                cx_sh = cx << 32
                for cy in range(m_cv0, m_cv1 + 1):
                    info = cell_info.get(cx_sh ^ (cy & 0xFFFFFFFF))
                    if info is not None:
                        hit_cells.append((cx, cy, info[0], info[1], info[2]))
            if not hit_cells:
                continue

            i0, i1, i2 = tris[:, 0], tris[:, 1], tris[:, 2]
            u0, u1, u2 = cu_v[i0], cu_v[i1], cu_v[i2]
            v0, v1, v2 = cv_v[i0], cv_v[i1], cv_v[i2]
            d0, d1, d2 = cd_v[i0], cd_v[i1], cd_v[i2]

            e0u = u1 - u0
            e0v = v1 - v0
            e1u = u2 - u0
            e1v = v2 - v0
            det = e0u * e1v - e0v * e1u
            valid = np.abs(det) > 1e-6
            if not np.any(valid):
                continue

            u0, v0, d0 = u0[valid], v0[valid], d0[valid]
            u1, v1, d1 = u1[valid], v1[valid], d1[valid]
            u2, v2, d2 = u2[valid], v2[valid], d2[valid]
            e0u, e0v = e0u[valid], e0v[valid]
            e1u, e1v = e1u[valid], e1v[valid]
            inv_det = (1.0 / det[valid]).astype(np.float32)
            dd1 = d1 - d0
            dd2 = d2 - d0

            t_umin = np.minimum(np.minimum(u0, u1), u2) - pad
            t_umax = np.maximum(np.maximum(u0, u1), u2) + pad
            t_vmin = np.minimum(np.minimum(v0, v1), v2) - pad
            t_vmax = np.maximum(np.maximum(v0, v1), v2) + pad
            t_dmax = np.maximum(np.maximum(d0, d1), d2)

            t_cu0 = np.floor(t_umin * inv_cell).astype(np.int64)
            t_cu1 = np.floor(t_umax * inv_cell).astype(np.int64)
            t_cv0 = np.floor(t_vmin * inv_cell).astype(np.int64)
            t_cv1 = np.floor(t_vmax * inv_cell).astype(np.int64)

            alpha_dds = m["diffuse_dds"]
            if is_at and is_shadow_only and "multimap" in (meta.get("shader") or "").lower():
                raw_nm = (meta.get("textures") or {}).get("txNormal")
                if raw_nm and not raw_nm.lower().startswith("null"):
                    nm_disk = (meta.get("_files") or {}).get(raw_nm, raw_nm)
                    if nm_disk.lower() in maps_lookup:
                        alpha_dds = nm_disk.lower()
            amap = _get_alpha_map(alpha_dds) if is_at else None
            if amap is not None:
                uv0_arr = m["uv0"]
                tu0 = uv0_arr[i0[valid], 0]
                tv0 = uv0_arr[i0[valid], 1]
                dtu1 = uv0_arr[i1[valid], 0] - tu0
                dtv1 = uv0_arr[i1[valid], 1] - tv0
                dtu2 = uv0_arr[i2[valid], 0] - tu0
                dtv2 = uv0_arr[i2[valid], 1] - tv0
                ah, aw = amap.shape

            for cx, cy, p_start, p_end, c_min_d in hit_cells:
                is_self = rgid_s[p_start:p_end] == cgid
                ext_cell = rext_only_s[p_start:p_end]
                sunlit_solid = (~ext_cell) & (rfacing_s[p_start:p_end] > np.float32(0.0))
                can_other_t0 = (~is_self) & (ext_cell | sunlit_solid)
                can_other_tN = (~is_self) & sunlit_solid
                can_self_base = is_self & sunlit_solid
                if not (np.any(can_other_t0) or np.any(can_self_base)):
                    continue

                t_sel = np.nonzero(
                    (t_cu0 <= cx) & (t_cu1 >= cx)
                    & (t_cv0 <= cy) & (t_cv1 >= cy)
                    & (t_dmax > c_min_d + OTHER_MESH_BIAS)
                )[0]
                if len(t_sel) == 0:
                    continue

                p_ru = ru_s[p_start:p_end]
                p_rv = rv_s[p_start:p_end]
                p_rd = rd_s[p_start:p_end]
                p_bias = np.where(
                    is_self, np.float32(SAME_MESH_BIAS), np.float32(OTHER_MESH_BIAS)
                )

                nt = len(t_sel)
                np_cell = p_end - p_start
                t_step = max(1, PAIR_CHUNK_BUDGET // max(1, np_cell))

                for ti0 in range(0, nt, t_step):
                    ts = t_sel[ti0:ti0 + t_step]
                    su0 = u0[ts][:, None]
                    sv0 = v0[ts][:, None]
                    sd0 = d0[ts][:, None]
                    se0u = e0u[ts][:, None]
                    se0v = e0v[ts][:, None]
                    se1u = e1u[ts][:, None]
                    se1v = e1v[ts][:, None]
                    sinv = inv_det[ts][:, None]
                    sdd1 = dd1[ts][:, None]
                    sdd2 = dd2[ts][:, None]

                    for tap_i in range(n_taps):
                        oo = occ_other[tap_i, p_start:p_end]
                        os_ = occ_self[tap_i, p_start:p_end]
                        can_o = can_other_t0 if tap_i == 0 else can_other_tN
                        active = (can_o & (~oo)) | (can_self_base & (~oo) & (~os_))
                        if not np.any(active):
                            continue
                        a_idx = np.nonzero(active)[0]
                        pu = (p_ru[a_idx] + tap_du[tap_i])[None, :] - su0
                        pv = (p_rv[a_idx] + tap_dv[tap_i])[None, :] - sv0
                        w1 = (pu * se1v - pv * se1u) * sinv
                        w2 = (se0u * pv - se0v * pu) * sinv
                        inside = (w1 >= -1e-4) & (w2 >= -1e-4) & (w1 + w2 <= 1.0001)
                        if not np.any(inside):
                            continue
                        dhit = sd0 + w1 * sdd1 + w2 * sdd2
                        hit = inside & (dhit > (p_rd[a_idx] + p_bias[a_idx])[None, :])
                        if not np.any(hit):
                            continue
                        if amap is not None:
                            hi_t, hi_p = np.nonzero(hit)
                            gt_idx = ts[hi_t]
                            bw1 = w1[hi_t, hi_p]
                            bw2 = w2[hi_t, hi_p]
                            su = tu0[gt_idx] + bw1 * dtu1[gt_idx] + bw2 * dtu2[gt_idx]
                            sv = tv0[gt_idx] + bw1 * dtv1[gt_idx] + bw2 * dtv2[gt_idx]
                            px = np.floor((su % 1.0) * aw).astype(np.int32) % aw
                            py = np.floor((sv % 1.0) * ah).astype(np.int32) % ah
                            opaque = amap[py, px] >= alpha_ref
                            if not np.any(opaque):
                                continue
                            occ_local = a_idx[np.unique(hi_p[opaque])]
                        else:
                            occ_local = a_idx[np.any(hit, axis=0)]
                        is_s_hit = is_self[occ_local]
                        other_hits = occ_local[~is_s_hit]
                        self_hits = occ_local[is_s_hit]
                        if len(other_hits):
                            occ_other[tap_i, p_start + other_hits] = True
                        if len(self_hits):
                            occ_self[tap_i, p_start + self_hits] = True

    stats["casters"] = casters_used

    eff_occ_s = np.zeros(total_verts, dtype=np.float32)
    for tap_i in range(n_taps):
        eff_occ_s += np.where(
            occ_other[tap_i] | occ_self[tap_i],
            rfacing_s,
            np.float32(0.0),
        )
    eff_occ_s *= np.float32(1.0 / n_taps)
    eff_occ_s = np.where(
        rext_only_s,
        occ_other[0].astype(np.float32),
        eff_occ_s,
    )

    eff_occ = np.empty(total_verts, dtype=np.float32)
    eff_occ[order] = eff_occ_s

    shade = np.float32(1.0) - np.float32(shadow_darkness) * eff_occ
    shadowed_mask = shade < np.float32(0.995)
    stats["verts_shadowed"] = int(np.sum(shadowed_mask))

    # Step 4: Write darkened TVertex.dcolor RGB (preserving alpha) back to receiver GMTs.
    for gp, mesh_slices in rec_records:
        needs_write = any(
            bool(np.any(shadowed_mask[s:e])) for _voff, _nv, s, e in mesh_slices
        )
        if not needs_write:
            continue
        with open(gp, "rb") as f:
            buf = bytearray(f.read())
        for voff, nv, s, e in mesh_slices:
            if not np.any(shadowed_mask[s:e]):
                continue
            sh = shade[s:e][:, None]
            view = np.frombuffer(
                buf, dtype=np.uint8, offset=voff, count=nv * gmt_rf1.RF1_VERTEX_SIZE
            ).reshape(nv, gmt_rf1.RF1_VERTEX_SIZE)
            rgb = view[:, 24:27].astype(np.float32) * sh
            view[:, 24:27] = np.clip(np.rint(rgb), 0, 255).astype(np.uint8)
        with open(gp, "wb") as f:
            f.write(buf)

    return stats
