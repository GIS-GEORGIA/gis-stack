#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("invalid CRS: {0}")]
    InvalidCrs(String),
    #[error("coordinate transformation failed: {0}")]
    Transform(String),
    #[error("invalid bounding box: {0}")]
    InvalidBBox(String),
    #[error("invalid configuration: {0}")]
    Config(String),
    #[error("invalid style: {0}")]
    Style(String),
    #[error("data source error: {0}")]
    Data(String),
    #[error("too many features: layer limit is {0}")]
    TooManyFeatures(usize),
}

pub type Result<T> = std::result::Result<T, Error>;
