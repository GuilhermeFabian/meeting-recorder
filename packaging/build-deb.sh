#!/usr/bin/env bash
# Build the meeting-recorder .deb package.
#
#   ./packaging/build-deb.sh              -> dist/meeting-recorder_<version>_all.deb
#
# The package also carries the post-processing (postprocess/): the mr_postprocess
# module and the mr-postprocess, mr-transcribe, mr-extract and mr-view commands.
#
# Version: a build from a release tag (HEAD at v<__version__>) is plain
# <__version__>. Any other build is a fork build and gets
# <__version__>+ind.<commit date UTC, YYYYMMDDHHMMSS>.<sha7>, so it is told apart
# from upstream releases and a newer commit always installs over an older one
# (the first fork deb, built outside the repo, was 0.3.6+ind.2301969). ".dirty"
# marks a tree with local changes. DEB_VERSION=... overrides all of this.
#
# Override the maintainer/homepage that get written into the package metadata:
#   MAINTAINER="Jane Doe <jane@example.com>" HOMEPAGE="https://..." ./packaging/build-deb.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PKG="meeting-recorder"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$ROOT/meeting_recorder/__init__.py")"
MAINTAINER="${MAINTAINER:-Smart Meeting Recorder contributors <noreply@example.com>}"
HOMEPAGE="${HOMEPAGE:-https://github.com/ssKazal/meeting-recorder}"

[ -n "$VERSION" ] || { echo "could not read __version__"; exit 1; }

if [ -z "${DEB_VERSION:-}" ]; then
    if git -C "$ROOT" rev-parse --git-dir >/dev/null 2>&1; then
        if [ "$(git -C "$ROOT" describe --tags --exact-match HEAD 2>/dev/null)" = "v$VERSION" ]; then
            DEB_VERSION="$VERSION"
        else
            STAMP="$(TZ=UTC0 git -C "$ROOT" log -1 --format=%cd --date=format-local:%Y%m%d%H%M%S)"
            DEB_VERSION="$VERSION+ind.$STAMP.$(git -C "$ROOT" rev-parse --short=7 HEAD)"
            [ -z "$(git -C "$ROOT" status --porcelain)" ] || DEB_VERSION="$DEB_VERSION.dirty"
        fi
    else
        # No git (a source tarball): the build time keeps the order.
        DEB_VERSION="$VERSION+ind.$(date -u +%Y%m%d%H%M%S).nogit"
    fi
fi

BUILD="$ROOT/build/deb"
DIST="$ROOT/dist"
rm -rf "$BUILD"
mkdir -p "$DIST"

SITE="$BUILD/usr/lib/python3/dist-packages/meeting_recorder"
POST_SITE="$BUILD/usr/lib/python3/dist-packages/mr_postprocess"
mkdir -p "$SITE" "$POST_SITE" \
         "$BUILD/DEBIAN" \
         "$BUILD/usr/bin" \
         "$BUILD/usr/lib/systemd/user" \
         "$BUILD/usr/share/applications" \
         "$BUILD/usr/share/icons/hicolor/scalable/apps" \
         "$BUILD/usr/share/man/man1" \
         "$BUILD/usr/share/doc/$PKG"

