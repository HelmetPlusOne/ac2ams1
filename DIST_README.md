# Assetto Corsa to Automobilista 1 - Standalone Track Converter

Standalone Windows distribution for converting Assetto Corsa (AC) tracks into Automobilista 1 (AMS1) locations. No pre-installed Python, Blender, Assetto Corsa, Automobilista 1, or rFactor 2 is required. Drag and drop AC track folder onto the `ac2ams1.exe`.

Conversion examples: https://www.youtube.com/playlist?list=PL4KLqjXCF1EJNFMR42basBP-xJBb5Vnqv

Converted tracks are automatically installed into the `out\` folder next to `ac2ams1.exe`. To play a converted track in AMS1, copy `out\<track>\` into `<Automobilista>\GameData\Locations\`.

## Changelog

### 18 Dec 2026

- **Fixed dark horizontal shadow-caster planes cutting through trees (e.g. `jr_road_atlanta_2022`, `ks_nordschleife`, `hope_racetrack`)**: Detected AC invisible DX11 Alpha-To-Coverage shadow-only cutouts in `bake_layers.cutout_ref` (alpha-tested materials whose texture alpha stays everywhere below `TRANSPARENT`, such as `tree_shadow.dds` with alpha `3..9/255` and `ksAlphaRef` `0.01..0.02`, which cover zero A2C samples in AC's main visual pass while passing `ksShadowGenAT`), preventing their alpha from being inflated to `191` and drawn as solid black planes; suppressed them from rendering and backdrop clipping (`render=False`, `backdrop=False`, `shadow_only=True`), exported and fed them into `shadow_bake.bake_staged_shadows` at their exact `ceil(ksAlphaRef * 255)` threshold so their canopy shadows still bake onto the road and ground, omitted them from `.scn` and removed their temporary staged GMTs prior to `ams_crypt.encrypt_assets`, and updated `verify_install.py` to accept omitted shadow-only meshes.
- **Faster AI cornering & braking in generated `.AIW` files**: Updated `make_aiw.py` and `vcr_aiw.py` to match stock AMS1's `AIBrakingStiffness=(1.0000,1.0000,0.9000)` (up from `0.9000,0.9000,0.8500`), emit `AISpec=(0.0000,0.0000,1.0000,0.0000)` so strength scaling targets cornering speed rather than straights, and raise `WorstAdjust=(0.8400)` / `MidAdjust=(1.0500)` / `BestAdjust=(1.2000)` (from `0.8000 / 1.0000 / 1.1500`) without altering racing lines, corridors, pit lanes, or start grids.
- **Fixed skybox flickering on far-off-origin and high-altitude tracks (e.g. Flüela Pass Part 1)**: Added `finalize_track.recenter_staged_layout` (backed by `gmt_rf1.translate_rf1_gmt_file`) to automatically recenter layouts with `|Y| > 400 m` or horizontal center `> 1000 m` from `(0, 0, 0)` across staged GMTs, `.AIW`, and `.cam` (in `(x, -y, -z)` camera space) so cars stay inside AMS1's 1000 m `SRPL_SKY3_DOME1.GMT` sphere and preserve 32-bit float precision; replaced the tiny off-center 1 m `skyboxi.gmt` quad with a centered 2000 m `gmt_rf1.make_skybox_rf1_gmt` helper (`LODOut = 100000 m`), added explicit `LODIn=(0.0) LODOut=(1000000.0)` on `SRPL_SKY3_DOME1.GMT`/`SRPL_SKY3_SUN1.GMT`, aligned `View=mainview` `ClipPlanes` to stock AMS1's `(0.50, 1000000.00)` (10x better distant depth precision and no 5 km terrain clipping), and updated `verify_install.py` to check installed timing-gate GMTs against the installed `.AIW`.
- **Proper alphabetical sorting & single top-level AMS1 track-list entry for split tracks**: Added `finalize_track.ams1_menu_label` to capitalize leading lowercase letters (and strip leading `_`) on `.gdb` `VenueName`, `TrackName`, `EventName`, and `GrandPrixName` (and aligned `Filter Properties = StockV8 *` with stock AMS1 tracks), fixing AMS1's track-tree comparator bug that pushed lowercase-initial tracks unsorted to the bottom of the list and split multi-part tracks across separate entries; also switched `track_slice.assign_slice_layout_ids` to shared-prefix AMS1 layout IDs (`<stem>_p1`, `<stem>_p2`, zero-padded `_p01` for `>= 10` parts, `<= 16` chars) and capped slice display names to `<= 31` chars.
- **Fixed AMS1 `.Vcr` replay → `.AIW` generation on encrypted tracks and 60 Hz replays**: Added temporary-copy GMT decryption (`ams_crypt.decrypt_files`) in `vcr_aiw.load_ams1_track_geometry` so AMS1-encrypted track and timing-gate `.GMT` files (e.g. converted tracks like `rt_misano`) load cleanly without modifying the installed track, and hardened `_detect_laps_for_slot` against sub-millisecond replay frame timestamp jitter so tiny frame intervals no longer trigger false teleport breaks.

### 14 Dec 2026

- **Configurable AIW talent speed range (`track_ai_range`)**: Added `[track] track_ai_range` (`0.0`–`0.95`, default `0.1` matching Reiza's built-in tracks, raised from the previous hardcoded `0.05`; CLI `--track-ai-range` on `build_track.py` and `--ai-range` on `make_aiw.py` / `vcr_aiw.py`) to control the generated `.AIW` `AIRange` parameter, allowing `.rcd` talent `Speed` adjustments (e.g. setting `track_ai_range=0.5`–`0.55`) to scale AI pace down to half speed or slower purely via talent files.
- **Fixed flickering black shadow patches on bridges, gantries, and near-track walls**: Restricted `ShadowReceiver=True` to genuine upward-facing ground/road/kerb surfaces (instead of bare `track_surface`, which AC sets on any material near the racing line including vertical bridges, overhead gantries, billboards, guardrails, and walls), forced `ShadowReceiver=False` on every live `ShadowCaster`/`ShadowObject` source mesh to prevent gMotor 2.0 depthless self-shadowing, and fixed `track_surface` handling in `is_rz_shadow_decal` (so ground shadow decals like `ks_monza`'s `shadow_serraglio` receive `RZShadowShader`), `apply_near_track_structure_casters`, `apply_shadow_receiver_budget`, `is_tree_or_grass_object`, and `ams_lod_range`.
- **Smoother default road surface (`road_smoothness=0.5`, `use_default_road_bump_amp=half`)**: Raised default `[track] road_smoothness` to `0.5` (`4.0 m` sigma, `road_smooth.DEFAULT_SIGMA = 4.0`) to calm medium-wavelength laser-scan undulations on fast straights for AMS1's 360 Hz physics/FFB; added a new `half` value to `[track] use_default_road_bump_amp` (`true` / `half` / `false`, now `half` by default; CLI `--use-default-road-bump-amp <true|half|false>`) that tones down AMS1's heavy `terrain.tdf` synthetic rolling waves (`0.010 / 13.0 m`) to a subtler GTR2-like tarmac feel (`RoadBumpAmp=0.004`, `RoadBumpLen=6.0`, `RumbleBumpAmp=0.008`).
- **Track brightness adjustment (`track_brightness`)**: Added `[track] track_brightness` (`-1.0`–`1.0`, default `0.0` disabled; CLI `--track-brightness`) to apply an optional global daytime brightness adjustment (negative to darken, positive to brighten) at finalize time (also compatible with `--skip-geometry` and split tracks) across GMT material `Diffuse`/`Ambient` RGB (excluding `RZShadowShader` decals), `.gdb`/`.scn` daytime ambient lighting (keeping cars well-lit and night lighting dark), and stage-0 diffuse `DXT1`/`DXT3`/`DXT5` DDS textures prior to AMS1 encryption.
- **Fixed dark morning sky at 8:00 AM (`NorthDirection = 0`)**: Changed generated `.gdb` `NorthDirection` and `shadow_bake.DEFAULT_NORTH_DIR` from `270` to `0` to match the hardcoded `NORTH = 0°` solar plane baked into AMS1's `SRPL_SKY3_DOME1.GMT` / `SRPL_SKY3_SUN1.GMT` (`SRPL_SKY02.VSH`), preventing morning sessions from projecting into negative elevation (night sky tiles) while keeping baked shadows and `Light=FDirect01` aligned.
- **AMS1-native shadow pipeline (`baked` / `off` / `full`), `ShadowObject` proxies, and `RZShadowShader`**: Unified old `baked` and `baked_and_cars` into default `[track] track_shadows=baked` (keeping `ShadowReceiver=True` on road/ground `<= 600` for live AMS1 car shadows, promoting overhead bridges `<= 30` and near-track buildings/structures `<= 50` to live size-adaptive `Dynamic, Solid` `128x128`–`512x512` casters excluded from static baking, and vertex-baking remaining trackside scenery); raised AMS1 budgets (`MaxShadowRange=(500.0)`, `<= 300` casters and `128x128`–`256x256` alpha-tested `Texture` maps in `full` mode with `Dynamic` bridge/structure promotion); added low-poly `ShadowObject` proxy GMTs (`*_shobj.gmt`, `<= 600` tris) for heavy `Solid` casters (`> 2,500` tris); and mapped alpha-blended AC shadow/AO decals to Reiza's native `RZShadowShader` (`PS20_RZSHADOW`).
- **Select split output parts**: Added `[track] track_split_output_parts=all` (plus `--track-split-output-parts`) to produce only a part number or inclusive range such as `2` or `2-5`.
- **Grass-card albedo cap (`grass_albedo`)**: Added `[track] grass_albedo` (default `0`, disabled; CLI `--grass-albedo`) to cap grass-card texture albedo before applying `grass_brightness`, independently of tree/bush albedo settings.
- **Configurable grass-card height (`grass_card_max_height`)**: Added `[track] grass_card_max_height` (default `1.0` m; CLI `--grass-card-max-height`) to control the height threshold for classifying alpha-tested/`ksGrass` foliage as grass cards, allowing taller low bushes to use `grass_brightness` without changing tree brightness settings.
- **Far/backdrop tree layers follow `tree_albedo` / `tree_brightness`**: `ksTree` foliage that the exporter flags as backdrop (e.g. LA Canyons' far pine layer `bo_tree_far` and `bo_palms`) is no longer excluded from tree detection, so `[track] tree_albedo` and `tree_brightness` now darken it like the other trees. Non-`ksTree` backdrops (painted horizons) stay untouched.
- **AMS1 `.Vcr` replay → `.AIW` generation (drag-and-drop & CLI)**: Added `vcr_aiw.py` support for dragging and dropping Automobilista 1 `.Vcr` replay files (`RAMS` v2.01 or `IRSR`) directly onto `ac2ams1.exe` (or running `ac2ams1.exe vcr_aiw <replay.Vcr>`). Auto-locates the referenced `.SCN` track folder (including installed Steam `Automobilista\GameData\Locations` and `out\`), loads `.GMT` road/wall geometry classified by material prefixes (independent of any existing `.AIW`), prints a VCR summary (track, duration, cars, detected laps), averages complete laps into a smooth trajectory (with trailing bounce/reversal trimming on open stages), synthesizes up to `36` road/wall-checked starting grid spots (with a CLI warning if fewer fit), writes `<replay_name>.AIW` next to the `.Vcr`, and prints installation instructions.
- **Native-pace AIW racing lines, AC track borders, roadside-pole zigzag fix & narrow-stage hairpin safety**: Reads Assetto Corsa `fast_lane.ai` extra `sideLeft`/`sideRight` track-boundary data (validated and clamped against 3D wall raycasts) to build smooth road centerlines without pit-entry widening swerves, preserves AC's racing line in `wp_path` across open kerbs (tolerant of racing kerbs during collision-edge probing) and start straights, fixes minimum-curvature solver regularization (`w_smooth`), suppresses isolated roadside pole/tree centerline zigzags in both normal and narrow modes, prevents wide highways (`>= 10.5 m`) or single reversal spikes from falsely triggering narrow mode, and adds corner-shifted wet lines, groove alpha (`wp_galpha`), scaled `GrooveWidth`, curvature-based `[Waypoint] times`, direct branch-1 pit-box links (`WP_PTRS[2]`), and zero-runoff cliff-hairpin braking in narrow mode.
- **Track slicing for open & closed tracks (`track_split_distance_km=auto`, `track_split_crop_distance_m=400`)**: Added `[track] track_split_distance_km` (default `auto`; `0` disables splitting; or a distance in km `>= 0.25`; CLI `--track-split-distance-km` / `--track-split-distance` / `--split-distance` / `--slice-length`, plus `--slices <N>` for an explicit part count) and `[track] track_split_crop_distance_m` (default `400` m, minimum `50` m; CLI `--track-split-crop-distance-m` / `--slice-radius`) in `ac2ams1.ini` to slice long or heavy AC tracks — both open point-to-point stages and closed circuits — into consecutive point-to-point routes packaged as separate layouts inside a single AMS1 venue folder (`gmt_p1/`, `gmt_p2/`, …, shared `maps/`). In `auto` mode, inspects active mesh size on open point-to-point tracks and automatically splits oversized stages into the fewest parts sized to fit safely inside 32-bit AMS1 process memory while leaving normal-sized stages whole; on closed circuits, `auto` behaves like `0` (keeping the full circuit unsplit unless an explicit split distance in km or `--slices` is specified). When splitting closed circuits explicitly, wraps corridor/braking runoff cleanly across the start/finish seam and preserves the circuit's native grid and pit lane on Part 1 while snapping interior cut points to straight stretches and synthesizing on-road grids/pits for subsequent parts.
- **Open-stage 1-lap finish line, AI braking runoff & end barrier**: Places `xfinish` at the stage finish line (snapping to native `AC_AB_FINISH_L`/`R` markers on the final/full stage, and painting a road-only checkered finish strip on non-last slices), divides `[grid, finish]` into 3 equal timing sectors with stage-accurate AIW `times` and `.gdb` `RaceLaps = 1`, ramps AI speed (`wp_test_speed`/`wp_cheat`) smoothly down to a stop over ~120 m of paved runoff after the finish line, and places a white-red tyre barrier + invisible undrivable wall across the road before the end of the mesh.
- **Grass card brightness & green two-stage lawn albedo matching (`grass_brightness`)**: Only applies `GRASS_CARD_DIM` (`0.25x`) in `blender_stage.py` when the track actually has CSP `grass_fx` green ground dimmed by `GRASS_GROUND_DIM` (`0.30x`), preventing dark grass cards from sitting on undimmed lawns (e.g. `ks_silverstone1967`). Added `[track] grass_brightness` (`0.1`–`3.0`, default `1.0`, CLI `--grass-brightness`) to tune grass-card cutout textures independently, and extended `ground_albedo` in `bake_layers.py` to cap overly bright green two-stage lawns not already dimmed by `grass_fx`.
- **AMS1-native shadow pipeline (`baked` / `off` / `full`), `ShadowObject` proxies, and `RZShadowShader`**:
  - Unified the old `baked` and `baked_and_cars` modes into `[track] track_shadows=baked` (default, alongside `off` and `full`): road/ground keeps `ShadowReceiver=True` (`<= 600`, keeping road `FaceData` for AMS1's soft `L2ShadowProjectAmbient` car shadows), overhead bridges/gantries (`<= 30`) and near-track buildings/structures (`<= 50` total) emit live size-adaptive `Dynamic, Solid` casters (`128x128`–`512x512`) and are skipped from static vertex-color baking to avoid double-darkening tarmac, while trees, fences, walls, and distant scenery remain zero-FPS-cost vertex-baked.
  - Raised AMS1 budgets to match Reiza stock tracks (`MaxShadowRange=(500.0)`, `<= 600` receivers, `<= 300` casters in `full` mode with bridges/structures promoted to `Dynamic, Solid` and `128x128`–`256x256` alpha-tested `Texture` maps so AMS1's 5-tap PS 2.0 blur stays crisp).
  - Generates lightweight low-poly `ShadowObject=(...)` proxy GMTs (`*_shobj.gmt`, `<= 600` tris via topology-preserving vertex clustering, `LODOut=(500.0)`) for heavy `Solid` casters (`> 2,500` tris), stripping `FaceData` from the bulky visual meshes.
  - Automatically maps alpha-blended AC shadow/AO ground decals to Reiza's native `RZShadowShader` (`PS20_RZSHADOW`) so they match AMS1's ambient shadow tint and fade naturally at dusk, night, and under trackside omni lights.
  - Added `[track] track_time` (`HH:MM`, default `08:00`, also `--track-time` / `--hour`), setting `.gdb` `Latitude = 50.44` (Spa-Francorchamps), `NorthDirection = 0`, `RaceDate = July 1`, aligning `.scn` `Light=FDirect01` direction, and driving the solar angle for baked shadows.
- **Full-resolution default `texture_scale`**: Changed `[track] texture_scale` (and `--texture-scale`) default from `0.5` to `1.0` so textures keep full resolution by default.
- **Legacy `A8L8`/`L8`/`L16` DDS texture fix**: Added `-xlum` to `texconv.exe` in `fix_textures.py` so legacy D3D9 luminance-alpha DDS textures (e.g. `ks_monza`'s `bridge_shadow1.dds`) expand cleanly to RGBA instead of turning opaque green/red.
- **Grouped per-line CLI config printout & effective INI export**: Prints each applied setting on its own line grouped by source (`(from CLI)`, `(from INI)`, `(defaults)`) with `(default)` markers, and copies the effective `ac2ams1.ini` into each converted track folder (`out\<track>\ac2ams1.ini`).
- **Tree & bush foliage brightness (`tree_brightness`, `tree_albedo`)**: Added `[track] tree_brightness` (`0.1`–`3.0`, default `1.0` disabled) and `tree_albedo` (`0`–`255`, default `0` disabled) in `ac2ams1.ini` and CLI to adjust detected `ksTree` and cutout/`ksGrass` tree/bush textures without affecting default output, grass cards, fences, or crowds.
- **Tarmac road surface brightening (`road_brightness`, `preserve_road_brightness`, `road_albedo`)**: Added `[track] road_brightness` (`0.1`–`10.0`, default `1.0` disabled), `preserve_road_brightness` (`true` default; bakes excess AC road `ksDiffuse`/`ksAmbient` lift above `1.0` into two-stage road `_base.dds` instead of clamping), and `road_albedo` (`0`–`255`, default `0` disabled) in `ac2ams1.ini` and CLI.
- **Configurable texture albedo caps (`surface_albedo`, `cutout_albedo`, `ground_albedo`)**: Added `[track]` `surface_albedo`, `cutout_albedo`, and `ground_albedo` (`1`–`255`, default `115`) in `ac2ams1.ini` and CLI, passing values unmodified to baking and material capping while keeping default output unchanged.

### 6 Dec 2026

- **Tolerant INI & camera float parsing + unmatched road floor fallback**: Strips stray non-key divider lines (e.g. `-----` in `Cameras.ini`), parses C-style leading float prefixes and skips malformed camera entries in `make_cam.py` (e.g. `-10.5DZ104` on `primo_karting`), and falls back to unmatched physical non-wall meshes (e.g. `1FLOOR0`) as paved road in `make_aiw.py` when no mesh matches a paved `surfaces.ini` key (e.g. `lutech_karting`).
- **WebP & TIFF embedded texture support**: Maps embedded `.webp` and `.tif`/`.tiff` AC textures to `.dds` and detects their headers in `fix_textures.py` so `texconv.exe` converts them to mipmapped DX9 `.dds` instead of leaving raw `.webp` files in `maps\` (e.g. `dor.webp` on `Racehall Copenhagen`).
- **Wall-clamped indoor road AIW centering**: Clamps `probe_road_edge` to `wall_probe` during narrowness detection and centerline projection, and guards centerline shifts and Taubin smoothing against crossing barrier walls — fixing collapsed laps, bogus wide `LaneSpacing`, and AI crashing into barriers on indoor kart tracks whose floor spans underneath tire walls (e.g. `TeamsportKartingLiverpool`).
- **Uniform-alpha road specular map fix**: Preserves uniform non-zero `txDiffuse` alpha on specular and sibling `under_rubber` road strips as compact `4x4` `*_spec.dds` maps instead of falling back to black `_flat_spec.dds`, fixing dark matte tarmac stripes on finish and pit-exit road sections (e.g. `melbourne_1998`).
- **Off-track Safety Car `[AUX]`, wall-aware pit bays & grid order**: Always parks the Safety Car `[AUX]` clear of the main track and pit boxes, detects wall-accessible off-track pit bays when `AC_PIT_*` sit on the starting straight (never jumping pit lanes across barrier walls), and reverses backwards-numbered `AC_START_*` grids (e.g. `nowon_jump_indoor_kart`).

### 4 Dec 2026

- **Non-ASCII mesh/GMT filename fix**: Restricted Blender GMT sanitization and staged GMT/venue/instance names to pure ASCII (and invoked `rfactorcrypt.exe` with relative paths), fixing step 7 encryption crashes on accented AC node names (e.g. `señal` in `grand_valley_speedway_LL`).
- **Narrow-track AIW mode & multi-level pit/gate fixes (`aiw_narrow_mode`)**: Added `[track] aiw_narrow_mode` (`auto`/`on`/`off`) for tight kart/rally tracks (finer spacing, center-biased racing line, scaled `LaneSpacing`/launch hold, curvature speed profile); uses AC `pit_lane.ai` with 3D elevation-aware pit matching and clamps `xpitin`/`xpitout`/`xsector` width and height against adjacent lanes and overhead decks.
- **CSP `[Material_PBR]` & `extension/` stub textures**: Parses `[Material_PBR]` (`TextureAlbedo`/`TextureNormal`/`TextureSpecular`) and shorthand `RESOURCE_n = txSlot, file` bindings in `ext_config.ini`, replacing tiny embedded KN5 placeholder stubs (e.g. 4×4 grey DDS on `rsr_scotkart_remaster`) in-place from `extension/`.
- **Optional road/kerb procedural bump disable (`use_default_road_bump_amp`)**: Added `[track] use_default_road_bump_amp` (`true` default) in `ac2ams1.ini` and CLI; setting it to `false` zeroes `RoadBumpAmp` and `RumbleBumpAmp` in the copied `.tdf` file for smoother roads.
- **AIW path, corridor, start-grid & pitlane rewrite**: Rewrote AIW generation with right-hand `wp_perp`/`wp_normal`, strict corridors, C2 minimum-curvature racing lines, non-crossing `wp_multipathlat` start lanes, side-road spike filtering, 3D wall raycasting, duplicate `surfaces.ini` handling, scaled `FuelUse`, and clean staggered pit lanes.
- **Double-sided foliage/billboard mesh fix**: Clones shared vertices on opposite-winding duplicate faces before Blender import so double-sided `ksTree`/grass cards keep both sides instead of back-face culling diagonally (e.g. `90sgdsp_imosenotaki`).
- **Stacked road overlay & moss/puddle fixes**: Merges stacked flat alpha-blended road overlays per 250 m tile with staggered lifts to stop Z-fighting, bakes `ksPerPixelAlpha` scalars, hides alpha-0 grooves, blends flat moss gradients, maps `CURB` to `rmbl`, and skips smoothing on overlapping visual roads.
- **Blinking white road lines fix**: Promotes hard-edged painted ground decals (e.g. `ks_nordschleife` `whiteline`) to alpha-test (`ColorKey`) so they render cleanly beneath blended rubber and receive shadows, with natural weathered paint albedo capping.
- **Two-stage detail alpha fix (solid guardrails)**: Strips non-opaque alpha from two-stage `txDetail` maps on alpha-tested/blended materials so `T0xT1` modulation cannot punch detail-shaped holes (e.g. `ks_nordschleife` guardrails), and applies alpha-ref remapping to the base map.

### 30 Nov 2026

- **Timing gates & lap counter fix (`xfinish` / `xsector1` / `xsector2`)**: Fixed mirrored X placement and replaced flat strips with vertical double-sided walls aligned to AIW sector waypoints, widening `xfinish` across pit lanes so pit-through laps register.
- **AC pit & garage spawns for Practice/Qualifying**: Spawns Practice/Qualifying in AC's `AC_PIT_*` stalls, deduplicates coincident markers, auto-detects parallel vs. angled pit lanes with lead-in/out gates, interleaves 1/2-car team garages, and sets `LeftHandedPits` from lane direction.
- **Oversized physical HAT triangle subdivision**: Subdivides coarse physical non-barrier ground triangles (`40–500 m` edges) before export so large grass/gravel runoff quads stay solid in AMS1's HAT instead of turning into invisible holes (e.g. `melbourne_1998` Turn 1).
- **CSP multilayer resources & unified road surfaces**: Applies `RESOURCE_*` texture bindings and multilayer `PROP_*` overrides from `ext_config.ini`, propagates `under_rubber` across sibling road materials, and fixes mismatched short road strips (e.g. `melbourne_1998`).

### 29 Nov 2026

- **Coincident same-normal face repair**: Flips unflipped back-face triangles on coincident sign clone pairs (fixing flickering brake boards on `melbourne_1998`) and drops exact same-material duplicate triangles.
- **CSP `[ANIMATED_...]` `MOVE_ALONG` actor hiding**: Hides meshes moved along splines at runtime by CSP (such as resting trains, trams, and ships on `hw_hiroshima`) while keeping in-place animated props intact.
- **CSP `[SHADER_REPLACEMENT_...]` transparency support**: Honors unconditional CSP shader/blend/alpha-ref overrides and `material:` mesh-adjustment rules in `ext_config.ini`, fixing opaque black-cardboard trees and signs (e.g. `hw_hiroshima`).
- **AIW single-cluster pit lane & `pitspots` cap**: Groups `AC_PIT_*` stalls into contiguous clusters, picks the largest pit area, and caps `pitspots` at 60 — fixing load crashes on free-roam tracks with 100+ scattered pits (e.g. `hw_hiroshima`).
- **AIW `[GRID]`/`[TELEPORT]` fallback**: Falls back to `AC_PIT_*`, `AC_HOTLAP_START_*`, or synthesized waypoint spots when an AC track omits `AC_START_*` markers, preventing load crashes on point-to-point stages.
- **AMS1 location folder name length cap**: Caps staged/installed `Locations/<dir>` folder names at 32 characters (with a hash suffix when longer) so relative `.scn`, `.tdf`, and loading-screen paths stay within gMotor 2.0 path buffers.
- **KN5 `active=0` invisible mesh handling**: Honors KN5 node `active` flags so inactive physics colliders (`1ROAD`/`1WALL` with placeholder textures) remain collidable with `Render=False` instead of drawing visibly.

### 28 Nov 2026

- **CSP hidden mesh support (`ext_config.ini`)**: Honors unconditional CSP `[MESH_ADJUSTMENT]` rules with `IS_RENDERABLE = 0` / `IS_VISIBLE = 0` / `IS_ACTIVE = 0`, preventing invisible physics overlays and replaced 2D crowd placeholders (e.g. Sebring 60s) from rendering visibly while keeping collision intact.
- **All-zero alpha preservation (`bake_layers.py`)**: Writes intermediate uncompressed 32-bit BGRA8 `.dds` files instead of `.tga` before `texconv.exe`, working around DirectXTex's TGA heuristic that turned invisible all-zero-alpha marker meshes into solid magenta geometry.
- **AMS1 shadow budgets, spatial splitting, and LOD culling (`track_shadows`)**: Added `[track] track_shadows` (`compact` default / `off` / `full`) matching stock AMS1 shadow budgets, 250 m horizontal spatial splitting for wide meshes, `LODOut` distance culling for grass/foliage/small props, and a 400 m rearview clip plane.
- **HAT crash fix for large AC tracks**: Strips zero-area degenerate faces, long needle slivers (`> 50 m` span, `< 10 m` wide), and oversized (`> 50 m`) or distant (`> 200 m` from AIW) off-road terrain HAT triangles, sets `HATTarget=False` on collision walls, and prevents AC meshes from overwriting `skyboxi.gmt` / pit gate GMTs.
- **Portable dist-local tool paths**: Removed all hardcoded local tool paths, made `dist` builds always resolve tools locally (with direct Python runs loading tools from `<script_path>/dist/`), and added `--release` `.7z` packaging and `rfactortools` GUI/Tk trimming to `build_dist.py`.

### 23 Nov 2026

- **Malformed DDS re-encoding and collision-shell handling (e.g. Road Atlanta)**: Validates block-compressed DDS byte sizes against headers and re-encodes mismatches via `texconv`, marks non-rendered collision shells `Render=False Change=False`, and sanitizes reserved `NULL`/`NONE` texture and material names.
- **Texture downscale floor (`texture_scale_min_size`)**: Clamps downscaled textures so `max(width, height)` never drops below the first power-of-two size smaller than `texture_scale_min_size` (e.g. `1024x1024` at `0.25` scales to `512x512`).
- **Deterministic Blender mesh coarsening (`mesh_coarsening`)**: Added `[track] mesh_coarsening` (`0.0` default – `1.0`) running boundary-preserving QEM decimation, Morton-ordered `ksGrass`/`ksTree` card thinning, smooth custom normals, and coarsening-scaled vertex normal deduplication.
- **Strip unused GMT data (`strip_unused_gmt_data`)**: Enabled by default; omits unused `FaceData`/`NormalData` from `CollTarget=False` visual GMTs and downgrades flat-normal/flat-spec bump cutouts to ColorKey `L2DIFFUSET0` without `UVTangents` to cut GMT size and 32-bit RAM usage.

### 22 Nov 2026

- **MultiMap alpha and colour-tint fix (e.g. Union Island)**: Fixed `ksPerPixelMultiMap*` shaders to read alpha-test coverage from `txNormal.a` instead of `txDiffuse.a`, and baked flat-colour `txDetail` tints directly so tinted structures keep their original colours.
- **Tolerant AC `.ini` parsing (e.g. Riverside)**: Handled UTF-8 BOMs, `//` comments, and preamble lines before the first `[SECTION]` header in track and camera `.ini` readers.
- **Long texture filename cap (e.g. Bathurst)**: Deterministically shortened extracted and derived `.dds` filenames to `<= 58` characters (preserving suffixes) to avoid the 62-character GMT limit, and updated `verify_install.py` to check GMT texture entries directly.
- **Skinned KN5 mesh parsing fix (e.g. COTA)**: Fixed `kn5.py` skinned mesh (`type == 3`) parsing to read visibility flags before the bone table and stop cleanly after `lod_out`.

