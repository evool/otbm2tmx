# otbm2tmx

Convert an OTBM v2 map with classic Tibia 8.60 graphics into an editable Tiled map.

## Requirements

- Python 3.12 or newer. The converter uses the Python standard library.
- An OTBM v2 map.
- A classic Tibia 8.60 client directory containing `Tibia.dat` and `Tibia.spr`.
- A local `items.otb` matching the map (catalog version 3.19 or 3.20). Use the original server catalog for a map with custom item IDs.

otbm2tmx supports classic Tibia 8.60 and has been tested with that client. The converter runs independently of Remere’s Map Editor.

## Convert a map

Run this from the repository root, using the paths to your local files.

```powershell
python -m otbm2tmx "otbm map/otbm-map.otbm" --client-dir "C:/Tibia860" --items-otb "C:/OpenTibia/data/items/items.otb" --output "out/otbm-map"
```

If the client files are in different directories, supply `--dat path/to/Tibia.dat` and `--spr path/to/Tibia.spr` in place of `--client-dir`.

Open `out/otbm-map/otbm-map.tmx` in Tiled. The TMX, TSX, and PNG files use relative paths. Keep the whole output directory together when moving or copying the export. Choose a new output directory for each conversion.

The converter looks for the spawn and house XML filenames from the OTBM header next to the input map. Use `--spawns path/to/spawn.xml` or `--houses path/to/house.xml` to override those paths. Missing header-referenced files produce a warning. A missing explicit override or malformed input produces an error.

## Work with the map in Tiled

- All floors use the source tile coordinates on a 32 × 32 pixel grid. The Layers panel groups them by `Z`, with smaller `Z` values above larger ones. The converter initially shows floor 7 when present, otherwise the floor with the most tiles.
- Paint the `Ground` tile layer and edit items in the floor's `Items` object layer. Its manual draw order follows OTClient's diagonals (increasing X + Y, then X) using the source cells. Within a cell, the DAT draw passes are ground, borders, bottom items, ordinary items, and top items. Items within each pass follow their OTBM stack order. Ground with instance data also appears in `Items`. Select an object to edit its Custom Properties or use Shift plus an arrow key with the Select Objects tool to move it by one tile.
- Item objects, spawn areas, and tile metadata have empty names to keep the canvas clear. Monsters, NPCs, house entries, towns, and waypoints retain their names. Select an item to see its inherited `serverId`, `clientId`, and catalog `itemName` when available.
- Multi-frame Tibia artwork plays in a loop at 500 ms per frame, matching the classic Remere’s Map Editor default. Use **View → Show Tile Animations** in Tiled to toggle the preview.
- Toggle `Spawn areas`, `Creatures`, `Towns`, `Waypoints`, `House entries` and `Tile metadata` in the Layers panel when they are present. These overlays start hidden. Spawn areas are squares centered on the source cell. Creature positions use the spawn center plus the XML X and Y offsets. The `spawn` property references the area object.

| Where | Properties |
| --- | --- |
| Base TSX tile, from `items.otb` | `serverId`, `clientId`, item groups `ground` and `container`, and flags `moveable`, `stackable`, `blockSolid`, `blockProjectile`, `blockPathfind`, and `alwaysOnTop`. `itemName` and the numeric `otbTopOrder` are included when present. |
| Base TSX tile, from `Tibia.dat` | Client drawing flags `groundBorder`, `onBottom`, and `onTop`. Integer properties `groundSpeed`, `elevation`, `displacementX/Y`, and `lightLevel`/`lightColor` are included when present, including explicit zero values. |
| Base TSX tile, selected appearance | Integer `variantX/Y/Z` identify the rendered DAT pattern. `spriteIds` is a JSON array with one array of SPR IDs per animation frame in DAT order. It retains all sprite parts, including repeated IDs and zero IDs. |
| Item object | `stackLevel` records the position in the source tile's stack (0 for ground). Other properties include `actionId`, `uniqueId`, `text`, `count`, and `destinationX/Y/Z` (three fields). |
| Item object | `contents` holds a JSON array with nested items, their IDs and any instance properties |
| Item object | At the first unknown item attribute, the parser stops decoding that item's attributes, warns with the item and its location, and stores the bytes from that tag onward as Base64 in `otbmRawAttributes`. |
| Tile metadata point | `tileFlags` stores the original OTBM bit mask including unknown bits. `protectionZone`, `noPvpZone`, `noLogout`, and `pvpZone` expose bits 0, 2, 3, and 4 as booleans. `houseId` stores house membership when present. Empty source tiles also get a point. |
| Map | Original dimensions, descriptions, catalog version, and `housesWithoutEntry` JSON for house records without an entry position |

Tile objects inherit the base tile's properties. `onTop` describes the DAT client drawing flag, and `alwaysOnTop` describes the independent OTB catalog flag. Values outside Tiled's signed 32-bit integer range are stored as decimal strings.

## Run the tests

```sh
python -m unittest discover -s tests -v
```

[Tiled TMX format](https://doc.mapeditor.org/en/stable/reference/tmx-map-format/) · [Tiled Custom Properties](https://doc.mapeditor.org/en/stable/manual/custom-properties/) · [Remere’s OTBM format definitions](https://github.com/hampusborgos/rme/blob/master/source/iomap_otbm.h)
