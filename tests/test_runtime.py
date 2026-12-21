from importlib.metadata import distributions

import onnxruntime


def test_wakelab_cpu_runtime() -> None:
    # The CPU and GPU wheels overwrite the same native module if installed together.
    wheels = [name for name in ("onnxruntime", "onnxruntime-gpu") if any(distributions(name=name))]
    assert len(wheels) == 1, wheels
    assert "CPUExecutionProvider" in onnxruntime.get_available_providers()
