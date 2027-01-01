- Card rendering is faster: template text is tokenized with a byte search
  instead of a per-character scan, and parsed templates are cached per thread.
  In an isolated in-memory render benchmark (400 cards from a 159k-card
  collection, fixed CPU frequency, pinned cores, 115 paired batches), card
  rendering fell from 33.8 us to 8.9 us per card (median, -74.6%, Wilcoxon
  p = 1.3e-20). Tokenizing and parsing templates alone fell from 21.3 us to
  0.60 us per card (-97.2%, p = 1.3e-20). Rendered output is unchanged.
