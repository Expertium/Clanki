- Closing Clanki no longer rewrites (VACUUMs) an unfragmented collection
  just because the two-weekly optimize is due: it still runs ANALYZE, and
  only VACUUMs when at least 10% of the file and at least 8 MiB are free
  pages. This removes the "Optimizing..." window on close, which waited
  about 6 s on a large collection with no free pages.
