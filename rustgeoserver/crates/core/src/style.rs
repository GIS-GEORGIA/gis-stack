use crate::{Error, Result};
use serde::Deserialize;

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Color {
    pub r: u8,
    pub g: u8,
    pub b: u8,
    pub a: u8,
}

impl Color {
    /// Parse `#rgb`, `#rrggbb` or `#rrggbbaa`.
    pub fn parse(s: &str) -> Result<Self> {
        let bad = || {
            Error::Style(format!(
                "invalid color '{}'",
                s.chars().take(16).collect::<String>()
            ))
        };
        let h = s.trim().strip_prefix('#').ok_or_else(bad)?;
        if !h.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Err(bad());
        }
        let byte = |i: usize| u8::from_str_radix(&h[i..i + 2], 16).map_err(|_| bad());
        match h.len() {
            3 => {
                let n = |i: usize| {
                    u8::from_str_radix(&h[i..i + 1], 16)
                        .map(|v| v * 17)
                        .map_err(|_| bad())
                };
                Ok(Color {
                    r: n(0)?,
                    g: n(1)?,
                    b: n(2)?,
                    a: 255,
                })
            }
            6 => Ok(Color {
                r: byte(0)?,
                g: byte(2)?,
                b: byte(4)?,
                a: 255,
            }),
            8 => Ok(Color {
                r: byte(0)?,
                g: byte(2)?,
                b: byte(4)?,
                a: byte(6)?,
            }),
            _ => Err(bad()),
        }
    }
}

impl<'de> Deserialize<'de> for Color {
    fn deserialize<D: serde::Deserializer<'de>>(d: D) -> std::result::Result<Self, D::Error> {
        let s = String::deserialize(d)?;
        Color::parse(&s).map_err(serde::de::Error::custom)
    }
}

/// Simple native style (no SLD): one symbolizer per layer.
#[derive(Debug, Clone, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Style {
    #[serde(default = "d_fill")]
    pub fill: Color,
    #[serde(default = "d_stroke")]
    pub stroke: Color,
    #[serde(default = "d_width")]
    pub stroke_width: f32,
    #[serde(default = "d_radius")]
    pub point_radius: f32,
}

fn d_fill() -> Color {
    Color {
        r: 0x9f,
        g: 0xc5,
        b: 0xe8,
        a: 0xb0,
    }
}
fn d_stroke() -> Color {
    Color {
        r: 0x1f,
        g: 0x4e,
        b: 0x79,
        a: 0xff,
    }
}
fn d_width() -> f32 {
    1.0
}
fn d_radius() -> f32 {
    3.0
}

impl Default for Style {
    fn default() -> Self {
        Style {
            fill: d_fill(),
            stroke: d_stroke(),
            stroke_width: d_width(),
            point_radius: d_radius(),
        }
    }
}

impl Style {
    pub fn validate(&self) -> Result<()> {
        if !(self.stroke_width.is_finite() && (0.0..=100.0).contains(&self.stroke_width)) {
            return Err(Error::Style("stroke_width must be within 0..=100".into()));
        }
        if !(self.point_radius.is_finite() && (0.0..=200.0).contains(&self.point_radius)) {
            return Err(Error::Style("point_radius must be within 0..=200".into()));
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn colors() {
        assert_eq!(
            Color::parse("#ff0000").unwrap(),
            Color {
                r: 255,
                g: 0,
                b: 0,
                a: 255
            }
        );
        assert_eq!(Color::parse("#f00").unwrap().r, 255);
        assert_eq!(Color::parse("#00ff0080").unwrap().a, 0x80);
        assert!(Color::parse("ff0000").is_err());
        assert!(Color::parse("#12345").is_err());
        assert!(Color::parse("#gg0000").is_err());
        assert!(Color::parse("#é12345").is_err());
    }

    #[test]
    fn style_validation() {
        assert!(Style::default().validate().is_ok());
        let s = Style {
            stroke_width: f32::NAN,
            ..Style::default()
        };
        assert!(s.validate().is_err());
    }
}
