from typing import Dict, List, Optional

import numpy as np
from pyquaternion import Quaternion

from pye57 import libe57
from pye57.scan_header import ScanHeader
from pye57.utils import convert_spherical_to_cartesian, get_fields

# Chunk size used when the caller doesn't choose one: about 40 MB of buffers
# with every supported field.
DEFAULT_POINTS_PER_CHUNK = 2**20

# libE57Format corrupts a buffered read whose capacity is 2**32 or more points
# (https://github.com/davidcaron/pye57/issues/126). Chunk sizes are capped well below that.
MAX_POINTS_PER_CHUNK = 2**31


class ScanRawReader:
    """Streams raw point data from a single E57 scan in chunks.

    Wraps a libE57 CompressedVectorReader so that very large scans can be read
    without allocating arrays for every point at once.

    The reader holds a reference to its `E57`, so the file stays open as long as
    the reader is in use. Closing the `E57` closes its readers.
    """

    def __init__(
        self,
        e57,
        index: int,
        points_per_chunk: int = DEFAULT_POINTS_PER_CHUNK,
        ignore_unsupported_fields: bool = False,
        fields: Optional[List[str]] = None,
    ):
        _check_points_per_chunk(points_per_chunk)
        self._e57 = e57
        self._scan_node = e57.data3d[index]
        self._image_file = e57.image_file
        self._point_count = self._scan_node["points"].childCount()
        self._points_per_chunk = _clamp_points_per_chunk(points_per_chunk, self._point_count)
        # Checked now so unsupported fields fail at open time, not on the first read.
        self._field_dtypes = self._resolve_fields(fields, ignore_unsupported_fields)
        self._reader = None
        self._closed = False
        self._exhausted = False

    def _resolve_fields(self, fields: Optional[List[str]], ignore_unsupported_fields: bool) -> Dict[str, str]:
        """Map each field to read to its numpy dtype, rejecting unsupported fields."""
        from pye57.e57 import SUPPORTED_POINT_FIELDS

        if fields is None:
            point_fields = get_fields(libe57.StructureNode(self._scan_node["points"].prototype()))
            supported = [f for f in point_fields if f in SUPPORTED_POINT_FIELDS]
            unsupported = [f for f in point_fields if f not in SUPPORTED_POINT_FIELDS]
            if unsupported and not ignore_unsupported_fields:
                raise ValueError(
                    "Unsupported point fields: %s.\n"
                    "Consider using 'ignore_unsupported_fields' to skip them." % unsupported
                )
        else:
            for field in fields:
                if field not in SUPPORTED_POINT_FIELDS:
                    raise ValueError("Unsupported point field: %s" % field)
            supported = fields
        return {field: SUPPORTED_POINT_FIELDS[field] for field in supported}

    @property
    def is_open(self) -> bool:
        return not self._closed and self._reader is not None and self._reader.isOpen()

    def read(self) -> Optional[Dict]:
        """Read the next chunk of points, or return None when the scan is exhausted."""
        chunk = self._next_chunk()
        if chunk is None:
            return None
        return {field: arr.copy() for field, arr in chunk.items()}

    def _next_chunk(self) -> Optional[Dict]:
        # Returns views into the reader's buffers, which the next read overwrites.
        if self._exhausted:
            # An exhausted iterator keeps signalling the end.
            return None
        if self._closed or not self._image_file.isOpen():
            if not self._image_file.isOpen():
                raise ValueError("I/O operation on closed E57 file")
            raise ValueError("read() called on a closed ScanRawReader")
        if self._point_count == 0:
            # libE57Format refuses to open a reader on a scan with zero records.
            n = 0
        else:
            if self._reader is None:
                self._open_reader()
            n = self._reader.read()
        if n == 0:
            self._exhausted = True
            self.close()
            return None
        return {field: arr[:n] for field, arr in self._data.items()}

    def _empty_chunk(self) -> Dict:
        """A chunk with every field this reader yields, each with zero points."""
        return {field: np.empty(0, dtype) for field, dtype in self._field_dtypes.items()}

    def _open_reader(self):
        self._data = {}
        buffers = libe57.VectorSourceDestBuffer()
        for field, dtype in self._field_dtypes.items():
            arr = np.empty(self._points_per_chunk, dtype)
            buffers.append(libe57.SourceDestBuffer(
                self._image_file, field, arr, self._points_per_chunk, True, True
            ))
            self._data[field] = arr

        self._reader = self._scan_node["points"].reader(buffers)
        self._e57._reader_handles.add(self._reader)

    def close(self) -> None:
        # getattr: __del__ also runs on instances whose __init__ raised.
        reader = getattr(self, "_reader", None)
        if reader is not None:
            if reader.isOpen():
                reader.close()
            self._e57._reader_handles.discard(reader)
        self._closed = True

    def __del__(self) -> None:
        # Release the libE57 reader as soon as this one is dropped: libE57 allows one
        # open reader per file, and E57._reader_handles would otherwise keep it open.
        self.close()

    def __enter__(self) -> "ScanRawReader":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def __iter__(self) -> "ScanRawReader":
        return self

    def __next__(self) -> Dict:
        chunk = self.read()
        if chunk is None:
            raise StopIteration
        return chunk


