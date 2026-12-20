#!/bin/sh
# Build a source-layout Debian package from an exact committed revision.
set -eu

if [ "$#" -ne 2 ]; then
    printf 'Usage: %s <Debian version> <output directory>\n' "$0" >&2
    exit 2
fi
version=$1
output=$2
dpkg --validate-version "$version"
repo=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
revision=$(git -C "$repo" rev-parse HEAD)
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
trap 'exit 1' HUP INT TERM

mkdir -p "$output" "$stage/DEBIAN" "$stage/usr/lib/aiov2-ops" "$stage/usr/share/doc/aiov2-ops"
git -C "$repo" archive -o "$stage/source.tar" "$revision" aiov2_ctl.py ops.py ops_agent ops_gui img docs vendor
tar -xf "$stage/source.tar" -C "$stage/usr/lib/aiov2-ops"
rm "$stage/source.tar"
# The iPhone tether keeper unit ships installed but disabled: nothing here enables or starts it.
mkdir -p "$stage/lib/systemd/system"
cp "$stage/usr/lib/aiov2-ops/ops_agent/systemd/digitalis-phone-link.service" "$stage/lib/systemd/system/aiov2-phone-link.service"
printf '%s\n' "$revision" > "$stage/usr/lib/aiov2-ops/REVISION"
git -C "$repo" show "$revision:LICENSE" > "$stage/usr/share/doc/aiov2-ops/copyright"
git -C "$repo" show "$revision:CHANGELOG.md" | gzip -n > "$stage/usr/share/doc/aiov2-ops/changelog.gz"

cat > "$stage/DEBIAN/control" <<CONTROL
Package: aiov2-ops
Version: $version
Architecture: all
Maintainer: Shane Rounce <shane@acemedia.ninja>
Depends: python3 (>= 3.11), python3-pyqt6, python3-numpy, python3-scipy, python3-rich, python3-textual
Section: utils
Priority: optional
Description: uConsole AIO operations application files
 Ships the AIO GUI, terminal app and controller source in a common layout.
 Hardware integration is configured separately.
CONTROL

# The package deliberately contains no scripts that run as root at install time.
dpkg-deb --root-owner-group --build "$stage" "$output"
