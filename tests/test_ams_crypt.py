import os
import struct
import sys
import tempfile
import types
import unittest
from unittest import mock

import ac2ams1
import ams_crypt
import build_track
import convert_multiple_tracks
import finalize_track
import fix_textures
import gmt_rf1
import verify_install


def _make_rf2_gmt(name="mesh", shader="L2DIFFUSET0", textures=None,
                  mat_flags=0x68902003, blend=(2, 1)):
    """Build a minimal valid rF2 GMT v2.52 binary with 1 triangle (3 verts)."""
    if textures is None:
        textures = [("base.dds", 0x18, 1, 3, 0, 0)]

    nmesh = 1
    nface = 1
    nnorm = 1
    vcount = 3
    tcount = 3

    out = bytearray(gmt_rf1.RF2_HEADER_SIZE)
    struct.pack_into("<I", out, 4, 0x04000020)
    struct.pack_into("<3f", out, 0x0C8, -1.0, 0.0, -2.0)
    struct.pack_into("<3f", out, 0x0D4, 1.0, 3.0, 2.0)
    struct.pack_into("<f", out, 0x0E0, 5.0)
    struct.pack_into("<3f", out, 0x0E4, 0.0, 1.5, 0.0)
    struct.pack_into("<3f", out, 0x0F0, 0.0, 1.5, 0.0)
    struct.pack_into("<2f", out, 0x100, 0.0, 13000.0)
    out[0x17C:0x1BC] = gmt_rf1._pad_ascii(name, 64)
    out[0x1BC:0x1CC] = gmt_rf1.RF2_GMT_MAGIC

    moff = len(out)
    mesh = bytearray(gmt_rf1.RF2_MESH_SIZE)
    struct.pack_into("<10I", mesh, 0, 0x20004011, vcount, 0, tcount, 0, 0, 0, 0, 0, 0)
    out.extend(mesh)

    foff = len(out)
    out.extend(struct.pack("<4H2I4f", 0, 1, 2, 4, 0, 0, 0.0, 0.0, 0.0, 1.0))

    noff = len(out)
    out.extend(struct.pack("<3fI", 0.0, 1.0, 0.0, 1))

    voff = len(out)
    for vi in range(vcount):
        v = bytearray(gmt_rf1.RF2_VERTEX_SIZE)
        struct.pack_into("<6fI", v, 0, float(vi), 1.0, 2.0, 0.0, 1.0, 0.0, 0xFFFFFFFF)
        struct.pack_into("<6f", v, 40, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0)
        # Distinct UVs per channel so permutation is verifiable.
        struct.pack_into("<8f", v, 64,
                         0.1 + vi, 0.2,   # UV0
                         1.1 + vi, 1.2,   # UV1
                         2.1 + vi, 2.2,   # UV2
                         3.1 + vi, 3.2)   # UV3
        out.extend(v)

    toff = len(out)
    out.extend(struct.pack("<3H", 0, 1, 2))

    mat_off = len(out)
    out.extend(struct.pack("<I", 1))
    mat = bytearray(gmt_rf1.RF2_MAT_HEADER_SIZE)
    mat[0:64] = gmt_rf1._pad_ascii("mat0", 64)
    struct.pack_into("<I", mat, 64, mat_flags)
    struct.pack_into("<16f", mat, 68, *([0.5, 0.5, 0.5, 1.0] * 4))
    struct.pack_into("<2If", mat, 132, blend[0], blend[1], 10.0)
    mat[148:212] = gmt_rf1._pad_ascii(shader, 64)
    struct.pack_into("<I", mat, 256, len(textures))
    out.extend(mat)
    for tname, tflags, actor, action, stage, aref in textures:
        tex = bytearray(gmt_rf1.RF2_TEXTURE_SIZE)
        tex[0:64] = gmt_rf1._pad_ascii(tname, 64)
        struct.pack_into("<IiIIIfI", tex, 64, tflags, -1, 1, actor, action, 1.0, stage)
        struct.pack_into("<I", tex, 100, aref)
        out.extend(tex)

    struct.pack_into("<I", out, 0, mat_off - 4)
    struct.pack_into("<12I", out, 0x13C,
                     vcount, voff - 4, tcount, toff - 4,
                     nmesh, moff - 4, nface, foff - 4, nnorm, noff - 4, 0, voff - 4)
    return bytes(out)


class AmsCryptTests(unittest.TestCase):
    def test_reads_gsc_signature_from_ams_gmt_and_dds_headers(self):
        headers = (
            bytes.fromhex("e92405969fca1d4b0100000000000000"),
            bytes.fromhex("e8030dd7faa5960700270841656f8b4c"),
        )
        expected = (
            (ams_crypt.AMS_SIGNATURE, ams_crypt.AMS_KEY),
            (ams_crypt.AMS_SIGNATURE, 0x4C8B6F6541082700),
        )
        with tempfile.TemporaryDirectory() as root:
            for index, (header, pair) in enumerate(zip(headers, expected)):
                path = os.path.join(root, "%d.gmt" % index)
                with open(path, "wb") as f:
                    f.write(header)
                self.assertEqual(ams_crypt.crypt_info(path), pair)

    def test_encrypts_only_gmt_and_dds_assets(self):
        def encrypt_file(source, destination, key, signature):
            with open(source, "rb") as f:
                body = f.read()
            header = struct.pack("<QQ", signature ^ key, key)
            with open(destination, "wb") as f:
                f.write(header + body)

        fake_tools = types.SimpleNamespace(encrypt_file=encrypt_file)
        with tempfile.TemporaryDirectory() as root:
            gmt = os.path.join(root, "mesh.gmt")
            dds = os.path.join(root, "map.dds")
            tga = os.path.join(root, "unwrapped.tga")
            with open(gmt, "wb") as f:
                f.write(_make_rf2_gmt("mesh"))
            for path in (dds, tga):
                with open(path, "wb") as f:
                    f.write(b"asset")

            with mock.patch.dict(sys.modules, {"rfactortools": fake_tools}):
                count = ams_crypt.encrypt_assets(root)

            self.assertEqual(count, 2)
            self.assertEqual(ams_crypt.crypt_info(gmt),
                             (ams_crypt.AMS_SIGNATURE, ams_crypt.AMS_KEY))
            self.assertEqual(ams_crypt.crypt_info(dds),
                             (ams_crypt.AMS_SIGNATURE, ams_crypt.AMS_KEY))
            with open(gmt, "rb") as f:
                encrypted_gmt = f.read()
            body = encrypted_gmt[16:]
            self.assertTrue(gmt_rf1.is_rf1_gmt(body))
            self.assertEqual(body[4:8], b"\x20\x00\x00\x00")
            with open(tga, "rb") as f:
                self.assertEqual(f.read(), b"asset")

    def test_converts_rf2_gmt_to_ams1_rf1_layout_and_rejects_unknown(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "mesh.gmt")
            with open(path, "wb") as f:
                f.write(_make_rf2_gmt(
                    "1GRASS0",
                    shader="L2BUMPSPECMAPT0XT1",
                    textures=[
                        ("base.dds", 0x18, 1, 3, 0, 0),
                        ("detail.dds", 0x18, 1, 3, 1, 0),
                        ("spec.dds", 0x18, 2, 4, 2, 0),
                        ("bump.dds", 0x18, 5, 4, 3, 0),
                    ],
                ))

            ams_crypt._prepare_gmt_for_ams1(path)
            with open(path, "rb") as f:
                prepared = f.read()
            self.assertTrue(gmt_rf1.is_rf1_gmt(prepared))
            self.assertEqual(prepared[0x194:0x19B], b"1GRASS0")
            # Bump-mapped mesh sets tangent bit 0x04 and emits tangents.
            mflags = struct.unpack_from("<I", prepared, gmt_rf1.RF1_HEADER_SIZE)[0]
            self.assertEqual(mflags, 0x20004015)
            uv_off = struct.unpack_from("<I", prepared, gmt_rf1.RF1_HEADER_SIZE + 12)[0] + 4
            tan_off = struct.unpack_from("<I", prepared, gmt_rf1.RF1_HEADER_SIZE + 20)[0] + 4
            self.assertGreater(tan_off, uv_off)
            # UVs permuted from (base=0, detail=1, spec=2, bump=3) to (base=0, spec=2, bump=3, detail=1).
            uv0 = struct.unpack_from("<8f", prepared, uv_off)
            self.assertAlmostEqual(uv0[0], 0.1, places=5)
            self.assertAlmostEqual(uv0[2], 2.1, places=5)
            self.assertAlmostEqual(uv0[4], 3.1, places=5)
            self.assertAlmostEqual(uv0[6], 1.1, places=5)
            # L2 shader mapped to AMS1's L2BUMPSPECMAPT0MULT1CUSTOM.
            mat_off = struct.unpack_from("<I", prepared, 0)[0] + 4
            mflags_mat = struct.unpack_from("<I", prepared, mat_off + 4 + 64)[0]
            self.assertEqual(mflags_mat, 0x68900003)
            l2_shader = prepared[mat_off + 4 + 144 + 2 * 264 + 8:
                                 mat_off + 4 + 144 + 2 * 264 + 72].split(b"\x00", 1)[0]
            self.assertEqual(l2_shader, b"L2BUMPSPECMAPT0MULT1CUSTOM")

            # Idempotent on already-converted rF1 GMT v2.20.
            ams_crypt._prepare_gmt_for_ams1(path)
            with open(path, "rb") as f:
                self.assertEqual(f.read(), prepared)

            # Reject unknown GMT version.
            with open(path, "wb") as f:
                f.write(b"\x00" * 512)
            with self.assertRaisesRegex(RuntimeError, "unsupported GMT version"):
                ams_crypt._prepare_gmt_for_ams1(path)

    def test_preserves_alpha_reference_and_numpy_fallback_parity(self):
        rf2 = _make_rf2_gmt(
            "fence",
            shader="L2BUMPSPECMAPT0",
            textures=[
                ("fence.dds", 0x88, 1, 3, 0, 191),
                ("_flat_spec.dds", 0x08, 2, 4, 1, 0),
                ("_flat_nm.dds", 0x08, 5, 4, 2, 0),
            ],
        )
        fast = gmt_rf1.convert_rf2_to_rf1(rf2)
        with mock.patch.object(gmt_rf1, "_np", None):
            pure = gmt_rf1.convert_rf2_to_rf1(rf2)
        self.assertEqual(fast, pure)
        # Verify ColorKey alpha reference 191 survived on all 3 shader levels' diffuse texture.
        mat_off = struct.unpack_from("<I", fast, 0)[0] + 4
        tex0_off = mat_off + 4 + 144 + 3 * 264 + 32 + 4
        self.assertEqual(struct.unpack_from("<I", fast, tex0_off + 100)[0], 191)

    def test_rebuilds_swapped_face_normals_and_dominant_axis_flags(self):
        # Build a horizontal CW triangle whose true gMotor normal is (0, +1, 0)
        # (dominant axis 2), but feed it io_rf2_gmt_release's double-swapped
        # normal (0, 0, +1) and flag 4.
        rf2 = bytearray(_make_rf2_gmt("road"))
        (vcount, voff_rel, _tc, _to, _nm, _mo,
         _nf, foff_rel, _nn, noff_rel, _bc, _bo) = struct.unpack_from("<12I", rf2, 0x13C)
        voff, foff, noff = voff_rel + 4, foff_rel + 4, noff_rel + 4
        pts = ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0))
        for vi, (x, y, z) in enumerate(pts):
            struct.pack_into("<3f", rf2, voff + vi * gmt_rf1.RF2_VERTEX_SIZE, x, y, z)
        struct.pack_into("<H", rf2, foff + 6, 4)
        struct.pack_into("<3fI", rf2, noff, 0.0, 0.0, 1.0, 7)

        fast = gmt_rf1.convert_rf2_to_rf1(bytes(rf2))
        with mock.patch.object(gmt_rf1, "_np", None):
            pure = gmt_rf1.convert_rf2_to_rf1(bytes(rf2))
        self.assertEqual(fast, pure)

        _nm, _mo, nface, foff_r, nnorm, noff_r = struct.unpack_from("<6I", fast, 0x174)
        self.assertEqual((nface, nnorm), (1, 1))
        flg = struct.unpack_from("<H", fast, foff_r + 4 + 6)[0]
        cx, cy, cz, rad = struct.unpack_from("<4f", fast, foff_r + 4 + 16)
        nx, ny, nz, sg = struct.unpack_from("<3fI", fast, noff_r + 4)
        self.assertEqual(flg, 2)
        self.assertEqual(sg, 7)
        self.assertAlmostEqual(nx, 0.0, places=5)
        self.assertAlmostEqual(ny, 1.0, places=5)
        self.assertAlmostEqual(nz, 0.0, places=5)
        # FaceData centroid & bounding-sphere radius rebuilt from vertex geometry
        # (not triangle area 0.5, which is smaller than radius ~0.745356 on small triangles).
        self.assertAlmostEqual(cx, 1.0 / 3.0, places=5)
        self.assertAlmostEqual(cy, 0.0, places=5)
        self.assertAlmostEqual(cz, 1.0 / 3.0, places=5)
        expected_rad = ((2.0 / 3.0) ** 2 + (1.0 / 3.0) ** 2) ** 0.5
        self.assertAlmostEqual(rad, expected_rad, places=5)

    def test_deduplicates_vertices_and_remaps_triangles_and_faces(self):
        # 2-triangle quad (6 unshared verts -> 4 unique) + 1 vertex with flipped
        # tangent handedness at the same pos/normal/UV (must stay separate -> 5 unique).
        nmesh, nface, nnorm, vcount, tcount = 1, 2, 2, 7, 6
        out = bytearray(gmt_rf1.RF2_HEADER_SIZE)
        struct.pack_into("<I", out, 4, 0x04000020)
        struct.pack_into("<3f", out, 0x0C8, 0.0, 0.0, 0.0)
        struct.pack_into("<3f", out, 0x0D4, 1.0, 0.0, 1.0)
        struct.pack_into("<f", out, 0x0E0, 1.0)
        struct.pack_into("<2f", out, 0x100, 0.0, 1000.0)
        out[0x17C:0x1BC] = gmt_rf1._pad_ascii("quad", 64)
        out[0x1BC:0x1CC] = gmt_rf1.RF2_GMT_MAGIC

        moff = len(out)
        mesh = bytearray(gmt_rf1.RF2_MESH_SIZE)
        struct.pack_into("<10I", mesh, 0, 0x20004011, vcount, 0, tcount, 0, 0, 0, 0, 0, 0)
        out.extend(mesh)

        foff = len(out)
        out.extend(struct.pack("<4H2I4f", 0, 1, 2, 4, 0, 0, 0.3, 0.0, 0.3, 0.5))
        out.extend(struct.pack("<4H2I4f", 3, 4, 5, 4, 0, 1, 0.7, 0.0, 0.7, 0.5))

        noff = len(out)
        out.extend(struct.pack("<3fI", 0.0, 0.0, 1.0, 1))
        out.extend(struct.pack("<3fI", 0.0, 0.0, 1.0, 1))

        # Shared corners (0==3 and 2==4) have 1e-5 normal noise; vertex 6 has
        # flipped bitangent (opposite handedness) and must not merge with 0.
        vert_specs = [
            ((0.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0), (1.0, 0.0, 0.0, 0.0, 0.0, 1.0)),
            ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (1.0, 0.0), (1.0, 0.0, 0.0, 0.0, 0.0, 1.0)),
            ((1.0, 0.0, 1.0), (0.0, 1.0, 0.0), (1.0, 1.0), (1.0, 0.0, 0.0, 0.0, 0.0, 1.0)),
            ((0.0, 0.0, 0.0), (1e-5, 0.99999, -1e-5), (0.0, 0.0), (1.0, 0.0, 0.0, 0.0, 0.0, 1.0)),
            ((1.0, 0.0, 1.0), (-1e-5, 0.99999, 1e-5), (1.0, 1.0), (1.0, 0.0, 0.0, 0.0, 0.0, 1.0)),
            ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0), (0.0, 1.0), (1.0, 0.0, 0.0, 0.0, 0.0, 1.0)),
            ((0.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0), (1.0, 0.0, 0.0, 0.0, 0.0, -1.0)),
        ]
        voff = len(out)
        for pos, nrm, uv, tb in vert_specs:
            v = bytearray(gmt_rf1.RF2_VERTEX_SIZE)
            struct.pack_into("<6fI", v, 0, *pos, *nrm, 0xFFFFFFFF)
            struct.pack_into("<6f", v, 40, *tb)
            struct.pack_into("<8f", v, 64, uv[0], uv[1], uv[0], uv[1], uv[0], uv[1], uv[0], uv[1])
            out.extend(v)

        toff = len(out)
        out.extend(struct.pack("<6H", 0, 1, 2, 3, 4, 5))

        mat_off = len(out)
        out.extend(struct.pack("<I", 1))
        mat = bytearray(gmt_rf1.RF2_MAT_HEADER_SIZE)
        mat[0:64] = gmt_rf1._pad_ascii("mat0", 64)
        struct.pack_into("<I", mat, 64, 0x68900003)
        struct.pack_into("<16f", mat, 68, *([0.5, 0.5, 0.5, 1.0] * 4))
        struct.pack_into("<2If", mat, 132, 2, 1, 10.0)
        mat[148:212] = gmt_rf1._pad_ascii("L2BUMPSPECMAPT0", 64)
        struct.pack_into("<I", mat, 256, 3)
        out.extend(mat)
        for stage, tname in enumerate(("a.dds", "s.dds", "b.dds")):
            tex = bytearray(gmt_rf1.RF2_TEXTURE_SIZE)
            tex[0:64] = gmt_rf1._pad_ascii(tname, 64)
            struct.pack_into("<IiIIIfI", tex, 64, 0x18, -1, 1, 1, 3, 1.0, stage)
            out.extend(tex)

        struct.pack_into("<I", out, 0, mat_off - 4)
        struct.pack_into("<12I", out, 0x13C,
                         vcount, voff - 4, tcount, toff - 4,
                         nmesh, moff - 4, nface, foff - 4, nnorm, noff - 4, 0, voff - 4)
        rf2 = bytes(out)

        fast = gmt_rf1.convert_rf2_to_rf1(rf2)
        with mock.patch.object(gmt_rf1, "_np", None):
            pure = gmt_rf1.convert_rf2_to_rf1(rf2)
        self.assertEqual(fast, pure)

        _nm, moff_r, nf, foff_r, _nn, _no = struct.unpack_from("<6I", fast, 0x174)
        _mf, voff_r, _, _, _, _, new_vc, _, new_tc, toff_r = struct.unpack_from("<10I", fast, moff_r + 4)
        self.assertEqual((new_vc, new_tc), (5, 6))
        tris = struct.unpack_from("<6H", fast, toff_r + 4)
        self.assertEqual(tris, (0, 1, 2, 0, 2, 3))
        f0 = struct.unpack_from("<3H", fast, foff_r + 4)
        f1 = struct.unpack_from("<3H", fast, foff_r + 4 + gmt_rf1.FACE_SIZE)
        self.assertEqual((f0, f1), ((0, 1, 2), (0, 2, 3)))
        # Vertex positions after remapping match original corners exactly.
        for fi, orig_tri in enumerate(((0, 1, 2), (3, 4, 5))):
            new_tri = struct.unpack_from("<3H", fast, foff_r + 4 + fi * gmt_rf1.FACE_SIZE)
            for oi, ni in zip(orig_tri, new_tri):
                got_pos = struct.unpack_from("<3f", fast, voff_r + 4 + ni * gmt_rf1.RF1_VERTEX_SIZE)
                self.assertEqual(got_pos, vert_specs[oi][0])

    def test_encrypts_with_standalone_tool_when_package_is_unavailable(self):
        seen_cwd = []

        def run(command, **kwargs):
            cwd = kwargs.get("cwd")
            seen_cwd.append(cwd)
            for path in command[6:]:
                full = os.path.join(cwd, path) if cwd else path
                with open(full, "rb") as f:
                    body = f.read()
                header = struct.pack("<QQ", ams_crypt.AMS_SIGNATURE ^ 1, 1)
                with open(full, "wb") as f:
                    f.write(header + body)
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "mesh.gmt")
            with open(path, "wb") as f:
                f.write(_make_rf2_gmt("mesh"))

            with mock.patch.object(ams_crypt, "_library", return_value=None), \
                    mock.patch.object(ams_crypt, "_encryptor",
                                      return_value="rfactorcrypt.exe"), \
                    mock.patch.object(ams_crypt.subprocess, "run", side_effect=run):
                self.assertEqual(ams_crypt.encrypt_assets(root), 1)

            self.assertEqual(seen_cwd, [os.path.abspath(root)])
            self.assertEqual(ams_crypt.crypt_info(path),
                             (ams_crypt.AMS_SIGNATURE, ams_crypt.AMS_KEY))


class AmsFinalizeTests(unittest.TestCase):
    def test_install_populates_an_existing_empty_location(self):
        with tempfile.TemporaryDirectory() as root:
            stage = os.path.join(root, "stage")
            locations = os.path.join(root, "locations")
            dest = os.path.join(locations, "sample")
            os.makedirs(stage)
            os.makedirs(dest)
            with open(os.path.join(stage, "mesh.gmt"), "wb") as f:
                f.write(b"mesh")

            self.assertEqual(
                finalize_track.install_location(stage, locations, "sample"),
                dest)
            with open(os.path.join(dest, "mesh.gmt"), "rb") as f:
                self.assertEqual(f.read(), b"mesh")

    def test_install_keeps_existing_location_when_swap_is_blocked(self):
        with tempfile.TemporaryDirectory() as root:
            stage = os.path.join(root, "stage")
            locations = os.path.join(root, "locations")
            dest = os.path.join(locations, "sample")
            os.makedirs(stage)
            os.makedirs(dest)
            with open(os.path.join(stage, "new.txt"), "w") as f:
                f.write("new")
            with open(os.path.join(dest, "old.txt"), "w") as f:
                f.write("old")

            with mock.patch("finalize_track.os.replace",
                            side_effect=PermissionError("location is in use")):
                with self.assertRaises(PermissionError):
                    finalize_track.install_location(stage, locations, "sample")

            self.assertTrue(os.path.isfile(os.path.join(dest, "old.txt")))
            self.assertFalse(os.path.exists(os.path.join(dest, "new.txt")))
            self.assertEqual(os.listdir(locations), ["sample"])

    def test_long_layout_identifier_fits_ams_scene_filename_limit(self):
        venue = "targa_tas_21_s1_high_plains"
        layout = finalize_track.layout_identifier(venue)
        self.assertEqual(len(layout), finalize_track.MAX_LAYOUT_ID_LENGTH)
        self.assertLessEqual(len(layout + ".scn"), 23)
        self.assertEqual(layout, finalize_track.layout_identifier(venue))

        long_venue = "90sgdsp_kazekaeshi_touge_kazekaeshi_uphill"
        vdir = finalize_track.venue_dir_name(long_venue)
        self.assertLessEqual(len(vdir), finalize_track.MAX_VENUE_DIR_LENGTH)
        self.assertEqual(vdir, finalize_track.venue_dir_name(long_venue))
        self.assertEqual(finalize_track.venue_dir_name("90sgdsp_imosenotaki"), "90sgdsp_imosenotaki")

    def test_verifier_finds_short_scene_name_from_gdb(self):
        with tempfile.TemporaryDirectory() as root:
            layout_dir = os.path.join(root, "short_layout")
            os.makedirs(layout_dir)
            gdb = os.path.join(layout_dir, "short_layout.gdb")
            scene = os.path.join(layout_dir, "short_layout.scn")
            with open(gdb, "w") as f:
                f.write("short_layout\n")
            with open(scene, "w") as f:
                f.write("CUBEASF\n")
            self.assertEqual(verify_install.installed_scene_path(
                root, "long_venue_name"), scene)

    def test_requires_mas_archives_as_a_pair(self):
        with tempfile.TemporaryDirectory() as root:
            stage = os.path.join(root, "stage")
            os.makedirs(stage)
            with open(os.path.join(root, "sample.mas"), "wb") as f:
                f.write(b"mesh archive")
            with self.assertRaisesRegex(RuntimeError, "both sample.mas"):
                finalize_track.stage_mas_archives(root, stage, "sample")

    def test_track_preview_prefers_layout_map_and_skips_tiny_placeholders(self):
        def write_png_header(path, width, height):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            header = (
                b"\x89PNG\r\n\x1a\n"
                + struct.pack(">I", 13)
                + b"IHDR"
                + struct.pack(">II", width, height)
                + b"\x08\x06\x00\x00\x00"
            )
            with open(path, "wb") as f:
                f.write(header)

        with tempfile.TemporaryDirectory() as root:
            write_png_header(os.path.join(root, "map.png"), 800, 600)
            write_png_header(os.path.join(root, "ui", "nords", "preview.png"), 355, 200)
            write_png_header(os.path.join(root, "ui", "nords", "outline.png"), 365, 192)
            # Layout-specific outline beats root map when layout map is missing or tiny.
            write_png_header(os.path.join(root, "nords", "map.png"), 20, 20)
            self.assertEqual(
                build_track.track_preview(root, "nords"),
                os.path.join(root, "ui", "nords", "outline.png"),
            )
            # Full-size layout map beats outline and preview.
            write_png_header(os.path.join(root, "nords", "map.png"), 1579, 1244)
            self.assertEqual(
                build_track.track_preview(root, "nords"),
                os.path.join(root, "nords", "map.png"),
            )

    def test_stages_ams_menu_images_from_ac_track_map(self):
        import numpy as np

        seen_loading_canvas = {}

        def fake_texconv(command, **_kwargs):
            output_dir = command[command.index("-o") + 1]
            image_format = command[command.index("-ft") + 1].upper()
            src = command[-1]
            stem = os.path.splitext(os.path.basename(src))[0]
            out_path = os.path.join(output_dir, stem + "." + image_format)

            if image_format == "TGA":
                if "-w" in command and "-h" in command:
                    tw = int(command[command.index("-w") + 1])
                    th = int(command[command.index("-h") + 1])
                    src_img = finalize_track._read_tga_bgra(src)
                    ys = np.linspace(0, src_img.shape[0] - 1, th).astype(np.intp)
                    xs = np.linspace(0, src_img.shape[1] - 1, tw).astype(np.intp)
                    resized = src_img[np.ix_(ys, xs)]
                    finalize_track._write_tga_bgra(out_path, resized, bottom_up=False)
                else:
                    # Synthetic 200x400 RGBA track map: transparent border + bright vertical stripe
                    arr = np.zeros((400, 200, 4), dtype=np.uint8)
                    arr[40:360, 80:120, :3] = 255
                    arr[40:360, 80:120, 3] = 255
                    finalize_track._write_tga_bgra(out_path, arr, bottom_up=False)
            elif image_format == "JPG":
                seen_loading_canvas["img"] = finalize_track._read_tga_bgra(src)
                with open(out_path, "wb") as f:
                    f.write(b"\xff\xd8\xffJPG")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as root:
            preview = os.path.join(root, "map.png")
            layout_dir = os.path.join(root, "layout")
            os.makedirs(layout_dir)
            with open(preview, "wb") as f:
                f.write(b"png")

            with mock.patch.object(finalize_track.subprocess, "run",
                                   side_effect=fake_texconv):
                count = finalize_track.stage_menu_images(
                    preview, layout_dir, "sample_track", "texconv.exe")

            self.assertEqual(count, 2)
            # Loading screen canvas is 1920x1080, dark background, centered bright track.
            canvas = seen_loading_canvas["img"]
            self.assertEqual(canvas.shape, (1080, 1920, 4))
            self.assertLess(int(canvas[0, 0, 0]), 40)
            self.assertGreater(int(canvas[540, 960, 0]), 200)
            with open(os.path.join(layout_dir, "sample_track_loading.jpg"), "rb") as f:
                self.assertEqual(f.read(), b"\xff\xd8\xffJPG")

            # Mini TGA is 252x249 32-bit bottom-up RGBA with transparent corners and visible center.
            mini_path = os.path.join(layout_dir, "sample_trackmini.tga")
            with open(mini_path, "rb") as f:
                hdr = f.read(18)
            self.assertEqual(hdr[2], 2)
            self.assertEqual(struct.unpack_from("<HH", hdr, 12), (252, 249))
            self.assertEqual((hdr[16], hdr[17]), (32, 8))
            mini = finalize_track._read_tga_bgra(mini_path)
            self.assertEqual(int(mini[0, 0, 3]), 0)
            self.assertEqual(int(mini[124, 126, 3]), 255)

    def test_stages_ams_location_layout_and_references(self):
        with tempfile.TemporaryDirectory() as root:
            venue = "sample_track_name_that_exceeds_the_scene_filename_limit"
            venue_dir = finalize_track.venue_dir_name(venue)
            layout_id = finalize_track.layout_identifier(venue)
            out_dir = os.path.join(root, venue)
            gmt_dir = os.path.join(out_dir, "gmt")
            tex_dir = os.path.join(out_dir, "textures")
            os.makedirs(gmt_dir)
            os.makedirs(tex_dir)
            rows = []
            for name in ("xfinish", "xsector1", "xsector2"):
                filename = name + ".gmt"
                with open(os.path.join(gmt_dir, filename), "wb") as f:
                    f.write(b"mesh")
                rows.append({
                    "gmt": filename,
                    "mesh": name,
                    "physical": False,
                    "blend": False,
                    "radius": 1.0,
                })
            with open(os.path.join(gmt_dir, "exported.json"), "w") as f:
                import json
                json.dump(rows, f)
            with open(os.path.join(tex_dir, "road.dds"), "wb") as f:
                f.write(b"texture")
            with open(os.path.join(out_dir, venue + ".tdf"), "w") as f:
                f.write("[TRACKVARS]\n")
            for name in (venue + ".mas", venue + "MAP.mas"):
                with open(os.path.join(out_dir, name), "wb") as f:
                    f.write(b"mas archive")

            with mock.patch.object(
                    sys, "argv",
                    ["finalize_track.py", out_dir, "--install",
                     os.path.join(root, "install")]), \
                    mock.patch("ams_crypt.encrypt_assets", return_value=4), \
                    mock.patch("finalize_track.shutil.copytree",
                               side_effect=PermissionError("location is in use")):
                with self.assertRaises(SystemExit):
                    finalize_track.main()

            stage = os.path.join(out_dir, "ams1", venue_dir)
            layout = os.path.join(stage, layout_id)
            self.assertLessEqual(len(venue_dir), finalize_track.MAX_VENUE_DIR_LENGTH)
            self.assertTrue(os.path.isfile(os.path.join(stage, venue_dir + ".tdf")))
            self.assertTrue(os.path.isfile(os.path.join(stage, venue_dir + ".mas")))
            self.assertTrue(os.path.isfile(os.path.join(stage, venue_dir + "MAP.mas")))
            self.assertTrue(os.path.isfile(os.path.join(stage, "gmt", "xfinish.gmt")))
            self.assertTrue(os.path.isfile(os.path.join(stage, "maps", "road.dds")))
            scene_path = os.path.join(layout, layout_id + ".scn")
            self.assertLessEqual(len(os.path.basename(scene_path)), 23)
            with open(scene_path, encoding="utf-8") as f:
                scene = f.read()
            self.assertIn("Light=FDirect01", scene)
            self.assertIn("SearchPath=%s\\%s" % (venue_dir, layout_id), scene)
            self.assertIn("MASFile=%s.MAS" % venue_dir, scene)
            self.assertIn("MASFile=%sMAP.MAS" % venue_dir, scene)
            self.assertIn("SearchPath=%s\\gmt" % venue_dir, scene)
            with open(os.path.join(layout, layout_id + ".gdb"), encoding="utf-8") as f:
                database = f.read()
            self.assertTrue(database.startswith(layout_id + "\n"))
            self.assertIn("Filter Properties = StockV8 *", database)
            self.assertIn("GrandPrixName = %s" % finalize_track.ams1_menu_label(venue), database)
            self.assertIn("VenueName = %s" % finalize_track.ams1_menu_label(venue), database)
            self.assertTrue(finalize_track.ams1_menu_label(venue)[0].isupper())
            self.assertIn("SettingsFolder = %s" % venue_dir, database)
            self.assertIn("TerrainDataFile = ..\\%s.tdf" % venue_dir, database)

    def test_texture_target_size_halves_and_snaps_to_dx9_pow2(self):
        self.assertEqual(fix_textures.target_size(4096, 0.5), 2048)
        self.assertEqual(fix_textures.target_size(2048, 0.5), 1024)
        self.assertEqual(fix_textures.target_size(1024, 0.5), 512)
        self.assertEqual(fix_textures.target_size(600, 0.5), 512)
        self.assertEqual(fix_textures.target_size(124, 0.5), 64)
        self.assertEqual(fix_textures.target_size(8, 0.5), 4)
        self.assertEqual(fix_textures.target_size(4, 0.5), 4)
        self.assertEqual(fix_textures.target_size(4096, 1.0), 4096)
        self.assertEqual(fix_textures.target_size(600, 1.0), 1024)

    def test_texture_scale_min_size_is_inclusive_at_1024_and_excludes_512(self):
        # Default scale=1.0 keeps full resolution; min_size=1024 scales 1024+ when scale < 1.
        self.assertEqual(fix_textures.DEFAULT_SCALE, 1.0)
        self.assertEqual(fix_textures.target_dimensions(4096, 2048), (4096, 2048))
        self.assertEqual(fix_textures.target_dimensions(4096, 2048, 0.5, 1024), (2048, 1024))
        self.assertEqual(fix_textures.target_dimensions(1024, 1024, 0.5, 1024), (512, 512))
        self.assertEqual(fix_textures.target_dimensions(1024, 256, 0.5, 1024), (512, 128))
        self.assertEqual(fix_textures.target_dimensions(512, 512, 0.5, 1024), (512, 512))
        self.assertEqual(fix_textures.target_dimensions(512, 256, 0.5, 1024), (512, 256))
        self.assertEqual(fix_textures.target_dimensions(256, 256, 0.5, 1024), (256, 256))
        # Non-pow2 below threshold snaps to pow2 without downscaling.
        self.assertEqual(fix_textures.target_dimensions(600, 600, 0.5, 1024), (1024, 1024))
        # min_size=0 scales everything.
        self.assertEqual(fix_textures.target_dimensions(512, 512, 0.5, 0), (256, 256))

        # Destination floor: when texture_scale < 0.5 (e.g. 0.25 or 0.125),
        # scaled textures are not reduced below the largest pow2 < min_size
        # (512 for min_size=1024), while preserving aspect ratio.
        self.assertEqual(fix_textures.target_dimensions(4096, 4096, 0.25, 1024), (1024, 1024))
        self.assertEqual(fix_textures.target_dimensions(4096, 2048, 0.25, 1024), (1024, 512))
        self.assertEqual(fix_textures.target_dimensions(2048, 2048, 0.25, 1024), (512, 512))
        self.assertEqual(fix_textures.target_dimensions(2048, 512, 0.25, 1024), (512, 128))
        self.assertEqual(fix_textures.target_dimensions(1024, 1024, 0.25, 1024), (512, 512))
        self.assertEqual(fix_textures.target_dimensions(1024, 512, 0.25, 1024), (512, 256))
        self.assertEqual(fix_textures.target_dimensions(1024, 256, 0.25, 1024), (512, 128))
        self.assertEqual(fix_textures.target_dimensions(1024, 4, 0.25, 1024), (512, 4))
        self.assertEqual(fix_textures.target_dimensions(512, 512, 0.25, 1024), (512, 512))
        self.assertEqual(fix_textures.target_dimensions(2048, 2048, 0.125, 1024), (512, 512))
        self.assertEqual(fix_textures.target_dimensions(1024, 1024, 0.125, 1024), (512, 512))
        self.assertEqual(fix_textures.target_dimensions(512, 512, 0.25, 512), (256, 256))
        self.assertEqual(fix_textures.target_dimensions(1024, 1024, 0.25, 512), (256, 256))
        self.assertEqual(fix_textures.target_dimensions(1024, 1024, 0.25, 0), (256, 256))
        self.assertEqual(fix_textures.target_dimensions(512, 512, 0.25, 0), (128, 128))


