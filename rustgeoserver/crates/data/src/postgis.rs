use async_trait::async_trait;
use deadpool_postgres::{Manager, Pool, Runtime};
use geo_types::Geometry;
use geozero::{wkb::Wkb, ToGeo};
use rgs_core::{BBox, Error, LayerMetadata, Result, VectorProvider};
use tokio_postgres::NoTls;

/// Quote a SQL identifier. Only `[A-Za-z_][A-Za-z0-9_]*` (max 63 bytes) is
/// accepted; anything else is rejected rather than escaped, so configuration
/// can never smuggle SQL into a query.
pub fn quote_ident(s: &str) -> Result<String> {
    let mut chars = s.chars();
    let ok = s.len() <= 63
        && chars
            .next()
            .is_some_and(|c| c.is_ascii_alphabetic() || c == '_')
        && chars.all(|c| c.is_ascii_alphanumeric() || c == '_');
    if ok {
        Ok(format!("\"{s}\""))
    } else {
        Err(Error::Config(format!(
            "invalid SQL identifier '{}'",
            s.chars().take(64).collect::<String>()
        )))
    }
}

/// Quote `table` or `schema.table`.
pub fn quote_table(s: &str) -> Result<String> {
    match s.split_once('.') {
        Some((schema, table)) => Ok(format!("{}.{}", quote_ident(schema)?, quote_ident(table)?)),
        None => quote_ident(s),
    }
}

pub struct PostgisProvider {
    pool: Pool,
    meta: LayerMetadata,
    sql_query: String,
}

impl PostgisProvider {
    /// Connect, build the (identifier-validated) query text and read the
    /// layer extent. The connection string is never logged.
    /// Build a connection pool (lazy: no connection is made yet). Errors never
    /// include the connection string. NOTE: TLS is not supported yet (NoTls).
    pub fn make_pool(connection_string: &str, pool_size: usize) -> Result<Pool> {
        let pg_cfg: tokio_postgres::Config = connection_string.parse().map_err(|_| {
            Error::Config("invalid PostgreSQL connection string (details withheld)".into())
        })?;
        Pool::builder(Manager::new(pg_cfg, NoTls))
            .max_size(pool_size.max(1))
            .runtime(Runtime::Tokio1)
            .build()
            .map_err(|_| Error::Data("cannot build connection pool".into()))
    }

    pub async fn connect(
        connection_string: &str,
        pool_size: usize,
        table: &str,
        geom_col: &str,
        srid: u32,
    ) -> Result<Self> {
        Self::with_pool(
            Self::make_pool(connection_string, pool_size)?,
            table,
            geom_col,
            srid,
        )
        .await
    }

    pub async fn with_pool(pool: Pool, table: &str, geom_col: &str, srid: u32) -> Result<Self> {
        let t = quote_table(table)?;
        let g = quote_ident(geom_col)?;
        let srid_i = i32::try_from(srid).map_err(|_| Error::Config("srid out of range".into()))?;

        // Parameterised: $1..$4 envelope, $5 srid (as int), $6 row limit.
        let sql_query = format!(
            "SELECT ST_AsBinary({g}) FROM {t} WHERE {g} && ST_MakeEnvelope($1, $2, $3, $4, $5) LIMIT $6"
        );

        let client = pool
            .get()
            .await
            .map_err(|_| Error::Data("cannot connect to PostgreSQL".into()))?;
        let sql_extent = format!(
            "SELECT ST_XMin(e), ST_YMin(e), ST_XMax(e), ST_YMax(e) FROM (SELECT ST_Extent({g}) AS e FROM {t}) q"
        );
        let row = client.query_one(&sql_extent, &[]).await.map_err(|e| {
            Error::Data(format!(
                "extent query failed: {}",
                e.as_db_error()
                    .map(|d| d.message())
                    .unwrap_or("connection error")
            ))
        })?;
        let vals: [Option<f64>; 4] = [row.get(0), row.get(1), row.get(2), row.get(3)];
        let extent = match vals {
            [Some(a), Some(b), Some(c), Some(d)] => {
                // Pad degenerate extents (single point / straight line) so BBox stays valid.
                let (c, d) = (
                    if c <= a { a + 1e-9 } else { c },
                    if d <= b { b + 1e-9 } else { d },
                );
                BBox::new(a, b, c, d).ok()
            }
            _ => None,
        };
        tracing::info!(table, srid, "PostGIS layer ready");
        let _ = srid_i;
        Ok(PostgisProvider {
            pool,
            meta: LayerMetadata { srid, extent },
            sql_query,
        })
    }
}

#[async_trait]
impl VectorProvider for PostgisProvider {
    fn metadata(&self) -> &LayerMetadata {
        &self.meta
    }

    async fn query(&self, bbox: &BBox, max_features: usize) -> Result<Vec<Geometry<f64>>> {
        let client = self
            .pool
            .get()
            .await
            .map_err(|_| Error::Data("cannot get database connection".into()))?;
        let stmt = client
            .prepare_cached(&self.sql_query)
            .await
            .map_err(|_| Error::Data("cannot prepare query".into()))?;
        let srid = self.meta.srid as i32;
        // Fetch one extra row to detect overflow instead of silently truncating.
        let limit = max_features as i64 + 1;
        let rows = client
            .query(
                &stmt,
                &[
                    &bbox.minx, &bbox.miny, &bbox.maxx, &bbox.maxy, &srid, &limit,
                ],
            )
            .await
            .map_err(|e| {
                Error::Data(format!(
                    "query failed: {}",
                    e.as_db_error()
                        .map(|d| d.message())
                        .unwrap_or("connection error")
                ))
            })?;
        if rows.len() > max_features {
            return Err(Error::TooManyFeatures(max_features));
        }
        let mut out = Vec::with_capacity(rows.len());
        for row in rows {
            let wkb: Option<Vec<u8>> = row.get(0);
            if let Some(bytes) = wkb {
                out.push(
                    Wkb(bytes)
                        .to_geo()
                        .map_err(|e| Error::Data(format!("bad WKB: {e}")))?,
                );
            }
        }
        Ok(out)
    }

    async fn ping(&self) -> Result<()> {
        let c = self
            .pool
            .get()
            .await
            .map_err(|_| Error::Data("database unreachable".into()))?;
        c.simple_query("SELECT 1")
            .await
            .map_err(|_| Error::Data("database unreachable".into()))?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn identifiers_are_strict() {
        assert_eq!(quote_ident("roads").unwrap(), "\"roads\"");
        assert_eq!(quote_table("public.roads").unwrap(), "\"public\".\"roads\"");
        for bad in [
            "",
            "1abc",
            "a-b",
            "a\"b",
            "a;drop table x",
            "a b",
            "public.roads.x",
            "public.",
            ".roads",
            "ro\u{e4}ds",
        ] {
            assert!(quote_table(bad).is_err(), "{bad} should be rejected");
        }
        assert!(quote_ident(&"a".repeat(64)).is_err());
    }
}
