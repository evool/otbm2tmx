"""Read the Protobuf catalog and sprite sheets used by newer Tibia clients."""

import json
import lzma
from bisect import bisect_right
from dataclasses import dataclass
from functools import lru_cache
from math import prod
from pathlib import Path

from .art import (
    BLOCK_PATHFIND, BLOCK_PROJECTILE, BLOCK_SOLID, CONTAINER, DISPLACEMENT,
    FLUID_CONTAINER, FRAME_DURATION_MS, GROUND, GROUND_BORDER, HANGABLE, HOOK_EAST, HOOK_SOUTH,
    NOT_MOVEABLE, ON_BOTTOM, ON_TOP, SPLASH, STACKABLE, TILE_SIZE, Appearance, SpriteGroup,
    composite_rgba,
)
from .binary import FormatError, Reader
from .classic import asset_filename
from .otbm import Position

CATALOG = "catalog-content.json"
SHEET_SIZE = 384
SHEET_LAYOUTS = (32, 64, 96, 128, 192, 384)
# The first four codes predate the full table of sheet subdivisions.
SPRITE_SIZES = ((32, 32), (32, 64), (64, 32), (64, 64)) + tuple(
    (width, height) for width in SHEET_LAYOUTS for height in SHEET_LAYOUTS
    if max(width, height) > 64
)
CIP_LZMA_MARKER = b"\x70\x0a\xfa\x80\x24"
MAX_SHEET_BYTES = SHEET_SIZE * SHEET_SIZE * 4 + 65536
MAX_DICTIONARY_BYTES = 64 * 1024 * 1024


@lru_cache(maxsize=1)
def appearances_message():
    try:
        from google.protobuf import descriptor_pb2, descriptor_pool
        from google.protobuf.message_factory import GetMessageClass
    except ImportError as exc:
        raise FormatError(
            'modern Tibia assets require protobuf (install with python -m pip install "protobuf>=5")'
        ) from exc

    # Wire-compatible subset of OTClient's appearances.proto. Other fields are
    # handled by protobuf's built-in unknown field support.
    schema = descriptor_pb2.FileDescriptorProto(name="tibia_map_appearances.proto", syntax="proto2")
    field_type = descriptor_pb2.FieldDescriptorProto

    def message(name, *definitions):
        descriptor = schema.message_type.add(name=name)
        for number, name, kind in definitions:
            repeated = kind.startswith("*")
            kind = kind.removeprefix("*")
            field = descriptor.field.add(name=name, number=number)
            field.label = field_type.LABEL_REPEATED if repeated else field_type.LABEL_OPTIONAL
            primitive_type = getattr(field_type, f"TYPE_{kind.upper()}", None)
            if primitive_type is None:
                field.type = field_type.TYPE_MESSAGE
                field.type_name = f".{kind}"
            else:
                field.type = primitive_type

    message("Appearances", (1, "objects", "*Appearance"))
    message("Appearance", (1, "id", "uint32"), (2, "groups", "*FrameGroup"),
            (3, "flags", "AppearanceFlags"), (4, "name", "string"))
    message("FrameGroup", (3, "sprite_info", "SpriteInfo"))
    message("SpriteInfo", (1, "pattern_width", "uint32"), (2, "pattern_height", "uint32"),
            (3, "pattern_depth", "uint32"), (4, "layers", "uint32"), (5, "sprite_id", "*uint32"),
            (6, "animation", "SpriteAnimation"))
    message("SpriteAnimation", (6, "phases", "*SpritePhase"))
    message("SpritePhase", (1, "minimum", "uint32"))
    message("Bank", (1, "waypoints", "uint32"))
    message("Height", (1, "elevation", "uint32"))
    message("Light", (1, "brightness", "uint32"), (2, "color", "uint32"))
    message("Shift", (1, "x", "uint32"), (2, "y", "uint32"))
    message("Hook", (1, "south", "uint32"), (2, "east", "uint32"))
    message("AppearanceFlags", (1, "bank", "Bank"), (2, "clip", "bool"),
            (3, "bottom", "bool"), (4, "top", "bool"), (5, "container", "bool"),
            (6, "cumulative", "bool"), (12, "liquidpool", "bool"), (13, "unpass", "bool"),
            (14, "unmove", "bool"), (15, "unsight", "bool"), (16, "avoid", "bool"),
            (19, "liquidcontainer", "bool"), (20, "hang", "bool"), (21, "hook", "Hook"),
            (23, "light", "Light"), (26, "shift", "Shift"), (27, "height", "Height"))
    pool = descriptor_pool.DescriptorPool()
    pool.Add(schema)
    return GetMessageClass(pool.FindMessageTypeByName("Appearances"))


@dataclass(frozen=True, slots=True)
class Sheet:
    path: Path
    first: int
    last: int
    size: tuple[int, int]