class ConvertMultipleTracksTests(unittest.TestCase):
    def test_runs_all_lines_with_install_auto_and_skips_errors(self):
        calls = []

        def fake_run(command, **_kwargs):
            calls.append(command)
            if command[2].endswith("broken"):
                return types.SimpleNamespace(returncode=1)
            if command[2].endswith("oserror"):
                raise OSError("boom")
            return types.SimpleNamespace(returncode=0)

        with tempfile.TemporaryDirectory() as root:
            list_file = os.path.join(root, "tracks.txt")
            with open(list_file, "w", encoding="utf-8-sig") as f:
                f.write("\n")
                f.write("# comment\n")
                f.write(";orphan_layout\n")
                f.write("C:\\tracks\\alpha;\n")
                f.write("C:\\tracks\\broken;gp\n")
                f.write("C:\\tracks\\oserror;west\n")
                f.write("C:\\tracks\\beta;normal\n")
                f.write("C:\\tracks\\gamma\n")

            with mock.patch.object(convert_multiple_tracks.subprocess, "run",
                                   side_effect=fake_run):
                succeeded, skipped = convert_multiple_tracks.convert_file(list_file)

            self.assertEqual(len(succeeded), 3)
            self.assertEqual(len(skipped), 3)
            self.assertEqual(
                [c[2:] for c in calls],
                [
                    ["C:\\tracks\\alpha", "--install", "auto"],
                    ["C:\\tracks\\broken", "--install", "auto", "--layout", "gp"],
                    ["C:\\tracks\\oserror", "--install", "auto", "--layout", "west"],
                    ["C:\\tracks\\beta", "--install", "auto", "--layout", "normal"],
                    ["C:\\tracks\\gamma", "--install", "auto"],
                ],
            )


