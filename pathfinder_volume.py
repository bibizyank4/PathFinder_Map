#!/usr/bin/env python3
"""Розрахунок запасу деревини за растром PathFinder Vol для вибраної ділянки."""

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
import rasterio
import shapely
from pyproj import Transformer
from pyproj.exceptions import ProjError
from rasterio.features import geometry_window
from rasterio.windows import Window
from shapely.geometry import Point, mapping, shape


NON_FOREST = 32766
NO_DATA = 32767
SQM_PER_HECTARE = 10_000
AREA_TOLERANCE_HA = 1e-8
CHUNK_SIZE = 256
TO_LAEA = Transformer.from_crs(4326, 3035, always_xy=True)


def read_parcel(args):
    """Повертає геометрію ділянки в EPSG:3035."""
    if args.center is not None:
        latitude, longitude = args.center
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            raise ValueError("Вкажіть центр у порядку «широта довгота» в градусах.")
        area_ha = args.area_ha if args.area_ha is not None else 3.0
        area_sqm = area_ha * SQM_PER_HECTARE
        if not math.isfinite(area_sqm) or area_sqm <= 0:
            raise ValueError("Площа кола має бути скінченним числом більшим за нуль.")
        x, y = TO_LAEA.transform(longitude, latitude, errcheck=True)
        # Компенсуємо малу різницю площі між колом і його полігональним наближенням.
        unit_area = Point(0, 0).buffer(1, quad_segs=128).area
        radius = math.sqrt(area_sqm / unit_area)
        return Point(x, y).buffer(radius, quad_segs=128)

    if args.area_ha is not None:
        raise ValueError("--area-ha застосовується лише разом із --center.")

    return parcel_from_geojson(json.loads(args.geojson.read_text(encoding="utf-8-sig")))


def parcel_from_geojson(obj):
    if obj.get("type") == "FeatureCollection":
        features = obj.get("features", [])
        if len(features) != 1:
            raise ValueError("GeoJSON має містити одну ділянку (один Feature).")
        obj = features[0]
    if obj.get("type") == "Feature":
        obj = obj.get("geometry") or {}
    if obj.get("type") not in {"Polygon", "MultiPolygon"} or not obj.get("coordinates"):
        raise ValueError("Потрібна геометрія GeoJSON типу Polygon або MultiPolygon.")

    polygon = shape(obj)
    if polygon.is_empty or not polygon.is_valid:
        raise ValueError("Контур має охоплювати площу, а його сторони не мають перетинатися.")
    coordinates = shapely.get_coordinates(polygon)
    if not (
        np.all(np.isfinite(coordinates))
        and np.all(np.abs(coordinates[:, 0]) <= 180)
        and np.all(np.abs(coordinates[:, 1]) <= 90)
    ):
        raise ValueError("Експортуйте GeoJSON у WGS 84 (довгота, широта в градусах).")

    def project_xy(xy):
        x, y = TO_LAEA.transform(xy[:, 0], xy[:, 1], errcheck=True)
        return np.column_stack((x, y))

    parcel = shapely.transform(polygon, project_xy)
    if not parcel.is_valid or not math.isfinite(parcel.area) or parcel.area <= 0:
        raise ValueError("Геометрію не вдалося коректно перетворити в EPSG:3035.")
    return parcel


def check_vol_path(tif_path):
    if "stdev" in tif_path.stem.casefold():
        raise ValueError("Виберіть растр PathFinder Vol без stdev у назві файла.")


def check_vol_dataset(raster):
    affine = raster.transform
    if (
        raster.crs is None
        or raster.crs.to_epsg() != 3035
        or raster.count != 1
        or (affine.a, affine.b, affine.d, affine.e) != (10, 0, 0, -10)
    ):
        raise ValueError("Очікується одноканальний PathFinder Vol, EPSG:3035, піксель 10 м.")


