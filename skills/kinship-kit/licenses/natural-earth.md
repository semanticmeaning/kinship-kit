# Natural Earth map data

Natural Earth 1:110m land. Public domain; https://www.naturalearthdata.com/about/terms-of-use/.

Source repository: https://github.com/nvkelso/natural-earth-vector

- Commit: `ca96624a56bd078437bca8184e78163e5039ad19`
- File: `geojson/ne_110m_land.geojson`
- Source SHA-256: `9e0729ee253ca7d7a5c4ae9395fb1902264c5377c52e224d13dd85010e2835d9`
- Bundled `kin/web/land.json` SHA-256: `171586c7917a28dc7046d5394fea20b8d3a09ba76e3bc4e1e4a5481ce2b7698a`
- Changes: keep 127 exterior rings; round coordinates to three decimal places; compact JSON.

This is a low-resolution land outline, not a historical boundary or a source for event coordinates.
All map requests are local. Event coordinates come only from the case's explicit place configuration.
