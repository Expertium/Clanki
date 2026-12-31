- Clanki uses less memory: on a 63,600-card collection the main process idles at
  494 MB instead of 582 MB, with 34 MB less private memory, and the background
  pass that predicts past reviews no longer adds a ~100 MB spike. The
  retrievability cache is read without mapping its file into the process, the
  SQLite page cache is 8 MB instead of 40 MB, the unused look-ahead values of
  the RWKV review curves are no longer stored (the saved state shrinks from 72 MB
  to 39 MB), and restoring that state no longer copies it in memory first.
  Schedules and stored values are unchanged.
