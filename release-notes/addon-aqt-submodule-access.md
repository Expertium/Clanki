- Add-ons that refer to modules such as `aqt.editor` after only `import aqt`
  work again. Loading those modules on first access stops add-on start-up errors
  such as `module 'aqt' has no attribute 'editor'` (reported with HyperTTS).
