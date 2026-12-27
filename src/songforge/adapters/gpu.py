"""Windows device discovery. Backend-local ordinals must never cross API families."""

from __future__ import annotations

import ctypes as c
import os
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

Backend = Literal["dxgi", "directml", "vulkan", "cpu"]
_P = c.c_void_p
_U = c.c_uint32
_MIN_DISCRETE_VRAM_BYTES = 1024 * 1024 * 1024  # 1 GiB

_NON_DISCRETE_NAME_RE = re.compile(
    r"microsoft basic|llvmpipe|swiftshader|basic render|\bwarp\b|integrated|"
    r"intel\(r\)\s*(?:uhd|hd|iris|graphics)|uhd graphics|hd graphics|iris(?:\s+xe)?|"
    r"vega\s*(?:3|6|7|8|10|11)\b",
    re.IGNORECASE,
)
_DISCRETE_BRAND_RE = re.compile(
    r"\b(?:rx|rtx|gtx|quadro|tesla|titan|arc|firepro|instinct|radeon\s+pro|radeon\s+vii)\b|"
    r"nvidia|geforce",
    re.IGNORECASE,
)
_GENERIC_RADEON_IGPU_RE = re.compile(r"amd\s+radeon(?:\(tm\))?\s+graphics\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Device:
    backend: Backend
    index: int | None
    name: str
    identifier: str = ""
    dedicated_bytes: int | None = None
    reason: str = ""
    is_discrete: bool | None = None

    def ort_providers(self) -> list:
        if self.backend == "cpu":
            return ["CPUExecutionProvider"]
        if self.backend != "directml" or self.index is None:
            raise ValueError("ONNX Runtime 需要 DirectML 或 CPU 设备")
        return [("DmlExecutionProvider", {"device_id": self.index}), "CPUExecutionProvider"]


def is_discrete_gpu(card: Device) -> bool:
    """Return whether a detected GPU adapter is a discrete card suitable for auto-selection."""
    if card.backend == "cpu":
        return False
    if card.is_discrete is not None:
        return card.is_discrete
    name = card.name.strip()
    if not name or _NON_DISCRETE_NAME_RE.search(name):
        return False
    if _GENERIC_RADEON_IGPU_RE.search(name) and not _DISCRETE_BRAND_RE.search(name):
        return False
    if card.dedicated_bytes is not None and card.dedicated_bytes < _MIN_DISCRETE_VRAM_BYTES:
        return False
    return True


def list_selectable_gpus(
    *,
    directml_devices: Iterable[Device] | None = None,
    vulkan_devices: Iterable[Device] | None = None,
) -> list[Device]:
    """Return unique detected GPU adapters (discrete first) for UI hardware selection."""
    dml = enumerate_devices("directml") if directml_devices is None else list(directml_devices)
    vk = enumerate_devices("vulkan") if vulkan_devices is None else list(vulkan_devices)
    seen: dict[str, Device] = {}
    for card in (*dml, *vk):
        if card.backend == "cpu" or not card.name.strip():
            continue
        key = card.name.strip().casefold()
        existing = seen.get(key)
        if existing is None:
            seen[key] = card
        elif (card.dedicated_bytes or 0) > (existing.dedicated_bytes or 0):
            seen[key] = card
    return sorted(
        seen.values(),
        key=lambda c: (not is_discrete_gpu(c), -(c.dedicated_bytes or 0), c.name.casefold()),
    )


def _best_device(cards: list[Device]) -> Device:
    return max(cards, key=lambda card: (card.dedicated_bytes or 0, -(card.index or 0)))


def select_device(
    backend: Backend,
    *,
    preferred: str = "",
    force_cpu: bool = False,
    devices: Iterable[Device] | None = None,
) -> Device:
    """Select an explicit adapter or auto-pick the best discrete GPU; fail closed to CPU."""
    if force_cpu or backend == "cpu":
        return Device("cpu", None, "CPU", reason="已选择仅使用 CPU")
    choices = [
        card
        for card in (enumerate_devices(backend) if devices is None else devices)
        if card.backend == backend
    ]
    wanted = preferred.strip()
    if wanted:
        key = wanted.casefold()
        exact = [
            card for card in choices
            if key in (card.name.strip().casefold(), card.identifier.casefold())
        ]
        matches = exact or [card for card in choices if key in card.name.casefold()]
        # The same adapter name can occur more than once in DXGI and Vulkan.
        if len({card.name.strip().casefold() for card in matches}) == 1:
            return _best_device(matches)
        if matches:
            return Device("cpu", None, "CPU", reason=f"{backend} 中有多张显卡匹配 {wanted}")
        return Device("cpu", None, "CPU", reason=f"未在 {backend} 中找到指定显卡 {wanted}")

    discrete = [card for card in choices if is_discrete_gpu(card)]
    if discrete:
        return _best_device(discrete)
    return Device("cpu", None, "CPU", reason=f"未检测到可用独立显卡（{backend}），已使用 CPU")


def enumerate_devices(backend: Backend) -> list[Device]:
    """Return hardware in native enumeration order, preserving duplicates and gaps."""
    if backend == "cpu":
        return [Device("cpu", None, "CPU")]
    if backend not in ("dxgi", "directml", "vulkan"):
        raise ValueError(backend)
    if os.name != "nt":
        return []
    try:
        return _vulkan() if backend == "vulkan" else _dxgi(backend)
    except (OSError, AttributeError):
        return []


class _AdapterDesc1(c.Structure):
    _fields_ = [
        ("name", c.c_wchar * 128),
        ("ids", _U * 4),
        ("dedicated", c.c_size_t),
        ("system", c.c_size_t),
        ("shared", c.c_size_t),
        ("luid", _U * 2),
        ("flags", _U),
    ]


def _guid(value: str):
    return c.create_string_buffer(uuid.UUID(value).bytes_le)


def _com(obj, slot, types=(), *args):
    entry = c.cast(obj, c.POINTER(c.POINTER(_P))).contents[slot]
    return c.WINFUNCTYPE(c.c_int32, _P, *types)(entry)(obj, *args)


def _supports_dml(adapter):
    dx, ml = c.WinDLL("d3d12"), c.WinDLL("DirectML")
    device, dml = _P(), _P()
    try:
        iid = _guid("189819f1-1db6-4b57-be54-1821339b85f7")
        if dx.D3D12CreateDevice(adapter, 0xB000, iid, c.byref(device)):
            return False
        unknown = _guid("00000000-0000-0000-c000-000000000046")
        return ml.DMLCreateDevice(device, 0, unknown, c.byref(dml)) == 0
    finally:
        for obj in (dml, device):
            if obj:
                _com(obj, 2)  # IUnknown::Release


def _dxgi(backend: Backend) -> list[Device]:
    factory = _P()
    dll = c.WinDLL("dxgi")
    iid = _guid("770aae78-f26f-4dba-a829-253c83d1b387")
    if dll.CreateDXGIFactory1(iid, c.byref(factory)):
        return []
    cards = []
    try:
        i = 0
        while True:
            adapter = _P()
            if _com(factory, 12, (_U, _P), i, c.byref(adapter)):  # EnumAdapters1
                break
            try:
                desc = _AdapterDesc1()
                if _com(adapter, 10, (_P,), c.byref(desc)) or desc.flags & 2:
                    continue  # GetDesc1 failed or software rasterizer
                if backend == "directml" and not _supports_dml(adapter):
                    continue
                luid = f"{desc.luid[1]:08x}:{desc.luid[0]:08x}"
                cards.append(Device(backend, i, desc.name, luid, desc.dedicated))
            finally:
                i += 1
                _com(adapter, 2)
    finally:
        _com(factory, 2)
    return cards


class _InstanceInfo(c.Structure):
    _fields_ = [
        ("sType", _U),
        ("next", _P),
        ("flags", _U),
        ("app", _P),
        ("layers", _U),
        ("layer_names", _P),
        ("extensions", _U),
        ("extension_names", _P),
    ]


def _vulkan() -> list[Device]:
    vk = c.WinDLL("vulkan-1")
    instance, count = _P(), _U()
    if vk.vkCreateInstance(c.byref(_InstanceInfo(sType=1)), None, c.byref(instance)):
        return []
    try:
        enum = vk.vkEnumeratePhysicalDevices
        if enum(instance, c.byref(count), None):
            return []
        handles = (_P * count.value)()
        if enum(instance, c.byref(count), handles):
            return []
        cards = []
        for i, handle in enumerate(handles[: count.value]):
            # VkPhysicalDeviceProperties: five uint32 (api, driver, vendor, device, type), name[256]
            props = (c.c_uint64 * 512)()
            vk.vkGetPhysicalDeviceProperties(_P(handle), c.byref(props))
            raw = bytes(props)
            name = raw[20:276].split(b"\0", 1)[0].decode("utf8", "replace")
            vendor, chip, dev_type = (
                int.from_bytes(raw[j : j + 4], "little") for j in (8, 12, 16)
            )
            cards.append(
                Device(
                    "vulkan",
                    i,
                    name,
                    f"{vendor:04x}:{chip:04x}",
                    is_discrete=(dev_type == 2),
                )
            )
        return cards
    finally:
        vk.vkDestroyInstance(instance, None)
