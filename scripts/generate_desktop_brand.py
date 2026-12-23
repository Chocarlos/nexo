"""Generate deterministic desktop brand assets from the canonical SVG.

No platform-native image tooling is required.  The intentionally small SVG
vocabulary (rounded rectangle, lines and circles) is parsed directly so the
renderer mark, Windows ICO, macOS ICNS and Linux PNGs cannot drift into
different geometries.
"""

from __future__ import annotations

import hashlib
import json
import struct
import sys
import zlib
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

REPO_ROOT = Path(__file__).resolve().parents[1]
BRAND_DIR = REPO_ROOT / "desktop" / "assets" / "brand"
SOURCE_SVG = BRAND_DIR / "nexo-mark.svg"
GENERATED_DIR = BRAND_DIR / "generated"
DEFAULT_ICO = GENERATED_DIR / "nexo.ico"
DEFAULT_ICNS = GENERATED_DIR / "nexo.icns"
DEFAULT_PNG = GENERATED_DIR / "nexo.png"
LINUX_DIR = GENERATED_DIR / "linux"
MANIFEST = GENERATED_DIR / "manifest.json"

SVG_NS = "{http://www.w3.org/2000/svg}"
ICO_SIZES = (256, 128, 64, 48, 32, 16)
LINUX_SIZES = (512, 256, 128, 64, 48, 32, 16)
ICNS_TYPES = ((512, b"ic09"), (256, b"ic08"), (128, b"ic07"), (64, b"icp6"), (32, b"icp5"), (16, b"icp4"))


@dataclass(frozen=True)
class ColorStop:
    offset: float
    color: tuple[int, int, int]


@dataclass(frozen=True)
class BrandSpec:
    canvas: float
    rect: tuple[float, float, float, float, float]
    lines: tuple[tuple[float, float, float, float], ...]
    circles: tuple[tuple[float, float, float], ...]
    stroke_width: float
    mark_color: tuple[int, int, int]
    gradient: tuple[ColorStop, ...]


def _parse_color(value: str) -> tuple[int, int, int]:
    if len(value) != 7 or not value.startswith("#"):
        raise ValueError(f"unsupported brand color: {value!r}")
    return tuple(int(value[index : index + 2], 16) for index in (1, 3, 5))  # type: ignore[return-value]


def _number(element: ElementTree.Element, name: str) -> float:
    raw = element.get(name)
    if raw is None:
        raise ValueError(f"canonical brand element {element.get('id')!r} lacks {name!r}")
    return float(raw)


def load_brand_spec(source: Path = SOURCE_SVG) -> BrandSpec:
    root = ElementTree.fromstring(source.read_text(encoding="utf-8"))
    if root.get("viewBox") != "0 0 256 256":
        raise ValueError("canonical brand SVG must use viewBox 0 0 256 256")

    elements = {element.get("id"): element for element in root.iter() if element.get("id")}
    background = elements["brand-background"]
    mark = elements["brand-mark"]
    gradient_element = elements["brand-gradient"]
    gradient = tuple(
        ColorStop(
            float(stop.get("offset", "0").rstrip("%")) / (100 if "%" in stop.get("offset", "") else 1),
            _parse_color(stop.get("stop-color", "")),
        )
        for stop in gradient_element.findall(f"{SVG_NS}stop")
    )
    if len(gradient) < 2 or gradient[0].offset != 0 or gradient[-1].offset != 1:
        raise ValueError("canonical brand gradient must cover offsets 0 through 1")

    lines = tuple(
        (_number(line, "x1"), _number(line, "y1"), _number(line, "x2"), _number(line, "y2"))
        for line in mark.findall(f"{SVG_NS}line")
    )
    circles = tuple(
        (_number(circle, "cx"), _number(circle, "cy"), _number(circle, "r"))
        for circle in mark.findall(f"{SVG_NS}circle")
    )
    if len(lines) != 3 or len(circles) != 2:
        raise ValueError("canonical brand mark must contain the three N strokes and two graph nodes")

    return BrandSpec(
        canvas=256,
        rect=(
            _number(background, "x"),
            _number(background, "y"),
            _number(background, "width"),
            _number(background, "height"),
            _number(background, "rx"),
        ),
        lines=lines,
        circles=circles,
        stroke_width=_number(mark, "stroke-width"),
        mark_color=_parse_color(mark.get("stroke", "")),
        gradient=gradient,
    )


def _clamp(value: float) -> int:
    return max(0, min(255, int(round(value))))


def _inside_rounded_rect(x: float, y: float, rect: tuple[float, float, float, float, float]) -> bool:
    left, top, width, height, radius = rect
    right = left + width
    bottom = top + height
    if not (left <= x <= right and top <= y <= bottom):
        return False
    center_x = min(max(x, left + radius), right - radius)
    center_y = min(max(y, top + radius), bottom - radius)
    return (x - center_x) ** 2 + (y - center_y) ** 2 <= radius**2


def _distance_squared_to_segment(px: float, py: float, line: tuple[float, float, float, float]) -> float:
    ax, ay, bx, by = line
    dx = bx - ax
    dy = by - ay
    denominator = dx * dx + dy * dy
    position = 0.0 if denominator == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / denominator))
    offset_x = px - (ax + position * dx)
    offset_y = py - (ay + position * dy)
    return offset_x * offset_x + offset_y * offset_y


