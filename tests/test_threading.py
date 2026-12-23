import gc
import os
import sys
import threading
import time

import numpy as np
import pytest

import pye57

here = os.path.dirname(os.path.abspath(__file__))
FILES = [os.path.join(here, "test_data", name) for name in ("test.e57", "testSpherical.e57", "testWithNormals.e57")]
N_THREADS = 4


def read_all(path):
    with pye57.E57(path) as e:
        return [e.read_scan_raw(i, ignore_unsupported_fields=True) for i in range(e.scan_count)]


def assert_same(a, b):
    assert len(a) == len(b)
    for scan_a, scan_b in zip(a, b):
        assert scan_a.keys() == scan_b.keys()
        for field in scan_a:
            np.testing.assert_array_equal(scan_a[field], scan_b[field])


def run_threads(target, n=N_THREADS):
    errors = []

    def wrapped(i):
        try:
            target(i)
        except BaseException as ex:  # surface failures from worker threads
            errors.append(ex)

    threads = [threading.Thread(target=wrapped, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        raise errors[0]


def test_parallel_reads_of_separate_files_match_serial():
    expected = {path: read_all(path) for path in FILES}

    def work(i):
        for _ in range(3):
            for path in FILES[i % len(FILES):] + FILES[:i % len(FILES)]:
                assert_same(read_all(path), expected[path])

    run_threads(work)


@pytest.mark.parametrize("method", ["read_scan_raw", "read_scan"])
def test_shared_e57_concurrent_high_level_reads(method):
    with pye57.E57(FILES[0]) as e:
        read = lambda: getattr(e, method)(0, ignore_missing_fields=True) if method == "read_scan" else e.read_scan_raw(0)
        expected = read()

        def work(_):
            for _ in range(10):
                got = read()
                for field in expected:
                    np.testing.assert_array_equal(got[field], expected[field])

        run_threads(work)


def test_low_level_reader_alongside_read_scan_raw_on_shared_e57():
    # libE57Format allows one open reader per file. read_scan_raw keeps its reader
    # open while it decodes without the GIL; a low-level reader opened from another
    # thread meanwhile must wait for it rather than fail with ErrorTooManyReaders.
    # (Several threads each opening low-level readers on one E57 relies on GIL
    # timing, as it always has, so it is not asserted here.)
    with pye57.E57(FILES[0]) as e:
        expected = e.read_scan_raw(0)
        fields = sorted(expected)

        def work(i):
            for _ in range(20):
                if i == 0:
                    header = e.get_header(0)
                    data, buffers = e.make_buffers(fields, header.point_count)
                    header.points.reader(buffers).read()
                else:
                    data = e.read_scan_raw(0)
                for field in fields:
                    np.testing.assert_array_equal(data[field], expected[field])

        run_threads(work)


def test_read_scan_raw_waits_for_another_threads_low_level_reader():
    # Another thread holds a low-level reader open (as if it were pre-empted
    # between reader() and read()). read_scan_raw waits for it instead of failing.
    with pye57.E57(FILES[0]) as e:
        expected = e.read_scan_raw(0)
        opened, release = threading.Event(), threading.Event()

        def hold_reader():
            header = e.get_header(0)
            data, buffers = e.make_buffers(sorted(expected), header.point_count)
            reader = header.points.reader(buffers)
            opened.set()
            release.wait()
            reader.read()
            del reader

        t = threading.Thread(target=hold_reader)
        t.start()
        assert opened.wait(5)
        threading.Timer(0.3, release.set).start()
        try:
            got = e.read_scan_raw(0)
        finally:
            release.set()
            t.join()
        for field in expected:
            np.testing.assert_array_equal(got[field], expected[field])


def test_read_scan_raw_with_own_open_low_level_reader_raises_immediately():
    with pye57.E57(FILES[0]) as e:
        header = e.get_header(0)
        _, buffers = e.make_buffers(["cartesianX"], header.point_count)
        reader = header.points.reader(buffers)
        start = time.monotonic()
        with pytest.raises(pye57.libe57.E57Exception, match="ErrorTooManyReaders"):
            e.read_scan_raw(0)
        assert time.monotonic() - start < 2
        del reader


def test_parallel_writes_to_separate_files_round_trip(tmp_path):
    def work(i):
        rng = np.random.default_rng(i)
        data = {k: rng.random(1000) for k in ("cartesianX", "cartesianY", "cartesianZ")}
        path = str(tmp_path / f"t{i}.e57")
        with pye57.E57(path, mode="w") as e:
            e.write_scan_raw(data)
        with pye57.E57(path) as e:
            back = e.read_scan_raw(0)
        for field in data:
            np.testing.assert_array_equal(back[field], data[field].astype(np.float32).astype(back[field].dtype))

    run_threads(work)


def test_invalid_mode_raises_without_unraisable_error_in_del():
    seen = []
    old_hook = sys.unraisablehook
    sys.unraisablehook = seen.append
    try:
        with pytest.raises(ValueError):
            pye57.E57("unused.e57", mode="a")
        gc.collect()
    finally:
        sys.unraisablehook = old_hook
    assert seen == []
