#!/usr/bin/env bash
set -euo pipefail
if [[ ${LUMIVOX_TEST_BUS:-} != private ]]; then
    exec env -i PATH="$PATH" LUMIVOX_TEST_BUS=private dbus-run-session -- bash "$0" "$@"
fi
root=$(mktemp -d)
cleanup() {
    if [[ -n ${wp:-} ]]; then kill "$wp" 2>/dev/null || :; wait "$wp" || :; fi
    if [[ -n ${pw:-} ]]; then kill "$pw" 2>/dev/null || :; wait "$pw" || :; fi
    rm -rf "$root"
}
trap cleanup EXIT
export HOME="$root" XDG_RUNTIME_DIR="$root" PIPEWIRE_RUNTIME_DIR="$root" XDG_CONFIG_HOME="$root/.config"
mkdir -p "$XDG_CONFIG_HOME/pipewire/pipewire.conf.d"
cat > "$XDG_CONFIG_HOME/pipewire/pipewire.conf.d/isolated.conf" <<'EOF'
context.objects = [
 { factory = adapter args = { factory.name = support.null-audio-sink node.name = lumivox.isolated.mic node.description = Synthetic-Microphone media.class = Audio/Source/Virtual audio.position = [ MONO ] monitor.passthrough = true } }
 { factory = adapter args = { factory.name = support.null-audio-sink node.name = lumivox.isolated.speaker node.description = Synthetic-Speaker media.class = Audio/Sink audio.position = [ FL FR ] } }
 { factory = adapter args = { factory.name = support.null-audio-sink node.name = lumivox.isolated.feed node.description = Synthetic-Feed media.class = Audio/Sink audio.position = [ MONO ] } }
]
EOF
pipewire >"$root/pw.log" 2>&1 & pw=$!
for _ in {1..100}; do pw-dump >/dev/null 2>&1 && break; sleep .05; done
wireplumber -p policy >"$root/wp.log" 2>&1 & wp=$!
for _ in {1..100}; do pw-cli ls Client 2>/dev/null | grep -q WirePlumber && break; sleep .05; done
export LUMIVOX_ISOLATED_PIPEWIRE=1
"$@"
