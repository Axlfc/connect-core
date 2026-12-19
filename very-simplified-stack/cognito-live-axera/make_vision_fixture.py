#!/usr/bin/env python3
"""Generate a synthetic 384x384 PNG without third-party dependencies."""
import argparse
import struct
import zlib
from pathlib import Path


def chunk(kind: bytes, data: bytes) -> bytes:
    return (struct.pack('>I', len(data)) + kind + data
            + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff))


def fixture() -> bytes:
    width = height = 384
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        for x in range(width):
            color = (255, 255, 255)
            if (x - 102) ** 2 + (y - 192) ** 2 <= 66 ** 2:
                color = (234, 88, 12)
            elif 216 <= x < 348 and 126 <= y < 258:
                color = (147, 51, 234)
            raw.extend(color)
    return (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw))
            + chunk(b'IEND', b''))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path('vision-fixture.png'))
    args = parser.parse_args()
    with args.output.open('xb') as file:
        file.write(fixture())
    print(args.output)


if __name__ == '__main__':
    main()
