use crate::{Error, Result};
use geo_types::{Coord, Geometry};

/// Axis-aligned bounding box in x/y (easting/northing or lon/lat) order.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct BBox {
    pub minx: f64,
    pub miny: f64,
    pub maxx: f64,
    pub maxy: f64,
}

impl BBox {
    pub fn new(minx: f64, miny: f64, maxx: f64, maxy: f64) -> Result<Self> {
        if ![minx, miny, maxx, maxy].iter().all(|v| v.is_finite()) {
            return Err(Error::InvalidBBox("non-finite value".into()));
        }
        if minx >= maxx || miny >= maxy {
            return Err(Error::InvalidBBox("min must be smaller than max".into()));
        }
        Ok(BBox {
            minx,
            miny,
            maxx,
            maxy,
        })
    }

    /// Parse `a,b,c,d` (four comma separated numbers).
    pub fn parse_four(s: &str) -> Result<[f64; 4]> {
        let parts: Vec<&str> = s.split(',').collect();
        if parts.len() != 4 {
            return Err(Error::InvalidBBox(format!(
                "expected 4 values, got {}",
                parts.len()
            )));
        }
        let mut out = [0.0; 4];
        for (i, p) in parts.iter().enumerate() {
            out[i] = p
                .trim()
                .parse::<f64>()
                .map_err(|_| Error::InvalidBBox(format!("'{}' is not a number", p.trim())))?;
        }
        Ok(out)
    }

    pub fn width(&self) -> f64 {
        self.maxx - self.minx
    }
    pub fn height(&self) -> f64 {
        self.maxy - self.miny
    }

    pub fn intersects(&self, o: &BBox) -> bool {
        self.minx <= o.maxx && self.maxx >= o.minx && self.miny <= o.maxy && self.maxy >= o.miny
    }

    pub fn union(&self, o: &BBox) -> BBox {
        BBox {
            minx: self.minx.min(o.minx),
            miny: self.miny.min(o.miny),
            maxx: self.maxx.max(o.maxx),
            maxy: self.maxy.max(o.maxy),
        }
    }

    /// Bounding box of a geometry; `None` for empty geometries. Degenerate
    /// extents (single points) are returned as zero-size boxes.
    pub fn of_geometry(g: &Geometry<f64>) -> Option<BBox> {
        let mut coords = Vec::new();
        collect(g, &mut coords);
        let mut it = coords.into_iter();
        let first = it.next()?;
        let mut b = BBox {
            minx: first.x,
            miny: first.y,
            maxx: first.x,
            maxy: first.y,
        };
        for c in it {
            b.minx = b.minx.min(c.x);
            b.miny = b.miny.min(c.y);
            b.maxx = b.maxx.max(c.x);
            b.maxy = b.maxy.max(c.y);
        }
        Some(b)
    }
}

fn collect(g: &Geometry<f64>, v: &mut Vec<Coord<f64>>) {
    use Geometry::*;
    match g {
        Point(p) => v.push(p.0),
        Line(l) => v.extend([l.start, l.end]),
        LineString(l) => v.extend(l.0.iter().copied()),
        Polygon(p) => v.extend(p.exterior().0.iter().copied()),
        MultiPoint(m) => v.extend(m.0.iter().map(|p| p.0)),
        MultiLineString(m) => m.0.iter().for_each(|l| v.extend(l.0.iter().copied())),
        MultiPolygon(m) => {
            m.0.iter()
                .for_each(|p| v.extend(p.exterior().0.iter().copied()))
        }
        GeometryCollection(c) => c.0.iter().for_each(|g| collect(g, v)),
        Rect(r) => v.extend([r.min(), r.max()]),
        Triangle(t) => v.extend([t.v1(), t.v2(), t.v3()]),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_inverted_and_nonfinite() {
        assert!(BBox::new(1.0, 0.0, 0.0, 1.0).is_err());
        assert!(BBox::new(f64::NAN, 0.0, 1.0, 1.0).is_err());
        assert!(BBox::new(0.0, 0.0, 1.0, 1.0).is_ok());
    }

    #[test]
    fn parses_four_values() {
        assert_eq!(
            BBox::parse_four("1, 2,3,4.5").unwrap(),
            [1.0, 2.0, 3.0, 4.5]
        );
        assert!(BBox::parse_four("1,2,3").is_err());
        assert!(BBox::parse_four("1,2,x,4").is_err());
    }

    #[test]
    fn intersection_and_union() {
        let a = BBox::new(0.0, 0.0, 2.0, 2.0).unwrap();
        let b = BBox::new(1.0, 1.0, 3.0, 3.0).unwrap();
        let c = BBox::new(5.0, 5.0, 6.0, 6.0).unwrap();
        assert!(a.intersects(&b) && !a.intersects(&c));
        assert_eq!(
            a.union(&c),
            BBox {
                minx: 0.0,
                miny: 0.0,
                maxx: 6.0,
                maxy: 6.0
            }
        );
    }

    #[test]
    fn geometry_bbox() {
        let g: Geometry<f64> =
            geo_types::LineString::from(vec![(1.0, 5.0), (-2.0, 3.0), (4.0, 0.0)]).into();
        let b = BBox::of_geometry(&g).unwrap();
        assert_eq!((b.minx, b.miny, b.maxx, b.maxy), (-2.0, 0.0, 4.0, 5.0));
    }
}
