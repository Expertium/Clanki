- Clanki starts faster: Qt forms and dialogs load when first opened instead of
  at launch, the platform description used for sync is cached after the
  background prewarm, and setting up the reviewer no longer loads the Browser
  modules. On a fresh interpreter with the CPU frequency fixed, importing the
  app plus the review and overview modules fell from 0.95 s to 0.81 s; the
  form and dialog lazy loading alone cut the base `aqt` import from 0.90 s to
  0.66 s.
- Expanding or collapsing a deck is faster: deck rows bind drag-and-drop on
  the first mouse press instead of re-binding every row on each redraw. On a
  300-row deck tree, replacing the tree took 36.4 ms -> 5.8 ms (median, fixed
  CPU frequency). Dragging and dropping decks is unchanged.
