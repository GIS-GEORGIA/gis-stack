use crate::{BBox, Error, Result};
use geo_types::{
    Coord, Geometry, LineString, MultiLineString, MultiPoint, MultiPolygon, Point, Polygon,
};
use proj4rs::Proj;
use std::fmt;
use std::sync::Arc;

/// A coordinate reference system identified by an EPSG code (or `CRS:84`).
///
/// Transformations use the pure-Rust `proj4rs` crate (PROJ.4 semantics, no
/// grid-shift support). Coordinates are always handled in x/y (lon/lat)
/// order internally; [`Crs::wms13_axis_swapped`] tells protocol layers when a
/// WMS 1.3.0 BBOX must be read as lat/lon.
#[derive(Clone)]
pub struct Crs {
    label: String,
    epsg: u16,
    /// `true` for `CRS:84` (lon/lat even in WMS 1.3.0).
    is_crs84: bool,
    proj: Arc<Proj>,
}

impl fmt::Debug for Crs {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "Crs({})", self.label)
    }
}

impl PartialEq for Crs {
    fn eq(&self, o: &Self) -> bool {
        self.epsg == o.epsg
    }
}

impl Crs {
    pub fn from_epsg(code: u32) -> Result<Self> {
        let c = u16::try_from(code).map_err(|_| Error::InvalidCrs(format!("EPSG:{code}")))?;
        let proj =
            Proj::from_epsg_code(c).map_err(|_| Error::InvalidCrs(format!("EPSG:{code}")))?;
        Ok(Crs {
            label: format!("EPSG:{code}"),
            epsg: c,
            is_crs84: false,
            proj: Arc::new(proj),
        })
    }

    /// Parse `EPSG:nnnn` or `CRS:84` (case-insensitive).
    pub fn parse(s: &str) -> Result<Self> {
        let s = s.trim();
        let upper = s.to_ascii_uppercase();
        if upper == "CRS:84" {
            let mut c = Self::from_epsg(4326)?;
            c.label = "CRS:84".into();
            c.is_crs84 = true;
            return Ok(c);
        }
        let code = upper
            .strip_prefix("EPSG:")
            .and_then(|n| n.parse::<u32>().ok())
            .ok_or_else(|| Error::InvalidCrs(s.chars().take(32).collect()))?;
        Self::from_epsg(code)
    }

    pub fn epsg(&self) -> u16 {
        self.epsg
    }
    pub fn label(&self) -> &str {
        &self.label
    }
    pub fn is_geographic(&self) -> bool {
        self.proj.is_latlong()
    }

    /// In WMS 1.3.0, geographic EPSG CRSs use lat/lon axis order in BBOX.
    ///
    /// Limitation: projected CRSs whose EPSG axis order is northing/easting
    /// are not recognised (no axis database without PROJ).
    pub fn wms13_axis_swapped(&self) -> bool {
        self.is_geographic() && !self.is_crs84
    }

    fn units_in(&self, x: f64, y: f64) -> (f64, f64) {
        if self.is_geographic() {
            (x.to_radians(), y.to_radians())
        } else {
            (x, y)
        }
    }
    fn units_out(&self, x: f64, y: f64) -> (f64, f64) {
        if self.is_geographic() {
            (x.to_degrees(), y.to_degrees())
        } else {
            (x, y)
        }
    }

    pub fn transform_point(&self, dst: &Crs, x: f64, y: f64) -> Result<(f64, f64)> {
        if self.epsg == dst.epsg {
            return Ok((x, y));
        }
        let (sx, sy) = self.units_in(x, y);
        let (tx, ty) = proj4rs::adaptors::transform_xy(&self.proj, &dst.proj, sx, sy)
            .map_err(|e| Error::Transform(e.to_string()))?;
        let (ox, oy) = dst.units_out(tx, ty);
        if !ox.is_finite() || !oy.is_finite() {
            return Err(Error::Transform("non-finite result".into()));
        }
        Ok((ox, oy))
    }

    /// Transform a bounding box by densifying its edges (so curved edges are
    /// captured) and taking the extent of the transformed samples.
    pub fn transform_bbox(&self, dst: &Crs, b: &BBox) -> Result<BBox> {
        if self.epsg == dst.epsg {
            return Ok(*b);
        }
        const N: usize = 16;
        let (mut minx, mut miny, mut maxx, mut maxy) = (f64::MAX, f64::MAX, f64::MIN, f64::MIN);
        let mut any = false;
        for i in 0..=N {
            let t = i as f64 / N as f64;
            let x = b.minx + t * b.width();
            let y = b.miny + t * b.height();
            for (px, py) in [(x, b.miny), (x, b.maxy), (b.minx, y), (b.maxx, y)] {
                // Points that fail to project (e.g. poles in Mercator) are skipped.
                if let Ok((ox, oy)) = self.transform_point(dst, px, py) {
                    any = true;
                    minx = minx.min(ox);
                    miny = miny.min(oy);
                    maxx = maxx.max(ox);
                    maxy = maxy.max(oy);
                }
            }
        }
        if !any {
            return Err(Error::Transform(
                "bbox cannot be represented in target CRS".into(),
            ));
        }
        BBox::new(minx, miny, maxx, maxy)
    }