### 21 Nov 2026

- **Configuration file support (`ac2ams1.ini`)**: Added `[track]` INI settings next to `ac2ams1.exe` (`texture_scale`, `texture_scale_min_size`, `road_smoothness`) with CLI overrides and startup source reporting.
- **Road surface smoothness**: Added C2 triweight quadratic MLS Y-smoothing for physical road meshes (`road_smoothness`, default `0.5` -> `4.0 m` sigma) and fixed GMT face bounding-sphere radii for smoother laser-scanned roads.
- **Exit-to-menu crash fix**: Shortened `.scn` `Instance=` names longer than 31 characters (keeping `MeshFile=` intact) to prevent AMS1's 32-byte instance buffer overflow when returning to the menu.

### 20 Nov 2026

- Initial version.

## Usage

### 1. Drag and Drop (Windows Explorer)

Drag and drop any of the following directly onto `ac2ams1.exe`:

- **An AC track folder** (e.g. `ks_laguna_seca`)
  — if the track has multiple layouts (`models_*.ini`), the console will list
  them and prompt you to pick one.
- **Multiple AC track folders** at once — converts each track sequentially.
- **An AC track `.zip` archive** — extracts it into `work\_zips\` and converts it.
- **A batch `.txt` track list** — runs `convert_multiple_tracks` on the file.

When launched via drag-and-drop, the console window stays open after completion
so you can review the output.

### 2. Single Track CLI (`build_track`)

```bat
ac2ams1.exe build_track "<path to AC track folder or zip>"
```

You can also pass the track path directly without `build_track`:

```bat
ac2ams1.exe "<path to AC track folder or zip>" [--layout <name>]
```

Common options:

- `--layout <name>` — layout name for multi-layout tracks (the part after `models_` in `models_<name>.ini`).
- `--track-time HH:MM` / `--hour HH:MM` — default session start time in 24-hour format (overrides `ac2ams1.ini`; default `08:00`). Written to every session start in `.gdb` on `July 1` at Spa-Francorchamps latitude (`50.44° N`, `NorthDirection = 0`), and drives the effective solar angle for baked shadows in `track_shadows=baked`.
- `--texture-scale <0..1>` — texture resolution scale per dimension (overrides `ac2ams1.ini`; default `1.0`).
- `--texture-scale-min-size <px>` — minimum `max(width, height)` (inclusive) to scale textures (overrides `ac2ams1.ini`; default `1024`, so `1024x1024`+ are scaled while `512x512` and smaller are kept unscaled). Also acts as a destination floor for scaled textures: `max(width, height)` is not reduced below the first power-of-two size smaller than this threshold (e.g. with `1024` and `--texture-scale 0.25`, `1024x1024` becomes `512x512` instead of `256x256`).
- `--road-smoothness <0..1>` — C2 triweight quadratic MLS Y-smoothing strength for physical road meshes (overrides `ac2ams1.ini`; default `0.5`). Mapped uniformly to effective `road_smooth_sigma` in `[0m, 8m]` (`0.0` disables smoothing, `0.5 -> 4m` default, `1.0 -> 8m` max).
- `--use-default-road-bump-amp <true|half|false>` — procedural surface bump mode for the copied `.tdf` file (overrides `ac2ams1.ini`; default `half`): `true` keeps AMS1's `terrain.tdf` defaults (`RoadBumpAmp=0.010`, `RoadBumpLen=13.0`, `RumbleBumpAmp=0.015`), `half` tones them down closer to GTR2's subtle tarmac feel (`RoadBumpAmp=0.004`, `RoadBumpLen=6.0`, `RumbleBumpAmp=0.008`), and `false` (or `--no-use-default-road-bump-amp`) zeroes `RoadBumpAmp=0.000` and `RumbleBumpAmp=0.000`.
- `--mesh-coarsening <0..1>` — deterministic boundary-preserving Blender QEM mesh coarsening strength (overrides `ac2ams1.ini`; default `0.0` disabled, `1.0` strongest safe reduction keeping major track geometry intact).
- `--track-shadows <baked|off|full>` — AMS1 track shadow mode (overrides `ac2ams1.ini`; default `baked`: static vertex-color shadows from trackside objects, `ShadowReceiver=True` on road/ground (`<= 600`) for live car shadows, plus live size-adaptive `Dynamic, Solid` casters (`128x128`–`512x512`, with low-poly `ShadowObject` proxies for heavy meshes) on overhead bridges/gantries (`<= 30`, prioritized first) and near-track opaque buildings (`<= 50` total), skipped from static baking to avoid double-darkening; `off` disables track casters while keeping car shadows on the road; `full` enables live opaque + foliage casters up to `200 m` / `<= 300` with size-adaptive `64–512` Solid / `128–256` Texture maps and `Dynamic` bridge/structure promotion; `MaxShadowRange=(500.0)`).
- `--track-brightness <-1..1>` — global daytime track brightness adjustment (overrides `ac2ams1.ini`; default `0.0` disabled, `-1.0` maximum darkening, `1.0` maximum brightness: adjusts GMT material Diffuse/Ambient, `.gdb`/`.scn` daytime ambient, and stage-0 diffuse DDS textures while keeping cars well-lit and night lighting dark).
- `--road-brightness` / `--preserve-road-brightness` / `--road-albedo` — tarmac road texture brightness multiplier (`0.1`–`10.0`, default `1.0`), excess AC road `ksDiffuse`/`ksAmbient` preservation (`true` default), and optional sRGB tarmac floor (`0`–`255`, default `0` disabled).
- `--tree-brightness` / `--tree-albedo` — tree/bush foliage texture brightness multiplier (`0.1`–`3.0`, default `1.0`) and optional max sRGB cap (`0`–`255`, default `0` disabled).
- `--surface-albedo` / `--cutout-albedo` / `--ground-albedo <1..255>` — max sRGB albedo caps passed unmodified for upright opaque surfaces, alpha-tested cutouts, and flat track surfaces/lines (overrides `ac2ams1.ini`; default `115`, `255` disables capping).
- `--track-split-distance-km <auto|0|km>` (aliases `--track-split-distance`, `--split-distance`, `--slice-length`) — target split distance in km, `auto` (default: checks mesh size on open point-to-point tracks and automatically splits oversized stages into memory-safe parts for 32-bit AMS1; closed circuits behave like `0` and require an explicit km value or `--slices` to split), or `0` (disabled = full track); overrides `ac2ams1.ini` `[track] track_split_distance_km`.
- `--track-split-crop-distance-m <m>` (alias `--slice-radius`) — lateral scenery cropping distance in metres around each slice corridor when a track is split (default `400`, minimum `50`); overrides `ac2ams1.ini` `[track] track_split_crop_distance_m`.
- `--track-split-output-parts <all|number|range>` — select split parts for stages 4-7: `all` produces every part, `2` produces only part 2, and `2-5` produces parts 2 through 5; overrides `ac2ams1.ini` `[track] track_split_output_parts`.
- `--slices <n>` — explicitly slice an AC track (open stage or closed circuit) into `n` consecutive point-to-point stages inside one AMS1 venue folder.
- `--jobs <n>` — number of parallel Blender and texture conversion workers.
- `--skip-geometry` — reuse previously exported GMT meshes in `work\<track>\gmt\`.
- `--install "<dir>"` — override the automatic install destination (defaults to `out\` next to `ac2ams1.exe`).

Run `ac2ams1.exe build_track --help` for the full option list.

### 3. Batch Conversion CLI (`convert_multiple_tracks`)

Create a text file with one `<path to track>;<layout name>` entry per line
(`<layout name>` may be left empty; blank lines and `#` comments are ignored):

