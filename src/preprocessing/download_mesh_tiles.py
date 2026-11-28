#!/usr/bin/env python3
from __future__ import annotations

import argparse
import pathlib
import re
from typing import Iterable

import geopandas as gpd
import httpx


MAPPING_URL = (
    "http://www.hel.fi/hel2/tietokeskus/data/helsinki/kaupunginkanslia/3D-malli/"
    "Helsinki_Mesh_2017_CorrespondingNames.txt"
)
TILE_BASE_URL = (
    "https://3d.hel.ninja/data/mesh/"
    "Helsinki3D-MESH_2017_OBJ_2km-250m_ZIP"
)


def _fetch_mapping(path: pathlib.Path) -> dict[str, str]:
    if not path.exists():
        with httpx.Client(verify=False, follow_redirects=True) as client:
            response = client.get(MAPPING_URL, timeout=30.0)
            response.raise_for_status()
            path.write_text(response.text, encoding="utf-8")

    mapping: dict[str, str] = {}
    pattern = re.compile(r"^(\S+)\s+Tile_(\+\d+_\+\d+)\s+(\d+x2)$")
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        match = pattern.match(line.strip())
        if not match:
            continue
        tile_name = f"Tile_{match.group(2)}"
        mapping[tile_name] = match.group(3)
    return mapping


def _load_terraces(path: pathlib.Path) -> gpd.GeoDataFrame:
    terraces = gpd.read_file(path)
    if terraces.crs is None:
        terraces = terraces.set_crs("EPSG:4326")
    return terraces.to_crs("EPSG:3879")


ARCHIVE_SIZE_M = 2000.0
# Shadows reach across archive edges, so fetch every archive this close to a terrace.
DEFAULT_MARGIN_M = 400.0
# Ray casting reads L17 and the map heights L15. Finer levels are most of each
# archive's 5 GB and nothing uses them.
DEFAULT_MAX_LOD = 17
_LOD_PATTERN = re.compile(r"_L(\d+)")


