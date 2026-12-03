# Standalone build:  docker build -t rustgeoserver .     (podman build works the same way)
# gis-stack generates its own copy of this build for the Compose target (gisstack/templates/compose/rustgeoserver.Dockerfile.j2).
FROM docker.io/library/rust:1.100-slim-bookworm AS build
WORKDIR /src
COPY Cargo.toml Cargo.lock ./
COPY crates ./crates
COPY apps ./apps
COPY LICENSE-MIT THIRD-PARTY.md ./
RUN cargo build --release --locked -p rustgeoserver

FROM docker.io/library/debian:bookworm-slim
RUN useradd --system --no-create-home --uid 10001 rustgeoserver
COPY --from=build /src/target/release/rustgeoserver /usr/local/bin/rustgeoserver
COPY --from=build /src/LICENSE-MIT /src/THIRD-PARTY.md /usr/share/doc/rustgeoserver/
USER rustgeoserver
EXPOSE 8080
ENTRYPOINT ["rustgeoserver"]
CMD ["--config", "/etc/rustgeoserver/rustgeoserver.yaml"]
