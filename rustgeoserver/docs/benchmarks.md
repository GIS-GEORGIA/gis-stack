# Benchmark plan

**Status: no benchmarks have been run. No performance claim is made.**

## Method
- Same machine, same PostGIS (docker, fixed `shared_buffers`), same dataset, same style intent for RustGeoServer and GeoServer (JVM `-Xms=-Xmx`, warm-up discarded).
- Load generator: `oha` or `wrk2` (constant-rate, avoids coordinated omission). Record tool version and command line.
- Metrics: requests/s, mean, p50/p95/p99 latency, error rate, peak RSS, CPU%, cold start time.
- Each scenario: cold (restart + `DISCARD ALL`/cache drop) and warm; ≥ 3 runs, report median and spread.

## Datasets
D1 1k polygons · D2 100k lines (OSM roads extract) · D3 1M points. All with GiST index on geometry, SRID 4326 and a 3857 copy.

## Scenarios
| ID | Request | Varies |
|---|---|---|
| S1 | GetCapabilities | — |
| S2 | GetMap 256×256, 1 layer | zoom (world → street), CRS 4326/3857 |
| S3 | GetMap 1024×768, 3 layers | |
| S4 | GetMap random-bbox walk | cache-unfriendly |
| S5 | concurrency sweep 1/8/32/128 | |
| S6 | feature-cap rejection path | error latency |

## Profiling before optimising
`cargo flamegraph`/`samply` on S2–S4; look first at (a) reprojection cost per vertex, (b) WKB decode, (c) PNG encode, (d) pool wait. Candidate optimisations (ST_Simplify/ST_SnapToGrid in SQL, bbox culling, per-request geometry clipping, `fast` PNG compression) are applied only if profiles justify them.

## Harness (to build)
`benchmarks/` with docker-compose (PostGIS + GeoServer + RustGeoServer), a loader script, and a results CSV committed with the commit hash.