class ScanReader:
    """Streams transformed point data from a single E57 scan in chunks.

    Mirrors the semantics of `E57.read_scan`, but yields
    one chunk at a time so very large scans can be processed without loading
    every point into memory at once.
    """
    
    def __init__(
        self,
        e57,
        index: int,
        points_per_chunk: int = DEFAULT_POINTS_PER_CHUNK,
        *,
        intensity: bool = False,
        colors: bool = False,
        row_column: bool = False,
        transform: bool = True,
        ignore_missing_fields: bool = False,
    ):
        from pye57.e57 import (
            COORDINATE_SYSTEMS,
            SUPPORTED_CARTESIAN_POINT_FIELDS,
            SUPPORTED_SPHERICAL_POINT_FIELDS,
        )

        _check_points_per_chunk(points_per_chunk)
        header = ScanHeader(e57.data3d[index])
        coordinate_system = header.get_coordinate_system(COORDINATE_SYSTEMS)
        if coordinate_system is COORDINATE_SYSTEMS.CARTESIAN:
            self._is_spherical = False
            valid_field = "cartesianInvalidState"
            fields = list(SUPPORTED_CARTESIAN_POINT_FIELDS.keys())
        else:
            self._is_spherical = True
            valid_field = "sphericalInvalidState"
            fields = list(SUPPORTED_SPHERICAL_POINT_FIELDS.keys())
        if intensity:
            fields.append("intensity")
        if colors:
            fields.append("colorRed")
            fields.append("colorGreen")
            fields.append("colorBlue")
        if row_column:
            fields.append("rowIndex")
            fields.append("columnIndex")
        # The invalid state is optional in E57 files
        if valid_field in header.point_fields:
            fields.append(valid_field)

        for field in fields[:]:
            if field not in header.point_fields:
                if ignore_missing_fields:
                    fields.remove(field)
                else:
                    raise ValueError(
                        "Requested to read a field (%s) which is absent from the e57 file. "
                        "Consider using 'ignore_missing_fields' to skip it." % field
                    )

        self._valid_field = valid_field if valid_field in fields else None
        self._transform = transform
        if transform and header.has_pose():
            self._rotation_matrix = Quaternion(header.rotation).rotation_matrix
            self._translation = header.translation
        else:
            self._rotation_matrix = None
            self._translation = None

        self._raw = ScanRawReader(e57, index, points_per_chunk, fields=fields)

    @property
    def is_open(self) -> bool:
        return self._raw.is_open

    def read(self) -> Optional[Dict]:
        """Read the next chunk of points, or return None when the scan is exhausted."""
        data = self._raw._next_chunk()
        if data is None:
            return None
        return self._process(data)

    def _empty_chunk(self) -> Dict:
        """A chunk with every field this reader yields, each with zero points."""
        return self._process(self._raw._empty_chunk())

    def _process(self, data: Dict) -> Dict:
        # Both branches copy out of the raw reader's buffers, which the next read reuses.
        if self._valid_field is not None:
            valid = ~data.pop(self._valid_field).astype("?")
            data = {field: arr[valid] for field, arr in data.items()}
        else:
            data = {field: arr.copy() for field, arr in data.items()}

        if self._transform:
            if self._is_spherical:
                rae = np.array([
                    data["sphericalRange"],
                    data["sphericalAzimuth"],
                    data["sphericalElevation"],
                ]).T
                xyz = convert_spherical_to_cartesian(rae)
            else:
                xyz = np.array([
                    data["cartesianX"],
                    data["cartesianY"],
                    data["cartesianZ"],
                ]).T
            if self._rotation_matrix is not None:
                xyz = (np.dot(self._rotation_matrix, xyz.T) + self._translation.reshape(3, 1)).T
            data["cartesianX"] = xyz[:, 0]
            data["cartesianY"] = xyz[:, 1]
            data["cartesianZ"] = xyz[:, 2]

        return data

    # Chunks from read() are already independent of the reader's buffers.
    _next_chunk = read

    def close(self) -> None:
        self._raw.close()

    def __enter__(self) -> "ScanReader":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def __iter__(self) -> "ScanReader":
        return self

    def __next__(self) -> Dict:
        chunk = self.read()
        if chunk is None:
            raise StopIteration
        return chunk


def concatenate_chunks(chunks: List[Dict]) -> Dict:
    """Concatenate a list of chunks (as yielded by `ScanRawReader` or `ScanReader`)
    into a single dict-of-arrays - the same structure returned by `E57.read_scan_raw`
    or `E57.read_scan`.

    Returns an empty dict if `chunks` is empty.
    """
    if not chunks:
        return {}
    return {field: np.concatenate([c[field] for c in chunks]) for field in chunks[0]}


def _read_all_chunks(reader, point_count: int) -> Dict:
    """Read every chunk from `reader` into one array per field, then close it.

    The arrays are allocated once for `point_count` points and each chunk is copied
    straight into place, so peak memory is the result plus a single chunk. If fewer
    points come back (invalid points filtered out by `ScanReader`), the arrays are
    trimmed to the number actually read.
    """
    data = {}
    offset = 0
    with reader:
        while True:
            chunk = reader._next_chunk()
            if chunk is None:
                break
            n = 0
            for field, arr in chunk.items():
                if field not in data:
                    data[field] = np.empty(point_count, arr.dtype)
                n = len(arr)
                data[field][offset:offset + n] = arr
            offset += n
        if not data:
            # Empty scan: no chunk came back, but the result still has every field.
            return reader._empty_chunk()
    if offset < point_count:
        for field in data:
            data[field] = data[field][:offset].copy()
    return data


def _check_points_per_chunk(points_per_chunk) -> None:
    if (
        not isinstance(points_per_chunk, (int, np.integer))
        or isinstance(points_per_chunk, bool)
        or points_per_chunk < 1
    ):
        raise ValueError("points_per_chunk must be a positive integer, got %r" % (points_per_chunk,))


def _clamp_points_per_chunk(points_per_chunk: int, point_count: int) -> int:
    """Never allocate buffers bigger than the scan, or big enough to hit issue #126.

    Chunks are documented as holding *up to* `points_per_chunk` points, so this
    doesn't change what callers get. The floor of 1 keeps empty scans readable.
    """
    return max(1, min(int(points_per_chunk), point_count, MAX_POINTS_PER_CHUNK))