```text
C:\tracks\ks_laguna_seca;
C:\tracks\ks_nordschleife;nordschleife
C:\tracks\ks_nordschleife;endurance
```

Then run:

```bat
ac2ams1.exe convert_multiple_tracks "<path to tracks.txt>"
```

Each entry is converted and installed automatically into `out\`. Any entry that
fails is logged and skipped so the remaining tracks still complete.

### 4. Diagnostic Commands

```bat
ac2ams1.exe check_setup ["<path to AC track>"]
ac2ams1.exe verify_install "out\<track>" "work\<track>"
```

## Directory Layout & Bundled Tools

All tool and data paths are resolved relative to `ac2ams1.exe`:

| Path | Contents / Purpose |
| --- | --- |
| `ac2ams1.exe` | Single executable bundling **Python 3.10**, **NumPy**, and the AC-to-AMS1 converter scripts (`build_track`, `convert_multiple_tracks`, `check_setup`, `verify_install`, and all conversion stages). |
| `ac2ams1.ini` | Configuration file read from the same folder as `ac2ams1.exe` (`[track]` `texture_scale`, `texture_scale_min_size`, `road_smoothness`, `use_default_road_bump_amp`, `mesh_coarsening`, `track_shadows`, `track_time`, `track_brightness`, `aiw_narrow_mode`, `track_ai_range`, `road_brightness`, `preserve_road_brightness`, `tree_brightness`, `grass_brightness`, `surface_albedo`, `cutout_albedo`, `ground_albedo`, `road_albedo`, `tree_albedo`, `track_split_distance_km`, `track_split_crop_distance_m`, `track_split_output_parts`). |
| `tools\blender\` | Portable **Blender 3.6 LTS** (`blender.exe`) with the **rFactor 2 GMT Exporter add-on (`io_rf2_gmt_release`)** pre-installed under `3.6\scripts\addons\io_rf2_gmt_release\`. |
| `tools\blender_scripts\` | Plain Python scripts executed inside Blender's own interpreter (`blender_stage.py`, `kn5.py`, `backdrop.py`, `mesh_coarsen.py`, `track_slice.py`). |
| `tools\texconv\texconv.exe` | **Microsoft DirectXTex `texconv.exe`** for DX9 power-of-two DDS conversion, mipmap generation, multilayer material baking, and loading screen / minimap composition. |
| `tools\rfactortools\` | **`rfactorcrypt.exe`** (from `rfactortools`, with its bundled Python 3.3 runtime) for GSC/AMS1 encryption of staged `.gmt` and `.dds` assets. |
| `data\ac\system\data\surfaces.ini` | Default Assetto Corsa surface physics definitions. |
| `data\ams1\GameData\Locations\terrain.tdf` | AMS1 terrain template file patched with AC surface grip values. |
| `data\ams1\GameData\Locations\sky\` | Stock AMS1 skybox meshes (`SRPL_SKY3_DOME1.GMT`, `SRPL_SKY3_SUN1.GMT`). |
| `out\` | Ready-to-install AMS1 track folders produced by conversions. |
| `work\` | Intermediate working files (extracted textures, baked layers, raw GMTs, AIW/CAM, extracted zips). |

## Licenses & Third-Party Notices

This standalone bundle includes third-party tools and runtime libraries, each
governed by its own license:

| Component | Location | License & Source |
| --- | --- | --- |
| **Python 3.10** (and **Python 3.3** runtime in `rfactortools`) | `ac2ams1.exe`, `tools\rfactortools\` | **PSF License Version 2** — Python Software Foundation (https://docs.python.org/3/license.html) |
| **NumPy** | `ac2ams1.exe` | **BSD 3-Clause License** — NumPy Developers (https://numpy.org/doc/stable/license.html) |
| **PyInstaller Bootloader** | `ac2ams1.exe` | **GNU GPL v2 or later with Bootloader Exception** (https://pyinstaller.org/en/stable/license.html) |
| **Blender 3.6 LTS** | `tools\blender\` | **GNU GPL v2 or later** (with GPL-3.0-compatible third-party libraries). Full license texts are included in `tools\blender\copyright.txt` and `tools\blender\license\` (see `THIRD-PARTY-LICENSES.txt`). Source: https://www.blender.org/ |
| **rFactor 2 GMT Exporter (`io_rf2_gmt_release` v24.3.9)** | `tools\blender\3.6\scripts\addons\io_rf2_gmt_release\` | Authored by **rFactor2 IO Group** (distributed via the Studio-397 community forum: https://forum.studio-397.com/index.php?threads/blender-rfactor2-export-scripts.74821/). Shipped without a separate license file; check the author's terms before redistributing. |
| **DirectXTex `texconv.exe`** | `tools\texconv\texconv.exe` | **MIT License** — Microsoft Corporation (https://github.com/microsoft/DirectXTex/blob/main/LICENSE). This copy was taken from rFactor 2's `Support\Tools\MapConverter\` folder and can also be obtained directly from Microsoft's DirectXTex GitHub releases. |
| **rfactortools (`rfactorcrypt.exe`)** | `tools\rfactortools\` | **GNU GPL v3** — full license text included in `tools\rfactortools\COPYING.txt`. Source: https://github.com/Grumbel/rfactortools |

This converter is based on the code from https://github.com/Mewzapchu/ac-to-rf2 ([license](https://github.com/HelmetPlusOne/ac2ams1/blob/master/LICENSE)).

## Included Game Files (Assetto Corsa & Automobilista 1)

To allow standalone conversion on a Windows machine where Assetto Corsa and
Automobilista 1 are not installed, the `data\` directory contains a small set
of proprietary template files copied from local game installations:

- **Assetto Corsa** (© Kunos Simulazioni):
  - `data\ac\system\data\surfaces.ini` — default AC surface physics table.
- **Automobilista 1** (© Reiza Studios):
  - `data\ams1\GameData\Locations\terrain.tdf` — stock AMS1 terrain template.
  - `data\ams1\GameData\Locations\sky\SRPL_SKY3_DOME1.GMT` and `SRPL_SKY3_SUN1.GMT` — stock AMS1 skybox meshes required by the scene loader.

## Warning

**Converted tracks are derivative works containing copyrighted assets from the original track, and conversion grants no license or distribution rights. They are strictly for personal, non-commercial use; do not upload, share, or redistribute converted content without explicit permission from the original copyright holders (unless expressly permitted by the source track's license).**
