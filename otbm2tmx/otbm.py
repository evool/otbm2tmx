"""Read classic OTBM v2 terrain, item instances and map metadata."""

from base64 import b64encode
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .binary import FormatError, Node, read_tree

Position = tuple[int, int, int]
Properties = dict[str, int | str | bool]
Warn = Callable[[str], None]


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


# The attribute tag determines the payload layout in OTBM v2.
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


def read_item(path: Path, node: Node, position: Position, warn: Warn) -> Item:
    reader = node.reader(path, str(position))
    if node.kind != 6:
        raise reader.error("expected an item")
    item = Item(reader.u16())
    if reader:
        props: Properties = {}
        while reader:
            start = reader.offset
            tag = reader.u8()
            if tag == 8:
                x, y, z = reader.unpack("HHB")
                props.update(destinationX=x, destinationY=y, destinationZ=z)
            elif tag in ITEM_ATTRIBUTES:
                name, layout = ITEM_ATTRIBUTES[tag]
                props[name] = (
                    reader.string() if layout == "string" else reader.unpack(layout)[0]
                )
            else:
                props["otbmRawAttributes"] = b64encode(reader.data[start:]).decode("ascii")
                warn(f"{path}: item {item.server_id} at {position}: unknown "
                     f"attribute 0x{tag:02x}; preserved remaining attribute bytes")
                break
        item.properties = props
    if node.children:
        item.contents = [read_item(path, child, position, warn) for child in node.children]
    return item


def read_tile_area(path: Path, node: Node, warn: Warn):
    reader = node.reader(path)
    base_x, base_y, z = reader.unpack("HHB")
    reader.finish()
    for child in node.children:
        reader = child.reader(path, f"area {base_x}, {base_y}, {z}")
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
                tile.items.append(Item(reader.u16()))
            else:
                raise reader.error(f"unknown tile attribute 0x{tag:02x} at {position}")
        tile.items.extend(read_item(path, item, position, warn) for item in child.children)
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


def load_map(path: Path, warn: Warn) -> MapData:
    root = read_tree(path, b"OTBM")
    reader = root.reader(path)
    if root.kind not in (0, 1) or len(root.children) != 1 or root.children[0].kind != 2:
        raise reader.error("expected an OTBM root with one map data node")
    version, width, height, major, minor = reader.unpack("IHHII")
    reader.finish()
    if version != 2:
        raise reader.error(f"unsupported OTBM version {version}; expected version 2")
    if major != 3 or minor not in (19, 20):
        raise reader.error(f"unsupported map item catalog {major}.{minor}; expected Tibia 8.60")

    result = MapData(width, height, (major, minor))
    main = root.children[0]
    reader = main.reader(path)
    while reader:
        tag = reader.u8()
        if tag == 1:
            result.descriptions.append(reader.string())
        elif tag == 11:
            result.spawn_file = reader.string()
        elif tag == 13:
            result.house_file = reader.string()
        else:
            raise reader.error(f"unknown map attribute 0x{tag:02x}")
    positions = set()
    for node in main.children:
        if node.kind == 4:
            for tile in read_tile_area(path, node, warn):
                if tile.position in positions:
                    raise FormatError(f"{path}: duplicate tile at {tile.position}")
                positions.add(tile.position)
                result.tiles.append(tile)
        elif node.kind in (12, 15):
            result.locations.extend(read_locations(path, node))
        else:
            raise node.reader(path).error("unsupported map node")
    return result
