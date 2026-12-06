"""Read the spawn, house and zone files referenced by an OTBM map."""

import ntpath
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

from .binary import FormatError
from .otbm import Location, Properties, Warn


@dataclass(slots=True)
class Spawn:
    center: Location
    creatures: list[Location] = field(default_factory=list)


def companion_path(
    map_path: Path, override: Path | None, filename: str | None, warn: Warn
) -> Path | None:
    if override is not None:
        return override
    if not filename:
        return None
    if ntpath.basename(filename) != filename or filename in (".", "..") or "\0" in filename:
        warn(f"{map_path}: expected a companion XML filename, got {filename!r}")
        return None
    path = map_path.with_name(filename)
    if not path.is_file():
        warn(f"{path}: companion XML file was not found")
        return None
    return path


def xml_root(path: Path, *names: str) -> ET.Element:
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise FormatError(f"{path}: {exc}") from exc
    if root.tag not in names:
        expected = " or ".join(f"<{name}>" for name in names)
        raise FormatError(f"{path}: expected {expected} root")
    return root


def integer(path: Path, node: ET.Element, key: str, minimum: int, maximum: int) -> int:
    value = node.get(key)
    try:
        result = int(value) if value is not None else None
    except ValueError:
        result = None
    if result is None or not minimum <= result <= maximum:
        raise FormatError(f"{path}: invalid <{node.tag}> {key}={value!r} "
                          f"(expected integer {minimum}–{maximum})")
    return result


def load_spawns(path: Path, warn: Warn) -> list[Spawn]:
    result = []
    root = xml_root(path, "spawns", "monsters", "npcs")
    split = root.tag != "spawns"
    area_tag, creature_tags = {
        "spawns": ("spawn", ("monster", "npc")),
        "monsters": ("monster", ("monster",)),
        "npcs": ("npc", ("npc",)),
    }[root.tag]
    for node in root:
        if node.tag != area_tag:
            warn(f"{path}: ignoring unsupported <{node.tag}> in <{root.tag}>")
            continue
        x = integer(path, node, "centerx", 0, 65535)
        y = integer(path, node, "centery", 0, 65535)
        z = integer(path, node, "centerz", 0, 255)
        if split:
            radius = integer(path, node, "radius", -1, 65535) if "radius" in node.attrib else -1
        else:
            radius = integer(path, node, "radius", 1, 65535)
        spawn = Spawn(Location((x, y, z), "", "Spawn", {"radius": radius}))
        for creature in node:
            if creature.tag not in creature_tags:
                warn(f"{path}: ignoring unsupported <{creature.tag}> in spawn at {(x, y, z)}")
                continue
            name = creature.get("name", "")
            if not name.strip():
                raise FormatError(f"{path}: unnamed <{creature.tag}> at spawn {(x, y, z)}")
            source_z = integer(path, creature, "z", 0, 255) if "z" in creature.attrib else z
            position = (
                x + integer(path, creature, "x", -x, 65535 - x),
                y + integer(path, creature, "y", -y, 65535 - y),
                z if split else source_z,
            )
            properties: Properties = {}
            for key, name_in_tmx in (("spawntime", "spawnTime"), ("direction", "direction")):
                if key in creature.attrib:
                    properties[name_in_tmx] = integer(path, creature, key, 0, 2**31 - 1)
            if split and "weight" in creature.attrib:
                properties["weight"] = integer(path, creature, "weight", 0, 2**32 - 1)
            if split and source_z != z:
                properties["sourceZ"] = source_z
            kind = "Monster" if creature.tag == "monster" else "NPC"
            spawn.creatures.append(Location(position, name, kind, properties))
        result.append(spawn)
    return result


def load_zones(path: Path, warn: Warn) -> dict[int, str]:
    result = {}
    for node in xml_root(path, "zones"):
        if node.tag != "zone":
            warn(f"{path}: ignoring unsupported <{node.tag}> in <zones>")
            continue
        zone_id = integer(path, node, "zoneid", 1, 65535)
        if zone_id in result:
            raise FormatError(f"{path}: duplicate zone ID {zone_id}")
        result[zone_id] = node.get("name", "")
    return result


def load_houses(path: Path, warn: Warn) -> tuple[list[Location], list[Properties]]:
    entries = []
    houses_without_entry = []
    house_ids = set()
    for node in xml_root(path, "houses"):
        if node.tag != "house":
            warn(f"{path}: ignoring unsupported <{node.tag}> in <houses>")
            continue
        house_id = integer(path, node, "houseid", 1, 2**32 - 1)
        if house_id in house_ids:
            raise FormatError(f"{path}: duplicate house ID {house_id}")
        house_ids.add(house_id)
        name = node.get("name") or f"House {house_id}"
        props: Properties = {"houseId": house_id}
        for key, name_in_tmx in (("rent", "rent"), ("townid", "townId"), ("size", "size")):
            if key in node.attrib:
                props[name_in_tmx] = integer(path, node, key, 0, 2**32 - 1)
        if "guildhall" in node.attrib:
            value = node.attrib["guildhall"].casefold()
            if value not in ("0", "1", "false", "true", "no", "yes"):
                raise FormatError(f"{path}: invalid guildhall value for house {house_id}")
            props["guildHall"] = value in ("1", "true", "yes")
        entry_attributes = ("entryx", "entryy", "entryz")
        if any(key in node.attrib for key in entry_attributes):
            position = (
                integer(path, node, "entryx", 0, 65535),
                integer(path, node, "entryy", 0, 65535),
                integer(path, node, "entryz", 0, 255),
            )
            if position != (0, 0, 0):
                entries.append(Location(position, name, "HouseEntry", props))
                continue
        houses_without_entry.append({"name": name, **props})
    return entries, houses_without_entry