class StandaloneCliTests(unittest.TestCase):
    def test_cli_dispatches_build_track_and_convert_multiple_tracks(self):
        seen = []

        def fake_build():
            seen.append(("build", list(sys.argv)))
            return 0

        def fake_batch():
            seen.append(("batch", list(sys.argv)))
            return 0

        with mock.patch.object(build_track, "main", side_effect=fake_build), \
                mock.patch.object(convert_multiple_tracks, "main", side_effect=fake_batch):
            self.assertEqual(ac2ams1.main(["build_track", "C:\\track", "--hour", "10:00"]), 0)
            self.assertEqual(ac2ams1.main(["convert_multiple_tracks", "tracks.txt"]), 0)
            self.assertEqual(ac2ams1.main(["--stage", "build_track", "C:\\track2"]), 0)

        self.assertEqual(seen[0][0], "build")
        self.assertEqual(seen[0][1][1:], ["C:\\track", "--hour", "10:00"])
        self.assertEqual(seen[1][0], "batch")
        self.assertEqual(seen[1][1][1:], ["tracks.txt"])
        self.assertEqual(seen[2][0], "build")
        self.assertEqual(seen[2][1][1:], ["C:\\track2"])

    def test_cli_stage_dispatch_handles_script_only_modules(self):
        for stage in ("make_aiw", "make_cam"):
            self.assertEqual(ac2ams1.main(["--stage", stage, "--help"]), 0)

    def test_drag_and_drop_directory_and_batch_file(self):
        seen = []

        def fake_build():
            seen.append(("build", list(sys.argv)))
            return 0

        def fake_batch():
            seen.append(("batch", list(sys.argv)))
            return 0

        with tempfile.TemporaryDirectory() as root:
            single_track = os.path.join(root, "targa")
            multi_track = os.path.join(root, "nords")
            batch_file = os.path.join(root, "tracks.txt")
            os.makedirs(single_track)
            os.makedirs(multi_track)
            with open(os.path.join(multi_track, "models_endurance.ini"), "w") as f:
                f.write("")
            with open(os.path.join(multi_track, "models_nordschleife.ini"), "w") as f:
                f.write("")
            with open(batch_file, "w") as f:
                f.write(single_track + ";\n")

            with mock.patch.object(build_track, "main", side_effect=fake_build), \
                    mock.patch.object(convert_multiple_tracks, "main", side_effect=fake_batch), \
                    mock.patch.object(ac2ams1, "_pause_if_explorer"), \
                    mock.patch.object(sys.stdin, "isatty", return_value=True), \
                    mock.patch("builtins.input", return_value="2"):
                self.assertEqual(ac2ams1.main([single_track]), 0)
                self.assertEqual(ac2ams1.main([multi_track]), 0)
                self.assertEqual(ac2ams1.main([batch_file]), 0)

        self.assertEqual(seen[0][0], "build")
        self.assertEqual(seen[0][1][1:], [single_track])
        self.assertEqual(seen[1][0], "build")
        self.assertEqual(seen[1][1][1:], [multi_track, "--layout", "nordschleife"])
        self.assertEqual(seen[2][0], "batch")
        self.assertEqual(seen[2][1][1:], [batch_file])

    def test_load_config_reads_texture_scale_from_ini_and_validates(self):
        import steam_paths

        with tempfile.TemporaryDirectory() as root:
            # Missing ini falls back to defaults.
            cfg = steam_paths.load_config(root)
            self.assertFalse(cfg["exists"])
            self.assertEqual(cfg["texture_scale"], 1.0)
            self.assertEqual(cfg["texture_scale_source"], "default")
            self.assertEqual(cfg["texture_scale_min_size"], 1024)
            self.assertEqual(cfg["texture_scale_min_size_source"], "default")
            self.assertEqual(cfg["road_smoothness"], 0.5)
            self.assertEqual(cfg["road_smoothness_source"], "default")
            self.assertEqual(cfg["road_smooth_sigma"], 4.0)
            self.assertEqual(cfg["mesh_coarsening"], 0.0)
            self.assertEqual(cfg["mesh_coarsening_source"], "default")
            self.assertNotIn("strip_unused_gmt_data", cfg)
            self.assertEqual(cfg["track_shadows"], "baked")
            self.assertEqual(cfg["track_shadows_source"], "default")
            self.assertEqual(cfg["track_time"], "08:00")
            self.assertEqual(cfg["track_time_source"], "default")
            self.assertNotIn("road_smooth", cfg)

            # Partial ini marks only specified keys as read from ini.
            ini = os.path.join(root, "ac2ams1.ini")
            with open(ini, "w", encoding="utf-8") as f:
                f.write(
                    "[track]\n"
                    "texture_scale=0.25 # quarter\n"
                    "road_smoothness=0\n"
                    "mesh_coarsening=0.6\n"
                    "track_shadows=full\n"
                    "track_time=15:30\n"
                )
            cfg = steam_paths.load_config(root)
            self.assertTrue(cfg["exists"])
            self.assertEqual(cfg["texture_scale"], 0.25)
            self.assertEqual(cfg["texture_scale_source"], "ini")
            self.assertEqual(cfg["texture_scale_min_size"], 1024)
            self.assertEqual(cfg["texture_scale_min_size_source"], "default")
            self.assertEqual(cfg["road_smoothness"], 0.0)
            self.assertEqual(cfg["road_smoothness_source"], "ini")
            self.assertEqual(cfg["road_smooth_sigma"], 0.0)
            self.assertEqual(cfg["mesh_coarsening"], 0.6)
            self.assertEqual(cfg["mesh_coarsening_source"], "ini")
            self.assertEqual(cfg["track_shadows"], "full")
            self.assertEqual(cfg["track_shadows_source"], "ini")
            self.assertEqual(cfg["track_time"], "15:30")
            self.assertEqual(cfg["track_time_source"], "ini")

            # Legacy strip_unused_gmt_data in an old INI is safely ignored.
            with open(ini, "w", encoding="utf-8") as f:
                f.write("[track]\nstrip_unused_gmt_data=false\ntrack_shadows=off\n")
            cfg = steam_paths.load_config(root)
            self.assertEqual(cfg["track_shadows"], "off")
            self.assertNotIn("strip_unused_gmt_data", cfg)

            # Invalid track_time raises ValueError.
            for bad_time in ("25:00", "12:60", "noon", "8"):
                with open(ini, "w", encoding="utf-8") as f:
                    f.write("[track]\ntrack_time=%s\n" % bad_time)
                with self.assertRaises(ValueError):
                    steam_paths.load_config(root)

            # Uniform road_smoothness [0.0, 1.0] -> road_smooth_sigma [0.0, 8.0]
            # with arbitrary floating-point precision.
            self.assertEqual(steam_paths.road_smoothness_to_sigma(0.0), 0.0)
            self.assertEqual(steam_paths.road_smoothness_to_sigma(0.25), 2.0)
            self.assertEqual(steam_paths.road_smoothness_to_sigma(0.123456), 0.987648)
            self.assertEqual(steam_paths.road_smoothness_to_sigma(0.5), 4.0)
            self.assertEqual(steam_paths.road_smoothness_to_sigma(0.6), 4.8)
            self.assertEqual(steam_paths.road_smoothness_to_sigma(0.75), 6.0)
            self.assertEqual(steam_paths.road_smoothness_to_sigma(1.0), 8.0)
            with open(ini, "w", encoding="utf-8") as f:
                f.write("[track]\nroad_smoothness=0.62512345\n")
            cfg = steam_paths.load_config(root)
            self.assertAlmostEqual(cfg["road_smoothness"], 0.62512345, places=8)
            self.assertEqual(cfg["road_smooth_sigma"], 5.000988)

            # Full ini overrides both defaults.
            with open(ini, "w", encoding="utf-8") as f:
                f.write("[track]\ntexture_scale=0.75\ntexture_scale_min_size=512\n")
            cfg = steam_paths.load_config(root)
            self.assertTrue(cfg["exists"])
            self.assertEqual(cfg["texture_scale"], 0.75)
            self.assertEqual(cfg["texture_scale_source"], "ini")
            self.assertEqual(cfg["texture_scale_min_size"], 512)
            self.assertEqual(cfg["texture_scale_min_size_source"], "ini")

            # Out-of-range scale raises ValueError.
            with open(ini, "w", encoding="utf-8") as f:
                f.write("[track]\ntexture_scale=2.0\n")
            with self.assertRaises(ValueError):
                steam_paths.load_config(root)

            # Negative min size raises ValueError.
            with open(ini, "w", encoding="utf-8") as f:
                f.write("[track]\ntexture_scale_min_size=-1\n")
            with self.assertRaises(ValueError):
                steam_paths.load_config(root)

            # Out-of-range / non-finite road_smoothness raises ValueError.
            for bad in ("-0.1", "1.1", "nan", "inf"):
                with open(ini, "w", encoding="utf-8") as f:
                    f.write("[track]\nroad_smoothness=%s\n" % bad)
                with self.assertRaises(ValueError):
                    steam_paths.load_config(root)

            # Out-of-range / non-finite mesh_coarsening raises ValueError.
            for bad in ("-0.01", "1.01", "nan", "inf", "abc"):
                with open(ini, "w", encoding="utf-8") as f:
                    f.write("[track]\nmesh_coarsening=%s\n" % bad)
                with self.assertRaises(ValueError):
                    steam_paths.load_config(root)

            # Invalid boolean for preserve_road_brightness raises ValueError.
            for bad in ("maybe", "2", ""):
                with open(ini, "w", encoding="utf-8") as f:
                    f.write("[track]\npreserve_road_brightness=%s\n" % bad)
                with self.assertRaises(ValueError):
                    steam_paths.load_config(root)

            # Invalid track_shadows mode (including removed compact / baked_and_cars) raises ValueError.
            for bad in ("compact", "baked_and_cars", "ultra", "on", ""):
                with open(ini, "w", encoding="utf-8") as f:
                    f.write("[track]\ntrack_shadows=%s\n" % bad)
                with self.assertRaises(ValueError):
                    steam_paths.load_config(root)

    def test_patch_tdf_preserves_template_bump_defaults(self):
        import convert_track

        sample_tdf = (
            "[TRACKVARS]\n"
            "RoadBumpAmp=0.010\n"
            "RoadBumpLen=13.0\n"
            "RumbleBumpAmp=0.015\n"
            "RumbleBumpLen=8.0\n"
            "[FEEDBACK]\n"
            "Dry=1.00 Wet=0.80 BumpAmp=RoadBumpAmp BumpWavelen=RoadBumpLen\n"
            "Materials=road\n"
        )
        with tempfile.TemporaryDirectory() as root:
            tdf_path = os.path.join(root, "terrain.tdf")
            with open(tdf_path, "w", encoding="utf-8") as f:
                f.write(sample_tdf)

            patched, applied = convert_track.patch_tdf(tdf_path, {"road": 0.97}, ["road"])
            self.assertEqual(applied, {"road": 0.97})
            self.assertIn("Dry=0.970", patched)
            self.assertIn("RoadBumpAmp=0.010", patched)
            self.assertIn("RoadBumpLen=13.0", patched)
            self.assertIn("RumbleBumpAmp=0.015", patched)
            self.assertIn("RumbleBumpLen=8.0", patched)

    def test_road_smooth_preserves_slope_and_crest_while_damping_micro_bumps(self):
        import numpy as np
        import road_smooth

        # Build a 20m x 10m grid (0.5m spacing) with a smooth sloped hill + quadratic crest.
        xs = np.linspace(0.0, 20.0, 41)
        zs = np.linspace(0.0, 10.0, 21)
        gx, gz = np.meshgrid(xs, zs, indexing="ij")
        nx, nz = gx.shape
        # Exact quadratic surface: 5% slope + gentle crest + 2% banking.
        y_true = 0.05 * gx - 0.002 * (gx - 10.0) ** 2 + 0.02 * gz
        pos_clean = np.column_stack((gx.ravel(), y_true.ravel(), gz.ravel()))

        tris = []
        for i in range(nx - 1):
            for j in range(nz - 1):
                v00 = i * nz + j
                v10 = (i + 1) * nz + j
                v01 = i * nz + (j + 1)
                v11 = (i + 1) * nz + (j + 1)
                tris.append((v00, v10, v11))
                tris.append((v00, v11, v01))
        tris = np.array(tris, dtype=np.int64)

        # 0. sigma=0 disables smoothing completely (returns positions unchanged).
        sm_zero, st_zero = road_smooth.smooth_positions_mls(pos_clean, tris, sigma=0.0)
        self.assertEqual(st_zero["smoothed"], 0)
        self.assertTrue(np.array_equal(sm_zero, pos_clean))

        # 1. Clean quadratic hill/crest/banking must be reproduced with ~0 distortion
        #    at both default and large sigma.
        for s in (2.0, 5.0):
            sm_clean, _ = road_smooth.smooth_positions_mls(pos_clean, tris, sigma=s)
            self.assertLess(float(np.abs(sm_clean[:, 1] - pos_clean[:, 1]).max()), 1e-4)

        # 2. High-frequency +/-5mm micro-bumps must be strongly damped across the
        #    surface, and larger sigma must be strictly smoother (monotonic).
        rng = np.random.default_rng(42)
        noise = rng.normal(0.0, 0.005, size=len(pos_clean))
        pos_noisy = pos_clean.copy()
        pos_noisy[:, 1] += noise
        sm_2, stats = road_smooth.smooth_positions_mls(pos_noisy, tris, sigma=2.0)
        sm_4, _ = road_smooth.smooth_positions_mls(pos_noisy, tris, sigma=4.0)

        is_interior = (
            (gx.ravel() > 1.5) & (gx.ravel() < 18.5)
            & (gz.ravel() > 1.5) & (gz.ravel() < 8.5)
        )
        raw_err = float(np.std(pos_noisy[is_interior, 1] - pos_clean[is_interior, 1]))
        sm2_err = float(np.std(sm_2[is_interior, 1] - pos_clean[is_interior, 1]))
        sm4_err = float(np.std(sm_4[is_interior, 1] - pos_clean[is_interior, 1]))
        self.assertLess(sm2_err, raw_err * 0.4)
        self.assertLess(sm4_err, sm2_err)
        # Whole-mesh (including edges) should also be smoother at larger sigma.
        self.assertLess(
            float(np.std(sm_4[:, 1] - pos_clean[:, 1])),
            float(np.std(sm_2[:, 1] - pos_clean[:, 1])),
        )
        self.assertGreater(stats["smoothed"], 0)

        # 3. Overpass 6m above must not bleed into lower road even at large sigma.
        upper = pos_clean.copy()
        upper[:, 1] += 6.0
        both_pos = np.vstack((pos_clean, upper))
        both_tris = np.vstack((tris, tris + len(pos_clean)))
        for s in (2.0, 5.0):
            sm_both, _ = road_smooth.smooth_positions_mls(both_pos, both_tris, sigma=s)
            self.assertLess(float(np.abs(sm_both[:, 1] - both_pos[:, 1]).max()), 1e-4)


    def test_instance_identifier_caps_overlong_names_for_ams1(self):
        used = {"skyboxi", "clouds", "sky", "xpitin", "xpitout"}
        # Short and special names pass through unchanged.
        self.assertEqual(finalize_track.instance_identifier("xfinish", used), "xfinish")
        self.assertEqual(
            finalize_track.instance_identifier("a" * 31, used), "a" * 31
        )

        # Laguna Seca names that overflowed AMS1's 32-byte Instance buffer.
        long_names = [
            "pitstop__metal_fence_extruded_001_SUB0",
            "pitstop__metal_fence_extruded_001_SUB1",
            "corkscrew_traliccio_fili_001_SUB1",
            "ADV_corkscrew_mazda_coopertires_navidad_SUB0",
            "ADV_corkscrew_mazda_coopertires_navidad_SUB1",
        ]
        shortened = [finalize_track.instance_identifier(n, used) for n in long_names]
        for s in shortened:
            self.assertLessEqual(len(s), finalize_track.MAX_INSTANCE_NAME_LENGTH)
        self.assertEqual(len({s.casefold() for s in shortened}), len(long_names))

        # Deterministic without collision set.
        self.assertEqual(
            finalize_track.instance_identifier(long_names[0]),
            finalize_track.instance_identifier(long_names[0]),
        )

        # Duplicate short names get disambiguated when a used set is supplied.
        dup_used = set()
        first = finalize_track.instance_identifier("x" * 20, dup_used)
        second = finalize_track.instance_identifier("x" * 20, dup_used)
        self.assertNotEqual(first.casefold(), second.casefold())
        self.assertLessEqual(len(second), finalize_track.MAX_INSTANCE_NAME_LENGTH)

    def test_read_ini_and_cameras_tolerate_preamble_and_bom(self):
        import convert_track
        import make_cam

        with tempfile.TemporaryDirectory() as root:
            surf = os.path.join(root, "surfaces.ini")
            with open(surf, "wb") as f:
                f.write(
                    b"\xef\xbb\xbfV1.0\r\n"
                    b"[SURFACE_0]\r\n"
                    b"// comment\r\n"
                    b"KEY=ROAD\r\n"
                    b"FRICTION=0.97\r\n"
                )
            cp = convert_track.read_ini(surf)
            self.assertEqual(cp["SURFACE_0"]["KEY"], "ROAD")
            self.assertEqual(cp["SURFACE_0"]["FRICTION"], "0.97")

            cam = os.path.join(root, "cameras.ini")
            with open(cam, "wb") as f:
                f.write(
                    b"\xef\xbb\xbfV1.0\r\n"
                    b"[CAMERA_0]\r\n"
                    b"POSITION=1,2,3\r\n"
                    b"FORWARD=0,0,1\r\n"
                )
            cams = make_cam.read_cameras(root)
            self.assertEqual(len(cams), 1)
            self.assertEqual(cams[0]["pos"], [-1.0, 2.0, 3.0])

    def test_long_texture_filenames_stay_within_gmt_limit(self):
        import convert_track

        long_a = "veg_nurb_tree_pine_b_xlarge_background_002_diff_packmaskNEW.dds"
        long_b = "veg_nurb_tree_pine_b_xlarge_background_002_diff_packmaskOLD.dds"
        mapped = convert_track.texture_filenames([long_a, long_b, "short.dds"])
        self.assertEqual(mapped["short.dds"], "short.dds")
        for orig in (long_a, long_b):
            self.assertLessEqual(len(mapped[orig]), convert_track.MAX_TEX_FILENAME)
            self.assertTrue(mapped[orig].endswith(".dds"))
        self.assertNotEqual(mapped[long_a].lower(), mapped[long_b].lower())

        # Suffixes appended in bake_layers keep total filename <= MAX_TEX_FILENAME
        # while preserving the trailing suffix (_a102, _a102_d80, _baked, _base).
        stem = os.path.splitext(mapped[long_a])[0]
        for suf in ("_a102", "_a102_d80", "_baked", "_base", "_detail_nm"):
            out = convert_track.fit_tex_stem(stem, suf) + ".dds"
            self.assertLessEqual(len(out), convert_track.MAX_TEX_FILENAME)
            self.assertTrue(out.endswith(suf + ".dds"))

        # verify_install.read_gmt reads exact GMT texture entries (catching names
        # truncated before ".dds").
        with tempfile.TemporaryDirectory() as root:
            gmt_path = os.path.join(root, "trunc.gmt")
            trunc = "veg_nurb_tree_pine_b_xlarge_background_002_diff_packmaskNEW_a1"
            with open(gmt_path, "wb") as f:
                f.write(_make_rf2_gmt(
                    "tree",
                    shader="L2BUMPSPECMAPT0",
                    textures=[
                        (trunc, 0x88, 1, 3, 0, 191),
                        ("_flat_spec.dds", 0x08, 2, 4, 1, 0),
                        ("_flat_nm.dds", 0x08, 5, 4, 2, 0),
                    ],
                ))
            parsed = verify_install.read_gmt(gmt_path)
            self.assertIn(trunc.encode("ascii"), parsed["textures"])

    def test_kn5_reads_skinned_mesh_nodes(self):
        import kn5

        def kstr(s):
            b = s.encode("utf-8")
            return struct.pack("<I", len(b)) + b

        buf = bytearray(b"sc6969")
        buf += struct.pack("<II", 6, 0)  # version 6 + extra u32
        buf += struct.pack("<I", 0)      # 0 textures
        # 1 minimal material
        buf += struct.pack("<I", 1)
        buf += kstr("marshal_mat") + kstr("ksPerPixel")
        buf += struct.pack("<BBI", 0, 0, 0)
        buf += struct.pack("<II", 0, 0)  # 0 props, 0 textures
        # Root type=1 node with 1 skinned child (type=3)
        buf += struct.pack("<I", 1) + kstr("root") + struct.pack("<IB", 1, 1)
        buf += struct.pack("<16f", 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
        # Type=3 skinned mesh: cs, vis, tr BEFORE bones; ends at lod_out (no sphere/renderable)
        buf += struct.pack("<I", 3) + kstr("Marshall_02") + struct.pack("<IB", 0, 1)
        buf += struct.pack("<BBB", 1, 1, 0)  # cast_shadows, visible, transparent
        buf += struct.pack("<I", 1) + kstr("Hips") + struct.pack("<16f", *([0.0] * 16))
        buf += struct.pack("<I", 3)          # 3 vertices * 76 bytes
        for x in (0.0, 1.0, 2.0):
            buf += struct.pack("<3f3f2f3f4f4f",
                               x, 1.5, 0.0,       # pos
                               0.0, 1.0, 0.0,     # normal
                               0.25, 0.75,        # uv
                               1.0, 0.0, 0.0,     # tangent
                               1.0, 0.0, 0.0, 0.0,# bone weights
                               0.0, 0.0, 0.0, 0.0)# bone indices
        buf += struct.pack("<I3H", 3, 0, 1, 2)
        buf += struct.pack("<IIff", 0, 0, 0.0, 250.0)  # material_id, layer, lod_in, lod_out

        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "marshal.kn5")
            with open(path, "wb") as f:
                f.write(buf)
            k = kn5.KN5(path, geometry=True)
            self.assertEqual(k.consumed, k.size)
            skinned = [n for n in k.walk() if n.type == 3]
            self.assertEqual(len(skinned), 1)
            n = skinned[0]
            self.assertEqual((n.cast_shadows, n.visible, n.transparent, n.renderable), (1, 1, 0, 1))
            self.assertEqual(n.lod_out, 250.0)
            self.assertEqual(n.verts, [(0.0, 1.5, 0.0), (1.0, 1.5, 0.0), (2.0, 1.5, 0.0)])
            self.assertEqual(n.normals[0], (0.0, 1.0, 0.0))
            self.assertEqual(n.uvs[0], (0.25, 0.75))
            self.assertEqual(n.indices, (0, 1, 2))

    def test_reserved_null_texture_and_render_false_timing_and_collision(self):
        import json
        import convert_track

        mapped = convert_track.texture_filenames(["NULL.dds", "NONE.dds", "ok.dds"])
        self.assertEqual(mapped["NULL.dds"], "tex_null.dds")
        self.assertEqual(mapped["NONE.dds"], "tex_none.dds")
        self.assertEqual(mapped["ok.dds"], "ok.dds")

        mats = convert_track.Materials()
        self.assertEqual(mats.rf2_name("NULL", "NULL"), "mat_null")
        self.assertEqual(mats.rf2_name("NULL", "NULL", "wall"), "wall_NULL")

        # gmt_rf1 rewrites reserved NULL.dds texture record without error.
        rf2 = _make_rf2_gmt(
            "1WALL",
            shader="L2DIFFUSET0",
            textures=[("NULL.dds", 0x18, 1, 3, 0, 0)],
        )
        rf1 = gmt_rf1.convert_rf2_to_rf1(rf2)
        self.assertIn(b"tex_null.dds\x00", rf1)
        self.assertNotIn(b"NULL.dds\x00", rf1)

        # finalize_track emits Response=VEHICLE,TIMING for timing strips (which
        # omit "render") AND Render=False for collision-only shells.
        with tempfile.TemporaryDirectory() as root:
            venue = "sample_ra"
            out_dir = os.path.join(root, venue)
            gmt_dir = os.path.join(out_dir, "gmt")
            tex_dir = os.path.join(out_dir, "textures")
            os.makedirs(gmt_dir)
            os.makedirs(tex_dir)
            rows = [
                {"gmt": "xfinish.gmt", "mesh": "xfinish", "physical": True,
                 "timing": True, "tris": 2},
                {"gmt": "xsector1.gmt", "mesh": "xsector1", "physical": True,
                 "timing": True, "tris": 2},
                {"gmt": "xsector2.gmt", "mesh": "xsector2", "physical": True,
                 "timing": True, "tris": 2},
                {"gmt": "1WALL_001.gmt", "mesh": "1WALL_001", "physical": True,
                 "render": False, "tris": 4},
                {"gmt": "vis.gmt", "mesh": "vis", "physical": False,
                 "render": True, "tris": 2},
            ]
            for r in rows:
                with open(os.path.join(gmt_dir, r["gmt"]), "wb") as f:
                    f.write(b"mesh")
            with open(os.path.join(gmt_dir, "exported.json"), "w") as f:
                json.dump(rows, f)
            with open(os.path.join(out_dir, venue + ".tdf"), "w") as f:
                f.write("[TRACKVARS]\n")

            with mock.patch.object(sys, "argv", ["finalize_track.py", out_dir]), \
                    mock.patch("ams_crypt.encrypt_assets", return_value=3):
                finalize_track.main()

            scn_path = os.path.join(out_dir, "ams1", venue, venue, venue + ".scn")
            with open(scn_path, encoding="utf-8") as f:
                scene = f.read()
            self.assertIn("Instance=xfinish\n{\n  Render=False Change=False VisGroups=(32)\n"
                          "  MeshFile=xfinish.gmt CollTarget=True HATTarget=False\n"
                          "  Response=VEHICLE,TIMING\n}", scene)
            self.assertIn("Instance=1WALL_001\n{\n  Render=False Change=False\n"
                          "  MeshFile=1WALL_001.gmt CollTarget=True HATTarget=False\n}", scene)
            self.assertIn("Instance=vis\n{\n  MeshFile=vis.gmt CollTarget=False HATTarget=False ShadowReceiver=False\n}", scene)

    def test_fix_textures_reencodes_malformed_dds_byte_size(self):
        # 4x4 DXT5 with 3 mips should be 128 + 16*3 = 176 bytes; Road Atlanta's
        # embedded NULL.dds has 96 bytes of body (224 bytes total), causing AMS1
        # to fail loading it.
        self.assertEqual(fix_textures.expected_dds_bytes(4, 4, b"DXT5", 3), 176)
        self.assertEqual(fix_textures.expected_dds_bytes(4, 4, b"DXT1", 1), 136)
        self.assertEqual(fix_textures.expected_dds_bytes(4, 4, b"DXT1", 0), 136)

        hdr = bytearray(128)
        hdr[0:4] = b"DDS "
        struct.pack_into("<I", hdr, 4, 124)
        struct.pack_into("<I", hdr, 8, 0xA1007)
        struct.pack_into("<II", hdr, 12, 4, 4)
        struct.pack_into("<I", hdr, 20, 16)
        struct.pack_into("<I", hdr, 28, 3)
        struct.pack_into("<II", hdr, 76, 32, 0x4)
        hdr[84:88] = b"DXT5"
        struct.pack_into("<I", hdr, 108, 0x401008)

        seen_cmds = []

        def fake_run(cmd, **_kwargs):
            seen_cmds.append(cmd)
            out_dir = cmd[cmd.index("-o") + 1]
            with open(os.path.join(out_dir, "tex_null.dds"), "wb") as f:
                f.write(bytes(hdr) + bytes(48))
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as root:
            tex_dir = os.path.join(root, "textures")
            os.makedirs(tex_dir)
            bad = os.path.join(tex_dir, "tex_null.dds")
            with open(bad, "wb") as f:
                f.write(bytes(hdr) + bytes(96))  # 224 bytes instead of 176

            with mock.patch.object(sys, "argv", ["fix_textures.py", tex_dir, "--jobs", "1"]), \
                    mock.patch.object(fix_textures.subprocess, "run", side_effect=fake_run):
                fix_textures.main()

            self.assertEqual(len(seen_cmds), 1)
            self.assertEqual(os.path.getsize(bad), 176)

    def test_mesh_coarsening_role_classification_and_monotonic_ratios(self):
        import mesh_coarsen

        # Skipped roles: tiny meshes, backdrops, timing, non-rendered non-physical.
        self.assertIsNone(mesh_coarsen.classify_mesh_role(
            {"render": True, "physical": False, "tris": 32}))
        self.assertIsNone(mesh_coarsen.classify_mesh_role(
            {"render": True, "physical": False, "backdrop": True, "tris": 500}))
        self.assertIsNone(mesh_coarsen.classify_mesh_role(
            {"render": False, "physical": True, "timing": True, "tris": 500}))
        self.assertIsNone(mesh_coarsen.classify_mesh_role(
            {"render": False, "physical": False, "tris": 500}))

        # Active roles.
        self.assertEqual(
            mesh_coarsen.classify_mesh_role(
                {"render": False, "physical": True, "surface": "ROAD", "tris": 500}),
            "road_physical",
        )
        self.assertEqual(
            mesh_coarsen.classify_mesh_role(
                {"render": True, "physical": True, "surface": "GRASS", "tris": 500}),
            "road_physical",
        )
        self.assertEqual(
            mesh_coarsen.classify_mesh_role(
                {"render": False, "physical": True, "surface": "WALL", "tris": 500}),
            "collision_offtrack",
        )
        self.assertEqual(
            mesh_coarsen.classify_mesh_role(
                {"render": False, "physical": True, "surface": "GRASS", "tris": 500}),
            "collision_offtrack",
        )
        self.assertEqual(
            mesh_coarsen.classify_mesh_role(
                {"render": True, "physical": False, "decal": True, "tris": 500}),
            "road_physical",
        )
        self.assertEqual(
            mesh_coarsen.classify_mesh_role(
                {"render": True, "physical": False, "track_surface": True, "tris": 500}),
            "track_visual",
        )
        self.assertEqual(
            mesh_coarsen.classify_mesh_role(
                {"render": True, "physical": False, "track_surface": False, "tris": 500}),
            "scenery",
        )

        # Disabled at 0.0; strictly decreasing (stronger coarsening) as c -> 1.0.
        for role, expected_min in mesh_coarsen.ROLE_MIN_RATIO.items():
            self.assertEqual(mesh_coarsen.coarsen_ratio(0.0, role), 1.0)
            r25 = mesh_coarsen.coarsen_ratio(0.25, role)
            r50 = mesh_coarsen.coarsen_ratio(0.50, role)
            r75 = mesh_coarsen.coarsen_ratio(0.75, role)
            r100 = mesh_coarsen.coarsen_ratio(1.0, role)
            self.assertTrue(1.0 > r25 > r50 > r75 > r100 == expected_min)

        # Invalid coarsening values raise ValueError.
        for bad in (-0.1, 1.1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                mesh_coarsen.coarsen_ratio(bad, "scenery")

        # Early no-op guard returns input unchanged without needing Blender.
        v = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)]
        u = [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)]
        f = [(0, 1, 2)]
        n = [(0.0, 0.0, 1.0)] * 3
        self.assertEqual(mesh_coarsen.coarsen_geometry(v, u, f, n, 1.0), (v, u, f, n))
        self.assertEqual(mesh_coarsen.coarsen_geometry(v, u, f, n, 0.5), (v, u, f, n))

    def test_normal_dedup_scales_with_mesh_coarsening_and_preserves_creases(self):
        # 0.0 preserves legacy 500.0 quantization; higher coarsening loosens monotonically.
        self.assertEqual(gmt_rf1.normal_dedup_quant(0.0), gmt_rf1.DEFAULT_NORMAL_QUANT)
        q25 = gmt_rf1.normal_dedup_quant(0.25)
        q50 = gmt_rf1.normal_dedup_quant(0.50)
        q75 = gmt_rf1.normal_dedup_quant(0.75)
        q100 = gmt_rf1.normal_dedup_quant(1.0)
        self.assertTrue(gmt_rf1.DEFAULT_NORMAL_QUANT > q25 > q50 > q75 > q100 > 6.0)
        for bad in (-0.1, 1.1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                gmt_rf1.normal_dedup_quant(bad)

        # Build 3 vertices at the same (pos, uv):
        #   v0: normal (0, 1, 0)
        #   v1: normal tilted ~2.5 deg (sin=0.0436, cos=0.9990) -> smooth jitter
        #   v2: normal tilted 90 deg (1, 0, 0) -> hard architectural crease
        import math
        a = math.radians(2.5)
        verts = (
            struct.pack("<6f2I", 1.0, 2.0, 3.0, 0.0, 1.0, 0.0, 0xFFFFFFFF, 0)
            + struct.pack("<6f2I", 1.0, 2.0, 3.0, math.sin(a), math.cos(a), 0.0, 0xFFFFFFFF, 0)
            + struct.pack("<6f2I", 1.0, 2.0, 3.0, 1.0, 0.0, 0.0, 0xFFFFFFFF, 0)
        )
        uvs = struct.pack("<8f", 0.25, 0.75, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0) * 3

        # At coarsening=0.0 (K=500): all 3 remain separate (legacy behavior).
        q0 = gmt_rf1.normal_dedup_quant(0.0)
        _, _, _, vc0, _ = gmt_rf1._dedup_mesh_vertices(verts, uvs, None, 3, normal_quant=q0)
        self.assertEqual(vc0, 3)

        # At coarsening=1.0 (K~=7.16, ~8 deg): v0 and v1 merge, 90 deg crease v2 stays split!
        nv_fast, nu_fast, _, vc_fast, rm_fast = gmt_rf1._dedup_mesh_vertices(
            verts, uvs, None, 3, normal_quant=q100)
        self.assertEqual(vc_fast, 2)
        self.assertEqual(int(rm_fast[0]), int(rm_fast[1]))
        self.assertNotEqual(int(rm_fast[0]), int(rm_fast[2]))

        # NumPy and pure-Python paths must stay byte-for-byte identical.
        with mock.patch.object(gmt_rf1, "_np", None):
            nv_py, nu_py, _, vc_py, rm_py = gmt_rf1._dedup_mesh_vertices(
                verts, uvs, None, 3, normal_quant=q100)
        self.assertEqual((nv_fast, nu_fast, vc_fast, list(rm_fast)),
                         (nv_py, nu_py, vc_py, list(rm_py)))

    def test_billboard_card_thinning_spatial_uniformity_and_determinism(self):
        import mesh_coarsen

        # Role classification: only visual non-physical ksGrass / ksTree >= MIN_TRIS.
        self.assertEqual(
            mesh_coarsen.classify_billboard_role(
                {"render": True, "physical": False, "shader": "ksGrass", "tris": 200}),
            "grass_cards",
        )
        self.assertEqual(
            mesh_coarsen.classify_billboard_role(
                {"render": True, "physical": False, "shader": "ksTree", "tris": 200}),
            "tree_cards",
        )
        for skipped in (
            {"render": True, "physical": False, "shader": "ksPerPixelAT", "tris": 200},
            {"render": True, "physical": False, "shader": "ksGrass", "tris": 32},
            {"render": True, "physical": True, "shader": "ksGrass", "tris": 200},
            {"render": True, "physical": False, "shader": "ksTree", "backdrop": True, "tris": 200},
            {"render": True, "physical": False, "shader": "ksTree", "decal": True, "tris": 200},
        ):
            self.assertIsNone(mesh_coarsen.classify_billboard_role(skipped))

        # Monotonic keep ratios.
        for role, (min_keep, _max_c) in mesh_coarsen.BILLBOARD_ROLES.items():
            self.assertEqual(mesh_coarsen.billboard_keep_ratio(0.0, role), 1.0)
            k50 = mesh_coarsen.billboard_keep_ratio(0.5, role)
            k100 = mesh_coarsen.billboard_keep_ratio(1.0, role)
            self.assertTrue(1.0 > k50 > k100 == min_keep)

        # Build 10x10 grid of 100 disconnected 2-tri grass quads (200 tris).
        verts, uvs, faces, norms = [], [], [], []
        for gx in range(10):
            for gz in range(10):
                x0, z0 = gx * 5.0, gz * 5.0
                o = len(verts)
                verts.extend([
                    (x0, 0.0, z0), (x0 + 1.0, 0.0, z0),
                    (x0 + 1.0, 1.0, z0), (x0, 1.0, z0),
                ])
                uvs.extend([(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)])
                norms.extend([(0.0, 1.0, 0.0)] * 4)
                faces.extend([(o, o + 1, o + 2), (o, o + 2, o + 3)])

        # c=0.0 -> untouched
        self.assertEqual(
            mesh_coarsen.thin_billboard_cards(verts, uvs, faces, norms, 1.0),
            (verts, uvs, faces, norms),
        )
        # c=0.5 (keep=0.65) and c=1.0 (keep=0.30): deterministic & monotonic
        v50, u50, f50, n50 = mesh_coarsen.thin_billboard_cards(
            verts, uvs, faces, norms, mesh_coarsen.billboard_keep_ratio(0.5, "grass_cards"),
            max_comp_tris=16,
        )
        v100, u100, f100, n100 = mesh_coarsen.thin_billboard_cards(
            verts, uvs, faces, norms, mesh_coarsen.billboard_keep_ratio(1.0, "grass_cards"),
            max_comp_tris=16,
        )
        v100_b, u100_b, f100_b, n100_b = mesh_coarsen.thin_billboard_cards(
            verts, uvs, faces, norms, mesh_coarsen.billboard_keep_ratio(1.0, "grass_cards"),
            max_comp_tris=16,
        )
        self.assertEqual((v100, u100, f100, n100), (v100_b, u100_b, f100_b, n100_b))
        self.assertEqual(len(f50), 130)   # 65 quads * 2 tris
        self.assertEqual(len(f100), 60)   # 30 quads * 2 tris
        self.assertEqual(len(u100), len(v100))
        self.assertEqual(len(n100), len(v100))
        # Spatial uniformity: all 4 quadrants of the 10x10 grid retain cards.
        quads = [0, 0, 0, 0]
        for a, b, c in f100:
            cx = (v100[a][0] + v100[b][0] + v100[c][0]) / 3.0
            cz = (v100[a][2] + v100[b][2] + v100[c][2]) / 3.0
            q = (1 if cx >= 25.0 else 0) + (2 if cz >= 25.0 else 0)
            quads[q] += 1
        for count in quads:
            self.assertGreaterEqual(count, 10)  # each quadrant keeps >= 5 quads

        # Crossed 4-tri X-trees sharing center axis vertices stay whole (divisible by 4).
        xv, xu, xf, xn = [], [], [], []
        for k in range(40):
            x0, z0 = (k % 8) * 10.0, (k // 8) * 10.0
            o = len(xv)
            # Plane 1 + Plane 2 sharing center spine (x0, 0..4, z0)
            xv.extend([
                (x0 - 1.0, 0.0, z0), (x0, 0.0, z0), (x0, 4.0, z0), (x0 - 1.0, 4.0, z0),
                (x0, 0.0, z0), (x0 + 1.0, 0.0, z0), (x0 + 1.0, 4.0, z0), (x0, 4.0, z0),
            ])
            xu.extend([(0.0, 0.0), (0.5, 0.0), (0.5, 1.0), (0.0, 1.0)] * 2)
            xn.extend([(0.0, 1.0, 0.0)] * 8)
            xf.extend([
                (o, o + 1, o + 2), (o, o + 2, o + 3),
                (o + 4, o + 5, o + 6), (o + 4, o + 6, o + 7),
            ])
        _, _, xf50, _ = mesh_coarsen.thin_billboard_cards(
            xv, xu, xf, xn, 0.5, max_comp_tris=128)
        self.assertEqual(len(xf50), 80)  # 20 whole 4-tri X-trees kept
        self.assertEqual(len(xf50) % 4, 0)

    def test_strip_faces_on_non_collidable_gmts(self):
        rf2_buf = bytearray(_make_rf2_gmt(
            "scenery",
            shader="L2DIFFUSET0",
            textures=[("wall.dds", 0x18, 1, 3, 0, 0)],
        ))
        # Give vertex 2 a non-collinear Z so the triangle has non-zero area.
        voff = struct.unpack_from("<I", rf2_buf, 0x140)[0] + 4
        struct.pack_into("<3f", rf2_buf, voff + 2 * gmt_rf1.RF2_VERTEX_SIZE, 0.0, 1.0, 4.0)
        rf2 = bytes(rf2_buf)
        with_faces = gmt_rf1.convert_rf2_to_rf1(rf2, include_faces=True)
        no_faces = gmt_rf1.convert_rf2_to_rf1(rf2, include_faces=False)
        self.assertTrue(gmt_rf1.is_rf1_gmt(no_faces))

        # Check RF1 header at 0x174: nmesh, moff, nface, foff, nnorm, noff, unk, voff
        nm1, mo1, nf1, fo1, nn1, no1, _, vo1 = struct.unpack_from("<8I", with_faces, 0x174)
        nm0, mo0, nf0, fo0, nn0, no0, _, vo0 = struct.unpack_from("<8I", no_faces, 0x174)
        self.assertEqual((nm0, mo0), (nm1, mo1))
        self.assertGreater(nf1, 0)
        self.assertGreater(nn1, 0)
        self.assertEqual((nf0, fo0, nn0, no0), (0, 0, 0, 0))
        self.assertGreater(vo0, 0)
        expected_saved = nf1 * gmt_rf1.FACE_SIZE + nn1 * gmt_rf1.NORMAL_SIZE
        self.assertEqual(len(with_faces) - len(no_faces), expected_saved)

        # Mesh descriptor vertex/triangle counts and material table remain intact.
        m1 = struct.unpack_from("<10I", with_faces, gmt_rf1.RF1_HEADER_SIZE)
        m0 = struct.unpack_from("<10I", no_faces, gmt_rf1.RF1_HEADER_SIZE)
        self.assertEqual(m0[6], m1[6])  # new_vcount
        self.assertEqual(m0[8], m1[8])  # m_tcount
        mat_off0 = struct.unpack_from("<I", no_faces, 0)[0] + 4
        self.assertEqual(struct.unpack_from("<I", no_faces, mat_off0)[0], 1)

        # Pure-Python fallback parity with include_faces=False.
        with mock.patch.object(gmt_rf1, "_np", None):
            no_faces_py = gmt_rf1.convert_rf2_to_rf1(rf2, include_faces=False)
        self.assertEqual(no_faces, no_faces_py)

        # ams_crypt.encrypt_assets strips faces only on non-collidable GMTs.
        with tempfile.TemporaryDirectory() as root:
            phys_p = os.path.join(root, "1ROAD.gmt")
            vis_p = os.path.join(root, "tree.gmt")
            with open(phys_p, "wb") as f:
                f.write(rf2)
            with open(vis_p, "wb") as f:
                f.write(rf2)

            seen_flags = {}

            def fake_encrypt(src, dst, key, sig):
                with open(src, "rb") as fh:
                    raw = fh.read()
                _, _, nf, _, nn, _, _, _ = struct.unpack_from("<8I", raw, 0x174)
                seen_flags[os.path.basename(src)] = (nf, nn)
                with open(dst, "wb") as fh:
                    fh.write(struct.pack("<QQ", sig ^ key, key))

            fake_tools = types.SimpleNamespace(encrypt_file=fake_encrypt)
            with mock.patch.object(ams_crypt, "_library", return_value=fake_tools):
                ams_crypt.encrypt_assets(root, collidable_gmts={"1road.gmt"})

            self.assertGreater(seen_flags["1ROAD.gmt"][0], 0)
            self.assertEqual(seen_flags["tree.gmt"], (0, 0))

            # finalize_track infers FaceData/NormalData stripping from track_shadows.
            import json
            out_dir = os.path.join(root, "sample_strip")
            gmt_dir = os.path.join(out_dir, "gmt")
            os.makedirs(gmt_dir)
            rows = [
                {"gmt": "xfinish.gmt", "mesh": "xfinish", "physical": True, "timing": True, "tris": 2},
                {"gmt": "xsector1.gmt", "mesh": "xsector1", "physical": True, "timing": True, "tris": 2},
                {"gmt": "xsector2.gmt", "mesh": "xsector2", "physical": True, "timing": True, "tris": 2},
                {"gmt": "vis_road.gmt", "mesh": "vis_road", "physical": False, "render": True, "tris": 2},
                {"gmt": "tree.gmt", "mesh": "tree", "physical": False, "render": True, "tris": 2},
            ]
            for r in rows:
                with open(os.path.join(gmt_dir, r["gmt"]), "wb") as f:
                    f.write(b"mesh")
            with open(os.path.join(gmt_dir, "exported.json"), "w") as f:
                json.dump(rows, f)
            with open(os.path.join(out_dir, "material_map.json"), "w") as f:
                json.dump({"meshes": [
                    {"mesh": "vis_road", "render": True, "track_surface": True, "ground_like": True,
                     "rf2_material": "road_asph", "upward": 1.0},
                    {"mesh": "tree", "render": True, "shader": "ksTree", "alpha_test": True,
                     "rf2_material": "tree_01", "upward": 0.0},
                ]}, f)
            with open(os.path.join(out_dir, "sample_strip.tdf"), "w") as f:
                f.write("[TRACKVARS]\n")

            recorded = []

            def fake_encrypt_assets(stage, **kwargs):
                recorded.append((
                    kwargs.get("collidable_gmts"),
                    kwargs.get("drop_flat_tangents"),
                ))
                return 5

            with mock.patch("ams_crypt.encrypt_assets", side_effect=fake_encrypt_assets):
                with mock.patch.object(sys, "argv", ["finalize_track.py", out_dir, "--track-shadows", "baked"]):
                    finalize_track.main()
                with mock.patch.object(sys, "argv", ["finalize_track.py", out_dir, "--track-shadows", "full"]):
                    finalize_track.main()
                with mock.patch.object(sys, "argv", ["finalize_track.py", out_dir, "--track-shadows", "off"]):
                    finalize_track.main()

            # baked keeps ShadowReceiver=True visual road FaceData for live car shadows; strips tree FaceData
            self.assertIn("vis_road.gmt", recorded[0][0])
            self.assertNotIn("tree.gmt", recorded[0][0])
            self.assertIn("xfinish.gmt", recorded[0][0])
            self.assertTrue(recorded[0][1])
            # full keeps ShadowReceiver=True visual road FaceData too
            self.assertIn("vis_road.gmt", recorded[1][0])
            self.assertNotIn("tree.gmt", recorded[1][0])
            self.assertTrue(recorded[1][1])
            # off strips all non-collidable visual GMTs
            self.assertNotIn("vis_road.gmt", recorded[2][0])
            self.assertNotIn("tree.gmt", recorded[2][0])
            self.assertTrue(recorded[2][1])

            # MaxShadowRange=(500.00) is written to .scn in AMS1 modes.
            scn_path = os.path.join(out_dir, "ams1", "sample_strip", "sample_strip", "sample_strip.scn")
            with open(scn_path, encoding="utf-8") as sf:
                self.assertIn("MaxShadowRange=(500.00)", sf.read())

    def test_drop_flat_tangents_downgrades_dummy_bump_cutouts_to_diffuse(self):
        # Alpha-tested tree cutout with neutral _flat_spec.dds + _flat_nm.dds.
        flat_cutout = _make_rf2_gmt(
            "tree_card",
            shader="L2BUMPSPECMAPT0",
            textures=[
                ("tree_a128.dds", 0x88, 1, 3, 0, 191),
                ("_flat_spec.dds", 0x08, 2, 4, 1, 0),
                ("_flat_nm.dds", 0x08, 5, 4, 2, 0),
            ],
        )
        kept = gmt_rf1.convert_rf2_to_rf1(flat_cutout, drop_flat_tangents=False)
        dropped = gmt_rf1.convert_rf2_to_rf1(flat_cutout, drop_flat_tangents=True)

        # Kept version uses L2BUMPSPECMAPT0 with UVTangents; dropped uses L2DIFFUSET0 without tangents.
        m_kept = struct.unpack_from("<10I", kept, gmt_rf1.RF1_HEADER_SIZE)
        m_drop = struct.unpack_from("<10I", dropped, gmt_rf1.RF1_HEADER_SIZE)
        self.assertTrue(m_kept[0] & gmt_rf1.MESH_FLAG_TANGENTS)
        self.assertGreater(m_kept[5], 0)  # rf1_tan_rel > 0
        self.assertFalse(m_drop[0] & gmt_rf1.MESH_FLAG_TANGENTS)
        self.assertEqual(m_drop[5], 0)    # rf1_tan_rel == 0
        self.assertIn(b"L2DIFFUSET0\x00", dropped)
        self.assertNotIn(b"L2BUMPSPECMAPT0\x00", dropped)
        self.assertNotIn(b"_flat_nm.dds", dropped)
        self.assertNotIn(b"_flat_spec.dds", dropped)
        self.assertLess(len(dropped), len(kept))

        # ColorKey (0x80) and Alpha_Reference (191) are preserved on tree_a128.dds!
        tex_pos = dropped.index(b"tree_a128.dds\x00")
        tflags = struct.unpack_from("<I", dropped, tex_pos + 64)[0]
        aref = struct.unpack_from("<I", dropped, tex_pos + 100)[0]
        self.assertTrue(tflags & gmt_rf1.TEX_FLAG_COLOR_KEY)
        self.assertEqual(aref, 191)

        # Pure-Python fallback parity.
        with mock.patch.object(gmt_rf1, "_np", None):
            dropped_py = gmt_rf1.convert_rf2_to_rf1(flat_cutout, drop_flat_tangents=True)
        self.assertEqual(dropped, dropped_py)

        # Real normal map or real specular map MUST keep L2BUMPSPECMAPT0 + UVTangents!
        for spec_name, nm_name in (
            ("_flat_spec.dds", "bark_nm.dds"),
            ("metal_spec.dds", "_flat_nm.dds"),
        ):
            real_bump = _make_rf2_gmt(
                "real_bump",
                shader="L2BUMPSPECMAPT0",
                textures=[
                    ("base.dds", 0x18, 1, 3, 0, 0),
                    (spec_name, 0x08, 2, 4, 1, 0),
                    (nm_name, 0x08, 5, 4, 2, 0),
                ],
            )
            out = gmt_rf1.convert_rf2_to_rf1(real_bump, drop_flat_tangents=True)
            m = struct.unpack_from("<10I", out, gmt_rf1.RF1_HEADER_SIZE)
            self.assertTrue(m[0] & gmt_rf1.MESH_FLAG_TANGENTS)
            self.assertGreater(m[5], 0)
            self.assertIn(b"L2BUMPSPECMAPT0\x00", out)

    def test_write_dds_preserves_all_zero_alpha_for_cutout_textures(self):
        import numpy as np
        import bake_layers
        import steam_paths

        if not os.path.isfile(steam_paths.TEXCONV):
            self.skipTest("texconv.exe not installed")

        with tempfile.TemporaryDirectory() as root:
            tex_dir = os.path.join(root, "textures")
            tmp_dir = os.path.join(root, "tmp")
            os.makedirs(tex_dir)
            os.makedirs(tmp_dir)

            # Reproduces AC's marker_transparent.dds: bright magenta RGB, alpha=0 everywhere
            rgb = np.zeros((64, 64, 3), dtype=np.float32)
            rgb[:, :, 0] = 241.0 / 255.0
            rgb[:, :, 2] = 1.0
            alpha = np.zeros((64, 64), dtype=np.float32)

            src_name = bake_layers.write_dds(
                "marker_transparent", rgb, alpha, tex_dir, tmp_dir, steam_paths.TEXCONV
            )
            self.assertEqual(src_name, "marker_transparent.dds")

            # Remapping cut-out alpha with -keepcoverage must keep alpha=0 everywhere (not 255)
            out_name = bake_layers.coverage_copy(
                src_name, 128, tex_dir, tmp_dir, steam_paths.TEXCONV, rgb_scale=0.7
            )
            self.assertIsNotNone(out_name)
            dec = bake_layers.to_rgba(os.path.join(tex_dir, out_name), tmp_dir, 64, 64)
            self.assertIsNotNone(dec)
            self.assertEqual(float(dec[:, :, 3].max()), 0.0)
            dec_mip = bake_layers.to_rgba(os.path.join(tex_dir, out_name), tmp_dir, 16, 16)
            self.assertIsNotNone(dec_mip)
            self.assertEqual(float(dec_mip[:, :, 3].max()), 0.0)

    def test_ams_shadow_modes_receivers_and_lod_culling(self):
        road_meta = {
            "render": True, "cast_shadows": False, "decal": False, "backdrop": False,
            "alpha_test": False, "needs_blend": False, "shader": "ksPerPixel",
            "rf2_material": "road_asphalt", "ground_like": True, "upward": 1.0,
        }
        tree_meta = {
            "render": True, "cast_shadows": True, "decal": False, "backdrop": False,
            "alpha_test": True, "needs_blend": False, "shader": "ksTree",
            "rf2_material": "tree_01", "ground_like": False, "upward": 0.0,
        }
        hut_meta = {
            "render": True, "cast_shadows": True, "decal": False, "backdrop": False,
            "alpha_test": False, "needs_blend": False, "shader": "ksPerPixel",
            "rf2_material": "hut", "ground_like": False, "upward": 0.2,
        }
        cutouts = {"tree_01": 191}

        # Road receives shadows in baked/off/full; non-ground huts/trees never receive shadows.
        self.assertTrue(finalize_track.is_shadow_receiver(road_meta, {"render": True, "physical": True}, "baked"))
        self.assertTrue(finalize_track.is_shadow_receiver(road_meta, {"render": True, "physical": True}, "off"))
        self.assertTrue(finalize_track.is_shadow_receiver(road_meta, {"render": True, "physical": True}, "full"))
        self.assertFalse(finalize_track.is_shadow_receiver(tree_meta, {"render": True, "physical": False}, "baked"))
        self.assertFalse(finalize_track.is_shadow_receiver(hut_meta, {"render": True, "physical": False}, "baked"))
        self.assertFalse(finalize_track.is_shadow_receiver(hut_meta, {"render": True, "physical": False}, "full"))

        # baked / off do not assign static casters in shadow_caster();
        # dynamic bridge/structure casters are added separately.
        self.assertIsNone(finalize_track.shadow_caster(tree_meta, cutouts, mode="baked", radius=15.0, tris=200))
        self.assertIsNone(finalize_track.shadow_caster(hut_meta, cutouts, mode="baked", radius=15.0, tris=200))
        self.assertIsNone(finalize_track.shadow_caster(hut_meta, cutouts, mode="off", radius=15.0, tris=200))

        # Full enables size-adaptive Solid (64-512) and Texture (128-256) casters up to 200 m.
        self.assertEqual(finalize_track.shadow_caster(hut_meta, cutouts, mode="full", radius=10.0, tris=200), ("Solid", 64))
        self.assertEqual(finalize_track.shadow_caster(hut_meta, cutouts, mode="full", radius=20.0, tris=300), ("Solid", 128))
        self.assertEqual(finalize_track.shadow_caster(hut_meta, cutouts, mode="full", radius=40.0, tris=500), ("Solid", 256))
        self.assertEqual(finalize_track.shadow_caster(hut_meta, cutouts, mode="full", radius=85.0, tris=500), ("Solid", 512))
        self.assertEqual(finalize_track.shadow_caster(tree_meta, cutouts, mode="full", radius=18.0, tris=500), ("Texture", 128))
        self.assertEqual(finalize_track.shadow_caster(tree_meta, cutouts, mode="full", radius=40.0, tris=500), ("Texture", 256))
        self.assertIsNone(finalize_track.shadow_caster(tree_meta, cutouts, mode="full", radius=220.0, tris=500))

        # AMS1-tuned budgets & range.
        self.assertEqual(finalize_track.DEFAULT_MAX_SHADOW_RANGE, 500.0)
        self.assertEqual(finalize_track.MAX_SHADOW_RECEIVERS, 600)
        self.assertEqual(finalize_track.FULL_SHADOW_MAX_CASTERS, 300)

        # ShadowCaster and ShadowObject tag formatting support Static and Dynamic tuples.
        self.assertEqual(
            finalize_track.format_shadow_caster(("Solid", 256, "Dynamic")),
            "ShadowCaster=(Dynamic, Solid, 256, 256)",
        )
        self.assertEqual(
            finalize_track.format_shadow_caster(("Texture", 128)),
            "ShadowCaster=(Static, Texture, 128, 128)",
        )
        self.assertEqual(
            finalize_track.format_shadow_object(("Solid", 256, "Dynamic")),
            "ShadowObject=(Dynamic, Solid, 256, 256)",
        )

        # Distance LOD culling: grass=250m, tree=800m, small prop=600m, road=0 (full range).
        self.assertEqual(finalize_track.ams_lod_range(road_meta, {"physical": True, "radius": 20.0}), (0.0, 0.0))
        self.assertEqual(finalize_track.ams_lod_range(tree_meta, {"physical": False, "radius": 100.0}), (0.0, 800.0))
        self.assertEqual(finalize_track.ams_lod_range(hut_meta, {"physical": False, "radius": 15.0}), (0.0, 600.0))
        grass_meta = dict(tree_meta, shader="ksGrass")
        self.assertEqual(finalize_track.ams_lod_range(grass_meta, {"physical": False, "radius": 120.0}), (0.0, 250.0))

    def test_drops_degenerate_and_oversized_collision_faces_and_guards_helpers(self):
        # Case A: degenerate zero-area face is dropped (NumPy and pure-Python parity).
        degen = bytearray(_make_rf2_gmt("1ROAD_degen"))
        (_vc, voff_r, _tc, _to, _nm, _mo, _nf, _fo, _nn, noff_r, _bc, _bo) = struct.unpack_from("<12I", degen, 0x13C)
        voff, noff = voff_r + 4, noff_r + 4
        for vi, (x, y, z) in enumerate(((1.0, 2.0, 3.0), (5.0, 2.0, 3.0), (1.0, 2.0, 3.0))):
            struct.pack_into("<3f", degen, voff + vi * gmt_rf1.RF2_VERTEX_SIZE, x, y, z)
        struct.pack_into("<3fI", degen, noff, 0.0, 0.0, 0.0, 0)

        fast_d = gmt_rf1.convert_rf2_to_rf1(bytes(degen))
        with mock.patch.object(gmt_rf1, "_np", None):
            pure_d = gmt_rf1.convert_rf2_to_rf1(bytes(degen))
        self.assertEqual(fast_d, pure_d)
        _nm, _mo, nface_d, _fo, nnorm_d, _no = struct.unpack_from("<6I", fast_d, 0x174)
        self.assertEqual((nface_d, nnorm_d), (0, 0))

        # Case B: oversized triangle (80m x 40m) kept when max_face_span=None, dropped when 50.0.
        big = bytearray(_make_rf2_gmt("1GRASS_big"))
        for vi, (x, y, z) in enumerate(((0.0, 0.0, 0.0), (80.0, 0.0, 0.0), (0.0, 0.0, 40.0))):
            struct.pack_into("<3f", big, voff + vi * gmt_rf1.RF2_VERTEX_SIZE, x, y, z)

        kept = gmt_rf1.convert_rf2_to_rf1(bytes(big), max_face_span=None)
        self.assertEqual(struct.unpack_from("<I", kept, 0x17C)[0], 1)
        fast_b = gmt_rf1.convert_rf2_to_rf1(bytes(big), max_face_span=50.0)
        with mock.patch.object(gmt_rf1, "_np", None):
            pure_b = gmt_rf1.convert_rf2_to_rf1(bytes(big), max_face_span=50.0)
        self.assertEqual(fast_b, pure_b)
        _nm, _mo, nface_b, _fo, nnorm_b, _no = struct.unpack_from("<6I", fast_b, 0x174)
        self.assertEqual((nface_b, nnorm_b), (0, 0))

        # Case C: corrupted long needle sliver (>50m span, <10m altitude) is dropped
        # even when max_face_span=None (e.g. on 1ROAD_* / 1KERB_* meshes).
        sliver = bytearray(_make_rf2_gmt("1ROAD_sliver"))
        for vi, (x, y, z) in enumerate(((0.0, 1.0, 0.0), (200.0, 1.0, 200.0), (200.1, 1.0, 200.0))):
            struct.pack_into("<3f", sliver, voff + vi * gmt_rf1.RF2_VERTEX_SIZE, x, y, z)
        fast_s = gmt_rf1.convert_rf2_to_rf1(bytes(sliver), max_face_span=None)
        with mock.patch.object(gmt_rf1, "_np", None):
            pure_s = gmt_rf1.convert_rf2_to_rf1(bytes(sliver), max_face_span=None)
        self.assertEqual(fast_s, pure_s)
        self.assertEqual(struct.unpack_from("<I", fast_s, 0x17C)[0], 0)

        # Case D: barrier/offroad classification + finalize_track end-to-end.
        wall_row = {"gmt": "1WALL_01.gmt", "mesh": "1WALL_01", "physical": True,
                    "_meta": {"surface": "WALL", "rf2_material": "wall_collision"}}
        grass_row = {"gmt": "1GRASS_01.gmt", "mesh": "1GRASS_01", "physical": True,
                     "_meta": {"surface": "GRASS", "rf2_material": "gras_terrain"}}
        road_row = {"gmt": "1ROAD_01.gmt", "mesh": "1ROAD_01", "physical": True,
                    "_meta": {"surface": "ROAD", "rf2_material": "road_asphalt"}}
        self.assertTrue(finalize_track.is_barrier_row(wall_row))
        self.assertFalse(finalize_track.is_offroad_terrain_row(wall_row))
        self.assertFalse(finalize_track.is_barrier_row(grass_row))
        self.assertTrue(finalize_track.is_offroad_terrain_row(grass_row))
        self.assertFalse(finalize_track.is_barrier_row(road_row))
        self.assertFalse(finalize_track.is_offroad_terrain_row(road_row))

        def _rf2_with_tri(name, pts):
            buf = bytearray(_make_rf2_gmt(name))
            vo = struct.unpack_from("<I", buf, 0x140)[0] + 4
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            zs = [p[2] for p in pts]
            struct.pack_into("<3f", buf, 0x0C8, min(xs), min(ys), min(zs))
            struct.pack_into("<3f", buf, 0x0D4, max(xs), max(ys), max(zs))
            for vi, (x, y, z) in enumerate(pts):
                struct.pack_into("<3f", buf, vo + vi * gmt_rf1.RF2_VERTEX_SIZE, x, y, z)
            return bytes(buf)

        import json
        with tempfile.TemporaryDirectory() as root:
            venue = "hat_guard_ams"
            layout_id = finalize_track.layout_identifier(venue)
            out_dir = os.path.join(root, venue)
            gmt_dir = os.path.join(out_dir, "gmt")
            os.makedirs(gmt_dir)
            with open(os.path.join(out_dir, venue + ".tdf"), "w") as f:
                f.write("[TRACKVARS]\n")
            with open(os.path.join(out_dir, venue + ".AIW"), "w", encoding="utf-8") as f:
                f.write("[Waypoint]\nwp_pos=(0.0,0.0,0.0)\nwp_pos=(20.0,0.0,0.0)\n")

            small_tri = ((0.0, 0.0, 0.0), (4.0, 0.0, 0.0), (0.0, 0.0, 4.0))
            huge_tri = ((0.0, 0.0, 0.0), (120.0, 0.0, 0.0), (0.0, 0.0, 80.0))
            remote_tri = ((500.0, 0.0, 500.0), (504.0, 0.0, 500.0), (500.0, 0.0, 504.0))
            files_spec = [
                ("xfinish.gmt", "xfinish", True, True, small_tri),
                ("xsector1.gmt", "xsector1", True, True, small_tri),
                ("xsector2.gmt", "xsector2", True, True, small_tri),
                ("1ROAD_main.gmt", "1ROAD_main", True, False, huge_tri),
                ("1WALL_01.gmt", "1WALL_01", True, False, small_tri),
                ("1GRASS_near.gmt", "1GRASS_near", True, False, small_tri),
                ("1GRASS_far.gmt", "1GRASS_far", True, False, huge_tri),
                ("1TERRAIN_remote.gmt", "1TERRAIN_remote", True, False, remote_tri),
                ("skyboxi.gmt", "skyboxi", False, False, small_tri),
            ]
            rows = []
            for fname, mname, phys, timing, pts in files_spec:
                with open(os.path.join(gmt_dir, fname), "wb") as f:
                    f.write(_rf2_with_tri(mname, pts))
                rows.append({
                    "gmt": fname, "mesh": mname, "physical": phys,
                    "timing": timing, "blend": False, "radius": 10.0,
                })
            # Verify gmt_bbox_xz works for both rF2 v2.52 and rF1 v2.20 headers.
            remote_rf2_path = os.path.join(gmt_dir, "1TERRAIN_remote.gmt")
            self.assertEqual(gmt_rf1.gmt_bbox_xz(remote_rf2_path), (500.0, 504.0, 500.0, 504.0))
            rf1_bbox_path = os.path.join(root, "bbox_rf1.gmt")
            with open(remote_rf2_path, "rb") as src_f:
                remote_rf2_bytes = src_f.read()
            with open(rf1_bbox_path, "wb") as f:
                f.write(gmt_rf1.convert_rf2_to_rf1(remote_rf2_bytes))
            self.assertEqual(gmt_rf1.gmt_bbox_xz(rf1_bbox_path), (500.0, 504.0, 500.0, 504.0))

            with open(os.path.join(gmt_dir, "exported.json"), "w") as f:
                json.dump(rows, f)

            face_counts = {}

            def fake_encrypt(src, dst, key, sig):
                fc = gmt_rf1.rf1_gmt_face_count(src)
                if fc is not None:
                    face_counts[os.path.basename(src).lower()] = fc
                with open(dst, "wb") as fh:
                    fh.write(struct.pack("<QQ", sig ^ key, key))

            fake_tools = types.SimpleNamespace(encrypt_file=fake_encrypt)
            with mock.patch.object(ams_crypt, "_library", return_value=fake_tools), \
                    mock.patch.object(sys, "argv", ["finalize_track.py", out_dir]):
                finalize_track.main()

            stage = os.path.join(out_dir, "ams1", venue)
            with open(os.path.join(stage, layout_id, layout_id + ".scn"), encoding="utf-8") as f:
                scn = f.read()

            self.assertIn("MeshFile=1WALL_01.gmt CollTarget=True HATTarget=False", scn)
            self.assertIn("MeshFile=1ROAD_main.gmt CollTarget=True HATTarget=True", scn)
            self.assertEqual(face_counts["1road_main.gmt"], 1)
            self.assertIn("MeshFile=1GRASS_near.gmt CollTarget=True HATTarget=True", scn)
            self.assertEqual(face_counts["1grass_near.gmt"], 1)
            self.assertEqual(face_counts["1grass_far.gmt"], 0)
            self.assertIn("MeshFile=1GRASS_far.gmt CollTarget=False HATTarget=False", scn)
            self.assertIn("MeshFile=1TERRAIN_remote.gmt CollTarget=False HATTarget=False", scn)
            self.assertEqual(face_counts["1terrain_remote.gmt"], 0)
            self.assertTrue(os.path.isfile(os.path.join(stage, "gmt", "track_skyboxi.gmt")))
            self.assertIn("MeshFile=track_skyboxi.gmt", scn)

    def test_no_hardcoded_local_tool_paths_and_dist_tool_resolution(self):
        import ast
        import io
        import pathlib
        import re
        import check_setup
        import steam_paths

        # 1. Verify no production Python file encodes a hardcoded drive-letter local path.
        repo_root = pathlib.Path(steam_paths.__file__).resolve().parent
        drive_pat = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/]")
        offenders = []
        for py in sorted(repo_root.glob("*.py")):
            tree = ast.parse(py.read_text(encoding="utf-8", errors="replace"), filename=py.name)
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    if drive_pat.search(node.value):
                        offenders.append("%s:%d: %r" % (py.name, node.lineno, node.value))
        self.assertEqual(offenders, [], "Hardcoded local paths found:\n" + "\n".join(offenders))

        # 2. Running from dist (frozen) ALWAYS uses dist-local paths even if env vars are set.
        with tempfile.TemporaryDirectory() as tmp:
            dist_root = os.path.join(tmp, "my_dist")
            os.makedirs(dist_root)
            fake_env = {
                "AC2AMS_BLENDER": os.path.join(tmp, "external", "blender.exe"),
                "AC2AMS_TEXCONV": os.path.join(tmp, "external", "texconv.exe"),
                "AC2AMS_ENCRYPTOR": os.path.join(tmp, "external", "rfactorcrypt.exe"),
                "AC2AMS_AC_DIR": os.path.join(tmp, "external", "ac"),
                "AC2AMS_GAME_DIR": os.path.join(tmp, "external", "ams1"),
            }
            dist_paths = steam_paths.resolve_paths(app_root=dist_root, frozen=True, env=fake_env)
            self.assertTrue(dist_paths["IS_STANDALONE"])
            self.assertEqual(dist_paths["TOOLS_ROOT"], os.path.abspath(dist_root))
            self.assertEqual(dist_paths["BLENDER"], os.path.join(dist_root, "tools", "blender", "blender.exe"))
            self.assertEqual(dist_paths["BLENDER_STAGE"], os.path.join(dist_root, "tools", "blender_scripts", "blender_stage.py"))
            self.assertEqual(dist_paths["TEXCONV"], os.path.join(dist_root, "tools", "texconv", "texconv.exe"))
            self.assertEqual(dist_paths["ENCRYPTOR"], os.path.join(dist_root, "tools", "rfactortools", "rfactorcrypt.exe"))
            self.assertEqual(dist_paths["AC_DIR"], os.path.join(dist_root, "data", "ac"))
            self.assertEqual(dist_paths["AMS_DIR"], os.path.join(dist_root, "data", "ams1"))

            # 3. Running from Python directly gets all tools from <script_path>/dist/.
            src_root = os.path.join(tmp, "repo")
            os.makedirs(src_root)
            with open(os.path.join(src_root, "blender_stage.py"), "w", encoding="utf-8") as f:
                f.write("# stub\n")
            py_paths = steam_paths.resolve_paths(app_root=src_root, frozen=False, env={})
            expected_dist = os.path.join(src_root, "dist")
            self.assertFalse(py_paths["IS_STANDALONE"])
            self.assertEqual(py_paths["TOOLS_ROOT"], expected_dist)
            self.assertFalse(steam_paths.dist_ready(py_paths["TOOLS_ROOT"]))
            self.assertEqual(py_paths["BLENDER"], os.path.join(expected_dist, "tools", "blender", "blender.exe"))
            self.assertEqual(py_paths["TEXCONV"], os.path.join(expected_dist, "tools", "texconv", "texconv.exe"))
            self.assertEqual(py_paths["ENCRYPTOR"], os.path.join(expected_dist, "tools", "rfactortools", "rfactorcrypt.exe"))
            self.assertEqual(py_paths["AC_DIR"], os.path.join(expected_dist, "data", "ac"))
            self.assertEqual(py_paths["AMS_DIR"], os.path.join(expected_dist, "data", "ams1"))
            self.assertEqual(py_paths["BLENDER_STAGE"], os.path.join(src_root, "blender_stage.py"))

            # 4. check_setup requires build_dist.py to be run first when dist/ is missing.
            buf = io.StringIO()
            with mock.patch.object(steam_paths, "IS_STANDALONE", False), \
                    mock.patch.object(steam_paths, "TOOLS_ROOT", expected_dist), \
                    mock.patch.object(steam_paths, "AC_DIR", py_paths["AC_DIR"]), \
                    mock.patch.object(steam_paths, "AMS_DIR", py_paths["AMS_DIR"]), \
                    mock.patch.object(steam_paths, "TEXCONV", py_paths["TEXCONV"]), \
                    mock.patch.object(steam_paths, "ENCRYPTOR", py_paths["ENCRYPTOR"]), \
                    mock.patch.object(steam_paths, "APP_DIR", src_root), \
                    mock.patch.object(sys, "stdout", buf):
                ok = check_setup.check(need_blender=False)
            self.assertFalse(ok)
            self.assertIn("build_dist.py", buf.getvalue())

            # Once dist/tools and dist/data exist, dist_ready() is True.
            os.makedirs(os.path.join(expected_dist, "tools"))
            os.makedirs(os.path.join(expected_dist, "data"))
            self.assertTrue(steam_paths.dist_ready(expected_dist))

        # 5. _ignore_rfactortools strips unused GUI/Tcl/Tk/checksums while keeping CLI runtime.
        import build_dist
        skipped = build_dist._ignore_rfactortools(".", [
            "masunpack.exe", "rfactorcrypt.exe", "python33.dll", "library.zip",
            "rfactortools._crypt.pyd", "PIL._imaging.pyd", "COPYING.txt",
            "rfactortools-gui.exe", "minised-gui.exe", "maspack.exe",
            "checksums", "data", "tcl", "tk", "tcl85.dll", "tk85.dll", "_tkinter.pyd",
        ])
        for keep in ("masunpack.exe", "rfactorcrypt.exe", "python33.dll", "library.zip",
                     "rfactortools._crypt.pyd", "PIL._imaging.pyd", "COPYING.txt"):
            self.assertNotIn(keep, skipped)
        for drop in ("rfactortools-gui.exe", "minised-gui.exe", "maspack.exe",
                     "checksums", "data", "tcl", "tk", "tcl85.dll", "tk85.dll", "_tkinter.pyd"):
            self.assertIn(drop, skipped)

        # 6. release_dist_dir and create_release_archive build ac2ams1_YYYYMMDD.7z + sha256.
        import datetime
        import sha256sum
        with tempfile.TemporaryDirectory() as tmp:
            rel_dir = build_dist.release_dist_dir(tmp, today=datetime.date(2026, 11, 28))
            self.assertEqual(rel_dir, os.path.join(tmp, "ac2ams1_20261128"))
            os.makedirs(rel_dir)

            def fake_7z(cmd, cwd=None):
                with open(os.path.join(cwd, cmd[2]), "wb") as fh:
                    fh.write(b"fake-7z-payload")
                return types.SimpleNamespace(returncode=0)

            with mock.patch.object(build_dist.subprocess, "run", side_effect=fake_7z):
                archive_path, checksum_path, digest = build_dist.create_release_archive(rel_dir, "7z.exe")
            self.assertEqual(archive_path, os.path.join(tmp, "ac2ams1_20261128.7z"))
            self.assertEqual(checksum_path, os.path.join(tmp, "ac2ams1_20261128.7z.sha256.txt"))
            self.assertEqual(digest, sha256sum.sha256_file(archive_path))
            with open(checksum_path, encoding="utf-8") as f:
                self.assertEqual(f.read(), "%s  ac2ams1_20261128.7z\n" % digest)

    def test_csp_hidden_meshes_reads_ext_config_is_renderable_zero(self):
        import convert_track

        with tempfile.TemporaryDirectory() as tmp:
            track_dir = os.path.join(tmp, "sebring_test")
            ext_dir = os.path.join(track_dir, "extension")
            os.makedirs(ext_dir)
            with open(os.path.join(ext_dir, "ext_config.ini"), "w", encoding="utf-8") as f:
                f.write(
                    "[MESH_ADJUSTMENT_...]\n"
                    "MESHES = crowd_sit0, OBJ5_SUB0\n"
                    "IS_RENDERABLE = 0\n\n"
                    "[MESH_ADJUSTMENT_...]\n"
                    "MESHES = 1ROAD14?\n"
                    "IS_VISIBLE = false\n\n"
                    "[MESH_ADJUSTMENT_...]\n"
                    "ACTIVE = 0\n"
                    "MESHES = disabled_mesh\n"
                    "IS_RENDERABLE = 0\n\n"
                    "[MESH_ADJUSTMENT_...]\n"
                    "CONDITION = NIGHT_SMOOTH\n"
                    "MESHES = night_only_mesh\n"
                    "IS_RENDERABLE = 0\n"
                )
            mesh_rx, mat_rx = convert_track.csp_hidden_meshes(track_dir, tmp)
            self.assertEqual(mat_rx, [])
            self.assertTrue(any(rx.match("crowd_sit0") for rx in mesh_rx))
            self.assertTrue(any(rx.match("obj5_sub0") for rx in mesh_rx))
            self.assertTrue(any(rx.match("1ROAD149") for rx in mesh_rx))
            self.assertFalse(any(rx.match("disabled_mesh") for rx in mesh_rx))
            self.assertFalse(any(rx.match("night_only_mesh") for rx in mesh_rx))
            self.assertFalse(any(rx.match("1ROAD100") for rx in mesh_rx))

    def test_make_aiw_fallback_grid_starts(self):
        import make_aiw

        st = [((1.0, 0.0, 2.0), 0.1, "AC_START_0")]
        pt = [((3.0, 0.0, 4.0), 0.2, "AC_PIT_0"), ((5.0, 0.0, 6.0), 0.2, "AC_PIT_1")]
        hl = [((7.0, 0.0, 8.0), 0.3, "AC_HOTLAP_START_0")]
        wps = [(0.0, 0.0, float(i * 5), 6.0) for i in range(20)]

        # 1. Explicit AC_START wins when present.
        got, src = make_aiw.fallback_grid_starts(st, pits=pt, hotlaps=hl, wps=wps)
        self.assertIsNone(src)
        self.assertEqual(got, st)

        # 2. Missing AC_START falls back to AC_PIT (e.g. touge/drift tracks).
        got, src = make_aiw.fallback_grid_starts([], pits=pt, hotlaps=hl, wps=wps)
        self.assertEqual(src, "AC_PIT")
        self.assertEqual(got, pt)

        # 3. Missing AC_START and AC_PIT falls back to AC_HOTLAP_START.
        got, src = make_aiw.fallback_grid_starts([], pits=[], hotlaps=hl, wps=wps)
        self.assertEqual(src, "AC_HOTLAP_START")
        self.assertEqual(got, hl)

        # 4. Missing all markers synthesizes grid spots along waypoints.
        got, src = make_aiw.fallback_grid_starts([], pits=[], hotlaps=[], wps=wps)
        self.assertEqual(src, "waypoints")
        self.assertEqual(len(got), 8)
        self.assertEqual(got[0][0], (0.0, 0.0, 0.0))

        # 5. collect() captures AC_HOTLAP_START when hotlaps list is provided.
        ident = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 10.0, 2.0, 30.0, 1]
        node_pit = types.SimpleNamespace(type=1, name="AC_PIT_0", matrix=ident, parent=None, vertex_count=0)
        node_hl = types.SimpleNamespace(type=1, name="AC_HOTLAP_START_0", matrix=ident, parent=None, vertex_count=0)
        fake_kn5 = types.SimpleNamespace(walk=lambda: [node_pit, node_hl])
        collected_hl = []
        s_out, p_out, _r, _s = make_aiw.collect(fake_kn5, hotlaps=collected_hl)
        self.assertEqual(s_out, [])
        self.assertEqual(len(p_out), 1)
        self.assertEqual(len(collected_hl), 1)
        self.assertEqual(collected_hl[0][2], "AC_HOTLAP_START_0")

    def test_node_is_renderable_honors_active_flag_and_ancestors(self):
        import convert_track
        import kn5

        placement = kn5.Node()
        placement.name = "__placement__"
        self.assertEqual(placement.active, 1)

        root = kn5.Node()
        root.name = "root"
        root.parent = placement

        road_vis = kn5.Node()
        road_vis.name = "polySurface10_SUB0"
        road_vis.visible = 1
        road_vis.renderable = 1
        road_vis.active = 1
        road_vis.parent = root
        self.assertTrue(convert_track.node_is_renderable(road_vis))

        # Invisible AC physics meshes (1ROAD/1WALL) often use active=0 with visible=1, renderable=1.
        phys_road = kn5.Node()
        phys_road.name = "1ROAD"
        phys_road.visible = 1
        phys_road.renderable = 1
        phys_road.active = 0
        phys_road.parent = root
        self.assertFalse(convert_track.node_is_renderable(phys_road))

        # Inactive ancestor hides child meshes.
        hidden_group = kn5.Node()
        hidden_group.name = "hidden_colliders"
        hidden_group.active = 0
        hidden_group.parent = root
        child = kn5.Node()
        child.name = "1WALL"
        child.visible = 1
        child.renderable = 1
        child.active = 1
        child.parent = hidden_group
        self.assertFalse(convert_track.node_is_renderable(child))

        # AC_* marker nodes and visible=0 / renderable=0 remain non-renderable.
        marker = kn5.Node()
        marker.name = "AC_PIT_0"
        marker.visible = 1
        marker.renderable = 1
        marker.active = 1
        marker.parent = root
        self.assertFalse(convert_track.node_is_renderable(marker))

    def test_make_aiw_select_pit_cluster_picks_single_area_and_caps_pitspots(self):
        import math
        import make_aiw

        # Two separate highway parking lots 1.5 km apart: 70 stalls + 20 stalls.
        boxes, lane = [], []
        for i in range(70):
            x = float(i * 6)
            boxes.append((x, 0.0, 0.0, 0.0))
            lane.append((x, 0.0, 7.0, 0.0))
        for i in range(20):
            x = 1500.0 + float(i * 6)
            boxes.append((x, 0.0, 500.0, 0.0))
            lane.append((x, 0.0, 507.0, 0.0))

        sel_b, sel_l, n_clusters = make_aiw.select_pit_cluster(boxes, lane)
        self.assertEqual(n_clusters, 2)
        self.assertEqual(len(sel_b), make_aiw.MAX_PIT_SPOTS)
        self.assertEqual(len(sel_l), make_aiw.MAX_PIT_SPOTS)
        # Every stall must come from the largest cluster (x < 500) with smooth steps.
        self.assertTrue(all(p[0] < 500.0 for p in sel_l))
        max_step = max(
            math.hypot(sel_l[i + 1][0] - sel_l[i][0], sel_l[i + 1][2] - sel_l[i][2])
            for i in range(len(sel_l) - 1)
        )
        self.assertLessEqual(max_step, 10.0)

        # Vertically stacked decks at the same XZ stay in separate clusters.
        deck_b = [(float(i * 6), 0.0, 0.0, 0.0) for i in range(6)] + [
            (float(i * 6), 12.0, 0.0, 0.0) for i in range(4)
        ]
        deck_l = [(float(i * 6), 0.0, 7.0, 0.0) for i in range(6)] + [
            (float(i * 6), 12.0, 7.0, 0.0) for i in range(4)
        ]
        sb, sl, nc = make_aiw.select_pit_cluster(deck_b, deck_l)
        self.assertEqual(nc, 2)
        self.assertEqual(len(sl), 6)
        self.assertTrue(all(p[1] == 0.0 for p in sl))

    def test_csp_shader_replacements_enable_tree_alpha_test_and_blend(self):
        import convert_track
        import kn5

        with tempfile.TemporaryDirectory() as root:
            ext_dir = os.path.join(root, "extension")
            os.makedirs(ext_dir)
            with open(os.path.join(ext_dir, "ext_config.ini"), "w", encoding="utf-8") as f:
                f.write(
                    "[SHADER_REPLACEMENT_...]\n"
                    "MATERIALS = ?TREE?, ?UGLY?\n"
                    "SHADER = ksTree\n"
                    "CAST_SHADOWS = 0\n\n"
                    "[SHADER_REPLACEMENT_...]\n"
                    "MATERIALS = ?TRANSPARENT?\n"
                    "BLEND_MODE = ALPHA_BLEND\n"
                    "IS_TRANSPARENT = 1\n\n"
                    "[SHADER_REPLACEMENT_...]\n"
                    "MATERIALS = ?ALPHA_?\n"
                    "BLEND_MODE = ALPHA_TEST\n"
                    "PROP_... = ksAlphaRef, 0.35\n\n"
                    "[SHADER_REPLACEMENT_...]\n"
                    "MATERIALS = NIGHT_ONLY\n"
                    "BLEND_MODE = ALPHA_BLEND\n"
                    "CONDITION = SUN_SMOOTH\n\n"
                    "[MESH_ADJUSTMENT_0]\n"
                    "MESHES = hidden_box, material:INVIS_MAT\n"
                    "IS_RENDERABLE = 0\n"
                )

            rules = convert_track.csp_shader_replacements(root, os.path.join(root, "no_ac"))
            self.assertEqual(len(rules), 3)

            def _mat(name):
                m = kn5.Material()
                m.name = name
                m.shader = "ksPerPixel"
                m.blend = 0
                m.alpha_tested = 0
                m.depth_mode = 0
                m.props = {"ksAlphaRef": 0.0}
                m.textures = {"txDiffuse": "tex.dds"}
                return m

            # 1. Tree material -> ksTree implies alpha_tested=1, ksAlphaRef=0.5, cast_shadows=False.
            m_tree = _mat("TREE_16_0_33_172")
            eff, cs, changed = convert_track.apply_csp_shader_replacements(m_tree, "T172", True, rules)
            self.assertTrue(changed)
            self.assertEqual(eff.shader, "ksTree")
            self.assertEqual(eff.alpha_tested, 1)
            self.assertEqual(eff.blend, 0)
            self.assertAlmostEqual(eff.props["ksAlphaRef"], 0.5)
            self.assertFalse(cs)
            self.assertEqual(m_tree.alpha_tested, 0)  # original not mutated

            # 2. TRANSPARENT -> blend=1.
            m_tr = _mat("TRANSPARENT_16_0_32_215")
            eff2, _, changed2 = convert_track.apply_csp_shader_replacements(m_tr, "win", True, rules)
            self.assertTrue(changed2)
            self.assertEqual(eff2.blend, 1)
            self.assertEqual(eff2.alpha_tested, 0)

            # 3. ALPHA_ -> alpha_tested=1 with explicit PROP ksAlphaRef=0.35.
            m_al = _mat("ALPHA_ROADLINE")
            eff3, _, changed3 = convert_track.apply_csp_shader_replacements(m_al, "lines", True, rules)
            self.assertTrue(changed3)
            self.assertEqual(eff3.alpha_tested, 1)
            self.assertAlmostEqual(eff3.props["ksAlphaRef"], 0.35)

            # 4. Conditional rule ignored.
            m_ni = _mat("NIGHT_ONLY")
            eff4, _, changed4 = convert_track.apply_csp_shader_replacements(m_ni, "night", True, rules)
            self.assertFalse(changed4)
            self.assertEqual(eff4.blend, 0)

            # 5. material: prefix inside [MESH_ADJUSTMENT] MESHES= is honored.
            hm_rx, hmat_rx = convert_track.csp_hidden_meshes(root, os.path.join(root, "no_ac"))
            self.assertTrue(any(r.match("hidden_box") for r in hm_rx))
            self.assertTrue(any(r.match("INVIS_MAT") for r in hmat_rx))

    def test_csp_animated_move_along_nodes_hides_staged_actors_only(self):
        import convert_track
        import kn5

        with tempfile.TemporaryDirectory() as root:
            ext_dir = os.path.join(root, "extension")
            os.makedirs(ext_dir)
            with open(os.path.join(ext_dir, "ext_config.ini"), "w", encoding="utf-8") as f:
                f.write(
                    "[ANIMATED_...]\n"
                    "NODE = KURESEN_TRAIN_0 ; lead car\n"
                    "MOVE_ALONG = INVISIBLE_LONG_TRAIN_PATH0\n"
                    "NODES_FOLLOWING = KURESEN_TRAIN_1, KURESEN_TRAIN_2\n\n"
                    "[ANIMATED_...]\n"
                    "NODE = WINDMILL_BLADES\n"
                    "SPIN = 0, 0, 1\n\n"
                    "[ANIMATED_...]\n"
                    "ACTIVE = 0\n"
                    "NODE = DISABLED_TRAIN\n"
                    "MOVE_ALONG = SOME_PATH\n"
                )

            rxs = convert_track.csp_animated_move_along_nodes(root, os.path.join(root, "no_ac"))
            self.assertEqual(len(rxs), 3)

            parent = kn5.Node()
            parent.name = "KURESEN_TRAIN_1"
            child_mesh = kn5.Node()
            child_mesh.name = "carriage_body_SUB0"
            child_mesh.parent = parent
            self.assertTrue(convert_track._node_or_ancestor_matches(child_mesh, rxs))

            lead = kn5.Node()
            lead.name = "KURESEN_TRAIN_0"
            self.assertTrue(convert_track._node_or_ancestor_matches(lead, rxs))

            # Path mesh, in-place animated nodes (no MOVE_ALONG), and disabled blocks stay visible.
            for keep_name in ("INVISIBLE_LONG_TRAIN_PATH0", "WINDMILL_BLADES", "DISABLED_TRAIN", "TOLLBOOTH_LEFT"):
                nd = kn5.Node()
                nd.name = keep_name
                self.assertFalse(convert_track._node_or_ancestor_matches(nd, rxs), keep_name)

    def test_fix_coincident_triangles_flips_backface_clone_and_drops_same_mat_dups(self):
        import numpy as np
        import convert_track
        import kn5

        def _make_node(name, verts, faces):
            nd = kn5.Node()
            nd.type = 2
            nd.name = name
            nd.active = 1
            nd.renderable = 1
            nd.verts = [tuple(v) for v in verts]
            nd.indices = [vi for f in faces for vi in f]
            nd.index_count = len(nd.indices)
            nd.uvs = [(0.0, 0.0)] * len(verts)
            nd.normals = [(0.0, 0.0, -1.0)] * len(verts)
            return nd

        # Two sign boards along +Z straight: driving direction is (0, 0, +1),
        # so oncoming-facing normals point toward (0, 0, -1).
        # Board 0 (z=10): properly flipped in clone; Board 1 (z=20): accidentally unflipped.
        v_front = [
            (0.0, 0.0, 10.0), (1.0, 0.0, 10.0), (1.0, 1.0, 10.0), (0.0, 1.0, 10.0),
            (0.0, 0.0, 20.0), (1.0, 0.0, 20.0), (1.0, 1.0, 20.0), (0.0, 1.0, 20.0),
        ]
        # cross((1,0,0), (1,1,0)) = (0,0,+1); reverse to get normal (0,0,-1) facing oncoming car
        f_front = [(0, 2, 1), (0, 3, 2), (4, 6, 5), (4, 7, 6)]
        # Clone has board 0 flipped (0,1,2),(0,2,3) -> (0,0,+1), board 1 unflipped (4,6,5),(4,7,6) -> (0,0,-1)
        f_back = [(0, 1, 2), (0, 2, 3), (4, 6, 5), (4, 7, 6)]

        # Same-material duplicate quad at z=30 (non-physical copy over physical surface)
        v_dup = [(0.0, 0.0, 30.0), (2.0, 0.0, 30.0), (2.0, 0.0, 32.0), (0.0, 0.0, 32.0)]
        f_dup = [(0, 1, 2), (0, 2, 3)]

        # Different-material non-clone road overlay at z=40 (opp=0, not a clone -> untouched)
        v_ov = [(0.0, 0.0, 40.0), (2.0, 0.0, 40.0), (2.0, 0.0, 42.0), (0.0, 0.0, 42.0)]
        f_ov = [(0, 1, 2), (0, 2, 3)]

        nodes = [
            _make_node("obj6347", v_front, f_front),
            _make_node("obj6347.001", v_front, f_back),
            _make_node("1ROAD_MAIN", v_dup, f_dup),
            _make_node("road_dup", v_dup, f_dup),
            _make_node("VISROAD_007", v_ov, f_ov),
            _make_node("VISROAD_sector2", v_ov, f_ov),
        ]
        rows = [
            {"id": "0:0", "mesh": "obj6347", "material_key": "MAT_100", "physical": False, "render": True, "tris": 4},
            {"id": "0:1", "mesh": "obj6347.001", "material_key": "MAT_FOST", "physical": False, "render": True, "tris": 4},
            {"id": "0:2", "mesh": "1ROAD_MAIN", "material_key": "ASPHALT", "physical": True, "render": True, "tris": 2},
            {"id": "0:3", "mesh": "road_dup", "material_key": "ASPHALT", "physical": False, "render": True, "tris": 2},
            {"id": "0:4", "mesh": "VISROAD_007", "material_key": "ROAD4L", "physical": False, "render": True, "tris": 2},
            {"id": "0:5", "mesh": "VISROAD_sector2", "material_key": "ROADSECTOR2", "physical": False, "render": True, "tris": 2},
        ]
        world_tris = {
            rows[i]["id"]: convert_track.extract_world_triangles(nodes[i])
            for i in range(len(nodes))
        }
        line_pts = [(0.0, 0.0, float(z)) for z in range(0, 60, 5)]

        flipped, dropped = convert_track.fix_coincident_triangles(rows, world_tris, line_pts=line_pts)
        self.assertEqual(flipped, 2)
        self.assertEqual(dropped, 2)
        self.assertNotIn("flip_faces", rows[0])
        self.assertEqual(rows[1].get("flip_faces"), [2, 3])
        self.assertNotIn("drop_faces", rows[2])  # physical mesh untouched
        self.assertEqual(rows[3].get("drop_faces"), [0, 1])
        self.assertFalse(rows[3]["render"])  # all faces dropped -> hidden
        self.assertNotIn("flip_faces", rows[4])
        self.assertNotIn("flip_faces", rows[5])

        # apply_face_repairs lives in mesh_coarsen (bundled into dist/tools/blender_scripts)
        import mesh_coarsen
        verts = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 1.0, 0.0), (0.0, 1.0, 0.0)]
        uvs = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
        faces = [(0, 1, 2), (0, 2, 3)]
        norms = [(0.0, 0.0, 1.0)] * 4
        ov, ou, of, on = mesh_coarsen.apply_face_repairs(
            verts, uvs, faces, norms, flip_faces=[1])
        self.assertEqual(of[0], (0, 1, 2))
        # Face 1 flipped; shared vertices 0 and 2 cloned so face 0 keeps +Z normal
        self.assertEqual(len(of), 2)
        self.assertGreater(len(ov), 4)
        for vi in of[0]:
            self.assertEqual(on[vi], (0.0, 0.0, 1.0))
        for vi in of[1]:
            self.assertEqual(on[vi], (0.0, 0.0, -1.0))
        # Verify geometric normal of flipped face 1 points -Z
        p0, p1, p2 = np.asarray(ov[of[1][0]]), np.asarray(ov[of[1][1]]), np.asarray(ov[of[1][2]])
        self.assertLess(float(np.cross(p1 - p0, p2 - p0)[2]), 0.0)

    def test_csp_shader_replacement_resources_props_and_multilayer_revert(self):
        import convert_track
        import kn5

        with tempfile.TemporaryDirectory() as root:
            track_dir = os.path.join(root, "melbourne_1998")
            ext_dir = os.path.join(track_dir, "extension")
            os.makedirs(ext_dir)
            ext_dds = os.path.join(ext_dir, "extra_mask.dds")
            with open(ext_dds, "wb") as f:
                f.write(b"DDS ")

            cfg = os.path.join(ext_dir, "ext_config.ini")
            with open(cfg, "w", encoding="utf-8") as f:
                f.write(
                    "[SHADER_REPLACEMENT_1]\n"
                    "MESHES = VISROAD?, VISPIT?, VISTARMAC?\n"
                    "SHADER = ksMultilayer_fresnel_nm\n"
                    "PROP_0 = ksAmbient, 0.25\n"
                    "PROP_1 = ksDiffuse, 0.15\n"
                    "PROP_2 = ksSpecular, 1\n"
                    "PROP_3 = ksSpecularEXP, 15\n"
                    "PROP_4 = multR, 0.4\n"
                    "PROP_5 = multB, 1\n"
                    "PROP_6 = magicMult, 1\n"
                    "PROP_7 = fresnelEXP, 2\n"
                    "PROP_8 = fresnelMaxLevel, 2\n"
                    "PROP_9 = tarmacSpecularMultiplier, 0.5\n"
                    "PROP_10 = detailNMMult, 30, 30\n"
                    "RESOURCE_0 = txMask\n"
                    "RESOURCE_TEXTURE_0 = ASPH-MASK5.DDS\n"
                    "RESOURCE_1 = txDetailR\n"
                    "RESOURCE_TEXTURE_1 = tarmac-detail3b.dds\n"
                    "RESOURCE_2 = txDetailNM\n"
                    "RESOURCE_TEXTURE_2 = tarmac-detail3_NM.dds\n"
                    "RESOURCE_3 = txDetailA\n"
                    "RESOURCE_TEXTURE_3 = nonexistent.dds\n"
                    "\n"
                    "[SHADER_REPLACEMENT_2]\n"
                    "MATERIALS = MATERIA375_1\n"
                    "SHADER = ksPerPixelAT\n"
                    "BLEND_MODE = ALPHA_TEST\n"
                    "\n"
                    "[SHADER_REPLACEMENT_3]\n"
                    "MATERIALS = EXT_ROAD\n"
                    "SHADER = ksMultilayer_fresnel_nm\n"
                    "RESOURCE_0 = txMask\n"
                    "RESOURCE_FILE_0 = extra_mask.dds\n"
                )

            rules = convert_track.csp_shader_replacements(track_dir, root)
            self.assertEqual(len(rules), 3)

            known = {
                "road.dds": "road.dds",
                "asph-mask5.dds": "asph-mask5.dds",
                "tarmac-detail3b.dds": "tarmac-detail3b.dds",
                "tarmac-detail3_nm.dds": "tarmac-detail3_NM.dds",
            }
            extra_files = {}

            def _mat(name, shader="ksPerPixel", props=None, textures=None):
                m = kn5.Material()
                m.name = name
                m.shader = shader
                m.blend = 0
                m.alpha_tested = 0
                m.depth_mode = 0
                m.props = dict(props or {})
                m.textures = dict(textures or {})
                return m

            # Plain ksPerPixel road mesh gets upgraded to ksMultilayer_fresnel_nm
            road = _mat(
                "ROAD271",
                props={"ksAmbient": 0.4, "ksDiffuse": 0.5, "ksSpecular": 0.1},
                textures={"txDiffuse": "road.dds"},
            )

            eff_road, _, changed = convert_track.apply_csp_shader_replacements(
                road, "VISROAD_001", True, rules,
                known_textures=known, extra_files=extra_files,
            )
            self.assertTrue(changed)
            self.assertEqual(eff_road.shader, "ksMultilayer_fresnel_nm")
            # Case-insensitive KN5 texture binding; missing texture skipped
            self.assertEqual(eff_road.textures["txMask"], "asph-mask5.dds")
            self.assertEqual(eff_road.textures["txDetailR"], "tarmac-detail3b.dds")
            self.assertEqual(eff_road.textures["txDetailNM"], "tarmac-detail3_NM.dds")
            self.assertNotIn("txDetailA", eff_road.textures)
            # ksAmbient / ksDiffuse preserved from KN5; specular & multilayer applied
            self.assertAlmostEqual(eff_road.props["ksAmbient"], 0.4)
            self.assertAlmostEqual(eff_road.props["ksDiffuse"], 0.5)
            self.assertAlmostEqual(eff_road.props["ksSpecular"], 1.0)
            self.assertAlmostEqual(eff_road.props["ksSpecularEXP"], 15.0)
            self.assertAlmostEqual(eff_road.props["multR"], 0.4)
            self.assertAlmostEqual(eff_road.props["fresnelMaxLevel"], 2.0)
            # Original material untouched
            self.assertEqual(road.shader, "ksPerPixel")
            self.assertEqual(road.textures, {"txDiffuse": "road.dds"})

            # Later ksPerPixelAT rule clears earlier CSP-injected multilayer slots
            pit_sign = _mat("MATERIA375_1", textures={"txDiffuse": "road.dds"})
            eff_sign, _, changed_sign = convert_track.apply_csp_shader_replacements(
                pit_sign, "VISPIT_003.001", True, rules,
                known_textures=known, extra_files=extra_files,
            )
            self.assertTrue(changed_sign)
            self.assertEqual(eff_sign.shader, "ksPerPixelAT")
            self.assertEqual(eff_sign.alpha_tested, 1)
            self.assertEqual(eff_sign.textures, {"txDiffuse": "road.dds"})

            # RESOURCE_FILE_0 resolves disk file and registers it in extra_files
            ext_mat = _mat("EXT_ROAD", textures={"txDiffuse": "road.dds"})
            eff_ext, _, changed_ext = convert_track.apply_csp_shader_replacements(
                ext_mat, "ROAD_EXT", True, rules,
                known_textures=known, extra_files=extra_files,
            )
            self.assertTrue(changed_ext)
            self.assertEqual(eff_ext.textures["txMask"], "extra_mask.dds")
            self.assertEqual(extra_files.get("extra_mask.dds"), ext_dds)

    def test_expand_under_rubber_family_unifies_sibling_road_materials(self):
        import convert_track

        road_tex = {
            "txDiffuse": "road.dds",
            "txMask": "asph-mask5.dds",
            "txDetailR": "tarmac-detail3b.dds",
            "txDetailNM": "tarmac-detail3_NM.dds",
        }
        grass_tex = {
            "txDiffuse": "grass.dds",
            "txMask": "grass-mask.dds",
            "txDetailR": "grass-detail.dds",
            "txDetailNM": "grass_NM.dds",
        }
        rows = [
            {"id": "0:0", "ac_material": "ROAD271", "material_key": "ROAD271",
             "render": True, "decal": False, "needs_blend": False,
             "track_surface": True, "upward": 1.0, "textures": road_tex},
            {"id": "0:1", "ac_material": "ROADGRD", "material_key": "ROADGRD",
             "render": True, "decal": False, "needs_blend": False,
             "track_surface": True, "upward": 1.0, "textures": road_tex},
            {"id": "0:2", "ac_material": "ROADLARG", "material_key": "ROADLARG",
             "render": True, "decal": False, "needs_blend": False,
             "track_surface": False, "upward": 1.0, "textures": road_tex},
            {"id": "0:3", "ac_material": "FAR_APRON", "material_key": "FAR_APRON",
             "render": True, "decal": False, "needs_blend": False,
             "track_surface": False, "upward": 1.0, "textures": road_tex},
            {"id": "0:4", "ac_material": "GRASS", "material_key": "GRASS",
             "render": True, "decal": False, "needs_blend": False,
             "track_surface": True, "upward": 1.0, "textures": grass_tex},
            {"id": "0:5", "ac_material": "ROAD_DECAL", "material_key": "ROAD_DECAL",
             "render": True, "decal": True, "needs_blend": False,
             "track_surface": True, "upward": 1.0, "textures": road_tex},
        ]
        line_pts = [(0.0, 0.0, float(z)) for z in range(0, 100, 5)]
        world_pts = {
            "0:0": [(0.0, 0.0, 10.0), (0.0, 0.0, 50.0)],
            "0:1": [(0.0, 0.0, 20.0)],
            "0:2": [(2.0, 0.0, 30.0)],      # short start/finish strip on lap
            "0:3": [(200.0, 0.0, 30.0)],    # far away from lap
            "0:4": [(5.0, 0.0, 30.0)],
            "0:5": [(0.0, 0.0, 30.0)],
        }
        expanded = convert_track.expand_under_rubber_family(
            rows, {"ROAD271"}, world_pts, line_pts
        )
        self.assertEqual(expanded, {"ROAD271", "ROADGRD", "ROADLARG"})

    def test_subdivide_large_physical_triangles_prevents_hat_holes(self):
        import numpy as np
        import mesh_coarsen

        # Classification: drivable/off-road physical meshes yes; barriers/timing/visual no
        self.assertTrue(mesh_coarsen.is_hat_physical_row(
            {"mesh": "1GRASS_008", "physical": True, "surface": "GRASS", "rf2_material": "gras_01"}))
        self.assertTrue(mesh_coarsen.is_hat_physical_row(
            {"mesh": "1SAND_007", "physical": True, "surface": "SAND", "rf2_material": "grvl_01"}))
        self.assertFalse(mesh_coarsen.is_hat_physical_row(
            {"mesh": "1WALL_003", "physical": True, "surface": "WALL", "rf2_material": "wall_01"}))
        self.assertFalse(mesh_coarsen.is_hat_physical_row(
            {"mesh": "VISROAD_001", "physical": False, "surface": None, "rf2_material": "ROAD271"}))
        self.assertFalse(mesh_coarsen.is_hat_physical_row(
            {"mesh": "xsector1", "physical": True, "timing": True, "rf2_material": "road_timing"}))

        def _check_subdivided(verts, uvs, faces, norms, expected_area, lin=None):
            ov, ou, of, on = mesh_coarsen.subdivide_large_triangles(
                verts, uvs, faces, norms, linear_matrix=lin)
            self.assertGreater(len(of), len(faces))
            tot_area = 0.0
            for a, b, c in of:
                pa, pb, pc = np.asarray(ov[a]), np.asarray(ov[b]), np.asarray(ov[c])
                if lin is not None:
                    M = np.asarray(lin)
                    wa, wb, wc = M @ pa, M @ pb, M @ pc
                else:
                    wa, wb, wc = pa, pb, pc
                for p, q in ((wa, wb), (wb, wc), (wc, wa)):
                    self.assertLessEqual(float(np.linalg.norm(q - p)), mesh_coarsen.MAX_HAT_TRI_EDGE + 1e-6)
                cr = np.cross(wb - wa, wc - wa)
                # Winding preserved (+Y upward)
                self.assertGreater(float(cr[1]), 0.0)
                tot_area += 0.5 * float(np.linalg.norm(cr))
            self.assertAlmostEqual(tot_area, expected_area, places=3)
            # Normals remain unit +Y
            for n in on:
                self.assertAlmostEqual(n[1], 1.0, places=5)
            return ov, ou, of, on

        # 1. Turn-1-style 70m x 35m grass quad (two tris sharing 78m diagonal)
        verts_q = [(0.0, 0.0, 0.0), (0.0, 0.0, 35.0), (70.0, 0.0, 35.0), (70.0, 0.0, 0.0)]
        uvs_q = [(0.0, 0.0), (0.0, 1.0), (2.0, 1.0), (2.0, 0.0)]
        faces_q = [(0, 1, 2), (0, 2, 3)]
        norms_q = [(0.0, 1.0, 0.0)] * 4
        ov, ou, of, _ = _check_subdivided(verts_q, uvs_q, faces_q, norms_q, 70.0 * 35.0)
        # UVs linearly match world position (u = x / 35, v = z / 35)
        for p, uv in zip(ov, ou):
            self.assertAlmostEqual(uv[0], p[0] / 35.0, places=5)
            self.assertAlmostEqual(uv[1], p[2] / 35.0, places=5)

        # 2. Turn-1-style 65m x 4m gravel strip (1SAND_007)
        verts_s = [(0.0, 0.0, 0.0), (0.0, 0.0, 4.0), (65.0, 0.0, 4.0), (65.0, 0.0, 0.0)]
        uvs_s = [(0.0, 0.0)] * 4
        _check_subdivided(verts_s, uvs_s, [(0, 1, 2), (0, 2, 3)], [(0.0, 1.0, 0.0)] * 4, 65.0 * 4.0)

        # 3. Large 198m x 78m infield grass triangle (needs multiple passes)
        verts_big = [(0.0, 0.0, 0.0), (0.0, 0.0, 78.0), (198.0, 0.0, 0.0)]
        _check_subdivided(verts_big, [(0.0, 0.0)] * 3, [(0, 1, 2)], [(0.0, 1.0, 0.0)] * 3, 0.5 * 198.0 * 78.0)

        # 4. World-space scaling via linear_matrix (25m local * 2 = 50m world -> split)
        verts_sc = [(0.0, 0.0, 0.0), (0.0, 0.0, 10.0), (25.0, 0.0, 0.0)]
        lin2 = ((2.0, 0.0, 0.0), (0.0, 2.0, 0.0), (0.0, 0.0, 2.0))
        _check_subdivided(verts_sc, [(0.0, 0.0)] * 3, [(0, 1, 2)], [(0.0, 1.0, 0.0)] * 3, 0.5 * 50.0 * 20.0, lin=lin2)

        # 5. Corrupted hairline sliver (200m x 0.1m) is NOT subdivided (left for HAT sliver guard)
        verts_sliv = [(0.0, 0.0, 0.0), (0.0, 0.0, 0.1), (200.0, 0.0, 0.0)]
        _, _, of_sliv, _ = mesh_coarsen.subdivide_large_triangles(
            verts_sliv, [(0.0, 0.0)] * 3, [(0, 1, 2)], [(0.0, 1.0, 0.0)] * 3)
        self.assertEqual(len(of_sliv), 1)

        # 6. Giant 1200m distant background triangle (>500m) is NOT subdivided
        verts_far = [(0.0, 0.0, 0.0), (0.0, 0.0, 600.0), (1200.0, 0.0, 0.0)]
        _, _, of_far, _ = mesh_coarsen.subdivide_large_triangles(
            verts_far, [(0.0, 0.0)] * 3, [(0, 1, 2)], [(0.0, 1.0, 0.0)] * 3)
        self.assertEqual(len(of_far), 1)

    def test_make_aiw_ac_pits_dedup_team_garages_and_parallel_vs_point_to_point(self):
        import math
        import make_aiw

        self.assertFalse(make_aiw.GARAGES_AT_GRID)

        # 1. Deduplicate identical node names / coincident markers (Targa Tas S01 pattern)
        dups = [
            ((0.0, 0.0, 0.0), 0.5, "AC_PIT_0"),
            ((0.0, 0.0, 0.0), 0.5, "AC_PIT_0"),
            ((0.1, 0.0, 0.1), 0.5, "AC_PIT_0_mesh"),
            ((0.0, 0.0, 6.0), 0.5, "AC_PIT_1"),
        ]
        deduped = make_aiw.deduplicate_markers(dups)
        self.assertEqual(len(deduped), 2)
        self.assertEqual([n for _, _, n in deduped], ["AC_PIT_0", "AC_PIT_1"])

        # 2. Team garage interleaving: zero overlaps for BOTH 2-car teams and 1-car teams
        boxes = [(0.0, 0.0, float(i * 7), 0.0) for i in range(10)]
        teams = make_aiw.assign_pit_team_garages(boxes, boxes)
        self.assertEqual(len(teams), 10)
        # First 5 teams (2-car series -> 10 cars using GarPos 0 & 1) cover all 10 unique stalls
        two_car_stalls = {g for _b, gs in teams[:5] for g in gs[:2]}
        self.assertEqual(len(two_car_stalls), 10)
        # All 10 teams (1-car series -> 10 cars using GarPos 0) cover all 10 unique stalls
        one_car_stalls = {gs[0] for _b, gs in teams}
        self.assertEqual(len(one_car_stalls), 10)

        # 3. Parallel pit lane (Melbourne-like): offsets fast lane laterally toward track
        wps = [(20.0, 0.0, float(z), 6.0) for z in range(-40, 120, 6)]

        class _RectGround:
            def __init__(self, x_min, x_max, z_min, z_max):
                self.b = (x_min, x_max, z_min, z_max)

            def on_road(self, x, z):
                return self.b[0] <= x <= self.b[1] and self.b[2] <= z <= self.b[3]

            def height(self, x, z, fallback):
                return fallback

        pits_par = [((0.0, 0.0, float(i * 7)), 0.0, "AC_PIT_%d" % i) for i in range(6)]
        pl_mel = make_aiw.pitlane_from_ac(pits_par, wps, _RectGround(-5.0, 6.0, -20.0, 60.0))
        self.assertIsNotNone(pl_mel)
        self.assertTrue(pl_mel["from_ac"])
        # Garages sit directly at AC_PIT positions (no 6m backward shift)
        self.assertEqual(pl_mel["garages"], pl_mel["boxes"])
        # Fast lane offset +4.5m toward main track (x=20) with lead-in and lead-out points
        self.assertEqual(len(pl_mel["lane"]), 8)
        self.assertAlmostEqual(pl_mel["lane"][1][0], 4.5, places=3)
        self.assertLess(pl_mel["lane"][0][2], pl_mel["boxes"][0][2])
        self.assertGreater(pl_mel["lane"][-1][2], pl_mel["boxes"][-1][2])

        # 4. Narrow point-to-point road (Targa Tas S01-like): stays on-road at 0m lateral offset
        wps_p2p = [(0.0, 0.0, float(z), 4.0) for z in range(-10, 200, 6)]
        pl_p2p = make_aiw.pitlane_from_ac(pits_par, wps_p2p, _RectGround(-2.0, 2.0, -20.0, 200.0))
        self.assertIsNotNone(pl_p2p)
        self.assertEqual(pl_p2p["garages"], pl_p2p["boxes"])
        self.assertAlmostEqual(pl_p2p["lane"][1][0], 0.0, places=3)

        # 5. Angled/perpendicular garages: projects pit lane forward along stall heading (+X)
        pits_ang = [((0.0, 0.0, float(i * 7)), math.pi / 2.0, "AC_PIT_%d" % i) for i in range(6)]
        pl_ang = make_aiw.pitlane_from_ac(pits_ang, wps, _RectGround(-2.0, 12.0, -20.0, 60.0))
        self.assertIsNotNone(pl_ang)
        self.assertAlmostEqual(pl_ang["lane"][1][0], 7.0, places=3)
        self.assertEqual(pl_ang["garages"], pl_ang["boxes"])

    def test_timing_gates_are_vertical_double_sided_and_cover_track_and_pitlane(self):
        import json
        import make_aiw

        with tempfile.TemporaryDirectory() as root:
            # 1. make_aiw.write_sector_polys emits vertical double-sided planes in AMS1 space
            wps = [(100.0, 1.0, float(i * 10), 6.0) for i in range(9)]
            pl = {"lane": [(76.0, 1.0, float(i * 10), 0.0) for i in range(3)]}  # pit lane 24m to -X
            sec_path = os.path.join(root, "sectors.json")
            make_aiw.write_sector_polys(wps, sec_path, pl=pl)
            specs = {s["name"]: s for s in json.load(open(sec_path))}
            self.assertEqual(set(specs), {"xfinish", "xsector1", "xsector2"})
            xf = specs["xfinish"]
            self.assertEqual(len(xf["verts"]), 8)
            self.assertEqual(len(xf["faces"]), 4)
            xs = [v[0] for v in xf["verts"]]
            ys = [v[1] for v in xf["verts"]]
            # Spans vertically from y-3 to y+15 and covers both main straight (x=100) and pit lane (x=76)
            self.assertAlmostEqual(min(ys), -2.0, places=3)
            self.assertAlmostEqual(max(ys), 16.0, places=3)
            self.assertLessEqual(min(xs), 70.0)
            self.assertGreaterEqual(max(xs), 120.0)

            # 2. finalize_track.stage_timing_gates generates exact vertical double-sided RF1 GMTs
            aiw_lines = ["[Waypoint]"]
            for i, (wx, wy, wz, _) in enumerate(wps):
                sec = min(2, i // 3)
                aiw_lines.extend([
                    "wp_pos=(%.4f,%.4f,%.4f)" % (wx, wy, wz),
                    "wp_perp=(-1.0000,0.0000,0.0000)",
                    "wp_width=(6.000,6.000,4.000,4.000)",
                    "wp_score=(%d,%.3f)" % (sec, i * 10.0),
                    "wp_branchID=(0)",
                ])
            for lx, ly, lz, _ in pl["lane"]:
                aiw_lines.extend([
                    "wp_pos=(%.4f,%.4f,%.4f)" % (lx, ly, lz),
                    "wp_perp=(-1.0000,0.0000,0.0000)",
                    "wp_branchID=(1)",
                ])
            aiw_path = os.path.join(root, "track.AIW")
            with open(aiw_path, "w", encoding="utf-8") as f:
                f.write("\n".join(aiw_lines) + "\n")

            gmts_dir = os.path.join(root, "gmt")
            os.makedirs(gmts_dir)
            written = finalize_track.stage_timing_gates(gmts_dir, aiw_path)
            self.assertEqual(written, 3)

            for gname, expected_z in (("xfinish", 0.0), ("xsector1", 30.0), ("xsector2", 60.0)):
                d = open(os.path.join(gmts_dir, gname + ".gmt"), "rb").read()
                self.assertTrue(gmt_rf1.is_rf1_gmt(d))
                # 4 faces (double-sided vertical quad), 4 normals
                _nm, _mo, nface, foff_r, nnorm, noff_r = struct.unpack_from("<6I", d, 0x174)
                self.assertEqual((nface, nnorm), (4, 4))
                corners = struct.unpack_from("<24f", d, 0x00C)
                gxs, gys, gzs = corners[0::3], corners[1::3], corners[2::3]
                self.assertAlmostEqual(min(gys), -2.0, places=2)
                self.assertAlmostEqual(max(gys), 16.0, places=2)
                self.assertAlmostEqual(min(gzs), expected_z, places=2)
                self.assertAlmostEqual(max(gzs), expected_z, places=2)
                self.assertLessEqual(min(gxs), 80.0)
                self.assertGreaterEqual(max(gxs), 120.0)
                if gname == "xfinish":
                    # Pit lane at x=76 is well inside xfinish X range
                    self.assertLessEqual(min(gxs), 66.0)
                # Horizontal opposing normals (front +Z and back -Z, ny == 0)
                nzs = [struct.unpack_from("<3f", d, noff_r + 4 + fi * 16)[2] for fi in range(4)]
                nys = [abs(struct.unpack_from("<3f", d, noff_r + 4 + fi * 16)[1]) for fi in range(4)]
                self.assertTrue(all(ny < 1e-4 for ny in nys))
                self.assertTrue(any(nz > 0.9 for nz in nzs) and any(nz < -0.9 for nz in nzs))

    def test_make_aiw_right_perp_corridors_walls_multipath_and_pits(self):
        import math
        import numpy as np
        import convert_track
        import make_aiw

        # 1. AMS1 left-handed RIGHT perpendicular: facing +X -> (0, -1), facing +Z -> (+1, 0)
        self.assertEqual(make_aiw.ams1_right_xz(1.0, 0.0), (0.0, -1.0))
        self.assertEqual(make_aiw.ams1_right_xz(0.0, 1.0), (1.0, 0.0))

        # 2. Paved surface filter excludes DIRT/CURB/DRIVEWAY/PARKING/PIT while keeping high-grip ROAD
        surf = {
            "ROAD": {"valid": True, "friction": 0.97},
            "DIRT": {"valid": True, "friction": 0.60},
            "CURB": {"valid": True, "friction": 0.85},
            "DRIVEWAY": {"valid": True, "friction": 0.97},
            "PARKING": {"valid": True, "friction": 0.97},
            "PITLANE": {"valid": True, "friction": 0.97, "is_pitlane": True},
        }
        self.assertEqual(make_aiw.paved_surface_keys(surf, convert_track.key_stem), {"ROAD"})

        # 3. Side-road spike suppression removes transient 18 m widening on a 6 m highway
        w_r = [3.0] * 60
        for k in range(25, 31):
            w_r[k] = 18.0
        sr = make_aiw.suppress_side_road_spikes(w_r, closed=False)
        self.assertLessEqual(max(sr), 4.05)

        # 4. Synthetic 90-deg right turn road (width 6 m: +-3 m), vertical wall at +3.2 m right,
        #    steep cliff drop at -3.2 m left, plus bridge overhead (3D WallProbe must ignore high beam).
        road_tris = make_aiw.TriangleBuffer()
        solid_tris = make_aiw.TriangleBuffer()

        def add_quad(buf, p0, p1, p2, p3):
            recs = np.array([
                [p0[0], p0[2], p1[0], p1[2], p2[0], p2[2], p0[1], p1[1], p2[1]],
                [p0[0], p0[2], p2[0], p2[2], p3[0], p3[2], p0[1], p2[1], p3[1]],
            ], dtype=np.float64)
            buf.extend(recs)

        spine = []
        for s in range(0, 50, 2):
            spine.append((float(s), 0.0, 0.0))
        for deg in range(5, 95, 5):
            th = math.radians(deg)
            spine.append((50.0 + 25.0 * math.sin(th), 0.0, -25.0 * (1.0 - math.cos(th))))
        for s in range(2, 50, 2):
            spine.append((75.0, 0.0, -25.0 - float(s)))

        for i in range(len(spine) - 1):
            a, b = spine[i], spine[i + 1]
            rx, rz = make_aiw.ams1_right_xz(b[0] - a[0], b[2] - a[2])
            p0 = (a[0] - 3.0 * rx, 0.0, a[2] - 3.0 * rz)
            p1 = (a[0] + 3.0 * rx, 0.0, a[2] + 3.0 * rz)
            p2 = (b[0] + 3.0 * rx, 0.0, b[2] + 3.0 * rz)
            p3 = (b[0] - 3.0 * rx, 0.0, b[2] - 3.0 * rz)
            add_quad(road_tris, p0, p1, p2, p3)
            add_quad(solid_tris, p0, p1, p2, p3)
            # Vertical wall at +3.2 m on RIGHT
            w0 = (a[0] + 3.2 * rx, 0.0, a[2] + 3.2 * rz)
            w1 = (b[0] + 3.2 * rx, 0.0, b[2] + 3.2 * rz)
            w2 = (b[0] + 3.2 * rx, 2.5, b[2] + 3.2 * rz)
            w3 = (a[0] + 3.2 * rx, 2.5, a[2] + 3.2 * rz)
            add_quad(solid_tris, w0, w1, w2, w3)
            # Steep cliff drop on LEFT from -3.0 m to -5.0 m
            c0 = (a[0] - 3.0 * rx, 0.0, a[2] - 3.0 * rz)
            c1 = (a[0] - 5.0 * rx, -2.0, a[2] - 5.0 * rz)
            c2 = (b[0] - 5.0 * rx, -2.0, b[2] - 5.0 * rz)
            c3 = (b[0] - 3.0 * rx, 0.0, b[2] - 3.0 * rz)
            add_quad(solid_tris, c0, c1, c2, c3)

        # Bridge gantry vertical sign 5 m above the road at x=20 must NOT trigger 3D WallProbe
        add_quad(
            solid_tris,
            (20.0, 5.0, -3.0), (20.0, 5.0, 3.0),
            (20.0, 7.0, 3.0), (20.0, 7.0, -3.0),
        )

        # Off-center guide line floating +0.45 m above road and hugging +2.0 m right
        guide = []
        for i in range(len(spine)):
            a = spine[max(0, i - 1)]
            b = spine[min(len(spine) - 1, i + 1)]
            rx, rz = make_aiw.ams1_right_xz(b[0] - a[0], b[2] - a[2])
            guide.append((spine[i][0] + 2.0 * rx, 0.45, spine[i][2] + 2.0 * rz))

        rp = make_aiw.SurfaceProbe(road_tris, cell=6.0)
        sp = make_aiw.SurfaceProbe(solid_tris, cell=6.0)
        wp = make_aiw.WallProbe(solid_tris, cell=6.0)
        # Verify 3D WallProbe does not false-hit the elevated bridge beam at y=5..7m
        self.assertGreater(wp.raycast(20.0, 0.0, 0.0, 0.0, 1.0, max_dist=10.0), 9.0)

        wps, meta, _tot, is_open, _gw = make_aiw.build_track_waypoints(
            guide, rp, sp, wp, spacing=4.5
        )
        self.assertTrue(is_open)
        stage_meta = [m for m in meta if m["road_l"] < 3.9]
        self.assertGreater(len(stage_meta), 20)
        for idx in range(3, len(stage_meta) - 3):
            x, y, z, _h = wps[idx]
            m = meta[idx]
            self.assertAlmostEqual(y, 0.0, delta=0.05)
            self.assertLessEqual(m["road_l"], m["far_l"] + 1e-6)
            self.assertLessEqual(m["far_l"], m["coll_l"] + 1e-6)
            self.assertLessEqual(m["road_r"], m["far_r"] + 1e-6)
            self.assertLessEqual(m["far_r"], m["coll_r"] + 1e-6)
            self.assertLessEqual(m["coll_r"], 3.6)
            self.assertLessEqual(m["coll_l"], 3.6)
            self.assertGreaterEqual(m["road_l"] + m["dry_lat"], 1.5)
            self.assertGreaterEqual(m["road_r"] - m["dry_lat"], 1.5)
            nx, _, nz, _ = wps[idx + 1]
            ex, ez = make_aiw.ams1_right_xz(nx - x, nz - z)
            self.assertGreater(m["perp"][0] * ex + m["perp"][2] * ez, 0.95)
            self.assertGreater(m["normal"][1], 0.95)

        # 5. AMS1 wp_multipathlat: non-crossing grid lanes bracket dry_lat inside road edges
        starts = [((15.0 - 4.0 * i, 0.0, 1.5 if i % 2 else -1.5), math.pi / 2.0, "AC_START_%d" % i)
                  for i in range(4)]
        mp_lanes, mp_active = make_aiw.start_grid_path_offsets(wps, starts, wp_meta=meta)
        self.assertEqual(len(mp_lanes), len(wps))
        self.assertGreater(mp_active, 0)
        for m, (ml, mr) in zip(meta[:len(stage_meta)], mp_lanes[:len(stage_meta)]):
            self.assertLessEqual(ml, m["dry_lat"] + 1e-6)
            self.assertGreaterEqual(mr, m["dry_lat"] - 1e-6)
            self.assertGreaterEqual(ml, -m["road_l"] - 1e-6)
            self.assertLessEqual(mr, m["road_r"] + 1e-6)

        # 6. 2-row staggered parallel pit lane (Battenbergring pattern): stays smooth
        #    along one constant lateral line clear of the main track (no zig-zag).
        class _PitGround:
            def on_road(self, x, z):
                return -12.0 <= x <= 5.0 and -20.0 <= z <= 120.0
            def height(self, x, z, fb):
                return fb

        main_wps = [(0.0, 0.0, float(z), 3.9) for z in range(-20, 120, 5)]
        staggered_pits = (
            [((-9.5, 0.0, float(i * 5)), 0.0, "AC_PIT_%d" % i) for i in range(10)]
            + [((-7.0, 0.0, float(i * 5)), 0.0, "AC_PIT_%d" % (10 + i)) for i in range(10)]
        )
        pl = make_aiw.pitlane_from_ac(staggered_pits, main_wps, _PitGround())
        self.assertIsNotNone(pl)
        lane_xs = [pt[0] for pt in pl["lane"]]
        self.assertLess(max(lane_xs) - min(lane_xs), 0.05)
        self.assertLessEqual(max(lane_xs), -4.4)

        # 7. Duplicate [SURFACE_8] headers (PATCH + PITLANE) both survive load_surfaces.
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "data"))
            with open(os.path.join(root, "data", "surfaces.ini"), "w", encoding="utf-8") as f:
                f.write(
                    "[SURFACE_8]\nKEY=PATCH\nFRICTION=0.99\nIS_VALID_TRACK=1\nIS_PITLANE=0\n"
                    "[SURFACE_8]\nKEY=PITLANE\nFRICTION=0.99\nIS_VALID_TRACK=1\nIS_PITLANE=1\n"
                )
            loaded = convert_track.load_surfaces(root, root)
            self.assertIn("PATCH", loaded)
            self.assertIn("PITLANE", loaded)

    def test_use_default_road_bump_amp_config_and_tdf(self):
        import json
        import steam_paths

        sample_tdf = (
            "[TRACKVARS]\n"
            "RoadDryGrip=1.00\n"
            "RoadBumpAmp=0.010\n"
            "RoadBumpLen=13.0\n"
            "RumbleBumpAmp=0.015\n"
            "RumbleBumpLen=8.0\n"
            "[FEEDBACK]\n"
            "Dry=RoadDryGrip BumpAmp=RoadBumpAmp BumpWavelen=RoadBumpLen\n"
            "Materials=road\n"
            "[FEEDBACK]\n"
            "Dry=RoadDryGrip BumpAmp=RumbleBumpAmp BumpWavelen=RumbleBumpLen\n"
            "Materials=rmbl\n"
        )
        zeroed = finalize_track.zero_tdf_road_bump_amp(sample_tdf)
        self.assertIn("RoadBumpAmp=0.000\n", zeroed)
        self.assertIn("RumbleBumpAmp=0.000\n", zeroed)
        self.assertIn("RoadBumpLen=13.0\n", zeroed)
        self.assertIn("RumbleBumpLen=8.0\n", zeroed)
        self.assertIn("BumpAmp=RoadBumpAmp", zeroed)
        self.assertIn("BumpAmp=RumbleBumpAmp", zeroed)

        halved = finalize_track.patch_tdf_road_bump_amp(sample_tdf, "half")
        self.assertIn("RoadBumpAmp=%s\n" % finalize_track.HALF_ROAD_BUMP_AMP, halved)
        self.assertIn("RoadBumpLen=%s\n" % finalize_track.HALF_ROAD_BUMP_LEN, halved)
        self.assertIn("RumbleBumpAmp=%s\n" % finalize_track.HALF_RUMBLE_BUMP_AMP, halved)
        self.assertIn("RumbleBumpLen=8.0\n", halved)
        self.assertIn("BumpAmp=RoadBumpAmp", halved)
        self.assertIn("BumpWavelen=RoadBumpLen", halved)
        self.assertIn("BumpAmp=RumbleBumpAmp", halved)

        kept = finalize_track.patch_tdf_road_bump_amp(sample_tdf, "true")
        self.assertEqual(kept, sample_tdf)

        with tempfile.TemporaryDirectory() as root:
            # Default when ini is absent
            cfg = steam_paths.load_config(root)
            self.assertEqual(cfg["use_default_road_bump_amp"], "half")
            self.assertEqual(cfg["use_default_road_bump_amp_source"], "default")

            # Explicit true / half / false in ac2ams1.ini
            ini = os.path.join(root, "ac2ams1.ini")
            for raw_val, expected in (("true", "true"), ("half", "half"), ("false", "false")):
                with open(ini, "w", encoding="utf-8") as f:
                    f.write("[track]\nuse_default_road_bump_amp=%s\n" % raw_val)
                cfg = steam_paths.load_config(root)
                self.assertEqual(cfg["use_default_road_bump_amp"], expected)
                self.assertEqual(cfg["use_default_road_bump_amp_source"], "ini")

            # Invalid value raises ValueError
            with open(ini, "w", encoding="utf-8") as f:
                f.write("[track]\nuse_default_road_bump_amp=maybe\n")
            with self.assertRaises(ValueError):
                steam_paths.load_config(root)

            # End-to-end finalize_track.main() copied .tdf output
            venue = "bump_amp_ams"
            out_dir = os.path.join(root, venue)
            gmt_dir = os.path.join(out_dir, "gmt")
            os.makedirs(gmt_dir)
            rows = []
            for name in ("xfinish", "xsector1", "xsector2"):
                fn = name + ".gmt"
                with open(os.path.join(gmt_dir, fn), "wb") as f:
                    f.write(b"gmt")
                rows.append({
                    "gmt": fn, "mesh": name, "physical": True,
                    "timing": True, "blend": False, "radius": 1.0,
                })
            with open(os.path.join(gmt_dir, "exported.json"), "w") as f:
                json.dump(rows, f)
            src_tdf = os.path.join(out_dir, venue + ".tdf")
            with open(src_tdf, "w", encoding="utf-8") as f:
                f.write(sample_tdf)

            venue_dir = finalize_track.venue_dir_name(venue)
            stage_tdf = os.path.join(out_dir, "ams1", venue_dir, venue_dir + ".tdf")

            with mock.patch.object(sys, "argv", ["finalize_track.py", out_dir, "--use-default-road-bump-amp", "true"]), \
                    mock.patch("ams_crypt.encrypt_assets", return_value=3):
                finalize_track.main()
            with open(stage_tdf, encoding="utf-8") as f:
                tdf_default = f.read()
            self.assertIn("RoadBumpAmp=0.010", tdf_default)
            self.assertIn("RoadBumpLen=13.0", tdf_default)
            self.assertIn("RumbleBumpAmp=0.015", tdf_default)

            with mock.patch.object(sys, "argv", ["finalize_track.py", out_dir, "--use-default-road-bump-amp", "half"]), \
                    mock.patch("ams_crypt.encrypt_assets", return_value=3):
                finalize_track.main()
            with open(stage_tdf, encoding="utf-8") as f:
                tdf_half = f.read()
            self.assertIn("RoadBumpAmp=%s" % finalize_track.HALF_ROAD_BUMP_AMP, tdf_half)
            self.assertIn("RoadBumpLen=%s" % finalize_track.HALF_ROAD_BUMP_LEN, tdf_half)
            self.assertIn("RumbleBumpAmp=%s" % finalize_track.HALF_RUMBLE_BUMP_AMP, tdf_half)
            self.assertIn("RumbleBumpLen=8.0", tdf_half)

            with mock.patch.object(sys, "argv", ["finalize_track.py", out_dir, "--no-use-default-road-bump-amp"]), \
                    mock.patch("ams_crypt.encrypt_assets", return_value=3):
                finalize_track.main()
            with open(stage_tdf, encoding="utf-8") as f:
                tdf_zero = f.read()
            self.assertIn("RoadBumpAmp=0.000", tdf_zero)
            self.assertIn("RumbleBumpAmp=0.000", tdf_zero)
            self.assertIn("RoadBumpLen=13.0", tdf_zero)
            self.assertIn("RumbleBumpLen=8.0", tdf_zero)
            # Source work .tdf stays intact so re-running with true still restores defaults
            with open(src_tdf, encoding="utf-8") as f:
                src_after = f.read()
            self.assertIn("RoadBumpAmp=0.010", src_after)

    def test_csp_material_pbr_inline_resource_and_extension_stubs(self):
        import bake_layers
        import convert_track
        import kn5

        with tempfile.TemporaryDirectory() as root:
            track_dir = os.path.join(root, "scotkart")
            ext_dir = os.path.join(track_dir, "extension")
            tex_override_dir = os.path.join(track_dir, "texture")
            os.makedirs(ext_dir)
            os.makedirs(tex_override_dir)

            # Real high-res replacements in extension/ (> 512 B)
            for fn in (
                "scotkart_2_diff.dds",
                "scotkart_2_nm.dds",
                "scotkart_2_pbr_spec.dds",
                "bim_roof_diff.dds",
                "bim_roof_nm.dds",
                "scotkart_0_diff.dds",
                "other_stub.dds",
                "real_embedded.dds",
            ):
                with open(os.path.join(ext_dir, fn), "wb") as f:
                    f.write(b"DDS " + b"X" * 2048)

            # Larger texture in texture/ should still override real (> 512 B) files
            with open(os.path.join(tex_override_dir, "from_texture_dir.dds"), "wb") as f:
                f.write(b"DDS " + b"T" * 4096)

            cfg = os.path.join(ext_dir, "ext_config.ini")
            with open(cfg, "w", encoding="utf-8") as f:
                f.write(
                    "[Material_PBR]\n"
                    "Materials = MAT_TRACK_2\n"
                    "TextureAlbedo = scotkart_2_diff.dds\n"
                    "TextureNormal = scotkart_2_nm.dds\n"
                    "TextureSpecular = scotkart_2_pbr_spec.dds\n"
                    "\n"
                    "[Material_PBR]\n"
                    "Materials = MAT_BIM_ROOF\n"
                    "TextureAlbedo = bim_roof_diff.dds\n"
                    "TextureNormal = bim_roof_nm.dds\n"
                    "\n"
                    "[SHADER_REPLACEMENT_SKYLIGHT_0]\n"
                    "ACTIVE = 1\n"
                    "MATERIALS = MAT_SKYLIGHT_0\n"
                    "CAST_SHADOWS = 0\n"
                    "RESOURCE_0 = txDiffuse, scotkart_0_diff.dds\n"
                    "RESOURCE_1 = txMaps, embedded_maps.dds\n"
                )

            rules = convert_track.csp_shader_replacements(track_dir, root)
            self.assertEqual(len(rules), 3)

            known = {
                "scotkart_2_diff.dds": "scotkart_2_diff.dds",
                "scotkart_2_nm.dds": "scotkart_2_nm.dds",
                "scotkart_0_diff.dds": "scotkart_0_diff.dds",
                "bim_roof_diff.dds": "bim_roof_diff.dds",
                "embedded_maps.dds": "embedded_maps.dds",
            }
            embedded_sizes = {
                "scotkart_2_diff.dds": 136,     # 4x4 grey stub
                "scotkart_2_nm.dds": 136,       # 4x4 stub
                "scotkart_0_diff.dds": 136,     # 4x4 stub
                "bim_roof_diff.dds": 2048,      # real embedded texture
                "embedded_maps.dds": 1024,
            }
            extra_files = {}

            def _mat(name, shader="ksPerPixelMultiMap_NMDetail", textures=None, props=None):
                m = kn5.Material()
                m.name = name
                m.shader = shader
                m.blend = 0
                m.alpha_tested = 0
                m.depth_mode = 0
                m.props = dict(props or {"useDetail": 1.0})
                m.textures = dict(textures or {})
                return m

            # 1) [Material_PBR] replaces 4x4 stubs in-place (no csp_ duplication),
            #    binds TextureSpecular -> txMaps, and switches to fuPBR so
            #    bake_layers.wants_bake() ignores dummy 4x4 txDetail.
            track_mat = _mat(
                "MAT_TRACK_2",
                textures={
                    "txDiffuse": "scotkart_2_diff.dds",
                    "txNormal": "scotkart_2_nm.dds",
                    "txMaps": "scotkart_2_maps.dds",
                    "txDetail": "detail_kart_surface.dds",
                },
            )
            eff_track, _, changed = convert_track.apply_csp_shader_replacements(
                track_mat, "VIS_WOOD_001", True, rules,
                known_textures=known, extra_files=extra_files,
                embedded_sizes=embedded_sizes,
            )
            self.assertTrue(changed)
            self.assertEqual(eff_track.shader, "fuPBR")
            self.assertEqual(eff_track.textures["txDiffuse"], "scotkart_2_diff.dds")
            self.assertEqual(eff_track.textures["txNormal"], "scotkart_2_nm.dds")
            self.assertEqual(eff_track.textures["txMaps"], "scotkart_2_pbr_spec.dds")
            self.assertFalse(bake_layers.wants_bake({
                "shader": eff_track.shader,
                "props": eff_track.props,
                "textures": eff_track.textures,
            }))
            self.assertEqual(
                extra_files["scotkart_2_diff.dds"],
                os.path.join(ext_dir, "scotkart_2_diff.dds"),
            )
            self.assertNotIn("csp_scotkart_2_diff.dds", extra_files)

            # 2) [Material_PBR] on a non-stub embedded texture keeps csp_ prefix
            #    so other materials sharing bim_roof_diff.dds are not clobbered.
            roof_mat = _mat(
                "MAT_BIM_ROOF",
                shader="ksPerPixel",
                textures={"txDiffuse": "bim_roof_diff.dds"},
                props={},
            )
            eff_roof, _, changed = convert_track.apply_csp_shader_replacements(
                roof_mat, "VIS_BIM_ROOF", True, rules,
                known_textures=known, extra_files=extra_files,
                embedded_sizes=embedded_sizes,
            )
            self.assertTrue(changed)
            self.assertEqual(eff_roof.shader, "fuPBR")
            self.assertEqual(eff_roof.textures["txDiffuse"], "csp_bim_roof_diff.dds")
            self.assertEqual(eff_roof.textures["txNormal"], "bim_roof_nm.dds")
            self.assertIn("bim_roof_nm.dds", extra_files)

            # 3) Shorthand RESOURCE_n = txSlot, file_or_tex resolves external
            #    files (replacing tiny stubs in-place) and falls back to KN5 names.
            sky_mat = _mat(
                "MAT_SKYLIGHT_0",
                shader="ksPerPixel",
                textures={"txDiffuse": "old.dds"},
                props={},
            )
            eff_sky, eff_cs, changed = convert_track.apply_csp_shader_replacements(
                sky_mat, "VIS_SKY", True, rules,
                known_textures=known, extra_files=extra_files,
                embedded_sizes=embedded_sizes,
            )
            self.assertTrue(changed)
            self.assertFalse(eff_cs)
            self.assertEqual(eff_sky.textures["txDiffuse"], "scotkart_0_diff.dds")
            self.assertEqual(eff_sky.textures["txMaps"], "embedded_maps.dds")
            self.assertEqual(
                extra_files["scotkart_0_diff.dds"],
                os.path.join(ext_dir, "scotkart_0_diff.dds"),
            )

            # 4) loose_textures() replaces tiny stubs (<= 512 B) from extension/,
            #    leaves real embedded textures (> 512 B) untouched in extension/,
            #    and still replaces larger files from texture/.
            tex_dir = os.path.join(root, "out_textures")
            os.makedirs(tex_dir)
            with open(os.path.join(tex_dir, "other_stub.dds"), "wb") as f:
                f.write(b"DDS " + b"0" * 132)
            with open(os.path.join(tex_dir, "real_embedded.dds"), "wb") as f:
                f.write(b"DDS " + b"R" * 1024)
            with open(os.path.join(tex_dir, "from_texture_dir.dds"), "wb") as f:
                f.write(b"DDS " + b"R" * 1024)

            names = {
                "other_stub.dds": "other_stub.dds",
                "real_embedded.dds": "real_embedded.dds",
                "from_texture_dir.dds": "from_texture_dir.dds",
            }
            replaced = convert_track.loose_textures(track_dir, tex_dir, names)
            self.assertEqual(replaced, 2)
            self.assertGreater(os.path.getsize(os.path.join(tex_dir, "other_stub.dds")), 2000)
            self.assertEqual(os.path.getsize(os.path.join(tex_dir, "real_embedded.dds")), 1028)
            self.assertGreater(os.path.getsize(os.path.join(tex_dir, "from_texture_dir.dds")), 4000)

    def test_narrow_track_aiw_detection_centering_and_config(self):
        import math
        import make_aiw
        import steam_paths

        # 1. Config parsing & validation for aiw_narrow_mode
        with tempfile.TemporaryDirectory() as root:
            cfg_def = steam_paths.load_config(base_dir=root)
            self.assertEqual(cfg_def["aiw_narrow_mode"], "auto")
            self.assertEqual(cfg_def["aiw_narrow_mode_source"], "default")

            ini_path = os.path.join(root, steam_paths.INI_NAME)
            with open(ini_path, "w", encoding="utf-8") as f:
                f.write("[track]\naiw_narrow_mode=on\n")
            cfg_on = steam_paths.load_config(base_dir=root)
            self.assertEqual(cfg_on["aiw_narrow_mode"], "on")
            self.assertEqual(cfg_on["aiw_narrow_mode_source"], "ini")

            with open(ini_path, "w", encoding="utf-8") as f:
                f.write("[track]\naiw_narrow_mode=bogus\n")
            with self.assertRaises(ValueError):
                steam_paths.load_config(base_dir=root)

        # Helper ring track probe with configurable radius and half-width
        class _RingProbe:
            def __init__(self, r_mid, half_w):
                self.r_mid = r_mid
                self.half_w = half_w

            def nearest(self, x, y, z, max_dy=2.5):
                r = math.hypot(x, z)
                return 0.0 if abs(r - self.r_mid) <= self.half_w else None

            def below(self, x, y, z, reach=1.5):
                return self.nearest(x, y, z, max_dy=reach)

        class _RingWall:
            def __init__(self, r_mid, half_w):
                self.r_mid = r_mid
                self.half_w = half_w

            def raycast(self, x, y, z, dx, dz, max_dist=22.0):
                # Distance until leaving ring walls
                d = 0.0
                while d <= max_dist:
                    r = math.hypot(x + dx * d, z + dz * d)
                    if abs(r - self.r_mid) > self.half_w:
                        return max(0.0, d - 0.1)
                    d += 0.1
                return max_dist

        # 2. Wide circuit (R=40m, width=12m) -> NOT narrow
        wide_pts = [
            (40.0 * math.cos(2 * math.pi * i / 80), 0.0, 40.0 * math.sin(2 * math.pi * i / 80))
            for i in range(80)
        ]
        wide_probe = _RingProbe(40.0, 6.0)
        wide_info = make_aiw.analyze_track_narrowness(wide_pts, wide_probe)
        self.assertFalse(wide_info["is_narrow"])
        self.assertGreater(wide_info["med_width"], 10.0)

        # 3. Narrow tight kart stadium (R=6m hairpins + 30m straights, width=5m)
        #    -> narrow & tight spacing (~2.3m), significantly denser than 4.5m.
        class _StadiumProbe:
            def __init__(self, half_straight, r_turn, half_w):
                self.hs = half_straight
                self.r = r_turn
                self.hw = half_w

            def _dist(self, x, z):
                cx = max(-self.hs, min(self.hs, x))
                return abs(math.hypot(x - cx, z) - self.r)

            def nearest(self, x, y, z, max_dy=2.5):
                return 0.0 if self._dist(x, z) <= self.hw else None

            def below(self, x, y, z, reach=1.5):
                return self.nearest(x, y, z, max_dy=reach)

        class _StadiumWall:
            def __init__(self, probe):
                self.probe = probe

            def raycast(self, x, y, z, dx, dz, max_dist=22.0):
                d = 0.0
                while d <= max_dist:
                    if self.probe.nearest(x + dx * d, y, z + dz * d) is None:
                        return max(0.0, d - 0.1)
                    d += 0.1
                return max_dist

        hs, rt = 15.0, 6.0
        narrow_pts = []
        for k in range(15):
            narrow_pts.append((-hs + 2.0 * hs * k / 15.0, 0.0, rt))
        for k in range(20):
            ang = math.pi * 0.5 - math.pi * k / 20.0
            narrow_pts.append((hs + rt * math.cos(ang), 0.0, rt * math.sin(ang)))
        for k in range(15):
            narrow_pts.append((hs - 2.0 * hs * k / 15.0, 0.0, -rt))
        for k in range(20):
            ang = -math.pi * 0.5 - math.pi * k / 20.0
            narrow_pts.append((-hs + rt * math.cos(ang), 0.0, rt * math.sin(ang)))

        narrow_probe = _StadiumProbe(hs, rt, 2.5)
        narrow_wall = _StadiumWall(narrow_probe)
        narrow_info = make_aiw.analyze_track_narrowness(narrow_pts, narrow_probe)
        self.assertTrue(narrow_info["is_narrow"])
        self.assertLess(narrow_info["med_width"], 6.0)
        self.assertLessEqual(narrow_info["spacing"], 2.5)

        wps_std, meta_std, _, _, _ = make_aiw.build_track_waypoints(
            narrow_pts, narrow_probe, narrow_probe, narrow_wall,
            spacing=make_aiw.SPACING, narrow=False,
        )
        wps_nar, meta_nar, _, _, _ = make_aiw.build_track_waypoints(
            narrow_pts, narrow_probe, narrow_probe, narrow_wall,
            spacing=narrow_info["spacing"], narrow=True,
        )
        # Narrow mode produces finer waypoints, keeps driving line closer to center,
        # and lowers curvature test_speed below 25 m/s in tight corners.
        self.assertGreater(len(wps_nar), len(wps_std))
        max_lat_std = max(abs(m["dry_lat"]) for m in meta_std)
        max_lat_nar = max(abs(m["dry_lat"]) for m in meta_nar)
        self.assertLessEqual(max_lat_nar, max_lat_std + 0.05)
        self.assertLess(max_lat_nar, 0.55)
        self.assertTrue(all(abs(m["test_speed"] - 25.0) < 1e-6 for m in meta_std))
        self.assertLess(min(m["test_speed"] for m in meta_nar), 15.0)

        # 4. Narrow start_grid_path_offsets keeps multipathlat tighter than +-1.5m
        starts = [((0.0, 0.0, rt), 0.0, "AC_START_0")]
        offs, _ = make_aiw.start_grid_path_offsets(
            wps_nar, starts, wp_meta=meta_nar, narrow=True, lane_spacing=1.8,
        )
        self.assertLessEqual(max(abs(l) for l, _ in offs), 1.45)
        self.assertLessEqual(max(abs(r) for _, r in offs), 1.45)

    def test_multilevel_pit_lane_ai_and_safe_pit_gate_clamping(self):
        import struct
        import finalize_track
        import make_aiw

        class _FlatGround:
            def on_road(self, x, z):
                return True

            def height(self, x, z, ref=0.0):
                return ref

        # Build a two-level main track:
        #   wp 0..19: ground floor (y=0.0) running +Z at x=0 (z=0..57)
        #   wp 20..39: upper deck (y=3.0) running -Z right above the pit area at x=12 (z=57..0)
        wps = []
        for i in range(20):
            wps.append((0.0, 0.0, float(i * 3), 2.5))
        for i in range(20):
            wps.append((12.0, 3.0, float((19 - i) * 3), 2.5))

        # Ground-floor pit stalls at x=10, y=0.0, facing +Z (opposite of the upper deck above them!)
        pits = [((10.0, 0.0, float(15 + i * 5)), 0.0, "AC_PIT_%d" % i) for i in range(5)]
        # AC pit_lane.ai: peels off ground floor at z=0, runs along x=10 (y=0) past boxes,
        # rejoins ground floor at z=57
        pit_ai_pts = [
            (0.2, 0.0, 0.0),
            (0.5, 0.0, 3.0),
            (5.0, 0.0, 6.0),
            (10.0, 0.0, 10.0),
            (10.0, 0.0, 20.0),
            (10.0, 0.0, 30.0),
            (10.0, 0.0, 40.0),
            (10.0, 0.0, 48.0),
            (5.0, 0.0, 54.0),
            (0.4, 0.0, 57.0),
        ]

        # 1. With AC pit_lane.ai: entry/exit must stay on ground floor (wp 0..19), not upper deck (20..39)
        pl = make_aiw.pitlane_from_ac(pits, wps, _FlatGround(), pit_ai_pts=pit_ai_pts)
        self.assertIsNotNone(pl)
        self.assertTrue(pl.get("from_pit_ai"))
        self.assertLess(pl["entry"], 20)
        self.assertLess(pl["exit"], 20)
        # Pit boxes stay in forward +Z order (not reversed by overhead deck!)
        self.assertLess(pl["boxes"][0][2], pl["boxes"][-1][2])

        # 2. Fallback without pit_lane.ai: 3D _nearest_main_wp stays on ground floor and preserves box heading
        pl_fb = make_aiw.pitlane_from_ac(pits, wps, _FlatGround(), pit_ai_pts=None)
        self.assertIsNotNone(pl_fb)
        self.assertLess(pl_fb["entry"], 20)
        self.assertLess(pl_fb["exit"], 20)
        self.assertLess(pl_fb["boxes"][0][2], pl_fb["boxes"][-1][2])

        # 3. stage_pit_gates places xpitin/xpitout bracketing the pit boxes, clear of main track,
        #    and clamped vertically below the y=3.0 upper bridge deck!
        with tempfile.TemporaryDirectory() as root:
            aiw_path = os.path.join(root, "multi.AIW")
            lines = ["[PITS]"]
            for bi, (bx, by, bz, _byaw) in enumerate(pl["boxes"]):
                lines.append("TeamIndex=%d" % bi)
                lines.append("PitPos=(%.3f,%.3f,%.3f)" % (bx, by, bz))
            lines.append("[Waypoint]")
            for i, (x, y, z, hw) in enumerate(wps):
                lines.extend([
                    "wp_pos=(%.4f,%.4f,%.4f)" % (x, y, z),
                    "wp_perp=(1.0000,0.0000,0.0000)",
                    "wp_width=(%.3f,%.3f,%.3f,%.3f)" % (hw, hw, hw, hw),
                    "wp_score=(%d,%.3f)" % (min(2, i // 14), i * 3.0),
                    "wp_branchID=(0)",
                ])
            for x, y, z, _yaw in pl["lane"]:
                lines.extend([
                    "wp_pos=(%.4f,%.4f,%.4f)" % (x, y, z),
                    "wp_perp=(1.0000,0.0000,0.0000)",
                    "wp_width=(2.000,2.000,2.500,2.500)",
                    "wp_score=(0,0.000)",
                    "wp_branchID=(1)",
                ])
            with open(aiw_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")

            gmts_dir = os.path.join(root, "gmts")
            os.makedirs(gmts_dir)
            finalize_track.stage_pit_gates(gmts_dir, aiw_path)
            for gname in ("xpitin", "xpitout"):
                with open(os.path.join(gmts_dir, gname + ".gmt"), "rb") as fh:
                    d = fh.read()
                corners = struct.unpack_from("<24f", d, 0x00C)
                xs, ys = corners[0::3], corners[1::3]
                # Must stay strictly below the y=3.0 upper deck!
                self.assertLess(max(ys), 2.8)
                # Must stay clear of ground-floor main track at x=0 (half_w=2.5)
                self.assertGreater(min(xs), 2.5)

    def test_non_ascii_gmt_names_are_sanitized_for_blender_and_finalize(self):
        import json

        # 1. blender_stage.sanitize must strip non-ASCII letters (like 'ñ' and mojibake)
        bs_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "blender_stage.py",
        )
        with open(bs_path, encoding="utf-8") as f:
            src = f.read()
        ns = {}
        start = src.index("def sanitize(")
        end = src.index("\n\n", start)
        exec(src[start:end], ns)
        self.assertEqual(ns["sanitize"]("mini_poste_señal"), "mini_poste_se_al")
        self.assertEqual(ns["sanitize"]("mini_poste_se\uffc3\uffb1al"), "mini_poste_se__al")
        self.assertTrue(ns["sanitize"]("señales_de_curva").isascii())

        # 2. finalize_track sanitizes non-ASCII GMT names during staging (e.g. --skip-geometry
        #    over an already-exported work dir), deduplicating collisions and updating SCN.
        with tempfile.TemporaryDirectory() as root:
            venue = "españa_test"
            out_dir = os.path.join(root, venue)
            gmt_dir = os.path.join(out_dir, "gmt")
            os.makedirs(gmt_dir)
            with open(os.path.join(out_dir, venue + ".tdf"), "w", encoding="utf-8") as f:
                f.write("[FEEDBACK]\nDry=1.000\n")

            bad_gmt = "mini_poste_se\uffc3\uffb1al.gmt"
            collide_gmt = "mini_poste_se__al.gmt"
            rows = []
            for fn, timing in (
                ("xfinish.gmt", True),
                ("xsector1.gmt", True),
                ("xsector2.gmt", True),
                (collide_gmt, False),
                (bad_gmt, False),
            ):
                with open(os.path.join(gmt_dir, fn), "wb") as f:
                    f.write(_make_rf2_gmt(os.path.splitext(fn)[0]))
                rows.append({
                    "gmt": fn, "mesh": os.path.splitext(fn)[0],
                    "physical": timing, "timing": timing,
                    "blend": False, "radius": 1.0,
                })
            with open(os.path.join(gmt_dir, "exported.json"), "w", encoding="utf-8") as f:
                json.dump(rows, f)

            seen_paths = []

            def fake_encrypt(stage, **_kwargs):
                for folder, _, names in os.walk(stage):
                    for n in names:
                        if n.lower().endswith((".gmt", ".dds")):
                            self.assertTrue(n.isascii(), "non-ASCII staged asset: %r" % n)
                            seen_paths.append(n)
                return len(seen_paths)

            with mock.patch.object(sys, "argv", ["finalize_track.py", out_dir, "--road-smoothness", "0"]), \
                    mock.patch("ams_crypt.encrypt_assets", side_effect=fake_encrypt):
                finalize_track.main()

            vdir = finalize_track.venue_dir_name(venue)
            lid = finalize_track.layout_identifier(venue)
            self.assertTrue(vdir.isascii())
            self.assertTrue(lid.isascii())
            self.assertIn("mini_poste_se__al.gmt", seen_paths)
            self.assertIn("mini_poste_se__al_2.gmt", seen_paths)
            scn_path = os.path.join(out_dir, "ams1", vdir, lid, lid + ".scn")
            with open(scn_path, encoding="utf-8") as f:
                scn = f.read()
            self.assertIn("MeshFile=mini_poste_se__al_2.gmt", scn)
            self.assertNotIn("\uffc3", scn)

    def test_offtrack_aux_safety_car_backwards_grid_and_wall_aware_pit_bay(self):
        import math
        import make_aiw

        # Straight-ish closed loop along -X at Z=14 (wp 0..19) returning at Z=-14 (wp 20..39)
        wps = []
        for i in range(20):
            wps.append((10.0 - i * 1.5, 0.0, 14.0, 2.0))
        for i in range(20):
            wps.append((-18.5 + i * 1.5, 0.0, -14.0, 2.0))

        # 1. Backwards AC_START grid (AC_START_0 behind AC_START_5 in -X travel) gets reversed
        backwards = [((8.0 - i * 2.0, 0.0, 14.0), -math.pi / 2.0, "AC_START_%d" % i) for i in range(6)]
        fixed = make_aiw.normalize_start_grid_order(backwards, wps)
        self.assertLess(fixed[0][0][0], fixed[-1][0][0])
        # Already-correct grid stays unchanged
        self.assertEqual(make_aiw.normalize_start_grid_order(fixed, wps), fixed)

        # 2. On-track AC_PIT_* on a closed circuit with a barrier wall at Z=16 having
        #    a doorway at X in [-10.5, -7.5] leading into an off-track pit bay at Z in [16.5, 24]
        class _BayGround:
            def on_road(self, x, z):
                return (-20.0 <= x <= 12.0 and 12.0 <= z <= 15.8) or (-11.0 <= x <= 9.0 and 16.0 <= z <= 23.8)
            def height(self, x, z, ref=0.0):
                return ref

        class _BayWall:
            def raycast(self, x, y, z, dx, dz, max_dist=20.0):
                d = 0.0
                while d <= max_dist:
                    px, pz = x + dx * d, z + dz * d
                    # Barrier wall at Z=15.9 except doorway X in [-10.5, -7.5]
                    if 15.8 <= pz <= 16.0 and not (-10.5 <= px <= -7.5):
                        return max(0.0, d)
                    # Back wall of pit bay at Z=24.0, side walls at X=-11.5 / +10.0
                    if pz >= 24.0 or (pz > 16.0 and (px <= -11.5 or px >= 10.0)):
                        return max(0.0, d)
                    d += 0.25
                return max_dist

        on_track_pits = [((8.0 - i * 2.0, 0.0, 14.0), -math.pi / 2.0, "AC_PIT_%d" % i) for i in range(6)]
        pl = make_aiw.pitlane_from_ac(
            on_track_pits, wps, _BayGround(), wall_probe=_BayWall(), is_open=False,
        )
        self.assertIsNotNone(pl)
        self.assertTrue(pl.get("from_bay"))
        # Pit boxes and garages must sit inside the off-track bay (Z >= 17.5), NOT on the main track
        for bx, _by, bz, _byaw in pl["boxes"]:
            self.assertGreaterEqual(bz, 17.5)
            self.assertLessEqual(bz, 23.0)
        # Entry/exit must NOT be at wp 0/1 finish
        self.assertNotIn(pl["entry"], (0, 1))

        # 3. pick_aux_spot keeps the Safety Car strictly clear of main wps, pit boxes, and pit lane
        class _ArenaProbe:
            def below(self, x, y, z, reach=5.0):
                return 0.0 if (-25.0 <= x <= 25.0 and -25.0 <= z <= 25.0) else None

        ax, ay, az, _ayaw = make_aiw.pick_aux_spot(wps, fixed, pl["boxes"], pl, _ArenaProbe())
        min_d_main = min(math.hypot(ax - wx, az - wz) for wx, _wy, wz, _wh in wps)
        min_d_box = min(math.hypot(ax - bx, az - bz) for bx, _by, bz, _ in pl["boxes"])
        self.assertGreaterEqual(min_d_main, 6.9)
        self.assertGreaterEqual(min_d_box, 4.4)

        # Floating track fallback (probe returns None outside track) still parks off-track
        class _VoidProbe:
            def below(self, x, y, z, reach=5.0):
                return None

        fx, _fy, fz, _ = make_aiw.pick_aux_spot(wps, fixed, pl["boxes"], pl, _VoidProbe())
        self.assertGreater(min(math.hypot(fx - wx, fz - wz) for wx, _wy, wz, _wh in wps), 20.0)

    def test_road_spec_map_preserves_uniform_nonzero_alpha_on_specular_roads(self):
        import numpy as np
        import bake_layers

        with tempfile.TemporaryDirectory() as root:
            tex_dir = os.path.join(root, "textures")
            tmp_dir = os.path.join(root, "tmp")
            os.makedirs(tex_dir)
            os.makedirs(tmp_dir)
            # Dummy 16x16 DDS header so dds_size() returns (16, 16)
            for fn in ("road_uniform1.dds", "road_uniform0.dds", "road_varied.dds"):
                hdr = bytearray(128)
                hdr[0:4] = b"DDS "
                struct.pack_into("<II", hdr, 12, 16, 16)
                with open(os.path.join(tex_dir, fn), "wb") as f:
                    f.write(hdr)

            written = {}

            def fake_write_dds(stem, rgb, alpha, out_dir, tmp, texconv, keep_coverage=None):
                written[stem] = (rgb.shape, float(rgb.mean()))
                return stem + ".dds"

            def fake_to_rgba(path, tmp, w, h):
                base = os.path.basename(path)
                img = np.full((h, w, 4), 0.5, dtype=np.float32)
                if base == "road_uniform1.dds":
                    img[:, :, 3] = 1.0
                elif base == "road_uniform0.dds":
                    img[:, :, 3] = 0.0
                else:
                    img[:, :, 3] = 1.0
                    img[0, :, 3] = 0.0
                return img

            files = {
                "road_uniform1.dds": "road_uniform1.dds",
                "road_uniform0.dds": "road_uniform0.dds",
                "road_varied.dds": "road_varied.dds",
            }
            with mock.patch.object(bake_layers, "to_rgba", side_effect=fake_to_rgba), \
                    mock.patch.object(bake_layers, "write_dds", side_effect=fake_write_dds):
                # 1. Uniform alpha=1.0 with ksSpecular=1.0 (e.g. Melbourne ROADLARG/ROADPITEXIT) -> emits 4x4 white spec map
                m_spec = {
                    "rf2_material": "ROADLARG",
                    "textures": {"txDiffuse": "road_uniform1.dds"},
                    "props": {"ksSpecular": 1.0},
                }
                got = bake_layers.road_spec_map(m_spec, tex_dir, tmp_dir, files, "texconv.exe")
                self.assertEqual(got, "ROADLARG_spec.dds")
                self.assertEqual(written["ROADLARG_spec"][0], (4, 4, 3))
                self.assertAlmostEqual(written["ROADLARG_spec"][1], 1.0, places=3)

                # 2. Uniform alpha=1.0 with low ksSpecular=0.02 -> returns None unless allow_uniform=True
                m_matte = {
                    "rf2_material": "ROAD_MATTE",
                    "textures": {"txDiffuse": "road_uniform1.dds"},
                    "props": {"ksSpecular": 0.02},
                }
                self.assertIsNone(bake_layers.road_spec_map(m_matte, tex_dir, tmp_dir, files, "texconv.exe"))
                got_sib = bake_layers.road_spec_map(
                    m_matte, tex_dir, tmp_dir, files, "texconv.exe", allow_uniform=True,
                )
                self.assertEqual(got_sib, "ROAD_MATTE_spec.dds")

                # 3. Uniform alpha=0.0 -> returns None even with ksSpecular=1.0 / allow_uniform=True
                m_zero = {
                    "rf2_material": "ROAD_ZERO",
                    "textures": {"txDiffuse": "road_uniform0.dds"},
                    "props": {"ksSpecular": 1.0},
                }
                self.assertIsNone(
                    bake_layers.road_spec_map(m_zero, tex_dir, tmp_dir, files, "texconv.exe", allow_uniform=True)
                )

                # 4. Varying alpha -> writes full-size specular map as before
                m_var = {
                    "rf2_material": "ROAD271",
                    "textures": {"txDiffuse": "road_varied.dds"},
                    "props": {"ksSpecular": 1.0},
                }
                got_var = bake_layers.road_spec_map(m_var, tex_dir, tmp_dir, files, "texconv.exe")
                self.assertEqual(got_var, "ROAD271_spec.dds")
                self.assertEqual(written["ROAD271_spec"][0], (16, 16, 3))

    def test_wall_clamped_road_edge_keeps_indoor_lanes_separate(self):
        import math
        import make_aiw

        class _IndoorFloor:
            # Continuous warehouse floor spanning all parallel lanes (-25..25 x -15..15)
            def nearest(self, x, y, z, max_dy=1.5):
                return 0.0 if (-25.0 <= x <= 25.0 and -15.0 <= z <= 15.0) else None

            def below(self, x, y, z, reach=1.5):
                return self.nearest(x, y, z, max_dy=reach)

        class _IndoorWalls:
            # Outer rectangle at x=+-20, z=+-6 and central divider wall at z=0 for -14 <= x <= 14
            def raycast(self, ox, oy, oz, dx, dz, max_dist=20.0, **kw):
                best = float(max_dist)
                # Horizontal walls at z = -6, 0 (for |x| <= 14), +6
                for wz, xlo, xhi in ((-6.0, -20.0, 20.0), (6.0, -20.0, 20.0), (0.0, -14.0, 14.0)):
                    if abs(dz) > 1e-8:
                        t = (wz - oz) / dz
                        if 0.05 < t < best:
                            hx = ox + dx * t
                            if xlo <= hx <= xhi:
                                best = t
                # Vertical walls at x = -20, +20
                for wx in (-20.0, 20.0):
                    if abs(dx) > 1e-8:
                        t = (wx - ox) / dx
                        if 0.05 < t < best:
                            hz = oz + dz * t
                            if -6.0 <= hz <= 6.0:
                                best = t
                return best

        # Oval racing line around the central divider: bottom straight z=-3 (+X),
        # right hairpin around x=+17, top straight z=+3 (-X), left hairpin around x=-17
        guide = []
        for i in range(15):
            guide.append((-14.0 + i * 2.0, 0.0, -3.0))
        for k in range(1, 8):
            a = -math.pi / 2.0 + math.pi * k / 8.0
            guide.append((14.0 + 3.0 * math.cos(a), 0.0, 3.0 * math.sin(a)))
        for i in range(15):
            guide.append((14.0 - i * 2.0, 0.0, 3.0))
        for k in range(1, 8):
            a = math.pi / 2.0 + math.pi * k / 8.0
            guide.append((-14.0 + 3.0 * math.cos(a), 0.0, 3.0 * math.sin(a)))

        floor = _IndoorFloor()
        walls = _IndoorWalls()

        ni = make_aiw.analyze_track_narrowness(guide, floor, wall_probe=walls)
        self.assertTrue(ni["is_narrow"])
        self.assertLess(ni["med_width"], 7.5)
        self.assertGreater(ni["med_width"], 5.0)

        wps, wp_meta, length, is_open, _gw = make_aiw.build_track_waypoints(
            guide, floor, floor, walls, spacing=ni["spacing"], narrow=True,
        )
        self.assertFalse(is_open)
        self.assertGreater(length, 65.0)
        # Bottom straight stays near z=-3, top straight stays near z=+3, zero wall crossings
        for i in range(len(wps)):
            a = wps[i]
            b = wps[(i + 1) % len(wps)]
            self.assertFalse(make_aiw._wall_crosses_move(walls, a[0], a[1], a[2], b[0], b[2], min_clear=0.0))
            if -10.0 <= a[0] <= 10.0:
                self.assertGreater(abs(a[2]), 1.8)

    def test_webp_and_tiff_textures_map_to_dds_and_detect_magic(self):
        import convert_track

        mapped = convert_track.texture_filenames([
            "dor.webp",
            "Daek-155_70R12C-104_101N-MS-2.w1220.h1220.fill.webp",
            "sign.tif",
            "wall.TIFF",
        ])
        self.assertEqual(mapped["dor.webp"], "dor.dds")
        self.assertTrue(
            mapped["Daek-155_70R12C-104_101N-MS-2.w1220.h1220.fill.webp"].endswith(".dds")
        )
        self.assertEqual(mapped["sign.tif"], "sign.dds")
        self.assertEqual(mapped["wall.TIFF"], "wall.dds")

        with tempfile.TemporaryDirectory() as td:
            webp_p = os.path.join(td, "dor.dds")
            with open(webp_p, "wb") as f:
                f.write(b"RIFF\x24\x00\x00\x00WEBPVP8 \x00\x00\x00\x00")
            self.assertEqual(fix_textures.image_kind(webp_p), ".webp")

            tif_le = os.path.join(td, "sign.dds")
            with open(tif_le, "wb") as f:
                f.write(b"II*\x00\x08\x00\x00\x00\x00\x00\x00\x00")
            self.assertEqual(fix_textures.image_kind(tif_le), ".tif")

            tif_be = os.path.join(td, "wall.dds")
            with open(tif_be, "wb") as f:
                f.write(b"MM\x00*\x00\x00\x00\x08\x00\x00\x00\x00")
            self.assertEqual(fix_textures.image_kind(tif_be), ".tif")

            # Non-WEBP RIFF (e.g. WAV) must not be misidentified as .webp
            wav_p = os.path.join(td, "sound.dds")
            with open(wav_p, "wb") as f:
                f.write(b"RIFF\x24\x00\x00\x00WAVEfmt ")
            self.assertIsNone(fix_textures.image_kind(wav_p))

    def test_make_cam_and_read_ini_ignore_stray_divider_lines(self):
        import convert_track
        import make_cam

        with tempfile.TemporaryDirectory() as td:
            cam_path = os.path.join(td, "cameras.ini")
            with open(cam_path, "w", encoding="utf-8") as f:
                f.write(
                    "[HEADER]\nVERSION=3\n\n"
                    "[CAMERA_0]\nNAME=CAM0\nPOSITION=1,2,-10.5DZ104\nFORWARD=0,0,1\nUP=0,1,0\n"
                    "MIN_FOV=30\nMAX_FOV=30\n\n"
                    "-------------------------------------------------------------------------------------\n\n"
                    "[CAMERA_1]\nNAME=CAM1\nPOSITION=4,5,6\nFORWARD=1,0,0\nUP=0,1,0\n"
                    "[CAMERA_2]\nNAME=BAD\nPOSITION=bad,val,here\nFORWARD=1,0,0\nUP=0,1,0\n"
                )
            cams = make_cam.read_cameras(td)
            self.assertEqual(len(cams), 2)
            self.assertEqual(cams[0]["pos"], [-1.0, 2.0, -10.5])
            self.assertEqual(cams[1]["pos"], [-4.0, 5.0, 6.0])

            ini = convert_track.read_ini(cam_path)
            self.assertEqual(ini["CAMERA_1"]["NAME"], "CAM1")

    def test_make_aiw_collect_captures_unmatched_physical_floor_as_fallback_road(self):
        import make_aiw
        import convert_track

        ident = [1.0, 0.0, 0.0, 0.0,
                 0.0, 1.0, 0.0, 0.0,
                 0.0, 0.0, 1.0, 0.0,
                 0.0, 0.0, 0.0, 1.0]

        def _mesh(name):
            return types.SimpleNamespace(
                name=name, type=2, parent=None, matrix=ident,
                raw=None, vertex_count=3,
                verts=[(0.0, 0.0, 0.0), (5.0, 0.0, 0.0), (0.0, 0.0, 5.0)],
                indices=[0, 1, 2],
            )

        fake_kn5 = types.SimpleNamespace(
            walk=lambda: [_mesh("1FLOOR0"), _mesh("1WALL0"), _mesh("1OUT0"), _mesh("1PIT0")]
        )
        valid = {"ROAD", "PIT"}
        known = {"ROAD", "PIT", "OUT"} | set(convert_track.SURFACE_MAP.keys())
        road = make_aiw.TriangleBuffer()
        solid = make_aiw.TriangleBuffer()
        unmatched = make_aiw.TriangleBuffer()
        make_aiw.collect(fake_kn5, valid, road, solid,
                         unmatched_road=unmatched, known_keys=known)
        self.assertEqual(len(solid), 4)
        self.assertEqual(len(road), 1)       # 1PIT0
        self.assertEqual(len(unmatched), 1)  # 1FLOOR0 only (not 1WALL0 or 1OUT0)

    def test_albedo_cap_options_config_bake_and_material_stage(self):
        import bake_layers
        import steam_paths

        with tempfile.TemporaryDirectory() as root:
            cfg = steam_paths.load_config(root)
            self.assertEqual(cfg["surface_albedo"], 115.0)
            self.assertEqual(cfg["cutout_albedo"], 115.0)
            self.assertEqual(cfg["ground_albedo"], 115.0)
            self.assertEqual(cfg["surface_albedo_source"], "default")
            self.assertEqual(cfg["cutout_albedo_source"], "default")
            self.assertEqual(cfg["ground_albedo_source"], "default")

            ini = os.path.join(root, "ac2ams1.ini")
            with open(ini, "w", encoding="utf-8") as f:
                f.write("[track]\nsurface_albedo=185\ncutout_albedo=170\nground_albedo=145\n")
            cfg = steam_paths.load_config(root)
            self.assertEqual(cfg["surface_albedo"], 185.0)
            self.assertEqual(cfg["cutout_albedo"], 170.0)
            self.assertEqual(cfg["ground_albedo"], 145.0)
            self.assertEqual(cfg["surface_albedo_source"], "ini")

            for bad in ("0", "-10", "256", "nan", "abc"):
                with open(ini, "w", encoding="utf-8") as f:
                    f.write("[track]\nsurface_albedo=%s\n" % bad)
                with self.assertRaises(ValueError):
                    steam_paths.load_config(root)

        drawn = {
            "wall_white": {"shader": "ksPerPixel", "ac_material": "wall", "flatness": 0.0, "track_surface": False},
            "fence_at": {"shader": "ksPerPixelAT", "ac_material": "fence", "flatness": 0.0, "track_surface": False},
            "road_line": {"shader": "ksPerPixel", "ac_material": "whiteline", "flatness": 1.0, "track_surface": True, "alpha_test": True},
        }
        lums = {"wall_white": 180.0, "fence_at": 160.0, "road_line": 200.0}
        p90 = {"wall_white": 200.0, "fence_at": 180.0, "road_line": 210.0}
        cutouts = {"fence_at"}

        dim_def = bake_layers.albedo_caps(drawn, lums, p90, cutouts)
        self.assertEqual(set(dim_def), {"wall_white", "fence_at", "road_line"})

        dim_custom = bake_layers.albedo_caps(
            drawn, lums, p90, cutouts,
            surface_albedo=205.0, cutout_albedo=170.0, ground_albedo=145.0,
        )
        self.assertEqual(set(dim_custom), {"road_line"})
        self.assertAlmostEqual(dim_custom["road_line"], 0.70, places=5)

        dim_off = bake_layers.albedo_caps(
            drawn, lums, p90, cutouts,
            surface_albedo=255.0, cutout_albedo=255.0, ground_albedo=255.0,
        )
        self.assertEqual(dim_off, {})

        class _StubMat:
            def __init__(self, *a, **kw):
                pass
            def __matmul__(self, _other):
                return self
            @staticmethod
            def Diagonal(*a, **kw):
                return _StubMat()

        stub_math = types.SimpleNamespace(Matrix=_StubMat, Vector=_StubMat)
        with mock.patch.dict(sys.modules, {"bpy": types.SimpleNamespace(),
                                           "addon_utils": types.SimpleNamespace(),
                                           "mathutils": stub_math}):
            import importlib
            bs = importlib.import_module("blender_stage")
            self.assertEqual(bs.effective_material_albedo_cap(None, 70.0), 70.0)
            self.assertEqual(bs.effective_material_albedo_cap(115.0, 70.0), 70.0)
            self.assertEqual(bs.effective_material_albedo_cap(115.0, 65.0), 65.0)
            self.assertEqual(bs.effective_material_albedo_cap(185.0, 70.0), 185.0)
            self.assertEqual(bs.effective_material_albedo_cap(170.0, 65.0), 170.0)
            self.assertEqual(bs.effective_material_albedo_cap(255.0, 70.0), 255.0)

    def test_road_and_tree_brightness_albedo_and_effective_ini(self):
        import io
        import contextlib
        import bake_layers
        import check_setup
        import steam_paths

        with tempfile.TemporaryDirectory() as root:
            cfg = steam_paths.load_config(root)
            self.assertEqual(cfg["road_brightness"], 1.0)
            self.assertIs(cfg["preserve_road_brightness"], True)
            self.assertEqual(cfg["tree_brightness"], 1.0)
            self.assertEqual(cfg["road_albedo"], 0.0)
            self.assertEqual(cfg["tree_albedo"], 0.0)
            self.assertEqual(cfg["grass_albedo"], 0.0)
            self.assertEqual(cfg["grass_albedo_source"], "default")

            ini = os.path.join(root, "ac2ams1.ini")
            with open(ini, "w", encoding="utf-8") as f:
                f.write(
                    "[track]\n"
                    "road_brightness=2.5\n"
                    "preserve_road_brightness=false\n"
                    "tree_brightness=0.75\n"
                    "road_albedo=95\n"
                    "tree_albedo=48\n"
                    "grass_albedo=80\n"
                )
            cfg = steam_paths.load_config(root)
            self.assertEqual(cfg["road_brightness"], 2.5)
            self.assertEqual(cfg["road_brightness_source"], "ini")
            self.assertIs(cfg["preserve_road_brightness"], False)
            self.assertEqual(cfg["tree_brightness"], 0.75)
            self.assertEqual(cfg["road_albedo"], 95.0)
            self.assertEqual(cfg["tree_albedo"], 48.0)
            self.assertEqual(cfg["grass_albedo"], 80.0)
            self.assertEqual(cfg["grass_albedo_source"], "ini")

            for key, bad in (
                ("road_brightness", "0.05"),
                ("road_brightness", "12.0"),
                ("tree_brightness", "0.05"),
                ("tree_brightness", "4.0"),
                ("road_albedo", "-1"),
                ("road_albedo", "256"),
                ("tree_albedo", "-1"),
                ("tree_albedo", "256"),
                ("grass_albedo", "-1"),
                ("grass_albedo", "256"),
                ("grass_albedo", "nan"),
            ):
                with open(ini, "w", encoding="utf-8") as f:
                    f.write("[track]\n%s=%s\n" % (key, bad))
                with self.assertRaises(ValueError):
                    steam_paths.load_config(root)

            # Effective INI write & round-trip load
            eff_dir = os.path.join(root, "eff")
            os.makedirs(eff_dir)
            eff_path = os.path.join(eff_dir, steam_paths.INI_NAME)
            steam_paths.write_effective_config(eff_path, {
                "road_brightness": 1.8,
                "preserve_road_brightness": False,
                "tree_brightness": 0.8,
                "road_albedo": 100.0,
                "tree_albedo": 40.0,
                "grass_albedo": 72.0,
            })
            round_trip = steam_paths.load_config(eff_dir)
            self.assertEqual(round_trip["road_brightness"], 1.8)
            self.assertIs(round_trip["preserve_road_brightness"], False)
            self.assertEqual(round_trip["tree_brightness"], 0.8)
            self.assertEqual(round_trip["road_albedo"], 100.0)
            self.assertEqual(round_trip["tree_albedo"], 40.0)
            self.assertEqual(round_trip["grass_albedo"], 72.0)

            # Grouped check_setup output separates CLI, INI, and defaults
            with open(ini, "w", encoding="utf-8") as f:
                f.write("[track]\nroad_brightness=2.0\ntree_brightness=1.0\nroad_smoothness=0.5\nuse_default_road_bump_amp=half\n")
            buf = io.StringIO()
            with mock.patch.object(steam_paths, "APP_DIR", root), \
                 contextlib.redirect_stdout(buf):
                check_setup.check(need_blender=False, tree_albedo=45.0, grass_albedo=80.0)
            out = buf.getvalue()
            self.assertIn("(from CLI)", out)
            self.assertIn("tree_albedo=45", out)
            self.assertIn("grass_albedo=80", out)
            self.assertIn("(from INI)", out)
            self.assertIn("road_brightness=2.0", out)
            self.assertIn("tree_brightness=1.0 (default)", out)
            self.assertIn("road_smoothness=0.5 (default)", out)
            self.assertIn("use_default_road_bump_amp=half (default)", out)
            self.assertIn("(defaults)", out)

        # Shipped ac2ams1.ini values must all match TRACK_CONFIG_DEFAULTS
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        shipped_cfg = steam_paths.load_config(repo_root)
        self.assertTrue(shipped_cfg["exists"])
        for key, default_val in steam_paths.TRACK_CONFIG_DEFAULTS.items():
            self.assertEqual(
                shipped_cfg[key], default_val,
                "Shipped ac2ams1.ini %s=%r does not match default %r"
                % (key, shipped_cfg[key], default_val),
            )

        # bake_layers road & tree helpers
        road_row = {
            "render": True, "flatness": 1.0, "surface": "ROAD",
            "rf2_material": "road_main", "ac_material": "asphalt",
            "under_rubber": True,
            "props": {"ksDiffuse": 0.90, "ksAmbient": 0.70},
        }
        self.assertTrue(bake_layers.is_road_tarmac(road_row))
        self.assertGreater(
            bake_layers.road_ac_lift(road_row, preserve_road_brightness=True),
            bake_layers.ROAD_LIFT,
        )
        self.assertEqual(
            bake_layers.road_ac_lift(road_row, preserve_road_brightness=False),
            bake_layers.ROAD_LIFT,
        )
        kerb_row = {
            "render": True, "flatness": 1.0, "surface": "KERB",
            "rf2_material": "rmbl_curb", "ac_material": "curb_red",
        }
        self.assertFalse(bake_layers.is_road_tarmac(kerb_row))
        self.assertEqual(bake_layers.road_tarmac_scale(50.0, 1.0, 0.0), 1.0)
        self.assertAlmostEqual(bake_layers.road_tarmac_scale(50.0, 1.0, 100.0), 2.0)
        self.assertAlmostEqual(bake_layers.road_tarmac_scale(50.0, 1.5, 100.0), 3.0)

        tree_row = {
            "render": True, "shader": "ksTree", "ac_material": "trees_01",
            "card_height": 6.0, "textures": {"txDiffuse": "oak.dds"},
        }
        grass_row = {
            "render": True, "shader": "ksGrass", "ac_material": "grass_card",
            "card_height": 0.4, "ac_normals_up": 1.0,
            "textures": {"txDiffuse": "grass.dds"},
        }
        self.assertTrue(bake_layers.is_tree_foliage(tree_row))
        self.assertFalse(bake_layers.is_tree_foliage(grass_row))
        # Far ksTree layers flagged backdrop count as trees; other backdrops do not
        self.assertTrue(bake_layers.is_tree_foliage(
            dict(tree_row, backdrop=True, ac_material="bo_tree_far")))
        self.assertFalse(bake_layers.is_tree_foliage({
            "render": True, "shader": "ksPerPixelAT", "alpha_test": True,
            "backdrop": True, "ac_material": "treeline_far", "card_height": 20.0,
            "textures": {"txDiffuse": "treeline.dds"},
        }))
        self.assertEqual(bake_layers.tree_foliage_scale(80.0, 1.0, 0.0), 1.0)
        self.assertAlmostEqual(bake_layers.tree_foliage_scale(80.0, 1.0, 40.0), 0.5)
        self.assertAlmostEqual(bake_layers.tree_foliage_scale(80.0, 0.8, 40.0), 0.4)
        self.assertAlmostEqual(
            bake_layers.grass_card_scale(1.0, 0.0, 160.0), 0.8
        )
        self.assertAlmostEqual(
            bake_layers.grass_card_scale(1.0, 80.0, 160.0), 0.4
        )
        self.assertAlmostEqual(
            bake_layers.grass_card_scale(2.0, 80.0, 160.0), 0.8
        )

    def test_shadow_bake_rf1_gmt_subdivision_alpha_and_dynamic_casters(self):
        import numpy as np
        import shadow_bake

        def _make_rf1_quad_gmt(name, corners, texture="base.dds", normal=(0.0, 1.0, 0.0),
                               include_faces=False):
            raw = bytearray(gmt_rf1.make_quad_rf1_gmt(name, corners, texture=texture))
            # make_quad_rf1_gmt writes double-sided 8 verts; set uniform upward/custom normals
            nmesh, moff_r, nface, foff_r, nnorm, noff_r, _b0, _fv_r = struct.unpack_from("<8I", raw, 0x174)
            moff = moff_r + 4
            voff = struct.unpack_from("<I", raw, moff + 4)[0] + 4
            vcount = struct.unpack_from("<I", raw, moff + 0x18)[0]
            for vi in range(vcount):
                struct.pack_into("<3f", raw, voff + vi * gmt_rf1.RF1_VERTEX_SIZE + 12, *normal)
            if not include_faces:
                struct.pack_into("<8I", raw, 0x174, nmesh, moff_r, 0, 0, 0, 0, 0, voff - 4)
            return bytes(raw)

        # 1) Solar direction sanity (Spa-Francorchamps 50.44 N, July 1, 08:00 -> ~36.5 deg elev).
        self.assertEqual(shadow_bake.DEFAULT_NORTH_DIR, 0.0)
        self.assertIn("NorthDirection = 0", finalize_track.GDB)
        sun_vec, eff_elev, azim, raw_elev = shadow_bake.sun_direction("08:00")
        self.assertAlmostEqual(sum(c * c for c in sun_vec), 1.0, places=5)
        self.assertGreater(eff_elev, 30.0)
        self.assertLess(eff_elev, 45.0)
        self.assertGreater(sun_vec[1], 0.5)

        with tempfile.TemporaryDirectory() as root:
            gmt_dir = os.path.join(root, "gmt")
            maps_dir = os.path.join(root, "maps")
            lay_dir = os.path.join(root, "track")
            os.makedirs(gmt_dir)
            os.makedirs(maps_dir)
            os.makedirs(lay_dir)

            # AIW centerline along Z from z=-20..+20 at x=0, y=0.
            aiw_path = os.path.join(lay_dir, "track.AIW")
            with open(aiw_path, "w", encoding="utf-8") as f:
                for i in range(9):
                    z = -20.0 + i * 5.0
                    f.write("wp_pos=(0.000,0.000,%.3f)\nwp_width=(6.0,6.0,10.0,10.0)\nwp_branchID=(0)\n" % z)

            # Coarse visual road quad (20m x 20m at y=0, with FaceData kept to test rF1 32B FaceData rebuild).
            road_path = os.path.join(gmt_dir, "vis_road.gmt")
            with open(road_path, "wb") as f:
                f.write(_make_rf1_quad_gmt(
                    "vis_road",
                    ((-10.0, 0.0, -10.0), (10.0, 0.0, -10.0), (10.0, 0.0, 10.0), (-10.0, 0.0, 10.0)),
                    include_faces=True,
                ))

            # Far off-track ground (> 40 m away from AIW) should NOT be subdivided.
            far_ground_path = os.path.join(gmt_dir, "far_grass.gmt")
            with open(far_ground_path, "wb") as f:
                f.write(_make_rf1_quad_gmt(
                    "far_grass",
                    ((90.0, 0.0, -10.0), (120.0, 0.0, -10.0), (120.0, 0.0, 10.0), (90.0, 0.0, 10.0)),
                    include_faces=False,
                ))

            # Overhead bridge spanning across road at y=6.0 along sun ray above origin.
            sx, sy, sz = sun_vec
            bx = sx * (6.0 / sy)
            bz = sz * (6.0 / sy)
            bridge_path = os.path.join(gmt_dir, "bridge.gmt")
            with open(bridge_path, "wb") as f:
                f.write(_make_rf1_quad_gmt(
                    "bridge",
                    ((bx - 8.0, 6.0, bz - 3.0), (bx + 8.0, 6.0, bz - 3.0),
                     (bx + 8.0, 6.0, bz + 3.0), (bx - 8.0, 6.0, bz + 3.0)),
                    include_faces=False,
                ))

            # Near-track tall building at x=12, y=0..10, z=-5..+5.
            bldg_path = os.path.join(gmt_dir, "pit_bldg.gmt")
            with open(bldg_path, "wb") as f:
                f.write(_make_rf1_quad_gmt(
                    "pit_bldg",
                    ((12.0, 0.0, -5.0), (12.0, 0.0, 5.0), (12.0, 10.0, 5.0), (12.0, 10.0, -5.0)),
                    normal=(-1.0, 0.0, 0.0),
                    include_faces=False,
                ))

            # Back-facing solid wall facing strictly away from sun (-sun_vec) underneath bridge.
            backwall_path = os.path.join(gmt_dir, "back_wall.gmt")
            with open(backwall_path, "wb") as f:
                f.write(_make_rf1_quad_gmt(
                    "back_wall",
                    ((-2.0, 0.0, -2.0), (2.0, 0.0, -2.0), (2.0, 0.0, 2.0), (-2.0, 0.0, 2.0)),
                    normal=(-sx, -sy, -sz),
                    include_faces=False,
                ))

            # Test overhead bridge + near-track structure dynamic caster selection.
            exported = [
                {
                    "gmt": "vis_road.gmt", "render": True, "physical": False, "tris": 4, "radius": 14.0,
                    "_meta": {"render": True, "cast_shadows": False, "track_surface": True,
                              "ground_like": True, "rf2_material": "road_asph", "upward": 1.0},
                },
                {
                    "gmt": "far_grass.gmt", "render": True, "physical": False, "tris": 4, "radius": 20.0,
                    "_meta": {"render": True, "cast_shadows": False, "track_surface": False,
                              "ground_like": True, "rf2_material": "gras_far", "upward": 1.0},
                },
                {
                    "gmt": "bridge.gmt", "render": True, "physical": False, "tris": 4, "radius": 10.0,
                    "_meta": {"render": True, "cast_shadows": True, "track_surface": False,
                              "ground_like": False, "rf2_material": "bridge_mat", "upward": 0.4},
                },
                {
                    "gmt": "pit_bldg.gmt", "render": True, "physical": False, "tris": 4, "radius": 10.0,
                    "_meta": {"render": True, "cast_shadows": True, "track_surface": False,
                              "ground_like": False, "rf2_material": "bldg_mat", "upward": 0.0},
                },
                {
                    "gmt": "back_wall.gmt", "render": True, "physical": False, "tris": 4, "radius": 3.0,
                    "_meta": {"render": True, "cast_shadows": False, "track_surface": False,
                              "ground_like": False, "rf2_material": "wall_mat", "upward": 0.0},
                },
            ]
            # Place a bridge directly centered over x=0, z=0 for overhead detection test
            center_bridge = os.path.join(gmt_dir, "bridge_center.gmt")
            with open(center_bridge, "wb") as f:
                f.write(_make_rf1_quad_gmt(
                    "bridge_center",
                    ((-7.0, 6.0, -2.0), (7.0, 6.0, -2.0), (7.0, 6.0, 2.0), (-7.0, 6.0, 2.0)),
                    include_faces=False,
                ))
            exported.append({
                "gmt": "bridge_center.gmt", "render": True, "physical": False, "tris": 4, "radius": 8.0,
                "_meta": {"render": True, "cast_shadows": True, "track_surface": False,
                          "ground_like": False, "rf2_material": "bridge_c", "upward": 0.4},
            })

            # Roadside tree canopy along sun ray above origin (static baked caster,
            # NOT promoted to live Dynamic bridge/structure).
            tree_canopy_path = os.path.join(gmt_dir, "tree_canopy.gmt")
            with open(tree_canopy_path, "wb") as f:
                f.write(_make_rf1_quad_gmt(
                    "tree_canopy",
                    ((bx - 6.0, 6.0, bz - 3.0), (bx + 6.0, 6.0, bz - 3.0),
                     (bx + 6.0, 6.0, bz + 3.0), (bx - 6.0, 6.0, bz + 3.0)),
                    include_faces=False,
                ))
            exported.append({
                "gmt": "tree_canopy.gmt", "render": True, "physical": False, "tris": 4, "radius": 7.0,
                "_meta": {"render": True, "cast_shadows": True, "track_surface": False,
                          "ground_like": False, "shader": "ksTree", "rf2_material": "tree_canopy",
                          "upward": 0.4},
            })

            br = finalize_track.apply_overhead_bridge_casters(exported, gmt_dir=gmt_dir, aiw_path=aiw_path)
            self.assertGreaterEqual(br["bridges"], 1)
            self.assertEqual(exported[-2]["shadow"], ("Solid", 128, "Dynamic"))
            st = finalize_track.apply_near_track_structure_casters(exported, gmt_dir=gmt_dir, aiw_path=aiw_path)
            self.assertGreaterEqual(st["structures"], 1)
            self.assertEqual(exported[3]["shadow"], ("Solid", 128, "Dynamic"))
            self.assertIsNone(exported[-1].get("shadow"))

            # Run baked shadow pass in `baked` mode: non-live static casters (tree_canopy)
            # are baked into road (road subdivided & darkened), while live dynamic bridge/structure
            # casters are skipped from static baking to avoid double-darkening tarmac.
            stats = shadow_bake.bake_staged_shadows(
                root, exported, mode="baked", track_time="08:00",
                is_tree_fn=finalize_track.is_tree_or_grass_object,
            )
            self.assertEqual(stats["casters"], 1)
            self.assertGreater(stats["subdivided_gmts"], 0)
            self.assertGreater(stats["verts_shadowed"], 0)

            # Visual road was subdivided, darkened in shadow, alpha kept 255, and 32B FaceData rebuilt!
            parsed_road = shadow_bake._parse_rf1_gmt(road_path)
            self.assertGreater(parsed_road["meshes"][0]["vcount"], 8)
            self.assertGreater(parsed_road["nface"], 4)
            dcol = parsed_road["meshes"][0]["dcolor"]
            self.assertLess(int(dcol[:, :3].min()), 200)
            self.assertTrue(np.all(dcol[:, 3] == 255))

            # Far off-track ground (> 40m from AIW) was NOT subdivided.
            parsed_far = shadow_bake._parse_rf1_gmt(far_ground_path)
            self.assertEqual(parsed_far["meshes"][0]["vcount"], 8)

            # Back-facing solid wall was NOT double-darkened (stays 255).
            parsed_bw = shadow_bake._parse_rf1_gmt(backwall_path)
            self.assertTrue(np.all(parsed_bw["meshes"][0]["dcolor"][:, :3] == 255))

            # Receiver budget caps to max_receivers prioritizing road ahead of off-track terrain.
            rec_rows = [
                {"gmt": "r%d.gmt" % i, "render": True, "physical": True, "shadow_receiver": True,
                 "aiw_dist": float(i), "_meta": {"track_surface": True, "rf2_material": "road_1"}}
                for i in range(5)
            ] + [
                {"gmt": "g%d.gmt" % i, "render": True, "physical": False, "shadow_receiver": True,
                 "aiw_dist": float(i), "_meta": {"track_surface": False, "ground_like": True, "rf2_material": "gras_1"}}
                for i in range(10)
            ]
            rb = finalize_track.apply_shadow_receiver_budget(rec_rows, max_receivers=7)
            self.assertEqual(rb["kept"], 7)
            self.assertEqual(rb["dropped"], 8)
            self.assertTrue(all(r["shadow_receiver"] for r in rec_rows[:5]))

            # In baked mode, live bridge/structure casters (direct ShadowCaster or
            # ShadowObject proxy) are skipped from static baking to avoid double-darkening.
            bridge_row = {
                "gmt": "bridge.gmt", "render": True, "physical": False,
                "shadow": ("Solid", 256, "Dynamic"),
                "_meta": {"render": True, "cast_shadows": True, "upward": 0.4},
            }
            proxy_row = {
                "gmt": "pit_bldg.gmt", "render": True, "physical": False,
                "shadow": None,
                "shadow_proxy": {"gmt": "pit_bldg_shobj.gmt", "shadow": ("Solid", 256, "Dynamic")},
                "_meta": {"render": True, "cast_shadows": True, "upward": 0.0},
            }
            static_tree_row = {
                "gmt": "tree.gmt", "render": True, "physical": False,
                "shadow": None,
                "_meta": {"render": True, "cast_shadows": True, "upward": 0.0},
            }
            self.assertFalse(shadow_bake._is_bake_caster(bridge_row["_meta"], bridge_row, "baked", finalize_track.is_tree_or_grass_object))
            self.assertFalse(shadow_bake._is_bake_caster(proxy_row["_meta"], proxy_row, "baked", finalize_track.is_tree_or_grass_object))
            self.assertTrue(shadow_bake._is_bake_caster(static_tree_row["_meta"], static_tree_row, "baked", finalize_track.is_tree_or_grass_object))

            # Pre-encrypt hook in ams_crypt.encrypt_assets runs on unencrypted rF1 GMTs before encryption.
            enc_dir = os.path.join(root, "enc_order")
            os.makedirs(enc_dir)
            rf2_sample = os.path.join(enc_dir, "road.gmt")
            with open(rf2_sample, "wb") as f:
                f.write(_make_rf2_gmt("road"))
            hook_saw_rf1 = []
            def _hook(stage_root):
                with open(rf2_sample, "rb") as rf:
                    raw_now = rf.read()
                hook_saw_rf1.append(gmt_rf1.is_rf1_gmt(raw_now))
            def _fake_enc(src, dst, key, sig):
                with open(dst, "wb") as fh:
                    fh.write(struct.pack("<QQ", sig ^ key, key))
            with mock.patch.object(ams_crypt, "_library", return_value=types.SimpleNamespace(encrypt_file=_fake_enc)):
                ams_crypt.encrypt_assets(enc_dir, pre_encrypt_hook=_hook)
            self.assertEqual(hook_saw_rf1, [True])

    def test_grass_brightness_and_green_two_stage_ground_cap(self):
        import ast
        import bake_layers
        import steam_paths

        with tempfile.TemporaryDirectory() as root:
            cfg = steam_paths.load_config(root)
            self.assertEqual(cfg["grass_brightness"], 1.0)
            self.assertEqual(cfg["grass_brightness_source"], "default")
            self.assertEqual(cfg["grass_card_max_height"], 1.0)
            self.assertEqual(cfg["grass_card_max_height_source"], "default")

            ini = os.path.join(root, steam_paths.INI_NAME)
            with open(ini, "w", encoding="utf-8") as f:
                f.write("[track]\ngrass_brightness=1.35\ngrass_card_max_height=1.5\n")
            cfg = steam_paths.load_config(root)
            self.assertAlmostEqual(cfg["grass_brightness"], 1.35, places=6)
            self.assertEqual(cfg["grass_brightness_source"], "ini")
            self.assertAlmostEqual(cfg["grass_card_max_height"], 1.5, places=6)
            self.assertEqual(cfg["grass_card_max_height_source"], "ini")

            for bad in ("0", "0.05", "3.5", "nan", "abc"):
                with open(ini, "w", encoding="utf-8") as f:
                    f.write("[track]\ngrass_brightness=%s\n" % bad)
                with self.assertRaises(ValueError):
                    steam_paths.load_config(root)
            for bad in ("-0.1", "nan", "inf", "abc"):
                with open(ini, "w", encoding="utf-8") as f:
                    f.write("[track]\ngrass_card_max_height=%s\n" % bad)
                with self.assertRaises(ValueError):
                    steam_paths.load_config(root)

        bush = {
            "shader": "ksGrass",
            "card_height": 1.35,
            "ac_normals_up": 1.0,
            "alpha_test": True,
        }
        self.assertFalse(bake_layers.is_grass_card(bush))
        self.assertTrue(bake_layers.is_grass_card(bush, 1.5))
        self.assertFalse(bake_layers.is_tree_foliage(bush, 1.5))
        self.assertAlmostEqual(bake_layers.grass_card_scale(1.0), 0.8, places=5)
        self.assertAlmostEqual(bake_layers.grass_card_scale(1.25), 1.0, places=5)
        self.assertAlmostEqual(bake_layers.grass_card_scale(0.5), 0.4, places=5)

        lawn = {
            "render": True, "two_stage": {"base": "grass_shad_base.dds", "detail": "grass_shad_detail.dds"},
            "flatness": 0.98, "ac_material": "grass-shad", "rf2_material": "grass_shad",
            "surface": "GRASS", "track_surface": True, "grass_fx": False,
        }
        self.assertTrue(bake_layers.is_green_two_stage_ground(lawn, [175.5, 197.7, 105.7]))
        self.assertFalse(bake_layers.is_green_two_stage_ground(lawn, [180.0, 165.0, 130.0]))
        self.assertFalse(bake_layers.is_green_two_stage_ground(dict(lawn, grass_fx=True), [175.5, 197.7, 105.7]))
        road = dict(lawn, ac_material="ROAD", rf2_material="road_main", surface="ROAD")
        self.assertFalse(bake_layers.is_green_two_stage_ground(road, [90.0, 95.0, 90.0]))
        self.assertFalse(bake_layers.is_green_two_stage_ground(dict(lawn, flatness=0.2), [175.5, 197.7, 105.7]))

        self.assertEqual(bake_layers.ground_two_stage_cap_scale(130.0, 140.0), 1.0)
        self.assertAlmostEqual(bake_layers.ground_two_stage_cap_scale(188.0, 140.0), 0.75, places=5)
        self.assertAlmostEqual(bake_layers.ground_two_stage_cap_scale(160.0, 140.0), 0.90, places=5)
        self.assertEqual(bake_layers.ground_two_stage_cap_scale(220.0, 0.0), 1.0)

        bs_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "blender_stage.py",
        )
        with open(bs_path, encoding="utf-8") as f:
            src = f.read()
        tree = ast.parse(src, bs_path)
        fn_node = next(
            n for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name == "track_has_dimmed_grass_ground"
        )
        ns = {}
        exec(compile(ast.Module(body=[fn_node], type_ignores=[]), bs_path, "exec"), ns)
        has_dimmed = ns["track_has_dimmed_grass_ground"]

        self.assertFalse(has_dimmed(
            [{"render": True, "rf2_material": "grass_shad", "grass_fx": False}],
            {"grass_shad": [175.0, 198.0, 106.0]},
        ))
        self.assertFalse(has_dimmed(
            [{"render": True, "rf2_material": "sand", "grass_fx": True}],
            {"sand": [180.0, 165.0, 130.0]},
        ))
        self.assertTrue(has_dimmed(
            [{"render": True, "rf2_material": "grass_shad", "grass_fx": True}],
            {"grass_shad": [175.0, 198.0, 106.0]},
        ))

    def test_ams1_shadow_proxies_full_dynamic_promotion_and_rz_shadow_shader(self):
        import shadow_bake

        # 1. High-poly bridge (> 2500 tris) is decimated into a low-poly ShadowObject proxy GMT.
        # Build a subdivided 40x40 grid roof at y=6m (3200 tris) spanning x=[-8, 8], z=[-4, 4].
        nx, nz = 40, 40
        verts = []
        vnorms = []
        uvs = []
        for iz in range(nz + 1):
            z = -4.0 + 8.0 * (iz / nz)
            for ix in range(nx + 1):
                x = -8.0 + 16.0 * (ix / nx)
                verts.append((x, 6.0, z))
                vnorms.append((0.0, 1.0, 0.0))
                uvs.append((ix / nx, iz / nz))
        tris = []
        for iz in range(nz):
            for ix in range(nx):
                i0 = iz * (nx + 1) + ix
                i1 = i0 + 1
                i2 = i0 + (nx + 1)
                i3 = i2 + 1
                tris.append((i0, i2, i1))
                tris.append((i1, i2, i3))
        self.assertEqual(len(tris), 3200)

        with tempfile.TemporaryDirectory() as root:
            gmt_dir = os.path.join(root, "gmt")
            stage_gmts = os.path.join(root, "stage_gmt")
            os.makedirs(gmt_dir)
            os.makedirs(stage_gmts)

            heavy_name = "very_long_main_pit_bridge_structure_001.gmt"
            heavy_path = os.path.join(gmt_dir, heavy_name)
            with open(heavy_path, "wb") as f:
                f.write(gmt_rf1.make_mesh_rf1_gmt(
                    "heavy_bridge", verts, vnorms, uvs, tris, include_faces=True,
                ))

            # Build a small AIW running under the bridge along Z at x=0.
            aiw_path = os.path.join(root, "track.AIW")
            with open(aiw_path, "w", encoding="utf-8") as f:
                for zi in range(-20, 21, 4):
                    f.write(
                        "wp_pos=(0.000,0.000,%.3f)\n"
                        "wp_width=(6.000,6.000,6.000,6.000)\n"
                        "wp_branchID=(0)\n" % float(zi)
                    )

            # In full mode, bridge starts with a Static caster; Dynamic promotion upgrades it
            # and clears shadow_receiver so bridges never self-shadow in gMotor 2.0.
            exported = [
                {
                    "gmt": heavy_name, "render": True, "physical": False,
                    "tris": len(tris), "radius": 35.0,
                    "shadow": ("Solid", 256),  # Static from shadow_caster(mode="full")
                    "shadow_receiver": True,
                    "_meta": {"render": True, "cast_shadows": True, "upward": 0.4,
                              "ground_like": False, "track_surface": True,
                              "rf2_material": "bridge_mat", "tris": len(tris)},
                },
                {
                    "gmt": "far_prop.gmt", "render": True, "physical": False,
                    "tris": 20, "radius": 10.0, "aiw_dist": 120.0,
                    "shadow": ("Solid", 64),
                    "_meta": {"render": True, "cast_shadows": True, "upward": 0.0,
                              "rf2_material": "prop_mat", "tris": 20},
                },
            ]
            br = finalize_track.apply_overhead_bridge_casters(
                exported, gmt_dir=gmt_dir, aiw_path=aiw_path,
            )
            self.assertEqual(br["bridges"], 1)
            self.assertEqual(exported[0]["shadow"], ("Solid", 256, "Dynamic"))
            self.assertFalse(exported[0]["shadow_receiver"])

            # Budget prioritizes Dynamic bridge ahead of Static props.
            bud = finalize_track.apply_shadow_caster_budget(
                exported, mode="full", max_casters=1,
            )
            self.assertEqual(bud["kept"], 1)
            self.assertEqual(exported[0]["shadow"], ("Solid", 256, "Dynamic"))
            self.assertIsNone(exported[1]["shadow"])

            # stage_shadow_proxies decimates the heavy bridge into a <=600-tri ShadowObject GMT.
            used_inst = set()
            blocks, pstats = finalize_track.stage_shadow_proxies(
                exported, gmt_dir, stage_gmts, used_inst,
                max_shadow_range=finalize_track.DEFAULT_MAX_SHADOW_RANGE,
            )
            self.assertEqual(pstats["proxies"], 1)
            self.assertEqual(pstats["orig_tris"], 3200)
            self.assertGreater(pstats["proxy_tris"], 0)
            self.assertLessEqual(pstats["proxy_tris"], finalize_track.SHADOW_PROXY_TARGET_TRIS)
            self.assertIsNone(exported[0]["shadow"])
            proxy = exported[0]["shadow_proxy"]
            self.assertTrue(proxy["gmt"].endswith("_shobj.gmt"))
            self.assertLessEqual(len(proxy["instance"]), 31)
            self.assertIn("ShadowObject=(Dynamic, Solid, 256, 256)", blocks[0])
            self.assertIn("LODIn=(0.0) LODOut=(500.0)", blocks[0])

            proxy_path = os.path.join(stage_gmts, proxy["gmt"])
            self.assertTrue(os.path.isfile(proxy_path))
            with open(proxy_path, "rb") as pf:
                proxy_bytes = pf.read()
            self.assertTrue(gmt_rf1.is_rf1_gmt(proxy_bytes))
            self.assertEqual(gmt_rf1.rf1_gmt_face_count(proxy_path), pstats["proxy_tris"])

            # Heavy visual mesh drops FaceData while its tiny ShadowObject proxy keeps FaceData.
            keep = finalize_track.gmt_face_keep_set(exported, mode="baked")
            self.assertNotIn(heavy_name.lower(), keep)
            self.assertIn(proxy["gmt"].lower(), keep)

        # 2. Vertical near-track bridges/gantries/guardrails (track_surface=True,
        # ground_like=False) must NOT be shadow receivers, while real ground/kerbs are.
        bridge_ts_meta = {
            "render": True, "cast_shadows": True, "decal": False, "backdrop": False,
            "alpha_test": False, "needs_blend": False, "shader": "ksPerPixel",
            "ac_material": "bridges", "rf2_material": "bridges",
            "ground_like": False, "track_surface": True, "upward": 0.35,
        }
        gantry_ts_meta = dict(bridge_ts_meta, ac_material="adv_add", rf2_material="adv_add", upward=0.33)
        guardrail_ts_meta = dict(bridge_ts_meta, ac_material="metals", rf2_material="metals", upward=0.82)
        kerb_gl_meta = dict(bridge_ts_meta, ac_material="curb-NM", rf2_material="curb_nm", ground_like=True, upward=0.668)
        grass_ts_meta = dict(bridge_ts_meta, ac_material="BBgrass", rf2_material="BBgrass_2", upward=0.0)
        self.assertFalse(finalize_track.is_shadow_receiver(bridge_ts_meta, {"render": True, "physical": False}, "baked"))
        self.assertFalse(finalize_track.is_shadow_receiver(gantry_ts_meta, {"render": True, "physical": False}, "baked"))
        self.assertFalse(finalize_track.is_shadow_receiver(guardrail_ts_meta, {"render": True, "physical": False}, "baked"))
        self.assertTrue(finalize_track.is_shadow_receiver(kerb_gl_meta, {"render": True, "physical": False}, "baked"))
        self.assertTrue(finalize_track.is_tree_or_grass_object(grass_ts_meta, {"render": True, "physical": False}))

        # 3. RZShadowShader detection & GMT conversion (SrcAlpha/InvSrcAlpha only),
        # including ground shadow decals sitting directly on track_surface=True.
        shadow_decal_meta = {
            "render": True, "decal": True, "needs_blend": True,
            "alpha_test": False, "backdrop": False, "track_surface": True, "ground_like": True,
            "ac_material": "shadow_serraglio", "rf2_material": "shadow_serraglio",
            "textures": {"txDiffuse": "bridge_shadow1.dds"},
        }
        ao_decal_meta = {
            "render": True, "decal": True, "needs_blend": True,
            "alpha_test": False, "backdrop": False, "track_surface": False,
            "ac_material": "stand_ao_01", "rf2_material": "stand_ao",
            "textures": {"txDiffuse": "stand_ao.dds"},
        }
        skid_decal_meta = {
            "render": True, "decal": True, "needs_blend": True,
            "alpha_test": False, "backdrop": False, "track_surface": False,
            "ac_material": "groove_shadow_skid", "rf2_material": "skid_01",
            "textures": {"txDiffuse": "skid_dark.dds"},
        }
        cutout_decal_meta = dict(shadow_decal_meta, alpha_test=True)
        self.assertTrue(finalize_track.is_rz_shadow_decal(shadow_decal_meta, {"render": True}))
        self.assertTrue(finalize_track.is_rz_shadow_decal(ao_decal_meta, {"render": True}))
        self.assertFalse(finalize_track.is_rz_shadow_decal(skid_decal_meta, {"render": True}))
        self.assertFalse(finalize_track.is_rz_shadow_decal(cutout_decal_meta, {"render": True}))
        self.assertFalse(shadow_bake._is_bake_receiver(
            shadow_decal_meta, {"render": True, "physical": False}, finalize_track.is_tree_or_grass_object,
        ))

        # Blended rF2 GMT (src_blend=5, dst_blend=6) maps to RZSHADOWSHADER when enabled.
        blended_rf2 = bytearray(_make_rf2_gmt(
            "shadow_decal", shader="L2DIFFUSET0",
            textures=[("bridge_shadow1.dds", 0x18, 1, 3, 0, 0)],
        ))
        mat_off = struct.unpack_from("<I", blended_rf2, 0)[0] + 4 + 4
        struct.pack_into("<2I", blended_rf2, mat_off + 132, 5, 6)  # SrcAlpha / InvSrcAlpha
        rz_out = gmt_rf1.convert_rf2_to_rf1(bytes(blended_rf2), use_rz_shadow_shader=True)
        self.assertIn(b"RZSHADOWSHADER\x00", rz_out)
        self.assertNotIn(b"L2DIFFUSET0\x00", rz_out)
        self.assertIn(b"L1DIFFUSET0\x00", rz_out)
        m_rz = struct.unpack_from("<10I", rz_out, gmt_rf1.RF1_HEADER_SIZE)
        self.assertFalse(m_rz[0] & gmt_rf1.MESH_FLAG_TANGENTS)

        # Opaque rF2 GMT (src_blend=2, dst_blend=1) must NOT be mapped to RZSHADOWSHADER.
        opaque_rf2 = _make_rf2_gmt(
            "opaque_mat", shader="L2DIFFUSET0",
            textures=[("bridge_shadow1.dds", 0x18, 1, 3, 0, 0)],
        )
        opaque_out = gmt_rf1.convert_rf2_to_rf1(opaque_rf2, use_rz_shadow_shader=True)
        self.assertNotIn(b"RZSHADOWSHADER\x00", opaque_out)
        self.assertIn(b"L2DIFFUSET0\x00", opaque_out)

    def test_track_ai_range_config_and_aiw_output(self):
        import io
        from contextlib import redirect_stdout
        import check_setup
        import make_aiw
        import steam_paths
        import vcr_aiw

        self.assertEqual(steam_paths.DEFAULT_TRACK_AI_RANGE, 0.1)
        self.assertEqual(steam_paths.TRACK_CONFIG_DEFAULTS["track_ai_range"], 0.1)
        self.assertEqual(make_aiw.DEFAULT_AI_RANGE, 0.1)

        with tempfile.TemporaryDirectory() as root:
            cfg_def = steam_paths.load_config(base_dir=root)
            self.assertAlmostEqual(cfg_def["track_ai_range"], 0.1)
            self.assertEqual(cfg_def["track_ai_range_source"], "default")

            ini_path = os.path.join(root, steam_paths.INI_NAME)
            with open(ini_path, "w", encoding="utf-8") as f:
                f.write("[track]\ntrack_ai_range=0.55\n")
            cfg_ini = steam_paths.load_config(base_dir=root)
            self.assertAlmostEqual(cfg_ini["track_ai_range"], 0.55)
            self.assertEqual(cfg_ini["track_ai_range_source"], "ini")

            # Boundary values accepted
            self.assertAlmostEqual(steam_paths.validate_track_ai_range(0.0), 0.0)
            self.assertAlmostEqual(steam_paths.validate_track_ai_range(0.95), 0.95)
            self.assertAlmostEqual(steam_paths.validate_track_ai_range("0.55"), 0.55)

            # Out-of-range / invalid values rejected
            for bad in (-0.01, 0.96, 1.0, float("nan"), float("inf"), True, False, "bogus"):
                with self.assertRaises(ValueError):
                    steam_paths.validate_track_ai_range(bad)

            with open(ini_path, "w", encoding="utf-8") as f:
                f.write("[track]\ntrack_ai_range=1.2\n")
            with self.assertRaises(ValueError):
                steam_paths.load_config(base_dir=root)

            # check_setup prints track_ai_range
            buf = io.StringIO()
            with redirect_stdout(buf):
                check_setup.check(need_blender=False, track_ai_range=0.55)
            self.assertIn("track_ai_range=0.55", buf.getvalue())

            # vcr_aiw writes configured AIRange into .AIW
            aiw_path = os.path.join(root, "test.AIW")
            wps = [(0.0, 0.0, 0.0, 6.0), (0.0, 0.0, 5.0, 6.0), (5.0, 0.0, 5.0, 6.0), (5.0, 0.0, 0.0, 6.0)]
            wp_meta = [
                {
                    "perp": (1.0, 0.0, 0.0), "normal": (0.0, 1.0, 0.0),
                    "road_l": -6.0, "road_r": 6.0, "far_l": -8.0, "far_r": 8.0,
                    "coll_l": -10.0, "coll_r": 10.0, "dry_lat": 0.0,
                    "wet_lat": 0.0, "groove_lat": 0.0,
                    "ev_mult": 1.0, "test_speed": 25.0,
                }
                for _ in wps
            ]
            starts = [((0.0, 0.0, 0.0), 0.0, "GRID_0")]
            grid_offsets = [(0.0, 0.0) for _ in wps]
            class _NoSolid:
                def nearest(self, *a, **kw): return None
                def below(self, *a, **kw): return None
            vcr_aiw._write_ams1_aiw_file(
                aiw_path, wps, wp_meta, starts, None, [], [],
                _NoSolid(), 20.0, 6.0, 13.0, 10.0, 2.0, 4.5,
                grid_offsets, 0, ai_range=0.55,
            )
            with open(aiw_path, encoding="utf-8") as af:
                aiw_txt = af.read()
            self.assertIn("AIRange=(0.5500)", aiw_txt)

    def test_skybox_clip_planes_and_origin_recenter(self):
        import finalize_track
        import gmt_rf1

        # Mainview clip planes match stock AMS1 tracks (10x better depth precision
        # and no 5km far-plane clipping on mountain passes).
        self.assertIn("ClipPlanes=(0.50, 1000000.00)", finalize_track.SCN_HEADER)

        # Centered large-bounds skyboxi.gmt (never frustum/LOD culled from inside).
        sky_raw = gmt_rf1.make_skybox_rf1_gmt("skyboxi", "_invisible.dds")
        self.assertTrue(gmt_rf1.is_rf1_gmt(sky_raw))
        origin = struct.unpack_from("<3f", sky_raw, 0x0CC)
        lod_in, lod_out = struct.unpack_from("<2f", sky_raw, 0x0E4)
        for c in origin:
            self.assertAlmostEqual(c, 0.0, places=4)
        self.assertEqual(lod_in, 0.0)
        self.assertGreaterEqual(lod_out, 50000.0)

        with tempfile.TemporaryDirectory() as td:
            # stage_skybox writes centered skyboxi.gmt and explicit LODOut on sky dome
            loc_dir = os.path.join(td, "Locations")
            donor = os.path.join(loc_dir, "StockTrack")
            stage = os.path.join(td, "stage")
            os.makedirs(donor)
            os.makedirs(stage)
            for asset in finalize_track.SKY_ASSETS:
                with open(os.path.join(donor, asset), "wb") as f:
                    f.write(sky_raw)
            block = finalize_track.stage_skybox(stage, loc_dir, "my_venue")
            self.assertIn("SRPL_SKY3_DOME1.GMT", block)
            self.assertIn("LODIn=(0.0) LODOut=(1000000.0)", block)
            sb_bb = gmt_rf1.gmt_bbox_xyz(os.path.join(stage, "skyboxi.gmt"))
            self.assertAlmostEqual(sb_bb[0], -1000.0, places=2)
            self.assertAlmostEqual(sb_bb[1], 1000.0, places=2)
            self.assertAlmostEqual(sb_bb[2], -1000.0, places=2)
            self.assertAlmostEqual(sb_bb[3], 1000.0, places=2)

            # Nearby track stays untouched (no recenter shift)
            lay_near = "near_lay"
            os.makedirs(os.path.join(stage, lay_near))
            os.makedirs(os.path.join(stage, "gmt_near"))
            with open(os.path.join(stage, lay_near, lay_near + ".AIW"), "w") as f:
                f.write("[GRID]\nPos=(100.000,10.000,-50.000)\nwp_pos=(100.0000,10.0000,-50.0000)\n")
            self.assertIsNone(finalize_track.recenter_staged_layout(stage, "gmt_near", lay_near))

            # Far-off-origin / low-elevation layout (like Fluela Part 1) is recentered to (0,0,0)
            lay_far = "fluela_p1"
            os.makedirs(os.path.join(stage, lay_far))
            gmt_far = os.path.join(stage, "gmt_p1")
            os.makedirs(gmt_far)
            mesh_raw = gmt_rf1.make_quad_rf1_gmt(
                "road_piece",
                (
                    (7600.0, -1090.0, -4780.0),
                    (7620.0, -1090.0, -4780.0),
                    (7620.0, -1090.0, -4760.0),
                    (7600.0, -1090.0, -4760.0),
                ),
            )
            gmt_path = os.path.join(gmt_far, "road_piece.gmt")
            with open(gmt_path, "wb") as f:
                f.write(mesh_raw)
            aiw_path = os.path.join(stage, lay_far, lay_far + ".AIW")
            with open(aiw_path, "w") as f:
                f.write(
                    "[GRID]\nPos=(7600.000,-1090.000,-4780.000)\n"
                    "[PITS]\nPitPos=(7620.000,-1090.000,-4760.000)\n"
                    "GarPos=(0,7620.000,-1090.000,-4760.000)\n"
                    "wp_pos=(7600.0000,-1090.0000,-4780.0000)\n"
                    "wp_pos=(7620.0000,-1090.0000,-4760.0000)\n"
                )
            cam_path = os.path.join(stage, lay_far, lay_far + ".cam")
            with open(cam_path, "w") as f:
                # Camera space is (x, -y, -z)
                f.write(
                    "TrackingCam=TRACKING000\n{\n"
                    "  Position=(7610.000000, 1090.000000, 4770.000000)\n"
                    "  ActivationLocation=(7610.000000, 1090.000000, 4770.000000)\n}\n"
                )

            rc = finalize_track.recenter_staged_layout(stage, "gmt_p1", lay_far)
            self.assertIsNotNone(rc)
            self.assertEqual(rc["gmts"], 1)
            self.assertEqual(rc["shift"], (-7610.0, 1090.0, 4770.0))

            # GMT bbox, origin, pivot, vertices, and FaceData centroids all shifted
            bb = gmt_rf1.gmt_bbox_xyz(gmt_path)
            self.assertAlmostEqual(bb[0], -10.0, places=3)
            self.assertAlmostEqual(bb[1], 10.0, places=3)
            self.assertAlmostEqual(bb[2], 0.0, places=3)
            self.assertAlmostEqual(bb[4], -10.0, places=3)
            self.assertAlmostEqual(bb[5], 10.0, places=3)
            verts, _faces = gmt_rf1.gmt_triangles_xyz(gmt_path)
            self.assertAlmostEqual(min(v[0] for v in verts), -10.0, places=3)
            self.assertAlmostEqual(max(v[0] for v in verts), 10.0, places=3)
            self.assertAlmostEqual(verts[0][1], 0.0, places=3)
            with open(gmt_path, "rb") as f:
                shifted_raw = f.read()
            _nm, _mo, nface, foff_rel = struct.unpack_from("<4I", shifted_raw, 0x174)
            self.assertGreater(nface, 0)
            fcx, fcy, fcz = struct.unpack_from("<3f", shifted_raw, foff_rel + 4 + 16)
            self.assertLess(abs(fcx), 15.0)
            self.assertAlmostEqual(fcy, 0.0, places=3)
            self.assertLess(abs(fcz), 15.0)

            # AIW positions shifted
            aiw_out = open(aiw_path).read()
            self.assertIn("Pos=(-10.000,0.000,-10.000)", aiw_out)
            self.assertIn("PitPos=(10.000,0.000,10.000)", aiw_out)
            self.assertIn("GarPos=(0,10.000,0.000,10.000)", aiw_out)
            self.assertIn("wp_pos=(-10.0000,0.0000,-10.0000)", aiw_out)

            # CAM positions shifted in (x, -y, -z) space to (0, 0, 0)
            cam_out = open(cam_path).read()
            self.assertIn("Position=(0.000000, 0.000000, 0.000000)", cam_out)
            self.assertIn("ActivationLocation=(0.000000, 0.000000, 0.000000)", cam_out)

            # Shared root skyboxi.gmt was NOT shifted
            sb_bb2 = gmt_rf1.gmt_bbox_xyz(os.path.join(stage, "skyboxi.gmt"))
            self.assertAlmostEqual(sb_bb2[0], -1000.0, places=2)
            self.assertAlmostEqual(sb_bb2[1], 1000.0, places=2)


if __name__ == "__main__":
    unittest.main()
