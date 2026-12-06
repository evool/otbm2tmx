"""Read classic and Canary OTBM terrain, items and map metadata."""

import json
import math
from base64 import b64encode
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .binary import FormatError, Node, Reader, read_tree

Position = tuple[int, int, int]
Properties = dict[str, int | str | bool]
Warn = Callable[[str], None]
SubtypeLookup = Callable[[int], bool | None]


@dataclass(slots=True)
class Item:
    server_id: int
    properties: Properties | None = None
    contents: list["Item"] | None = None


@dataclass(slots=True)
class MapTile:
    position: Position
    items: list[Item] = field(default_factory=list)
    flags: int = 0
    house_id: int = 0
    zone_ids: tuple[int, ...] = ()


@dataclass(slots=True)
class Location:
    position: Position
    name: str
    kind: str
    properties: Properties = field(default_factory=dict)


@dataclass(slots=True)
class MapData:
    width: int
    height: int
    items_version: tuple[int, int]
    descriptions: list[str] = field(default_factory=list)
    spawn_file: str | None = None
    house_file: str | None = None
    tiles: list[MapTile] = field(default_factory=list)
    locations: list[Location] = field(default_factory=list)
    version: int = 2
    npc_spawn_file: str | None = None
    zone_file: str | None = None
    external_file: str | None = None
    zones: dict[int, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class MapSource:
    path: Path
    version: int
    width: int
    height: int
    items_version: tuple[int, int]
    map_node: Node
    location_nodes: tuple[Node, ...]

    @property
    def format_name(self) -> str:
        family = f"RME v{self.version + 1}" if self.version <= 3 else "Canary"
        return f"OTBM {family} (header {self.version})"

    @property
    def uses_canary_ids(self) -> bool:
        # Canary's editor writes 4.4 in the deprecated catalog version fields.
        return self.items_version == (4, 4)

    @property
    def expected_catalog(self) -> tuple[int, int] | None:
        if self.uses_canary_ids or self.items_version == (0, 0):
            return None
        return self.items_version


ITEM_ATTRIBUTES = {
    4: ("actionId", "H"),
    5: ("uniqueId", "H"),
    6: ("text", "string"),
    7: ("description", "string"),
    10: ("depotId", "H"),
    12: ("runeCharges", "B"),
    14: ("doorId", "B"),
    15: ("count", "B"),
    16: ("duration", "I"),
    17: ("decayingState", "B"),
    18: ("writtenDate", "I"),
    19: ("writtenBy", "string"),
    20: ("sleeperGuid", "I"),
    21: ("sleepStart", "I"),
    22: ("charges", "H"),
}


def read_item_id(reader: Reader, has_subtype: SubtypeLookup | None) -> Item:
    server_id = reader.u16()
    if has_subtype is None:
        return Item(server_id)
    subtype = has_subtype(server_id)
    if subtype is None:
        raise reader.error(f"item {server_id} is missing from the catalog needed for its subtype")
    return Item(server_id, {"count": reader.u8()} if subtype else None)


NAMED_TYPES = {0: "none", 1: "string", 2: "int32", 3: "float32", 4: "bool", 5: "float64"}
NAMED_LAYOUTS = {2: "i", 3: "f", 5: "d"}


def read_named_attributes(reader: Reader) -> tuple[list[dict], int | None]:
    attributes = []
    for _ in range(reader.u16()):
        key, kind = reader.string(), reader.u8()
        if kind == 0:
            value = None
        elif kind == 1:
            value = reader.string(long=True)
        elif kind == 4:
            value = bool(reader.u8())
        elif kind in NAMED_LAYOUTS:
            value = reader.unpack(NAMED_LAYOUTS[kind])[0]
            if isinstance(value, float) and not math.isfinite(value):
                value = str(value)
        else:
            return attributes, kind
        attributes.append({"name": key, "type": NAMED_TYPES[kind], "value": value})
    return attributes, None


def read_item(
    source: MapSource, node: Node, position: Position, warn: Warn,
    has_subtype: SubtypeLookup | None,
) -> Item:
    reader = node.reader(source.path, f"{source.format_name}, tile {position}")
    if node.kind != 6:
        raise reader.error("expected an item")
    item = read_item_id(reader, has_subtype)
    props: Properties = item.properties or {}
    named_attributes = []
    while reader:
        start = reader.offset
        tag = reader.u8()
        if tag == 8:
            x, y, z = reader.unpack("HHB")
            props.update(destinationX=x, destinationY=y, destinationZ=z)
            continue
        if tag in ITEM_ATTRIBUTES:
            name, layout = ITEM_ATTRIBUTES[tag]
            props[name] = reader.string() if layout == "string" else reader.unpack(layout)[0]
            continue
        detail = f"attribute 0x{tag:02x}"
        if tag == 128:
            attributes, unknown_type = read_named_attributes(reader)
            named_attributes.extend(attributes)
            if unknown_type is None:
                continue
            detail = f"named attribute type 0x{unknown_type:02x}"
        props["otbmRawAttributes"] = b64encode(reader.data[start:]).decode("ascii")
        warn(f"{source.path}: item {item.server_id} at {position}: unknown "
             f"{detail}; preserved remaining attribute bytes")
        break
    if named_attributes:
        props["otbmNamedAttributes"] = json.dumps(named_attributes, ensure_ascii=False)
    item.properties = props or None
    if node.children:
        item.contents = [read_item(source, child, position, warn, has_subtype)
                         for child in node.children]
    return item


def read_tile_area(source: MapSource, node: Node, warn: Warn, has_subtype: SubtypeLookup | None):
    reader = node.reader(source.path, source.format_name)
    base_x, base_y, z = reader.unpack("HHB")
    reader.finish()
    for child in node.children:
        reader = child.reader(source.path, f"{source.format_name}, area {base_x}, {base_y}, {z}")
        if child.kind not in (5, 14):
            raise reader.error("unsupported tile node")
        dx, dy = reader.unpack("BB")
        position = (base_x + dx, base_y + dy, z)
        if max(position[:2]) > 65535:
            raise reader.error(f"invalid tile position {position}")
        tile = MapTile(position)
        if child.kind == 14:
            tile.house_id = reader.u32()
        while reader:
            tag = reader.u8()
            if tag == 3:
                tile.flags = reader.u32()
            elif tag == 9:
                tile.items.append(read_item_id(reader, has_subtype))
            else:
                raise reader.error(f"unknown tile attribute 0x{tag:02x} at {position}")
        zones = []
        for item_node in child.children:
            if item_node.kind == 19:
                reader = item_node.reader(source.path, f"{source.format_name}, zones at {position}")
                if item_node.children:
                    raise reader.error("unexpected child in tile zone node")
                zones.extend(reader.unpack(f"{reader.u16()}H"))
                reader.finish()
            else:
                tile.items.append(read_item(source, item_node, position, warn, has_subtype))
        if zones:
            tile.zone_ids = tuple(zones)
        yield tile


def read_locations(path: Path, node: Node):
    is_town = node.kind == 12
    node.reader(path).finish()
    for child in node.children:
        reader = child.reader(path)
        if child.kind != (13 if is_town else 16) or child.children:
            raise reader.error("invalid town or waypoint node")
        properties = {"townId": reader.u32()} if is_town else {}
        name = reader.string()
        position = reader.unpack("HHB")
        reader.finish()
        yield Location(position, name, "Town" if is_town else "Waypoint", properties)


def read_map_header(path: Path) -> MapSource:
    root = read_tree(path, b"OTBM")
    reader = root.reader(path)
    if root.kind not in (0, 1) or not root.children or root.children[0].kind != 2:
        raise reader.error("expected an OTBM root with one map data node")
    version, width, height, major, minor = reader.unpack("IHHII")
    reader.finish()
    if version > 5:
        raise reader.error(f"unsupported OTBM version (header {version})")
    extra_nodes = tuple(root.children[1:])
    if any(node.kind not in (12, 15) for node in extra_nodes):
        raise reader.error("unexpected node after OTBM map data")
    return MapSource(path, version, width, height, (major, minor), root.children[0], extra_nodes)


def load_map(path: Path, warn: Warn, *, has_subtype: SubtypeLookup | None = None) -> MapData:
    return read_map(read_map_header(path), warn, has_subtype)


def read_map(
    source: MapSource, warn: Warn, has_subtype: SubtypeLookup | None = None,
) -> MapData:
    if source.version == 0 and has_subtype is None:
        raise FormatError(f"{source.path}: {source.format_name} requires item subtype definitions")
    if source.version != 0:
        has_subtype = None
    result = MapData(source.width, source.height, source.items_version, version=source.version)
    reader = source.map_node.reader(source.path, source.format_name)
    file_attributes = {2: "external_file", 11: "spawn_file", 13: "house_file",
                       23: "npc_spawn_file", 24: "zone_file"}
    while reader:
        tag = reader.u8()
        if tag == 1:
            result.descriptions.append(reader.string())
        elif tag in file_attributes:
            setattr(result, file_attributes[tag], reader.string())
        else:
            raise reader.error(f"unknown map attribute 0x{tag:02x}")
    positions = set()
    for node in (*source.map_node.children, *source.location_nodes):
        if node.kind == 4:
            for tile in read_tile_area(source, node, warn, has_subtype):
                if tile.position in positions:
                    raise FormatError(f"{source.path}: duplicate tile at {tile.position}")
                positions.add(tile.position)
                result.tiles.append(tile)
        elif node.kind in (12, 15):
            result.locations.extend(read_locations(source.path, node))
        else:
            raise node.reader(source.path, source.format_name).error("unsupported map node")
    return result
