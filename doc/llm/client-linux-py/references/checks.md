# Development checks

Run in the configured client checkout. `just test tests/test_runtime.py` isolates native runtime selection. `just precommit` checks the active lock, Ruff formatting and lint, strict mypy, pytest and package imports. Use `just fmt` and `just lint_fix` for mechanical fixes. A pass establishes environment readiness, not a working assistant.

After dependency edits run `just lock` and `just sync`. Check `uv workspace dir`: a parent root updates only the shared lock. Refresh the repository's own `uv.lock` in an independent copy outside the workspace. A branch reference is mutable; use `uv lock --upgrade-package lumivox-wakelab` only for an intentional WakeLab refresh. Run `just lock_check` in each context.

`just build` writes the client wheel and source archive under `dist/` without local uv source overrides. A standalone install needs access to the declared Git dependencies or a populated cache. Do not publish as part of a build.