echo ">> staging python package (v$DEB_VERSION)"
install -m 644 "$ROOT"/meeting_recorder/*.py "$SITE/"
install -m 644 "$ROOT/meeting_recorder/default_config.json" "$SITE/"

echo ">> staging entry point"
# Same file the debian/ (PPA) build installs, so both paths stay identical.
install -m 755 "$ROOT/packaging/meeting-recorder.bin" "$BUILD/usr/bin/$PKG"

echo ">> staging post-processing (mr_postprocess, mr-postprocess & co.)"
install -m 644 "$ROOT"/postprocess/mr_postprocess/*.py "$POST_SITE/"
install -m 644 "$ROOT/postprocess/mr_postprocess/viewer.html" "$POST_SITE/"
for cmd in mr-postprocess mr-transcribe mr-extract mr-view; do
    install -m 755 "$ROOT/packaging/$cmd.bin" "$BUILD/usr/bin/$cmd"
done

echo ">> staging service, desktop entry, icon, docs"
install -m 644 "$ROOT/packaging/meeting-recorder.service" \
               "$BUILD/usr/lib/systemd/user/meeting-recorder.service"
install -m 644 "$ROOT/packaging/meeting-recorder-settings.desktop" \
               "$BUILD/usr/share/applications/meeting-recorder-settings.desktop"
install -m 644 "$ROOT/packaging/meeting-recorder.desktop" \
               "$BUILD/usr/share/applications/meeting-recorder.desktop"
install -m 644 "$ROOT/packaging/meeting-recorder.svg" \
               "$BUILD/usr/share/icons/hicolor/scalable/apps/meeting-recorder.svg"
install -m 644 "$ROOT/packaging/meeting-recorder-recording.svg" \
               "$BUILD/usr/share/icons/hicolor/scalable/apps/meeting-recorder-recording.svg"
install -m 644 "$ROOT/packaging/meeting-recorder-paused.svg" \
               "$BUILD/usr/share/icons/hicolor/scalable/apps/meeting-recorder-paused.svg"
install -m 644 "$ROOT/packaging/meeting-recorder-recording-off.svg" \
               "$BUILD/usr/share/icons/hicolor/scalable/apps/meeting-recorder-recording-off.svg"
install -m 644 "$ROOT/packaging/meeting-recorder-failed.svg" \
               "$BUILD/usr/share/icons/hicolor/scalable/apps/meeting-recorder-failed.svg"
gzip -9nc "$ROOT/packaging/meeting-recorder.1" \
    > "$BUILD/usr/share/man/man1/meeting-recorder.1.gz"
chmod 644 "$BUILD/usr/share/man/man1/meeting-recorder.1.gz"
install -m 644 "$ROOT/README.md" "$BUILD/usr/share/doc/$PKG/README.md"
install -m 644 "$ROOT/postprocess/README.md" "$BUILD/usr/share/doc/$PKG/README.postprocess.md"
install -m 644 "$ROOT/docs/post-record-hook.md" "$BUILD/usr/share/doc/$PKG/post-record-hook.md"
sed "s#HOMEPAGE_PLACEHOLDER#$HOMEPAGE#" "$ROOT/packaging/copyright" \
    > "$BUILD/usr/share/doc/$PKG/copyright"
chmod 644 "$BUILD/usr/share/doc/$PKG/copyright"
gzip -9nc "$ROOT/CHANGELOG.md" > "$BUILD/usr/share/doc/$PKG/changelog.gz"
chmod 644 "$BUILD/usr/share/doc/$PKG/changelog.gz"

echo ">> control files"
sed -e "s#VERSION_PLACEHOLDER#$DEB_VERSION#" \
    -e "s#MAINTAINER_PLACEHOLDER#$MAINTAINER#" \
    -e "s#HOMEPAGE_PLACEHOLDER#$HOMEPAGE#" \
    "$ROOT/packaging/control" > "$BUILD/DEBIAN/control"
install -m 755 "$ROOT/packaging/postinst" "$BUILD/DEBIAN/postinst"
install -m 755 "$ROOT/packaging/prerm" "$BUILD/DEBIAN/prerm"
# Mark the shipped defaults as a conffile so local edits survive upgrades.
echo "/usr/lib/python3/dist-packages/meeting_recorder/default_config.json" \
    > "$BUILD/DEBIAN/conffiles"

DEB="$DIST/${PKG}_${DEB_VERSION}_all.deb"
echo ">> building $DEB"
dpkg-deb --root-owner-group --build "$BUILD" "$DEB" >/dev/null

echo
echo "Built: $DEB"
dpkg-deb --info "$DEB" | sed -n '1,12p'
echo
echo "Install with:  sudo apt install $DEB"
