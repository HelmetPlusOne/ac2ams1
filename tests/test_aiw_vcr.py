"""Tests for AMS1 AIW enhancements and AMS1 .Vcr replay -> .AIW generation."""
import gzip
import io
import math
import os
import struct
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import ac2ams1
import ams_crypt
import gmt_rf1
import make_aiw
import vcr_aiw


class Ams1AiwAndVcrTests(unittest.TestCase):
    def test_ac_fast_lane_borders_preservation_and_narrow_hairpin(self):
        # 1. validate_ac_borders sanitizes isolated raycast blowouts and rejects zeros
        n = 60
        sL = [5.0] * n
        sR = [5.0] * n
        sL[15] = 450.0  # blowout spike
        cL, cR = make_aiw.validate_ac_borders(sL, sR, closed=True)
        self.assertIsNotNone(cL)
        self.assertLess(max(cL), 10.0)
        self.assertEqual(make_aiw.validate_ac_borders([0.0] * n, [0.0] * n), (None, None))

        # 2. Oval with wide +18m pit apron on top straight: AC borders keep centerline straight
        #    and preserve AC's racing line in dry_lat.
        pts = []
        side_l, side_r = [], []
        for k in range(30):
            x = -60.0 + k * 4.0
            pts.append((x, 0.0, 50.0))
            side_l.append(5.0)
            side_r.append(5.0)
        for k in range(1, 20):
            a = 0.5 * math.pi - math.pi * k / 20.0
            pts.append((60.0 + 50.0 * math.cos(a), 0.0, 50.0 * math.sin(a)))
            side_l.append(9.0)
            side_r.append(1.0)
        for k in range(30):
            x = 60.0 - k * 4.0
            pts.append((x, 0.0, -50.0))
            side_l.append(5.0)
            side_r.append(5.0)
        for k in range(1, 20):
            a = -0.5 * math.pi - math.pi * k / 20.0
            pts.append((-60.0 + 50.0 * math.cos(a), 0.0, 50.0 * math.sin(a)))
            side_l.append(9.0)
            side_r.append(1.0)

        class _AlwaysRoad:
            def heights(self, x, z):
                return [0.0]
            def below(self, x, y, z, reach=3.0):
                return 0.0
            def nearest(self, x, y, z, max_dy=2.0):
                return 0.0

        class _FarWalls:
            def raycast(self, ox, oy, oz, dx, dz, max_dist=30.0, **kw):
                return max_dist

        wps, meta, _tlen, is_open, _gw = make_aiw.build_track_waypoints(
            pts, _AlwaysRoad(), _AlwaysRoad(), _FarWalls(),
            narrow=False,
            ac_fast_data={"pts": pts, "side_l": side_l, "side_r": side_r},
        )
        self.assertFalse(is_open)
        drys = [m["dry_lat"] for m in meta]
        self.assertGreater(max(drys), 3.0)
        self.assertGreater(max(m["galpha"] for m in meta), 0.1)
        self.assertGreater(max(abs(m["wet_lat"] - m["dry_lat"]) for m in meta), 0.3)
        drv_pts = [
            (wps[i][0] + meta[i]["perp"][0] * meta[i]["dry_lat"],
             wps[i][1],
             wps[i][2] + meta[i]["perp"][2] * meta[i]["dry_lat"])
            for i in range(len(wps))
        ]
        lt = make_aiw.estimate_lap_time(drv_pts, closed=True, narrow=False)
        self.assertGreater(lt, 10.0)
        self.assertLess(lt, 22.0)

        # 3. Narrow zero-runoff cliff hairpin slows down cleanly
        hp_pts = [(float(k * 2.5), 0.0, 8.0) for k in range(12)]
        for k in range(1, 13):
            ang = 0.5 * math.pi - math.pi * k / 12.0
            hp_pts.append((30.0 + 8.0 * math.cos(ang), 0.0, 8.0 * math.sin(ang)))
        for k in range(1, 13):
            hp_pts.append((30.0 - float(k * 2.5), 0.0, -8.0))
        n_hp = len(hp_pts)
        evs_nar = make_aiw.compute_corner_speed_mult(
            hp_pts, [3.2] * n_hp, [3.2] * n_hp, [0.0] * n_hp,
            closed=False, narrow=True, road_l=[3.1] * n_hp, road_r=[3.1] * n_hp,
        )
        self.assertLess(min(evs_nar), 0.85)

    def test_roadside_pole_spikes_and_wide_hairpin_do_not_zigzag_or_force_narrow(self):
        class _StraightWideRoad:
            def __init__(self, half_w=7.5):
                self.hw = half_w
            def heights(self, x, z):
                return [0.0] if (-20.0 <= x <= 220.0 and abs(z) <= self.hw) else []
            def below(self, x, y, z, reach=3.0):
                return 0.0 if self.heights(x, z) else None
            def nearest(self, x, y, z, max_dy=2.0):
                return 0.0 if self.heights(x, z) else None

        class _SpikyPoleWalls:
            def raycast(self, ox, oy, oz, dx, dz, max_dist=20.0, **kw):
                if dz > 0.5 and any(abs(ox - px) < 1.5 for px in (40.0, 70.0, 100.0)):
                    return max(0.5, 4.0 - oz)
                return max_dist

        guide = [(float(x), 0.0, 0.0) for x in range(0, 180, 3)]
        road = _StraightWideRoad(half_w=7.5)
        wps, meta, _tlen, _is_open, _gw = make_aiw.build_track_waypoints(
            guide, road, road, _SpikyPoleWalls(), spacing=2.5, narrow=True,
        )
        max_ang = 0.0
        for i in range(5, len(wps) - 255):
            if meta[i].get("is_return"):
                continue
            p0, p1, p2 = wps[i - 1], wps[i], wps[i + 1]
            v1x, v1z = p1[0] - p0[0], p1[2] - p0[2]
            v2x, v2z = p2[0] - p1[0], p2[2] - p1[2]
            l1, l2 = math.hypot(v1x, v1z), math.hypot(v2x, v2z)
            if l1 > 0.2 and l2 > 0.2:
                ang = math.degrees(math.acos(max(-1.0, min(1.0, (v1x * v2x + v1z * v2z) / (l1 * l2)))))
                max_ang = max(max_ang, ang)
        self.assertLess(max_ang, 4.0)

        wide_with_hairpin = [(float(k * 4.5), 0.0, 0.0) for k in range(30)]
        cx, cz = 30 * 4.5, 7.0
        for k in range(1, 7):
            a = -0.5 * math.pi + math.pi * k / 6.0
            wide_with_hairpin.append((cx + 7.0 * math.cos(a), 0.0, cz + 7.0 * math.sin(a)))
        for k in range(1, 30):
            wide_with_hairpin.append((cx - float(k * 4.5), 0.0, 14.0))

        class _AlwaysWideRoad:
            def heights(self, x, z):
                return [0.0]
            def below(self, x, y, z, reach=3.0):
                return 0.0
            def nearest(self, x, y, z, max_dy=2.0):
                return 0.0

        info = make_aiw.analyze_track_narrowness(wide_with_hairpin, _AlwaysWideRoad())
        self.assertFalse(info["is_narrow"])

    def test_ams1_vcr_drag_and_drop_generates_aiw_and_errors_when_track_missing(self):
        def _make_ams1_vcr_bytes(scn_name, aiw_name, frames):
            buf = bytearray()
            buf.extend(b"//[[gMb1.002f (c)2007    ]] [[        $   ]]\n")
            buf.extend(b"RAMS")
            buf.extend(struct.pack("<f", 2.01))
            srs = b"REIZA99.srs"
            buf.extend(struct.pack("<I", len(srs)) + srs + b"\x00" * 5)
            sb = scn_name.encode("ascii")
            buf.extend(struct.pack("<I", len(sb)) + sb)
            ab = aiw_name.encode("ascii")
            buf.extend(struct.pack("<I", len(ab)) + ab + b"\x00\x0a\x1c\x02")
            cars = [
                (0, b"Alex", b"", b"TEST_CAR.VEH", b"TEST_CAR.dds"),
                (1, b"AI Driver", b"", b"TEST_CAR.VEH", b"TEST_CAR.dds"),
            ]
            buf.extend(struct.pack("<I", len(cars)))
            for slot, d1, d2, vf, df in cars:
                buf.append(slot)
                buf.append(len(d1))
                buf.extend(d1)
                buf.append(len(d2))
                buf.extend(d2)
                buf.extend(vf + b"\x00" * (32 - len(vf)))
                buf.extend(df + b"\x00" * (32 - len(df)))
                buf.extend(b"\x00" * 20)
            total_ev = sum(len(evs) for _t, evs in frames)
            t0 = frames[0][0] if frames else 0.0
            t1 = frames[-1][0] if frames else 0.0
            buf.extend(b"\x00" * 12)
            buf.extend(struct.pack("<IIffff", len(frames), total_ev, -10.0, t0, t1, t1 - t0))
            for t, evs in frames:
                buf.extend(struct.pack("<fH", t, len(evs)))
                for slot, x, y, z in evs:
                    rec = bytearray(57)
                    rec[0] = slot
                    rec[1] = 52
                    rec[2] = 0x14
                    rec[3] = 0x05
                    rec[4] = 0x00
                    struct.pack_into("<6f", rec, 33, x, y, z, 0.0, 0.1, 0.0)
                    buf.extend(rec)
            return gzip.compress(bytes(buf))

        with tempfile.TemporaryDirectory() as tmp:
            ams_root = os.path.join(tmp, "Automobilista")
            replay_dir = os.path.join(ams_root, "ReplayFridge", "Replays")
            track_dir = os.path.join(ams_root, "GameData", "Locations", "test_oval")
            gmt_dir = os.path.join(track_dir, "gmt")
            os.makedirs(replay_dir, exist_ok=True)
            os.makedirs(gmt_dir, exist_ok=True)

            # Build circular road ring (R=80m, 12m wide) as rF1/AMS1 GMT
            n_seg = 96
            verts, vnorms, uvs, tris = [], [], [], []
            for i in range(n_seg):
                ang = 2.0 * math.pi * i / n_seg
                ca, sa = math.cos(ang), math.sin(ang)
                for r in (74.0, 86.0):
                    verts.append((r * ca, 0.0, r * sa))
                    vnorms.append((0.0, 1.0, 0.0))
                    uvs.append((0.0, 0.0))
            for i in range(n_seg):
                j = (i + 1) % n_seg
                a0, a1, b0, b1 = 2 * i, 2 * i + 1, 2 * j, 2 * j + 1
                tris.append((a0, b0, b1))
                tris.append((a0, b1, a1))
            with open(os.path.join(gmt_dir, "01ROAD.gmt"), "wb") as f:
                f.write(gmt_rf1.make_mesh_rf1_gmt("01ROAD", verts, vnorms, uvs, tris, texture="_invisible.dds"))
            with open(os.path.join(gmt_dir, "xfinish.gmt"), "wb") as f:
                f.write(gmt_rf1.make_quad_rf1_gmt(
                    "xfinish",
                    [(74.0, 0.0, 0.0), (86.0, 0.0, 0.0), (86.0, 4.0, 0.0), (74.0, 4.0, 0.0)],
                ))
            with open(os.path.join(track_dir, "test_oval.SCN"), "w", encoding="ascii") as f:
                f.write(
                    "CUBEASF\n"
                    "SearchPath=GameData\\Locations\\test_oval\\gmt\n"
                    "Instance=01ROAD { MeshFile=01ROAD.gmt CollTarget=True HATTarget=True }\n"
                    "Instance=xfinish { MeshFile=xfinish.gmt CollTarget=False HATTarget=False }\n"
                )

            frames = []
            for k in range(240):
                t = k * 0.2
                ang = 2.0 * math.pi * (k / 90.0) - 0.1
                frames.append((t, [
                    (0, 80.0 * math.cos(ang), 0.31, 80.0 * math.sin(ang)),
                    (1, 79.0 * math.cos(ang - 0.12), 0.31, 79.0 * math.sin(ang - 0.12)),
                ]))

            vcr_path = os.path.join(replay_dir, "my_oval_run.Vcr")
            with open(vcr_path, "wb") as f:
                f.write(_make_ams1_vcr_bytes("test_oval.SCN", "test_oval.AIW", frames))

            out_buf, err_buf = io.StringIO(), io.StringIO()
            with redirect_stdout(out_buf), redirect_stderr(err_buf):
                rc = ac2ams1.main([vcr_path])
            self.assertEqual(rc, 0, msg=err_buf.getvalue())
            stdout = out_buf.getvalue()
            self.assertIn("VCR Replay Summary", stdout)
            self.assertIn("test_oval.SCN", stdout)
            self.assertIn("2 complete lap(s)", stdout)
            self.assertIn("How to Install", stdout)
            self.assertIn(os.path.join(track_dir, "test_oval.AIW"), stdout)

            expected_aiw = os.path.join(replay_dir, "my_oval_run.AIW")
            self.assertTrue(os.path.isfile(expected_aiw))
            with open(expected_aiw, "r", encoding="utf-8") as f:
                aiw_txt = f.read()
            self.assertIn("startinggrid=36", aiw_txt)
            self.assertIn("[ALTGRID]", aiw_txt)
            self.assertIn("[AUX]", aiw_txt)
            self.assertIn("wp_normal=(", aiw_txt)
            self.assertIn("wp_test_speed=(", aiw_txt)
            self.assertIn("AIBrakingStiffness=(1.0000,1.0000,0.9000)", aiw_txt)
            self.assertIn("WorstAdjust=(0.8400)", aiw_txt)
            self.assertIn("MidAdjust=(1.0500)", aiw_txt)
            self.assertIn("BestAdjust=(1.2000)", aiw_txt)
            self.assertIn("AISpec=(0.0000,0.0000,1.0000,0.0000)", aiw_txt)

            # Missing track returns non-zero error
            bad_vcr = os.path.join(replay_dir, "missing_track.Vcr")
            with open(bad_vcr, "wb") as f:
                f.write(_make_ams1_vcr_bytes("nonexistent_ams1_xyz.SCN", "nonexistent.AIW", frames))
            out2, err2 = io.StringIO(), io.StringIO()
            with redirect_stdout(out2), redirect_stderr(err2):
                rc2 = ac2ams1.main([bad_vcr])
            self.assertNotEqual(rc2, 0)
            self.assertIn("nonexistent_ams1_xyz.SCN", err2.getvalue())

    def test_vcr_aiw_decrypts_ams1_gmts_and_ignores_subms_timestamp_jitter(self):
        # 1. Sub-millisecond timestamp jitter with small spatial step must not
        #    trigger a false teleport break; real spatial teleports still break.
        pts = []
        t = 0.0
        n_lap = 180
        for k in range(n_lap * 2 + 10):
            ang = 2.0 * math.pi * (k / float(n_lap))
            pts.append((t, 80.0 * math.cos(ang), 0.31, 80.0 * math.sin(ang)))
            # Inject sub-millisecond dt jitter every 10th frame (~0.0002s)
            t += 0.0002 if (k % 10 == 5) else 0.1
        laps, active = vcr_aiw._detect_laps_for_slot(pts, xfinish_pos=(80.0, 0.0, 0.0))
        self.assertEqual(len(laps), 2)
        self.assertIsNotNone(active)

        # Genuine teleport (>20m in 0.02s) still ends the trajectory before lap 2
        pts_tele = list(pts[:n_lap + 5])
        t_last = pts_tele[-1][0]
        pts_tele.append((t_last + 0.02, -80.0, 0.31, 0.0))
        pts_tele.extend(pts[n_lap + 6:])
        laps_tele, _ = vcr_aiw._detect_laps_for_slot(pts_tele, xfinish_pos=(80.0, 0.0, 0.0))
        self.assertEqual(len(laps_tele), 1)

        # 2. Encrypted AMS1 GMTs are decrypted into a temporary directory without
        #    modifying the installed track files on disk.
        def _fake_decrypt_file(src, dst):
            with open(src, "rb") as f:
                raw = f.read()
            self.assertEqual(
                struct.unpack("<Q", raw[:8])[0] ^ struct.unpack("<Q", raw[8:16])[0],
                ams_crypt.AMS_SIGNATURE,
            )
            with open(dst, "wb") as f:
                f.write(raw[16:])

        fake_tools = types.SimpleNamespace(
            encrypt_file=lambda *_a, **_kw: None,
            decrypt_file=_fake_decrypt_file,
        )

        with tempfile.TemporaryDirectory() as tmp:
            ams_root = os.path.join(tmp, "Automobilista")
            track_dir = os.path.join(ams_root, "GameData", "Locations", "enc_oval")
            gmt_dir = os.path.join(track_dir, "gmt")
            os.makedirs(gmt_dir, exist_ok=True)

            n_seg = 48
            verts, vnorms, uvs, tris = [], [], [], []
            for i in range(n_seg):
                ang = 2.0 * math.pi * i / n_seg
                ca, sa = math.cos(ang), math.sin(ang)
                for r in (74.0, 86.0):
                    verts.append((r * ca, 0.0, r * sa))
                    vnorms.append((0.0, 1.0, 0.0))
                    uvs.append((0.0, 0.0))
            for i in range(n_seg):
                j = (i + 1) % n_seg
                a0, a1, b0, b1 = 2 * i, 2 * i + 1, 2 * j, 2 * j + 1
                tris.append((a0, b0, b1))
                tris.append((a0, b1, a1))

            hdr = struct.pack("<QQ", ams_crypt.AMS_SIGNATURE ^ ams_crypt.AMS_KEY, ams_crypt.AMS_KEY)
            road_gmt = os.path.join(gmt_dir, "01ROAD.gmt")
            xfin_gmt = os.path.join(gmt_dir, "xfinish.gmt")
            road_raw = hdr + gmt_rf1.make_mesh_rf1_gmt("01ROAD", verts, vnorms, uvs, tris, texture="_invisible.dds")
            xfin_raw = hdr + gmt_rf1.make_quad_rf1_gmt(
                "xfinish",
                [(74.0, 0.0, 0.0), (86.0, 0.0, 0.0), (86.0, 4.0, 0.0), (74.0, 4.0, 0.0)],
            )
            with open(road_gmt, "wb") as f:
                f.write(road_raw)
            with open(xfin_gmt, "wb") as f:
                f.write(xfin_raw)
            scn_path = os.path.join(track_dir, "enc_oval.SCN")
            with open(scn_path, "w", encoding="ascii") as f:
                f.write(
                    "CUBEASF\n"
                    "SearchPath=GameData\\Locations\\enc_oval\\gmt\n"
                    "Instance=01ROAD { MeshFile=01ROAD.gmt CollTarget=True HATTarget=True }\n"
                    "Instance=xfinish { MeshFile=xfinish.gmt CollTarget=False HATTarget=False }\n"
                )

            with mock.patch.object(ams_crypt, "_library", return_value=fake_tools):
                road_tris, solid_tris, gates, road_cnt, solid_cnt = vcr_aiw.load_ams1_track_geometry(
                    scn_path, ams_root
                )
            self.assertEqual(road_cnt, 1)
            self.assertEqual(solid_cnt, 1)
            self.assertGreater(len(road_tris.data), 0)
            self.assertGreater(len(solid_tris.data), 0)
            self.assertIn("xfinish", gates)
            self.assertAlmostEqual(gates["xfinish"][0], 80.0, places=3)
            # Original installed GMTs remain encrypted and unmodified.
            self.assertTrue(ams_crypt.is_encrypted(road_gmt))
            self.assertTrue(ams_crypt.is_encrypted(xfin_gmt))


if __name__ == "__main__":
    unittest.main()
