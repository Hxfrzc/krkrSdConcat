from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image

from sd_motion_renderer import (
    DEFAULT_FPS,
    SOURCE_TICK_RATE,
    build_source_map,
    render_frame,
    resolve_motion_ref,
    save_contact_sheet,
    save_webp,
)
from mtn_unpacker import unpack_mtn


def expand_inputs(inputs: list[Path]) -> list[Path]:
    paths: list[Path] = []
    for input_path in inputs:
        text = str(input_path)
        if any(char in text for char in "*?[]"):
            paths.extend(sorted(input_path.parent.glob(input_path.name)))
        else:
            paths.append(input_path)
    return paths


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def parse_matte_color(value: str) -> tuple[int, int, int]:
    color = value.strip()
    if color.startswith("#"):
        color = color[1:]
    if len(color) != 6:
        raise ValueError("matte color must be #RRGGBB")
    try:
        return (int(color[0:2], 16), int(color[2:4], 16), int(color[4:6], 16))
    except ValueError as exc:
        raise ValueError("matte color must be #RRGGBB") from exc


def flatten_rgba(frame: Image.Image, matte_color: tuple[int, int, int]) -> Image.Image:
    image = frame.convert("RGBA")
    background = Image.new("RGBA", image.size, (*matte_color, 255))
    background.alpha_composite(image)
    return background.convert("RGB")


def save_gif_pillow(
    frames: list[Image.Image],
    output_path: Path,
    fps: int,
    width: int | None,
    matte_color: tuple[int, int, int],
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    duration_ms = round(1000 / fps)
    gif_frames = []
    for frame in frames:
        image = flatten_rgba(frame, matte_color)
        if width and image.width != width:
            height = max(1, round(image.height * (width / image.width)))
            image = image.resize((width, height), Image.Resampling.LANCZOS)
        gif_frames.append(image)
    gif_frames[0].save(
        output_path,
        save_all=True,
        append_images=gif_frames[1:],
        duration=duration_ms,
        loop=0,
        optimize=False,
    )


def write_ffmpeg_frames(frames: list[Image.Image], frame_dir: Path, matte_color: tuple[int, int, int]) -> str:
    frame_dir.mkdir(parents=True, exist_ok=True)
    for index, frame in enumerate(frames):
        flatten_rgba(frame, matte_color).save(frame_dir / f"frame_{index:06d}.png")
    return str(frame_dir / "frame_%06d.png")


def run_ffmpeg(args: list[str]) -> None:
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def save_gif_ffmpeg(
    frames: list[Image.Image],
    output_path: Path,
    fps: int,
    width: int | None,
    matte_color: tuple[int, int, int],
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="sd_gif_") as tmp:
        temp_dir = Path(tmp)
        pattern = write_ffmpeg_frames(frames, temp_dir / "frames", matte_color)
        palette_path = temp_dir / "palette.png"
        scale_filter = f",scale={width}:-1:flags=lanczos" if width else ""
        run_ffmpeg(
            [
                "-framerate",
                str(fps),
                "-i",
                pattern,
                "-vf",
                f"fps={fps}{scale_filter},palettegen=stats_mode=diff",
                str(palette_path),
            ]
        )
        run_ffmpeg(
            [
                "-framerate",
                str(fps),
                "-i",
                pattern,
                "-i",
                str(palette_path),
                "-lavfi",
                f"fps={fps}{scale_filter}[x];[x][1:v]paletteuse=dither=sierra2_4a",
                str(output_path),
            ]
        )


def save_gif(
    frames: list[Image.Image],
    output_path: Path,
    fps: int,
    width: int | None,
    matte_color: tuple[int, int, int],
) -> None:
    if ffmpeg_available():
        try:
            save_gif_ffmpeg(frames, output_path, fps, width, matte_color)
            return
        except subprocess.CalledProcessError as exc:
            print(f"ffmpeg GIF failed for {output_path.name}; falling back to Pillow: {exc}")
    save_gif_pillow(frames, output_path, fps, width, matte_color)


def save_mp4(
    frames: list[Image.Image],
    output_path: Path,
    fps: int,
    matte_color: tuple[int, int, int],
) -> None:
    if not ffmpeg_available():
        raise RuntimeError("MP4 output requires ffmpeg in PATH")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="sd_mp4_") as tmp:
        pattern = write_ffmpeg_frames(frames, Path(tmp) / "frames", matte_color)
        run_ffmpeg(
            [
                "-framerate",
                str(fps),
                "-i",
                pattern,
                "-vf",
                "format=yuv420p",
                "-c:v",
                "libx264",
                "-preset",
                "medium",
                "-crf",
                "18",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(output_path),
            ]
        )


