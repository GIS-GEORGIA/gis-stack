use crate::style::Style;
use crate::{Error, Result};
use serde::Deserialize;
use std::collections::{BTreeMap, HashSet};
use std::fmt;

/// A string that must never appear in logs or `Debug` output.
#[derive(Clone, Deserialize)]
#[serde(transparent)]
pub struct Secret(String);

impl Secret {
    pub fn expose(&self) -> &str {
        &self.0
    }
}
impl fmt::Debug for Secret {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("Secret(***)")
    }
}

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    #[serde(default)]
    pub server: ServerConfig,
    #[serde(default)]
    pub sources: BTreeMap<String, SourceConfig>,
    #[serde(default)]
    pub styles: BTreeMap<String, Style>,
    #[serde(default)]
    pub layers: Vec<LayerConfig>,
}

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ServerConfig {
    #[serde(default = "d_host")]
    pub host: String,
    #[serde(default = "d_port")]
    pub port: u16,
    /// Public URL used in capabilities documents. Defaults to `http://host:port`.
    pub public_url: Option<String>,
    #[serde(default = "d_max_dim")]
    pub max_image_dimension: u32,
    #[serde(default = "d_max_layers")]
    pub max_layers_per_request: usize,
    #[serde(default = "d_timeout")]
    pub request_timeout_secs: u64,
    #[serde(default = "d_conc")]
    pub max_concurrent_requests: usize,
}

fn d_host() -> String {
    "127.0.0.1".into() // secure default: loopback only
}
fn d_port() -> u16 {
    8080
}
fn d_max_dim() -> u32 {
    4096
}
fn d_max_layers() -> usize {
    16
}
fn d_timeout() -> u64 {
    30
}
fn d_conc() -> usize {
    256
}

impl Default for ServerConfig {
    fn default() -> Self {
        ServerConfig {
            host: d_host(),
            port: d_port(),
            public_url: None,
            max_image_dimension: d_max_dim(),
            max_layers_per_request: d_max_layers(),
            request_timeout_secs: d_timeout(),
            max_concurrent_requests: d_conc(),
        }
    }
}

#[derive(Debug, Clone, Deserialize)]
#[serde(tag = "type", rename_all = "lowercase", deny_unknown_fields)]
pub enum SourceConfig {
    Postgis {
        connection_string: Secret,
        #[serde(default = "d_pool")]
        pool_size: usize,
    },
    /// A GeoJSON file read once at startup (path relative to the config file).
    Geojson { path: String },
}

fn d_pool() -> usize {
    8
}

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LayerConfig {
    pub name: String,
    pub title: Option<String>,
    pub source: String,
    /// `schema.table` (PostGIS sources only).
    pub table: Option<String>,
    pub geometry_column: Option<String>,
    #[serde(default = "d_srid")]
    pub srid: u32,
    #[serde(default = "d_style")]
    pub style: String,
    #[serde(default = "d_max_features")]
    pub max_features: usize,
}

fn d_srid() -> u32 {
    4326
}
fn d_style() -> String {
    "default".into()
}
fn d_max_features() -> usize {
    100_000
}

/// Expand `${VAR}` references using `lookup`. Errors name the variable but
/// never print values.
pub fn expand_env(input: &str, lookup: &dyn Fn(&str) -> Option<String>) -> Result<String> {
    let mut out = String::with_capacity(input.len());
    let mut rest = input;
    while let Some(i) = rest.find("${") {
        out.push_str(&rest[..i]);
        let after = &rest[i + 2..];
        let end = after
            .find('}')
            .ok_or_else(|| Error::Config("unterminated ${...}".into()))?;
        let var = &after[..end];
        let val = lookup(var)
            .ok_or_else(|| Error::Config(format!("environment variable '{var}' is not set")))?;
        out.push_str(&val);
        rest = &after[end + 1..];
    }
    out.push_str(rest);
    Ok(out)
}

fn expand_value(
    v: &mut serde_yaml_ng::Value,
    lookup: &dyn Fn(&str) -> Option<String>,
) -> Result<()> {
    use serde_yaml_ng::Value;
    match v {
        Value::String(s) if s.contains("${") => *s = expand_env(s, lookup)?,
        Value::Sequence(seq) => seq.iter_mut().try_for_each(|x| expand_value(x, lookup))?,
        Value::Mapping(m) => m
            .iter_mut()
            .try_for_each(|(_, x)| expand_value(x, lookup))?,
        _ => {}
    }
    Ok(())
}

