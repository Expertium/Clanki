// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use std::fmt::Write;

use anki_proto::image_occlusion::get_image_occlusion_note_response::ImageOcclusionProperty;
use anki_proto::image_occlusion::get_image_occlusion_note_response::ImageOcclusionShape;
use htmlescape::encode_attribute;
use nom::bytes::complete::escaped_transform;
use nom::bytes::complete::is_not;
use nom::bytes::complete::tag;
use nom::character::complete::one_of;
use nom::error::ErrorKind;
use nom::sequence::preceded;
use nom::sequence::separated_pair;
use nom::Parser;

pub fn parse_image_cloze(text: &str) -> Option<ImageOcclusionShape> {
    let (shape, _) = text.split_once(':')?;
    let mut properties = vec![];
    let mut remaining = &text[shape.len()..];
    while let Ok((rem, (name, value))) = separated_pair::<_, _, _, (_, ErrorKind), _, _, _>(
        preceded(tag(":"), is_not("=")),
        tag("="),
        escaped_transform(is_not("\\:"), '\\', one_of("\\:")),
    )
    .parse(remaining)
    {
        remaining = rem;
        properties.push(ImageOcclusionProperty {
            name: name.to_string(),
            value,
        })
    }

    Some(ImageOcclusionShape {
        shape: shape.to_string(),
        properties,
    })
}

// convert text like
// rect:left=.2325:top=.3261:width=.202:height=.0975
// to something like
// result = "data-shape="rect" data-left="399.01" data-top="99.52"
// data-width="167.09" data-height="33.78"
pub fn get_image_cloze_data(text: &str) -> String {
    let mut result = String::new();

    if let Some(occlusion) = parse_image_cloze(text) {
        if !occlusion.shape.is_empty()
            && matches!(
                occlusion.shape.as_str(),
                "rect" | "ellipse" | "polygon" | "text"
            )
        {
            push_data_attr(&mut result, "shape", &occlusion.shape);
        }
        for property in occlusion.properties {
            let name = property.name.as_str();
            let value = property.value.as_str();
            match name {
                "left" | "top" | "angle" | "fill" if !value.is_empty() => {
                    push_data_attr(&mut result, name, value);
                }
                "width" | "height" | "rx" | "ry" | "scale" if !is_empty_or_zero(value) => {
                    push_data_attr(&mut result, name, value);
                }
                "points" if !value.is_empty() => {
                    let mut point_str = String::new();
                    for point_pair in value.split(' ') {
                        let Some((x, y)) = point_pair.split_once(',') else {
                            continue;
                        };
                        write!(&mut point_str, "{x},{y} ").unwrap();
                    }
                    // remove the trailing space
                    point_str.pop();
                    if !point_str.is_empty() {
                        push_data_attr(&mut result, "points", &point_str);
                    }
                }
                "oi" if !value.is_empty() => {
                    push_data_attr(&mut result, "occludeInactive", value);
                }
                "text" if !value.is_empty() => {
                    push_data_attr(&mut result, "text", &encode_attribute(value));
                }
                "fs" if !value.is_empty() => {
                    push_data_attr(&mut result, "font-size", value);
                }
                _ => {}
            }
        }
    }

    result
}

fn push_data_attr(result: &mut String, name: &str, value: &str) {
    write!(result, "data-{name}=\"{value}\" ").unwrap();
}

fn is_empty_or_zero(text: &str) -> bool {
    text.is_empty() || text == "0"
}

//----------------------------------------
// Tests
//----------------------------------------

#[test]
fn test_get_image_cloze_data() {
    assert_eq!(
        get_image_cloze_data("rect:left=10:top=20:width=30:height=10"),
        r#"data-shape="rect" data-left="10" data-top="20" data-width="30" data-height="10" "#,
    );
    assert_eq!(
        get_image_cloze_data("ellipse:left=15:top=20:width=10:height=20:rx=10:ry=5"),
        r#"data-shape="ellipse" data-left="15" data-top="20" data-width="10" data-height="20" data-rx="10" data-ry="5" "#,
    );
    assert_eq!(
        get_image_cloze_data("polygon:points=0,0 10,10 20,0"),
        r#"data-shape="polygon" data-points="0,0 10,10 20,0" "#,
    );
    assert_eq!(
        get_image_cloze_data(r#"text:text=\\foo\:bar\::left=10"#),
        r#"data-shape="text" data-text="&#x5C;foo&#x3A;bar&#x3A;" data-left="10" "#,
    );
    assert_eq!(
        get_image_cloze_data(r#"text:text=\:lol\::left=10"#),
        r#"data-shape="text" data-text="&#x3A;lol&#x3A;" data-left="10" "#,
    );
}
