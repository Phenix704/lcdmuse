# SPDX-License-Identifier: GPL-3.0-or-later
"""数据接口：主题、桌宠、Web 面板都从这里取数。

设计原则：
- 只给**扁平的 `名字 → 数值`**字典，键名稳定（`cpu.percent` 这种），
  主题里绑的是键名，不是函数，所以主题是纯数据，可以换、可以传给别人。
- 取不到的指标宁可不出现，也不编一个数出来（前端/主题自己判断缺省）。
- 第三方可以加自己的指标：`get_hub().register("myapp", fn)`。
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from collections.abc import Callable

from lcdmuse.config import log

Provider = Callable[[], dict[str, Any]]

#: 指标说明：名字 → (说明, 单位)。主题/文档/接口都用这张表当权威清单。
CATALOG: dict[str, tuple[str, str]] = {
    "time.now": ("时间 HH:MM", ""),
    "time.seconds": ("当日秒数（画时钟指针用）", "s"),
    "date.today": ("日期 YYYY-MM-DD", ""),
    "date.weekday": ("星期几（1=周一）", ""),
    "uptime.hours": ("开机时长", "h"),
    "cpu.percent": ("CPU 总占用", "%"),
    "cpu.freq_mhz": ("CPU 当前频率", "MHz"),
    "cpu.temp_c": ("CPU 温度（能拿到才有）", "°C"),
    "mem.percent": ("内存占用", "%"),
    "mem.used_mb": ("内存已用", "MB"),
    "mem.total_mb": ("内存总量", "MB"),
    "swap.percent": ("交换区占用", "%"),
    "disk.percent": ("系统盘占用", "%"),
    "disk.free_gb": ("系统盘剩余", "GB"),
    "net.rx_kbps": ("下行速率", "KB/s"),
    "net.tx_kbps": ("上行速率", "KB/s"),
    "net.total_gb": ("累计流量", "GB"),
    "gpu.percent": ("NVIDIA GPU 占用（有 N 卡、驱动带 NVML 才有）", "%"),
    "gpu.temp_c": ("GPU 温度", "°C"),
    "gpu.mem_percent": ("显存占用", "%"),
}


@dataclass
class MetricsHub:
    """采集器。一个进程一个，主题/前端查到的是同一时刻的同一份数。"""

    providers: dict[str, Provider] = field(default_factory=dict)
    _last: dict[str, Any] = field(default_factory=dict)
    _stamp: float = 0.0
    _last_net: tuple[float, int, int] | None = None

    def register(self, prefix: str, provider: Provider) -> None:
        """第三方指标：返回的字典会以 `<prefix>.<key>` 合并进来。"""
        self.providers[prefix] = provider

    # ── 采样 ────────────────────────────────────────────────────────────
    def sample(self, now: float | None = None, ttl: float = 0.0, *,
               errors: dict[str, str] | None = None) -> dict[str, Any]:
        """ttl > 0 时，ttl 秒内直接返回上次结果。

        传入 errors 时强制重新采样，记录本次 psutil 调用的异常。
        psutil 采 CPU/网络一次要几十毫秒，而画面 5–10 fps 时指标根本没必要每帧重采。
        """
        now = now if now is not None else time.time()
        if errors is not None:
            errors.clear()
        elif ttl > 0 and self._last and now - self._stamp < ttl:
            return dict(self._last)
        self._stamp = now
        data: dict[str, Any] = {}
        lt = time.localtime(now)
        data["time.now"] = time.strftime("%H:%M", lt)
        data["time.seconds"] = lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec
        data["date.today"] = time.strftime("%Y-%m-%d", lt)
        data["date.weekday"] = lt.tm_wday + 1

        with _quiet("psutil", errors):
            self._system(data, now, errors)
        data.update(_nvidia_gpu())
        for prefix, provider in self.providers.items():
            try:
                for key, value in (provider() or {}).items():
                    data[f"{prefix}.{key}"] = value
            except Exception as exc:                    # 第三方指标坏了别拖垮整帧
                log.debug("指标 %s 失败: %s", prefix, exc)

        self._last = {k: v for k, v in data.items() if v is not None}
        return dict(self._last)

    def last(self) -> dict[str, Any]:
        return dict(self._last)

    # ── 系统指标 ────────────────────────────────────────────────────────
    def _system(self, data: dict[str, Any], now: float, errors: dict[str, str] | None) -> None:
        import psutil

        # 各计数器独立重试。Windows 上交换区计数器可能不可用，磁盘和网络仍可读。
        with _quiet("cpu_percent", errors):
            data["cpu.percent"] = round(psutil.cpu_percent(interval=None), 1)
        with _quiet("cpu_freq", errors):
            freq = psutil.cpu_freq()
            if freq:
                data["cpu.freq_mhz"] = int(freq.current)
        with _quiet("virtual_memory", errors):
            mem = psutil.virtual_memory()
            data["mem.percent"] = round(mem.percent, 1)
            data["mem.used_mb"] = int(mem.used / 1048576)
            data["mem.total_mb"] = int(mem.total / 1048576)
        with _quiet("swap_memory", errors):
            swap = psutil.swap_memory()
            if swap.total:
                data["swap.percent"] = round(swap.percent, 1)
        with _quiet("disk_usage", errors):
            disk = psutil.disk_usage(os.path.abspath(os.sep))
            data["disk.percent"] = round(disk.percent, 1)
            data["disk.free_gb"] = round(disk.free / 1073741824, 1)
        with _quiet("boot_time", errors):
            data["uptime.hours"] = round((now - psutil.boot_time()) / 3600, 1)

        with _quiet("net_io_counters", errors):
            net = psutil.net_io_counters()
            if net is not None:
                self._network(data, now, net.bytes_recv, net.bytes_sent)

        with _quiet("sensors_temperatures", errors):
            temps = getattr(psutil, "sensors_temperatures", lambda: {})() or {}
            for entries in temps.values():
                if entries and entries[0].current:
                    data["cpu.temp_c"] = round(float(entries[0].current), 1)
                    break

    def _network(self, data: dict[str, Any], now: float, received: int, sent: int) -> None:
        last = self._last_net
        self._last_net = (now, received, sent)
        data["net.total_gb"] = round((received + sent) / 1073741824, 2)
        if last is None:
            data["net.rx_kbps"] = data["net.tx_kbps"] = 0.0
            return
        dt = max(1e-3, now - last[0])
        data["net.rx_kbps"] = round(max(0, received - last[1]) / dt / 1024, 1)
        data["net.tx_kbps"] = round(max(0, sent - last[2]) / dt / 1024, 1)

    # ── 展示用 ──────────────────────────────────────────────────────────
    @staticmethod
    def describe() -> list[dict[str, str]]:
        return [{"name": k, "label": v[0], "unit": v[1]} for k, v in CATALOG.items()]


class _quiet:
    """将异常限制在单个采集项内，按需提供本次诊断。"""

    def __init__(self, source: str = "NVML", errors: dict[str, str] | None = None):
        self.source = source
        self.errors = errors

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if isinstance(exc, Exception):
            log.debug("系统指标 %s 采集失败: %s", self.source, exc)
            if self.errors is not None:
                self.errors[self.source] = f"{exc_type.__name__}: {exc}"
            return True
        return False


# ── NVIDIA GPU：进程内调用 NVML，不拉 nvidia-smi 子进程 ──────────────────
# 以前每帧都 fork 一次 nvidia-smi --query-gpu。关机时系统已经在拆会话，新进程加载
# DLL 失败（STATUS_DLL_INIT_FAILED）会弹「应用程序错误」框，每弹一个还会把关机拖慢
# 500ms（窗口枚举是串行的，等系统发到托盘窗口的 WM_QUERYENDSESSION 已经晚了）。
# NVML 是显卡驱动自带的动态库（nvml.dll / libnvidia-ml.so.1），同进程调用，不创建
# 任何子进程。
_NVML_TEMPERATURE_GPU = 0


class _NvmlUtilization(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


class _NvmlMemory(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


class _NvmlMemoryV2(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint), ("total", ctypes.c_ulonglong),
                ("reserved", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


# NVML_ERROR_NOT_SUPPORTED / FUNCTION_NOT_FOUND / ARGUMENT_VERSION_MISMATCH
_NVML_V2_UNSUPPORTED = (3, 13, 25)
_gpu_sampling_suspended = False
_nvml_lock = threading.Lock()
_nvml: Any = None            # 只缓存初始化成功的库，显卡句柄随采样重新获取
_nvml_retry_at = 0.0         # 初始化失败后，到这个时间再试
_NVML_RETRY_SECONDS = 60.0


def set_gpu_sampling_suspended(suspended: bool) -> None:
    """会话结束通知：关机/注销期间不再去碰 GPU 驱动。"""
    global _gpu_sampling_suspended
    _gpu_sampling_suspended = suspended


def _nvml_open() -> bool:
    """只初始化一次 NVML。驱动暂不可用时等一分钟再试。"""
    global _nvml, _nvml_retry_at
    with _nvml_lock:
        if _nvml:
            return True
        if time.monotonic() < _nvml_retry_at:
            return False
        try:
            lib = ctypes.WinDLL("nvml.dll") if os.name == "nt" else ctypes.CDLL("libnvidia-ml.so.1")
            if lib.nvmlInit_v2() != 0:
                raise OSError("nvmlInit_v2 失败")
            _nvml = lib
            return True
        except Exception as exc:
            _nvml_retry_at = time.monotonic() + _NVML_RETRY_SECONDS
            log.debug("NVML 不可用: %s", exc)
            return False


def _nvml_memory_percent(lib: Any, handle: ctypes.c_void_p) -> float | None:
    # v2 把驱动预留的显存单独列出，used 与 nvidia-smi 的口径一致。
    read_v2 = getattr(lib, "nvmlDeviceGetMemoryInfo_v2", None)
    if read_v2 is not None:
        mem = _NvmlMemoryV2()
        mem.version = ctypes.sizeof(mem) | (2 << 24)
        result = read_v2(handle, ctypes.byref(mem))
        if result == 0:
            return round(mem.used / mem.total * 100, 1) if mem.total else None
        if result not in _NVML_V2_UNSUPPORTED:
            return None
    legacy = _NvmlMemory()
    if lib.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(legacy)) == 0 and legacy.total:
        return round(legacy.used / legacy.total * 100, 1)
    return None


def _nvml_sample(lib: Any, handle: ctypes.c_void_p) -> dict[str, Any]:
    data: dict[str, Any] = {}
    with _quiet():
        util = _NvmlUtilization()
        if lib.nvmlDeviceGetUtilizationRates(handle, ctypes.byref(util)) == 0:
            data["gpu.percent"] = float(util.gpu)
    with _quiet():
        temp = ctypes.c_uint()
        if lib.nvmlDeviceGetTemperature(handle, _NVML_TEMPERATURE_GPU, ctypes.byref(temp)) == 0:
            data["gpu.temp_c"] = float(temp.value)
    with _quiet():
        percent = _nvml_memory_percent(lib, handle)
        if percent is not None:
            data["gpu.mem_percent"] = percent
    return data


def _nvidia_gpu() -> dict[str, Any]:
    """按顺序选择首张可读显卡，同一帧的指标都来自同一张卡。"""
    if _gpu_sampling_suspended or not _nvml_open():
        return {}
    count = ctypes.c_uint()
    with _quiet():
        if _nvml.nvmlDeviceGetCount_v2(ctypes.byref(count)) != 0:
            return {}
        for index in range(count.value):
            if _gpu_sampling_suspended:
                break
            with _quiet():
                handle = ctypes.c_void_p()
                if _nvml.nvmlDeviceGetHandleByIndex_v2(index, ctypes.byref(handle)) != 0:
                    continue
                data = _nvml_sample(_nvml, handle)
                if data:
                    return data
    return {}


_HUB: MetricsHub | None = None


def get_hub() -> MetricsHub:
    global _HUB
    if _HUB is None:
        _HUB = MetricsHub()
    return _HUB


def read(now: float | None = None) -> dict[str, Any]:
    """最短路径：`lcdmuse.metrics.read()` 拿一份当前数值。"""
    return get_hub().sample(now)


def format_value(value: Any, *, unit: str = "", decimals: int | None = None,
                 prefix: str = "", suffix: str = "") -> str:
    """主题里的显示格式化：数字按 decimals 取位，其余原样。"""
    if isinstance(value, bool):
        text = "开" if value else "关"
    elif isinstance(value, (int, float)):
        if decimals is None:
            decimals = 0 if abs(value) >= 100 or float(value).is_integer() else 1
        text = f"{value:.{decimals}f}"
    else:
        text = str(value)
    return f"{prefix}{text}{unit}{suffix}"
