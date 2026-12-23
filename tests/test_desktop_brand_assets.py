from __future__ import annotations

import hashlib
import json
import re
import struct
import sys
import zlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_desktop_matrix  # noqa: E402
import generate_desktop_brand  # noqa: E402
import smoke_desktop_packaged  # noqa: E402


def _png_dimensions(payload: bytes) -> tuple[int, int]:
    assert payload.startswith(b"\x89PNG\r\n\x1a\n")
    assert payload[12:16] == b"IHDR"
    return struct.unpack(">II", payload[16:24])


def _png_rgba(payload: bytes) -> bytes:
    width, height = _png_dimensions(payload)
    compressed = bytearray()
    offset = 8
    while offset < len(payload):
        length = struct.unpack(">I", payload[offset : offset + 4])[0]
        kind = payload[offset + 4 : offset + 8]
        if kind == b"IDAT":
            compressed.extend(payload[offset + 8 : offset + 8 + length])
        offset += length + 12
    rows = zlib.decompress(bytes(compressed))
    stride = width * 4
    assert len(rows) == height * (stride + 1)
    assert all(rows[row * (stride + 1)] == 0 for row in range(height))
    return b"".join(rows[row * (stride + 1) + 1 : (row + 1) * (stride + 1)] for row in range(height))


def test_canonical_svg_carries_the_packaged_n_geometry() -> None:
    spec = generate_desktop_brand.load_brand_spec()

    assert spec.canvas == 256
    assert len(spec.lines) == 3
    assert len(spec.circles) == 2
    assert spec.lines[0] == (87.04, 189.44, 87.04, 64.0)
    assert spec.lines[1] == (87.04, 64.0, 168.96, 189.44)
    assert spec.lines[2] == (168.96, 64.0, 168.96, 189.44)


def test_partial_alpha_pixels_keep_straight_unpremultiplied_color() -> None:
    asset = generate_desktop_brand.LINUX_DIR / "16x16.png"
    rgba = _png_rgba(asset.read_bytes())
    pixels = [tuple(rgba[offset : offset + 4]) for offset in range(0, len(rgba), 4)]
    edge_pixels = [pixel for pixel in pixels if 0 < pixel[3] < 255]

    assert edge_pixels
    # El borde conserva el color real; solo alpha representa la cobertura. Si
    # RGB se dividiera tambien por todas las muestras, estos canales caerian a
    # tonos casi negros y producirian halo al componer el PNG.
    assert min(pixel[0] for pixel in edge_pixels) >= 34
    assert min(pixel[1] for pixel in edge_pixels) >= 108
    assert min(pixel[2] for pixel in edge_pixels) >= 232


def test_generated_brand_assets_are_byte_for_byte_reproducible() -> None:
    with TemporaryDirectory() as temp:
        generated = generate_desktop_brand.generate_brand_assets(output_dir=Path(temp))
        for candidate in generated:
            tracked = generate_desktop_brand.GENERATED_DIR / candidate.relative_to(temp)
            assert tracked.read_bytes() == candidate.read_bytes(), tracked


def test_manifest_hashes_source_and_every_generated_asset() -> None:
    manifest = json.loads(generate_desktop_brand.MANIFEST.read_text(encoding="utf-8"))

    assert manifest["schema"] == 1
    assert manifest["source"] == "../nexo-mark.svg"
    canonical_source = generate_desktop_brand.SOURCE_SVG.read_text(encoding="utf-8").replace("\r\n", "\n").encode()
    assert manifest["source_sha256"] == hashlib.sha256(canonical_source).hexdigest()
    assert set(manifest["assets"]) == {
        "linux/16x16.png",
        "linux/32x32.png",
        "linux/48x48.png",
        "linux/64x64.png",
        "linux/128x128.png",
        "linux/256x256.png",
        "linux/512x512.png",
        "nexo.icns",
        "nexo.ico",
        "nexo.png",
    }
    for relative, expected_hash in manifest["assets"].items():
        payload = (generate_desktop_brand.GENERATED_DIR / relative).read_bytes()
        assert hashlib.sha256(payload).hexdigest() == expected_hash


def test_linux_png_set_has_declared_square_dimensions() -> None:
    for size in generate_desktop_brand.LINUX_SIZES:
        payload = (generate_desktop_brand.LINUX_DIR / f"{size}x{size}.png").read_bytes()
        assert _png_dimensions(payload) == (size, size)
    assert _png_dimensions(generate_desktop_brand.DEFAULT_PNG.read_bytes()) == (512, 512)


