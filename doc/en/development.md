# Development

[Usage](usage.md) · [Русский](../ru/development.md)

Run recipes from `client-linux-py`. Run `just postclone` once for a new environment, then `just sync` after dependency changes. `uv workspace dir` identifies the active root.

- **Lumivox workspace:** the parent manifest overrides Core, Devicelab and WakeLab Git dependencies with editable members. The parent owns `.venv` and `uv.lock`. It disables `onnxruntime`; `just sync` includes STTlab's `gpu` extra to supply the CPU provider through `onnxruntime-gpu` and preserves sibling packages. Avoid a bare `uv sync` that prunes the shared environment.
- **Standalone:** the root is this checkout. Git dependencies track `master` on GitHub, with exact commits recorded in the local `uv.lock`. WakeLab brings the CPU wheel. Never install both ONNX Runtime wheels. Refresh the standalone lock in an independent checkout outside the workspace; use `uv lock --upgrade-package lumivox-wakelab` for an intentional WakeLab update.

## Commands

| Recipe | Purpose |
| --- | --- |
| `just lock` / `just lock_check` | Update / verify the active lock |
| `just fmt` / `just fmt_check` | Format / check formatting with Ruff |
| `just lint` / `just lint_fix` | Inspect / fix lint findings |
| `just typecheck` | Strict mypy |
| `just test tests/test_runtime.py` | Check the native runtime without hardware or weights |
| `just precommit` | Check lock, format, lint, types, tests and imports |
| `just build` | Build this package's sdist and wheel in `dist/` without workspace source overrides |

Keep typed client code in `src/client_linux_py/` and focused regression tests in `tests/`. See the [agent guide](../../AGENTS.md) for task handoff and documentation rules. Update both languages and the [consumer skill](../llm/client-linux-py/SKILL.md) with changes to documented behavior.
