#!/usr/bin/env python3
"""Unit tests for LibreVM state management"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "usr" / "share" / "librevm"))

try:
    from librevm_state import (
        LibreVMState,
        VmConfig,
        VmStatus,
        NetworkMode,
        FirmwareType,
        OsType,
        IdentityProfile,
        HostInfo,
    )
    STATE_AVAILABLE = True
except ImportError:
    STATE_AVAILABLE = False


@unittest.skipUnless(STATE_AVAILABLE, "librevm_state not available")
class TestVmConfig(unittest.TestCase):
    def test_default_config(self):
        vm = VmConfig(id="test", name="Test")
        self.assertEqual(vm.vcpus, 2)
        self.assertEqual(vm.memory_mb, 2048)
        self.assertEqual(vm.disk_size_gb, 20)
        self.assertEqual(vm.network_mode, NetworkMode.USER_NAT)
        self.assertEqual(vm.firmware, FirmwareType.UEFI)
        self.assertEqual(vm.status, VmStatus.STOPPED)

    def test_to_dict_roundtrip(self):
        vm = VmConfig(
            id="test-123",
            name="Test VM",
            os_type=OsType.LINUX,
            vcpus=4,
            memory_mb=4096,
            disk_size_gb=50,
            network_mode=NetworkMode.ISOLATED,
            firmware=FirmwareType.BIOS,
            iso_path="/test.iso",
            identity=IdentityProfile(
                username="user",
                password="pass",
                hostname="testvm",
                authorized_keys=["key1", "key2"],
            ),
        )
        data = vm.to_dict()
        vm2 = VmConfig.from_dict(data)

        self.assertEqual(vm.id, vm2.id)
        self.assertEqual(vm.name, vm2.name)
        self.assertEqual(vm.os_type, vm2.os_type)
        self.assertEqual(vm.vcpus, vm2.vcpus)
        self.assertEqual(vm.memory_mb, vm2.memory_mb)
        self.assertEqual(vm.disk_size_gb, vm2.disk_size_gb)
        self.assertEqual(vm.network_mode, vm2.network_mode)
        self.assertEqual(vm.firmware, vm2.firmware)
        self.assertEqual(vm.iso_path, vm2.iso_path)
        self.assertEqual(vm.identity.username, vm2.identity.username)
        self.assertEqual(vm.identity.password, vm2.identity.password)
        self.assertEqual(vm.identity.hostname, vm2.identity.hostname)
        self.assertEqual(vm.identity.authorized_keys, vm2.identity.authorized_keys)

    def test_status_enum_values(self):
        self.assertEqual(VmStatus.RUNNING.value, "running")
        self.assertEqual(VmStatus.STOPPED.value, "stopped")
        self.assertEqual(VmStatus.PAUSED.value, "paused")
        self.assertEqual(VmStatus.ERROR.value, "error")

    def test_network_mode_enum_values(self):
        self.assertEqual(NetworkMode.USER_NAT.value, "user-nat")
        self.assertEqual(NetworkMode.ISOLATED.value, "isolated")

    def test_firmware_enum_values(self):
        self.assertEqual(FirmwareType.UEFI.value, "uefi")
        self.assertEqual(FirmwareType.BIOS.value, "bios")

    def test_os_type_enum_values(self):
        self.assertEqual(OsType.LINUX.value, "linux")
        self.assertEqual(OsType.WINDOWS.value, "windows")
        self.assertEqual(OsType.BSD.value, "bsd")
        self.assertEqual(OsType.OTHER.value, "other")


@unittest.skipUnless(STATE_AVAILABLE, "librevm_state not available")
class TestHostInfo(unittest.TestCase):
    def test_host_info_creation(self):
        hi = HostInfo(
            cpu_cores=8,
            total_memory_mb=16384,
            available_memory_mb=8192,
            kvm_available=True,
            kvm_accessible=True,
            qemu_binary="/usr/bin/qemu-system-x86_64",
            qemu_img_binary="/usr/bin/qemu-img",
            qemu_version="8.0.0",
            ovmf_code_paths=["/usr/share/OVMF/OVMF_CODE.fd"],
            ovmf_vars_paths=["/usr/share/OVMF/OVMF_VARS.fd"],
        )
        self.assertEqual(hi.cpu_cores, 8)
        self.assertEqual(hi.total_memory_mb, 16384)
        self.assertTrue(hi.kvm_available)
        self.assertTrue(hi.kvm_accessible)


if __name__ == "__main__":
    if not STATE_AVAILABLE:
        print("Skipping state tests: librevm_state not available")
        sys.exit(0)

    unittest.main()