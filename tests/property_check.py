#!/usr/bin/python3 -I
"""Property-based tests for couch-command (Hypothesis)."""

import pathlib
import struct
import sys

sys.dont_write_bytecode = True

from hypothesis import given, settings, strategies as st

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import couchd  # noqa: E402


@settings(max_examples=120)
@given(
    items=st.lists(
        st.tuples(
            st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789_", min_size=1, max_size=12),
            st.one_of(
                st.text(alphabet="abcdefXYZ012345 ", max_size=24),
                st.integers(0, (1 << 32) - 1),
            ),
        ),
        min_size=0,
        max_size=20,
    )
)
def test_read_vdf_binary_roundtrip_and_depth_limit(items):
    buf = bytearray()
    expected = {}
    for k, v in items:
        if isinstance(v, str):
            buf += b"\x01" + k.encode() + b"\x00" + v.encode() + b"\x00"
        else:
            buf += b"\x02" + k.encode() + b"\x00" + struct.pack("<I", v)
        expected[k] = v
    buf += b"\x08"
    assert couchd.read_vdf_binary(bytes(buf)) == expected

    # Deeply nested VDF must raise ValueError instead of RecursionError
    deep = b"\x00a\x00" * 200
    try:
        couchd.read_vdf_binary(deep)
    except ValueError:
        pass
    else:
        raise AssertionError("deeply nested VDF did not raise ValueError")


@settings(max_examples=120)
@given(
    a=st.integers(0, 255),
    b=st.integers(0, 255),
    c=st.integers(0, 255),
    d=st.integers(0, 255),
)
def test_private_ipv4_and_v4_mapped_v6_equivalence(a, b, c, d):
    """Commit b303d3c: IPv4-mapped IPv6 ::ffff:a.b.c.d has identical privacy verdict as a.b.c.d."""
    v4 = f"{a}.{b}.{c}.{d}"
    v6 = f"::ffff:{v4}"
    assert couchd.private(v4) == couchd.private(v6)
    # 100.64.0.0/10 (Tailscale CGNAT) and 127.0.0.0/8 must always be private
    if a == 127 or (a == 100 and 64 <= b <= 127):
        assert couchd.private(v4) is True


@settings(max_examples=120)
@given(
    val=st.one_of(
        st.booleans(),
        st.floats(allow_nan=True, allow_infinity=True),
        st.integers(-100000, 100000),
        st.text(max_size=10),
        st.none(),
    ),
    limit=st.integers(1, 12000),
)
def test_clamped_and_whole_reject_bool_nan_inf(val, limit):
    # _clamped
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not (val == val and abs(val) < float("inf")):
        try:
            couchd._clamped({"x": val}, "x", limit)
        except ValueError:
            pass
        else:
            raise AssertionError(f"_clamped accepted {val!r}")
    else:
        out = couchd._clamped({"x": val}, "x", limit)
        assert -limit <= out <= limit

    # _whole
    w = couchd._whole(val, 0, 100)
    if w is not None:
        assert 0 <= w <= 100 and not isinstance(val, bool)


def test_peak_never_exposes_heat_start_command():
    """Safety invariant: phone may NEVER start a Puffco Peak heat cycle."""
    for forbidden in ("start_heat", "heat", "boost", "start_session", "preheat", "dab"):
        assert forbidden not in couchd.PEAK_COMMANDS
        try:
            couchd.peak_request(forbidden)
        except ValueError:
            pass
        else:
            raise AssertionError(f"peak_request allowed {forbidden}")


def test_saved_lights_view_deduplicates_preserving_first_order():
    raw = [
        {"id": "a", "name": "First A", "style": "fade", "colors": ["#FF0000"]},
        {"id": "b", "name": "B", "style": "spin", "colors": ["#00ff00"]},
        {"id": "a", "name": "Dup A", "style": "lava", "colors": ["#0000ff"]},
        {"id": "bad id!", "name": "Invalid", "style": "fade", "colors": []},
    ]
    out = couchd._saved_lights_view(raw)
    assert [x["id"] for x in out] == ["a", "b"]
    assert out[0]["name"] == "First A"
    assert out[0]["colors"] == ["#ff0000"]


def main():
    test_read_vdf_binary_roundtrip_and_depth_limit()
    test_private_ipv4_and_v4_mapped_v6_equivalence()
    test_clamped_and_whole_reject_bool_nan_inf()
    test_peak_never_exposes_heat_start_command()
    test_saved_lights_view_deduplicates_preserving_first_order()
    print("All 5 Hypothesis property suites passed!")


if __name__ == "__main__":
    main()