def test_ico_contains_all_required_png_frames() -> None:
    payload = generate_desktop_brand.DEFAULT_ICO.read_bytes()
    reserved, image_type, count = struct.unpack("<HHH", payload[:6])
    assert (reserved, image_type, count) == (0, 1, len(generate_desktop_brand.ICO_SIZES))

    dimensions: list[tuple[int, int]] = []
    for index in range(count):
        entry = payload[6 + index * 16 : 22 + index * 16]
        width, height, _colors, _reserved, planes, bits, size, offset = struct.unpack("<BBBBHHII", entry)
        assert (planes, bits) == (1, 32)
        frame = payload[offset : offset + size]
        dimensions.append(_png_dimensions(frame))
        assert width in (0, dimensions[-1][0])
        assert height in (0, dimensions[-1][1])

    assert dimensions == [(size, size) for size in generate_desktop_brand.ICO_SIZES]


def test_icns_contains_platform_frames_with_matching_png_dimensions() -> None:
    payload = generate_desktop_brand.DEFAULT_ICNS.read_bytes()
    assert payload[:4] == b"icns"
    assert struct.unpack(">I", payload[4:8])[0] == len(payload)

    frames: dict[bytes, tuple[int, int]] = {}
    offset = 8
    while offset < len(payload):
        kind = payload[offset : offset + 4]
        length = struct.unpack(">I", payload[offset + 4 : offset + 8])[0]
        frames[kind] = _png_dimensions(payload[offset + 8 : offset + length])
        offset += length

    assert frames == {kind: (size, size) for size, kind in generate_desktop_brand.ICNS_TYPES}


def test_electron_builder_uses_canonical_icons_for_every_platform() -> None:
    config = (ROOT / "desktop" / "electron-builder.yml").read_text(encoding="utf-8")

    assert "buildResources: assets/brand/generated" in config
    assert "  icon: nexo.ico" in config
    assert "  installerIcon: nexo.ico" in config
    assert "  uninstallerIcon: nexo.ico" in config
    assert "  icon: nexo.icns" in config
    assert "  icon: linux" in config
    assert "identity: null" not in config
    assert "forceCodeSigning: true" in config


def test_package_exposes_deterministic_brand_generation_without_dependencies() -> None:
    package = json.loads((ROOT / "desktop" / "package.json").read_text(encoding="utf-8"))

    assert package["scripts"]["brand:generate"] == "python ../scripts/generate_desktop_brand.py"
    assert package["scripts"]["dist:dev"].endswith("--unsigned-dev")
    assert package["scripts"]["dist"].endswith("--require-signed")


def test_packaged_smoke_resolves_native_macos_and_linux_layouts() -> None:
    with TemporaryDirectory() as temp:
        release = Path(temp)
        mac = release / "mac-arm64" / "Nexo Desktop.app" / "Contents" / "MacOS" / "Nexo Desktop"
        linux = release / "linux-arm64-unpacked" / "nexo-desktop"
        mac.parent.mkdir(parents=True)
        linux.parent.mkdir(parents=True)
        mac.touch()
        linux.touch()

        with (
            mock.patch("smoke_desktop_packaged.is_windows", return_value=False),
            mock.patch("smoke_desktop_packaged.sys.platform", "darwin"),
        ):
            assert smoke_desktop_packaged._app_executable(release) == mac
        with (
            mock.patch("smoke_desktop_packaged.is_windows", return_value=False),
            mock.patch("smoke_desktop_packaged.sys.platform", "linux"),
        ):
            assert smoke_desktop_packaged._app_executable(release) == linux


