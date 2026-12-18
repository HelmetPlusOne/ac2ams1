"""Unit tests for point-to-point track slicing (track_slice.py & pipeline hooks)."""
import os
import struct
import tempfile
import unittest

import numpy as np

import finalize_track
import gmt_rf1
import make_aiw
import track_slice
from fix_textures import expected_dds_bytes


class TrackSliceTests(unittest.TestCase):
    def _make_open_stage(self, length_m=6000.0, step_m=5.0):
        n = int(length_m / step_m) + 1
        s = np.linspace(0.0, length_m, n)
        # Mild S-bends with straight sections around 2000m and 4000m
        x = 60.0 * np.sin(s / 450.0)
        y = 15.0 * np.sin(s / 900.0)
        z = s
        return np.column_stack((x, y, z))

    def test_plan_slices_three_parts_layout_ids_and_display_names(self):
        pts = self._make_open_stage(6000.0, 5.0)
        slices = track_slice.plan_slices(
            pts, num_slices=3, track_name="targa_tas_21_s1_high_plains"
        )
        self.assertEqual(len(slices), 3)
        self.assertAlmostEqual(slices[0]["s_start"], 0.0, places=1)
        self.assertAlmostEqual(slices[-1]["s_end"], slices[-1]["total_track_length_m"], places=1)

        # Contiguous cuts covering the whole route
        self.assertAlmostEqual(slices[0]["s_end"], slices[1]["s_start"], places=2)
        self.assertAlmostEqual(slices[1]["s_end"], slices[2]["s_start"], places=2)

        # AMS1 multi-layout constraints: <=16 chars, shared stem prefix, sorted in part order, no prefix overlap
        ids = [s["layout_id"] for s in slices]
        lows = [s.lower() for s in ids]
        for lid in ids:
            self.assertLessEqual(len(lid), 16)
        self.assertEqual(ids, ["targa_tas_21_p1", "targa_tas_21_p2", "targa_tas_21_p3"])
        self.assertEqual(lows, sorted(lows))
        for i in range(3):
            for j in range(3):
                if i != j:
                    self.assertFalse(lows[j].startswith(lows[i]))
        for s in slices:
            self.assertLessEqual(len(s["display_name"]), 31)
            self.assertTrue(s["display_name"][0].isupper())

        # Zero-padded layout IDs and non-prefix <=31-char display names for >=10 parts
        ids12 = track_slice.assign_slice_layout_ids("LongRoad", 12)
        self.assertEqual(ids12[0], "longroad_p01")
        self.assertEqual(ids12[-1], "longroad_p12")
        self.assertEqual(ids12, sorted(ids12))
        names12 = track_slice.assign_slice_display_names("LongRoad", 12)
        for i in range(12):
            self.assertLessEqual(len(names12[i]), 31)
            for j in range(12):
                if i != j:
                    self.assertFalse(names12[j].lower().startswith(names12[i].lower()))

    def test_plan_slices_closed_circuit_wraps_seam_and_prestart(self):
        # 6.28 km closed circular circuit (r = 1000 m)
        theta = np.linspace(0.0, 2.0 * np.pi, 600, endpoint=False)
        pts = np.column_stack((1000.0 * np.cos(theta), np.zeros_like(theta), 1000.0 * np.sin(theta)))
        slices = track_slice.plan_slices(pts, num_slices=2, track_name="bremgarten")
        self.assertEqual(len(slices), 2)
        self.assertTrue(all(s["is_closed_source"] for s in slices))
        # Part 1 prepends pre-start lead-in behind pts[0] for AC's starting grid
        self.assertGreater(slices[0]["pre_start_m"], 50.0)
        self.assertEqual(slices[1]["pre_start_m"], 0.0)
        # Contiguous race segments covering the full closed lap
        self.assertAlmostEqual(slices[0]["s_start"], 0.0, places=1)
        self.assertAlmostEqual(slices[0]["s_end"], slices[1]["s_start"], places=2)
        self.assertAlmostEqual(slices[1]["s_end"], slices[1]["total_track_length_m"], places=1)
        # Last part's tail_pts_ac wraps past pts[0] along the main straight (~180 m)
        tail_last = np.asarray(slices[1]["tail_pts_ac"], dtype=np.float64)
        tail_len = float(track_slice._cum_arc_length(tail_last)[-1])
        self.assertAlmostEqual(tail_len, 180.0, delta=5.0)
        # Part 1's ai_pts_ac starts behind pts[0] (negative Z on circle starting at +X, going +Z)
        ai_p1 = np.asarray(slices[0]["ai_pts_ac"], dtype=np.float64)
        self.assertLess(ai_p1[0, 2], -50.0)

    def test_estimate_auto_slices_small_and_heavy_tracks(self):
        import json
        pts = self._make_open_stage(8000.0, 5.0)
        with tempfile.TemporaryDirectory() as td:
            # Normal track (~0.9M tris) -> stays unsplit (num_slices == 1)
            mm_small = os.path.join(td, "small.json")
            with open(mm_small, "w", encoding="utf-8") as f:
                json.dump({"meshes": [
                    {"tris": 200_000, "render": True, "physical": True},
                    {"tris": 700_000, "render": True, "physical": False},
                ]}, f)
            info_s = track_slice.estimate_auto_slices(mm_small, pts)
            self.assertEqual(info_s["num_slices"], 1)

            # Heavy open stage (~4.8M tris) -> auto-splits into >=2 parts
            mm_heavy = os.path.join(td, "heavy.json")
            with open(mm_heavy, "w", encoding="utf-8") as f:
                json.dump({"meshes": [
                    {"tris": 1_000_000, "render": True, "physical": True},
                    {"tris": 3_800_000, "render": True, "physical": False},
                    {"tris": 500_000, "render": False, "physical": False},  # ignored
                ]}, f)
            info_h = track_slice.estimate_auto_slices(mm_heavy, pts)
            self.assertFalse(info_h["is_closed"])
            self.assertGreaterEqual(info_h["num_slices"], 2)
            self.assertLessEqual(info_h["est_part_mesh_mb"], track_slice.AUTO_TARGET_MESH_MB_PER_SLICE)
            self.assertLessEqual(info_h["est_part_tris"], track_slice.AUTO_TARGET_TRIS_PER_SLICE)

            # Heavy closed circuit (~4.8M tris) -> auto behaves like 0 (never auto-splits)
            theta = np.linspace(0.0, 2.0 * np.pi, 600, endpoint=False)
            pts_closed = np.column_stack((1000.0 * np.cos(theta), np.zeros_like(theta), 1000.0 * np.sin(theta)))
            info_c = track_slice.estimate_auto_slices(mm_heavy, pts_closed)
            self.assertTrue(info_c["is_closed"])
            self.assertEqual(info_c["num_slices"], 1)

            # Massive open stage (~20M tris, 18 km) -> auto-splits into many safe parts
            pts_long = self._make_open_stage(18000.0, 10.0)
            mm_huge = os.path.join(td, "huge.json")
            with open(mm_huge, "w", encoding="utf-8") as f:
                json.dump({"meshes": [
                    {"tris": 4_000_000, "render": True, "physical": True},
                    {"tris": 16_000_000, "render": True, "physical": False},
                ]}, f)
            info_u = track_slice.estimate_auto_slices(mm_huge, pts_long)
            self.assertGreaterEqual(info_u["num_slices"], 8)
            self.assertLessEqual(info_u["est_part_mesh_mb"], track_slice.AUTO_TARGET_MESH_MB_PER_SLICE)

    def test_clip_mesh_to_corridor_filters_and_compacts(self):
        corr_pts = np.array([[0.0, 0.0, float(z)] for z in range(0, 1001, 20)])
        corridor = track_slice.prepare_corridor(corr_pts, lat_radius=100.0)

        # Tri 0: inside (z=200, x=0..10)
        # Tri 1: far away (z=2500, x=0..10) -> should be dropped
        # Tri 2: oversized slab centered at (0, 500) with verts at +/-150m -> centroid inside, kept
        verts = [
            (0.0, 0.0, 200.0), (10.0, 0.0, 200.0), (5.0, 0.0, 210.0),
            (0.0, 0.0, 2500.0), (10.0, 0.0, 2500.0), (5.0, 0.0, 2510.0),
            (-150.0, 0.0, 500.0), (150.0, 0.0, 500.0), (0.0, 0.0, 520.0),
        ]
        uvs = [(float(i) * 0.1, 0.5) for i in range(len(verts))]
        norms = [(0.0, 1.0, 0.0) for _ in verts]
        faces = [(0, 1, 2), (3, 4, 5), (6, 7, 8)]
        ident = np.eye(4)

        nv, nu, nf, nn = track_slice.clip_mesh_to_corridor(
            verts, uvs, faces, norms, ident, corridor, is_backdrop=False
        )
        self.assertEqual(len(nf), 2)
        self.assertEqual(len(nv), 6)
        self.assertEqual(len(nu), 6)
        self.assertEqual(len(nn), 6)
        # Backdrop keeps distant geometry within widened radius
        _, _, nf_bd, _ = track_slice.clip_mesh_to_corridor(
            verts, uvs, faces, norms, ident, corridor, is_backdrop=True
        )
        self.assertEqual(len(nf_bd), 3)

    def test_render_slice_preview_png_writes_valid_png(self):
        pts = self._make_open_stage(3000.0, 10.0)
        with tempfile.TemporaryDirectory() as td:
            out_png = os.path.join(td, "preview.png")
            track_slice.render_slice_preview_png(pts, pts[:100], out_png, size=(256, 192))
            with open(out_png, "rb") as f:
                head = f.read(24)
            self.assertEqual(head[:8], b"\x89PNG\r\n\x1a\n")
            w, h = struct.unpack_from(">II", head, 16)
            self.assertEqual((w, h), (256, 192))

    def test_synthesize_slice_spawns_narrow_and_wide(self):
        class DummyGround:
            def on_road(self, x, z):
                return True
            def height(self, x, z, ref=None):
                return 10.0

        wps = [(0.0, 10.0, float(z), 3.0) for z in range(0, 500, 4)]
        meta_narrow = [{"road_l": 3.0, "road_r": 3.0} for _ in wps]
        starts, pits = make_aiw.synthesize_slice_spawns(wps, meta_narrow, DummyGround(), count=6)
        self.assertEqual(len(starts), 6)
        self.assertEqual(len(pits), 6)
        # P1 (starts[0]) must sit ahead of P6 (starts[-1]) and ahead of all pits
        self.assertGreater(starts[0][0][2], starts[-1][0][2])
        self.assertGreater(starts[-1][0][2], max(p[0][2] for p in pits))

    def test_open_stage_ai_braking_and_end_barrier_pose(self):
        # Straight 400m open stage with 8m wide flat paved road extending to 480m
        tri_buf = make_aiw.TriangleBuffer()
        recs = []
        for z0 in range(-20, 480, 10):
            z1 = z0 + 10
            # Two tris covering x in [-4, 4], z in [z0, z1], y = 0
            recs.append((-4.0, z0, 4.0, z0, 4.0, z1, 0.0, 0.0, 0.0))
            recs.append((-4.0, z0, 4.0, z1, -4.0, z1, 0.0, 0.0, 0.0))
        tri_buf.extend(np.asarray(recs, dtype=np.float64))
        probe = make_aiw.SurfaceProbe(tri_buf, cell=8.0)
        wall_probe = make_aiw.WallProbe(tri_buf, cell=8.0)

        guide = [(0.0, 0.0, float(z)) for z in range(0, 401, 5)]
        tail = [(0.0, 0.0, float(z)) for z in range(400, 476, 5)]
        barrier_out = {}
        wps, wp_meta, _length, is_open, _gw = make_aiw.build_track_waypoints(
            guide, probe, probe, wall_probe, spacing=4.0,
            tail_pts=tail, barrier_offset=50.0, stop_margin=7.0,
            end_barrier_out=barrier_out,
        )
        self.assertTrue(is_open)
        self.assertTrue(barrier_out)
        # Barrier sits ~50m past the 400m finish line
        self.assertAlmostEqual(barrier_out["pos"][2], 450.0, delta=3.0)
        self.assertAlmostEqual(barrier_out["s_barrier"] - barrier_out["s_finish"], 50.0, delta=3.0)

        road_meta = [m for m in wp_meta if not m.get("is_return")]
        ret_meta = [m for m in wp_meta if m.get("is_return")]
        self.assertGreater(len(ret_meta), 2)
        # Normal speed before finish, gradual deceleration after finish down to 0.010
        self.assertGreater(road_meta[len(road_meta) // 2]["ev_mult"], 0.9)
        self.assertLessEqual(road_meta[-1]["ev_mult"], 0.05)
        # Return waypoints all stay at crawl speed and first 2 go straight ahead past finish
        self.assertTrue(all(m["ev_mult"] <= 0.02 for m in ret_meta))
        last_road_z = wps[len(road_meta) - 1][2]
        self.assertGreater(wps[len(road_meta)][2], last_road_z + 5.0)
        self.assertGreater(wps[len(road_meta) + 1][2], wps[len(road_meta)][2] + 5.0)

    def test_stage_end_barrier_builds_valid_rf1_gmts_and_dds(self):
        with tempfile.TemporaryDirectory() as td:
            gmts = os.path.join(td, "gmt")
            maps = os.path.join(td, "maps")
            os.makedirs(gmts)
            os.makedirs(maps)
            bjson = os.path.join(td, "end_barrier.json")
            with open(bjson, "w", encoding="utf-8") as f:
                import json
                json.dump({
                    "pos": [0.0, 10.0, 450.0],
                    "fwd": [0.0, 1.0],
                    "right": [1.0, 0.0],
                    "road_l": 3.0,
                    "road_r": 3.0,
                    "s_finish": 400.0,
                    "s_barrier": 450.0,
                }, f)
            blocks, info = finalize_track.stage_end_barrier(gmts, maps, bjson)
            self.assertEqual(len(blocks), 2)
            self.assertIn("end_barrier_vis.gmt", blocks[0])
            self.assertIn("CollTarget=False HATTarget=False", blocks[0])
            self.assertIn("end_barrier_wall.gmt", blocks[1])
            self.assertIn("Render=False Change=False", blocks[1])
            self.assertIn("CollTarget=True HATTarget=False", blocks[1])

            vis_b = open(os.path.join(gmts, "end_barrier_vis.gmt"), "rb").read()
            wall_b = open(os.path.join(gmts, "end_barrier_wall.gmt"), "rb").read()
            self.assertTrue(gmt_rf1.is_rf1_gmt(vis_b))
            self.assertTrue(gmt_rf1.is_rf1_gmt(wall_b))
            self.assertEqual(gmt_rf1.rf1_gmt_face_count(os.path.join(gmts, "end_barrier_vis.gmt")), 0)
            self.assertEqual(gmt_rf1.rf1_gmt_face_count(os.path.join(gmts, "end_barrier_wall.gmt")), 4)

            dds_path = os.path.join(maps, finalize_track.END_BARRIER_TEXTURE)
            dds = open(dds_path, "rb").read()
            self.assertEqual(dds[:4], b"DDS ")
            h, w = struct.unpack_from("<II", dds, 12)
            mips = struct.unpack_from("<I", dds, 28)[0]
            self.assertEqual(len(dds), expected_dds_bytes(w, h, dds[84:88], mips))

    def test_stage_end_finish_visual_and_last_part_skip(self):
        import json
        with tempfile.TemporaryDirectory() as td:
            gmts = os.path.join(td, "gmt")
            maps = os.path.join(td, "maps")
            os.makedirs(gmts)
            os.makedirs(maps)
            base_spec = {
                "is_open": True,
                "pos": [0.0, 10.0, 520.0],
                "fwd": [0.0, 1.0],
                "right": [1.0, 0.0],
                "road_l": 3.0,
                "road_r": 3.0,
                "s_finish": 400.0,
                "s_barrier": 520.0,
                "finish_pos": [0.0, 10.0, 400.0],
                "finish_fwd": [0.0, 1.0],
                "finish_right": [1.0, 0.0],
                "finish_road_l": 3.0,
                "finish_road_r": 3.0,
                "finish_y_left": 10.0,
                "finish_y_right": 10.0,
                "finish_wp_idx": 100,
                "show_finish_line": True,
            }
            bjson = os.path.join(td, "end_barrier.json")
            with open(bjson, "w", encoding="utf-8") as f:
                json.dump(base_spec, f)
            blocks, info = finalize_track.stage_end_finish(gmts, maps, bjson)
            self.assertEqual(len(blocks), 1)
            self.assertIn("end_finish_vis.gmt", blocks[0])
            self.assertIn("CollTarget=False HATTarget=False", blocks[0])
            self.assertIsNotNone(info)
            vis_b = open(os.path.join(gmts, "end_finish_vis.gmt"), "rb").read()
            self.assertTrue(gmt_rf1.is_rf1_gmt(vis_b))
            self.assertEqual(gmt_rf1.rf1_gmt_face_count(os.path.join(gmts, "end_finish_vis.gmt")), 0)
            # Road-only finish line (no overhead gantry): vertical span must stay flat on road
            corners = struct.unpack_from("<24f", vis_b, 0x00C)
            ys = corners[1::3]
            self.assertLess(max(ys) - min(ys), 0.5)

            dds_path = os.path.join(maps, finalize_track.END_FINISH_TEXTURE)
            dds = open(dds_path, "rb").read()
            self.assertEqual(dds[:4], b"DDS ")
            h, w = struct.unpack_from("<II", dds, 12)
            mips = struct.unpack_from("<I", dds, 28)[0]
            self.assertEqual((w, h), (256, 256))
            self.assertEqual(len(dds), expected_dds_bytes(w, h, dds[84:88], mips))

            # Last part (show_finish_line=False) must NOT emit visual finish line
            base_spec["show_finish_line"] = False
            bjson_last = os.path.join(td, "end_barrier_last.json")
            with open(bjson_last, "w", encoding="utf-8") as f:
                json.dump(base_spec, f)
            blocks_last, info_last = finalize_track.stage_end_finish(gmts, maps, bjson_last)
            self.assertEqual(blocks_last, [])
            self.assertIsNone(info_last)

    def test_open_stage_xfinish_gate_placed_at_end_of_stage(self):
        import json
        with tempfile.TemporaryDirectory() as td:
            gmts = os.path.join(td, "gmt")
            os.makedirs(gmts)
            aiw_path = os.path.join(td, "stage.AIW")
            lines = ["[Waypoint]"]
            for i in range(60):
                z = i * 10.0
                sec = 0 if i < 15 else (1 if i < 30 else 2)
                lines.append("wp_pos=(0.0000,0.0000,%.4f)" % z)
                lines.append("wp_perp=(1.0000,0.0000,0.0000)")
                lines.append("wp_width=(4.000,4.000,4.000,4.000)")
                lines.append("wp_score=(%d,%.3f)" % (sec, z))
                lines.append("wp_branchID=(0)")
            with open(aiw_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            bjson = os.path.join(td, "end_barrier.json")
            with open(bjson, "w", encoding="utf-8") as f:
                json.dump({
                    "finish_wp_idx": 45,
                    "finish_pos": [0.0, 0.0, 450.0],
                    "s_finish": 450.0,
                    "s_barrier": 590.0,
                }, f)

            written = finalize_track.stage_timing_gates(gmts, aiw_path, end_barrier_path=bjson)
            self.assertEqual(written, 3)  # single xfinish, xsector1, xsector2 (no post-finish cascades)
            self.assertEqual(
                sorted(os.listdir(gmts)),
                ["xfinish.gmt", "xsector1.gmt", "xsector2.gmt"],
            )
            raw = open(os.path.join(gmts, "xfinish.gmt"), "rb").read()
            self.assertTrue(gmt_rf1.is_rf1_gmt(raw))
            corners = struct.unpack_from("<24f", raw, 0x00C)
            ys = corners[1::3]
            zs = corners[2::3]
            self.assertGreaterEqual(max(ys) - min(ys), 10.0)
            self.assertAlmostEqual(0.5 * (min(zs) + max(zs)), 450.0, delta=1.0)

    def test_track_split_distance_ini_config_and_validation(self):
        import steam_paths
        with tempfile.TemporaryDirectory() as td:
            cfg_def = steam_paths.load_config(td)
            self.assertEqual(cfg_def["track_split_distance_km"], "auto")
            self.assertEqual(cfg_def["track_split_distance_km_source"], "default")
            self.assertEqual(steam_paths.format_ini_value(cfg_def["track_split_distance_km"]), "auto")
            self.assertEqual(cfg_def["track_split_crop_distance_m"], 400.0)
            self.assertEqual(cfg_def["track_split_crop_distance_m_source"], "default")
            self.assertEqual(steam_paths.format_ini_value(cfg_def["track_split_crop_distance_m"]), "400")

            ini = os.path.join(td, steam_paths.INI_NAME)
            with open(ini, "w", encoding="utf-8") as f:
                f.write("[track]\ntrack_split_distance_km=3.0\ntrack_split_crop_distance_m=250\n")
            cfg_on = steam_paths.load_config(td)
            self.assertAlmostEqual(cfg_on["track_split_distance_km"], 3.0, places=6)
            self.assertEqual(cfg_on["track_split_distance_km_source"], "ini")
            self.assertAlmostEqual(cfg_on["track_split_crop_distance_m"], 250.0, places=6)
            self.assertEqual(cfg_on["track_split_crop_distance_m_source"], "ini")

            with open(ini, "w", encoding="utf-8") as f:
                f.write("[track]\ntrack_split_distance_km=auto\n")
            cfg_auto = steam_paths.load_config(td)
            self.assertEqual(cfg_auto["track_split_distance_km"], "auto")
            self.assertEqual(cfg_auto["track_split_distance_km_source"], "ini")

            with open(ini, "w", encoding="utf-8") as f:
                f.write("[track]\ntrack_split_distance_km=0\n")
            cfg_zero = steam_paths.load_config(td)
            self.assertEqual(cfg_zero["track_split_distance_km"], 0.0)
            self.assertEqual(cfg_zero["track_split_distance_km_source"], "ini")

            # Legacy track_split_distance and split_distance keys still accepted
            for legacy_key in ("track_split_distance", "split_distance"):
                with open(ini, "w", encoding="utf-8") as f:
                    f.write("[track]\n%s=2.5\n" % legacy_key)
                cfg_leg = steam_paths.load_config(td)
                self.assertAlmostEqual(cfg_leg["track_split_distance_km"], 2.5, places=6)
                self.assertEqual(cfg_leg["track_split_distance_km_source"], "ini")

            for bad in ("-1", "0.1", "nan", "abc"):
                with open(ini, "w", encoding="utf-8") as f:
                    f.write("[track]\ntrack_split_distance_km=%s\n" % bad)
                with self.assertRaises(ValueError):
                    steam_paths.load_config(td)

            for bad_crop in ("0", "-10", "49", "nan", "abc"):
                with open(ini, "w", encoding="utf-8") as f:
                    f.write("[track]\ntrack_split_crop_distance_m=%s\n" % bad_crop)
                with self.assertRaises(ValueError):
                    steam_paths.load_config(td)

    def test_track_split_output_parts_ini_validation_and_resolution(self):
        import steam_paths
        with tempfile.TemporaryDirectory() as td:
            cfg_def = steam_paths.load_config(td)
            self.assertEqual(cfg_def["track_split_output_parts"], "all")
            self.assertEqual(cfg_def["track_split_output_parts_source"], "default")

            ini = os.path.join(td, steam_paths.INI_NAME)
            for raw, canonical in (("all", "all"), ("2", "2"),
                                   ("2-5", "2-5"), (" 3 - 4 ", "3-4"), ("4-4", "4")):
                with open(ini, "w", encoding="utf-8") as f:
                    f.write("[track]\ntrack_split_output_parts=%s\n" % raw)
                cfg = steam_paths.load_config(td)
                self.assertEqual(cfg["track_split_output_parts"], canonical)
                self.assertEqual(cfg["track_split_output_parts_source"], "ini")

            self.assertEqual(
                steam_paths.resolve_track_split_output_parts("all", 5),
                [1, 2, 3, 4, 5],
            )
            self.assertEqual(
                steam_paths.resolve_track_split_output_parts("2", 5),
                [2],
            )
            self.assertEqual(
                steam_paths.resolve_track_split_output_parts("2-5", 5),
                [2, 3, 4, 5],
            )

            for bad in ("0", "-1", "1-0", "5-2", "2,4", "many", "-"):
                with open(ini, "w", encoding="utf-8") as f:
                    f.write("[track]\ntrack_split_output_parts=%s\n" % bad)
                with self.assertRaises(ValueError):
                    steam_paths.load_config(td)

            with self.assertRaises(ValueError):
                steam_paths.resolve_track_split_output_parts("6", 5)
            with self.assertRaises(ValueError):
                steam_paths.resolve_track_split_output_parts("2-6", 5)


if __name__ == "__main__":
    unittest.main()