def _gradient_color(stops: tuple[ColorStop, ...], position: float) -> tuple[int, int, int]:
    position = max(0.0, min(1.0, position))
    for left, right in zip(stops, stops[1:]):
        if position <= right.offset:
            span = right.offset - left.offset
            amount = 0.0 if span == 0 else (position - left.offset) / span
            return tuple(_clamp(a + (b - a) * amount) for a, b in zip(left.color, right.color))  # type: ignore[return-value]
    return stops[-1].color


def render_rgba(spec: BrandSpec, size: int, *, samples: int = 3) -> bytes:
    if size <= 0:
        raise ValueError("brand raster size must be positive")
    scale = spec.canvas / size
    sample_count = samples * samples
    pixels = bytearray()
    rect_top = spec.rect[1]
    rect_height = spec.rect[3]
    half_stroke = spec.stroke_width / 2
    half_stroke_squared = half_stroke * half_stroke

    for y in range(size):
        for x in range(size):
            premultiplied_red = premultiplied_green = premultiplied_blue = alpha_sum = 0
            for sample_y in range(samples):
                for sample_x in range(samples):
                    px = (x + (sample_x + 0.5) / samples) * scale
                    py = (y + (sample_y + 0.5) / samples) * scale
                    if not _inside_rounded_rect(px, py, spec.rect):
                        continue
                    color = _gradient_color(spec.gradient, (py - rect_top) / rect_height)
                    on_mark = any(
                        _distance_squared_to_segment(px, py, line) <= half_stroke_squared for line in spec.lines
                    )
                    if not on_mark:
                        on_mark = any((px - cx) ** 2 + (py - cy) ** 2 <= radius**2 for cx, cy, radius in spec.circles)
                    if on_mark:
                        color = spec.mark_color
                    sample_alpha = 255
                    premultiplied_red += color[0] * sample_alpha
                    premultiplied_green += color[1] * sample_alpha
                    premultiplied_blue += color[2] * sample_alpha
                    alpha_sum += sample_alpha

            if alpha_sum:
                red = _clamp(premultiplied_red / alpha_sum)
                green = _clamp(premultiplied_green / alpha_sum)
                blue = _clamp(premultiplied_blue / alpha_sum)
            else:
                red = green = blue = 0
            alpha = _clamp(alpha_sum / sample_count)
            pixels.extend((red, green, blue, alpha))
    return bytes(pixels)


def _png_bytes(spec: BrandSpec, size: int) -> bytes:
    rgba = render_rgba(spec, size)
    stride = size * 4
    rows = b"".join(b"\0" + rgba[offset : offset + stride] for offset in range(0, len(rgba), stride))

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
        )

    compressor = zlib.compressobj(level=9, wbits=15, memLevel=9, strategy=zlib.Z_FIXED)
    compressed = compressor.compress(rows) + compressor.flush()
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", compressed)
        + chunk(b"IEND", b"")
    )


def _write(path: Path, payload: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


def _ico_bytes(images: tuple[tuple[int, bytes], ...]) -> bytes:
    offset = 6 + 16 * len(images)
    directory = bytearray()
    payload = bytearray()
    for size, image in images:
        directory.extend(
            struct.pack(
                "<BBBBHHII", 0 if size == 256 else size, 0 if size == 256 else size, 0, 0, 1, 32, len(image), offset
            )
        )
        payload.extend(image)
        offset += len(image)
    return struct.pack("<HHH", 0, 1, len(images)) + bytes(directory) + bytes(payload)


def _icns_bytes(images: tuple[tuple[bytes, bytes], ...]) -> bytes:
    payload = b"".join(kind + struct.pack(">I", len(image) + 8) + image for kind, image in images)
    return b"icns" + struct.pack(">I", len(payload) + 8) + payload


def build_ico(path: Path = DEFAULT_ICO, *, source: Path = SOURCE_SVG) -> Path:
    spec = load_brand_spec(source)
    return _write(path, _ico_bytes(tuple((size, _png_bytes(spec, size)) for size in ICO_SIZES)))


def generate_brand_assets(*, source: Path = SOURCE_SVG, output_dir: Path = GENERATED_DIR) -> tuple[Path, ...]:
    spec = load_brand_spec(source)
    pngs = {size: _png_bytes(spec, size) for size in sorted(set(ICO_SIZES + LINUX_SIZES), reverse=True)}
    outputs = [
        _write(output_dir / "nexo.ico", _ico_bytes(tuple((size, pngs[size]) for size in ICO_SIZES))),
        _write(output_dir / "nexo.icns", _icns_bytes(tuple((kind, pngs[size]) for size, kind in ICNS_TYPES))),
        _write(output_dir / "nexo.png", pngs[512]),
    ]
    for size in LINUX_SIZES:
        outputs.append(_write(output_dir / "linux" / f"{size}x{size}.png", pngs[size]))

    manifest_path = output_dir / "manifest.json"
    manifest = {
        "schema": 1,
        "source": "../nexo-mark.svg",
        "source_sha256": hashlib.sha256(source.read_text(encoding="utf-8").replace("\r\n", "\n").encode()).hexdigest(),
        "assets": {
            path.relative_to(output_dir).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(outputs)
        },
    }
    manifest_path.write_bytes((json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    outputs.append(manifest_path)
    return tuple(outputs)


def main(argv: list[str] | None = None) -> int:
    if argv:
        print("generate_desktop_brand.py does not accept positional arguments", file=sys.stderr)
        return 2
    outputs = generate_brand_assets()
    print(f"nexo desktop brand listo: {len(outputs)} assets desde {SOURCE_SVG}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
