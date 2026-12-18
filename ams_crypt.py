"""Encrypt and inspect loose assets in an AMS1 location."""
import os
import shutil
import struct
import subprocess

import gmt_rf1

AMS_SIGNATURE = 0x4B1DCA9F960524E8
AMS_KEY = 1
ASSET_EXTENSIONS = {".dds", ".gmt"}
MAX_COMMAND_CHARS = 28000


def _prepare_gmt_for_ams1(path, mesh_coarsening=0.0, include_faces=True,
                          drop_flat_tangents=False, max_face_span=None,
                          use_rz_shadow_shader=False, track_brightness=0.0):
    """Convert rF2 GMT v2.52 exports to AMS1/rF1 GMT v2.20 before encryption."""
    gmt_rf1.convert_file(
        path, mesh_coarsening=mesh_coarsening, include_faces=include_faces,
        drop_flat_tangents=drop_flat_tangents, max_face_span=max_face_span,
        use_rz_shadow_shader=use_rz_shadow_shader,
        track_brightness=track_brightness)


def _library():
    try:
        import rfactortools
    except ImportError:
        return None
    if callable(getattr(rfactortools, "encrypt_file", None)):
        return rfactortools
    return None


def _encryptor():
    import steam_paths
    if steam_paths.IS_STANDALONE:
        return (
            steam_paths.ENCRYPTOR
            if (steam_paths.ENCRYPTOR and os.path.isfile(steam_paths.ENCRYPTOR))
            else None
        )
    configured = os.environ.get("AC2AMS_ENCRYPTOR")
    if configured:
        return configured if os.path.isfile(configured) else None
    if steam_paths.ENCRYPTOR and os.path.isfile(steam_paths.ENCRYPTOR):
        return steam_paths.ENCRYPTOR
    for name in ("rft-rfactorcrypt", "rft-rfactorcrypt.exe",
                 "rfactorcrypt", "rfactorcrypt.exe"):
        path = shutil.which(name)
        if path:
            return path
    return None


def encryptor_source():
    """Return the active encryptor executable path or rfactortools module description."""
    lib = _library()
    if lib is not None:
        path = getattr(lib, "__file__", None)
        return "rfactortools (%s)" % path if path else "rfactortools"
    return _encryptor()


def encryption_available():
    return encryptor_source() is not None


def crypt_info(path):
    with open(path, "rb") as f:
        header = f.read(16)
    if len(header) < 16:
        return 0, 0
    value, key = struct.unpack("<QQ", header)
    return value ^ key, key


def is_encrypted(path):
    """Return True when ``path`` carries the AMS1/GSC encryption signature."""
    try:
        signature, _key = crypt_info(path)
    except OSError:
        return False
    return signature == AMS_SIGNATURE


def _run_encryptor(executable, batch, cwd=None):
    command = [executable, "-e", "-k", str(AMS_KEY), "-s",
               hex(AMS_SIGNATURE)] + batch
    result = subprocess.run(command, cwd=cwd, capture_output=True, text=True)
    if result.returncode:
        output = (result.stdout or "") + (result.stderr or "")
        raise RuntimeError("rfactorcrypt failed:\n%s" % output[-2000:])


def _run_decryptor(executable, batch, cwd=None):
    command = [executable, "-d"] + batch
    result = subprocess.run(command, cwd=cwd, capture_output=True, text=True)
    if result.returncode:
        output = (result.stdout or "") + (result.stderr or "")
        raise RuntimeError("rfactorcrypt decrypt failed:\n%s" % output[-2000:])


