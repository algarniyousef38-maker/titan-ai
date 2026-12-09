#!/usr/bin/env bash
# Rebuild the 3D HQ figures from Microsoft Rocketbox (MIT, https://github.com/microsoft/Microsoft-Rocketbox).
# Needs: git, node >= 20, python3 + Pillow. Pure JS/Python: no prebuilt binaries are downloaded or run.
# Usage: tools/hq3d/build.sh [workdir]   (writes dashboard/static/hq3d/models/)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; OUT="$HERE/../../dashboard/static/hq3d/models"; W="${1:-/tmp/rocketbox}"
REV=0943055db6ec570bcef9f2c8b41c9e5467c808f9      # pinned upstream commit
mkdir -p "$W" && cd "$W"
[ -d repo ] || git clone -q --filter=blob:none --no-checkout https://github.com/microsoft/Microsoft-Rocketbox repo
cd repo && git checkout -q "$REV" -- LICENSE.md
P=Assets/Avatars/Professions; S=Assets/Animations/all_animations_max_motextr_static; X=Assets/Animations/all_animations_max_motextr_xy
AVATARS="Business_Male_01 Business_Male_02 Business_Male_04 Business_Female_01 Business_Female_02 Business_Female_03"
CLIPS="sit_table_idle_neutral_01 sit_table_gestic_thoughtful sit_table_idle_relaxed_01 sit_table_gestic_shrug_01 idle_neutral_01 documents_check"
for c in $AVATARS; do git checkout -q "$REV" -- "$P/$c"; done
for g in m f; do for n in $CLIPS; do git checkout -q "$REV" -- "$S/${g}_$n.max.fbx"; done; git checkout -q "$REV" -- "$X/${g}_walk_neutral_01.max.fbx"; done
(cd "$HERE" && npm install --no-audit --no-fund --silent)
for c in $AVATARS; do l=$(echo "$c" | tr 'A-Z' 'a-z')
  python3 -I "$HERE/textures.py" "$P/$c/Textures" "$W/tex/$c"
  node "$HERE/convert.mjs" avatar "$P/$c/Export/$c.fbx" "$W/tex/$c" "$OUT/$l.glb"; done
for g in m f; do av="$P/Business_Male_01/Export/Business_Male_01.fbx"; [ $g = f ] && av="$P/Business_Female_01/Export/Business_Female_01.fbx"
  args=""; for n in $CLIPS; do args="$args $n=$S/${g}_$n.max.fbx"; done
  node "$HERE/convert.mjs" anims "$OUT/anims_$g.glb" "$av" $args "walk=$X/${g}_walk_neutral_01.max.fbx"; done
cp LICENSE.md "$OUT/ROCKETBOX_LICENSE.md"
echo "models written to $OUT"
