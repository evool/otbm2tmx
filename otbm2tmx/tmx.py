"""Export an editable Tiled map and image-collection tilesets."""

import base64
import json
import struct
import zlib
from collections import Counter
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path
from xml.etree import ElementTree as ET

from .art import (
    DISPLACEMENT, GROUND, GROUND_BORDER, HOOK_EAST, HOOK_SOUTH, ON_BOTTOM, ON_TOP, TILE_SIZE,
    Appearance, CatalogItem, FrameRenderer, write_png,
)
from .binary import FormatError
from .metadata import Spawn
from .otbm import Item, Location, MapData, Position, Properties

CHUNK_SIZE = 16
CHUNK_FORMAT = f"<{CHUNK_SIZE * CHUNK_SIZE}I"
REFERENCE_Z = 7
TileRecord = tuple[int, Appearance, CatalogItem, Position]
OTB_FLAG_PROPERTIES = {
    "blockSolid": 1 << 0,
    "blockProjectile": 1 << 1,
    "blockPathfind": 1 << 2,
    "moveable": 1 << 6,
    "stackable": 1 << 7,
    "alwaysOnTop": 1 << 13,
}
TILE_FLAG_PROPERTIES = {
    "protectionZone": 1 << 0,
    "noPvpZone": 1 << 2,
    "noLogout": 1 << 3,
    "pvpZone": 1 << 4,
}


def xml_text(value: str) -> str:
    # XML 1.0 cannot store these characters, even as character references.
    return "".join(
        f"\\u{ord(char):04x}"
        if (ord(char) < 32 and char not in "\t\r\n") or char in "\ufffe\uffff"
        else char
        for char in value
    )


@dataclass(frozen=True, slots=True)
class ObjectReference:
    id: int


def write_properties(parent: ET.Element, values: dict):
    if not values:
        return
    props = ET.SubElement(parent, "properties")
    for name, value in values.items():
        attributes = {"name": name}
        if isinstance(value, ObjectReference):
            attributes.update(type="object", value=str(value.id))
        elif isinstance(value, bool):
            attributes.update(type="bool", value=str(value).lower())
        elif isinstance(value, int) and -(2**31) <= value < 2**31:
            attributes.update(type="int", value=str(value))
        else:
            value = xml_text(str(value))
            if "\n" in value or "\r" in value:
                # Tiled stores multiline string properties as element content.
                ET.SubElement(props, "property", attributes).text = value
                continue
            attributes["value"] = value
        ET.SubElement(props, "property", attributes)


def write_xml(path: Path, root: ET.Element):
    ET.indent(root)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def tile_properties(record: TileRecord) -> Properties:
    server, appearance, entry, variant = record
    x, y, z = variant
    properties: Properties = {
        "serverId": server,
        "clientId": entry.client_id,
        "ground": entry.is_ground,
        "container": entry.is_container,
        **{name: bool(entry.flags & mask) for name, mask in OTB_FLAG_PROPERTIES.items()},
        "groundBorder": GROUND_BORDER in appearance.flags,
        "onBottom": ON_BOTTOM in appearance.flags,
        "onTop": ON_TOP in appearance.flags,
        "variantX": x,
        "variantY": y,
        "variantZ": z,
        "spriteIds": json.dumps(
            [appearance.frame(variant, frame) for frame in range(appearance.frame_count)],
            separators=(",", ":"),
        ),
    }
    if entry.name or appearance.name:
        properties["itemName"] = entry.name or appearance.name
    if entry.top_order is not None:
        properties["otbTopOrder"] = entry.top_order
    if appearance.ground_speed is not None:
        properties["groundSpeed"] = appearance.ground_speed
    if appearance.elevation is not None:
        properties["elevation"] = appearance.elevation
    if DISPLACEMENT in appearance.flags:
        properties["displacementX"], properties["displacementY"] = appearance.displacement
    if appearance.light is not None:
        properties["lightLevel"], properties["lightColor"] = appearance.light
    return properties


def item_draw_pass(flags: frozenset[int]) -> int:
    # A tile object is drawn once. Use the final pass if it has both top and bottom flags.
    if ON_TOP in flags:
        return 4
    if GROUND in flags:
        return 0
    if GROUND_BORDER in flags:
        return 1
    if ON_BOTTOM in flags:
        return 2
    return 3


@dataclass(slots=True)
class Graphic:
    gid: int
    size: tuple[int, int]


