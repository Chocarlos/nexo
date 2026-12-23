from __future__ import annotations

import ctypes
import os
import string
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class PlatformVolume:
    path: Path
    label: str
    kind: str
    available: bool = True

    def to_dict(self) -> dict[str, object]:
        return {
            "path": str(self.path),
            "label": self.label,
            "kind": self.kind,
            "available": self.available,
        }


class PlatformVolumeProvider:
    """Enumerates local roots without touching network/removable media by default."""

    def list_roots(
        self,
        *,
        include_removable: bool = False,
        include_network: bool = False,
        explicit_roots: tuple[Path, ...] = (),
    ) -> tuple[PlatformVolume, ...]:
        if sys.platform == "win32":
            volumes = self._windows_volumes()
        elif sys.platform == "darwin":
            volumes = self._macos_volumes()
        else:
            volumes = self._posix_volumes()
        selected = [
            volume
            for volume in volumes
            if volume.kind == "fixed"
            or (include_removable and volume.kind == "removable")
            or (include_network and volume.kind == "network")
        ]
        known = {volume.path.resolve() for volume in selected}
        for raw_root in explicit_roots:
            root = raw_root.expanduser().resolve()
            if root not in known:
                selected.append(
                    PlatformVolume(
                        path=root,
                        label=root.name or str(root),
                        kind="explicit",
                        available=root.exists(),
                    )
                )
                known.add(root)
        return tuple(selected)

    @staticmethod
    def _windows_volumes() -> list[PlatformVolume]:
        drive_types = {2: "removable", 3: "fixed", 4: "network", 5: "optical", 6: "ramdisk"}
        volumes: list[PlatformVolume] = []
        try:
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            mask = int(kernel32.GetLogicalDrives())
            for index, letter in enumerate(string.ascii_uppercase):
                if not mask & (1 << index):
                    continue
                raw = f"{letter}:\\"
                kind = drive_types.get(int(kernel32.GetDriveTypeW(raw)), "unknown")
                volumes.append(PlatformVolume(Path(raw), f"Unidad {letter}:", kind, Path(raw).exists()))
        except (AttributeError, OSError, ValueError):
            anchor = Path.cwd().anchor or "C:\\"
            volumes.append(PlatformVolume(Path(anchor), anchor, "fixed", Path(anchor).exists()))
        return volumes

    @staticmethod
    def _macos_volumes() -> list[PlatformVolume]:
        volumes = [PlatformVolume(Path("/"), "/", "fixed", True)]
        volume_root = Path("/Volumes")
        try:
            children = sorted(volume_root.iterdir(), key=lambda item: item.name.casefold())
        except OSError:
            return volumes
        for mount in children:
            try:
                if mount.resolve() == Path("/") or not mount.is_dir():
                    continue
                volumes.append(PlatformVolume(mount, mount.name, "removable", mount.exists()))
            except OSError:
                continue
        return volumes

    @staticmethod
    def _posix_volumes() -> list[PlatformVolume]:
        volumes = [PlatformVolume(Path("/"), "/", "fixed", True)]
        mounts_file = Path("/proc/mounts")
        if not mounts_file.is_file():
            return volumes
        network_types = {"cifs", "smbfs", "nfs", "nfs4", "sshfs", "afpfs"}
        virtual_types = {
            "autofs",
            "bpf",
            "cgroup",
            "cgroup2",
            "configfs",
            "debugfs",
            "devpts",
            "devtmpfs",
            "efivarfs",
            "fusectl",
            "hugetlbfs",
            "mqueue",
            "proc",
            "pstore",
            "securityfs",
            "sysfs",
            "tmpfs",
            "tracefs",
        }
        seen = {Path("/")}
        try:
            lines = mounts_file.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return volumes
        for line in lines:
            fields = line.split()
            if len(fields) < 3:
                continue
            device = fields[0]
            mount = Path(fields[1].replace("\\040", " "))
            if mount in seen or not mount.is_absolute():
                continue
            fs_type = fields[2].casefold()
            if fs_type in network_types:
                kind = "network"
            elif str(mount).startswith(("/media/", "/run/media/", "/Volumes/")):
                kind = "removable"
            elif fs_type in virtual_types:
                continue
            elif device.startswith("/dev/") and os.path.ismount(mount):
                kind = "fixed"
            else:
                continue
            volumes.append(PlatformVolume(mount, mount.name or str(mount), kind, mount.exists()))
            seen.add(mount)
        return volumes
