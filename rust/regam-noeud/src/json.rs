//! JSON written exactly as Python's `json.dumps` writes it (", " and ": " between
//! items, keys in the order given, non-ASCII characters escaped), so that an answer
//! of this node can be compared with a Python node's byte for byte.
//!
//! Auteur : Aziz Mernissi

#[derive(Debug, Clone, PartialEq)]
pub enum J {
    Null,
    Bool(bool),
    Num(i128),
    Str(String),
    List(Vec<J>),
    Obj(Vec<(&'static str, J)>),
}

impl J {
    pub fn s(text: impl Into<String>) -> J {
        J::Str(text.into())
    }

    pub fn n(value: impl Into<i128>) -> J {
        J::Num(value.into())
    }

    /// An amount: the API gives them as text, they do not fit a JavaScript number.
    pub fn big(value: u128) -> J {
        J::Str(value.to_string())
    }

    pub fn hex(bytes: &[u8]) -> J {
        J::Str(bytes.iter().map(|b| format!("{b:02x}")).collect())
    }

    pub fn opt(value: Option<J>) -> J {
        value.unwrap_or(J::Null)
    }

    pub fn dumps(&self) -> String {
        let mut out = String::new();
        self.write(&mut out);
        out
    }

    fn write(&self, out: &mut String) {
        match self {
            J::Null => out.push_str("null"),
            J::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
            J::Num(n) => out.push_str(&n.to_string()),
            J::Str(s) => write_str(s, out),
            J::List(items) => {
                out.push('[');
                for (i, item) in items.iter().enumerate() {
                    if i > 0 {
                        out.push_str(", ");
                    }
                    item.write(out);
                }
                out.push(']');
            }
            J::Obj(fields) => {
                out.push('{');
                for (i, (key, value)) in fields.iter().enumerate() {
                    if i > 0 {
                        out.push_str(", ");
                    }
                    write_str(key, out);
                    out.push_str(": ");
                    value.write(out);
                }
                out.push('}');
            }
        }
    }
}

fn write_str(s: &str, out: &mut String) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            c if c.is_ascii() && c >= ' ' && c != '\u{7f}' => out.push(c),
            '\u{7f}' => out.push('\u{7f}'),
            c => {
                let mut units = [0u16; 2];
                for unit in c.encode_utf16(&mut units) {
                    out.push_str(&format!("\\u{unit:04x}"));
                }
            }
        }
    }
    out.push('"');
}

#[cfg(test)]
mod tests {
    use super::J;

    #[test]
    fn comme_json_dumps_de_python() {
        let value = J::Obj(vec![
            ("a", J::n(1)),
            ("b", J::List(vec![J::Null, J::Bool(true), J::Bool(false), J::big(u128::MAX)])),
            ("c", J::s("é \"x\" \\ \n\t \u{1} \u{1F600} ~\u{7f}")),
            ("d", J::Obj(vec![])),
            ("e", J::List(vec![])),
            ("f", J::n(-5)),
        ]);
        // json.dumps({"a": 1, "b": [None, True, False, str(2**128-1)], "c": "é \"x\" \\ \n\t \x01 😀 ~\x7f", ...})
        assert_eq!(
            value.dumps(),
            "{\"a\": 1, \"b\": [null, true, false, \"340282366920938463463374607431768211455\"], \
             \"c\": \"\\u00e9 \\\"x\\\" \\\\ \\n\\t \\u0001 \\ud83d\\ude00 ~\u{7f}\", \"d\": {}, \"e\": [], \"f\": -5}"
        );
    }
}
