# otbm2tmx

Convert an OTBM map and local Tibia graphics into an editable Tiled map. **Only classic Tibia 8.60 is tested and guaranteed.** Other recognized combinations print an experimental compatibility warning.

## Requirements

- Python 3.12 or newer. Classic clients use the Python standard library.
- An OTBM map with header value `2` (RME calls this OTBM v3).
- A classic Tibia 8.60 client directory containing `Tibia.dat` and `Tibia.spr`.
- A local `items.otb` matching the map (catalog version 3.19 or 3.20). Use the original server catalog for a map with custom item IDs.

The converter runs independently of Remere’s Map Editor.

## Convert a map

Run this from the repository root, using the paths to your local files.

```powershell
python -m otbm2tmx "otbm map/otbm-map.otbm" --client-dir "C:/Tibia860" --items-otb "C:/OpenTibia/data/items/items.otb" --output "out/otbm-map"
```

If the client files are in different directories, supply `--dat path/to/Tibia.dat` and `--spr path/to/Tibia.spr` in place of `--client-dir`.

Open `out/otbm-map/otbm-map.tmx` in Tiled. The TMX, TSX, and PNG files use relative paths. Keep the whole output directory together when moving or copying the export. Choose a new output directory for each conversion.

The converter looks for the spawn and house XML filenames from the OTBM header next to the input map. Use `--spawns path/to/spawn.xml` or `--houses path/to/house.xml` to override those paths. Missing header-referenced files produce a warning. A missing explicit override or malformed input produces an error.

## Experimental inputs

| Input | Formats |
| --- | --- |
| Map | RME OTBM v1–v4 (header values `0`–`3`) and Canary extensions (including header values `4` and `5`) |
| Classic client | Registered DAT/SPR pairs from Tibia 7.10–10.99 |
| Modern client | Tibia 11+ assets with `catalog-content.json`, Protobuf appearances and BMP/LZMA sprite sheets |
| Item catalog | OTB v1–v3 for server IDs, or direct client IDs for maps saved in that format |

For classic clients, the converter uses the DAT and SPR signatures together. Use `--client-version 7.60` to select the layout when the pair is shared or the files have custom signatures. The converter reads `Tibia.otfi` from `--client-dir` when present. Use `--otfi path/to/Tibia.otfi` to select it explicitly. OTFI can configure extended sprite IDs, transparency, frame durations and outfit frame groups. Classic sprite cells are 32 × 32.

For modern assets, install the optional Protobuf dependency with `python -m pip install "protobuf>=5"`. Use `--client-dir` with the directory containing the catalog or its parent if the catalog is in `assets`. Use `--assets-dir` to select the catalog directory explicitly, including when both asset formats are present.

```powershell
python -m otbm2tmx "world/map.otbm" --assets-dir "C:/Tibia/assets" --output "out/canary-map"
```

Provide the matching server catalog with `--items-otb` when the map uses server IDs. Canary maps marked `4.4` in the deprecated catalog fields can use the client appearances directly. For other maps that store client IDs, pass `--client-item-ids` in place of `--items-otb`.

Canary’s separate monster, NPC and zone files are read from the filenames stored in the OTBM header. `--spawns` overrides the combined or monster file.

## Work with the map in Tiled