def calculate_volume(tif_path, parcel):
    check_vol_path(tif_path)
    valid_ha = nonforest_ha = volume_m3 = 0.0
    parcel_ha = parcel.area / SQM_PER_HECTARE
    with rasterio.open(tif_path) as raster:
        check_vol_dataset(raster)

        inside = parcel.intersection(shapely.box(*raster.bounds))
        inside_ha = inside.area / SQM_PER_HECTARE
        if inside_ha > 0:
            shapely.prepare(inside)
            window = geometry_window(raster, [mapping(inside)])
            first_col, first_row = int(window.col_off), int(window.row_off)
            last_col, last_row = first_col + int(window.width), first_row + int(window.height)
            for row in range(first_row, last_row, CHUNK_SIZE):
                height = min(CHUNK_SIZE, last_row - row)
                for col in range(first_col, last_col, CHUNK_SIZE):
                    width = min(CHUNK_SIZE, last_col - col)
                    chunk = Window(col, row, width, height)
                    left, bottom, right, top = raster.window_bounds(chunk)
                    block = shapely.box(left, bottom, right, top)
                    full_block = inside.covers(block)
                    if not full_block:
                        block_parcel = inside.intersection(block)
                        if block_parcel.area == 0:
                            continue

                    values = raster.read(1, window=chunk, masked=True)
                    raw = values.data
                    is_nonforest = raw == NON_FOREST
                    is_forest = (
                        ~np.ma.getmaskarray(values) & np.isfinite(raw)
                        & (raw >= 0) & (raw < NO_DATA) & ~is_nonforest
                    )
                    if full_block:
                        pixel_ha = 10 * 10 / SQM_PER_HECTARE
                        valid_ha += np.count_nonzero(is_forest) * pixel_ha
                        nonforest_ha += np.count_nonzero(is_nonforest) * pixel_ha
                        volume_m3 += float(raw[is_forest].sum()) * pixel_ha
                    else:
                        rows, cols = np.indices((height, width))
                        west, north = left + cols * 10, top - rows * 10
                        cells = shapely.box(west, north - 10, west + 10, north)
                        weights_ha = (
                            shapely.area(shapely.intersection(cells, block_parcel)) / SQM_PER_HECTARE
                        )
                        valid_ha += float(weights_ha[is_forest].sum())
                        nonforest_ha += float(weights_ha[is_nonforest].sum())
                        volume_m3 += float((raw[is_forest] * weights_ha[is_forest]).sum())

    mapped_ha = valid_ha + nonforest_ha
    missing_ha = inside_ha - mapped_ha
    outside_ha = parcel_ha - inside_ha
    tolerance = min(AREA_TOLERANCE_HA, parcel_ha * 1e-8)
    missing_ha = missing_ha if missing_ha > tolerance else 0.0
    outside_ha = outside_ha if outside_ha > tolerance else 0.0
    complete = mapped_ha > 0 and missing_ha == 0 and outside_ha == 0
    return {
        "parcel_area_ha": parcel_ha,
        "forest_with_data_ha": valid_ha,
        "nonforest_ha": nonforest_ha,
        "no_data_inside_raster_ha": missing_ha,
        "outside_raster_ha": outside_ha,
        "mapped_volume_m3": volume_m3 if mapped_ha > 0 else None,
        "total_volume_m3": volume_m3 if complete else None,
        "mean_forest_volume_m3_per_ha": volume_m3 / valid_ha if valid_ha > 0 else None,
    }


def display(result):
    def as_volume(value, unit):
        return f"{value:.2f} {unit}" if value is not None else "невідомий"

    print(f"Площа ділянки — {result['parcel_area_ha']:.4f} га")
    print(f"Лісова площа з даними — {result['forest_with_data_ha']:.4f} га")
    print(f"Нелісова площа за маскою PathFinder — {result['nonforest_ha']:.4f} га")
    print(f"Без даних у межах растра — {result['no_data_inside_raster_ha']:.4f} га")
    print(f"Площа поза растром — {result['outside_raster_ha']:.4f} га")
    print(f"Загальний запас ділянки — {as_volume(result['total_volume_m3'], 'м³')}")
    if result["total_volume_m3"] is None:
        print(f"Запас на площі з даними — {as_volume(result['mapped_volume_m3'], 'м³')}")
    mean = result["mean_forest_volume_m3_per_ha"]
    print(f"Середній запас на лісовій площі — {as_volume(mean, 'м³/га')}")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("vol_tif", type=Path, help="Локальний GeoTIFF PathFinder Vol.")
    geometry = parser.add_mutually_exclusive_group(required=True)
    geometry.add_argument("--geojson", type=Path, help="Межі однієї ділянки у WGS 84.")
    geometry.add_argument("--center", type=float, nargs=2, metavar=("LAT", "LON"),
                          help="Широта і довгота центру у WGS 84, через пробіл.")
    parser.add_argument("--area-ha", type=float, help="Площа кола в га (типово 3).")
    parser.add_argument("--json", action="store_true", help="Вивести результат у форматі JSON.")
    args = parser.parse_args()
    try:
        result = calculate_volume(args.vol_tif, read_parcel(args))
    except (ValueError, OSError, AttributeError, TypeError, ProjError,
            shapely.errors.ShapelyError, rasterio.errors.RasterioError) as error:
        parser.exit(2, f"Помилка: {error}\n")
    if args.json:
        print(json.dumps(result, indent=2, allow_nan=False))
    else:
        display(result)


if __name__ == "__main__":
    main()
