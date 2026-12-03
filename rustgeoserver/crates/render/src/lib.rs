//! CPU vector renderer built on `tiny-skia` (pure Rust, BSD-3-Clause).
//!
//! Geometries passed in must already be in the map CRS. Labels are not
//! implemented yet (no font stack chosen).

use geo_types::{Geometry, LineString, Polygon};
use rgs_core::{BBox, Color, Style};
use tiny_skia::{FillRule, LineCap, LineJoin, Paint, PathBuilder, Pixmap, Stroke, Transform};

#[derive(Debug, thiserror::Error)]
pub enum RenderError {
    #[error("invalid image size {0}x{1}")]
    BadSize(u32, u32),
    #[error("PNG encoding failed")]
    Encode,
}

pub struct RenderLayer<'a> {
    pub geometries: &'a [Geometry<f64>],
    pub style: &'a Style,
}

pub struct MapRequest<'a> {
    pub width: u32,
    pub height: u32,
    /// Map extent in the map CRS (x/y order).
    pub bbox: BBox,
    /// `None` = fully transparent background.
    pub background: Option<Color>,
    pub layers: Vec<RenderLayer<'a>>,
}

/// Render layers in order (first = bottom) and return a PNG.
pub fn render_png(req: &MapRequest<'_>) -> Result<Vec<u8>, RenderError> {
    let mut pm =
        Pixmap::new(req.width, req.height).ok_or(RenderError::BadSize(req.width, req.height))?;
    if let Some(c) = req.background {
        pm.fill(tiny_skia::Color::from_rgba8(c.r, c.g, c.b, c.a));
    }
    let sx = req.width as f64 / req.bbox.width();
    let sy = req.height as f64 / req.bbox.height();
    let h = req.height as f64;
    let to_px = |x: f64, y: f64| -> (f32, f32) {
        (
            ((x - req.bbox.minx) * sx) as f32,
            (h - (y - req.bbox.miny) * sy) as f32,
        )
    };

    for layer in &req.layers {
        for g in layer.geometries {
            draw_geometry(&mut pm, g, layer.style, &to_px);
        }
    }
    pm.encode_png().map_err(|_| RenderError::Encode)
}

fn paint(c: Color) -> Paint<'static> {
    let mut p = Paint::default();
    p.set_color_rgba8(c.r, c.g, c.b, c.a);
    p.anti_alias = true;
    p
}

fn draw_geometry(
    pm: &mut Pixmap,
    g: &Geometry<f64>,
    st: &Style,
    to_px: &dyn Fn(f64, f64) -> (f32, f32),
) {
    match g {
        Geometry::Point(p) => point(pm, p.x(), p.y(), st, to_px),
        Geometry::MultiPoint(m) => m.0.iter().for_each(|p| point(pm, p.x(), p.y(), st, to_px)),
        Geometry::LineString(l) => line(pm, l, st, to_px),
        Geometry::MultiLineString(m) => m.0.iter().for_each(|l| line(pm, l, st, to_px)),
        Geometry::Polygon(p) => polygon(pm, p, st, to_px),
        Geometry::MultiPolygon(m) => m.0.iter().for_each(|p| polygon(pm, p, st, to_px)),
        Geometry::GeometryCollection(c) => c.0.iter().for_each(|g| draw_geometry(pm, g, st, to_px)),
        Geometry::Rect(r) => polygon(pm, &r.to_polygon(), st, to_px),
        Geometry::Triangle(t) => polygon(pm, &t.to_polygon(), st, to_px),
        Geometry::Line(l) => line(pm, &LineString::from(vec![l.start, l.end]), st, to_px),
    }
}

fn point(pm: &mut Pixmap, x: f64, y: f64, st: &Style, to_px: &dyn Fn(f64, f64) -> (f32, f32)) {
    let (px, py) = to_px(x, y);
    if let Some(path) = PathBuilder::from_circle(px, py, st.point_radius.max(0.5)) {
        pm.fill_path(
            &path,
            &paint(st.fill),
            FillRule::Winding,
            Transform::identity(),
            None,
        );
        stroke_path(pm, &path, st);
    }
}

fn stroke_path(pm: &mut Pixmap, path: &tiny_skia::Path, st: &Style) {
    if st.stroke_width > 0.0 && st.stroke.a > 0 {
        let s = Stroke {
            width: st.stroke_width,
            line_cap: LineCap::Round,
            line_join: LineJoin::Round,
            ..Stroke::default()
        };
        pm.stroke_path(path, &paint(st.stroke), &s, Transform::identity(), None);
    }
}