- All floors use the source tile coordinates on a 32 × 32 pixel grid. The Layers panel groups them by `Z`, with smaller `Z` values above larger ones. Each group shifts by `(Z - 7) × 32` pixels on both axes to reproduce Tibia's floor perspective when several floors are visible. The converter initially shows floor 7 when present, otherwise the floor with the most tiles.
- Paint single-cell ground in the `Ground` tile layer. Ground with a larger image, DAT displacement, or instance data appears in `Items` so it participates in the same draw order as neighboring objects. This manual order follows OTClient's diagonals (increasing X + Y, then X) using the source cells. Within a cell, the DAT draw passes are ground, borders, bottom items, ordinary items, and top items. Items within each pass follow their OTBM stack order.
- Item objects are anchored at the bottom-right corner of their source cell. Their tileset drawing offset combines DAT displacement and the accumulated elevation of preceding items in the OTBM stack at export time. Select an object to edit its Custom Properties or use Shift plus an arrow key with the Select Objects tool to move it by one tile.
- Item objects, spawn areas, and tile metadata have empty names to keep the canvas clear. Monsters, NPCs, house entries, towns, and waypoints retain their names. Select an item to see its inherited `serverId`, `clientId`, and catalog `itemName` when available.
- Multi-frame artwork plays in a loop. Classic Tibia 8.60 uses 500 ms per frame. When a client provides a duration range, the preview uses the minimum. Use **View → Show Tile Animations** in Tiled to toggle the preview.
- Toggle `Spawn areas`, `Creatures`, `Towns`, `Waypoints`, `House entries` and `Tile metadata` in the Layers panel when they are present. These overlays start hidden. Spawn areas with a finite radius are squares centered on the source cell. Creature positions use the spawn center plus the XML X and Y offsets. The `spawn` property references the area object.

| Where | Properties |
| --- | --- |
| Base TSX tile, item definition | `serverId`, `clientId`, item groups `ground` and `container`, and flags `moveable`, `stackable`, `blockSolid`, `blockProjectile`, `blockPathfind`, and `alwaysOnTop`. `itemName` and the numeric `otbTopOrder` are included when present. Maps with direct client IDs derive item definitions from client appearances. |
| Base TSX tile, client appearance | Client drawing flags `groundBorder`, `onBottom`, and `onTop`. Integer properties `groundSpeed`, `elevation`, `displacementX/Y`, and `lightLevel`/`lightColor` are included when present, including explicit zero values. |
| Base TSX tile, selected appearance | Integer `variantX/Y/Z` identify the rendered pattern. `spriteIds` is a JSON array with one array of source sprite IDs per animation frame. It retains all sprite parts, including repeated IDs and zero IDs. |
| Item object | `stackLevel` records the position in the source tile's stack (0 for ground). Other properties include `actionId`, `uniqueId`, `text`, `count`, and `destinationX/Y/Z` (three fields). |
| Item object | `contents` holds a JSON array with nested items, their IDs and any instance properties |
| Item object | `otbmNamedAttributes` stores named attributes with their source types as JSON. At the first unknown item attribute or named attribute type, the parser warns and preserves the remaining attribute bytes in `otbmRawAttributes` as Base64. |
| Tile metadata point | `tileFlags` stores the original OTBM bit mask including unknown bits. `protectionZone`, `noPvpZone`, `noLogout`, and `pvpZone` expose bits 0, 2, 3, and 4 as booleans. `houseId` and `zoneIds` store membership when present. Empty source tiles also get a point. |
| Map | Original dimensions, descriptions, raw `otbmVersion` and catalog fields, `zones` JSON with zone names by ID, and `housesWithoutEntry` JSON for house records without an entry position |

Tile objects inherit the base tile's properties. `onTop` describes the DAT client drawing flag, and `alwaysOnTop` describes the independent OTB catalog flag. Values outside Tiled's signed 32-bit integer range are stored as decimal strings.

The converter exports OTBM to TMX. A future exporter back to OTBM should recover X/Y from local tile and object positions and Z from the floor group's `z` property. The group's `offsetx` and `offsety` only affect rendering.

## Run the Tibia 8.60 regression suite

```sh
python -m unittest discover -s tests -v
```

[Tiled TMX format](https://doc.mapeditor.org/en/stable/reference/tmx-map-format/) · [Tiled Custom Properties](https://doc.mapeditor.org/en/stable/manual/custom-properties/) · [RME OTBM definitions](https://github.com/hampusborgos/rme/blob/master/source/iomap_otbm.h) · [Object Builder client signatures](https://github.com/ottools/ObjectBuilder/blob/master/src/firstRun/versions.xml) · [Extended client signatures](https://github.com/Mixlort/Mixlort-Object-Builder/blob/main/src/renderer/src/data/versions.ts) · [OTClient appearances schema](https://github.com/opentibiabr/otclient/blob/main/src/protobuf/appearances.proto)
