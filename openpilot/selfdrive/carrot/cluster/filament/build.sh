#!/bin/bash
# Build the Filament helper of the HUD 3D view on a comma three, into /data/filament/hud. Parked only: takes ~30 min.
# Google's prebuilt Linux package cannot be used: it has no EGL/OpenGL ES backend and needs libc++.
# Usage: build.sh          build the Filament libraries if missing, then the helper
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT=/data/filament
VER=1.82.0
SHA=820ee29627ea4f196e0e9fe92c907bc8f8df7d556f5e5596e1219dc17a84da67
SRC=$ROOT/src/filament-$VER
BUILD=$ROOT/src/build
[ "$(cat /data/params/d/IsOnroad 2>/dev/null)" != "1" ] || { echo "onroad: build only while parked"; exit 1; }
mkdir -p $ROOT/src $BUILD $ROOT/hud

if [ ! -f $BUILD/filament/libfilament.a ] || [ ! -x $BUILD/tools/matc/matc ]; then
  if [ ! -d $SRC ]; then
    curl -fL -o $ROOT/src/filament.tar.gz https://codeload.github.com/google/filament/tar.gz/refs/tags/v$VER   # 833 MB
    echo "$SHA  $ROOT/src/filament.tar.gz" | sha256sum -c
    tar xzf $ROOT/src/filament.tar.gz -C $ROOT/src
  fi
  # libstdc++ has no thread-safety annotations, so these checks fail there
  sed -i 's/PRIVATE -Wthread-safety)/PRIVATE -Wno-thread-safety)/' $SRC/libs/utils/CMakeLists.txt $SRC/filament/backend/CMakeLists.txt $SRC/filament/CMakeLists.txt
  sed -i 's/^            -Werror$/            -Wno-error/' $SRC/filament/backend/CMakeLists.txt $SRC/filament/CMakeLists.txt
  (cd $BUILD && CC=clang CXX=clang++ cmake $SRC -DCMAKE_BUILD_TYPE=Release -DUSE_STATIC_LIBCXX=OFF \
    -DFILAMENT_SUPPORTS_EGL_ON_LINUX=ON -DFILAMENT_SUPPORTS_XCB=OFF -DFILAMENT_SUPPORTS_XLIB=OFF \
    -DFILAMENT_SUPPORTS_VULKAN=OFF -DFILAMENT_SUPPORTS_WEBGPU=OFF -DFILAMENT_SKIP_SAMPLES=ON -DFILAMENT_SKIP_SDL2=ON \
    -DFILAMENT_BUILD_TESTING=OFF -DFILAMENT_ENABLE_MATDBG=OFF && nice -n 19 make -j4 filament gltfio_core matc)
fi

OUT=$(mktemp -d $ROOT/hud.XXXXXX)
trap 'rm -rf "$OUT"' EXIT
for m in car road strip; do $BUILD/tools/matc/matc -p mobile -a opengl -o $OUT/$m.filamat $HERE/$m.mat; done
INC=""
for d in $SRC/filament/include $SRC/filament/backend/include $SRC/libs/*/include $SRC/third_party/robin-map; do INC="$INC -I$d"; done
LIBS=$(find $BUILD -name "*.a" | grep -E "/lib(filament|backend|utils|geometry|filabridge|filaflat|ibl|shaders|zstd|smol-v|bluegl|math|absl[a-z_]*|abseil|perfetto|mikktspace|meshoptimizer)\.a$")
clang++ -std=c++20 -O2 -fno-rtti $INC $HERE/filament_hud.cpp -Wl,--start-group $LIBS -Wl,--end-group \
  -lpthread -ldl -lgbm -lEGL -lGLESv2 -o $OUT/filament_hud
mv -f $OUT/* $ROOT/hud/
echo "built $ROOT/hud/filament_hud; turn on with: touch $ROOT/enabled, off with: rm $ROOT/enabled"
