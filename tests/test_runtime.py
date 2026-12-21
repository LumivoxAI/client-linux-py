from importlib.metadata import distributions

import onnxruntime
from lumivox_wakelab import WakeStreamProcessor
from lumivox_devicelab import EchoCancelMicrophone, SpeakerPlaybackPipeline, MicrophoneCapturePipeline


def test_audio_api() -> None:
    assert callable(EchoCancelMicrophone.start)
    assert callable(WakeStreamProcessor.process)
    for pipeline in (MicrophoneCapturePipeline, SpeakerPlaybackPipeline):
        assert isinstance(vars(pipeline)["stream_control"], property)


def test_wakelab_cpu_runtime() -> None:
    # The CPU and GPU wheels overwrite the same native module if installed together.
    wheels = [name for name in ("onnxruntime", "onnxruntime-gpu") if any(distributions(name=name))]
    assert len(wheels) == 1, wheels
    assert "CPUExecutionProvider" in onnxruntime.get_available_providers()
