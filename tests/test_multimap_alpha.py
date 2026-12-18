import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

import numpy as np

import bake_layers
import convert_track


def _rgba(w, h, rgb=(0.6, 0.6, 0.6), alpha=1.0):
    arr = np.empty((h, w, 4), dtype=np.float32)
    arr[:, :, 0], arr[:, :, 1], arr[:, :, 2] = rgb
    arr[:, :, 3] = alpha
    return arr


class MultiMapAlphaTests(unittest.TestCase):
    def test_needs_blend_uses_txNormal_for_multimap_shaders(self):
        # Union Island wooden house walls: ksPerPixelMultiMap_AT_NMDetail with
        # txDiffuse.a = 0 (detail mask, 3.8% opaque) and txNormal = null_nrm.dds.
        wall = types.SimpleNamespace(
            shader="ksPerPixelMultiMap_AT_NMDetail",
            alpha_tested=1,
            blend=0,
            textures={"txDiffuse": "buildings_ao_01.dds", "txNormal": "null_nrm.dds"},
        )
        alpha = {"buildings_ao_01.dds": 3.8, "null_nrm.dds": None,
                 "win_nrm_alpha.dds": 20.0, "opaque_nrm.dds": 100.0}
        self.assertFalse(convert_track.needs_blend(wall, alpha))

        # Opaque real normal map also needs no blending.
        wall_opaque_nrm = types.SimpleNamespace(
            shader="ksPerPixelMultiMap_AT_NMDetail",
            alpha_tested=1,
            blend=0,
            textures={"txDiffuse": "buildings_ao_01.dds", "txNormal": "opaque_nrm.dds"},
        )
        self.assertFalse(convert_track.needs_blend(wall_opaque_nrm, alpha))

        # Blended MultiMap_AT with transparent alpha in txNormal (e.g. windows) keeps blending.
        window = types.SimpleNamespace(
            shader="ksPerPixelMultiMap_AT",
            alpha_tested=0,
            blend=1,
            textures={"txDiffuse": "win_diff.dds", "txNormal": "win_nrm_alpha.dds"},
        )
        self.assertTrue(convert_track.needs_blend(window, alpha))

        # Standard ksPerPixelAT still inspects txDiffuse.
        tree = types.SimpleNamespace(
            shader="ksPerPixelAT",
            alpha_tested=1,
            blend=0,
            textures={"txDiffuse": "buildings_ao_01.dds"},
        )
        self.assertTrue(convert_track.needs_blend(tree, alpha))

    def test_blend_alpha_ignores_txDiffuse_detail_mask_on_multimap(self):
        # txDiffuse has 96% alpha=0 (detail mask) and 4% alpha=1 (doors): std > 0.01.
        base = _rgba(8, 8, alpha=0.0)
        base[0, :3, 3] = 1.0

        wall_null_nrm = {
            "shader": "ksPerPixelMultiMap_AT_NMDetail",
            "alpha_test": True,
            "transparent": False,
            "needs_blend": False,
            "textures": {"txDiffuse": "ao.dds", "txNormal": "null_nrm.dds"},
        }
        self.assertIsNone(
            bake_layers.blend_alpha(wall_null_nrm, base, ".", ".", {}, 8, 8)
        )

        # When txNormal actually carries a cut-out mask, blend_alpha returns txNormal.a.
        nrm_mask = _rgba(8, 8, rgb=(0.5, 0.5, 1.0), alpha=0.0)
        nrm_mask[:4, :, 3] = 1.0
        wall_masked_nrm = {
            "shader": "ksPerPixelMultiMap_AT_NMDetail",
            "alpha_test": True,
            "transparent": False,
            "needs_blend": False,
            "textures": {"txDiffuse": "ao.dds", "txNormal": "grille_nrm.dds"},
        }
        with mock.patch.object(bake_layers, "to_rgba", return_value=nrm_mask):
            got = bake_layers.blend_alpha(wall_masked_nrm, base, ".", ".", {}, 8, 8)
        self.assertIsNotNone(got)
        np.testing.assert_array_equal(got, nrm_mask[:, :, 3])

        # Non-MultiMap shader still takes alpha from base (txDiffuse).
        plain_at = {
            "shader": "ksPerPixelAT",
            "alpha_test": True,
            "transparent": False,
            "needs_blend": False,
            "textures": {"txDiffuse": "fence.dds"},
        }
        got_plain = bake_layers.blend_alpha(plain_at, base, ".", ".", {}, 8, 8)
        self.assertIsNotNone(got_plain)
        np.testing.assert_array_equal(got_plain, base[:, :, 3])

    def test_bake_layers_main_excludes_multimap_null_normal_from_alpha_ref(self):
        # End-to-end (mocked texconv/DDS decode, zero external tools) covering:
        # 1) BAKED_archi1_yellow (ksPerPixelMultiMap_AT_NMDetail + null_nrm.dds) -> opaque, NOT in alpha_ref
        # 2) BAKED_archi1_white (no txDetail, null_nrm.dds) -> opaque, NOT in alpha_ref
        # 3) grille_multimap (ksPerPixelMultiMap_AT + real cutout txNormal.a) -> IN alpha_ref using txNormal.a
        # 4) tree_at (ksPerPixelAT + real cutout txDiffuse.a) -> IN alpha_ref using txDiffuse.a
        ao = _rgba(16, 16, rgb=(0.6, 0.6, 0.6), alpha=0.0)
        ao[0, :2, 3] = 1.0  # tiny opaque region, 99% alpha=0 detail mask
        detail = _rgba(16, 16, rgb=(0.9, 0.8, 0.1), alpha=1.0)
        grille_nrm = _rgba(16, 16, rgb=(0.5, 0.5, 1.0), alpha=0.0)
        grille_nrm[:8, :, 3] = 1.0  # 50% solid / 50% cut in txNormal.a
        tree_tex = _rgba(16, 16, rgb=(0.2, 0.5, 0.2), alpha=0.0)
        tree_tex[:8, :, 3] = 1.0

        images = {
            "buildings_ao_01.dds": ao,
            "wall_color_yellow.dds": detail,
            "grille_nrm.dds": grille_nrm,
            "tree.dds": tree_tex,
        }
        written_alphas = {}

        def fake_dds_size(path):
            return (16, 16) if os.path.exists(path) else None

        def fake_to_rgba(path, _tmp, w, h):
            img = images.get(os.path.basename(path))
            if img is None:
                return None
            return img[:h, :w] if img.shape[:2] == (h, w) else np.resize(img, (h, w, 4))

        def fake_write_dds(stem, rgb, alpha, tex_dir, _tmp, _texconv, keep_coverage=None):
            name = stem + ".dds"
            out_path = os.path.join(tex_dir, name)
            with open(out_path, "wb") as f:
                f.write(b"DDS ")
            arr = np.empty((rgb.shape[0], rgb.shape[1], 4), dtype=np.float32)
            arr[:, :, :3] = rgb
            arr[:, :, 3] = 1.0 if alpha is None else alpha
            images[name] = arr
            written_alphas[name] = None if alpha is None else alpha.copy()
            return name

        def fake_run(cmd):
            # Handles write_base()'s direct texconv call on <stem>.tga -> <stem>.dds
            src = cmd[-1]
            out_dir = cmd[cmd.index("-o") + 1]
            stem = os.path.splitext(os.path.basename(src))[0]
            fmt = cmd[cmd.index("-f") + 1]
            tga = bake_layers.read_tga(src)
            name = stem + ".dds"
            with open(os.path.join(out_dir, name), "wb") as f:
                f.write(b"DDS ")
            images[name] = tga
            written_alphas[name] = None if fmt == "BC1_UNORM" else tga[:, :, 3].copy()
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as root:
            tex_dir = os.path.join(root, "textures")
            os.makedirs(tex_dir)
            for fn in ("buildings_ao_01.dds", "wall_color_yellow.dds",
                       "null_nrm.dds", "grille_nrm.dds", "tree.dds"):
                with open(os.path.join(tex_dir, fn), "wb") as f:
                    f.write(b"DDS ")

            mmap = {
                "texture_files": {
                    fn: fn for fn in ("buildings_ao_01.dds", "wall_color_yellow.dds",
                                      "null_nrm.dds", "grille_nrm.dds", "tree.dds")
                },
                "meshes": [
                    {
                        "mesh": "house_yellow",
                        "rf2_material": "BAKED_archi1_yellow",
                        "ac_material": "BAKED_archi1_yellow",
                        "material_key": "BAKED_archi1_yellow",
                        "shader": "ksPerPixelMultiMap_AT_NMDetail",
                        "alpha_test": True,
                        "transparent": False,
                        "needs_blend": False,
                        "render": True,
                        "upward": 0.0,
                        "flatness": 0.0,
                        "props": {"ksAlphaRef": 0.0, "useDetail": 1.0},
                        "textures": {
                            "txDiffuse": "buildings_ao_01.dds",
                            "txNormal": "null_nrm.dds",
                            "txDetail": "wall_color_yellow.dds",
                        },
                    },
                    {
                        "mesh": "house_white",
                        "rf2_material": "BAKED_archi1_white",
                        "ac_material": "BAKED_archi1_white",
                        "material_key": "BAKED_archi1_white",
                        "shader": "ksPerPixelMultiMap_AT_NMDetail",
                        "alpha_test": True,
                        "transparent": False,
                        "needs_blend": False,
                        "render": True,
                        "upward": 0.0,
                        "flatness": 0.0,
                        "props": {"ksAlphaRef": 0.0, "useDetail": 1.0},
                        "textures": {
                            "txDiffuse": "buildings_ao_01.dds",
                            "txNormal": "null_nrm.dds",
                            "txDetail": "null.dds",
                        },
                    },
                    {
                        "mesh": "grille",
                        "rf2_material": "grille_multimap",
                        "ac_material": "grille_multimap",
                        "material_key": "grille_multimap",
                        "shader": "ksPerPixelMultiMap_AT",
                        "alpha_test": True,
                        "transparent": False,
                        "needs_blend": True,
                        "render": True,
                        "upward": 0.0,
                        "flatness": 0.0,
                        "props": {"ksAlphaRef": 0.5},
                        "textures": {
                            "txDiffuse": "buildings_ao_01.dds",
                            "txNormal": "grille_nrm.dds",
                        },
                    },
                    {
                        "mesh": "tree",
                        "rf2_material": "tree_at",
                        "ac_material": "tree_at",
                        "material_key": "tree_at",
                        "shader": "ksPerPixelAT",
                        "alpha_test": True,
                        "transparent": False,
                        "needs_blend": True,
                        "render": True,
                        "upward": 0.0,
                        "flatness": 0.0,
                        "props": {"ksAlphaRef": 0.5},
                        "textures": {"txDiffuse": "tree.dds"},
                    },
                ],
            }
            map_path = os.path.join(root, "material_map.json")
            with open(map_path, "w") as f:
                json.dump(mmap, f)

            with mock.patch.object(bake_layers, "dds_size", side_effect=fake_dds_size), \
                    mock.patch.object(bake_layers, "to_rgba", side_effect=fake_to_rgba), \
                    mock.patch.object(bake_layers, "write_dds", side_effect=fake_write_dds), \
                    mock.patch.object(bake_layers, "run", side_effect=fake_run), \
                    mock.patch.object(sys, "argv", ["bake_layers.py", root, "--jobs", "1"]):
                bake_layers.main()

            with open(map_path) as f:
                out = json.load(f)
            # Wooden house walls must NOT be alpha-tested, and their flat-colour
            # txDetail tint must be baked directly into an opaque texture instead
            # of being cancelled to grey by two-stage write_base().
            self.assertNotIn("BAKED_archi1_yellow", out["alpha_ref"])
            self.assertNotIn("BAKED_archi1_white", out["alpha_ref"])
            self.assertIn("BAKED_archi1_yellow", out["no_alpha_test"])
            self.assertIn("BAKED_archi1_white", out["no_alpha_test"])
            self.assertEqual(out["baked"]["BAKED_archi1_yellow"], "BAKED_archi1_yellow_baked.dds")
            self.assertNotIn("BAKED_archi1_yellow", out["two_stage"])
            self.assertIsNone(written_alphas["BAKED_archi1_yellow_baked.dds"])
            baked_rgb = images["BAKED_archi1_yellow_baked.dds"][:, :, :3]
            # Wall pixels (txDiffuse.a == 0) get tinted: [0.6, 0.6, 0.6] * [0.9, 0.8, 0.1]
            np.testing.assert_allclose(baked_rgb[8, 8], [0.54, 0.48, 0.06], atol=1e-3)
            # Door pixels (txDiffuse.a == 1) stay untinted: [0.6, 0.6, 0.6]
            np.testing.assert_allclose(baked_rgb[0, 0], [0.6, 0.6, 0.6], atol=1e-3)
            # Real cutouts (both MultiMap with txNormal.a and ksPerPixelAT with txDiffuse.a) keep alpha_ref.
            self.assertEqual(out["alpha_ref"]["grille_multimap"], bake_layers.CUTOUT_REF)
            self.assertEqual(out["alpha_ref"]["tree_at"], bake_layers.CUTOUT_REF)
            # grille_multimap's cutout texture took its 50/50 mask from grille_nrm.dds, not buildings_ao_01.dds.
            grille_tex = out["cutout_tex"]["grille_multimap"]
            self.assertAlmostEqual(float((written_alphas[grille_tex] >= 0.74).mean()), 0.5, places=2)

    def test_wants_bake_includes_plain_multimap_only_when_useDetail_enabled(self):
        ashton_blue = {
            "shader": "ksPerPixelMultiMap",
            "props": {"useDetail": 1.0},
            "textures": {"txDiffuse": "ashton_gi.dds", "txMaps": "NULL.dds",
                         "txDetail": "wall_color_blue3.dds"},
        }
        self.assertTrue(bake_layers.wants_bake(ashton_blue))

        unused_detail = {
            "shader": "ksPerPixelMultiMap",
            "props": {"useDetail": 0.0},
            "textures": {"txDiffuse": "curb.dds", "txMaps": "curb_map.dds",
                         "txDetail": "wall_color_blue3.dds"},
        }
        self.assertFalse(bake_layers.wants_bake(unused_detail))

        maps_copy = {
            "shader": "ksPerPixelMultiMap",
            "props": {"useDetail": 1.0},
            "textures": {"txDiffuse": "curb.dds", "txMaps": "curb_map.dds",
                         "txDetail": "curb_map.dds"},
        }
        self.assertFalse(bake_layers.wants_bake(maps_copy))

    def test_two_stage_cutout_and_blend_strip_detail_alpha_and_remap_base(self):
        # Reproduce ks_nordschleife's grail_new (ksPerPixelMultiMap_AT, useDetail=1,
        # ksAlphaRef=0.075) and sand_brd (needs_blend=True) where AC detail textures
        # carry non-opaque alpha noise that gMotor's T0xT1 multiplies into pixel alpha.
        grail_diff = _rgba(16, 16, rgb=(0.4, 0.4, 0.4), alpha=0.25)
        grail_nm = _rgba(16, 16, rgb=(0.5, 0.5, 1.0), alpha=1.0)
        grail_nm[:, 0, 3] = 0.0   # 6.25% true slit cutout (< 0.075)
        grail_nm[:, 1, 3] = 0.40  # solid in AC (>= 0.075), would fail unremapped at 191/255
        # Spatially varying detail RGB (std >= 0.01 so it stays two-stage) with alpha < 0.75
        grail_det = _rgba(16, 16, rgb=(0.8, 0.8, 0.8), alpha=0.60)
        grail_det[:8, :, :3] = 0.65
        grail_det[:8, :, 3] = 0.90

        sand_diff = _rgba(16, 16, rgb=(0.5, 0.45, 0.35), alpha=1.0)
        sand_nm = _rgba(16, 16, rgb=(0.5, 0.5, 1.0), alpha=0.5)
        sand_nm[:8, :, 3] = 1.0
        sand_det = _rgba(16, 16, rgb=(0.7, 0.65, 0.6), alpha=0.13)
        sand_det[:8, :, :3] = 0.85

        opaque_diff = _rgba(16, 16, rgb=(0.5, 0.5, 0.5), alpha=0.5)
        opaque_det = _rgba(16, 16, rgb=(0.7, 0.7, 0.7), alpha=0.20)
        opaque_det[:8, :, :3] = 0.85

        images = {
            "grail.dds": grail_diff,
            "grail_NM.dds": grail_nm,
            "grail_detail.dds": grail_det,
            "sand.dds": sand_diff,
            "sand_NM.dds": sand_nm,
            "sand_det.dds": sand_det,
            "armco.dds": opaque_diff,
            "metal_det.dds": opaque_det,
        }

        def fake_dds_size(path):
            name = os.path.basename(path)
            if name in images:
                return (images[name].shape[1], images[name].shape[0])
            return (16, 16)

        def fake_to_rgba(path, tmp, w, h):
            name = os.path.basename(path)
            if name in images:
                src = images[name]
                if src.shape[0] == h and src.shape[1] == w:
                    return src.copy()
                ys = np.linspace(0, src.shape[0] - 1, h).astype(np.intp)
                xs = np.linspace(0, src.shape[1] - 1, w).astype(np.intp)
                return src[np.ix_(ys, xs)].copy()
            return _rgba(w, h)

        written_alphas = {}

        def fake_write_dds(stem, rgb, alpha, tex_dir, tmp, texconv, keep_coverage=None):
            fname = stem + ".dds"
            written_alphas[fname] = None if alpha is None else np.asarray(alpha).copy()
            h, w = rgb.shape[:2]
            out = np.empty((h, w, 4), dtype=np.float32)
            out[:, :, :3] = rgb
            out[:, :, 3] = 1.0 if alpha is None else alpha
            images[fname] = out
            with open(os.path.join(tex_dir, fname), "wb") as fh:
                fh.write(b"DDS ")
            return fname

        def fake_write_base(mat, det_name, tex_dir, tmp, cap, files, texconv):
            stem = bake_layers.fit_tex_stem(mat["rf2_material"], "_base")
            base = fake_to_rgba(os.path.join(tex_dir, mat["textures"]["txDiffuse"]), tmp, 16, 16)
            alpha = bake_layers.blend_alpha(mat, base, tex_dir, tmp, files, 16, 16)
            return fake_write_dds(stem, base[:, :, :3], alpha, tex_dir, tmp, texconv)

        with tempfile.TemporaryDirectory() as root:
            tex_dir = os.path.join(root, "textures")
            os.makedirs(tex_dir)
            for fname in list(images):
                with open(os.path.join(tex_dir, fname), "wb") as f:
                    f.write(b"DDS ")

            mmap = {
                "kn5": [],
                "texture_files": {k: k for k in images},
                "meshes": [
                    {
                        "mesh": "grail67",
                        "rf2_material": "grail_new",
                        "ac_material": "grail-new",
                        "material_key": "grail-new",
                        "shader": "ksPerPixelMultiMap_AT",
                        "alpha_test": True,
                        "transparent": False,
                        "needs_blend": True,
                        "render": True,
                        "upward": 0.0,
                        "flatness": 0.0,
                        "props": {"ksAlphaRef": 0.075, "useDetail": 1.0},
                        "textures": {
                            "txDiffuse": "grail.dds",
                            "txNormal": "grail_NM.dds",
                            "txDetail": "grail_detail.dds",
                        },
                    },
                    {
                        "mesh": "sand_border",
                        "rf2_material": "sand_brd",
                        "ac_material": "sand_brd",
                        "material_key": "sand_brd",
                        "shader": "ksPerPixelMultiMap_AT_NMDetail",
                        "alpha_test": False,
                        "transparent": True,
                        "needs_blend": True,
                        "render": True,
                        "upward": 1.0,
                        "flatness": 1.0,
                        "props": {"ksAlphaRef": 0.0, "useDetail": 1.0},
                        "textures": {
                            "txDiffuse": "sand.dds",
                            "txNormal": "sand_NM.dds",
                            "txDetail": "sand_det.dds",
                        },
                    },
                    {
                        "mesh": "armco_solid",
                        "rf2_material": "armco",
                        "ac_material": "armco",
                        "material_key": "armco",
                        "shader": "ksPerPixelMultiMap",
                        "alpha_test": False,
                        "transparent": False,
                        "needs_blend": False,
                        "render": True,
                        "upward": 0.0,
                        "flatness": 0.0,
                        "props": {"ksAlphaRef": 0.0, "useDetail": 1.0},
                        "textures": {
                            "txDiffuse": "armco.dds",
                            "txDetail": "metal_det.dds",
                        },
                    },
                ],
            }
            map_path = os.path.join(root, "material_map.json")
            with open(map_path, "w") as f:
                json.dump(mmap, f)

            with mock.patch.object(bake_layers, "dds_size", side_effect=fake_dds_size), \
                    mock.patch.object(bake_layers, "to_rgba", side_effect=fake_to_rgba), \
                    mock.patch.object(bake_layers, "write_dds", side_effect=fake_write_dds), \
                    mock.patch.object(bake_layers, "write_base", side_effect=fake_write_base), \
                    mock.patch.object(sys, "argv", ["bake_layers.py", root, "--jobs", "1"]):
                bake_layers.main()

            with open(map_path) as f:
                out = json.load(f)

            # 1. grail_new: two_stage detail is stripped to BC1 opaque (alpha=None)
            ts_grail = out["two_stage"]["grail_new"]
            self.assertNotEqual(ts_grail["detail"], "grail_detail.dds")
            self.assertIsNone(written_alphas[ts_grail["detail"]])
            # 2. grail_new: two_stage base uses the AC-19 -> 191 coverage-remapped texture
            self.assertEqual(out["alpha_ref"]["grail_new"], bake_layers.CUTOUT_REF)
            self.assertEqual(ts_grail["base"], out["cutout_tex"]["grail_new"])
            remapped_a = written_alphas[ts_grail["base"]]
            # Col 0 (0.0 < 0.075) stays cut out; col 1 (0.40 >= 0.075) is lifted >= 191/255
            self.assertTrue(np.all(remapped_a[:, 0] < bake_layers.CUTOUT_REF / 255.0))
            self.assertTrue(np.all(remapped_a[:, 1:] >= bake_layers.CUTOUT_REF / 255.0))
            # 3. sand_brd (alpha-blended two-stage): detail alpha stripped to opaque
            ts_sand = out["two_stage"]["sand_brd"]
            self.assertNotEqual(ts_sand["detail"], "sand_det.dds")
            self.assertIsNone(written_alphas[ts_sand["detail"]])
            # 4. Opaque two-stage armco: detail texture left untouched
            self.assertEqual(out["two_stage"]["armco"]["detail"], "metal_det.dds")

    def test_hard_cutout_ground_decal_promoted_from_blend_to_alpha_test(self):
        # Reproduce ks_nordschleife's whiteline (80% A=1, 12.5% A=0, 6.25% edge AA)
        # vs groove (soft 0..0.44 gradient) and graffiti (soft 40% mid-alpha gradient).
        wl = _rgba(16, 16, rgb=(0.95, 0.95, 0.95), alpha=1.0)
        wl[:, :2, 3] = 0.0   # 12.5% clear border
        wl[:, 2, 3] = 0.5    # 6.25% edge AA
        groove = _rgba(16, 16, rgb=(0.45, 0.45, 0.45), alpha=0.25)
        groove[:, :4, 3] = 0.0
        graffiti = _rgba(16, 16, rgb=(0.6, 0.6, 0.6), alpha=0.0)
        graffiti[:, :6, 3] = 0.4   # 37.5% mid-alpha gradient
        graffiti[:, 6:8, 3] = 1.0

        images = {
            "whiteline.dds": wl,
            "groove.dds": groove,
            "scritte1.dds": graffiti,
        }

        def fake_dds_size(path):
            name = os.path.basename(path)
            if name in images:
                return (images[name].shape[1], images[name].shape[0])
            return (16, 16)

        def fake_to_rgba(path, tmp, w, h):
            name = os.path.basename(path)
            if name in images:
                src = images[name]
                if src.shape[0] == h and src.shape[1] == w:
                    return src.copy()
                ys = np.linspace(0, src.shape[0] - 1, h).astype(np.intp)
                xs = np.linspace(0, src.shape[1] - 1, w).astype(np.intp)
                return src[np.ix_(ys, xs)].copy()
            return _rgba(w, h)

        def fake_write_dds(stem, rgb, alpha, tex_dir, tmp, texconv, keep_coverage=None):
            fname = stem + ".dds"
            h, w = rgb.shape[:2]
            out = np.empty((h, w, 4), dtype=np.float32)
            out[:, :, :3] = rgb
            out[:, :, 3] = 1.0 if alpha is None else alpha
            images[fname] = out
            with open(os.path.join(tex_dir, fname), "wb") as fh:
                fh.write(b"DDS ")
            return fname

        with tempfile.TemporaryDirectory() as root:
            tex_dir = os.path.join(root, "textures")
            os.makedirs(tex_dir)
            for fname in list(images):
                with open(os.path.join(tex_dir, fname), "wb") as f:
                    f.write(b"DDS ")

            mmap = {
                "kn5": [],
                "texture_files": {k: k for k in images},
                "meshes": [
                    {
                        "mesh": "WhiteLine5",
                        "rf2_material": "whiteline",
                        "ac_material": "whiteline",
                        "material_key": "whiteline",
                        "shader": "ksPerPixelReflection",
                        "decal": True,
                        "alpha_test": False,
                        "transparent": True,
                        "needs_blend": True,
                        "render": True,
                        "upward": 1.0,
                        "flatness": 1.0,
                        "props": {"ksAlphaRef": 0.0},
                        "textures": {"txDiffuse": "whiteline.dds"},
                    },
                    {
                        "mesh": "groove6",
                        "rf2_material": "groove",
                        "ac_material": "groove",
                        "material_key": "groove",
                        "shader": "ksPerPixelAlpha",
                        "decal": True,
                        "alpha_test": False,
                        "transparent": True,
                        "needs_blend": True,
                        "render": True,
                        "upward": 1.0,
                        "flatness": 1.0,
                        "props": {"ksAlphaRef": 0.0},
                        "textures": {"txDiffuse": "groove.dds"},
                    },
                    {
                        "mesh": "graffiti021",
                        "rf2_material": "graffiti1",
                        "ac_material": "graffiti1",
                        "material_key": "graffiti1",
                        "shader": "ksPerPixelNM_UVMult",
                        "decal": True,
                        "alpha_test": False,
                        "transparent": True,
                        "needs_blend": True,
                        "render": True,
                        "upward": 1.0,
                        "flatness": 1.0,
                        "props": {"ksAlphaRef": 0.0},
                        "textures": {"txDiffuse": "scritte1.dds"},
                    },
                ],
            }
            map_path = os.path.join(root, "material_map.json")
            with open(map_path, "w") as f:
                json.dump(mmap, f)

            with mock.patch.object(bake_layers, "dds_size", side_effect=fake_dds_size), \
                    mock.patch.object(bake_layers, "to_rgba", side_effect=fake_to_rgba), \
                    mock.patch.object(bake_layers, "write_dds", side_effect=fake_write_dds), \
                    mock.patch.object(sys, "argv", ["bake_layers.py", root, "--jobs", "1"]):
                bake_layers.main()

            with open(map_path) as f:
                out = json.load(f)

            by_mat = {m["rf2_material"]: m for m in out["meshes"]}
            # Hard-edged whiteline promoted to opaque alpha-test pass and capped into albedo band
            self.assertTrue(by_mat["whiteline"]["alpha_test"])
            self.assertFalse(by_mat["whiteline"]["needs_blend"])
            self.assertEqual(out["alpha_ref"]["whiteline"], bake_layers.CUTOUT_REF)
            self.assertIn("whiteline", out["cutout_tex"])
            self.assertIn("whiteline", out["dim_scale"])
            self.assertLess(out["dim_scale"]["whiteline"], 0.65)
            # Soft gradient groove and graffiti stay alpha-blended
            self.assertFalse(by_mat["groove"]["alpha_test"])
            self.assertTrue(by_mat["groove"]["needs_blend"])
            self.assertNotIn("groove", out["alpha_ref"])
            self.assertFalse(by_mat["graffiti1"]["alpha_test"])
            self.assertTrue(by_mat["graffiti1"]["needs_blend"])
            self.assertNotIn("graffiti1", out["alpha_ref"])

        grainy_nmdetail = {
            "shader": "ksPerPixelMultiMap_NMDetail",
            "props": {"useDetail": 1.0},
            "textures": {"txDiffuse": "sand_trap.dds", "txMaps": "sand_map.dds",
                         "txDetail": "gravel.dds"},
        }
        self.assertTrue(bake_layers.wants_bake(grainy_nmdetail))
        # Non-flat grainy detail returns None from bake_multimap_tint so it stays two-stage.
        grainy = _rgba(16, 16, rgb=(0.5, 0.5, 0.5), alpha=1.0)
        grainy[:8, :, :3] = 0.7
        grainy[8:, :, :3] = 0.3
        with mock.patch.object(bake_layers, "dds_size", return_value=(16, 16)), \
                mock.patch.object(bake_layers, "to_rgba", return_value=grainy):
            self.assertIsNone(
                bake_layers.bake_multimap_tint(grainy_nmdetail, "gravel.dds", ".", ".", 2048, {}, "texconv")
            )

    def test_zero_alpha_groove_and_ksperpixel_alpha_and_stacked_overlays(self):
        import struct
        import types
        import gmt_rf1
        import mesh_coarsen
        import road_smooth

        # 1. CURB surface mapping & alpha=0 hiding / groove.ini MIN
        self.assertEqual(convert_track.SURFACE_MAP.get("CURB"), "rmbl")
        self.assertIn("alpha", convert_track.CARRIED_PROPS)
        with tempfile.TemporaryDirectory() as root:
            data_dir = os.path.join(root, "data")
            os.makedirs(data_dir)
            with open(os.path.join(data_dir, "groove.ini"), "w", encoding="utf-8") as f:
                f.write("[GROOVE_0]\nNAME=DARKGROOVE\nMIN=0.4\n[GROOVE_1]\nNAME=GROOVE1\nMIN=0\n")
            gmins = convert_track.load_groove_mins(root)
            self.assertAlmostEqual(gmins["darkgroove"], 0.4)
            self.assertAlmostEqual(gmins["groove1"], 0.0)
            _m = lambda sh, pr: types.SimpleNamespace(shader=sh, props=pr)
            self.assertTrue(convert_track.is_invisible_alpha_material(
                _m("ksPerPixelAlpha", {"alpha": 0.0}), "GROOVE1", gmins))
            self.assertFalse(convert_track.is_invisible_alpha_material(
                _m("ksPerPixelAlpha", {"alpha": 0.0}), "DARKGROOVE", gmins))
            self.assertFalse(convert_track.is_invisible_alpha_material(
                _m("ksPerPixelAlpha", {"alpha": 0.3}), "DARKGROOVE", gmins))

        # 2. ksPerPixelAlpha opacity scalar extraction
        self.assertAlmostEqual(
            bake_layers.ksperpixel_alpha_scale({
                "render": True, "shader": "ksPerPixelAlpha",
                "props": {"alpha": 0.3},
            }),
            0.3,
        )
        self.assertIsNone(bake_layers.ksperpixel_alpha_scale({
            "render": True, "shader": "ksPerPixelAlpha",
            "props": {"alpha": 1.0},
        }))

        # 3. Flat blended overlay qualification, stacking order, and bisection
        groove = {
            "mesh": "DARKGROOVE", "ac_material": "DARK_GROOVES",
            "rf2_material": "DARK_GROOVES", "render": True, "physical": False,
            "backdrop": False, "needs_blend": True, "alpha_test": False,
            "upward": 1.0, "lod_in": 0.0, "lod_out": 0.0,
        }
        skid = dict(groove, mesh="SKIDS_SUB1", ac_material="SKIDS05", rf2_material="SKIDS05")
        crack = dict(groove, mesh="pPlane6216", ac_material="CRACK01", rf2_material="CRACK01")
        moss = dict(groove, mesh="pPlane6224_SUB4", ac_material="MOSS02",
                    rf2_material="MOSS02", needs_blend=False, alpha_test=True)
        river = dict(groove, mesh="WATER_01", ac_material="RIVERWATER", rf2_material="RIVERWATER")
        self.assertTrue(mesh_coarsen.is_flat_blended_overlay(groove))
        self.assertTrue(mesh_coarsen.is_flat_blended_overlay(moss, gradients={"MOSS02"}))
        self.assertFalse(mesh_coarsen.is_flat_blended_overlay(moss, cutout={"MOSS02"}))
        self.assertFalse(mesh_coarsen.is_flat_blended_overlay(river))
        self.assertLess(
            mesh_coarsen.overlay_layer_priority(groove),
            mesh_coarsen.overlay_layer_priority(crack),
        )
        self.assertLess(
            mesh_coarsen.overlay_layer_priority(crack),
            mesh_coarsen.overlay_layer_priority(skid),
        )
        self.assertLess(
            mesh_coarsen.overlay_layer_priority(skid),
            mesh_coarsen.overlay_layer_priority(moss),
        )
        verts = [(10.0, 10.0, 0.0), (20.0, 10.0, 0.0), (20.0, 20.0, 0.0),
                 (300.0, 10.0, 0.0), (310.0, 10.0, 0.0), (310.0, 20.0, 0.0)]
        uvs = [(0.0, 0.0)] * 6
        faces = [(0, 1, 2), (3, 4, 5)]
        norms = [(0.0, 0.0, 1.0)] * 6
        chunks = mesh_coarsen.split_overlay_tile_layers(
            [(verts, uvs, faces, norms, "groove"), (verts, uvs, faces, norms, "skid")],
            max_tris=2,
        )
        self.assertEqual(len(chunks), 2)
        for ch in chunks:
            self.assertEqual([layer[4] for layer in ch], ["groove", "skid"])

        # 4. Road smoothing skips steep curbs and rendered patches overlapping visual road
        def _write_grid_rf2_gmt(path, mat_name, y_fn):
            xs = [float(i) for i in range(6)]
            zs = [float(j) for j in range(6)]
            vs = [(x, float(y_fn(x, z)), z) for z in zs for x in xs]
            tris = []
            for j in range(5):
                for i in range(5):
                    a = j * 6 + i
                    tris.extend((a, a + 1, a + 7, a, a + 7, a + 6))
            vcount, tcount = len(vs), len(tris)
            out = bytearray(gmt_rf1.RF2_HEADER_SIZE)
            struct.pack_into("<I", out, 4, 0x04000020)
            ys = [p[1] for p in vs]
            struct.pack_into("<3f", out, 0x0C8, min(xs), min(ys), min(zs))
            struct.pack_into("<3f", out, 0x0D4, max(xs), max(ys), max(zs))
            out[0x1BC:0x1CC] = gmt_rf1.RF2_GMT_MAGIC
            moff = len(out)
            mesh = bytearray(gmt_rf1.RF2_MESH_SIZE)
            struct.pack_into("<10I", mesh, 0, 0x20004011, vcount, 0, tcount, 0, 0, 0, 0, 0, 0)
            out.extend(mesh)
            voff = len(out)
            for x, y, z in vs:
                v = bytearray(gmt_rf1.RF2_VERTEX_SIZE)
                struct.pack_into("<6fI", v, 0, x, y, z, 0.0, 1.0, 0.0, 0xFFFFFFFF)
                out.extend(v)
            toff = len(out)
            out.extend(struct.pack("<%dH" % tcount, *tris))
            mat_off = len(out)
            out.extend(struct.pack("<I", 1))
            mat = bytearray(gmt_rf1.RF2_MAT_HEADER_SIZE)
            mat[0:64] = gmt_rf1._pad_ascii(mat_name, 64)
            out.extend(mat)
            struct.pack_into("<I", out, 0, mat_off - 4)
            struct.pack_into("<12I", out, 0x13C,
                             vcount, voff - 4, tcount, toff - 4,
                             1, moff - 4, 0, 0, 0, 0, 0, 0)
            with open(path, "wb") as f:
                f.write(out)

        with tempfile.TemporaryDirectory() as root:
            noisy = lambda x, z, b=0.0: b + (0.04 if (int(x) == 2 and int(z) == 2) else 0.0)
            p_phys = os.path.join(root, "1ROAD.gmt")
            p_vis = os.path.join(root, "vis_road.gmt")
            p_patch = os.path.join(root, "3ROAD.gmt")
            p_steep = os.path.join(root, "2CURB.gmt")
            _write_grid_rf2_gmt(p_phys, "road_1", lambda x, z: noisy(x, z, 0.0))
            _write_grid_rf2_gmt(p_vis, "ASPHALT01", lambda x, z: noisy(x, z, 0.0))
            _write_grid_rf2_gmt(p_patch, "road_ASPHALT04", lambda x, z: noisy(x, z, 0.005))
            _write_grid_rf2_gmt(p_steep, "road_CURB", lambda x, z: noisy(x, z, 0.0))
            y_patch_before = road_smooth._read_rf2_gmt_geom(p_patch)[3][:, 1].copy()
            y_steep_before = road_smooth._read_rf2_gmt_geom(p_steep)[3][:, 1].copy()
            exported = [
                {"id": "0:0", "mesh": "1ROAD", "gmt": "1ROAD.gmt", "physical": True, "render": False},
                {"id": "0:1", "mesh": "vis_road", "gmt": "vis_road.gmt", "physical": False, "render": True},
                {"id": "0:2", "mesh": "3ROAD", "gmt": "3ROAD.gmt", "physical": True, "render": True},
                {"id": "0:3", "mesh": "2CURB", "gmt": "2CURB.gmt", "physical": True, "render": True},
            ]
            mdata = {"meshes": [
                {"id": "0:0", "mesh": "1ROAD", "rf2_material": "road_1", "upward": 1.0},
                {"id": "0:1", "mesh": "vis_road", "rf2_material": "ASPHALT01", "upward": 1.0},
                {"id": "0:2", "mesh": "3ROAD", "rf2_material": "road_ASPHALT04", "upward": 1.0},
                {"id": "0:3", "mesh": "2CURB", "rf2_material": "road_CURB", "upward": 0.2},
            ]}
            st = road_smooth.smooth_staged_road_gmts(root, exported, mdata=mdata, sigma=2.0)
            self.assertEqual(st["meshes"], 1)
            self.assertLess(float(road_smooth._read_rf2_gmt_geom(p_phys)[3][:, 1].max()), 0.035)
            self.assertTrue(np.allclose(road_smooth._read_rf2_gmt_geom(p_patch)[3][:, 1], y_patch_before))
            self.assertTrue(np.allclose(road_smooth._read_rf2_gmt_geom(p_steep)[3][:, 1], y_steep_before))

    def test_split_double_sided_faces_preserves_back_side_and_drops_exact_dups(self):
        import mesh_coarsen

        verts = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (1.0, 1.0, 0.0)]
        uvs = [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (1.0, 1.0)]
        norms = [(0.0, 0.0, 1.0)] * 4
        single_faces = [(0, 1, 2), (1, 3, 2)]
        ov, ouv, of, on = mesh_coarsen.split_double_sided_faces(verts, uvs, single_faces, norms)
        self.assertIs(ov, verts)
        self.assertEqual(of, single_faces)

        ds_faces = [
            (0, 1, 2), (1, 3, 2),  # front
            (2, 3, 1), (2, 1, 0),  # back (opposite winding, shared indices)
            (1, 2, 0),             # exact same-winding cyclic dup -> drop
            (0, 0, 1),             # degenerate -> drop
        ]
        ov, ouv, of, on = mesh_coarsen.split_double_sided_faces(verts, uvs, ds_faces, norms)
        self.assertEqual(len(ov), 8)
        self.assertEqual(len(ouv), 8)
        self.assertEqual(len(on), 8)
        self.assertEqual(len(of), 4)
        self.assertEqual(of[:2], [(0, 1, 2), (1, 3, 2)])
        self.assertTrue(all(vi >= 4 for f in of[2:] for vi in f))
        tri_keys = [tuple(sorted(f)) for f in of]
        self.assertEqual(len(tri_keys), len(set(tri_keys)))
        for bi, (a, b, c) in enumerate(of[2:]):
            orig = ds_faces[2 + bi]
            for ci, oi in zip((a, b, c), orig):
                self.assertEqual(ov[ci], verts[oi])
                self.assertEqual(ouv[ci], uvs[oi])
                self.assertEqual(on[ci], norms[oi])

    def test_invisible_a2c_shadow_only_cutouts_and_shadow_bake(self):
        import gmt_rf1
        import shadow_bake

        # 1. Exact uint8 shadow threshold matching AC ksShadowGenAT (alpha/255 >= ksAlphaRef)
        self.assertEqual(bake_layers.shadow_alpha_ref_for({"props": {"ksAlphaRef": 0.01}}), 3)
        self.assertEqual(bake_layers.shadow_alpha_ref_for({"props": {"ksAlphaRef": 0.02}}), 6)
        self.assertEqual(bake_layers.shadow_alpha_ref_for({"props": {"ksAlphaRef": 0.005}}), 2)
        self.assertEqual(bake_layers.shadow_alpha_ref_for({"props": {"ksAlphaRef": 0.002}}), 1)
        self.assertEqual(bake_layers.shadow_alpha_ref_for({"props": {"ksAlphaRef": 0.0}}), 1)

        # 2. cutout_ref classifies ultra-low-alpha A2C shadow casters as INVISIBLE,
        #    while normal cutouts remain CUTOUT_REF.
        ra_shadow = _rgba(16, 16, rgb=(0.0, 0.0, 0.0), alpha=0.0)
        ra_shadow[:, 8:, 3] = 3.0 / 255.0
        nords_shadow = _rgba(16, 16, rgb=(0.0, 0.0, 0.0), alpha=0.0)
        nords_shadow[:, 8:, 3] = 9.0 / 255.0
        all_zero = _rgba(16, 16, rgb=(0.0, 0.0, 0.0), alpha=0.0)
        normal_tree = _rgba(16, 16, rgb=(0.15, 0.25, 0.1), alpha=0.0)
        normal_tree[:, 8:, 3] = 1.0

        with mock.patch.object(bake_layers, "dds_size", return_value=(16, 16)):
            with mock.patch.object(bake_layers, "to_rgba", return_value=ra_shadow):
                self.assertEqual(bake_layers.cutout_ref("tree_shadow.dds", ".", 3),
                                 bake_layers.INVISIBLE)
            with mock.patch.object(bake_layers, "to_rgba", return_value=nords_shadow):
                self.assertEqual(bake_layers.cutout_ref("nords_shadow.dds", ".", 5),
                                 bake_layers.INVISIBLE)
            with mock.patch.object(bake_layers, "to_rgba", return_value=all_zero):
                self.assertEqual(bake_layers.cutout_ref("empty.dds", ".", 128),
                                 bake_layers.INVISIBLE)
            with mock.patch.object(bake_layers, "to_rgba", return_value=normal_tree):
                self.assertEqual(bake_layers.cutout_ref("ratl_trees.dds", ".", 128),
                                 bake_layers.CUTOUT_REF)

        # 3. bake_layers.main() suppresses rendering, records shadow_only + shadow_alpha_ref,
        #    and does NOT inflate tree_shadow.dds into cutout_tex or alpha_ref.
        with tempfile.TemporaryDirectory() as work:
            tex_dir = os.path.join(work, "textures")
            os.makedirs(tex_dir)
            for fn in ("tree_shadow.dds", "empty_at.dds", "ratl_trees.dds"):
                with open(os.path.join(tex_dir, fn), "wb") as f:
                    f.write(b"DDS " + b"\x00" * 124)
            mm = {
                "track": "test_ra",
                "texture_files": {
                    "tree_shadow.dds": "tree_shadow.dds",
                    "empty_at.dds": "empty_at.dds",
                    "ratl_trees.dds": "ratl_trees.dds",
                },
                "meshes": [
                    {
                        "mesh": "TREESHADOWS",
                        "ac_material": "tree_shadows",
                        "rf2_material": "tree_shadows",
                        "shader": "ksPerPixelAT",
                        "render": True,
                        "alpha_test": True,
                        "transparent": False,
                        "cast_shadows": True,
                        "decal": False,
                        "backdrop": True,
                        "upward": 1.0,
                        "flatness": 1.0,
                        "textures": {"txDiffuse": "tree_shadow.dds"},
                        "props": {"ksAmbient": 0.0, "ksDiffuse": 0.0, "ksAlphaRef": 0.01},
                    },
                    {
                        "mesh": "EMPTY_MARKER",
                        "ac_material": "empty_at",
                        "rf2_material": "empty_at",
                        "shader": "ksPerPixelAT",
                        "render": True,
                        "alpha_test": True,
                        "transparent": False,
                        "cast_shadows": False,
                        "decal": False,
                        "upward": 0.0,
                        "flatness": 0.0,
                        "textures": {"txDiffuse": "empty_at.dds"},
                        "props": {"ksAmbient": 0.0, "ksDiffuse": 0.0, "ksAlphaRef": 0.5},
                    },
                    {
                        "mesh": "STYLEA",
                        "ac_material": "ratl_trees",
                        "rf2_material": "ratl_trees",
                        "shader": "ksTree",
                        "render": True,
                        "alpha_test": True,
                        "transparent": False,
                        "cast_shadows": True,
                        "decal": False,
                        "upward": 0.0,
                        "flatness": 0.0,
                        "textures": {"txDiffuse": "ratl_trees.dds"},
                        "props": {"ksAmbient": 0.16, "ksDiffuse": 0.16, "ksAlphaRef": 0.5},
                    },
                ],
            }
            mm_path = os.path.join(work, "material_map.json")
            with open(mm_path, "w", encoding="utf-8") as f:
                json.dump(mm, f)

            images = {
                "tree_shadow.dds": ra_shadow,
                "empty_at.dds": all_zero,
                "ratl_trees.dds": normal_tree,
            }

            def fake_to_rgba(path, tmp, w, h):
                return images[os.path.basename(path)].copy()

            def fake_write_dds(stem, rgb, alpha, out_dir, tmp, texconv, keep_coverage=None):
                return stem + ".dds"

            with mock.patch.object(bake_layers, "dds_size", return_value=(16, 16)), \
                    mock.patch.object(bake_layers, "to_rgba", side_effect=fake_to_rgba), \
                    mock.patch.object(bake_layers, "write_dds", side_effect=fake_write_dds), \
                    mock.patch.object(sys, "argv", ["bake_layers.py", work, "--jobs", "1"]):
                bake_layers.main()

            with open(mm_path, "r", encoding="utf-8") as f:
                out = json.load(f)

            self.assertEqual(out["invisible_cutouts"], ["empty_at", "tree_shadows"])
            self.assertEqual(out["shadow_alpha_ref"], {"tree_shadows": 3})
            self.assertNotIn("tree_shadows", out["alpha_ref"])
            self.assertNotIn("tree_shadows", out["cutout_tex"])
            self.assertNotIn("tree_shadows", out["no_alpha_test"])
            self.assertNotIn("tree_shadows", out["gradients"])
            self.assertEqual(out["alpha_ref"]["ratl_trees"], bake_layers.CUTOUT_REF)
            by_mesh = {m["mesh"]: m for m in out["meshes"]}
            self.assertFalse(by_mesh["TREESHADOWS"]["render"])
            self.assertFalse(by_mesh["TREESHADOWS"]["backdrop"])
            self.assertTrue(by_mesh["TREESHADOWS"].get("shadow_only"))
            self.assertFalse(by_mesh["EMPTY_MARKER"]["render"])
            self.assertFalse(by_mesh["EMPTY_MARKER"].get("shadow_only", False))
            self.assertTrue(by_mesh["STYLEA"]["render"])

        # 4. shadow_bake casts shadows from horizontal downward-facing shadow_only
        #    casters using shadow_cutouts (alpha_ref=3) without treating them as receivers.
        with tempfile.TemporaryDirectory() as stage:
            gmt_dir = os.path.join(stage, "gmt")
            maps_dir = os.path.join(stage, "maps")
            os.makedirs(gmt_dir)
            os.makedirs(maps_dir)

            # Write uncompressed 32-bit BGRA DDS: left half (u < 0.5) alpha=0, right half (u >= 0.5) alpha=3
            a_img = np.zeros((16, 16), dtype=np.float32)
            a_img[:, 8:] = 3.0 / 255.0
            rgb_img = np.zeros((16, 16, 3), dtype=np.float32)
            bake_layers.write_uncompressed_dds(
                os.path.join(maps_dir, "tree_shadow.dds"), rgb_img, a_img
            )

            # Ground receiver at Y=0: 2 vertices at X=-4 (left/clear) and X=+4 (right/shadowed)
            g_verts = [
                (-6.0, 0.0, -6.0), (-2.0, 0.0, -6.0), (-2.0, 0.0, 6.0), (-6.0, 0.0, 6.0),
                (2.0, 0.0, -6.0), (6.0, 0.0, -6.0), (6.0, 0.0, 6.0), (2.0, 0.0, 6.0),
            ]
            g_norms = [(0.0, 1.0, 0.0)] * 8
            g_uvs = [(0.0, 0.0)] * 8
            g_tris = [(0, 1, 2), (0, 2, 3), (4, 5, 6), (4, 6, 7)]
            with open(os.path.join(gmt_dir, "ground.gmt"), "wb") as f:
                f.write(gmt_rf1.make_mesh_rf1_gmt(
                    "ground", g_verts, g_norms, g_uvs, g_tris, texture="road.dds"
                ))

            # Horizontal downward-facing shadow_only canopy plane at Y=10 spanning X=[-10, 10]
            # with u=0 at X=-10 and u=1 at X=+10 (so X < 0 samples alpha=0, X > 0 samples alpha=3).
            # Shift slightly toward the sun direction so the shadow falls right on X in [-6, 6], Z in [-6, 6].
            sun_vec, *_ = shadow_bake.sun_direction(track_time="12:00")
            ox = float(sun_vec[0] / max(sun_vec[1], 0.1)) * 10.0
            oz = float(sun_vec[2] / max(sun_vec[1], 0.1)) * 10.0
            c_verts = [
                (-10.0 + ox, 10.0, -20.0 + oz),
                (10.0 + ox, 10.0, -20.0 + oz),
                (10.0 + ox, 10.0, 20.0 + oz),
                (-10.0 + ox, 10.0, 20.0 + oz),
            ]
            c_norms = [(0.0, -1.0, 0.0)] * 4
            c_uvs = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
            c_tris = [(0, 2, 1), (0, 3, 2)]  # downward-facing winding
            with open(os.path.join(gmt_dir, "TREESHADOWS.gmt"), "wb") as f:
                f.write(gmt_rf1.make_mesh_rf1_gmt(
                    "TREESHADOWS", c_verts, c_norms, c_uvs, c_tris, texture="tree_shadow.dds"
                ))

            ground_meta = {
                "render": True, "cast_shadows": False, "upward": 1.0,
                "ground_like": True, "track_surface": True, "rf2_material": "road",
            }
            caster_meta = {
                "render": False, "shadow_only": True, "cast_shadows": True,
                "alpha_test": True, "upward": 1.0, "decal": False, "backdrop": False,
                "rf2_material": "tree_shadows", "shader": "ksPerPixelAT",
                "props": {"ksAlphaRef": 0.01},
            }
            exported = [
                {"gmt": "ground.gmt", "render": True, "physical": False, "_meta": ground_meta},
                {"gmt": "TREESHADOWS.gmt", "render": False, "shadow_only": True,
                 "physical": False, "_meta": caster_meta},
            ]

            self.assertTrue(shadow_bake._is_bake_caster(caster_meta, exported[1], "baked", lambda m, r: False))
            self.assertTrue(shadow_bake._is_bake_caster(
                dict(caster_meta, backdrop=True), exported[1], "baked", lambda m, r: False
            ))
            self.assertFalse(shadow_bake._is_bake_receiver(caster_meta, exported[1], lambda m, r: False))
            # A regular non-shadow-only upward=1.0 mesh is still skipped as a caster.
            self.assertFalse(shadow_bake._is_bake_caster(
                dict(ground_meta, cast_shadows=True), exported[0], "baked", lambda m, r: False
            ))

            stats = shadow_bake.bake_staged_shadows(
                stage, exported, mode="baked", track_time="12:00",
                cutouts={}, shadow_cutouts={"tree_shadows": 3},
                is_tree_fn=lambda m, r: False, subdivide_max_edge=0.0,
                maps_dir=maps_dir,
            )
            self.assertEqual(stats["casters"], 1)
            self.assertEqual(stats["receivers"], 1)
            self.assertEqual(stats["verts_shadowed"], 4)

            parsed = shadow_bake._parse_rf1_gmt(os.path.join(gmt_dir, "ground.gmt"))
            dcol = parsed["meshes"][0]["dcolor"]
            # Left quad (under alpha=0 half) remains bright white (255)
            self.assertTrue(np.all(dcol[:4, :3] == 255))
            # Right quad (under alpha=3 >= ref 3 half) is darkened
            self.assertTrue(np.all(dcol[4:, :3] < 200))

            # 5. encrypt_assets tolerates pre_encrypt_hook removing shadow-only GMTs
            import ams_crypt
            encrypted_paths = []

            def fake_encrypt_exec(paths, exe, root=None):
                encrypted_paths.extend(paths)
                for p in paths:
                    with open(p, "rb") as rf:
                        raw = rf.read()
                    # Write minimal encrypted header recognized by crypt_info
                    hdr = ams_crypt.struct.pack(
                        "<QQ", ams_crypt.AMS_SIGNATURE ^ ams_crypt.AMS_KEY, ams_crypt.AMS_KEY
                    )
                    with open(p, "wb") as wf:
                        wf.write(hdr + raw)

            def remove_shadow_only(stage_root):
                os.remove(os.path.join(stage_root, "gmt", "TREESHADOWS.gmt"))

            with mock.patch.object(ams_crypt, "_library", return_value=None), \
                    mock.patch.object(ams_crypt, "_encryptor", return_value="rfactorcrypt.exe"), \
                    mock.patch.object(ams_crypt, "_encrypt_with_executable", side_effect=fake_encrypt_exec):
                n_enc = ams_crypt.encrypt_assets(
                    stage, pre_encrypt_hook=remove_shadow_only,
                )
            self.assertFalse(os.path.exists(os.path.join(gmt_dir, "TREESHADOWS.gmt")))
            self.assertEqual(n_enc, 2)  # ground.gmt + tree_shadow.dds
            self.assertFalse(any(os.path.basename(p) == "TREESHADOWS.gmt" for p in encrypted_paths))


if __name__ == "__main__":
    unittest.main()
