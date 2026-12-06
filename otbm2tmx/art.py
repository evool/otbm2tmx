"""Read classic Tibia 8.60 item definitions and render transparent PNGs."""

import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

from .binary import FormatError, Reader, read_tree
from .otbm import Item, Position

TILE_SIZE = 32
GROUND, GROUND_BORDER, ON_BOTTOM, ON_TOP = 0, 1, 2, 3
STACKABLE = 5
FLUID_CONTAINER, SPLASH = 10, 11
HANGABLE, HOOK_SOUTH, HOOK_EAST = 17, 18, 19
DISPLACEMENT = 24
TRANSPARENT_SPRITE = bytes(TILE_SIZE * TILE_SIZE * 4)


@dataclass(frozen=True, slots=True)
class CatalogItem:
    client_id: int
    is_ground: bool
    name: str = ""
    is_container: bool = False
    flags: int = 0
    top_order: int | None = None


def load_catalog(path: Path, expected_version: tuple[int, int]) -> dict[int, CatalogItem]:
    root = read_tree(path, b"OTBI")
    reader = root.reader(path)
    if root.kind != 0:
        raise reader.error("invalid item catalog root")
    reader.skip(4)  # root flags
    if reader.u8() != 1 or reader.u16() != 140:
        raise reader.error("missing item catalog version")
    major, minor = reader.unpack("II")
    reader.skip(132)
    reader.finish()
    if (major, minor) != expected_version:
        expected = ".".join(map(str, expected_version))
        raise reader.error(f"item catalog is {major}.{minor}; map requires {expected}")

    catalog = {}
    for node in root.children:
        reader = node.reader(path)
        if node.children:
            raise reader.error("unexpected item catalog child node")
        flags = reader.u32()
        server_id = client_id = 0
        name = ""
        top_order = None
        while reader:
            tag = reader.u8()
            if tag == 0x12:  # Length-prefixed item name.
                name = reader.string().partition("\0")[0].strip()
                continue
            size = reader.u16()
            if tag in (0x10, 0x11):
                if size != 2:
                    raise reader.error("invalid item ID field length")
                if tag == 0x10:
                    server_id = reader.u16()
                else:
                    client_id = reader.u16()
            elif tag == 0x2B:
                if size != 1:
                    raise reader.error("invalid item top order field length")
                top_order = reader.u8()
            else:
                reader.skip(size)
        if server_id == 0 or server_id in catalog:
            raise reader.error(f"missing or duplicate server ID {server_id}")
        catalog[server_id] = CatalogItem(
            client_id, is_ground=node.kind == 1, name=name, is_container=node.kind == 2,
            flags=flags, top_order=top_order,
        )
    return catalog