@dataclass(slots=True)
class Floor:
    tile_count: int = 0
    ground_chunks: dict[tuple[int, int], list[int]] = field(default_factory=dict)
    items: list[tuple[tuple[int, int, int, int], ET.Element]] = field(default_factory=list)
    metadata: dict[str, list[ET.Element]] = field(default_factory=dict)

    def set_ground(self, x: int, y: int, gid: int):
        cx, dx = divmod(x, CHUNK_SIZE)
        cy, dy = divmod(y, CHUNK_SIZE)
        chunks = self.ground_chunks
        key = (cx * CHUNK_SIZE, cy * CHUNK_SIZE)
        if key not in chunks:
            chunks[key] = [0] * (CHUNK_SIZE * CHUNK_SIZE)
        chunks[key][dy * CHUNK_SIZE + dx] = gid


@dataclass(slots=True)
class ExportStats:
    floors: int = 0
    tiles: int = 0
    placed_items: int = 0
    tile_objects: int = 0
    container_items: int = 0
    objects: Counter = field(default_factory=Counter)


class TileGraphics:
    """Collect used appearances and assign GIDs in contiguous tileset ranges."""

    def __init__(self, path: Path, sprites: FrameRenderer):
        self.path = path
        self.sprites = sprites
        self.graphics: dict[tuple[int, Position, tuple[int, int]], Graphic] = {}
        self.groups: dict[tuple[int, int], list[TileRecord]] = {}

    def collect(
        self, item: Item, entry: CatalogItem, appearance: Appearance, position: Position,
        hooks: set[int], elevation: int,
    ):
        variant = appearance.variant(item, position, hooks)
        dx, dy = appearance.displacement
        offset = (-dx - elevation, -dy - elevation)
        key = (item.server_id, variant, offset)
        if key not in self.graphics:
            self.graphics[key] = Graphic(0, appearance.size)
            self.groups.setdefault(offset, []).append(
                (item.server_id, appearance, entry, variant)
            )
        return self.graphics[key]

    def make_tile(
        self, tile_id: int, record: TileRecord, frame_index: int, written_images: set[str]
    ) -> ET.Element:
        server, appearance, entry, variant = record
        suffix = "-".join(map(str, variant))
        if frame_index:
            suffix += f"-f{frame_index}"
        image = f"{entry.client_id}-{suffix}.png"
        if image not in written_images:
            try:
                rgba = self.sprites.composite(appearance, variant, frame_index)
            except FormatError as exc:
                raise FormatError(
                    f"item {server} (client ID {entry.client_id}), "
                    f"frame {frame_index + 1}: {exc}"
                ) from exc
            write_png(self.path / "tiles" / image, appearance.size, rgba)
            written_images.add(image)
        tile = ET.Element("tile", id=str(tile_id))
        if frame_index == 0:
            write_properties(tile, tile_properties(record))
        width, height = appearance.size
        ET.SubElement(tile, "image", source=f"tiles/{image}",
                      width=str(width), height=str(height))
        return tile

    def write(self, root: ET.Element):
        images = self.path / "tiles"
        images.mkdir()
        first_gid = 1
        # Client IDs can be shared by multiple server items with different properties.
        written_images = set()
        for number, (offset, records) in enumerate(sorted(self.groups.items()), 1):
            name = f"tiles-{number:02}"
            filename = f"{name}.tsx"
            records.sort(key=lambda record: (record[0], record[3]))
            tile_count = sum(appearance.frame_count for _, appearance, _, _ in records)
            tileset = ET.Element(
                "tileset", version="1.10", name=name, columns="0",
                tilewidth=str(max(record[1].size[0] for record in records)),
                tileheight=str(max(record[1].size[1] for record in records)),
                tilecount=str(tile_count), objectalignment="bottomright",
            )
            if offset != (0, 0):
                ET.SubElement(tileset, "tileoffset", x=str(offset[0]), y=str(offset[1]))
            ET.SubElement(tileset, "grid", orientation="orthogonal", width="1", height="1")
            frame_tiles = []
            for tile_id, record in enumerate(records):
                server, appearance, _, variant = record
                self.graphics[server, variant, offset].gid = first_gid + tile_id
                tile = self.make_tile(tile_id, record, 0, written_images)
                tileset.append(tile)
                if appearance.frame_count > 1:
                    animation = ET.SubElement(tile, "animation")
                    ET.SubElement(animation, "frame", tileid=str(tile_id),
                                  duration=str(appearance.frame_duration(0)))
                    for frame_index in range(1, appearance.frame_count):
                        frame_id = len(records) + len(frame_tiles)
                        frame_tiles.append(
                            self.make_tile(frame_id, record, frame_index, written_images)
                        )
                        ET.SubElement(animation, "frame", tileid=str(frame_id),
                                      duration=str(appearance.frame_duration(frame_index)))
            tileset.extend(frame_tiles)
            write_xml(self.path / filename, tileset)
            ET.SubElement(root, "tileset", firstgid=str(first_gid), source=filename)
            first_gid += tile_count