def _archive_code(x: float, y: float) -> str:
    """Name of the 2 km archive holding a point, such as 672496x2 (northing, easting in km)."""
    northing = int((y - 6_000_000) // ARCHIVE_SIZE_M) * 2
    easting = int((x - 25_000_000) // ARCHIVE_SIZE_M) * 2
    return f"{northing:03d}{easting:03d}x2"


def _archives_near(terraces: gpd.GeoDataFrame, margin: float) -> set[str]:
    codes: set[str] = set()
    for geom in terraces.geometry:
        if geom is None or geom.is_empty:
            continue
        for dx in (-margin, 0.0, margin):
            for dy in (-margin, 0.0, margin):
                codes.add(_archive_code(geom.x + dx, geom.y + dy))
    return codes


def _download_archives(
    codes: Iterable[str],
    known: set[str],
    output_dir: pathlib.Path,
    insecure: bool,
) -> list[pathlib.Path]:
    downloaded = []
    output_dir.mkdir(parents=True, exist_ok=True)
    for code in sorted(codes):
        if code not in known:
            print(f"No mesh archive {code} (open sea or outside the model).")
            continue
        zip_name = f"Helsinki3D_2017_OBJ_{code}.zip"
        target = output_dir / zip_name
        if not target.exists():
            print(f"Downloading {zip_name}")
            # Archives run to 2 GB: stream to disk and only rename when complete.
            partial = target.with_suffix(".zip.part")
            with httpx.Client(verify=not insecure, follow_redirects=True, timeout=120.0) as client:
                with client.stream("GET", f"{TILE_BASE_URL}/{zip_name}") as response:
                    response.raise_for_status()
                    with partial.open("wb") as handle:
                        for chunk in response.iter_bytes(1 << 20):
                            handle.write(chunk)
            partial.rename(target)
        downloaded.append(target)
    return downloaded


def _wanted(member: str, max_lod: int) -> bool:
    match = _LOD_PATTERN.search(member)
    return match is None or int(match.group(1)) <= max_lod


def _salvage(archive: pathlib.Path, target_dir: pathlib.Path, max_lod: int) -> int:
    """Unpack what can be read from an archive whose index is missing.

    One archive on the city's server (674500x2) is cut short: it has no central
    directory, so zipfile refuses it, but the files before the damage are intact.
    They are read one after another from their own headers.
    """
    import struct
    import zlib

    count = 0
    with archive.open("rb") as handle:
        position = 0
        while True:
            handle.seek(position)
            header = handle.read(30)
            if len(header) < 30 or header[:4] != b"PK\x03\x04":
                break
            flags, method, _, _, _, packed, _, name_length, extra_length = struct.unpack("<HHHHIIIHH", header[6:30])
            if flags & 8 or method not in (0, 8):  # sizes stored after the data: cannot step over it
                break
            name = handle.read(name_length).decode("cp437")
            handle.seek(extra_length, 1)
            position = handle.tell() + packed
            if name.endswith("/") or not _wanted(name, max_lod):
                continue
            data = handle.read(packed)
            if len(data) < packed:
                break
            try:
                content = data if method == 0 else zlib.decompress(data, -15)
            except zlib.error:
                break
            path = target_dir / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            count += 1
    return count


def _unzip_archives(
    archives: Iterable[pathlib.Path], output_dir: pathlib.Path, max_lod: int
) -> None:
    import shutil
    import zipfile

    for archive in archives:
        target_dir = output_dir / archive.stem
        if target_dir.exists() and any(target_dir.iterdir()):
            continue
        target_dir.mkdir(parents=True, exist_ok=True)
        try:
            with zipfile.ZipFile(archive, "r") as zip_handle:
                members = [name for name in zip_handle.namelist() if _wanted(name, max_lod)]
                zip_handle.extractall(target_dir, members=members)
        except zipfile.BadZipFile:
            saved = _salvage(archive, target_dir, max_lod)
            print(f"{archive.name} is damaged: unpacked the {saved} files that could be read.")
            # Every archive shares one origin, and the damaged one lost its copy of it.
            siblings = sorted(output_dir.glob("*/metadata.xml"))
            if saved and siblings and not (target_dir / "metadata.xml").exists():
                shutil.copy(siblings[0], target_dir / "metadata.xml")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Download the Helsinki 3D mesh archives around the terrace points.",
    )
    parser.add_argument(
        "--terraces",
        default="data/terraces.geojson",
        help="Path to terraces GeoJSON (default: data/terraces.geojson).",
    )
    parser.add_argument(
        "--output",
        default="data/raw/mesh",
        help="Directory to store mesh tiles (default: data/raw/mesh).",
    )
    parser.add_argument(
        "--mapping",
        default="data/raw/mesh/mesh_tile_map.txt",
        help="Path to cache the mesh mapping file.",
    )
    parser.add_argument(
        "--margin",
        type=float,
        default=DEFAULT_MARGIN_M,
        help="Also fetch archives within this many metres of a terrace (default: 400).",
    )
    parser.add_argument(
        "--max-lod",
        type=int,
        default=DEFAULT_MAX_LOD,
        help="Finest mesh level to unpack (default: 17).",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Disable TLS verification for mesh downloads (host cert is expired).",
    )
    parser.add_argument(
        "--skip-unzip",
        action="store_true",
        help="Skip unzipping downloaded archives.",
    )
    args = parser.parse_args()

    output_dir = pathlib.Path(args.output)
    mapping_path = pathlib.Path(args.mapping)

    known = set(_fetch_mapping(mapping_path).values())
    terraces = _load_terraces(pathlib.Path(args.terraces))
    codes = _archives_near(terraces, args.margin)

    archives = _download_archives(codes, known, output_dir, insecure=args.insecure)
    if not args.skip_unzip:
        _unzip_archives(archives, output_dir, args.max_lod)
    print(f"Prepared {len(archives)} mesh archives.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
