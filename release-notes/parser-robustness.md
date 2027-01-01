- Malformed search queries and card templates no longer crash Clanki.
  A lone `"` reports an unclosed quote, a lone `]` after a field name is
  searched as that field's text, and very deeply nested brackets or conditional
  tags report an error instead of overflowing the stack.