def save_apng(frames: list[Image.Image], output_path: Path, fps: int) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    duration_ms = round(1000 / fps)
    apng_frames = [frame.convert("RGBA") for frame in frames]
    apng_frames[0].save(
        output_path,
        save_all=True,
        append_images=apng_frames[1:],
        duration=duration_ms,
        loop=0,
        disposal=2,
    )


def save_png_frames(frames: list[Image.Image], output_dir: Path, output_name: str, compress_level: int) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    level = max(0, min(9, compress_level))
    for index, frame in enumerate(frames):
        frame.convert("RGBA").save(output_dir / f"{output_name}_frame_{index:06d}.png", compress_level=level)


def png_frame_sequence_exists(output_dir: Path, output_name: str, frame_count: int) -> bool:
    if not output_dir.is_dir():
        return False
    prefix = f"{output_name}_frame_"
    return sum(1 for path in output_dir.iterdir() if path.name.startswith(prefix) and path.suffix == ".png") >= frame_count


def parse_dynamic_formats(value: str) -> set[str]:
    formats = {part.strip().lower() for part in value.split(",") if part.strip()}
    allowed = {"png", "webp", "gif", "apng", "mp4"}
    if formats == {"all"}:
        return allowed
    unknown = formats - allowed
    if unknown:
        raise ValueError(f"unsupported dynamic format(s): {', '.join(sorted(unknown))}")
    return formats or {"png"}


def representative_frame(frames: list[Image.Image]) -> Image.Image:
    for frame in frames:
        if frame.convert("RGBA").getbbox():
            return frame
    return frames[0]


def motion_root(motion_data: dict) -> dict:
    objects = motion_data.get("object") or {}
    if not objects:
        raise ValueError("motion JSON has no object section")
    return next(iter(objects.values()))


def collect_motion_entries(
    motion_data: dict,
    target_object: str | None = None,
) -> tuple[dict[str, dict], list[tuple[str, str, dict]], set[str]]:
    objects = motion_data.get("object") or {}
    primary: dict[str, dict] = {}
    entries: list[tuple[str, str, dict]] = []
    short_counts: dict[str, int] = {}

    for object_name, object_data in objects.items():
        for motion_name, motion in (object_data.get("motion") or {}).items():
            full_key = f"{object_name}/{motion_name}"
            primary[full_key] = motion
            short_counts[motion_name] = short_counts.get(motion_name, 0) + 1

    motion_lib = dict(primary)
    for full_key, motion in primary.items():
        motion_name = full_key.split("/", 1)[1]
        if short_counts[motion_name] == 1:
            motion_lib[motion_name] = motion

    referenced: set[str] = set()

    def visit(layer: dict) -> None:
        for frame in layer.get("frameList") or []:
            content = frame.get("content")
            src = content.get("src") if isinstance(content, dict) else None
            if isinstance(src, str) and src.startswith("motion/"):
                resolved = resolve_motion_ref(src, motion_lib)
                if resolved:
                    referenced.add(resolved)
                    if "/" in resolved:
                        referenced.add(resolved.split("/")[-1])
        for child in layer.get("children") or []:
            visit(child)

    for motion in primary.values():
        for layer in motion.get("layer") or []:
            visit(layer)

    for full_key, motion in primary.items():
        object_name, motion_name = full_key.split("/", 1)
        if target_object and object_name != target_object:
            continue
        output_name = motion_name if short_counts[motion_name] == 1 else f"{object_name}_{motion_name}"
        entries.append((full_key, output_name, motion))

    return motion_lib, entries, referenced