def read_catalog(directory: Path) -> tuple[Path, list[Sheet]]:
    path = directory / CATALOG
    try:
        entries = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        raise FormatError(f"{path}: invalid asset catalog: {exc}") from exc
    if not isinstance(entries, list):
        raise FormatError(f"{path}: expected an array of asset entries")
    appearances = []
    sheets = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise FormatError(f"{path}: invalid asset entry")
        kind = entry.get("type")
        if kind not in ("appearances", "sprite"):
            continue
        filename = entry.get("file")
        if not isinstance(filename, str):
            raise FormatError(f"{path}: missing filename for {kind} entry")
        asset_path = asset_filename(directory, filename)
        if kind == "appearances":
            appearances.append(asset_path)
            continue
        first, last, layout = (entry.get(key) for key in ("firstspriteid", "lastspriteid", "spritetype"))
        if (any(type(value) is not int for value in (first, last, layout))
                or not 0 <= first <= last <= 0xFFFFFFFF or not 0 <= layout < len(SPRITE_SIZES)):
            raise FormatError(f"{path}: invalid sprite range or layout for {filename}")
        width, height = SPRITE_SIZES[layout]
        capacity = (SHEET_SIZE // width) * (SHEET_SIZE // height)
        sheets.append(Sheet(asset_path, first, min(last, first + capacity - 1), (width, height)))
    if len(appearances) != 1 or not sheets:
        raise FormatError(f"{path}: expected one appearances file and at least one sprite sheet")
    sheets.sort(key=lambda sheet: sheet.first)
    if any(left.last >= right.first for left, right in zip(sheets, sheets[1:])):
        raise FormatError(f"{path}: overlapping sprite ranges")
    return appearances[0], sheets


def decode_sheet(path: Path) -> bytes:
    reader = Reader(path.read_bytes(), str(path))
    while reader.u8() == 0:
        if reader.offset >= 32:
            raise reader.error("invalid CipSoft LZMA header")
    reader.offset -= 1
    if reader.read(len(CIP_LZMA_MARKER)) != CIP_LZMA_MARKER:
        raise reader.error("invalid CipSoft LZMA marker")
    while reader.u8() & 0x80:
        if reader.offset >= 32:
            raise reader.error("invalid CipSoft LZMA size")
    if reader.offset != 32:
        raise reader.error("invalid CipSoft LZMA header length")
    settings, dictionary = reader.unpack("BI")
    reader.skip(8)
    lc = settings % 9
    lp = (settings // 9) % 5
    pb = settings // 45
    if pb > 4 or lc + lp > 4 or not 0 < dictionary <= MAX_DICTIONARY_BYTES:
        raise reader.error("invalid LZMA properties for a sprite sheet")
    try:
        decompressor = lzma.LZMADecompressor(format=lzma.FORMAT_RAW, filters=[{
            "id": lzma.FILTER_LZMA1, "dict_size": dictionary, "lc": lc, "lp": lp, "pb": pb,
        }])
        bmp = decompressor.decompress(reader.data[reader.offset:], max_length=MAX_SHEET_BYTES + 1)
    except (lzma.LZMAError, ValueError) as exc:
        raise reader.error(f"could not decompress sprite sheet: {exc}") from exc
    if len(bmp) > MAX_SHEET_BYTES or not decompressor.eof:
        raise reader.error("incomplete or oversized LZMA sprite sheet")

    pixels = Reader(bmp, f"{path}, BMP")
    if pixels.read(2) != b"BM":
        raise pixels.error("expected a BMP sprite sheet")
    pixels.skip(8)
    offset, header_size, width, height, planes, depth, compression = pixels.unpack("IIiiHHI")
    if (header_size < 40 or width != SHEET_SIZE or abs(height) != SHEET_SIZE or planes != 1
            or (depth, compression) not in ((24, 0), (32, 0), (32, 3))
            or offset < 14 + header_size):
        raise pixels.error("unsupported BMP sprite sheet layout")
    if compression == 3:
        masks = Reader(bmp, pixels.source, offset=54).unpack("III")
        if masks != (0x00FF0000, 0x0000FF00, 0x000000FF) or offset < 66:
            raise pixels.error("unsupported BMP sprite sheet color masks")
    pixels.offset = offset
    channels = depth // 8
    stride = (width * channels + 3) & ~3
    rgba = bytearray(width * abs(height) * 4)
    for row in range(abs(height)):
        colors = pixels.read(stride)[:width * channels]
        target = (abs(height) - row - 1 if height > 0 else row) * width * 4
        stop = target + width * 4
        rgba[target:stop:4] = colors[2::channels]
        rgba[target + 1:stop:4] = colors[1::channels]
        rgba[target + 2:stop:4] = colors[::channels]
        rgba[target + 3:stop:4] = colors[3::channels] if channels == 4 else b"\xff" * width
        for index in range(target, stop, 4):
            if rgba[index:index + 3] == b"\xff\x00\xff":
                rgba[index:index + 4] = b"\0\0\0\0"
    return bytes(rgba)


class SheetSprites:
    def __init__(self, sheets: list[Sheet]):
        self.sheets = sheets
        self.starts = [sheet.first for sheet in sheets]

    def sheet(self, sprite_id: int) -> Sheet:
        index = bisect_right(self.starts, sprite_id) - 1
        if index < 0 or sprite_id > self.sheets[index].last:
            raise FormatError(f"sprite {sprite_id} is outside the catalog's sheet ranges")
        return self.sheets[index]

    @staticmethod
    @lru_cache(maxsize=32)
    def pixels(path: Path) -> bytes:
        return decode_sheet(path)

    def composite(
        self, appearance: Appearance, variant: Position, frame_index: int = 0,
    ) -> bytes:
        width, height = appearance.size
        rgba = bytearray(width * height * 4)
        for sprite_id in appearance.frame(variant, frame_index):
            sheet = self.sheet(sprite_id)
            sprite_width, sprite_height = sheet.size
            row, col = divmod(sprite_id - sheet.first, SHEET_SIZE // sprite_width)
            start = (row * sprite_height * SHEET_SIZE + col * sprite_width) * 4
            pixels = self.pixels(sheet.path)
            sprite = b"".join(
                pixels[start + offset:start + offset + sprite_width * 4]
                for offset in range(0, sprite_height * SHEET_SIZE * 4, SHEET_SIZE * 4)
            )
            composite_rgba(rgba, width, sprite, sprite_width,
                           width - sprite_width, height - sprite_height)
        return bytes(rgba)


PROTO_FLAGS = {
    "clip": GROUND_BORDER, "bottom": ON_BOTTOM, "top": ON_TOP, "container": CONTAINER,
    "cumulative": STACKABLE, "liquidpool": SPLASH, "unpass": BLOCK_SOLID, "unmove": NOT_MOVEABLE,
    "unsight": BLOCK_PROJECTILE, "avoid": BLOCK_PATHFIND, "liquidcontainer": FLUID_CONTAINER,
    "hang": HANGABLE,
}


def normalize_object(item, renderer: SheetSprites) -> Appearance:
    groups = []
    durations = []
    sizes = set()
    for group in item.groups:
        info = group.sprite_info
        patterns = tuple(getattr(info, field, 0) or 1 for field in
                         ("pattern_width", "pattern_height", "pattern_depth"))
        layers = info.layers or 1
        phases = info.animation.phases
        frames = max(1, len(phases))
        if len(info.sprite_id) != prod(patterns) * layers * frames:
            raise FormatError("sprite count does not match the appearance's patterns and frames")
        sprite_ids = tuple(info.sprite_id)
        sizes.update(renderer.sheet(sprite_id).size for sprite_id in set(sprite_ids))
        groups.append(SpriteGroup(patterns, layers, sprite_ids, frames))
        durations.extend(max(1, phase.minimum) for phase in phases)
        if not phases:
            durations.append(FRAME_DURATION_MS)
    if not groups:
        raise FormatError("missing item frame group")

    data = item.flags
    flags = {flag for field, flag in PROTO_FLAGS.items() if getattr(data, field)}
    ground_speed = elevation = light = None
    displacement = (0, 0)
    if data.HasField("bank"):
        flags.add(GROUND)
        ground_speed = data.bank.waypoints
    if data.HasField("shift"):
        flags.add(DISPLACEMENT)
        displacement = (data.shift.x, data.shift.y)
    if data.HasField("height"):
        elevation = data.height.elevation
    if data.HasField("light"):
        light = (data.light.brightness, data.light.color)
    for hook in (data.hook.south, data.hook.east):
        if hook in (1, 2):
            flags.add(HOOK_SOUTH if hook == 1 else HOOK_EAST)
    columns = max(size[0] for size in sizes) // TILE_SIZE
    rows = max(size[1] for size in sizes) // TILE_SIZE
    patterns = tuple(max(axis) for axis in zip(*(group.patterns for group in groups)))
    return Appearance(
        columns, rows, max(group.layers for group in groups), patterns, displacement,
        frozenset(flags), (), frame_count=len(durations), ground_speed=ground_speed,
        elevation=elevation, light=light, durations=tuple(durations), name=item.name,
        sheet_groups=tuple(groups),
    )


def load_modern_assets(directory: Path) -> tuple[dict[int, Appearance], SheetSprites]:
    path, sheets = read_catalog(directory)
    message = appearances_message()
    from google.protobuf.message import DecodeError

    try:
        data = message.FromString(path.read_bytes())
    except DecodeError as exc:
        raise FormatError(f"{path}: invalid appearances Protobuf") from exc
    if not data.objects:
        raise FormatError(f"{path}: no item appearances")
    renderer = SheetSprites(sheets)
    appearances = {}
    for item in data.objects:
        if not item.id or item.id in appearances:
            raise FormatError(f"{path}: invalid or duplicate item ID {item.id}")
        try:
            appearances[item.id] = normalize_object(item, renderer)
        except FormatError as exc:
            raise FormatError(f"{path}, item {item.id}: {exc}") from exc
    return appearances, renderer
