"""Normalize item definitions and render classic Tibia sprites."""

import struct
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .binary import FormatError, Reader, read_tree
from .classic import ClassicProfile, STANDARD_860, STANDARD_860_PAIRS
from .otbm import Item, Position

TILE_SIZE = 32
GROUND, GROUND_BORDER, ON_BOTTOM, ON_TOP = 0, 1, 2, 3
CONTAINER, STACKABLE = 4, 5
FLUID_CONTAINER, SPLASH = 10, 11
BLOCK_SOLID, NOT_MOVEABLE, BLOCK_PROJECTILE, BLOCK_PATHFIND = 12, 13, 14, 15
HANGABLE, HOOK_SOUTH, HOOK_EAST = 17, 18, 19
DISPLACEMENT = 24
FLOOR_CHANGE, CHARGEABLE, NO_MOVE_ANIMATION, BONES, USABLE = range(256, 261)
FRAME_DURATION_MS = 500
TRANSPARENT_SPRITE = bytes(TILE_SIZE * TILE_SIZE * 4)


@dataclass(frozen=True, slots=True)
class CatalogItem:
    client_id: int
    is_ground: bool
    name: str = ""
    is_container: bool = False
    flags: int = 0
    top_order: int | None = None
    is_fluid: bool = False

    @property
    def has_subtype(self) -> bool:
        return bool(self.flags & (1 << 7)) or self.is_fluid


def load_catalog(path: Path, expected_version: tuple[int, int] | None) -> dict[int, CatalogItem]:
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
    if major not in (1, 2, 3):
        raise reader.error(f"unsupported item catalog version {major}.{minor}")
    if expected_version is not None and (major, minor) != expected_version:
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
        if node.kind == 14 and not (server_id and client_id):
            continue  # Some catalog versions contain empty deprecated entries.
        if server_id == 0 or server_id in catalog:
            raise reader.error(f"missing or duplicate server ID {server_id}")
        catalog[server_id] = CatalogItem(
            client_id, is_ground=node.kind == 1, name=name, is_container=node.kind == 2,
            flags=flags, top_order=top_order, is_fluid=node.kind in (11, 12),
        )
    return catalog


@dataclass(frozen=True, slots=True)
class SpriteGroup:
    patterns: Position
    layers: int
    sprites: tuple[int, ...]
    frame_count: int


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
    durations: tuple[int, ...] = ()
    name: str = ""
    sheet_groups: tuple[SpriteGroup, ...] = ()

    @property
    def size(self) -> tuple[int, int]:
        return (self.columns * TILE_SIZE, self.rows * TILE_SIZE)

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
        if self.sheet_groups:
            for group in self.sheet_groups:
                if frame_index < group.frame_count:
                    nx, ny, nz = group.patterns
                    x, y, z = min(x, nx - 1), min(y, ny - 1), min(z, nz - 1)
                    start = (((frame_index * nz + z) * ny + y) * nx + x) * group.layers
                    return group.sprites[start:start + group.layers]
                frame_index -= group.frame_count
            raise IndexError("appearance frame out of range")
        nx, ny, nz = self.patterns
        pieces = self.columns * self.rows * self.layers
        start = (((frame_index * nz + z) * ny + y) * nx + x) * pieces
        return self.sprites[start:start + pieces]

    def frame_duration(self, index: int) -> int:
        return self.durations[index] if self.durations else FRAME_DURATION_MS


class FrameRenderer(Protocol):
    def composite(
        self, appearance: Appearance, variant: Position, frame_index: int = 0,
    ) -> bytes: ...


def direct_catalog(appearances: dict[int, Appearance]) -> dict[int, CatalogItem]:
    result = {}
    for client_id, appearance in appearances.items():
        flags = appearance.flags
        item_flags = (
            (BLOCK_SOLID in flags) << 0 | (BLOCK_PROJECTILE in flags) << 1
            | (BLOCK_PATHFIND in flags) << 2 | (NOT_MOVEABLE not in flags) << 6
            | (STACKABLE in flags) << 7
        )
        result[client_id] = CatalogItem(
            client_id, GROUND in flags, appearance.name, CONTAINER in flags, item_flags,
            is_fluid=FLUID_CONTAINER in flags or SPLASH in flags,
        )
    return result


# The 8.60 attribute numbers are the canonical flags used by the renderer.
EARLY_FLAGS = {
    0: GROUND, 16: 21, 17: FLOOR_CHANGE, 18: 30, 19: 25, 20: DISPLACEMENT,
    22: 28, 23: 20, 24: 26,
}
EARLY_710_TAIL = {25: 27, 26: 29}
EARLY_740_TAIL = {25: HANGABLE, 26: HOOK_SOUTH, 27: HOOK_EAST, 28: 27, 29: 29}


