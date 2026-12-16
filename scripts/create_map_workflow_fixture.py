"""Create synthetic projected test datasets, never read a real survey or project."""
from __future__ import annotations

import argparse
from pathlib import Path
import struct

import numpy as np


ROOT = Path(__file__).resolve().parents[1] / "outputs"
WKT = ('PROJCS["WGS_1984_UTM_Zone_49N",GEOGCS["GCS_WGS_1984",DATUM["D_WGS_1984",'
       'SPHEROID["WGS_1984",6378137.0,298.257223563]],PRIMEM["Greenwich",0.0],'
       'UNIT["Degree",0.0174532925199433]],PROJECTION["Transverse_Mercator"],'
       'PARAMETER["False_Easting",500000.0],PARAMETER["False_Northing",0.0],'
       'PARAMETER["Central_Meridian",111.0],PARAMETER["Scale_Factor",0.9996],'
       'PARAMETER["Latitude_Of_Origin",0.0],UNIT["Meter",1.0]]')


def write_dem(file, heights):
    """One signed Int16 GeoTIFF strip; coordinates in metres, EPSG:32649."""
    ny, nx = heights.shape
    raw = heights.astype("<i2").tobytes()
    keys = (1, 1, 0, 4, 1024, 0, 1, 1, 1025, 0, 1, 1, 3072, 0, 1, 32649, 3076, 0, 1, 9001)
    tags = [
        (256, 4, nx), (257, 4, ny), (258, 3, 16), (259, 3, 1), (262, 3, 1),
        (273, 4, 512), (277, 3, 1), (278, 4, ny), (279, 4, len(raw)), (284, 3, 1), (339, 3, 2),
        (33550, 12, (100., 100., 0.)), (33922, 12, (0., 0., 0., 410000., 3440000., 0.)),
        (34735, 3, keys), (42113, 2, b"-9999\x00"),
    ]
    header = bytearray(struct.pack("<2sHIH", b"II", 42, 8, len(tags)))
    extra = bytearray()
    for tag, kind, value in tags:
        if isinstance(value, int):
            count, number = 1, value
        else:
            while (10 + 12 * len(tags) + 4 + len(extra)) % 8:
                extra.append(0)
            number = 10 + 12 * len(tags) + 4 + len(extra)
            count = len(value)
            extra.extend(value if kind == 2 else struct.pack("<" + ("d" if kind == 12 else "H") * count, *value))
        header.extend(struct.pack("<HHII", tag, kind, count, number))
    header.extend(b"\0" * 4 + extra)
    assert len(header) <= 512
    file.write_bytes(header.ljust(512, b"\0") + raw)


def write_stream(stem, x, y):
    points = np.column_stack((500000 + 90000 * x, 3380000 + 60000 * y)).astype("<f8")
    bbox = struct.pack("<4d", *points.min(axis=0), *points.max(axis=0))
    data = struct.pack("<I", 3) + bbox + struct.pack("<3I", 1, len(points), 0) + points.tobytes()
    index = struct.pack(">2I", 50, len(data)//2)
    for ext, records in ((".shp", struct.pack(">2I", 1, len(data)//2) + data), (".shx", index)):
        header = struct.pack(">I20xI", 9994, 50 + len(records)//2) + struct.pack("<2I", 1000, 3)
        stem.with_suffix(ext).write_bytes(header + bbox + bytes(32) + records)
    dbf = struct.pack("<4BIHH20x", 3, 126, 1, 1, 1, 65, 17)
    dbf += struct.pack("<11sc4xBB14x", b"NAME", b"C", 16, 0) + b"\r " + b"Model stream".ljust(16) + b"\x1a"
    stem.with_suffix(".dbf").write_bytes(dbf)
    stem.with_suffix(".prj").write_text(WKT, encoding="ascii")


def stream(x):
    return (-0.31*x + 0.12*np.sin(4.8*x+0.23) + 0.046*np.sin(12*x-0.5)
            + 0.015*np.cos(37*x) + 0.006*np.cos(72*x))


def terrain():
    rng = np.random.default_rng(713)
    y, x = np.mgrid[0:1200, 0:1800].astype("f4")
    x = (x + 0.5) / 900 - 1
    y = 1 - (y + 0.5) / 600
    def noise(scale, a=x, b=y):
        u, v = a * scale * 1.5, b * scale
        i, j = np.floor(u).astype(int), np.floor(v).astype(int)
        u, v = u-i, v-j
        u, v = u*u*(3-2*u), v*v*(3-2*v)
        field = rng.standard_normal((6*scale+10, 6*scale+10)).astype("f4")
        return ((1-v)*((1-u)*field[j, i] + u*field[j, i+1])
                + v*((1-u)*field[j+1, i] + u*field[j+1, i+1])).astype("f4")
    dx = sum(0.23 / k * noise(k) for k in (3, 7, 13, 29, 60, 130))
    dy = sum(0.23 / k * noise(k) for k in (3, 7, 13, 29, 60, 130))
    a, b = x+dx, y+dy
    footprint = (np.abs(x*1.01)**2.65 + np.abs(y*1.025)**2.4
                 + 0.21*x*y + 0.52*dx + 0.53*dy + 0.029*noise(15) + 0.012*noise(46))
    ridge = np.zeros_like(x)
    for cx, cy, width, height, peak in [
        (-.53,-.16,.44,.48,1950),(-.11,.61,.66,.33,1600),(.49,.36,.30,.41,1720),
        (.15,-.54,.35,.47,1370),(-.67,.62,.34,.44,1200),(.82,-.06,.25,.27,580),
    ]:
        ridge += peak*np.exp(-((a-cx)/width)**2-((b-cy)/height)**2)
    detail = sum(0.28*(3/k)**.78 * (0.76-np.abs(noise(k, a, b))) for k in (3, 6, 12, 24, 48, 96, 192, 384))
    mass = np.maximum(0.1, 1.0 + detail) * ridge
    valley = np.abs(y-stream(x))
    z = (75-60*x) + (mass + 32)*(1-np.exp(-valley*5.8))
    mask = (footprint < .90) & (np.abs(x)<.991) & (np.abs(y)<.989)
    z *= 2780 / z[mask].max()
    return np.where(mask, z, -9999).astype("i2")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("name", help="A new directory immediately under outputs")
    name = parser.parse_args().name
    folder = (ROOT / name).resolve()
    if folder.parent != ROOT.resolve() or not name.replace("_", "").isalnum():
        raise ValueError("Use a new, plain directory name")
    folder.mkdir(exist_ok=False)
    data = folder / "inputs"
    data.mkdir()
    heights = terrain()
    write_dem(data / "relief.tif", heights)
    x = np.linspace(-.89, .90, 1200)
    write_stream(data / "stream", x, stream(x))
    print(data, "elevation range (m):", heights[heights != -9999].min(), heights.max())


if __name__ == "__main__":
    main()
