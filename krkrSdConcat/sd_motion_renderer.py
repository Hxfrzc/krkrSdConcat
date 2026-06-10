from __future__ import annotations

import argparse
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image


DEFAULT_FPS = 30
SOURCE_TICK_RATE = 60
CANVAS_SIZE = (1280, 720)


@dataclass(frozen=True)
class SourceImage:
    path: Path
    origin_x: float
    origin_y: float


@dataclass(frozen=True)
class RenderTransform:
    dx: float = 0.0
    dy: float = 0.0
    sx: float = 1.0
    sy: float = 1.0
    angle: float = 0.0
    opacity: float = 255.0


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def build_source_map(asset_dir: Path, motion_data: dict[str, Any], resx_data: dict[str, Any]) -> dict[str, SourceImage]:
    resources = resx_data["Resources"]
    root_dir = asset_dir.parent
    source_map: dict[str, SourceImage] = {}

    for source_group, group_data in motion_data["source"].items():
        for name, info in group_data.get("icon", {}).items():
            match = re.fullmatch(r"#resource#(\d+)", info["pixel"])
            if not match:
                continue
            resource_path = root_dir / resources[match.group(1)]
            if not resource_path.exists():
                fallback_path = asset_dir / Path(resources[match.group(1)]).name
                if fallback_path.exists():
                    resource_path = fallback_path
            source_map[f"src/{source_group}/{name}"] = SourceImage(
                path=resource_path,
                origin_x=float(info["originX"]),
                origin_y=float(info["originY"]),
            )

    return source_map