fn ring_path(
    pb: &mut PathBuilder,
    l: &LineString<f64>,
    close: bool,
    to_px: &dyn Fn(f64, f64) -> (f32, f32),
) {
    let mut it = l.0.iter();
    if let Some(c) = it.next() {
        let (x, y) = to_px(c.x, c.y);
        pb.move_to(x, y);
        for c in it {
            let (x, y) = to_px(c.x, c.y);
            pb.line_to(x, y);
        }
        if close {
            pb.close();
        }
    }
}

fn line(pm: &mut Pixmap, l: &LineString<f64>, st: &Style, to_px: &dyn Fn(f64, f64) -> (f32, f32)) {
    if l.0.len() < 2 {
        return;
    }
    let mut pb = PathBuilder::new();
    ring_path(&mut pb, l, false, to_px);
    if let Some(path) = pb.finish() {
        stroke_path(pm, &path, st);
    }
}

fn polygon(pm: &mut Pixmap, p: &Polygon<f64>, st: &Style, to_px: &dyn Fn(f64, f64) -> (f32, f32)) {
    let mut pb = PathBuilder::new();
    ring_path(&mut pb, p.exterior(), true, to_px);
    for i in p.interiors() {
        ring_path(&mut pb, i, true, to_px);
    }
    if let Some(path) = pb.finish() {
        // Even-odd so interior rings become holes regardless of winding.
        pm.fill_path(
            &path,
            &paint(st.fill),
            FillRule::EvenOdd,
            Transform::identity(),
            None,
        );
        stroke_path(pm, &path, st);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use geo_types::polygon;

    fn px(png: &[u8], x: u32, y: u32) -> [u8; 4] {
        let pm = Pixmap::decode_png(png).unwrap();
        let p = pm.pixel(x, y).unwrap();
        [p.red(), p.green(), p.blue(), p.alpha()]
    }

    fn style(fill: &str) -> Style {
        Style {
            fill: Color::parse(fill).unwrap(),
            stroke_width: 0.0,
            ..Style::default()
        }
    }

    #[test]
    fn polygon_fills_inside_not_outside_and_hole_is_empty() {
        let poly: Geometry<f64> = polygon!(
            exterior: [(x: 10.0, y: 10.0), (x: 90.0, y: 10.0), (x: 90.0, y: 90.0), (x: 10.0, y: 90.0)],
            interiors: [[(x: 40.0, y: 40.0), (x: 60.0, y: 40.0), (x: 60.0, y: 60.0), (x: 40.0, y: 60.0)]],
        )
        .into();
        let st = style("#ff0000");
        let geoms = [poly];
        let req = MapRequest {
            width: 100,
            height: 100,
            bbox: BBox::new(0.0, 0.0, 100.0, 100.0).unwrap(),
            background: Some(Color::parse("#ffffff").unwrap()),
            layers: vec![RenderLayer {
                geometries: &geoms,
                style: &st,
            }],
        };
        let png = render_png(&req).unwrap();
        assert_eq!(px(&png, 20, 20), [255, 0, 0, 255]); // inside
        assert_eq!(px(&png, 5, 5), [255, 255, 255, 255]); // outside
        assert_eq!(px(&png, 50, 50), [255, 255, 255, 255]); // hole
    }

    #[test]
    fn y_axis_is_flipped_north_up() {
        // Point near the top of the map (high y) must land near pixel row 0.
        let g: Geometry<f64> = geo_types::Point::new(50.0, 95.0).into();
        let st = Style {
            point_radius: 3.0,
            stroke_width: 0.0,
            ..Style::default()
        };
        let geoms = [g];
        let req = MapRequest {
            width: 100,
            height: 100,
            bbox: BBox::new(0.0, 0.0, 100.0, 100.0).unwrap(),
            background: None,
            layers: vec![RenderLayer {
                geometries: &geoms,
                style: &st,
            }],
        };
        let png = render_png(&req).unwrap();
        assert!(px(&png, 50, 5)[3] > 0);
        assert_eq!(px(&png, 50, 95)[3], 0);
    }

    #[test]
    fn transparent_background_and_bad_size() {
        let mut req = MapRequest {
            width: 4,
            height: 4,
            bbox: BBox::new(0.0, 0.0, 1.0, 1.0).unwrap(),
            background: None,
            layers: vec![],
        };
        assert_eq!(px(&render_png(&req).unwrap(), 1, 1)[3], 0);
        req.width = 0;
        assert!(render_png(&req).is_err());
    }
}
