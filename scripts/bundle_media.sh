#!/bin/bash
# =============================================================================
# scripts/bundle_media.sh — in-app trailer playback dependencies for the
# AppImage. Sourced by scripts/build_appimage.sh (CI) and
# scripts/install_local.sh (Arch dev builds); not run on its own.
#
#   bundle_libmpv <AppDir>   libmpv + every library it needs → usr/lib/
#   bundle_deno   <AppDir> <scratch dir>
#                            Deno → usr/bin/deno (yt-dlp's JS runtime for
#                            YouTube; usr/bin is on PATH via AppRun)
#
# The pip side (python-mpv, yt-dlp, yt-dlp-ejs) is in each script's own pip
# line. At runtime src/media/mpv_loader.py prefers the SYSTEM libmpv when there is
# one and falls back to this bundled copy, so a machine without mpv still
# plays trailers in-app.
#
# Bundled libs get RUNPATH=$ORIGIN so they find each other WITHOUT setting
# LD_LIBRARY_PATH — which would leak into Wine / games launched from
# VaultPlay. Libraries every desktop has, or that must match the host's
# drivers (glibc, libstdc++, GL/EGL, libdrm, X11/xcb, ALSA, fontconfig...),
# are left out, following the AppImage project's excludelist.
# =============================================================================

_bm_info() { echo -e "\033[0;36m[•]\033[0m $*"; }
_bm_ok()   { echo -e "\033[0;32m[✓]\033[0m $*"; }
_bm_warn() { echo -e "\033[1;33m[!]\033[0m $*"; }

_bm_excluded() {
    case "$1" in
        ld-linux*|linux-vdso*|libc.so*|libm.so*|libdl.so*|libpthread.so*|librt.so*|\
        libresolv.so*|libutil.so*|libanl.so*|libnsl.so*|libmvec.so*|libBrokenLocale.so*|\
        libstdc++.so*|libgcc_s.so*|\
        libGL.so*|libGLX.so*|libEGL.so*|libGLdispatch.so*|libOpenGL.so*|libGLESv2.so*|\
        libdrm.so*|libgbm.so*|libvulkan.so*|\
        libX11.so*|libX11-xcb.so*|libxcb*.so*|libXau.so*|libXdmcp.so*|libXext.so*|\
        libasound.so*|libjack.so*|libfontconfig.so*|libfreetype.so*|libharfbuzz.so*|\
        libz.so*|libexpat.so*|libgpg-error.so*|libcom_err.so*|\
        libdbus-1.so*|libsystemd.so*|libudev.so*)
            return 0 ;;
    esac
    return 1
}

_bm_find_libmpv() {
    local lib
    lib="$(ldconfig -p 2>/dev/null | awk '/libmpv\.so\.[0-9]+ .*x86-64/ {print $NF; exit}')"
    if [ -z "$lib" ]; then
        for c in /usr/lib/x86_64-linux-gnu/libmpv.so.2 /usr/lib/x86_64-linux-gnu/libmpv.so.1 \
                 /usr/lib/libmpv.so.2 /usr/lib/libmpv.so.1 /usr/lib64/libmpv.so.2; do
            [ -f "$c" ] && { lib="$c"; break; }
        done
    fi
    echo "$lib"
}

bundle_libmpv() {
    local appdir="$1" lib dest count=0
    lib="$(_bm_find_libmpv)"
    if [ -z "$lib" ]; then
        _bm_warn "libmpv not found on the build machine — this AppImage will only play"
        _bm_warn "trailers in-app on systems that have mpv installed (else: external player)."
        return 0
    fi
    if ! command -v patchelf &>/dev/null; then
        _bm_warn "patchelf missing — can't bundle libmpv (install patchelf and rebuild)."
        return 0
    fi
    _bm_info "Bundling libmpv ($lib) and its libraries..."
    dest="${appdir}/usr/lib"
    mkdir -p "$dest"
    cp -L "$lib" "${dest}/$(basename "$lib")"
    while read -r soname path; do
        [ -n "$path" ] && [ -f "$path" ] || continue
        _bm_excluded "$soname" && continue
        cp -L "$path" "${dest}/${soname}"
        count=$((count + 1))
    done < <(ldd "$lib" | awk '/=> \// {print $1" "$3}')
    for f in "${dest}"/*.so*; do
        chmod u+w "$f"
        patchelf --set-rpath '$ORIGIN' "$f" 2>/dev/null || true
    done
    # Every bundled lib must resolve inside the bundle or on the host's
    # excluded set — report anything left dangling.
    local missing
    missing="$(LD_LIBRARY_PATH="$dest" ldd "${dest}/$(basename "$lib")" | grep 'not found' || true)"
    [ -n "$missing" ] && _bm_warn "Unresolved libmpv dependencies:\n${missing}"
    _bm_ok "libmpv bundled: $(basename "$lib") + ${count} libraries ($(du -sh "$dest" | cut -f1))."
}

bundle_deno() {
    local appdir="$1" scratch="$2"
    if [ "${VAULTPLAY_SKIP_DENO:-0}" = "1" ]; then
        _bm_warn "VAULTPLAY_SKIP_DENO=1 — not bundling Deno (YouTube trailers will need a"
        _bm_warn "JS runtime on the user's system: deno, node or quickjs)."
        return 0
    fi
    local url="https://github.com/denoland/deno/releases/latest/download/deno-x86_64-unknown-linux-gnu.zip"
    _bm_info "Downloading Deno (yt-dlp's JavaScript runtime for YouTube)..."
    mkdir -p "$scratch" "${appdir}/usr/bin"
    if ! wget -q "$url" -O "${scratch}/deno.zip"; then
        _bm_warn "Deno download failed — YouTube trailers will need deno/node on the system."
        return 0
    fi
    python3 - "${scratch}/deno.zip" "${appdir}/usr/bin" <<'PY'
import sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as z:
    z.extract("deno", sys.argv[2])
PY
    chmod +x "${appdir}/usr/bin/deno"
    rm -f "${scratch}/deno.zip"
    _bm_ok "Deno $("${appdir}/usr/bin/deno" --version 2>/dev/null | head -1 | awk '{print $2}') bundled ($(du -sh "${appdir}/usr/bin/deno" | cut -f1))."
}