def render_asset(
    asset_dir: Path,
    output_dir: Path,
    fps: int,
    motions_filter: set[str] | None = None,
    gif_width: int | None = 640,
    dynamic_formats: set[str] | None = None,
    matte_color: tuple[int, int, int] = (0, 0, 0),
    skip_existing: bool = False,
    png_compress_level: int = 1,
) -> int:
    dynamic_formats = dynamic_formats or {"png"}
    motion_json = load_json(asset_dir / f"{asset_dir.name}.json")
    resx_json = load_json(asset_dir / f"{asset_dir.name}.resx.json")
    source_map = build_source_map(asset_dir, motion_json, resx_json)
    target_object = asset_dir.name.upper()
    objects = motion_json.get("object") or {}
    motion_lib, motion_entries, referenced = collect_motion_entries(
        motion_json,
        target_object if target_object in objects else None,
    )
    selected_entries = [
        (motion_key, output_name, motion)
        for motion_key, output_name, motion in motion_entries
        if output_name != "mask"
        and motion_key not in referenced
        and motion_key.split("/")[-1] not in referenced
        and (motions_filter is None or output_name in motions_filter or motion_key.split("/")[-1] in motions_filter)
    ]

    image_cache: dict[Path, Image.Image] = {}
    posters: list[tuple[str, Image.Image]] = []
    rendered_count = 0
    step = SOURCE_TICK_RATE / max(1, fps)

    for motion_key, output_name, motion in selected_entries:
        layers = motion.get("layer", [])
        last_time = int(motion.get("lastTime", 120))
        frame_count = max(1, math.ceil(last_time / step))
        static_path = output_dir / "static_png" / f"{output_name}.png"
        png_frame_dir = output_dir / "frame_png"
        webp_path = output_dir / "dynamic_webp" / f"{output_name}.webp"
        gif_path = output_dir / "dynamic_gif" / f"{output_name}.gif"
        apng_path = output_dir / "dynamic_apng" / f"{output_name}.png"
        mp4_path = output_dir / "dynamic_mp4" / f"{output_name}.mp4"
        expected_paths = [static_path]
        if "png" in dynamic_formats:
            expected_paths.append(png_frame_dir)
        if "webp" in dynamic_formats:
            expected_paths.append(webp_path)
        if "apng" in dynamic_formats:
            expected_paths.append(apng_path)
        if "mp4" in dynamic_formats:
            expected_paths.append(mp4_path)
        if "gif" in dynamic_formats:
            expected_paths.append(gif_path)
        png_sequence_ready = "png" not in dynamic_formats or png_frame_sequence_exists(
            png_frame_dir, output_name, frame_count
        )
        if skip_existing and png_sequence_ready and all(path.exists() for path in expected_paths):
            print(f"skipped {asset_dir.name}/{output_name}")
            continue

        frames = [
            render_frame(
                layers,
                min(last_time - 1, frame_index * step),
                source_map,
                image_cache,
                motion_lib,
                motion_key,
            )
            for frame_index in range(frame_count)
        ]
        if not frames:
            continue

        static_path.parent.mkdir(parents=True, exist_ok=True)
        poster = representative_frame(frames)
        poster.save(static_path)
        if "png" in dynamic_formats:
            save_png_frames(frames, png_frame_dir, output_name, png_compress_level)
        if "webp" in dynamic_formats:
            save_webp(frames, webp_path, fps)
        if "apng" in dynamic_formats:
            save_apng(frames, apng_path, fps)
        if "mp4" in dynamic_formats:
            save_mp4(frames, mp4_path, fps, matte_color)
        if "gif" in dynamic_formats:
            save_gif(frames, gif_path, fps, gif_width, matte_color)
        posters.append((output_name, poster))
        rendered_count += 1
        print(f"rendered {asset_dir.name}/{output_name}")

    if posters:
        save_contact_sheet(posters, output_dir / "contact_sheet.png")
    return rendered_count