    pub fn transform_geometry(&self, dst: &Crs, g: &Geometry<f64>) -> Result<Geometry<f64>> {
        if self.epsg == dst.epsg {
            return Ok(g.clone());
        }
        let c = |c: &Coord<f64>| -> Result<Coord<f64>> {
            let (x, y) = self.transform_point(dst, c.x, c.y)?;
            Ok(Coord { x, y })
        };
        let ls = |l: &LineString<f64>| -> Result<LineString<f64>> {
            Ok(LineString(l.0.iter().map(&c).collect::<Result<_>>()?))
        };
        let poly = |p: &Polygon<f64>| -> Result<Polygon<f64>> {
            Ok(Polygon::new(
                ls(p.exterior())?,
                p.interiors().iter().map(&ls).collect::<Result<_>>()?,
            ))
        };
        Ok(match g {
            Geometry::Point(p) => Point(c(&p.0)?).into(),
            Geometry::MultiPoint(m) => MultiPoint(
                m.0.iter()
                    .map(|p| c(&p.0).map(Point))
                    .collect::<Result<_>>()?,
            )
            .into(),
            Geometry::LineString(l) => ls(l)?.into(),
            Geometry::MultiLineString(m) => {
                MultiLineString(m.0.iter().map(&ls).collect::<Result<_>>()?).into()
            }
            Geometry::Polygon(p) => poly(p)?.into(),
            Geometry::MultiPolygon(m) => {
                MultiPolygon(m.0.iter().map(&poly).collect::<Result<_>>()?).into()
            }
            Geometry::GeometryCollection(gc) => {
                Geometry::GeometryCollection(geo_types::GeometryCollection(
                    gc.0.iter()
                        .map(|g| self.transform_geometry(dst, g))
                        .collect::<Result<_>>()?,
                ))
            }
            other => {
                return Err(Error::Transform(format!(
                    "unsupported geometry kind: {other:?}"
                )))
            }
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_and_rejects() {
        assert_eq!(Crs::parse("epsg:4326").unwrap().epsg(), 4326);
        assert!(Crs::parse("CRS:84").unwrap().is_crs84);
        assert!(Crs::parse("EPSG:abc").is_err());
        assert!(Crs::parse("EPSG:99999999").is_err());
        assert!(Crs::parse("nonsense").is_err());
    }

    #[test]
    fn axis_order_rules() {
        assert!(Crs::parse("EPSG:4326").unwrap().wms13_axis_swapped());
        assert!(!Crs::parse("CRS:84").unwrap().wms13_axis_swapped());
        assert!(!Crs::parse("EPSG:3857").unwrap().wms13_axis_swapped());
    }

    #[test]
    fn wgs84_to_web_mercator_known_value() {
        let a = Crs::parse("EPSG:4326").unwrap();
        let m = Crs::parse("EPSG:3857").unwrap();
        let (x, y) = a.transform_point(&m, 10.0, 50.0).unwrap();
        // Spherical Mercator: x = R*lon_rad (R=6378137), y = R*ln(tan(pi/4+lat/2))
        let ex = 6_378_137.0 * 10f64.to_radians();
        let ey = 6_378_137.0
            * (std::f64::consts::FRAC_PI_4 + 50f64.to_radians() / 2.0)
                .tan()
                .ln();
        assert!((x - ex).abs() < 0.01, "x={x} expected {ex}");
        assert!((y - ey).abs() < 0.05, "y={y} expected {ey}");
        let (lx, ly) = m.transform_point(&a, x, y).unwrap();
        assert!((lx - 10.0).abs() < 1e-8 && (ly - 50.0).abs() < 1e-8);
    }

    #[test]
    fn bbox_transform_roundtrip_contains_original() {
        let a = Crs::parse("EPSG:4326").unwrap();
        let m = Crs::parse("EPSG:3857").unwrap();
        let b = BBox::new(40.0, 41.0, 46.0, 44.0).unwrap();
        let mb = a.transform_bbox(&m, &b).unwrap();
        let back = m.transform_bbox(&a, &mb).unwrap();
        assert!((back.minx - 40.0).abs() < 1e-6 && (back.maxy - 44.0).abs() < 1e-6);
    }
}