def test_ci_packages_and_smokes_unsigned_qa_natively_on_each_os() -> None:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "desktop.yml").read_text(encoding="utf-8"))
    desktop = workflow["jobs"]["desktop"]
    matrix_job = workflow["jobs"]["desktop-matrix"]
    assert desktop["needs"] == "desktop-matrix"
    assert desktop["runs-on"] == "${{ matrix.os }}"
    assert desktop["strategy"]["matrix"] == "${{ fromJSON(needs.desktop-matrix.outputs.matrix) }}"
    assert matrix_job["outputs"]["matrix"] == "${{ steps.matrix.outputs.matrix }}"
    matrix_step = next(step for step in matrix_job["steps"] if step.get("id") == "matrix")
    assert 'scripts/check_desktop_matrix.py --github-matrix "$PHASE" >> "$GITHUB_OUTPUT"' in matrix_step["run"]

    targets = check_desktop_matrix.validate_matrix()
    matrix = check_desktop_matrix.github_matrix(targets)["include"]
    assert {(item["platform"], item["architecture"], item["os"]) for item in matrix} == {
        ("windows", "x64", "windows-latest"),
        ("windows", "arm64", "windows-11-arm"),
        ("macos", "arm64", "macos-latest"),
        ("linux", "x64", "ubuntu-latest"),
        ("linux", "arm64", "ubuntu-24.04-arm"),
    }
    assert desktop["env"]["CSC_IDENTITY_AUTO_DISCOVERY"] == "false"
    steps = desktop["steps"]
    package = next(step for step in steps if step.get("name") == "Build unsigned Desktop QA package")
    assert package["working-directory"] == "desktop"
    assert "npm run dist:dev" in package["run"]
    native_smoke = next(step for step in steps if step.get("name") == "Smoke packaged Desktop sidecar (Windows/macOS)")
    linux_smoke = next(step for step in steps if step.get("name") == "Smoke packaged Desktop sidecar (Linux)")
    assert native_smoke["if"] == "matrix.platform != 'linux'"
    assert "python scripts/smoke_desktop_packaged.py" in native_smoke["run"]
    assert linux_smoke["if"] == "matrix.platform == 'linux'"
    assert "xvfb-run -a python scripts/smoke_desktop_packaged.py" in linux_smoke["run"]
    assert "--no-sandbox" not in linux_smoke["run"]


def test_ci_configures_linux_suid_sandbox_helper_before_smoke() -> None:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "desktop.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["desktop"]["steps"]
    package = next(step for step in steps if step.get("name") == "Build unsigned Desktop QA package")
    sandbox = next(step for step in steps if step.get("name") == "Configure Chromium SUID sandbox helper (Linux)")
    linux_smoke = next(step for step in steps if step.get("name") == "Smoke packaged Desktop sidecar (Linux)")

    assert sandbox["if"] == "matrix.platform == 'linux'"
    assert sandbox["env"]["RELEASE_DIR"] == "${{ runner.temp }}/nexo-desktop-release-dev"
    assert '"$RELEASE_DIR"/linux*-unpacked/chrome-sandbox' in sandbox["run"]
    assert 'sudo chown root:root "$helper"' in sandbox["run"]
    assert 'sudo chmod 4755 "$helper"' in sandbox["run"]
    assert "exit 1" in sandbox["run"]
    assert "--no-sandbox" not in sandbox["run"]
    assert "apparmor_restrict_unprivileged_userns" not in yaml.safe_dump(workflow)
    assert steps.index(package) < steps.index(sandbox) < steps.index(linux_smoke)


def test_ci_desktop_installs_pytest_extra_before_brand_tests() -> None:
    workflow_path = ROOT / ".github" / "workflows" / "desktop.yml"
    workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["desktop"]["steps"]
    install = next(step for step in steps if step.get("name") == "Install Desktop Python dependencies")
    brand = next(step for step in steps if step.get("name") == "Verify canonical Desktop brand assets")

    assert install["run"] == 'python -m pip install -e ".[desktop,dev]" -c constraints-ci.txt'
    assert "python -m pytest" in brand["run"]
    assert steps.index(install) < steps.index(brand)


def test_attachment_operations_css_preserves_mobile_keyboard_access() -> None:
    css = (ROOT / "desktop" / "src" / "renderer" / "components" / "attachments.css").read_text(encoding="utf-8")
    base = re.search(r"\.attachment-operations\s*\{(?P<body>[^}]*)\}", css)
    mobile = re.search(
        r"@media \(max-width: 760px\).*?\.attachment-operations\s*\{(?P<body>[^}]*)\}",
        css,
        re.DOTALL,
    )

    assert base is not None
    assert "max-height:" in base.group("body")
    assert "overflow-y: auto" in base.group("body")
    assert "overscroll-behavior: contain" in base.group("body")
    assert "scrollbar-gutter: stable" in base.group("body")
    assert mobile is not None and "max-height:" in mobile.group("body")
    assert ".attachment-operations:focus-visible" in css


def test_failed_attachment_status_has_matching_error_style() -> None:
    # Renderer v1: el estado del adjunto es un pill cuyo tono sale de statusTone();
    # un adjunto fallido debe pintarse con el tono de error (.pill.bad -> var(--bad)).
    renderer = ROOT / "desktop" / "src" / "renderer"
    component = (renderer / "components" / "AttachmentList.tsx").read_text(encoding="utf-8")
    css = (renderer / "design" / "nexo.css").read_text(encoding="utf-8")

    assert re.search(r'status === "failed" \? "bad"', component)
    assert "attachment-status is-${attachment.extractionStatus}" in component
    assert re.search(r"\.pill\.bad\s*\{[^}]*color:\s*var\(--bad\)", css)
    assert "is-error" not in component