@dataclass(frozen=True, slots=True)
class Appearance:
    columns: int
    rows: int
    layers: int
    patterns: Position
    displacement: tuple[int, int]
    flags: frozenset[int]
    sprites: tuple[int, ...]
    frame_count: int = 1
    ground_speed: int | None = None
    elevation: int | None = None
    light: tuple[int, int] | None = None

    @property
    def size(self) -> tuple[int, int]:
        return (self.columns * TILE_SIZE, self.rows * TILE_SIZE)

    @property
    def offset(self) -> tuple[int, int]:
        # Tiled anchors an oversized tile at the bottom-left; Tibia at the bottom-right.
        dx, dy = self.displacement
        return (-(self.columns - 1) * TILE_SIZE - dx, -dy)

    def variant(self, item: Item, position: Position, hooks: set[int]) -> Position:
        nx, ny, nz = self.patterns
        props = item.properties or {}
        if STACKABLE in self.flags and (nx, ny) == (4, 2):
            count = int(props.get("count", 1))
            if count <= 4:
                return (max(0, count - 1), 0, 0)
            return (sum(count >= threshold for threshold in (10, 25, 50)), 1, 0)
        if HANGABLE in self.flags:
            if HOOK_SOUTH in hooks and nx >= 2:
                return (1, 0, 0)
            if HOOK_SOUTH not in hooks and HOOK_EAST in hooks and nx >= 3:
                return (2, 0, 0)
            return (0, 0, 0)
        if FLUID_CONTAINER in self.flags or SPLASH in self.flags:
            # Classic RME subtypes already encode the client palette in their low bits.
            count = int(props.get("count", int(SPLASH in self.flags)))
            return ((count % 4) % nx, (count // 4) % ny, 0)
        x, y, z = position
        return (x % nx, y % ny, z % nz)

    def frame(self, variant: Position, frame_index: int = 0) -> tuple[int, ...]:
        x, y, z = variant
        nx, ny, nz = self.patterns
        pieces = self.columns * self.rows * self.layers
        start = (((frame_index * nz + z) * ny + y) * nx + x) * pieces
        return self.sprites[start:start + pieces]


def load_appearances(path: Path) -> dict[int, Appearance]:
    reader = Reader(path.read_bytes(), str(path))
    signature = reader.u32()
    if signature not in (0x4C28B721, 0x4C2C7993):
        raise reader.error(f"unsupported Tibia 8.60 DAT signature 0x{signature:08x}")
    last_item, outfits, effects, missiles = reader.unpack("HHHH")
    if last_item < 100:
        raise reader.error("expected a DAT item table starting at ID 100")
    appearances = {}
    categories = (
        ("item", range(100, last_item + 1)),
        ("outfit", range(1, outfits + 1)),
        ("effect", range(1, effects + 1)),
        ("missile", range(1, missiles + 1)),
    )
    for category, ids in categories:
        for client_id in ids:
            reader.source = f"{path}, {category} {client_id}"
            flags = set()
            displacement = (0, 0)
            ground_speed = elevation = light = None
            while (tag := reader.u8()) != 255:
                flags.add(tag)
                if tag == GROUND:
                    ground_speed = reader.u16()
                elif tag == 21:
                    light = reader.unpack("HH")
                elif tag == DISPLACEMENT:
                    displacement = reader.unpack("HH")
                elif tag == 25:
                    elevation = reader.u16()
                elif tag in (8, 9, 28, 29, 32, 34):
                    reader.skip(2)
                elif tag == 33:
                    reader.skip(6)
                    reader.skip(reader.u16())
                    reader.skip(4)
                elif tag > 37:
                    raise reader.error(f"unknown DAT attribute 0x{tag:02x}")
            columns, rows = reader.unpack("BB")
            if max(columns, rows) > 1:
                reader.skip(1)  # exact size used by the client
            layers, x, y, z, frames = reader.unpack("BBBBB")
            size = columns * rows * layers * x * y * z * frames
            if size == 0:
                raise reader.error("invalid sprite dimensions, patterns or frame count")
            reader.require(size * 2)
            if category == "item":
                sprites = reader.unpack(f"{size}H")
                appearances[client_id] = Appearance(
                    columns, rows, layers, (x, y, z), displacement, frozenset(flags), sprites,
                    frame_count=frames, ground_speed=ground_speed, elevation=elevation, light=light,
                )
            else:
                reader.skip(size * 2)
    reader.finish()
    return appearances


class Sprites:
    def __init__(self, path: Path):
        self.path = path
        self.data = path.read_bytes()
        reader = Reader(self.data, str(path))
        signature = reader.u32()
        if signature != 0x4C220594:
            raise reader.error(f"unsupported Tibia 8.60 SPR signature 0x{signature:08x}")
        count = reader.u16()
        self.offsets = (0, *reader.unpack(f"{count}I"))
        self.first_data = reader.offset
        self.decoded: dict[int, bytes] = {0: TRANSPARENT_SPRITE}

    def get(self, sprite_id: int) -> bytes:
        cached = self.decoded.get(sprite_id)
        if cached is not None:
            return cached
        if sprite_id >= len(self.offsets):
            raise FormatError(f"{self.path}: sprite {sprite_id} is outside the sprite table")
        offset = self.offsets[sprite_id]
        if not offset:
            return TRANSPARENT_SPRITE
        source = f"{self.path}, sprite {sprite_id}"
        if offset < self.first_data:
            raise FormatError(f"{source}: sprite offset points into the SPR header")
        reader = Reader(self.data, source, offset)
        reader.skip(3)  # legacy color key
        runs = Reader(reader.read(reader.u16()), source)
        rgba = bytearray(TRANSPARENT_SPRITE)
        pixel = 0
        while runs:
            transparent, colored = runs.unpack("HH")
            pixel += transparent
            if pixel + colored > TILE_SIZE * TILE_SIZE:
                raise runs.error("sprite run exceeds its 32×32 canvas")
            rgb = runs.read(colored * 3)
            start = pixel * 4
            stop = start + colored * 4
            for channel in range(3):
                rgba[start + channel:stop:4] = rgb[channel::3]
            rgba[start + 3:stop:4] = b"\xff" * colored
            pixel += colored
        result = bytes(rgba)
        self.decoded[sprite_id] = result
        return result

    def composite(
        self, appearance: Appearance, variant: Position, frame_index: int = 0
    ) -> bytes:
        width, height = appearance.size
        result = bytearray(width * height * 4)
        pieces_per_layer = appearance.columns * appearance.rows
        for index, sprite_id in enumerate(appearance.frame(variant, frame_index)):
            pixels = self.get(sprite_id)
            piece_y, piece_x = divmod(index % pieces_per_layer, appearance.columns)
            x = (appearance.columns - 1 - piece_x) * TILE_SIZE
            y = (appearance.rows - 1 - piece_y) * TILE_SIZE
            for row in range(TILE_SIZE):
                for col in range(TILE_SIZE):
                    source = (row * TILE_SIZE + col) * 4
                    if pixels[source + 3]:
                        target = ((y + row) * width + x + col) * 4
                        result[target:target + 4] = pixels[source:source + 4]
        return bytes(result)


def write_png(path: Path, size: tuple[int, int], rgba: bytes):
    width, height = size
    stride = width * 4
    scanlines = b"".join(b"\0" + rgba[i:i + stride] for i in range(0, len(rgba), stride))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                     + chunk(b"IDAT", zlib.compress(scanlines)) + chunk(b"IEND", b""))