def process_mtn(
    input_path: Path,
    output_root: Path,
    fps: int,
    motions_filter: set[str] | None,
    gif_width: int | None,
    dynamic_formats: set[str],
    matte_color: tuple[int, int, int],
    skip_existing: bool,
    png_compress_level: int,
) -> None:
    unpack_dir = output_root / "unpacked" / input_path.stem
    render_dir = output_root / "SD" / input_path.stem
    unpack_mtn(input_path, unpack_dir, resource_format="png")
    count = render_asset(
        unpack_dir,
        render_dir,
        fps,
        motions_filter,
        gif_width,
        dynamic_formats,
        matte_color,
        skip_existing,
        png_compress_level,
    )
    print(f"done {input_path.name}: {count} motions")


def process_unpacked(
    asset_dir: Path,
    output_root: Path,
    fps: int,
    motions_filter: set[str] | None,
    gif_width: int | None,
    dynamic_formats: set[str],
    matte_color: tuple[int, int, int],
    skip_existing: bool,
    png_compress_level: int,
) -> None:
    motion_json = asset_dir / f"{asset_dir.name}.json"
    resx_json = asset_dir / f"{asset_dir.name}.resx.json"
    if not motion_json.exists() or not resx_json.exists():
        raise FileNotFoundError(
            f"{asset_dir} must contain {asset_dir.name}.json and {asset_dir.name}.resx.json"
        )
    render_dir = output_root / "SD" / asset_dir.name
    count = render_asset(
        asset_dir,
        render_dir,
        fps,
        motions_filter,
        gif_width,
        dynamic_formats,
        matte_color,
        skip_existing,
        png_compress_level,
    )
    print(f"done {asset_dir.name}: {count} motions")


def process_input(
    input_path: Path,
    output_root: Path,
    fps: int,
    motions_filter: set[str] | None,
    gif_width: int | None,
    dynamic_formats: set[str],
    matte_color: tuple[int, int, int],
    skip_existing: bool,
    png_compress_level: int,
) -> None:
    if input_path.is_dir():
        process_unpacked(
            input_path,
            output_root,
            fps,
            motions_filter,
            gif_width,
            dynamic_formats,
            matte_color,
            skip_existing,
            png_compress_level,
        )
        return
    process_mtn(
        input_path,
        output_root,
        fps,
        motions_filter,
        gif_width,
        dynamic_formats,
        matte_color,
        skip_existing,
        png_compress_level,
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Render SD outputs from MTN files or already-unpacked MTN asset directories."
    )
    parser.add_argument("inputs", nargs="+", type=Path)
    parser.add_argument("--output", dest="output_root", default=Path("SD/pipeline_output"), type=Path)
    parser.add_argument("--fps", default=DEFAULT_FPS, type=int)
    parser.add_argument("--gif-width", default=640, type=int, help="GIF output width. Use 1280 for full size, or 0 to keep source size.")
    parser.add_argument(
        "--formats",
        dest="dynamic_formats",
        default="png",
        help="Comma-separated dynamic outputs to write. Supported: png,webp,mp4,apng,gif,all. Default: png.",
    )
    parser.add_argument("--matte", default="#000000", help="Background color for MP4/GIF alpha flattening, as #RRGGBB.")
    parser.add_argument("--png-compress-level", default=1, type=int, help="PNG frame compression level, 0-9. Lower is faster. Default: 1.")
    parser.add_argument("--skip-existing", action="store_true", help="Skip motions whose requested outputs already exist.")
    parser.add_argument("--motion", action="append", help="Render only the named motion. Can be passed multiple times.")
    args = parser.parse_args()

    motions_filter = set(args.motion) if args.motion else None
    gif_width = args.gif_width if args.gif_width > 0 else None
    dynamic_formats = parse_dynamic_formats(args.dynamic_formats)
    matte_color = parse_matte_color(args.matte)
    for input_path in expand_inputs(args.inputs):
        process_input(
            input_path,
            args.output_root,
            args.fps,
            motions_filter,
            gif_width,
            dynamic_formats,
            matte_color,
            args.skip_existing,
            args.png_compress_level,
        )


if __name__ == "__main__":
    main()