def _encrypt_with_executable(files, executable, root=None):
    exe = os.path.abspath(executable) if (os.path.sep in executable or "/" in executable) else executable
    prefix = [exe, "-e", "-k", str(AMS_KEY), "-s", hex(AMS_SIGNATURE)]
    cwd = os.path.abspath(root) if root else None
    batch = []
    length = sum(len(arg) + 1 for arg in prefix)
    for path in files:
        arg = os.path.relpath(path, cwd) if cwd else path
        extra = len(arg) + 1
        if batch and length + extra > MAX_COMMAND_CHARS:
            _run_encryptor(exe, batch, cwd=cwd)
            batch = []
            length = sum(len(arg) + 1 for arg in prefix)
        batch.append(arg)
        length += extra
    if batch:
        _run_encryptor(exe, batch, cwd=cwd)


def _decrypt_with_executable(files, executable, root=None):
    exe = os.path.abspath(executable) if (os.path.sep in executable or "/" in executable) else executable
    prefix = [exe, "-d"]
    cwd = os.path.abspath(root) if root else None
    batch = []
    length = sum(len(arg) + 1 for arg in prefix)
    for path in files:
        arg = os.path.relpath(path, cwd) if cwd else path
        extra = len(arg) + 1
        if batch and length + extra > MAX_COMMAND_CHARS:
            _run_decryptor(exe, batch, cwd=cwd)
            batch = []
            length = sum(len(arg) + 1 for arg in prefix)
        batch.append(arg)
        length += extra
    if batch:
        _run_decryptor(exe, batch, cwd=cwd)


def decrypt_files(files, root=None):
    """Decrypt AMS1/gMotor encrypted files in-place using rfactortools or rfactorcrypt."""
    if not files:
        return 0
    tools = _library()
    if tools is not None and callable(getattr(tools, "decrypt_file", None)):
        for path in files:
            tools.decrypt_file(path, path)
        return len(files)
    executable = _encryptor()
    if executable is None:
        raise RuntimeError(
            "AMS1 decryption requires rfactortools or its rfactorcrypt executable"
        )
    _decrypt_with_executable(files, executable, root=root)
    return len(files)


def prepare_gmts_for_ams1(root, mesh_coarsening=0.0, collidable_gmts=None,
                          drop_flat_tangents=False, max_face_span_gmts=None,
                          max_face_span=None, empty_face_gmts=None,
                          rz_shadow_gmts=None, track_brightness=0.0):
    """Convert all unencrypted rF2 GMT v2.52 files under ``root`` to AMS1/rF1 GMT v2.20.

    Leaves assets unencrypted so post-processing stages (such as baked vertex-color
    shadows in ``shadow_bake``) can read and modify the rF1 GMTs and DDS alpha maps
    before ``encrypt_assets`` encrypts them for AMS1.
    """
    collidable = (
        {name.lower() for name in collidable_gmts}
        if collidable_gmts is not None else None
    )
    capped = (
        {name.lower() for name in max_face_span_gmts}
        if max_face_span_gmts is not None else None
    )
    rz_shadow = (
        {name.lower() for name in rz_shadow_gmts}
        if rz_shadow_gmts is not None else set()
    )
    files = []
    for folder, _, names in os.walk(root):
        for name in names:
            if os.path.splitext(name)[1].lower() == ".gmt":
                files.append(os.path.join(folder, name))
    files.sort()
    converted = 0
    for path in files:
        signature, _key = crypt_info(path)
        if signature == AMS_SIGNATURE:
            continue
        low = os.path.basename(path).lower()
        include_faces = True if collidable is None else (low in collidable)
        face_span = (
            max_face_span
            if (capped is not None and max_face_span and low in capped)
            else None
        )
        _prepare_gmt_for_ams1(
            path, mesh_coarsening=mesh_coarsening,
            include_faces=include_faces,
            drop_flat_tangents=drop_flat_tangents,
            max_face_span=face_span,
            use_rz_shadow_shader=(low in rz_shadow),
            track_brightness=track_brightness)
        if (empty_face_gmts is not None and face_span
                and gmt_rf1.rf1_gmt_face_count(path) == 0):
            empty_face_gmts.add(low)
        converted += 1
    return converted


