import os
import struct
import tempfile
import unittest

import finalize_track
import gmt_rf1
import steam_paths


def _make_dxt1_dds(c0, c1, idx=0):
    header = bytearray(128)
    header[0:4] = b"DDS "
    header[84:88] = b"DXT1"
    block = struct.pack("<HHI", c0, c1, idx)
    return bytes(header) + block


def _make_dxt5_dds(alpha_bytes, c0, c1, idx=0):
    header = bytearray(128)
    header[0:4] = b"DDS "
    header[84:88] = b"DXT5"
    block = alpha_bytes + struct.pack("<HHI", c0, c1, idx)
    return bytes(header) + block


class TrackBrightnessTests(unittest.TestCase):
    def test_config_default_and_validation(self):
        self.assertEqual(steam_paths.DEFAULT_TRACK_BRIGHTNESS, 0.0)
        self.assertEqual(steam_paths.TRACK_CONFIG_DEFAULTS["track_brightness"], 0.0)
        self.assertEqual(steam_paths.validate_track_brightness(-1.0), -1.0)
        self.assertEqual(steam_paths.validate_track_brightness("-0.25"), -0.25)
        self.assertEqual(steam_paths.validate_track_brightness(0.0), 0.0)
        self.assertEqual(steam_paths.validate_track_brightness("0.25"), 0.25)
        self.assertEqual(steam_paths.validate_track_brightness(1.0), 1.0)
        for bad in (-1.1, 1.1, "abc", True, float("nan")):
            with self.assertRaises(ValueError):
                steam_paths.validate_track_brightness(bad)

        with tempfile.TemporaryDirectory() as tmp:
            ini = os.path.join(tmp, "ac2ams1.ini")
            with open(ini, "w", encoding="utf-8") as f:
                f.write("[track]\ntrack_brightness=-0.35\n")
            cfg = steam_paths.load_config(tmp)
            self.assertAlmostEqual(cfg["track_brightness"], -0.35)
            self.assertEqual(cfg["track_brightness_source"], "ini")

    def test_gdb_lighting_colors_baseline_lift_and_darken(self):
        base = finalize_track.gdb_lighting_colors(ambient=192, sun=255, brightness=0.0)
        self.assertEqual(base["scn_amb"], (192, 192, 192))
        self.assertEqual(base["scn_sun"], (255, 255, 255))
        self.assertEqual(base["day_amb"], (165, 165, 170))
        self.assertEqual(base["day_sun"], (255, 250, 240))
        self.assertEqual(base["sunrise_amb"], (150, 150, 175))
        self.assertEqual(base["sunset_amb"], (171, 172, 190))

        full = finalize_track.gdb_lighting_colors(ambient=192, sun=255, brightness=1.0)
        self.assertEqual(full["scn_amb"], (255, 255, 255))
        self.assertEqual(full["day_amb"], (255, 255, 255))
        self.assertEqual(full["day_sun"], (255, 255, 255))
        self.assertEqual(full["sunrise_amb"], (225, 225, 235))
        self.assertEqual(full["sunset_amb"], (230, 230, 238))

        dark = finalize_track.gdb_lighting_colors(ambient=192, sun=255, brightness=-1.0)
        self.assertEqual(dark["scn_amb"], (96, 96, 96))
        self.assertEqual(dark["scn_sun"], (204, 204, 204))
        self.assertEqual(dark["day_amb"], (85, 85, 90))
        self.assertEqual(dark["day_sun"], (205, 200, 192))
        self.assertEqual(dark["sunrise_amb"], (80, 80, 95))
        self.assertEqual(dark["sunset_amb"], (90, 90, 102))

        sub = finalize_track.gdb_lighting_colors(ambient=192, sun=255, brightness=-0.25)
        for key in ("scn_amb", "scn_sun", "day_amb", "day_sun", "sunrise_amb", "sunset_amb"):
            for c_dark, c_sub, c_base in zip(dark[key], sub[key], base[key]):
                self.assertLessEqual(c_dark, c_sub)
                self.assertLessEqual(c_sub, c_base)

    def test_brighten_material_colors_positive_and_negative(self):
        cols = (
            0.4, 0.5, 0.6, 0.75,   # diffuse RGBA
            0.2, 0.3, 0.4, 0.85,   # ambient RGBA
            0.1, 0.1, 0.1, 1.0,    # specular RGBA
            0.0, 0.0, 0.0, 1.0,    # emissive RGBA
        )
        raw = struct.pack("<16f", *cols)
        self.assertEqual(gmt_rf1._brighten_material_colors(raw, 0.0), raw)

        mid = struct.unpack("<16f", gmt_rf1._brighten_material_colors(raw, 0.5))
        self.assertAlmostEqual(mid[0], 0.7, places=5)
        self.assertAlmostEqual(mid[3], 0.75, places=5)  # diffuse alpha preserved
        self.assertAlmostEqual(mid[4], 0.6, places=5)
        self.assertAlmostEqual(mid[7], 0.85, places=5)  # ambient alpha preserved
        self.assertAlmostEqual(mid[8], 0.1, places=5)   # specular unchanged
        self.assertAlmostEqual(mid[12], 0.0, places=5)  # emissive unchanged

        full = struct.unpack("<16f", gmt_rf1._brighten_material_colors(raw, 1.0))
        for i in (0, 1, 2, 4, 5, 6):
            self.assertAlmostEqual(full[i], 1.0, places=5)

        neg = struct.unpack("<16f", gmt_rf1._brighten_material_colors(raw, -0.25))
        self.assertAlmostEqual(neg[0], 0.3, places=5)
        self.assertAlmostEqual(neg[1], 0.375, places=5)
        self.assertAlmostEqual(neg[2], 0.45, places=5)
        self.assertAlmostEqual(neg[3], 0.75, places=5)  # diffuse alpha preserved
        self.assertAlmostEqual(neg[4], 0.15, places=5)
        self.assertAlmostEqual(neg[7], 0.85, places=5)  # ambient alpha preserved
        self.assertAlmostEqual(neg[8], 0.1, places=5)   # specular unchanged

        min_dark = struct.unpack("<16f", gmt_rf1._brighten_material_colors(raw, -1.0))
        for i in (0, 1, 2, 4, 5, 6):
            self.assertAlmostEqual(min_dark[i], 0.0, places=5)

    def test_brighten_dds_rgb565_preserves_alpha_and_dxt1_semantics(self):
        with tempfile.TemporaryDirectory() as tmp:
            # DXT1 opaque block (c0 > c1): brighten
            p1 = os.path.join(tmp, "opaque_up.dds")
            orig = _make_dxt1_dds(0x8410, 0x4208, idx=0x12345678)
            with open(p1, "wb") as f:
                f.write(orig)
            self.assertFalse(finalize_track.brighten_dds_rgb565(p1, 0.0))
            self.assertTrue(finalize_track.brighten_dds_rgb565(p1, 0.5))
            with open(p1, "rb") as f:
                out = f.read()
            nc0, nc1, _nidx = struct.unpack_from("<HHI", out, 128)
            self.assertGreater(nc0, nc1)  # stays opaque
            self.assertGreater(nc0, 0x8410)

            # DXT1 opaque block (c0 > c1): darken
            p1d = os.path.join(tmp, "opaque_down.dds")
            with open(p1d, "wb") as f:
                f.write(orig)
            self.assertTrue(finalize_track.brighten_dds_rgb565(p1d, -0.25))
            with open(p1d, "rb") as f:
                outd = f.read()
            dc0, dc1, _didx = struct.unpack_from("<HHI", outd, 128)
            self.assertGreater(dc0, dc1)  # stays opaque
            self.assertLess(dc0, 0x8410)
            self.assertLess(dc1, 0x4208)

            # DXT5 preserves 8-byte alpha block bit-for-bit on darkening
            p5 = os.path.join(tmp, "alpha.dds")
            alpha = b"\x01\x23\x45\x67\x89\xAB\xCD\xEF"
            with open(p5, "wb") as f:
                f.write(_make_dxt5_dds(alpha, 0x8410, 0x4208, idx=0xAAAAAAAA))
            self.assertTrue(finalize_track.brighten_dds_rgb565(p5, -0.5))
            with open(p5, "rb") as f:
                out5 = f.read()
            self.assertEqual(out5[128:136], alpha)
            nc0, nc1, nidx = struct.unpack_from("<HHI", out5, 136)
            self.assertLess(nc0, 0x8410)
            self.assertLess(nc1, 0x4208)
            self.assertEqual(nidx, 0xAAAAAAAA)

    def test_collect_diffuse_textures_excludes_helpers(self):
        with tempfile.TemporaryDirectory() as tmp:
            road_gmt = gmt_rf1.make_quad_rf1_gmt(
                "road_01",
                [(0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)],
                texture="asphalt.dds",
                mat_name="road_mat",
            )
            sky_gmt = gmt_rf1.make_quad_rf1_gmt(
                "skyboxi",
                [(0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)],
                texture="sky.dds",
                mat_name="sky_mat",
            )
            with open(os.path.join(tmp, "road_01.gmt"), "wb") as f:
                f.write(road_gmt)
            with open(os.path.join(tmp, "skyboxi.gmt"), "wb") as f:
                f.write(sky_gmt)
            found = gmt_rf1.collect_diffuse_textures(tmp)
            self.assertEqual(found, {"asphalt.dds"})


if __name__ == "__main__":
    unittest.main()
