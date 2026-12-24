# Setup and troubleshooting

Use Linux with Git, uv, just and `/usr/bin/python3` at 3.13 or 3.14. For standalone use `git clone https://github.com/LumivoxAI/client-linux-py.git` outside the Lumivox workspace. Otherwise use its existing `client-linux-py` member. Choose one installation below. Neither installation needs model or device access.

## Binary installation and migration

Require `Xvf3800Session.check_capture` in Devicelab for either installation, including generic microphones. Earlier 0.2.0 builds lack it. Obtain a matching new wheel and digest or rebuild from current sources if the import fails.

Stop the old process before upgrading. Keep its `.venv`, TOML and adjacent credentials intact. Use the same configuration with the new executable; do not reset pairing.

For a trusted Linux x86_64 Devicelab 0.2.0 `cp313-abi3` wheel, install its PipeWire, WebRTC Audio Processing, SpeexDSP and libsndfile runtimes. Use WirePlumber for audio. No Rust, GStreamer or GI needed. Set `wheel` to the file path, `sha256` to the producer's expected digest and `venv` to a new absolute directory under an existing parent, not `.venv`. From the client checkout:

```sh
just wheel-install "$wheel" "$sha256" "$venv"
"$venv/bin/lumivox-client" --help
```

Standalone uses the lock except for the legacy Devicelab Git package; Core and WakeLab need Git access or cache. Workspace mode uses sibling Core and WakeLab and resolves CPU ONNX Runtime independently of the parent lock. Expect verified Devicelab 0.2.0 and all printed origins inside `venv`. Install upgrades into another new directory.

Follow Run for model setup, device permission and pairing, but use `"$venv/bin/lumivox-client" run` instead of `just start` and `"$venv/bin/lumivox-client"` instead of `just client`. Never sync the separate environment.

## Source development

Use a clean checkout, Rust (`cargo`, `rustc`), pkg-config, C/C++ toolchain and development files for the libraries above. `uv workspace dir` identifies the active lock. If it lacks native Devicelab 0.2.0+, use the binary installation, not an unlocked sync. An old system-site `.venv` must not be reused.

Run `just postclone`, then `just test tests/test_runtime.py`. `just sync` repeats the locked install and checks client and native extension imports. `just start` syncs before launch. The standalone Git lock uses CPU ONNX Runtime; a Lumivox parent workspace suppresses it, so the client selects STTlab's GPU extra for the CPU provider. Never install both distributions or sync the server environment.
