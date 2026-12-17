- Opening the Browser or a notetype list is faster when a collection has many
  notetypes: the missing notetypes are fetched and built in one backend call
  instead of one call per notetype. With 80 notetypes on a full collection,
  loading all notetypes fell from 65.8 ms to 48.1 ms (median, fixed CPU
  frequency). The returned notetypes and cached Python objects are unchanged.