class MapWriter:
    def __init__(
        self, source: Path, output: Path, catalog: dict[int, CatalogItem],
        appearances: dict[int, Appearance], sprites: FrameRenderer, *,
        appearance_file: str = "Tibia.dat", direct_ids: bool = False,
    ):
        self.source = source
        self.catalog = catalog
        self.appearances = appearances
        self.appearance_file = appearance_file
        self.direct_ids = direct_ids
        self.graphics = TileGraphics(output, sprites)
        self.floors: dict[int, Floor] = {}
        self.object_ids = count(1)
        self.layer_ids = count(1)
        self.stats = ExportStats()

    def appearance(self, item: Item, position: Position) -> tuple[CatalogItem, Appearance]:
        entry = self.catalog.get(item.server_id)
        if entry is None:
            catalog_name = self.appearance_file if self.direct_ids else "items.otb"
            raise FormatError(f"{self.source}: no {catalog_name} entry for item {item.server_id} "
                              f"at {position}")
        appearance = self.appearances.get(entry.client_id)
        if appearance is None:
            raise FormatError(f"{self.source}: item {item.server_id} at {position} refers to "
                              f"missing {self.appearance_file} item {entry.client_id}")
        return entry, appearance

    def contents(self, item: Item, position: Position) -> dict:
        entry, _ = self.appearance(item, position)
        self.stats.container_items += 1
        result = {"serverId": item.server_id, "clientId": entry.client_id}
        if item.properties:
            result.update(item.properties)
        if item.contents:
            result["contents"] = [self.contents(child, position) for child in item.contents]
        return result

    def add_tiles(self, data: MapData):
        placements = []
        for tile in data.tiles:
            z = tile.position[2]
            floor = self.floors.setdefault(z, Floor())
            floor.tile_count += 1
            if tile.flags or tile.house_id or tile.zone_ids or not tile.items:
                properties = {
                    "tileFlags": tile.flags,
                    **{name: bool(tile.flags & mask) for name, mask in TILE_FLAG_PROPERTIES.items()},
                }
                if tile.house_id:
                    properties["houseId"] = tile.house_id
                if tile.zone_ids:
                    properties["zoneIds"] = json.dumps(tile.zone_ids)
                self.add_location("Tile metadata", Location(tile.position, "", "Tile", properties))
            if not tile.items:
                continue
            definitions = [self.appearance(item, tile.position) for item in tile.items]
            hooks = {flag for _, appearance in definitions for flag in appearance.flags
                     if flag in (HOOK_EAST, HOOK_SOUTH)}
            start = 0 if definitions[0][0].is_ground else 1
            elevation = 0
            for depth, (item, (entry, appearance)) in enumerate(zip(tile.items, definitions), start):
                graphic = self.graphics.collect(item, entry, appearance, tile.position, hooks, elevation)
                placements.append((floor, tile.position, depth, item, graphic, appearance))
                # RME raises the next item by the draw height of the current one.
                elevation += appearance.elevation or 0
        self.stats.tiles = len(data.tiles)
        self.stats.placed_items = len(placements)
        return placements

    def put_tiles(self, placements):
        for floor, position, depth, item, graphic, appearance in placements:
            x, y, _ = position
            has_instance_data = bool(item.properties or item.contents)
            if (depth == 0 and not has_instance_data and graphic.size == (TILE_SIZE, TILE_SIZE)
                    and appearance.displacement == (0, 0)):
                floor.set_ground(x, y, graphic.gid)
                continue
            properties = {**(item.properties or {}), "stackLevel": depth}
            if item.contents:
                properties["contents"] = json.dumps(
                    [self.contents(child, position) for child in item.contents],
                    ensure_ascii=False, separators=(",", ":"),
                )
            width, height = graphic.size
            obj = self.make_object(
                "", "Item", (x + 1) * TILE_SIZE, (y + 1) * TILE_SIZE,
                gid=str(graphic.gid), width=str(width), height=str(height),
            )
            write_properties(obj, properties)
            # OTClient visits / diagonals in increasing X. The anchor stays on the source cell.
            # Servers prepend ordinary items when loading OTBM, so OTClient's reverse traversal
            # of the ordinary network stack draws those items in their original file order.
            draw_pass = 0 if depth == 0 else item_draw_pass(appearance.flags)
            order = (x + y, x, draw_pass, depth)
            floor.items.append((order, obj))
            self.stats.tile_objects += 1

    def make_object(self, name: str, kind: str, x: int, y: int, **attributes) -> ET.Element:
        self.stats.objects[kind] += 1
        return ET.Element("object", id=str(next(self.object_ids)), type=kind, name=xml_text(name),
                          x=str(x), y=str(y), **attributes)

    def add_location(self, layer: str, location: Location, **extra) -> ET.Element:
        x, y, z = location.position
        floor = self.floors.setdefault(z, Floor())
        properties = {**location.properties, **extra}
        if location.kind == "Spawn" and location.properties["radius"] >= 0:
            radius = location.properties["radius"]
            extent = (radius * 2 + 1) * TILE_SIZE
            obj = self.make_object(
                location.name, location.kind, (x - radius) * TILE_SIZE, (y - radius) * TILE_SIZE,
                width=str(extent), height=str(extent),
            )
            write_properties(obj, properties)
        else:
            obj = self.make_object(
                location.name, location.kind, x * TILE_SIZE + TILE_SIZE // 2,
                y * TILE_SIZE + TILE_SIZE // 2,
            )
            write_properties(obj, properties)
            ET.SubElement(obj, "point")
        floor.metadata.setdefault(layer, []).append(obj)
        return obj

    def add_metadata(self, data: MapData, spawns: list[Spawn], entries: list[Location]):
        layers = {"Town": "Towns", "Waypoint": "Waypoints", "HouseEntry": "House entries"}
        for location in (*data.locations, *entries):
            self.add_location(layers[location.kind], location)
        for spawn in spawns:
            area = self.add_location("Spawn areas", spawn.center)
            reference = ObjectReference(int(area.attrib["id"]))
            for creature in spawn.creatures:
                self.add_location("Creatures", creature, spawn=reference)

    def write_floor(self, root: ET.Element, z: int, floor: Floor, visible: bool):
        offset = str((z - REFERENCE_Z) * TILE_SIZE)
        group = ET.SubElement(root, "group", id=str(next(self.layer_ids)), name=f"Z={z}",
                              visible=str(int(visible)), offsetx=offset, offsety=offset)
        write_properties(group, {"z": z})
        if floor.ground_chunks:
            layer = ET.SubElement(group, "layer", id=str(next(self.layer_ids)), name="Ground",
                                  width="0", height="0")
            write_properties(layer, {"stackLevel": 0})
            data = ET.SubElement(layer, "data", encoding="base64", compression="zlib")
            for (x, y), gids in sorted(floor.ground_chunks.items(), key=lambda entry: entry[0][::-1]):
                encoded = base64.b64encode(zlib.compress(struct.pack(CHUNK_FORMAT, *gids)))
                chunk = ET.SubElement(data, "chunk", x=str(x), y=str(y),
                                      width=str(CHUNK_SIZE), height=str(CHUNK_SIZE))
                chunk.text = encoded.decode("ascii")
        if floor.items:
            objects = ET.SubElement(group, "objectgroup", id=str(next(self.layer_ids)),
                                    name="Items", draworder="index")
            floor.items.sort(key=lambda entry: entry[0])
            objects.extend(item for _, item in floor.items)
        for name, entries in floor.metadata.items():
            objects = ET.SubElement(group, "objectgroup", id=str(next(self.layer_ids)),
                                    name=name, visible="0")
            objects.extend(entries)

    def write(
        self, path: Path, data: MapData, spawns: list[Spawn], entries: list[Location],
        houses_without_entry: list[Properties],
    ) -> ExportStats:
        root = ET.Element(
            "map", version="1.10", orientation="orthogonal", renderorder="right-down",
            infinite="1", width="0", height="0", tilewidth=str(TILE_SIZE),
            tileheight=str(TILE_SIZE),
        )
        properties: Properties = {
            "otbmVersion": data.version, "otbmWidth": data.width, "otbmHeight": data.height,
            "otbMajorVersion": data.items_version[0], "otbMinorVersion": data.items_version[1],
        }
        if data.descriptions:
            properties["description"] = "\n".join(data.descriptions)
        if data.external_file:
            properties["otbmExternalFile"] = data.external_file
        if data.zones:
            properties["zones"] = json.dumps(data.zones, ensure_ascii=False, sort_keys=True)
        if houses_without_entry:
            properties["housesWithoutEntry"] = json.dumps(houses_without_entry, ensure_ascii=False)
        write_properties(root, properties)
        placements = self.add_tiles(data)
        self.add_metadata(data, spawns, entries)
        self.graphics.write(root)
        self.put_tiles(placements)
        if self.floors:
            visible_z = REFERENCE_Z if REFERENCE_Z in self.floors else min(
                self.floors, key=lambda z: (-self.floors[z].tile_count, z)
            )
            # TMX draws later groups above earlier ones. Smaller OTBM Z is higher.
            for z, floor in sorted(self.floors.items(), reverse=True):
                self.write_floor(root, z, floor, z == visible_z)
        root.attrib["nextlayerid"] = str(next(self.layer_ids))
        root.attrib["nextobjectid"] = str(next(self.object_ids))
        write_xml(path, root)
        self.stats.floors = len(self.floors)
        return self.stats
