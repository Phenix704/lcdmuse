# SPDX-License-Identifier: GPL-3.0-or-later
"""GPU 指标的两种边界：进程内读 NVML（不再 fork nvidia-smi），关机通知时暂停采样。"""
import time
from types import SimpleNamespace

from lcdmuse import metrics, tray


def test_gpu_metrics_do_not_spawn_subprocesses():
    """GPU 指标读的是驱动里的 NVML，不是子进程拉起来的 nvidia-smi。"""
    assert "subprocess" not in vars(metrics)
    assert hasattr(metrics, "_nvml_open")
    assert hasattr(metrics, "_nvidia_gpu")


def test_missing_nvml_returns_empty_without_raising(monkeypatch):
    monkeypatch.setattr(metrics, "_gpu_sampling_suspended", False)
    monkeypatch.setattr(metrics, "_nvml", False)
    monkeypatch.setattr(metrics, "_nvml_handle", None)
    monkeypatch.setattr(metrics, "_nvml_retry_at", time.monotonic() + 60)
    assert metrics._nvidia_gpu() == {}


def test_windows_session_messages_suspend_and_resume_gpu_sampling(monkeypatch):
    monkeypatch.setattr(metrics, "_gpu_sampling_suspended", False)

    def fail_open():
        raise AssertionError("暂停后不该再去初始化 / 访问 NVML")

    monkeypatch.setattr(metrics, "_nvml", None)
    monkeypatch.setattr(metrics, "_nvml_handle", None)
    monkeypatch.setattr(metrics, "_nvml_open", fail_open)

    icon = SimpleNamespace(_message_handlers={})
    tray._watch_windows_session_end(icon)
    query_end_session = icon._message_handlers[tray._WM_QUERYENDSESSION]
    end_session = icon._message_handlers[tray._WM_ENDSESSION]

    assert query_end_session(0, 0) == 1
    assert metrics._gpu_sampling_suspended is True
    assert metrics._nvidia_gpu() == {}        # 暂停期间：不碰 NVML，直接返回空

    assert end_session(0, 0) == 0             # 关机被别的程序拦下 / 取消 → 恢复
    assert metrics._gpu_sampling_suspended is False

    assert query_end_session(0, 0) == 1
    assert end_session(1, 0) == 0             # 真要结束了，保持暂停
    assert metrics._gpu_sampling_suspended is True
