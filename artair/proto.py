"""Minimal protobuf wire-format reader.

We decode Meshtastic messages by field number only, so we never need the
generated .proto stubs or the protobuf runtime. That keeps Artair dependency
free, which matters more than elegance when you are installing it from a USB
stick in a parking lot.
"""

import struct

VARINT = 0
FIXED64 = 1
LENGTH = 2
FIXED32 = 5


def _varint(buf, i):
    shift = 0
    val = 0
    while True:
        if i >= len(buf):
            raise ValueError("truncated varint")
        b = buf[i]
        i += 1
        val |= (b & 0x7F) << shift
        if not b & 0x80:
            return val, i
        shift += 7
        if shift > 70:
            raise ValueError("varint too long")


def fields(buf):
    """Yield (field_number, wire_type, raw_value) for one message."""
    i = 0
    n = len(buf)
    while i < n:
        key, i = _varint(buf, i)
        fnum, wt = key >> 3, key & 7
        if wt == VARINT:
            val, i = _varint(buf, i)
        elif wt == FIXED64:
            val = buf[i:i + 8]
            i += 8
        elif wt == LENGTH:
            ln, i = _varint(buf, i)
            val = buf[i:i + ln]
            i += ln
            if len(val) != ln:
                raise ValueError("truncated length-delimited field")
        elif wt == FIXED32:
            val = buf[i:i + 4]
            i += 4
        else:
            raise ValueError("unsupported wire type %d" % wt)
        yield fnum, wt, val


def parse(buf):
    """Decode a message into {field_number: value}, repeated fields as lists."""
    out = {}
    for fnum, wt, val in fields(buf):
        if fnum in out:
            if not isinstance(out[fnum], list):
                out[fnum] = [out[fnum]]
            out[fnum].append(val)
        else:
            out[fnum] = val
    return out


def u32(v):
    return struct.unpack("<I", v)[0] if isinstance(v, (bytes, bytearray)) else int(v)


def i32(v):
    return struct.unpack("<i", v)[0] if isinstance(v, (bytes, bytearray)) else int(v)


def f32(v):
    return struct.unpack("<f", v)[0] if isinstance(v, (bytes, bytearray)) else float(v)


def zigzag(v):
    return (v >> 1) ^ -(v & 1)


def text(v):
    if isinstance(v, (bytes, bytearray)):
        return v.decode("utf-8", "replace")
    return str(v)


# --- encoding, for the handful of packets we transmit -----------------------

def enc_varint(n):
    out = bytearray()
    if n < 0:
        n += 1 << 64
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def enc_key(fnum, wt):
    return enc_varint((fnum << 3) | wt)


def enc_bytes(fnum, val):
    if isinstance(val, str):
        val = val.encode()
    return enc_key(fnum, LENGTH) + enc_varint(len(val)) + val


def enc_uint(fnum, val):
    return enc_key(fnum, VARINT) + enc_varint(int(val))


def enc_fixed32(fnum, val):
    return enc_key(fnum, FIXED32) + struct.pack("<I", int(val) & 0xFFFFFFFF)
