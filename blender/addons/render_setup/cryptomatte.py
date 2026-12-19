"""Cryptomatte metadata (pure, no bpy): the hashes and header entries Nuke's Cryptomatte needs (Decision 14).

Specification: https://github.com/Psyop/Cryptomatte (specification/cryptomatte_specification.pdf).
"""
import json

HASH = "MurmurHash3_32"
CONVERSION = "uint32_to_float32"


def mmh3_32(text, seed=0):
    """MurmurHash3 x86 32-bit of the UTF-8 bytes of `text`."""
    data = text.encode("utf-8")
    n = len(data)
    h = seed
    c1, c2 = 0xCC9E2D51, 0x1B873593

    def mix(k):
        k = (k * c1) & 0xFFFFFFFF
        k = ((k << 15) | (k >> 17)) & 0xFFFFFFFF
        return (k * c2) & 0xFFFFFFFF

    body = n - n % 4
    for i in range(0, body, 4):
        h ^= mix(int.from_bytes(data[i:i + 4], "little"))
        h = ((h << 13) | (h >> 19)) & 0xFFFFFFFF
        h = (h * 5 + 0xE6546B64) & 0xFFFFFFFF
    tail = data[body:]
    if tail:
        h ^= mix(int.from_bytes(tail, "little"))
    h ^= n
    h ^= h >> 16
    h = (h * 0x85EBCA6B) & 0xFFFFFFFF
    h ^= h >> 13
    h = (h * 0xC2B2AE35) & 0xFFFFFFFF
    h ^= h >> 16
    return h


def name_id(name):
    """The Cryptomatte id of a name as uint32 bits of the float stored in the pixels.

    A hash whose float exponent would be 0 or 255 (denormal, inf, NaN) has exponent bit 0 flipped.
    """
    h = mmh3_32(name)
    exponent = (h >> 23) & 0xFF
    return h ^ (1 << 23) if exponent in (0, 255) else h


def layer_key(layer_name):
    """The `<key>` of `cryptomatte/<key>/...`: the first 7 hex digits of the hash of the layer name."""
    return f"{mmh3_32(layer_name):08x}"[:7]


def manifest(names):
    """JSON object {name: 8-digit hex id}, names sorted, duplicates once."""
    return json.dumps({n: f"{name_id(n):08x}" for n in sorted(set(names))}, separators=(",", ":"))


def metadata(layer_name, names):
    """The four `cryptomatte/<key>/...` header entries for one Cryptomatte layer (`CryptoObject`, ...)."""
    prefix = f"cryptomatte/{layer_key(layer_name)}/"
    return {prefix + "name": layer_name, prefix + "hash": HASH, prefix + "conversion": CONVERSION,
            prefix + "manifest": manifest(names)}