impl Config {
    /// Parse YAML (after env expansion) and validate cross references.
    pub fn from_yaml(text: &str, lookup: &dyn Fn(&str) -> Option<String>) -> Result<Config> {
        // Parse first, then expand `${VAR}` only inside string values, so
        // commented-out lines and keys are never touched.
        let mut value: serde_yaml_ng::Value =
            serde_yaml_ng::from_str(text).map_err(|e| Error::Config(sanitize_yaml_error(&e)))?;
        expand_value(&mut value, lookup)?;
        let mut cfg: Config =
            serde_yaml_ng::from_value(value).map_err(|e| Error::Config(sanitize_yaml_error(&e)))?;
        cfg.styles.entry("default".into()).or_default();
        cfg.validate()?;
        Ok(cfg)
    }

    pub fn validate(&self) -> Result<()> {
        let mut seen = HashSet::new();
        for l in &self.layers {
            if l.name.is_empty()
                || l.name.len() > 128
                || l.name.contains(',')
                || l.name.chars().any(|c| c.is_control())
            {
                return Err(Error::Config(format!("invalid layer name '{}'", l.name)));
            }
            if !seen.insert(&l.name) {
                return Err(Error::Config(format!("duplicate layer '{}'", l.name)));
            }
            let src = self.sources.get(&l.source).ok_or_else(|| {
                Error::Config(format!(
                    "layer '{}' references unknown source '{}'",
                    l.name, l.source
                ))
            })?;
            if !self.styles.contains_key(&l.style) {
                return Err(Error::Config(format!(
                    "layer '{}' references unknown style '{}'",
                    l.name, l.style
                )));
            }
            if let SourceConfig::Postgis { .. } = src {
                if l.table.is_none() || l.geometry_column.is_none() {
                    return Err(Error::Config(format!(
                        "layer '{}' needs table and geometry_column",
                        l.name
                    )));
                }
            }
            if l.max_features == 0 {
                return Err(Error::Config(format!(
                    "layer '{}': max_features must be > 0",
                    l.name
                )));
            }
        }
        for (n, s) in &self.styles {
            s.validate()
                .map_err(|e| Error::Config(format!("style '{n}': {e}")))?;
        }
        if self.server.max_image_dimension == 0 || self.server.max_image_dimension > 16384 {
            return Err(Error::Config(
                "max_image_dimension must be within 1..=16384".into(),
            ));
        }
        Ok(())
    }
}

/// serde_yaml errors can quote input fragments (possibly secrets); keep only
/// the location.
fn sanitize_yaml_error(e: &serde_yaml_ng::Error) -> String {
    match e.location() {
        Some(l) => format!("YAML error at line {}, column {}", l.line(), l.column()),
        None => "YAML error".into(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn env(k: &str) -> Option<String> {
        (k == "DATABASE_URL").then(|| "postgres://u:supersecret@db/x".to_string())
    }

    const GOOD: &str = r##"
server: { port: 9000 }
sources:
  pg: { type: postgis, connection_string: "${DATABASE_URL}" }
styles:
  red: { fill: "#ff0000" }
layers:
  - { name: "public:roads", source: pg, table: public.roads, geometry_column: geom, srid: 4326, style: red }
"##;

    #[test]
    fn parses_and_expands_env() {
        let c = Config::from_yaml(GOOD, &env).unwrap();
        assert_eq!(c.server.port, 9000);
        assert_eq!(c.server.host, "127.0.0.1");
        match &c.sources["pg"] {
            SourceConfig::Postgis {
                connection_string, ..
            } => assert!(connection_string.expose().contains("supersecret")),
            _ => panic!(),
        }
    }

    #[test]
    fn secrets_not_in_debug() {
        let c = Config::from_yaml(GOOD, &env).unwrap();
        assert!(!format!("{c:?}").contains("supersecret"));
    }

    #[test]
    fn missing_env_is_error_without_value() {
        let e = Config::from_yaml(GOOD, &|_| None).unwrap_err().to_string();
        assert!(e.contains("DATABASE_URL"));
    }

    #[test]
    fn rejects_bad_references_and_unknown_fields() {
        for bad in [
            GOOD.replace("style: red", "style: nope"),
            GOOD.replace("source: pg", "source: zz"),
            GOOD.replace("srid: 4326", "sridd: 4326"),
            GOOD.replace("table: public.roads, ", ""),
        ] {
            assert!(Config::from_yaml(&bad, &env).is_err());
        }
    }

    #[test]
    fn env_in_comments_is_ignored() {
        let text = format!(
            "# connection_string: \"${{UNSET_VAR}}\"
{GOOD}"
        );
        assert!(Config::from_yaml(&text, &env).is_ok());
    }

    #[test]
    fn rejects_duplicate_layers() {
        let dup = format!(
            "{GOOD}  - {{ name: \"public:roads\", source: pg, table: a.b, geometry_column: g }}\n"
        );
        assert!(Config::from_yaml(&dup, &env).is_err());
    }
}