def encrypt_assets(root, mesh_coarsening=0.0, collidable_gmts=None,
                   drop_flat_tangents=False, max_face_span_gmts=None,
                   max_face_span=None, empty_face_gmts=None,
                   pre_encrypt_hook=None, rz_shadow_gmts=None,
                   track_brightness=0.0):
    """Encrypt all loose GMT and DDS assets under a staged location.

    When ``collidable_gmts`` is provided (a collection of lowercased GMT
    basenames), only those GMTs keep FaceData/NormalData collision tables;
    non-collidable visual GMTs are converted with ``include_faces=False``.
    When ``drop_flat_tangents`` is True, flat-normal/flat-spec bump cutouts
    are downgraded to ``L2DIFFUSET0`` without UVTangents.
    When ``max_face_span_gmts`` and ``max_face_span`` are provided, matching
    GMTs drop oversized collision faces exceeding ``max_face_span`` meters in
    X or Z; any such GMT left with 0 faces is added to ``empty_face_gmts`` if
    a set is supplied.
    When ``rz_shadow_gmts`` is provided (a collection of lowercased GMT
    basenames), alpha-blended shadow/AO decals in that set are mapped to
    Reiza's native ``RZSHADOWSHADER``.
    When ``pre_encrypt_hook`` is provided, it is invoked with ``(root,)``
    after all GMTs have been converted to unencrypted AMS1/rF1 v2.20 and
    before GMT/DDS encryption begins (e.g. for vertex-color shadow baking).
    """
    tools = _library()
    collidable = (
        {name.lower() for name in collidable_gmts}
        if collidable_gmts is not None else None
    )
    capped = (
        {name.lower() for name in max_face_span_gmts}
        if max_face_span_gmts is not None else None
    )
    rz_shadow = (
        {name.lower() for name in rz_shadow_gmts}
        if rz_shadow_gmts is not None else set()
    )
    files = []
    for folder, _, names in os.walk(root):
        for name in names:
            if os.path.splitext(name)[1].lower() in ASSET_EXTENSIONS:
                files.append(os.path.join(folder, name))

    files.sort()
    to_encrypt = []
    for path in files:
        signature, key = crypt_info(path)
        if signature == AMS_SIGNATURE:
            continue
        if os.path.splitext(path)[1].lower() == ".gmt":
            low = os.path.basename(path).lower()
            include_faces = True if collidable is None else (low in collidable)
            face_span = (
                max_face_span
                if (capped is not None and max_face_span and low in capped)
                else None
            )
            _prepare_gmt_for_ams1(
                path, mesh_coarsening=mesh_coarsening,
                include_faces=include_faces,
                drop_flat_tangents=drop_flat_tangents,
                max_face_span=face_span,
                use_rz_shadow_shader=(low in rz_shadow),
                track_brightness=track_brightness)
            if (empty_face_gmts is not None and face_span
                    and gmt_rf1.rf1_gmt_face_count(path) == 0):
                empty_face_gmts.add(low)
        to_encrypt.append(path)

    if pre_encrypt_hook is not None:
        pre_encrypt_hook(root)
        # Hooks may remove temporary shadow-only bake GMTs after baking; drop
        # removed paths before invoking the encryptor and verification pass.
        to_encrypt = [p for p in to_encrypt if os.path.isfile(p)]
        files = [p for p in files if os.path.isfile(p)]

    if to_encrypt:
        if tools is None:
            executable = _encryptor()
            if executable is None:
                raise RuntimeError(
                    "AMS1 encryption requires rfactortools or its rfactorcrypt executable")
            _encrypt_with_executable(to_encrypt, executable, root=root)
        else:
            for path in to_encrypt:
                tools.encrypt_file(path, path, AMS_KEY, AMS_SIGNATURE)

    for path in files:
        signature, _key = crypt_info(path)
        if signature != AMS_SIGNATURE:
            raise RuntimeError("AMS encryption verification failed for %s" % path)
    return len(files)
