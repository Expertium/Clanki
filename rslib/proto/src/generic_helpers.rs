// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

macro_rules! impl_from {
    ($from:ty, $to:path, $field:ident) => {
        impl From<$from> for $to {
            fn from(val: $from) -> Self {
                Self { $field: val }
            }
        }
    };
}

impl_from!(Vec<u8>, crate::generic::Json, json);
impl_from!(String, crate::generic::String, val);
impl_from!(Vec<String>, crate::generic::StringList, vals);
impl_from!(bool, crate::generic::Bool, val);
impl_from!(i32, crate::generic::Int32, val);
impl_from!(i64, crate::generic::Int64, val);
impl_from!(u32, crate::generic::UInt32, val);

impl From<usize> for crate::generic::UInt32 {
    fn from(val: usize) -> Self {
        crate::generic::UInt32 { val: val as u32 }
    }
}
