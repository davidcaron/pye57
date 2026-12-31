# Changelog

## Unreleased

- `write_scan_raw` now writes `cartesianBounds` in the local coordinate system of the points, before the pose is applied. The bounds written for rotated or translated scans change. Bounds copied from a `scan_header` are still written as they are.
