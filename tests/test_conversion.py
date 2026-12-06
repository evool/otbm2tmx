import base64
import io
import json
import struct
import tempfile
import unittest
import zlib
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from xml.etree import ElementTree as ET

from otbm2tmx.__main__ import main
from otbm2tmx.art import Appearance, Sprites
from otbm2tmx.binary import FormatError
from otbm2tmx.otbm import Item, load_map


def pack(layout, *values):
    return struct.pack("<" + layout, *values)


def string(value):
    raw = value.encode("utf-8")
    return pack("H", len(raw)) + raw


def node(kind, data=b"", *children):
    escaped = bytearray()
    for byte in bytes([kind]) + data:
        if byte >= 253:
            escaped.append(253)
        escaped.append(byte)
    return b"\xfe" + escaped + b"".join(children) + b"\xff"


def item(server_id, attributes=b"", *contents):
    return node(6, pack("H", server_id) + attributes, *contents)


def file_map(header, *nodes, catalog_minor=20):
    return b"OTBM" + node(0, pack("IHHII", 2, 600, 600, 3, catalog_minor),
                          node(2, header, *nodes))


def catalog_item(group, server_id, client_id, name=b"", *, flags=0, top_order=None):
    data = pack("IBHHBHH", flags, 0x10, 2, server_id, 0x11, 2, client_id)
    if name:
        data += pack("BH", 0x12, len(name)) + name
    if top_order is not None:
        data += pack("BHB", 0x2B, 1, top_order)
    return node(group, data)


def fixture_catalog(chest_name=b"", *, catalog_minor=20):
    version = pack("IBHIII", 0, 1, 140, 3, catalog_minor, 1) + bytes(128)
    return b"OTBI" + node(0, version, catalog_item(1, 100, 100),
                          catalog_item(2, 253, 101, chest_name), catalog_item(0, 254, 102))


def fixture_dat(signature=0x4C2C7993):
    ground = pack("BHB", 0, 150, 255) + pack("7BH", 1, 1, 1, 1, 1, 1, 1, 1)
    chest = pack("BHHB", 24, 4, 8, 255) + pack("8BHH", 2, 1, 64, 1, 1, 1, 1, 1, 1, 2)
    second = b"\xff" + pack("7BH", 1, 1, 1, 1, 1, 1, 1, 2)
    return pack("IHHHH", signature, 102, 0, 0, 0) + ground + chest + second


def fixture_spr(first_color=(0, 180, 90), second_color=(255, 0, 210)):
    def sprite(color):
        run = pack("HHBBB", 1, 1, *color)
        return b"\xff\0\xff" + pack("H", len(run)) + run

    first, second = sprite(first_color), sprite(second_color)
    return pack("IHII", 0x4C220594, 2, 14, 14 + len(first)) + first + second


def properties(element):
    return {
        prop.attrib["name"]: (prop.get("type", "string"), prop.get("value", prop.text))
        for prop in element.findall("properties/property")
    }


class ConversionTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.map = self.directory / "fixture.otbm"
        self.output = self.directory / "export"
        self.dat = self.directory / "Tibia.dat"
        self.spr = self.directory / "Tibia.spr"
        self.otb = self.directory / "items.otb"
        self.otb.write_bytes(fixture_catalog())
        self.dat.write_bytes(fixture_dat())
        self.spr.write_bytes(fixture_spr())

    def run_cli(self, *overrides, client_dir=None):
        if client_dir is None:
            client_args = ["--dat", str(self.dat), "--spr", str(self.spr)]
        else:
            client_args = ["--client-dir", str(client_dir)]
        arguments = [
            str(self.map), "--items-otb", str(self.otb), *client_args,
            "--output", str(self.output), *overrides,
        ]
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(arguments)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_floor_offsets_preserve_local_positions_and_group_order(self):
        header = b"\x0b" + string("spawn.xml") + b"\x0d" + string("house.xml")
        tile = node(5, pack("BBBH", 1, 2, 9, 100), item(253))
        areas = [node(4, pack("HHB", 256, 512, z), tile) for z in (0, 7, 15, 6, 8)]
        self.map.write_bytes(file_map(header, *areas))
        (self.directory / "spawn.xml").write_text(
            '<spawns><spawn centerx="257" centery="514" centerz="8" radius="1"/></spawns>',
            encoding="utf-8",
        )
        (self.directory / "house.xml").write_text(
            '<houses><house houseid="1" name="House" entryx="257" entryy="514" entryz="6"/></houses>',
            encoding="utf-8",
        )
        code, _, stderr = self.run_cli()
        self.assertEqual(code, 0, stderr)

        root = ET.parse(self.output / "fixture.tmx").getroot()
        groups = root.findall("group")
        self.assertEqual([group.get("name") for group in groups], ["Z=15", "Z=8", "Z=7", "Z=6", "Z=0"])
        self.assertEqual([group.get("visible") for group in groups], ["0", "0", "1", "0", "0"])
        for group, offset in zip(groups, (256, 32, 0, -32, -224), strict=True):
            self.assertEqual((group.get("offsetx"), group.get("offsety")), (str(offset), str(offset)))
            chunk = group.find("layer[@name='Ground']/data/chunk")
            self.assertEqual((chunk.get("x"), chunk.get("y")), ("256", "512"))
            obj = group.find("objectgroup[@name='Items'][@draworder='index']/object")
            self.assertEqual((obj.get("x"), obj.get("y")), ("8256", "16480"))
        spawn = root.find("group[@name='Z=8']/objectgroup[@name='Spawn areas']/object")
        self.assertEqual((spawn.get("x"), spawn.get("y")), ("8192", "16416"))
        house = root.find("group[@name='Z=6']/objectgroup[@name='House entries']/object")
        self.assertEqual((house.get("x"), house.get("y")), ("8240", "16464"))

    def test_map_stacks_companions_properties_and_relative_art(self):
        header = b"\x01" + string("Autogenerated fixture") + b"\x0b" + string("spawn.xml")
        header += b"\x0d" + string("house.xml")
        unknown = b"\xf1\xfd\xfe\xff"
        chest = item(253, b"\x04" + pack("H", 65534) + unknown,
                     item(253, b"\x0f\x02", item(254, b"\x06" + string("Note\n<&>"))))
        teleport = item(254, b"\x08" + pack("HHB", 45, 54, 6))
        tile = node(14, pack("BBIBIBH", 1, 2, 500, 3, 0x8000000D, 9, 100), chest, teleport)
        normal = node(5, pack("BBBH", 2, 2, 9, 100), item(253))
        area = node(4, pack("HHB", 256, 512, 7), tile, normal)
        lower = node(4, pack("HHB", 256, 512, 8), node(5, pack("BBBIBH", 1, 2, 3, 0x10, 9, 100)))
        towns = node(12, b"", node(13, pack("I", 3) + string("A town") + pack("HHB", 257, 514, 7)))
        landmarks = node(15, b"", node(16, string("A point") + pack("HHB", 257, 514, 8)))
        self.map.write_bytes(file_map(header, area, lower, towns, landmarks))
        (self.directory / "spawn.xml").write_text(
            '<spawns><spawn centerx="257" centery="514" centerz="7" radius="2">'
            '<monster name="A &amp; B" x="1" y="-1" z="7" spawntime="60"/>'
            '<npc name="Someone" x="0" y="0" direction="2"/>'
            '</spawn></spawns>', encoding="utf-8",
        )
        (self.directory / "house.xml").write_text(
            '<houses><house houseid="500" name="House" entryx="257" entryy="514" entryz="7"'
            ' rent="25" guildhall="true"/><house houseid="501" name="Empty"/></houses>',
            encoding="utf-8",
        )
        code, stdout, stderr = self.run_cli()
        self.assertEqual(code, 0, stderr)
        self.assertIn("2 floors, 3 tiles, 6 placed items (3 tile objects), 2 container items", stdout)
        self.assertIn("item 253 at (257, 514, 7)", stderr)

        root = ET.parse(self.output / "fixture.tmx").getroot()
        # Tiled draws the later group on top when both floors are visible.
        lower, level = root.findall("group")
        self.assertEqual((level.get("name"), level.get("visible")), ("Z=7", "1"))
        self.assertEqual((lower.get("name"), lower.get("visible")), ("Z=8", "0"))
        self.assertEqual([layer.get("name") for layer in level if layer.tag != "properties"][:2],
                         ["Ground", "Items"])
        chest, teleport_object = level.findall("objectgroup[@name='Items']/object[@x='8256']")
        self.assertEqual((chest.get("x"), chest.get("y")), ("8256", "16480"))
        self.assertEqual((chest.get("width"), chest.get("height")), ("64", "32"))
        props = properties(chest)
        self.assertEqual(props["actionId"], ("int", "65534"))
        self.assertEqual(props["stackLevel"], ("int", "1"))
        self.assertEqual(base64.b64decode(props["otbmRawAttributes"][1]), unknown)
        contents = json.loads(props["contents"][1])
        self.assertEqual(contents[0]["count"], 2)
        self.assertEqual(contents[0]["contents"][0]["text"], "Note\n<&>")
        self.assertEqual(properties(teleport_object)["destinationY"], ("int", "54"))
        self.assertEqual(teleport_object.get("name"), "")

        ground = level.find("layer[@name='Ground']/data/chunk")
        self.assertEqual((ground.get("x"), ground.get("y")), ("256", "512"))
        ground_gids = struct.unpack("<256I", zlib.decompress(base64.b64decode(ground.text)))
        self.assertEqual(sum(bool(gid) for gid in ground_gids), 2)
        self.assertTrue(ground_gids[2 * 16 + 1])
        all_tiles = {}
        for link in root.findall("tileset"):
            tsx = ET.parse(self.output / link.get("source")).getroot()
            for tile_def in tsx.findall("tile"):
                image = tile_def.find("image")
                self.assertTrue((self.output / image.get("source")).is_file())
                gid = int(link.get("firstgid")) + int(tile_def.get("id"))
                all_tiles[gid] = (tsx, tile_def)
        tsx, tile_def = all_tiles[int(chest.get("gid"))]
        self.assertEqual(properties(tile_def)["serverId"], ("int", "253"))
        self.assertEqual(properties(tile_def)["clientId"], ("int", "101"))
        self.assertEqual(tsx.get("objectalignment"), "bottomright")
        self.assertEqual(tsx.find("tileoffset").attrib, {"x": "-4", "y": "-8"})
        spawn = level.find(".//object[@type='Spawn']")
        monster = level.find(".//object[@type='Monster']")
        self.assertEqual(spawn.get("name"), "")
        self.assertEqual(properties(monster)["spawn"], ("object", spawn.get("id")))
        self.assertEqual((monster.get("x"), monster.get("y")), ("8272", "16432"))
        self.assertEqual(monster.get("name"), "A & B")
        self.assertEqual(level.find(".//object[@type='NPC']").get("name"), "Someone")
        metadata = properties(level.find(".//object[@type='Tile']"))
        self.assertEqual(metadata, {
            "tileFlags": ("string", str(0x8000000D)),
            "protectionZone": ("bool", "true"), "noPvpZone": ("bool", "true"),
            "noLogout": ("bool", "true"), "pvpZone": ("bool", "false"),
            "houseId": ("int", "500"),
        })
        self.assertEqual(properties(lower.find(".//object[@type='Tile']")), {
            "tileFlags": ("int", "16"),
            "protectionZone": ("bool", "false"), "noPvpZone": ("bool", "false"),
            "noLogout": ("bool", "false"), "pvpZone": ("bool", "true"),
        })
        house = level.find(".//object[@type='HouseEntry']")
        self.assertEqual(house.get("name"), "House")
        self.assertEqual(properties(house)["guildHall"], ("bool", "true"))
        self.assertEqual(level.find(".//object[@type='Town']").get("name"), "A town")
        self.assertEqual(lower.find(".//object[@type='Waypoint']").get("name"), "A point")
        self.assertEqual(json.loads(properties(root)["housesWithoutEntry"][1])[0]["houseId"], 501)

    def test_client_directory_and_catalog_names_in_tileset(self):
        client = self.directory / "Client folder"
        client.mkdir()
        (client / "Tibia.dat").write_bytes(fixture_dat())
        (client / "Tibia.spr").write_bytes(fixture_spr())
        self.otb.write_bytes(fixture_catalog(b"Chest & crate\0"))
        tile = node(5, pack("BB", 1, 2), item(253), item(254))
        self.map.write_bytes(file_map(b"", node(4, pack("HHB", 0, 0, 7), tile)))
        code, _, stderr = self.run_cli(client_dir=client)
        self.assertEqual(code, 0, stderr)
        root = ET.parse(self.output / "fixture.tmx").getroot()
        objects = root.findall(".//objectgroup[@name='Items']/object")
        self.assertEqual([obj.get("name") for obj in objects], ["", ""])
        tiles = {}
        for link in root.findall("tileset"):
            tsx = ET.parse(self.output / link.get("source")).getroot()
            for tile_def in tsx.findall("tile"):
                gid = int(link.get("firstgid")) + int(tile_def.get("id"))
                tiles[gid] = properties(tile_def)
        chest, other = (tiles[int(obj.get("gid"))] for obj in objects)
        self.assertEqual(chest["itemName"], ("string", "Chest & crate"))
        self.assertEqual(chest["serverId"], ("int", "253"))
        self.assertEqual(chest["clientId"], ("int", "101"))
        self.assertNotIn("itemName", other)

    def test_original_860_dat_and_otb_3_19_keep_the_standard_conversion(self):
        tile = node(5, pack("BBBH", 1, 2, 9, 100), item(253))
        area = node(4, pack("HHB", 0, 0, 7), tile)
        self.map.write_bytes(file_map(b"", area, catalog_minor=19))
        self.otb.write_bytes(fixture_catalog(catalog_minor=19))
        self.dat.write_bytes(fixture_dat(0x4C28B721))

        code, _, stderr = self.run_cli()
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stderr, "")
        root = ET.parse(self.output / "fixture.tmx").getroot()
        self.assertEqual(properties(root)["otbmVersion"], ("int", "2"))
        self.assertEqual(properties(root)["otbMinorVersion"], ("int", "19"))

    def test_rejects_mixed_and_incomplete_client_options(self):
        base = [str(self.map), "--items-otb", str(self.otb), "--output", str(self.output)]
        for extra, error in [
            (["--client-dir", str(self.directory), "--spr", str(self.spr)], "cannot be combined"),
            (["--dat", str(self.dat)], "provide --client-dir or both --dat and --spr"),
        ]:
            output = io.StringIO()
            with self.subTest(extra=extra), redirect_stderr(output):
                with self.assertRaises(SystemExit) as exc:
                    main([*base, *extra])
                self.assertEqual(exc.exception.code, 2)
                self.assertIn(error, output.getvalue())

    def test_exports_catalog_flags_and_dat_properties_on_base_tiles(self):
        version = pack("IBHIII", 0, 1, 140, 3, 20, 1) + bytes(128)
        self.otb.write_bytes(b"OTBI" + node(
            0, version, catalog_item(1, 100, 100),
            catalog_item(2, 253, 101, flags=0x20C5, top_order=0),
            catalog_item(0, 254, 102, flags=0x0002),
        ))
        sprite = pack("7BH", 1, 1, 1, 1, 1, 1, 1, 1)
        ground = pack("BHB", 0, 0, 255) + sprite
        chest = pack("BBBHHBHHBHB", 1, 2, 21, 0, 42, 24, 0, 0, 25, 0, 255) + sprite
        top = bytes([3, 255]) + sprite
        self.dat.write_bytes(pack("IHHHH", 0x4C2C7993, 102, 0, 0, 0) + ground + chest + top)
        tile = node(5, pack("BBBH", 0, 0, 9, 100), item(253), item(254))
        self.map.write_bytes(file_map(b"", node(4, pack("HHB", 0, 0, 7), tile)))
        code, _, stderr = self.run_cli()
        self.assertEqual(code, 0, stderr)

        root = ET.parse(self.output / "tiles-01.tsx").getroot()
        ground, chest, top = [properties(tile_def) for tile_def in root.findall("tile")]
        self.assertEqual(ground["ground"], ("bool", "true"))
        self.assertEqual(ground["container"], ("bool", "false"))
        self.assertEqual(ground["groundSpeed"], ("int", "0"))
        self.assertNotIn("otbTopOrder", ground)
        self.assertEqual(chest, {
            "serverId": ("int", "253"), "clientId": ("int", "101"),
            "ground": ("bool", "false"), "container": ("bool", "true"),
            "blockSolid": ("bool", "true"), "blockProjectile": ("bool", "false"),
            "blockPathfind": ("bool", "true"), "moveable": ("bool", "true"),
            "stackable": ("bool", "true"), "alwaysOnTop": ("bool", "true"),
            "groundBorder": ("bool", "true"), "onBottom": ("bool", "true"),
            "onTop": ("bool", "false"), "otbTopOrder": ("int", "0"),
            "variantX": ("int", "0"), "variantY": ("int", "0"), "variantZ": ("int", "0"),
            "spriteIds": ("string", "[[1]]"), "elevation": ("int", "0"),
            "displacementX": ("int", "0"), "displacementY": ("int", "0"),
            "lightLevel": ("int", "0"), "lightColor": ("int", "42"),
        })
        self.assertEqual(top["blockProjectile"], ("bool", "true"))
        self.assertEqual(top["onTop"], ("bool", "true"))
        for flag in ("onBottom", "groundBorder", "alwaysOnTop"):
            self.assertEqual(top[flag], ("bool", "false"))
        for optional in ("groundSpeed", "otbTopOrder", "displacementX", "elevation", "lightLevel"):
            self.assertNotIn(optional, top)

    def test_refuses_existing_output_and_rolls_back_bad_art(self):
        self.map.write_bytes(file_map(b"", node(4, pack("HHB", 0, 0, 7),
                                                node(5, pack("BB", 1, 2), item(253)))))
        self.output.mkdir()
        marker = self.output / "marker"
        marker.write_text("keep", encoding="utf-8")
        code, _, stderr = self.run_cli()
        self.assertEqual((code, marker.read_text(encoding="utf-8")), (1, "keep"))
        self.assertIn("output already exists", stderr)
        self.output = self.directory / "failed-output"
        self.spr.write_bytes(fixture_spr()[:-1])
        code, _, stderr = self.run_cli()
        self.assertEqual(code, 1)
        self.assertIn("sprite 2", stderr)
        self.assertFalse(self.output.exists())
        self.assertEqual(list(self.directory.glob(".otbm2tmx-*")), [])

    def test_exports_animation_for_each_variant_and_uses_base_gids(self):
        ground = pack("BHB7BH", 0, 150, 255, 1, 1, 1, 1, 1, 1, 1, 1)
        # Two side-by-side sprites per variant, with frame 2 repeating frame 0.
        chest = pack(
            "BHHB8B12H", 24, 4, 8, 255, 2, 1, 64, 1, 2, 1, 1, 3,
            1, 2, 2, 1,
            2, 1, 1, 2,
            1, 2, 2, 1,
        )
        self.dat.write_bytes(pack("IHHHH", 0x4C2C7993, 101, 0, 0, 0) + ground + chest)
        normal_tiles = [node(5, pack("BBBH", x, 0, 9, 100), item(253)) for x in (0, 1)]
        object_tile = node(5, pack("BBBH", 2, 0, 9, 100), item(253, b"\x04" + pack("H", 42)))
        self.map.write_bytes(
            file_map(b"", node(4, pack("HHB", 0, 0, 7), *normal_tiles, object_tile))
        )
        code, _, stderr = self.run_cli()
        self.assertEqual(code, 0, stderr)

        root = ET.parse(self.output / "fixture.tmx").getroot()
        animated_link, ground_link = root.findall("tileset")
        tsx = ET.parse(self.output / animated_link.attrib["source"]).getroot()
        tile_defs = tsx.findall("tile")
        self.assertEqual(tsx.attrib["tilecount"], "6")
        self.assertEqual([int(tile.attrib["id"]) for tile in tile_defs], list(range(6)))
        self.assertEqual(int(ground_link.attrib["firstgid"]), 7)
        self.assertEqual(tsx.find("tileoffset").attrib, {"x": "-4", "y": "-8"})
        ground_tsx = ET.parse(self.output / ground_link.attrib["source"]).getroot()
        self.assertIsNone(ground_tsx.find("tile/animation"))

        images = []
        expected_sprites = ([[1, 2], [2, 1], [1, 2]], [[2, 1], [1, 2], [2, 1]])
        for variant, base in enumerate(tile_defs[:2]):
            props = properties(base)
            self.assertEqual(props["serverId"], ("int", "253"))
            self.assertEqual(props["clientId"], ("int", "101"))
            self.assertEqual(props["variantX"], ("int", str(variant)))
            self.assertEqual(props["spriteIds"][0], "string")
            self.assertEqual(json.loads(props["spriteIds"][1]), expected_sprites[variant])
            frames = base.findall("animation/frame")
            frame_ids = [int(frame.attrib["tileid"]) for frame in frames]
            self.assertEqual(frame_ids, [variant, 2 + variant * 2, 3 + variant * 2])
            self.assertEqual([frame.attrib["duration"] for frame in frames], ["500"] * 3)
            cycle = []
            for frame_id in frame_ids:
                image = tile_defs[frame_id].find("image")
                self.assertEqual((image.attrib["width"], image.attrib["height"]), ("64", "32"))
                cycle.append((self.output / image.attrib["source"]).read_bytes())
            images.append(cycle)
        self.assertTrue(all(tile.find("properties") is None for tile in tile_defs[2:]))
        self.assertNotEqual(images[0][0], images[0][1])
        self.assertEqual(images[0][0], images[0][2])
        self.assertEqual(images[1], [images[0][1], images[0][0], images[0][1]])

        items = root.find(".//objectgroup[@name='Items']")
        self.assertEqual(items.attrib["draworder"], "index")
        first, second, annotated = items.findall("object")
        self.assertEqual([int(obj.attrib["gid"]) for obj in (first, second, annotated)], [1, 2, 1])
        self.assertEqual(properties(annotated)["actionId"], ("int", "42"))

    def test_orders_items_and_keeps_plain_first_ground_on_tile_layer(self):
        tagged = b"\x04" + pack("H", 42)

        def tile(x, y, *items):
            return node(5, pack("BB", x, y), *items)

        upper = node(
            4, pack("HHB", 0, 0, 7),
            tile(7, 2, item(253, tagged)),
            tile(6, 2, item(253, tagged)),
            tile(4, 2, item(100), item(253)),
            tile(3, 2, item(100), item(253), item(254, tagged), item(100)),
            tile(8, 1, item(253)),
            tile(5, 2, item(100, tagged)),
        )
        lower = node(4, pack("HHB", 0, 0, 8), tile(1, 1, item(100)))
        self.map.write_bytes(file_map(b"", upper, lower))
        code, stdout, stderr = self.run_cli()
        self.assertEqual(code, 0, stderr)
        self.assertIn("11 placed items (8 tile objects)", stdout)

        root = ET.parse(self.output / "fixture.tmx").getroot()
        upper, lower = root.find("group[@name='Z=7']"), root.find("group[@name='Z=8']")
        self.assertEqual([layer.attrib["name"] for layer in upper if layer.tag != "properties"],
                         ["Ground", "Items"])
        self.assertIsNone(lower.find("objectgroup[@name='Items']"))
        ground = upper.find("layer[@name='Ground']/data/chunk")
        gids = struct.unpack("<256I", zlib.decompress(base64.b64decode(ground.text)))
        self.assertEqual([index for index, gid in enumerate(gids) if gid], [35, 36])

        items = upper.find("objectgroup[@name='Items']")
        self.assertEqual(items.attrib["draworder"], "index")
        self.assertTrue(all(obj.get("name") == "" for obj in items.findall("object")))
        order = [
            (int(properties(obj)["stackLevel"][1]), int(obj.attrib["x"]) // 32 - 1,
             int(obj.attrib["y"]) // 32 - 1)
            for obj in items.findall("object")
        ]
        self.assertEqual(order, [
            (3, 3, 2), (1, 3, 2), (2, 3, 2), (1, 4, 2),
            (0, 5, 2), (1, 6, 2), (1, 7, 2), (1, 8, 1),
        ])

    def test_orders_dat_passes_before_overlapping_sprite_from_next_cell(self):
        version = pack("IBHIII", 0, 1, 140, 3, 20, 1) + bytes(128)
        entries = [catalog_item(1, 100, 100)]
        entries.extend(catalog_item(0, item_id, item_id) for item_id in range(101, 106))
        self.otb.write_bytes(b"OTBI" + node(0, version, *entries))
        small = pack("7BH", 1, 1, 1, 1, 1, 1, 1, 1)
        ground = pack("BHB", 0, 150, 255) + small
        top, border, bottom, common = (
            tags + small for tags in (b"\x03\xff", b"\x01\xff", b"\x02\xff", b"\xff")
        )
        tree = pack("BBHHB8B4H", 2, 24, 4, 8, 255, 2, 2, 64, 1, 1, 1, 1, 1, 2, 2, 2, 2)
        self.dat.write_bytes(pack("IHHHH", 0x4C2C7993, 105, 0, 0, 0)
                             + ground + top + border + bottom + common + tree)
        later = node(5, pack("BBBH", 3, 2, 9, 100), item(105))
        earlier = node(
            5, pack("BBBH", 2, 2, 9, 100), item(101), item(104), item(103), item(102),
            item(104, b"\x04" + pack("H", 42)), item(101),
        )
        self.map.write_bytes(file_map(b"", node(4, pack("HHB", 0, 0, 7), later, earlier)))
        code, _, stderr = self.run_cli()
        self.assertEqual(code, 0, stderr)

        root = ET.parse(self.output / "fixture.tmx").getroot()
        layer = root.find(".//objectgroup[@name='Items']")
        self.assertEqual(layer.get("draworder"), "index")
        objects = layer.findall("object")
        self.assertEqual([properties(obj)["stackLevel"][1] for obj in objects],
                         ["4", "3", "2", "5", "1", "6", "1"])
        self.assertEqual(properties(objects[3])["actionId"], ("int", "42"))
        self.assertEqual([obj.get("x") for obj in objects], ["96"] * 6 + ["128"])
        self.assertEqual((objects[-1].get("width"), objects[-1].get("height")), ("64", "64"))
        first_tileset = ET.parse(self.output / root.find("tileset").get("source")).getroot()
        self.assertEqual(first_tileset.find("tileoffset").attrib, {"x": "-4", "y": "-8"})

    def test_promotes_spilling_ground_and_reuses_sprites_at_different_elevations(self):
        version = pack("IBHIII", 0, 1, 140, 3, 20, 1) + bytes(128)
        entries = [catalog_item(1 if client_id in (100, 101, 104) else 0, client_id, client_id)
                   for client_id in range(100, 105)]
        self.otb.write_bytes(b"OTBI" + node(0, version, *entries))
        small = pack("7BH", 1, 1, 1, 1, 1, 1, 1, 1)
        ground = pack("BHBHB", 0, 150, 25, 6, 255) + small
        rock = pack("BHB8B4H", 0, 0, 255, 2, 2, 64, 1, 1, 1, 1, 1, 0, 0, 0, 1)
        support = pack("BHB", 25, 8, 255) + small
        lamp = pack("BHHB8B8H", 24, 4, 8, 255, 2, 2, 64, 1, 1, 1, 1, 2,
                    1, 0, 0, 0, 2, 0, 0, 0)
        shifted_ground = pack("BHBHHB", 0, 150, 24, 0, 5, 255) + small
        self.dat.write_bytes(pack("IHHHH", 0x4C2C7993, 104, 0, 0, 0)
                             + ground + rock + support + lamp + shifted_ground)
        raised = node(5, pack("BBBH", 2, 2, 9, 100), item(102), item(103))
        flat = node(5, pack("BBBH", 3, 3, 9, 101), item(103))
        shifted = node(5, pack("BBBH", 4, 4, 9, 104))
        self.map.write_bytes(file_map(b"", node(4, pack("HHB", 0, 0, 7), flat, raised, shifted)))
        code, _, stderr = self.run_cli()
        self.assertEqual(code, 0, stderr)

        root = ET.parse(self.output / "fixture.tmx").getroot()
        tiles = {}
        for ref in root.findall("tileset"):
            tsx = ET.parse(self.output / ref.get("source")).getroot()
            self.assertEqual(tsx.get("objectalignment"), "bottomright")
            tile_offset = tsx.find("tileoffset")
            offset = (0, 0) if tile_offset is None else (int(tile_offset.get("x")), int(tile_offset.get("y")))
            for tile in tsx.findall("tile"):
                tiles[int(ref.get("firstgid")) + int(tile.get("id"))] = tile, tsx, offset
        chunk = root.find("group/layer[@name='Ground']/data/chunk")
        gids = struct.unpack("<256I", zlib.decompress(base64.b64decode(chunk.text)))
        self.assertEqual([index for index, gid in enumerate(gids) if gid], [34])
        self.assertEqual(properties(tiles[gids[34]][0])["serverId"], ("int", "100"))

        layer = root.find("group/objectgroup[@name='Items']")
        self.assertEqual(layer.get("draworder"), "index")
        objects = layer.findall("object")
        object_tiles = [tiles[int(obj.get("gid"))] for obj in objects]
        self.assertEqual([properties(tile)["serverId"][1] for tile, _, _ in object_tiles],
                         ["102", "103", "101", "103", "104"])
        self.assertEqual([properties(obj)["stackLevel"][1] for obj in objects], ["1", "2", "0", "1", "0"])
        self.assertEqual([(obj.get("x"), obj.get("y")) for obj in objects],
                         [("96", "96"), ("96", "96"), ("128", "128"), ("128", "128"), ("160", "160")])
        self.assertEqual([offset for _, _, offset in object_tiles], [(-6, -6), (-18, -22), (0, 0), (-4, -8), (0, -5)])
        self.assertEqual((objects[2].get("width"), objects[2].get("height")), ("64", "64"))

        rock_png = (self.output / object_tiles[2][0].find("image").get("source")).read_bytes()
        idat = rock_png.index(b"IDAT")
        size = int.from_bytes(rock_png[idat - 4:idat], "big")
        rgba = zlib.decompress(rock_png[idat + 4:idat + 4 + size])
        opaque = [(x, y) for y in range(64) for x in range(64) if rgba[y * 257 + x * 4 + 4]]
        self.assertEqual(opaque, [(1, 0)])

        self.assertNotEqual(objects[1].get("gid"), objects[3].get("gid"))
        for tile, tsx, _ in (object_tiles[1], object_tiles[3]):
            frames = tile.findall("animation/frame")
            self.assertEqual([f.get("duration") for f in frames], ["500", "500"])
            self.assertEqual([tsx.find(f"tile[@id='{f.get('tileid')}']/image").get("source") for f in frames],
                             ["tiles/103-0-0-0.png", "tiles/103-0-0-0-f1.png"])

    def test_diagnostics_for_missing_assets_and_companions(self):
        self.map.write_bytes(file_map(b"\x0b" + string("missing.xml")))
        code, _, stderr = self.run_cli("--spawns", str(self.directory / "explicit.xml"))
        self.assertEqual(code, 1)
        self.assertIn("explicit.xml", stderr)
        code, _, stderr = self.run_cli()
        self.assertEqual(code, 0)
        self.assertIn("missing.xml: companion XML file was not found", stderr)
        self.output = self.directory / "unknown-item"
        tile = node(5, pack("BB", 1, 2), item(9999))
        self.map.write_bytes(file_map(b"", node(4, pack("HHB", 10, 20, 7), tile)))
        code, _, stderr = self.run_cli()
        self.assertEqual(code, 1)
        self.assertIn("9999 at (11, 22, 7)", stderr)
        self.assertFalse(self.output.exists())

    def test_reports_truncated_binary_data(self):
        self.map.write_bytes(file_map(b"")[:-1])
        with self.assertRaisesRegex(FormatError, "truncated"):
            load_map(self.map, self.fail)
        malformed = node(5, pack("BB", 1, 2), item(253, b"\x04\x00"))
        self.map.write_bytes(file_map(b"", node(4, pack("HHB", 0, 0, 7), malformed)))
        with self.assertRaisesRegex(FormatError, r"1, 2, 7.*truncated"):
            load_map(self.map, self.fail)
        self.map.write_bytes(file_map(b""))
        self.dat.write_bytes(fixture_dat()[:-1])
        code, _, stderr = self.run_cli()
        self.assertEqual(code, 1)
        self.assertIn("Tibia.dat, item 102", stderr)

    def test_sprite_transparency_and_bottom_right_piece_order(self):
        reader = Sprites(self.spr)
        definition = Appearance(2, 1, 1, (1, 1, 1), (0, 0), frozenset(), (1, 2))
        rgba = reader.composite(definition, (0, 0, 0))
        self.assertEqual(rgba[:4], b"\0" * 4)
        self.assertEqual(rgba[4:8], bytes((255, 0, 210, 255)))
        self.assertEqual(rgba[33 * 4:34 * 4], bytes((0, 180, 90, 255)))

    def test_position_stack_fluid_and_hook_patterns(self):
        def appearance(flags, patterns):
            return Appearance(1, 1, 1, patterns, (0, 0), frozenset(flags), ())

        position = (19, 17, 7)
        self.assertEqual(appearance([], (4, 3, 2)).variant(Item(1), position, set()), (3, 2, 1))
        self.assertEqual(appearance([5], (4, 2, 1)).variant(
            Item(1, {"count": 25}), position, set()), (2, 1, 0))
        self.assertEqual(appearance([10], (4, 2, 1)).variant(
            Item(1, {"count": 11}), position, set()), (3, 0, 0))
        hanging = appearance([17], (3, 1, 1))
        self.assertEqual(hanging.variant(Item(1), position, {18, 19}), (1, 0, 0))
        self.assertEqual(hanging.variant(Item(1), position, {19}), (2, 0, 0))


if __name__ == "__main__":
    unittest.main()
