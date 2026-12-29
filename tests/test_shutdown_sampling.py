# SPDX-License-Identifier: GPL-3.0-or-later
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

from lcdmuse import metrics, tray


def test_windows_session_messages_suspend_and_resume_gpu_sampling(monkeypatch):
    monkeypatch.setattr(metrics, "_gpu_sampling_suspended", False)
    monkeypatch.setattr(metrics.shutil, "which", lambda executable: executable)
    process = MagicMock()
    process.communicate.return_value = ("8, 34, 200, 1000\n", None)
    launch = Mock(return_value=process)
    monkeypatch.setattr(metrics.subprocess, "Popen", launch)
    icon = SimpleNamespace(_message_handlers={})
    tray._watch_windows_session_end(icon)
    query_end_session = icon._message_handlers[tray._WM_QUERYENDSESSION]
    end_session = icon._message_handlers[tray._WM_ENDSESSION]

    expected = {"gpu.percent": 8.0, "gpu.temp_c": 34.0, "gpu.mem_percent": 20.0}
    assert metrics._nvidia_smi() == expected
    assert query_end_session(0, 0) == 1
    assert metrics._nvidia_smi() == {}
    assert launch.call_count == 1

    assert end_session(0, 0) == 0
    assert metrics._nvidia_smi() == expected
    assert query_end_session(0, 0) == 1
    assert end_session(1, 0) == 0
    assert metrics._nvidia_smi() == {}
    assert launch.call_count == 2


def test_gpu_launch_rechecks_session_after_resolving_executable(monkeypatch):
    monkeypatch.setattr(metrics, "_gpu_sampling_suspended", False)

    def resolve_during_shutdown(executable):
        metrics.set_gpu_sampling_suspended(True)
        return executable

    monkeypatch.setattr(metrics.shutil, "which", resolve_during_shutdown)
    launch = Mock()
    monkeypatch.setattr(metrics.subprocess, "Popen", launch)

    assert metrics._nvidia_smi() == {}
    launch.assert_not_called()
