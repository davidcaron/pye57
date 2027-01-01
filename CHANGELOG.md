# Changelog

## 0.7.0

- `write_scan_raw` now writes `cartesianBounds` in the local coordinate system of the points, before the pose is applied, as libE57Format and the E57 standard do. The bounds written for rotated or translated scans change. Bounds copied from a `scan_header` are still written as they are. (#144)
- `read_scan` reads scans that have no `cartesianInvalidState` or `sphericalInvalidState` field, instead of raising `ValueError`. (#141)
