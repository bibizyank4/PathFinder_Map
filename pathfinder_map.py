"""Локальна карта для розрахунку запасу деревини за PathFinder Vol."""

import argparse
import base64
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
import webbrowser

import numpy as np
import rasterio
import shapely
from pyproj import Transformer
from pyproj.exceptions import ProjError
from shapely.geometry import box, mapping

from pathfinder_volume import (
    calculate_volume, check_vol_dataset, check_vol_path, parcel_from_geojson,
)


ASSETS = Path(__file__).resolve().parent / "map_assets"
STATIC = {name: ASSETS / name for name in (
    "index.html", "app.css", "app.js", "leaflet.js", "leaflet.css",
    "images/layers.png", "images/layers-2x.png", "images/marker-icon.png",
    "images/marker-icon-2x.png", "images/marker-shadow.png",
)}
TO_WGS84 = Transformer.from_crs(3035, 4326, always_xy=True)
PICKER = """
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$owner = [System.Windows.Forms.Form]::new()
$owner.TopMost = $true
$owner.ShowInTaskbar = $false
$owner.Opacity = 0
$owner.Show()
$dialog = [System.Windows.Forms.OpenFileDialog]::new()
$dialog.Title = 'Виберіть GeoTIFF PathFinder Vol'
$dialog.Filter = 'GeoTIFF (*.tif;*.tiff)|*.tif;*.tiff'
$dialog.CheckFileExists = $true
try {
    if ($dialog.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {
        [Console]::Write($dialog.FileName)
    }
} finally {
    $dialog.Dispose()
    $owner.Dispose()
}
"""


def pick_file():
    if os.name != "nt":
        raise ValueError("Введіть повний шлях до GeoTIFF у полі «Шлях до файла».")
    command = base64.b64encode(PICKER.encode("utf-16-le")).decode("ascii")
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-STA", "-EncodedCommand", command],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
        errors="replace", creationflags=subprocess.CREATE_NO_WINDOW, timeout=600,
    )
    if result.returncode:
        raise ValueError("Вікно вибору файла не відкрилось. Введіть повний шлях до GeoTIFF.")
    return result.stdout.strip()


def local_path(filename):
    if not isinstance(filename, str) or not filename.strip():
        raise ValueError("Вкажіть повний шлях до GeoTIFF PathFinder Vol.")
    given = Path(filename.strip().strip('"')).expanduser()
    if not given.is_absolute() or given.suffix.lower() not in {".tif", ".tiff"}:
        raise ValueError("Вкажіть повний шлях до локального файла .tif або .tiff.")
    check_vol_path(given)
    path = given.resolve(strict=True)
    check_vol_path(path)
    if not path.is_file():
        raise ValueError("За вказаним шляхом немає файла GeoTIFF.")
    return path


def load_raster(filename):
    path = local_path(filename)
    with rasterio.open(path) as raster:
        check_vol_dataset(raster)
        perimeter = shapely.segmentize(box(*raster.bounds), max_segment_length=10_000)
        footprint = shapely.transform(perimeter, wgs84_xy)
    return {"filename": path.name, "footprint": mapping(footprint), "path": str(path)}


def wgs84_xy(xy):
    x, y = TO_WGS84.transform(xy[:, 0], xy[:, 1], errcheck=True)
    return np.column_stack((x, y))


class MapServer(ThreadingHTTPServer):
    def __init__(self, port, initial_file):
        super().__init__(("127.0.0.1", port), MapHandler)
        self.token = secrets.token_urlsafe(32)
        self.initial_file = str(initial_file.resolve()) if initial_file else None


class MapHandler(BaseHTTPRequestHandler):
    def send_content(self, status, content, mime):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if mime.startswith("application/json"):
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(content)

    def send_json(self, status, content):
        payload = json.dumps(content, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_content(status, payload, "application/json; charset=utf-8")

    def do_GET(self):
        route = urlsplit(self.path).path
        path = STATIC.get("index.html" if route == "/" else route.lstrip("/"))
        if path is None or not path.is_file():
            self.send_error(404)
            return
        mime = {
            ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
            ".js": "text/javascript; charset=utf-8", ".png": "image/png",
        }[path.suffix]
        self.send_content(200, path.read_bytes(), mime)

    def do_POST(self):
        token = self.headers.get("X-PathFinder-Token", "")
        if not token.isascii() or not secrets.compare_digest(token, self.server.token):
            self.send_json(403, {"error": "Відкрийте адресу, яку показує вікно програми."})
            return

        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 1 <= size <= 256_000:
                raise ValueError("Розмір запиту перевищує допустимий.")
            payload = json.loads(self.rfile.read(size))
            route = urlsplit(self.path).path
            if route == "/api/start":
                response = {"initialFile": self.server.initial_file}
            elif route in {"/api/open", "/api/pick"}:
                filename = pick_file() if route == "/api/pick" else payload.get("path")
                if not filename and route == "/api/pick":
                    response = {"cancelled": True}
                else:
                    response = load_raster(filename)
            elif route == "/api/calculate":
                path = local_path(payload.get("path"))
                parcel = parcel_from_geojson(payload.get("geometry"))
                response = calculate_volume(path, parcel)
            else:
                self.send_json(404, {"error": "Невідомий запит."})
                return
        except (ValueError, OSError, AttributeError, TypeError, ProjError, shapely.errors.ShapelyError,
                rasterio.errors.RasterioError, subprocess.SubprocessError) as error:
            self.send_json(400, {"error": str(error)})
            return
        self.send_json(200, response)

    def log_message(self, format, *args):
        pass


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path, help="Відкрити цей GeoTIFF під час запуску.")
    parser.add_argument("--port", type=int, default=0, help="Порт локальної карти.")
    parser.add_argument("--no-browser", action="store_true", help="Тільки показати адресу.")
    args = parser.parse_args()
    with MapServer(args.port, args.file) as server:
        url = f"http://127.0.0.1:{server.server_port}/#{server.token}"
        print(f"Карта: {url}", flush=True)
        print("Для завершення закрийте це вікно або натисніть Ctrl+C.", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
