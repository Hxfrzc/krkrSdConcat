from __future__ import annotations

import argparse
from pathlib import Path


PIPE = ord("|")
UNDERSCORE = ord("_")


def read_u32(data: bytes | bytearray, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 4], "little")


def patch_range(data: bytearray, start: int, end: int) -> int:
    count = 0
    for i in range(start, end):
        if data[i] == PIPE:
            data[i] = UNDERSCORE
            count += 1
    return count


def patch_mtn(input_path: Path, output_path: Path) -> int:
    data = bytearray(input_path.read_bytes())
    if data[:4] != b"PSB\0":
        raise ValueError(f"{input_path} is not a raw PSB/MTN file")

    string_data_offset = read_u32(data, 20)
    chunk_offsets_offset = read_u32(data, 24)

    # Resource paths live in UTF-8 string data. Do not patch the PSB name btree:
    # it is a compressed trie, so byte-level edits corrupt its indexes.
    # Entry data and image chunks are deliberately left untouched.
    changed = 0
    changed += patch_range(data, string_data_offset, chunk_offsets_offset)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(data)
    return changed


def main() -> None:
    parser = argparse.ArgumentParser(description="Copy MTN files and replace Windows-invalid | in PSB text tables.")
    parser.add_argument("inputs", nargs="+", type=Path)
    parser.add_argument("--output-root", default=Path("SD/mtn_path_fixed"), type=Path)
    args = parser.parse_args()

    input_paths: list[Path] = []
    for pattern in args.inputs:
        if any(char in str(pattern) for char in "*?[]"):
            matches = sorted(pattern.parent.glob(pattern.name))
            input_paths.extend(matches)
        else:
            input_paths.append(pattern)

    for input_path in input_paths:
        output_path = args.output_root / input_path.name
        changed = patch_mtn(input_path, output_path)
        print(f"patched {input_path} -> {output_path} ({changed} pipe characters replaced)")


if __name__ == "__main__":
    main()
