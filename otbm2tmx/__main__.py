"""Command-line entry point for otbm2tmx."""

import argparse
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from .art import Sprites, load_appearances, load_catalog
from .binary import FormatError
from .metadata import companion_path, load_houses, load_spawns
from .otbm import load_map
from .tmx import MapWriter


def parse_args(argv: list[str] | None):
    parser = argparse.ArgumentParser(
        prog="otbm2tmx", description="Convert an OTBM v2 map with Tibia 8.60 art to Tiled."
    )
    parser.add_argument("map", type=Path, help="input OTBM map")
    parser.add_argument("--items-otb", required=True, type=Path, help="matching local items.otb")
    parser.add_argument("--client-dir", type=Path, help="directory containing Tibia.dat and Tibia.spr")
    parser.add_argument("--dat", type=Path, help="classic Tibia.dat (use with --spr)")
    parser.add_argument("--spr", type=Path, help="classic Tibia.spr (use with --dat)")
    parser.add_argument("--output", required=True, type=Path, help="new output directory")
    parser.add_argument("--spawns", type=Path, help="override the map's spawn XML file")
    parser.add_argument("--houses", type=Path, help="override the map's house XML file")
    args = parser.parse_args(argv)
    if args.client_dir is not None:
        if args.dat is not None or args.spr is not None:
            parser.error("--client-dir cannot be combined with --dat or --spr")
        args.dat = args.client_dir / "Tibia.dat"
        args.spr = args.client_dir / "Tibia.spr"
    elif args.dat is None or args.spr is None:
        parser.error("provide --client-dir or both --dat and --spr")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    def warn(message: str):
        print(f"warning: {message}", file=sys.stderr)

    try:
        if os.path.lexists(args.output):
            raise FileExistsError(f"output already exists: {args.output}")
        data = load_map(args.map, warn)
        catalog = load_catalog(args.items_otb, data.items_version)
        appearances = load_appearances(args.dat)
        sprites = Sprites(args.spr)
        spawn_path = companion_path(args.map, args.spawns, data.spawn_file, warn)
        house_path = companion_path(args.map, args.houses, data.house_file, warn)
        spawns = load_spawns(spawn_path, warn) if spawn_path else []
        entries, houses_without_entry = load_houses(house_path, warn) if house_path else ([], [])

        args.output.parent.mkdir(parents=True, exist_ok=True)
        filename = f"{args.map.stem}.tmx"
        # Stage on the output volume so the final rename publishes a complete export.
        with TemporaryDirectory(prefix=".otbm2tmx-", dir=args.output.parent) as temp:
            stage = Path(temp) / "export"
            stage.mkdir()
            writer = MapWriter(args.map, stage, catalog, appearances, sprites)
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
