import pytest

from songforge.adapters.gpu import Device, is_discrete_gpu, list_selectable_gpus, select_device


def test_backend_ordinals_are_not_interchangeable():
    devices = [
        Device("dxgi", 0, "Radeon RX 9070 XT"),
        Device("vulkan", 0, "Integrated"),
        Device("vulkan", 2, "AMD Radeon RX 9070 XT"),
        Device("directml", 1, "Radeon RX 9070 XT"),
    ]
    vk = select_device("vulkan", devices=devices)
    assert vk.index == 2
    with pytest.raises(ValueError):
        vk.ort_providers()
    dml = select_device("directml", devices=devices)
    assert dml.ort_providers()[0] == ("DmlExecutionProvider", {"device_id": 1})
    assert select_device("directml", devices=devices, force_cpu=True).backend == "cpu"


def test_missing_device_falls_back_without_using_integrated():
    dev = select_device("directml", devices=[Device("directml", 0, "Integrated")])
    assert dev.backend == "cpu" and dev.reason
    assert dev.ort_providers() == ["CPUExecutionProvider"]


@pytest.mark.parametrize("backend", ["directml", "vulkan"])
def test_exact_adapter_or_identifier_wins_and_ambiguous_prefix_falls_back(backend):
    xt = Device(backend, 0, "AMD Radeon RX 9070 XT", "1002:7550")
    base = Device(backend, 1, "AMD Radeon RX 9070", "1002:7551")
    cards = [xt, base]
    assert select_device(backend, preferred=" AMD RADEON RX 9070 ", devices=cards) == base
    assert select_device(backend, preferred="1002:7550", devices=cards) == xt
    assert select_device(backend, preferred="RX 9070", devices=cards).backend == "cpu"


def test_repeated_backend_entries_for_one_model_remain_selectable():
    name = "AMD Radeon RX 9070 XT"
    cards = [Device("directml", 3, name, "third"), Device("directml", 0, name, "primary")]
    assert select_device("directml", preferred=name, devices=cards).index == 0
    assert select_device("directml", preferred="third", devices=cards).index == 3


def test_auto_selects_any_vendor_discrete_gpu_and_explicit_override_works():
    devices = [
        Device("directml", 0, "Intel(R) UHD Graphics 770", dedicated_bytes=128 * 1024**2),
        Device("directml", 1, "NVIDIA GeForce RTX 4070", dedicated_bytes=12 * 1024**3),
        Device("vulkan", 0, "AMD Radeon(TM) Graphics", is_discrete=False),
        Device("vulkan", 1, "NVIDIA GeForce RTX 4070", is_discrete=True),
    ]
    assert select_device("directml", devices=devices).name == "NVIDIA GeForce RTX 4070"
    assert select_device("vulkan", devices=devices).name == "NVIDIA GeForce RTX 4070"
    assert select_device("directml", preferred="UHD Graphics", devices=devices).index == 0
    assert (
        select_device("directml", preferred="NonExistent GPU", devices=devices).backend == "cpu"
    )

    listed = list_selectable_gpus(
        directml_devices=[d for d in devices if d.backend == "directml"],
        vulkan_devices=[d for d in devices if d.backend == "vulkan"],
    )
    assert listed[0].name == "NVIDIA GeForce RTX 4070"
    assert is_discrete_gpu(listed[0]) is True
    assert is_discrete_gpu(listed[-1]) is False