def flatten_layers(layers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    flat: list[dict[str, Any]] = []

    def visit(layer: dict[str, Any]) -> None:
        children = layer.get("children") or []
        if children:
            for child in children:
                visit(child)
        else:
            flat.append(layer)

    for layer in layers:
        visit(layer)
    return flat


def referenced_motions(motions: dict[str, Any]) -> set[str]:
    referenced: set[str] = set()

    def visit(layer: dict[str, Any]) -> None:
        for frame in layer.get("frameList", []):
            content = frame.get("content")
            src = content.get("src") if isinstance(content, dict) else None
            if isinstance(src, str) and src.startswith("motion/"):
                referenced.add(src.split("/")[-1])
        for child in layer.get("children") or []:
            visit(child)

    for motion in motions.values():
        for layer in motion.get("layer", []):
            visit(layer)
    return referenced


def resolve_motion_ref(src: str, motions: dict[str, Any]) -> str | None:
    if not src.startswith("motion/"):
        return None
    parts = src.split("/")[1:]
    if len(parts) >= 2:
        full_name = f"{parts[-2]}/{parts[-1]}"
        if full_name in motions:
            return full_name
    short_name = parts[-1] if parts else ""
    if short_name in motions:
        return short_name
    matches = [name for name in motions if name.endswith(f"/{short_name}")]
    if len(matches) == 1:
        return matches[0]
    return None


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def numeric_value(content: dict[str, Any], key: str, default: float) -> float:
    value = content.get(key, default)
    if isinstance(value, (int, float)):
        return float(value)
    return default


def frame_content(layer: dict[str, Any], tick: float) -> dict[str, Any] | None:
    frames = [frame for frame in layer.get("frameList", []) if "content" in frame]
    frames.sort(key=lambda frame: float(frame.get("time", 0)))
    previous = None
    next_frame = None

    for frame in frames:
        frame_time = float(frame.get("time", 0))
        if frame_time <= tick:
            previous = frame
        elif next_frame is None:
            next_frame = frame
            break

    if previous is None:
        return None

    content = dict(previous["content"])
    if next_frame is None:
        return content

    start_time = float(previous.get("time", 0))
    end_time = float(next_frame.get("time", start_time))
    if end_time <= start_time:
        return content

    next_content = next_frame["content"]
    if content.get("src") != next_content.get("src"):
        return content

    amount = max(0.0, min(1.0, (tick - start_time) / (end_time - start_time)))
    coord = content.get("coord", [0.0, 0.0, 0.0])
    next_coord = next_content.get("coord", coord)
    if len(coord) >= 2 and len(next_coord) >= 2:
        content["coord"] = [
            lerp(float(coord[0]), float(next_coord[0]), amount),
            lerp(float(coord[1]), float(next_coord[1]), amount),
            lerp(float(coord[2] if len(coord) > 2 else 0.0), float(next_coord[2] if len(next_coord) > 2 else 0.0), amount),
        ]

    for key, default in (("zx", 1.0), ("zy", 1.0), ("opa", 255.0), ("angle", 0.0)):
        content[key] = lerp(numeric_value(content, key, default), numeric_value(next_content, key, default), amount)

    return content


def transform_part(image: Image.Image, source: SourceImage, content: dict[str, Any]) -> tuple[Image.Image, float, float]:
    sx = max(0.001, numeric_value(content, "zx", 1.0))
    sy = max(0.001, numeric_value(content, "zy", 1.0))
    angle = math.radians(numeric_value(content, "angle", 0.0))
    cos_a = math.cos(angle)
    sin_a = math.sin(angle)
    origin_x = source.origin_x
    origin_y = source.origin_y

    width, height = image.size
    corners = []
    for x, y in ((0, 0), (width, 0), (0, height), (width, height)):
        rel_x = (x - origin_x) * sx
        rel_y = (y - origin_y) * sy
        corners.append((cos_a * rel_x - sin_a * rel_y, sin_a * rel_x + cos_a * rel_y))

    min_x = math.floor(min(x for x, _ in corners))
    min_y = math.floor(min(y for _, y in corners))
    max_x = math.ceil(max(x for x, _ in corners))
    max_y = math.ceil(max(y for _, y in corners))
    out_size = (max(1, max_x - min_x), max(1, max_y - min_y))

    if sx == 1.0 and sy == 1.0 and angle == 0.0:
        transformed = image
    else:
        a = cos_a / sx
        b = sin_a / sx
        c = origin_x + (cos_a * min_x + sin_a * min_y) / sx
        d = -sin_a / sy
        e = cos_a / sy
        f = origin_y + (-sin_a * min_x + cos_a * min_y) / sy
        transformed = image.transform(
            out_size,
            Image.Transform.AFFINE,
            (a, b, c, d, e, f),
            resample=Image.Resampling.BICUBIC,
        )

    opacity = int(round(max(0.0, min(255.0, numeric_value(content, "opa", 255.0)))))
    if opacity < 255:
        transformed = transformed.copy()
        alpha = transformed.getchannel("A").point(lambda value: value * opacity // 255)
        transformed.putalpha(alpha)

    coord = content.get("coord", [0.0, 0.0, 0.0])
    target_x = CANVAS_SIZE[0] / 2 + float(coord[0])
    target_y = CANVAS_SIZE[1] / 2 + float(coord[1])
    return transformed, target_x + min_x, target_y + min_y


def apply_parent_transform(content: dict[str, Any], transform: RenderTransform) -> dict[str, Any]:
    adjusted = dict(content)
    coord = adjusted.get("coord", [0.0, 0.0, 0.0])
    if len(coord) < 3:
        coord = [coord[0] if coord else 0.0, coord[1] if len(coord) > 1 else 0.0, 0.0]
    adjusted["coord"] = [float(coord[0]) + transform.dx, float(coord[1]) + transform.dy, coord[2]]
    adjusted["zx"] = numeric_value(adjusted, "zx", 1.0) * transform.sx
    adjusted["zy"] = numeric_value(adjusted, "zy", 1.0) * transform.sy
    adjusted["angle"] = numeric_value(adjusted, "angle", 0.0) + transform.angle
    adjusted["opa"] = numeric_value(adjusted, "opa", 255.0) * transform.opacity / 255.0
    return adjusted


def combine_transform(parent: RenderTransform, content: dict[str, Any] | None) -> RenderTransform:
    if not content:
        return parent
    coord = content.get("coord", [0.0, 0.0, 0.0])
    dx = float(coord[0]) if len(coord) > 0 else 0.0
    dy = float(coord[1]) if len(coord) > 1 else 0.0
    return RenderTransform(
        dx=parent.dx + dx,
        dy=parent.dy + dy,
        sx=parent.sx * numeric_value(content, "zx", 1.0),
        sy=parent.sy * numeric_value(content, "zy", 1.0),
        angle=parent.angle + numeric_value(content, "angle", 0.0),
        opacity=parent.opacity * numeric_value(content, "opa", 255.0) / 255.0,
    )


def paste_rgba(canvas: Image.Image, part: Image.Image, x: float, y: float) -> None:
    ix = int(round(x))
    iy = int(round(y))
    left = max(0, ix)
    top = max(0, iy)
    right = min(canvas.width, ix + part.width)
    bottom = min(canvas.height, iy + part.height)
    if right <= left or bottom <= top:
        return
    crop = part.crop((left - ix, top - iy, right - ix, bottom - iy))
    canvas.alpha_composite(crop, (left, top))


def render_layer_tree(
    canvas: Image.Image,
    layer: dict[str, Any],
    tick: float,
    source_map: dict[str, SourceImage],
    image_cache: dict[Path, Image.Image],
    motions: dict[str, Any],
    transform: RenderTransform,
    stack: tuple[str, ...],
) -> None:
    content = frame_content(layer, tick)
    children = layer.get("children") or []
    src = content.get("src") if content else None

    if children:
        child_transform = combine_transform(transform, content) if src == "layout" else transform
        for child in children:
            render_layer_tree(canvas, child, tick, source_map, image_cache, motions, child_transform, stack)
        return

    if not content or not isinstance(src, str):
        return
    if src == "layout" or src.startswith("src/mask/"):
        return
    if src.startswith("motion/"):
        motion_key = resolve_motion_ref(src, motions)
        if motion_key and motion_key not in stack:
            motion = motions[motion_key]
            last_time = float(motion.get("lastTime", 120) or 120)
            sub_tick = tick % last_time if last_time > 0 else tick
            ref_transform = combine_transform(transform, content)
            for child in motion.get("layer", []):
                render_layer_tree(
                    canvas,
                    child,
                    sub_tick,
                    source_map,
                    image_cache,
                    motions,
                    ref_transform,
                    (*stack, motion_key),
                )
        return

    source = source_map.get(src)
    if source is None:
        return
    if source.path not in image_cache:
        image_cache[source.path] = Image.open(source.path).convert("RGBA")
    adjusted = apply_parent_transform(content, transform)
    part, x, y = transform_part(image_cache[source.path], source, adjusted)
    paste_rgba(canvas, part, x, y)


def render_frame(
    layers: list[dict[str, Any]],
    tick: float,
    source_map: dict[str, SourceImage],
    image_cache: dict[Path, Image.Image],
    motions: dict[str, Any] | None = None,
    motion_name: str | None = None,
) -> Image.Image:
    canvas = Image.new("RGBA", CANVAS_SIZE, (0, 0, 0, 0))
    if motions is not None:
        for layer in layers:
            render_layer_tree(
                canvas,
                layer,
                tick,
                source_map,
                image_cache,
                motions,
                RenderTransform(),
                (motion_name,) if motion_name else tuple(),
            )
        return canvas

    for layer in layers:
        content = frame_content(layer, tick)
        if not content:
            continue
        src = content.get("src")
        source = source_map.get(src)
        if source is None:
            continue
        if source.path not in image_cache:
            image_cache[source.path] = Image.open(source.path).convert("RGBA")
        part, x, y = transform_part(image_cache[source.path], source, content)
        paste_rgba(canvas, part, x, y)

    return canvas


def save_webp(frames: list[Image.Image], output_path: Path, fps: int) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    duration_ms = round(1000 / fps)
    frames[0].save(
        output_path,
        save_all=True,
        append_images=frames[1:],
        duration=duration_ms,
        loop=0,
        lossless=False,
        quality=95,
        method=3,
    )


def save_contact_sheet(posters: list[tuple[str, Image.Image]], output_path: Path) -> None:
    thumb_w, thumb_h = 320, 180
    cols = 4
    rows = math.ceil(len(posters) / cols)
    sheet = Image.new("RGBA", (cols * thumb_w, rows * thumb_h), (0, 0, 0, 0))
    for index, (_, poster) in enumerate(posters):
        thumb = poster.resize((thumb_w, thumb_h), Image.Resampling.LANCZOS)
        sheet.alpha_composite(thumb, ((index % cols) * thumb_w, (index // cols) * thumb_h))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output_path)


def main() -> None:
    parser = argparse.ArgumentParser(description="Compose unpacked SD motion JSON into animated WebP files.")
    parser.add_argument("--asset-dir", required=True, type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--fps", default=DEFAULT_FPS, type=int)
    parser.add_argument("--motion", action="append", help="Render only the named motion. Can be passed multiple times.")
    args = parser.parse_args()

    asset_dir = args.asset_dir
    output_dir = args.output_dir or asset_dir / "output"
    asset_name = asset_dir.name
    motion_data = load_json(asset_dir / f"{asset_name}.json")
    resx_data = load_json(asset_dir / f"{asset_name}.resx.json")
    source_map = build_source_map(asset_dir, motion_data, resx_data)
    objects = motion_data.get("object") or {}
    object_name = asset_dir.name.upper()
    motion_object = objects.get(object_name) or next(iter(objects.values()))
    motions = motion_object["motion"]
    referenced = referenced_motions(motions)
    selected = args.motion or [name for name in motions if name != "mask" and name not in referenced]
    image_cache: dict[Path, Image.Image] = {}
    posters: list[tuple[str, Image.Image]] = []

    for motion_name in selected:
        motion = motions[motion_name]
        layers = motion.get("layer", [])
        last_time = int(motion.get("lastTime", 120))
        step = SOURCE_TICK_RATE / max(1, args.fps)
        frames = [
            render_frame(
                layers,
                min(last_time - 1, frame_index * step),
                source_map,
                image_cache,
                motions,
                motion_name,
            )
            for frame_index in range(math.ceil(last_time / step))
        ]
        if not frames:
            continue

        webp_path = output_dir / "webp" / f"{motion_name}.webp"
        png_path = output_dir / "png" / f"{motion_name}.png"
        save_webp(frames, webp_path, args.fps)
        png_path.parent.mkdir(parents=True, exist_ok=True)
        frames[0].save(png_path)
        posters.append((motion_name, frames[0]))
        print(f"rendered {motion_name}: {webp_path}")

    if posters:
        save_contact_sheet(posters, output_dir / "contact_sheet.png")


if __name__ == "__main__":
    main()
