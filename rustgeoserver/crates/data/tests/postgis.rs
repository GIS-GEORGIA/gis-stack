//! PostGIS integration test. Requires a database with the PostGIS extension;
//! skipped (with a message) unless TEST_DATABASE_URL is set, e.g.
//!   TEST_DATABASE_URL=postgres://user:pass@localhost/testdb cargo test -p rgs-data --test postgis -- --nocapture
//! The test creates and drops the table `rgs_it_roads` in the public schema.

use rgs_core::{BBox, Error, VectorProvider};
use rgs_data::PostgisProvider;

#[tokio::test]
async fn postgis_extent_bbox_filter_and_limit() {
    let Ok(url) = std::env::var("TEST_DATABASE_URL") else {
        eprintln!("SKIPPED: TEST_DATABASE_URL not set");
        return;
    };
    let pool = PostgisProvider::make_pool(&url, 2).unwrap();
    {
        let c = pool.get().await.unwrap();
        c.batch_execute(
            "DROP TABLE IF EXISTS public.rgs_it_roads;
             CREATE TABLE public.rgs_it_roads (id serial primary key, geom geometry(LineString, 4326));
             INSERT INTO public.rgs_it_roads (geom) VALUES
               (ST_GeomFromText('LINESTRING(0 0, 1 1)', 4326)),
               (ST_GeomFromText('LINESTRING(10 10, 11 11)', 4326)),
               (ST_GeomFromText('LINESTRING(20 20, 21 21)', 4326));",
        )
        .await
        .unwrap();
    }
    let p = PostgisProvider::with_pool(pool.clone(), "public.rgs_it_roads", "geom", 4326)
        .await
        .unwrap();
    let ext = p.metadata().extent.unwrap();
    assert_eq!((ext.minx, ext.maxy), (0.0, 21.0));
    let near = BBox::new(-1.0, -1.0, 2.0, 2.0).unwrap();
    assert_eq!(p.query(&near, 10).await.unwrap().len(), 1);
    let all = BBox::new(-1.0, -1.0, 30.0, 30.0).unwrap();
    assert_eq!(p.query(&all, 10).await.unwrap().len(), 3);
    assert!(matches!(
        p.query(&all, 2).await,
        Err(Error::TooManyFeatures(2))
    ));
    p.ping().await.unwrap();
    pool.get()
        .await
        .unwrap()
        .batch_execute("DROP TABLE public.rgs_it_roads")
        .await
        .unwrap();
}

#[tokio::test]
async fn rejects_injection_in_identifiers() {
    // Fails before any connection is attempted.
    let r = PostgisProvider::connect(
        "host=127.0.0.1 port=1 user=x",
        1,
        "roads; DROP TABLE x",
        "geom",
        4326,
    )
    .await;
    assert!(matches!(r, Err(Error::Config(_))));
}
