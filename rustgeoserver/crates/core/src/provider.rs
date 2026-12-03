use crate::{BBox, Crs, Result};
use async_trait::async_trait;
use geo_types::Geometry;

/// Static metadata about a published vector layer.
#[derive(Debug, Clone)]
pub struct LayerMetadata {
    pub srid: u32,
    /// Extent in the layer's native CRS, if known.
    pub extent: Option<BBox>,
}

/// A source of vector geometries. Raster data will get its own trait because
/// its access pattern (window reads at a resolution) differs fundamentally.
#[async_trait]
pub trait VectorProvider: Send + Sync {
    /// Native CRS and extent.
    fn metadata(&self) -> &LayerMetadata;

    /// Geometries intersecting `bbox` (given in the layer's native CRS).
    /// Must return `Error::TooManyFeatures` rather than silently truncating.
    async fn query(&self, bbox: &BBox, max_features: usize) -> Result<Vec<Geometry<f64>>>;

    /// Cheap liveness check used by `/health`.
    async fn ping(&self) -> Result<()> {
        Ok(())
    }

    fn native_crs(&self) -> Result<Crs> {
        Crs::from_epsg(self.metadata().srid)
    }
}
