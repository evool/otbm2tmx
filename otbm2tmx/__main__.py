"""Command-line entry point for otbm2tmx."""

import argparse
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from .art import Sprites, direct_catalog, load_appearances, load_catalog
from .binary import FormatError
from .classic import asset_filename, parse_version, read_otfi, select_profile
from .metadata import companion_path, load_houses, load_spawns, load_zones
from .modern import CATALOG, load_modern_assets
from .otbm import read_map, read_map_header
from .tmx import MapWriter


def parse_args(argv: list[str] | None):
    parser = argparse.ArgumentParser(
        prog="otbm2tmx",
        description="Convert an OTBM map to Tiled. Only classic Tibia 8.60 is tested.",
    )
    parser.add_argument("map", type=Path, help="input OTBM map")
    item_ids = parser.add_mutually_exclusive_group()
    item_ids.add_argument("--items-otb", type=Path, help="matching items.otb for server item IDs")
    item_ids.add_argument("--client-item-ids", action="store_true",
                          help="interpret the map's item IDs as client appearance IDs")
    parser.add_argument("--client-dir", type=Path, help="directory containing classic or modern assets")
    parser.add_argument("--assets-dir", type=Path, help="modern directory containing catalog-content.json")
    parser.add_argument("--dat", type=Path, help="classic Tibia.dat (use with --spr)")
    parser.add_argument("--spr", type=Path, help="classic Tibia.spr (use with --dat)")
    parser.add_argument("--client-version", help="select a classic asset layout, e.g. 8.60 or 860")
    parser.add_argument("--otfi", type=Path, help="override classic asset features with an OTFI file")
    parser.add_argument("--output", required=True, type=Path, help="new output directory")
    parser.add_argument("--spawns", type=Path, help="override the map's spawn XML file")
    parser.add_argument("--houses", type=Path, help="override the map's house XML file")
    args = parser.parse_args(argv)
    if args.assets_dir is not None:
        if any(value is not None for value in (args.client_dir, args.dat, args.spr,
                                                args.client_version, args.otfi)):
            parser.error("--assets-dir cannot be combined with classic asset options or --client-dir")
    elif args.client_dir is not None:
        if args.dat is not None or args.spr is not None:
            parser.error("--client-dir cannot be combined with --dat or --spr")
    elif args.dat is None or args.spr is None:
        parser.error("provide --client-dir or both --dat and --spr, or use --assets-dir")
    if args.client_version is not None:
        try:
            args.client_version = parse_version(args.client_version)
        except ValueError as exc:
            parser.error(f"--client-version: {exc}")
    return args


def load_client_assets(args):
    assets = args.assets_dir
    otfi = args.otfi
    dat, spr = args.dat, args.spr
    if args.client_dir is not None:
        directory = args.client_dir
        local_otfi = directory / "Tibia.otfi"
        if otfi is None and local_otfi.is_file():
            otfi = local_otfi
        candidates = [folder for folder in (directory, directory / "assets")
                      if (folder / CATALOG).is_file()]
        classic_requested = args.client_version is not None or args.otfi is not None
        classic_available = ((directory / "Tibia.dat").is_file()
                             and (directory / "Tibia.spr").is_file()) or otfi is not None
        if candidates and not classic_requested:
            if len(candidates) != 1 or classic_available:
                raise FormatError(
                    f"{directory}: multiple client asset sets; select --assets-dir "
                    "or provide --dat and --spr"
                )
            assets = candidates[0]
    if assets is not None:
        appearances, sprites = load_modern_assets(assets)
        return appearances, sprites, False, "appearances.dat"

    options = read_otfi(otfi) if otfi is not None else {}
    if args.client_dir is not None:
        reference_dir = otfi.parent if otfi is not None else args.client_dir
        dat = (asset_filename(reference_dir, options["metadata-file"])
               if "metadata-file" in options else args.client_dir / "Tibia.dat")
        spr = (asset_filename(reference_dir, options["sprites-file"])
               if "sprites-file" in options else args.client_dir / "Tibia.spr")
    profile, standard_860 = select_profile(dat, spr, args.client_version, options)
    return load_appearances(dat, profile), Sprites(spr, profile), standard_860, "Tibia.dat"


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    def warn(message: str):
        print(f"warning: {message}", file=sys.stderr)

    try:
        if os.path.lexists(args.output):
            raise FileExistsError(f"output already exists: {args.output}")
        source = read_map_header(args.map)
        if args.items_otb is not None:
            catalog = load_catalog(args.items_otb, source.expected_catalog)
        elif not (args.client_item_ids or source.uses_canary_ids):
            raise FormatError(f"{args.map}: {source.format_name} requires --items-otb for server "
                              "item IDs. If the map uses client IDs, pass --client-item-ids.")
        appearances, sprites, standard_860, appearance_file = load_client_assets(args)
        direct_ids = args.items_otb is None
        if direct_ids:
            catalog = direct_catalog(appearances)
        if not (standard_860 and source.version == 2 and source.items_version in ((3, 19), (3, 20))
                and not direct_ids):
            warn(f"{source.format_name}: experimental compatibility; only classic Tibia 8.60 "
                 "with OTBM RME v3 (header 2) and OTB 3.19/3.20 is tested")

        def has_subtype(item_id: int) -> bool | None:
            item = catalog.get(item_id)
            return item.has_subtype if item is not None else None

        data = read_map(source, warn, has_subtype)
        del source  # Release the binary tree before exporting large maps.
        spawn_path = companion_path(args.map, args.spawns, data.spawn_file, warn)
        npc_path = companion_path(args.map, None, data.npc_spawn_file, warn)
        house_path = companion_path(args.map, args.houses, data.house_file, warn)
        zone_path = companion_path(args.map, None, data.zone_file, warn)
        spawns = load_spawns(spawn_path, warn) if spawn_path else []
        if npc_path is not None and npc_path != spawn_path:
            spawns.extend(load_spawns(npc_path, warn))
        entries, houses_without_entry = load_houses(house_path, warn) if house_path else ([], [])
        if zone_path is not None:
            data.zones = load_zones(zone_path, warn)

        args.output.parent.mkdir(parents=True, exist_ok=True)
        filename = f"{args.map.stem}.tmx"
        # Stage on the output volume so the final rename publishes a complete export.
        with TemporaryDirectory(prefix=".otbm2tmx-", dir=args.output.parent) as temp:
            stage = Path(temp) / "export"
            stage.mkdir()
            writer = MapWriter(args.map, stage, catalog, appearances, sprites,
                               appearance_file=appearance_file, direct_ids=direct_ids)
            stats = writer.write(stage / filename, data, spawns, entries, houses_without_entry)
            if os.path.lexists(args.output):
                raise FileExistsError(f"output already exists: {args.output}")
            stage.rename(args.output)
    except (FormatError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"Exported {args.output / filename}")
    print(f"{stats.floors:,} floors, {stats.tiles:,} tiles, {stats.placed_items:,} placed items "
          f"({stats.tile_objects:,} tile objects), {stats.container_items:,} container items")
    print(f"{stats.objects.total():,} Tiled objects: " +
          (", ".join(f"{total:,} {kind}" for kind, total in sorted(stats.objects.items()))
           or "none"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
