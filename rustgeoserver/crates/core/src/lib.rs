//! Core types for RustGeoServer: configuration, CRS handling, bounding boxes,
//! styles and the data-provider abstraction.

pub mod bbox;
pub mod config;
pub mod crs;
pub mod error;
pub mod provider;
pub mod style;

pub use bbox::BBox;
pub use crs::Crs;
pub use error::{Error, Result};
pub use provider::{LayerMetadata, VectorProvider};
pub use style::{Color, Style};
