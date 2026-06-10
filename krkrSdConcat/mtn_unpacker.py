from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image


UINT_SIZES = {0x0D: 1, 0x0E: 2, 0x0F: 3, 0x10: 4}
INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def decode_psb_text(raw: bytes) -> str:
    for encoding, errors in (
        ("utf-8", "strict"),
        ("utf-8", "surrogatepass"),
        ("cp932", "strict"),
        ("cp932", "replace"),
    ):
        try:
            text = raw.decode(encoding, errors=errors)
        except UnicodeDecodeError:
            continue
        if errors == "surrogatepass":
            try:
                text = text.encode("utf-16", "surrogatepass").decode("utf-16")
            except UnicodeError:
                pass
        return text
    return raw.decode("utf-8", errors="replace")


@dataclass(frozen=True)
class PsbHeader:
    version: int
    name_offset: int
    string_offset: int
    string_data_offset: int
    chunk_offsets_offset: int
    chunk_lengths_offset: int
    chunk_data_offset: int
    entry_offset: int


class PsbReader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.header = self._read_header()
        self.names, name_end = self._read_btree(self.header.name_offset)
        if name_end != self.header.entry_offset:
            raise ValueError(f"name table ended at 0x{name_end:x}, expected entry 0x{self.header.entry_offset:x}")
        self.strings = self._read_string_table()
        self.chunk_offsets = self._read_uint_array(self.header.chunk_offsets_offset)[0]
        self.chunk_lengths = self._read_uint_array(self.header.chunk_lengths_offset)[0]

    def _read_header(self) -> PsbHeader:
        if self.data[:4] != b"PSB\0":
            raise ValueError("not a PSB/MTN file")
        version = int.from_bytes(self.data[4:8], "little")
        return PsbHeader(
            version=version,
            name_offset=int.from_bytes(self.data[12:16], "little"),
            string_offset=int.from_bytes(self.data[16:20], "little"),
            string_data_offset=int.from_bytes(self.data[20:24], "little"),
            chunk_offsets_offset=int.from_bytes(self.data[24:28], "little"),
            chunk_lengths_offset=int.from_bytes(self.data[28:32], "little"),
            chunk_data_offset=int.from_bytes(self.data[32:36], "little"),
            entry_offset=int.from_bytes(self.data[36:40], "little"),
        )

    def _read_fixed_uint(self, pos: int, tag: int) -> tuple[int, int]:
        size = UINT_SIZES[tag]
        raw = self.data[pos : pos + size] + b"\0" * (4 - size)
        return int.from_bytes(raw, "little"), pos + size

    def _read_uint_array(self, pos: int) -> tuple[list[int], int]:
        length_type = self.data[pos]
        pos += 1
        if length_type not in UINT_SIZES:
            raise ValueError(f"bad uint array length type 0x{length_type:02x} at 0x{pos - 1:x}")
        length, pos = self._read_fixed_uint(pos, length_type)
        element_type = self.data[pos]
        pos += 1
        if element_type not in UINT_SIZES:
            raise ValueError(f"bad uint array element type 0x{element_type:02x} at 0x{pos - 1:x}")
        size = UINT_SIZES[element_type]
        values = []
        for _ in range(length):
            raw = self.data[pos : pos + size] + b"\0" * (4 - size)
            values.append(int.from_bytes(raw, "little"))
            pos += size
        return values, pos

    def _read_btree(self, pos: int) -> tuple[list[str], int]:
        offsets, pos = self._read_uint_array(pos)
        tree, pos = self._read_uint_array(pos)
        indexes, pos = self._read_uint_array(pos)
        names = []
        for index in indexes:
            node = tree[index]
            encoded = []
            while node != 0:
                next_node = tree[node]
                encoded.append(node - offsets[next_node])
                node = next_node
            names.append(decode_psb_text(bytes(reversed(encoded))))
        return names, pos

    def _read_string_table(self) -> list[str]:
        offsets, end = self._read_uint_array(self.header.string_offset)
        if end != self.header.string_data_offset:
            raise ValueError(f"string offsets ended at 0x{end:x}, expected data 0x{self.header.string_data_offset:x}")
        strings = []
        for offset in offsets:
            start = self.header.string_data_offset + offset
            end = self.data.index(0, start)
            strings.append(decode_psb_text(self.data[start:end]))
        return strings

    def chunk_bytes(self, index: int) -> bytes:
        start = self.header.chunk_data_offset + self.chunk_offsets[index]
        end = start + self.chunk_lengths[index]
        return self.data[start:end]

    def parse(self) -> Any:
        return self._parse_value(self.header.entry_offset)

    def _parse_int(self, pos: int, size: int, signed: bool = False) -> tuple[int, int]:
        raw = self.data[pos : pos + size]
        return int.from_bytes(raw, "little", signed=signed), pos + size

    def _parse_string_index(self, pos: int, size: int) -> tuple[str, int]:
        index, pos = self._parse_int(pos, size)
        return self.strings[index], pos

    def _parse_resource_ref(self, pos: int, size: int) -> tuple[str, int]:
        index, pos = self._parse_int(pos, size)
        return f"#resource#{index}", pos

    def _parse_value(self, pos: int) -> Any:
        tag = self.data[pos]
        pos += 1
        if tag == 0x01:
            return None
        if tag == 0x02:
            return False
        if tag == 0x03:
            return True
        if tag == 0x04:
            return 0
        if tag == 0x05:
            return self._parse_int(pos, 1, signed=True)[0]
        if tag == 0x06:
            return self._parse_int(pos, 2, signed=True)[0]
        if tag == 0x07:
            return self._parse_int(pos, 3, signed=True)[0]
        if tag == 0x08:
            return self._parse_int(pos, 4, signed=True)[0]
        if tag == 0x09:
            return self._parse_int(pos, 1, signed=True)[0]
        if tag == 0x0A:
            return self._parse_int(pos, 2, signed=True)[0]
        if tag == 0x0B:
            return self._parse_int(pos, 3, signed=True)[0]
        if tag == 0x0C:
            return self._parse_int(pos, 4, signed=True)[0]
        if tag == 0x15:
            return self._parse_string_index(pos, 1)[0]
        if tag == 0x16:
            return self._parse_string_index(pos, 2)[0]
        if tag == 0x17:
            return self._parse_string_index(pos, 3)[0]
        if tag == 0x18:
            return self._parse_string_index(pos, 4)[0]
        if tag == 0x19:
            return self._parse_resource_ref(pos, 1)[0]
        if tag == 0x1A:
            return self._parse_resource_ref(pos, 2)[0]
        if tag == 0x1B:
            return self._parse_resource_ref(pos, 3)[0]
        if tag == 0x1C:
            return self._parse_resource_ref(pos, 4)[0]
        if tag == 0x1D:
            return 0.0
        if tag == 0x1E:
            import struct

            return struct.unpack("<f", self.data[pos : pos + 4])[0]
        if tag == 0x1F:
            import struct

            return struct.unpack("<d", self.data[pos : pos + 8])[0]
        if tag == 0x20:
            offsets, value_base = self._read_uint_array(pos)
            return [self._parse_value(value_base + offset) for offset in offsets]
        if tag == 0x21:
            keys, pos = self._read_uint_array(pos)
            offsets, value_base = self._read_uint_array(pos)
            return {self.names[key]: self._parse_value(value_base + offset) for key, offset in zip(keys, offsets)}
        raise ValueError(f"unknown value tag 0x{tag:02x} at 0x{pos - 1:x}")


