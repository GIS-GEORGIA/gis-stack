#!/usr/bin/env python3
# ruff: noqa: UP031
"""QGIS as a real WMS client of a running RustGeoServer.  Run with QGIS's own Python (headless):

    QT_QPA_PLATFORM=offscreen RGS_URL=http://127.0.0.1:8090/wms python3 tests/integration/qgis_wms_check.py

The server must publish `public:zones`: one polygon lon 43..44 / lat 41.6..42.2 filled #d95f02 (see test_rustgeoserver_compose.DATA).
Prints one PASS / FAIL line per check and exits 1 on any failure."""
import os
import sys

from qgis.core import (Qgis, QgsApplication, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsMapRendererSequentialJob, QgsMapSettings,
                       QgsPointXY, QgsProject, QgsRasterLayer, QgsRectangle)
from qgis.PyQt.QtCore import QSize
from qgis.PyQt.QtGui import QColor

URL = os.environ.get("RGS_URL", "http://127.0.0.1:8090/wms")
LAYER = os.environ.get("RGS_LAYER", "public:zones")
FILL = (217, 95, 2)
failed = []


def check(what, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + what + ("" if ok or not detail else "  [%s]" % detail))
    if not ok:
        failed.append(what)


def layer(crs, name=LAYER):
    uri = "contextualWMSLegend=0&crs=%s&format=image/png&layers=%s&styles=&url=%s" % (crs, name, URL)
    return QgsRasterLayer(uri, "rgs", "wms")


def render(lyr, crs, lonlat):
    """The map of the lon/lat rectangle in `crs`, and a function giving the pixel at a lon/lat point."""
    dest = QgsCoordinateReferenceSystem(crs)
    tr = QgsCoordinateTransform(QgsCoordinateReferenceSystem("EPSG:4326"), dest, QgsProject.instance())
    extent = tr.transformBoundingBox(QgsRectangle(*lonlat))
    ms = QgsMapSettings()
    ms.setLayers([lyr])
    ms.setDestinationCrs(dest)
    ms.setExtent(extent)
    ms.setOutputSize(QSize(400, 400))
    ms.setBackgroundColor(QColor(255, 255, 255))
    job = QgsMapRendererSequentialJob(ms)
    job.start()
    job.waitForFinished()
    image, mapping = job.renderedImage(), job.mapSettings().mapToPixel()

    def pixel(lon, lat):
        p = mapping.transform(tr.transform(QgsPointXY(lon, lat)))
        c = image.pixelColor(int(p.x()), int(p.y()))
        return c.red(), c.green(), c.blue()
    return pixel, [e.message for e in job.errors()]


def near(a, b):
    return all(abs(x - y) <= 6 for x, y in zip(a, b))


app = QgsApplication([], False)
app.initQgis()
print("QGIS", Qgis.QGIS_VERSION, "->", URL)

first = layer("EPSG:4326")
check("capabilities are parsed and the layer is valid", first.isValid(), first.error().message())
if first.isValid():
    e = first.extent()
    check("the layer extent comes out in lon/lat", abs(e.xMinimum() - 43) < 0.01 and abs(e.yMinimum() - 41.6) < 0.01 and abs(e.xMaximum() - 44) < 0.01, e.toString())
    subs = "\n".join(first.dataProvider().subLayers())
    print("     sublayers reported by the provider:", subs.replace("\n", " | ")[:300] or "(none)")

for crs in ("EPSG:4326", "CRS:84", "EPSG:3857"):
    lyr = layer(crs)
    check("%s: the layer is valid" % crs, lyr.isValid(), lyr.error().message())
    if not lyr.isValid():
        continue
    # an area wider in longitude than in latitude, with the polygon off-centre: swapped axes would miss it
    pixel, errors = render(lyr, "EPSG:4326" if crs == "CRS:84" else crs, (40.0, 40.0, 48.0, 44.0))
    inside, outside = pixel(43.5, 41.9), pixel(41.9, 43.5)       # (the second point is the first with lon / lat swapped)
    check("%s: GetMap draws the polygon where it is" % crs, near(inside, FILL), "pixel %s, errors %s" % (inside, errors))
    check("%s: nothing is drawn at the axis-swapped position" % crs, near(outside, (255, 255, 255)), "pixel %s" % (outside,))

bad = layer("EPSG:4326", "no:such_layer")
check("an unknown layer is refused by QGIS", not bad.isValid(), "reported valid")
gone = QgsRasterLayer("crs=EPSG:4326&format=image/png&layers=%s&styles=&url=http://127.0.0.1:1/wms" % LAYER, "gone", "wms")
check("an unreachable server gives an invalid layer, not a hang", not gone.isValid())

app.exitQgis()
print("RESULT:", "FAILED %d" % len(failed) if failed else "OK")
sys.exit(1 if failed else 0)
