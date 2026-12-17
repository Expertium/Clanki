- Preferences has a new Usage Stats tab with a default-off local switch,
  View and Reset buttons. When on, it records fixed action counts (show
  answer, grade, deck expand/collapse, deck open, study, browser search,
  undo and others) and coarse latency buckets for the core UI paths in a
  local `usage_stats.json` file. No content is stored, nothing is synced
  and nothing is sent over the network. The same paths now write debug
  timing lines for startup phases, deck toggles, show answer, grade to
  next card, study to first card, review exit and deck open.
