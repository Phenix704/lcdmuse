# SPDX-License-Identifier: GPL-3.0-or-later
"""GPU 指标的两种边界：进程内读 NVML（不再 fork nvidia-smi），关机通知时暂停采样。"""
import ctypes
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from lcdmuse import metrics, tray


def test_gpu_metrics_do_not_spawn_subprocesses():
    """GPU 指标读的是驱动里的 NVML，不是子进程拉起来的 nvidia-smi。"""
    assert "subprocess" not in vars(metrics)
    assert hasattr(metrics, "_nvml_open")
    assert hasattr(metrics, "_nvidia_gpu")


def test_missing_nvml_returns_empty_without_raising(monkeypatch):
    monkeypatch.setattr(metrics, "_gpu_sampling_suspended", False)
    monkeypatch.setattr(metrics, "_nvml", None)
    monkeypatch.setattr(metrics, "_nvml_retry_at", time.monotonic() + 60)
    assert metrics._nvidia_gpu() == {}


def test_windows_session_messages_suspend_and_resume_gpu_sampling(monkeypatch):
    monkeypatch.setattr(metrics, "_gpu_sampling_suspended", False)

    def fail_open():
        raise AssertionError("暂停后不该再去初始化 / 访问 NVML")

    monkeypatch.setattr(metrics, "_nvml", None)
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


class FakeNvml:
    def __init__(self):
        self.blocked = set()
        self.lost = set()
        self.count = 2
        self.nvmlInit_v2 = Mock(return_value=0)

    def nvmlDeviceGetCount_v2(self, count):
        count._obj.value = self.count
        return 0

    def nvmlDeviceGetHandleByIndex_v2(self, index, handle):
        if index in self.blocked:
            return 4
        handle._obj.value = index + 1
        return 0

    def nvmlDeviceGetUtilizationRates(self, handle, util):
        util._obj.gpu = handle.value * 10
        return 15 if handle.value in self.lost else 0

    def nvmlDeviceGetTemperature(self, handle, sensor, temp):
        temp._obj.value = handle.value + 40
        return 15 if handle.value in self.lost else 0

    def nvmlDeviceGetMemoryInfo_v2(self, handle, mem):
        if mem._obj.version != (2 << 24) | 40:
            return 25
        mem._obj.total = 8192
        mem._obj.reserved = 272
        mem._obj.used = 1024 * handle.value
        return 15 if handle.value in self.lost else 0


def test_first_readable_gpu_and_recovery(monkeypatch):
    lib = FakeNvml()
    monkeypatch.setattr(metrics, "_nvml", lib)
    lib.blocked.add(0)
    second = {"gpu.percent": 20.0, "gpu.temp_c": 42.0, "gpu.mem_percent": 25.0}
    assert metrics._nvidia_gpu() == second
    lib.blocked.clear()
    lib.lost.add(1)
    assert metrics._nvidia_gpu() == second
    lib.lost.add(2)
    assert metrics._nvidia_gpu() == {}
    lib.lost.clear()
    assert metrics._nvidia_gpu() == {"gpu.percent": 10.0, "gpu.temp_c": 41.0, "gpu.mem_percent": 12.5}
    lib.nvmlDeviceGetMemoryInfo_v2 = Mock(return_value=15)
    lib.nvmlDeviceGetMemoryInfo = Mock()
    assert metrics._nvidia_gpu() == {"gpu.percent": 10.0, "gpu.temp_c": 41.0}
    lib.nvmlDeviceGetMemoryInfo.assert_not_called()


@pytest.mark.parametrize("error", [None, 3, 13, 25])
def test_legacy_memory_when_v2_is_unavailable(monkeypatch, error):
    def legacy(handle, memory):
        memory._obj.total = 8192
        memory._obj.used = 2048
        return 0

    lib = FakeNvml()
    lib.nvmlDeviceGetMemoryInfo_v2 = None if error is None else Mock(return_value=error)
    lib.nvmlDeviceGetMemoryInfo = legacy
    monkeypatch.setattr(metrics, "_nvml", lib)
    assert metrics._nvidia_gpu()["gpu.mem_percent"] == 25.0


def test_init_retry_and_empty_device_list(monkeypatch):
    lib = FakeNvml()
    lib.nvmlInit_v2.side_effect = [9, 0]
    lib.count = 0
    monkeypatch.setattr(metrics, "_nvml", None)
    monkeypatch.setattr(metrics, "_nvml_retry_at", 0.0)
    monkeypatch.setattr(ctypes, "WinDLL" if metrics.os.name == "nt" else "CDLL", Mock(return_value=lib))
    assert metrics._nvidia_gpu() == {}
    assert metrics._nvidia_gpu() == {}
    lib.nvmlInit_v2.assert_called_once()
    monkeypatch.setattr(metrics, "_nvml_retry_at", 0.0)
    assert metrics._nvidia_gpu() == {}
    lib.count = 1
    assert metrics._nvidia_gpu()["gpu.mem_percent"] == 12.5
    assert lib.nvmlInit_v2.call_count == 2
