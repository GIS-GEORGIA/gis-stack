use async_trait::async_trait;
use geo_types::Geometry;
use geozero::{geojson::GeoJson, ToGeo};
use rgs_core::{BBox, Error, LayerMetadata, Result, VectorProvider};
use std::path::Path;

/// In-memory provider backed by a GeoJSON file read once at startup.
///
/// The path comes from the operator's configuration only; request parameters
/// can never select a file.
pub struct GeoJsonProvider {
    meta: LayerMetadata,
    items: Vec<(BBox, Geometry<f64>)>,
}

impl GeoJsonProvider {
    pub fn from_path(path: &Path, srid: u32) -> Result<Self> {
        let text = std::fs::read_to_string(path).map_err(|e| {
            Error::Data(format!(
                "cannot read GeoJSON file '{}': {}",
                path.display(),
                e.kind()
            ))
        })?;
        Self::from_str(&text, srid)
    }

    pub fn from_str(text: &str, srid: u32) -> Result<Self> {
        let geom = GeoJson(text)
            .to_geo()
            .map_err(|e| Error::Data(format!("invalid GeoJSON: {e}")))?;
        let mut flat = Vec::new();
        flatten(geom, &mut flat);
        let items: Vec<_> = flat
            .into_iter()
            .filter_map(|g| BBox::of_geometry(&g).map(|b| (b, g)))
            .collect();
        let extent = items.iter().map(|(b, _)| *b).reduce(|a, b| a.union(&b));
        // Extent of a lone point would be degenerate; BBox::new is not used here on purpose.
        Ok(GeoJsonProvider {
            meta: LayerMetadata { srid, extent },
            items,
        })
    }

    pub fn len(&self) -> usize {
        self.items.len()
    }
    pub fn is_empty(&self) -> bool {
        self.items.is_empty()
    }
}

fn flatten(g: Geometry<f64>, out: &mut Vec<Geometry<f64>>) {
    match g {
        Geometry::GeometryCollection(c) => c.0.into_iter().for_each(|g| flatten(g, out)),
        other => out.push(other),
    }
}

#[async_trait]
impl VectorProvider for GeoJsonProvider {
    fn metadata(&self) -> &LayerMetadata {
        &self.meta
    }

    async fn query(&self, bbox: &BBox, max_features: usize) -> Result<Vec<Geometry<f64>>> {
        let hits: Vec<_> = self
            .items
            .iter()
            .filter(|(b, _)| b.intersects(bbox))
            .map(|(_, g)| g.clone())
            .collect();
        if hits.len() > max_features {
            return Err(Error::TooManyFeatures(max_features));
        }
        Ok(hits)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const FC: &str = r#"{"type":"FeatureCollection","features":[
      {"type":"Feature","properties":{},"geometry":{"type":"Point","coordinates":[1,1]}},
      {"type":"Feature","properties":{},"geometry":{"type":"LineString","coordinates":[[10,10],[20,20]]}}]}"#;

    #[tokio::test]
    async fn filters_by_bbox_and_limits() {
        let p = GeoJsonProvider::from_str(FC, 4326).unwrap();
        assert_eq!(p.len(), 2);
        let ext = p.metadata().extent.unwrap();
        assert_eq!((ext.minx, ext.maxx), (1.0, 20.0));
        let near = BBox::new(0.0, 0.0, 2.0, 2.0).unwrap();
        assert_eq!(p.query(&near, 10).await.unwrap().len(), 1);
        let all = BBox::new(0.0, 0.0, 30.0, 30.0).unwrap();
        assert_eq!(p.query(&all, 10).await.unwrap().len(), 2);
        assert!(matches!(
            p.query(&all, 1).await,
            Err(Error::TooManyFeatures(1))
        ));
    }

    #[test]
    fn rejects_garbage() {
        assert!(GeoJsonProvider::from_str("not json", 4326).is_err());
    }
}