def dat_flag(raw: int, version: int, reader: Reader) -> int:
    if version < 755:
        if 1 <= raw <= 15:
            return {5: 7, 6: 6}.get(raw, raw + 1)
        tail = EARLY_710_TAIL if version < 740 else EARLY_740_TAIL
        tag = EARLY_FLAGS.get(raw, tail.get(raw))
        if tag is not None:
            return tag
    elif version < 780:
        if raw <= 30:
            return FLOOR_CHANGE if raw == 23 else raw
    elif version < 860:
        if raw <= 32:
            if raw == 8:
                return CHARGEABLE
            return FLOOR_CHANGE if raw == 24 else raw - (raw > 8)
    elif version < 1010:
        if raw <= 37:
            return raw
    else:
        if raw == 0xFE:
            return USABLE
        if raw == 39:
            return BONES
        if raw <= 38:
            return NO_MOVE_ANIMATION if raw == 16 else raw - (raw > 16)
    raise reader.error(f"unknown DAT attribute 0x{raw:02x} for client {version}")


def load_appearances(path: Path, profile: ClassicProfile | None = None) -> dict[int, Appearance]:
    reader = Reader(path.read_bytes(), str(path))
    signature = reader.u32()
    if profile is None and not any(dat == signature for dat, _ in STANDARD_860_PAIRS):
        raise reader.error(f"unsupported Tibia 8.60 DAT signature 0x{signature:08x}")
    profile = profile or STANDARD_860
    sprite_size = struct.calcsize("<" + profile.sprite_id)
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
            while (raw := reader.u8()) != 255:
                tag = dat_flag(raw, profile.version, reader)
                flags.add(tag)
                if tag == GROUND:
                    ground_speed = reader.u16()
                elif tag == 21:
                    light = reader.unpack("HH")
                elif tag == DISPLACEMENT:
                    if profile.version < 755:
                        displacement = (8, 8)
                    else:
                        displacement = reader.unpack("HH" if profile.version == 860 else "hh")
                elif tag == 25:
                    elevation = reader.u16()
                elif tag in (8, 9, 28, 29, 32, 34):
                    reader.skip(2)
                elif tag == 33:
                    reader.skip(6)
                    reader.skip(reader.u16())
                    reader.skip(4)
                elif tag == BONES:
                    reader.skip(16)
            grouped = profile.frame_groups and category == "outfit"
            group_count = reader.u8() if grouped else 1
            if group_count == 0:
                raise reader.error("empty DAT frame groups")
            for _ in range(group_count):
                if grouped:
                    reader.skip(1)  # outfit group type
                columns, rows = reader.unpack("BB")
                if max(columns, rows) > 1:
                    reader.skip(1)  # exact size used by the client
                layers, x, y = reader.unpack("BBB")
                z = reader.u8() if profile.pattern_z else 1
                frames = reader.u8()
                size = columns * rows * layers * x * y * z * frames
                if size == 0:
                    raise reader.error("invalid sprite dimensions, patterns or frame count")
                durations = ()
                if profile.frame_durations and frames > 1:
                    reader.skip(6)  # mode, loop count, start phase
                    durations = tuple(max(1, minimum) for minimum in
                                      reader.unpack(f"{frames * 2}I")[::2])
                if category == "item":
                    sprites = reader.unpack(f"{size}{profile.sprite_id}")
                    appearances[client_id] = Appearance(
                        columns, rows, layers, (x, y, z), displacement, frozenset(flags), sprites,
                        frame_count=frames, ground_speed=ground_speed, elevation=elevation,
                        light=light, durations=durations,
                    )
                else:
                    reader.skip(size * sprite_size)
    reader.finish()
    return appearances


class Sprites:
    def __init__(self, path: Path, profile: ClassicProfile | None = None):
        self.path = path
        self.data = path.read_bytes()
        reader = Reader(self.data, str(path))
        signature = reader.u32()
        if profile is None and not any(spr == signature for _, spr in STANDARD_860_PAIRS):
            raise reader.error(f"unsupported Tibia 8.60 SPR signature 0x{signature:08x}")
        profile = profile or STANDARD_860
        self.channels = 4 if profile.transparency else 3
        count = reader.unpack(profile.sprite_count)[0]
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
            colors = runs.read(colored * self.channels)
            start = pixel * 4
            stop = start + colored * 4
            if self.channels == 4:
                rgba[start:stop] = colors
            else:
                for channel in range(3):
                    rgba[start + channel:stop:4] = colors[channel::3]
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
            composite_rgba(result, width, pixels, TILE_SIZE, x, y)
        return bytes(result)


def composite_rgba(
    result: bytearray, width: int, pixels: bytes, sprite_width: int, x: int, y: int,
):
    for source in range(0, len(pixels), 4):
        alpha = pixels[source + 3]
        if alpha == 0:
            continue
        row, col = divmod(source // 4, sprite_width)
        target = ((y + row) * width + x + col) * 4
        target_alpha = result[target + 3]
        if alpha == 255 or target_alpha == 0:
            result[target:target + 4] = pixels[source:source + 4]
            continue
        foreground = alpha * 255
        background = target_alpha * (255 - alpha)
        weight = foreground + background
        for channel in range(3):
            mixed = pixels[source + channel] * foreground + result[target + channel] * background
            result[target + channel] = (mixed + weight // 2) // weight
        result[target + 3] = (weight + 127) // 255


def write_png(path: Path, size: tuple[int, int], rgba: bytes):
    width, height = size
    stride = width * 4
    scanlines = b"".join(b"\0" + rgba[i:i + stride] for i in range(0, len(rgba), stride))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                     + chunk(b"IDAT", zlib.compress(scanlines)) + chunk(b"IEND", b""))
