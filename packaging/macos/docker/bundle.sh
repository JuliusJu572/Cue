#!/bin/zsh -f
# Usage: ./bundle.sh path/to/output/Cue.app
set -euo pipefail
here="${0:A:h}"
out="${1:A}"
[[ "$out" == */Cue.app && ! -e "$out" ]] || { echo "Choose an unused Cue.app destination"; exit 1; }
export DOCKER_HOST="unix://$HOME/.colima/cue/docker.sock"
unset DOCKER_CONTEXT
id="$(docker image inspect --format '{{.Id}}' cue-quark:mac-arm64)"
[[ "$id" == sha256:* ]] || exit 1
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
pkg="$tmp/Cue.app/Contents"
mkdir -p "$pkg/MacOS" "$pkg/Resources" "$tmp/AppIcon.iconset"
cp "$here/Info.plist" "$pkg/"
cp "$here/runtime.sh" "$pkg/Resources/"
chmod +x "$pkg/Resources/runtime.sh"
echo "$id" > "$pkg/Resources/image.id"
plutil -lint "$pkg/Info.plist"
# Reuse Cue's canonical native vector drawing for every scale, including Retina.
sed -n '/^import AppKit$/,/^\/\/ 1\. Foreground/{ /^\/\/ 1\. Foreground/d; /^let out/d; p; }' \
  "$here/../gen_icons.py" > "$tmp/Logo.swift"
cat >> "$tmp/Logo.swift" <<'SWIFT'
let destination = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
for points in [16, 32, 128, 256, 512] {
    for scale in [1,2] {
        let size = points * scale
        let png = renderCanvas(size:size) { ctx, length in
            let pad = length * 0.098
            let badge = CGRect(x:pad, y:pad, width:length - 2*pad, height:length - 2*pad)
            drawAnodizedBadge(ctx:ctx, rect:badge, radius:badge.width * 0.238, boostSmallStroke:points <= 32)
        }
        let suffix = scale == 1 ? "" : "@2x"
        try png.write(to:destination.appendingPathComponent("icon_\(points)x\(points)\(suffix).png"))
    }
}
SWIFT
swift "$tmp/Logo.swift" "$tmp/AppIcon.iconset"
iconutil -c icns "$tmp/AppIcon.iconset" -o "$pkg/Resources/AppIcon.icns"
swiftc -O -swift-version 5 -target arm64-apple-macos14.0 "$here/Window.swift" "$here/main.swift" -o "$pkg/MacOS/Cue"
codesign --force --sign - --options runtime --timestamp=none "$tmp/Cue.app"
codesign --verify --strict --deep "$tmp/Cue.app"
mkdir -p "${out:h}"
ditto "$tmp/Cue.app" "$out"
codesign --verify --strict --deep "$out"