def safe_filename(name: str) -> str:
    name = INVALID_FILENAME_CHARS.sub("_", name).strip(" .")
    if not name:
        name = "_"
    stem = name.split(".")[0].upper()
    if stem in WINDOWS_RESERVED_NAMES:
        name = f"_{name}"
    return name


def src_to_filename(src: str, ext: str) -> str:
    if src.startswith("src/"):
        src = src[4:]
    return safe_filename(src.replace("/", "-").replace("|", "_")) + ext


def resource_index(pixel: Any) -> int | None:
    if not isinstance(pixel, str):
        return None
    match = re.fullmatch(r"#resource#(\d+)", pixel)
    return int(match.group(1)) if match else None


def iter_source_icons(source: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    icons = []
    for group_name, group in source.items():
        for icon_name, icon in group.get("icon", {}).items():
            icons.append((f"src/{group_name}/{icon_name}", icon))
    return icons


def decode_rl_to_png(chunk: bytes, width: int, height: int, output_path: Path) -> None:
    expected = width * height * 4
    if len(chunk) == expected:
        image = Image.frombytes("RGBA", (width, height), chunk, "raw", "BGRA")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        image.save(output_path)
        return

    out = bytearray()
    pos = 0
    while pos < len(chunk) and len(out) < expected:
        control = chunk[pos]
        pos += 1
        if control < 0x80:
            count = control + 1
            byte_count = count * 4
            out.extend(chunk[pos : pos + byte_count])
            pos += byte_count
        else:
            count = control - 0x80 + 3
            pixel = chunk[pos : pos + 4]
            pos += 4
            out.extend(pixel * count)
    if len(out) != expected:
        raise ValueError(f"RL decode produced {len(out)} bytes, expected {expected}")
    raw = bytes(out)
    image = Image.frombytes("RGBA", (width, height), raw, "raw", "BGRA")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    image.save(output_path)


def unpack_mtn(input_path: Path, output_dir: Path, resource_format: str = "raw") -> None:
    reader = PsbReader(input_path.read_bytes())
    data = reader.parse()
    output_dir.mkdir(parents=True, exist_ok=True)

    resx = {
        "PsbVersion": reader.header.version,
        "PsbType": "Motion",
        "Platform": data.get("spec"),
        "CryptKey": None,
        "ExternalTextures": False,
        "Context": {},
        "Resources": {},
    }

    for src, icon in iter_source_icons(data.get("source", {})):
        index = resource_index(icon.get("pixel"))
        if index is None:
            continue
        extension = ".png" if resource_format == "png" else ".rl"
        filename = src_to_filename(src, extension)
        resx["Resources"][str(index)] = f"{output_dir.name}/{filename}"
        chunk = reader.chunk_bytes(index)
        if resource_format == "png":
            decode_rl_to_png(chunk, int(icon["width"]), int(icon["height"]), output_dir / filename)
        else:
            (output_dir / filename).parent.mkdir(parents=True, exist_ok=True)
            (output_dir / filename).write_bytes(chunk)

    (output_dir / f"{input_path.stem}.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (output_dir / f"{input_path.stem}.resx.json").write_text(
        json.dumps(resx, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Safely unpack Emote/Kirikiri PSB .mtn files on Windows.")
    parser.add_argument("inputs", nargs="+", type=Path)
    parser.add_argument("--output-root", default=Path("SD/unpacked"), type=Path)
    parser.add_argument("--resource-format", choices=["raw", "png"], default="raw")
    args = parser.parse_args()

    for input_path in args.inputs:
        out_dir = args.output_root / input_path.stem
        unpack_mtn(input_path, out_dir, args.resource_format)
        print(f"unpacked {input_path} -> {out_dir}")


if __name__ == "__main__":
    main()
