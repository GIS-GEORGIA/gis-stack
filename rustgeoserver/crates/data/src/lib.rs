//! Data providers: PostGIS (async, pooled, parameterised SQL) and GeoJSON files.

mod geojson_file;
mod postgis;

pub use deadpool_postgres::Pool;
pub use geojson_file::GeoJsonProvider;
pub use postgis::{quote_ident, quote_table, PostgisProvider};
