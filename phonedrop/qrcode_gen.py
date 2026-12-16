"""Pure-Python ISO-18004 QR Code encoder (Byte mode, ECC Level M, Versions 1-10)."""

from __future__ import annotations

import base64
import io
from dataclasses import dataclass
from typing import Iterable

from PIL import Image, ImageDraw

# (version, data_codewords, ec_per_block, g1_blocks, g1_data_cw, g2_blocks, g2_data_cw, remainder_bits)
_VERSION_SPECS_M = {
    1: (16, 10, 1, 16, 0, 0, 0),
    2: (28, 16, 1, 28, 0, 0, 7),
    3: (44, 26, 1, 44, 0, 0, 7),
    4: (64, 18, 2, 32, 0, 0, 7),
    5: (86, 24, 2, 43, 0, 0, 7),
    6: (108, 16, 4, 27, 0, 0, 7),
    7: (124, 18, 4, 31, 0, 0, 0),
    8: (154, 22, 2, 38, 2, 39, 0),
    9: (182, 22, 3, 36, 2, 37, 0),
    10: (216, 26, 4, 43, 1, 44, 0),
}

_ALIGNMENT_CENTERS = {
    1: (),
    2: (6, 18),
    3: (6, 22),
    4: (6, 26),
    5: (6, 30),
    6: (6, 34),
    7: (6, 22, 38),
    8: (6, 24, 42),
    9: (6, 26, 46),
    10: (6, 28, 50),
}

# GF(256) tables with primitive polynomial 0x11D
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        next_poly = [0] * (len(poly) + 1)
        factor = _GF_EXP[i]
        for j, coeff in enumerate(poly):
            next_poly[j] ^= coeff
            next_poly[j + 1] ^= _gf_mul(coeff, factor)
        poly = next_poly
    return poly


def _rs_compute_ec(data: list[int], ec_len: int) -> list[int]:
    gen = _rs_generator_poly(ec_len)
    rem = list(data) + [0] * ec_len
    for i in range(len(data)):
        lead = rem[i]
        if lead != 0:
            for j in range(1, len(gen)):
                rem[i + j] ^= _gf_mul(gen[j], lead)
    return rem[len(data):]


def _choose_version(byte_len: int) -> int:
    for version in range(1, 11):
        data_cw = _VERSION_SPECS_M[version][0]
        header_bits = 4 + (8 if version <= 9 else 16)
        needed_bits = header_bits + byte_len * 8
        if needed_bits <= data_cw * 8:
            return version
    raise ValueError(f"Payload too long for QR v1-10 ECC M ({byte_len} bytes)")


def _encode_data_codewords(payload: bytes, version: int) -> list[int]:
    data_cw = _VERSION_SPECS_M[version][0]
    bits: list[int] = []

    def push_bits(val: int, count: int) -> None:
        for shift in range(count - 1, -1, -1):
            bits.append((val >> shift) & 1)

    push_bits(0b0100, 4)  # Byte mode
    count_bits = 8 if version <= 9 else 16
    push_bits(len(payload), count_bits)
    for b in payload:
        push_bits(b, 8)

    cap_bits = data_cw * 8
    term = min(4, cap_bits - len(bits))
    bits.extend([0] * term)
    while len(bits) % 8 != 0:
        bits.append(0)

    out: list[int] = []
    for i in range(0, len(bits), 8):
        byte = 0
        for b in bits[i : i + 8]:
            byte = (byte << 1) | b
        out.append(byte)

    pad_bytes = (0xEC, 0x11)
    idx = 0
    while len(out) < data_cw:
        out.append(pad_bytes[idx & 1])
        idx += 1
    return out


def _interleave_blocks(data: list[int], version: int) -> list[int]:
    _, ec_len, g1_n, g1_k, g2_n, g2_k, rem_bits = _VERSION_SPECS_M[version]
    data_blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    pos = 0
    for count, size in ((g1_n, g1_k), (g2_n, g2_k)):
        for _ in range(count):
            blk = data[pos : pos + size]
            pos += size
            data_blocks.append(blk)
            ec_blocks.append(_rs_compute_ec(blk, ec_len))

    stream_bits: list[int] = []
    max_data_len = max(len(b) for b in data_blocks)
    for col in range(max_data_len):
        for blk in data_blocks:
            if col < len(blk):
                val = blk[col]
                for s in range(7, -1, -1):
                    stream_bits.append((val >> s) & 1)
    for col in range(ec_len):
        for blk in ec_blocks:
            val = blk[col]
            for s in range(7, -1, -1):
                stream_bits.append((val >> s) & 1)
    stream_bits.extend([0] * rem_bits)
    return stream_bits


def _bch_bits(data: int, poly: int, total_bits: int, data_bits: int) -> int:
    val = data << (total_bits - data_bits)
    poly_deg = poly.bit_length() - 1
    for shift in range(total_bits - 1, total_bits - data_bits - 1, -1):
        if val & (1 << shift):
            val ^= poly << (shift - poly_deg)
    return (data << (total_bits - data_bits)) | val


def _format_bits_m(mask_id: int) -> int:
    # ECC Level M indicator = 00
    raw = _bch_bits(mask_id & 0x7, 0x537, 15, 5)
    return raw ^ 0x5412


def _version_bits(version: int) -> int:
    return _bch_bits(version, 0x1F25, 18, 6)


def _draw_function_patterns(version: int) -> tuple[list[list[int]], list[list[bool]]]:
    size = 17 + 4 * version
    grid = [[0] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    def set_fn(r: int, c: int, val: int) -> None:
        grid[r][c] = val
        func[r][c] = True

    def draw_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if not (0 <= r < size and 0 <= c < size):
                    continue
                if dr in (-1, 7) or dc in (-1, 7):
                    set_fn(r, c, 0)
                elif dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4):
                    set_fn(r, c, 1)
                else:
                    set_fn(r, c, 0)

    draw_finder(0, 0)
    draw_finder(0, size - 7)
    draw_finder(size - 7, 0)

    # Timing patterns
    for i in range(8, size - 8):
        bit = 1 if i % 2 == 0 else 0
        set_fn(6, i, bit)
        set_fn(i, 6, bit)

    # Alignment patterns
    centers = _ALIGNMENT_CENTERS[version]
    for r_c in centers:
        for c_c in centers:
            if func[r_c][c_c]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    val = 1 if (abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0)) else 0
                    set_fn(r_c + dr, c_c + dc, val)

    # Reserve format info areas & dark module
    for i in range(9):
        if i != 6:
            set_fn(8, i, 0)
            set_fn(i, 8, 0)
    for i in range(8):
        set_fn(8, size - 1 - i, 0)
    for i in range(7):
        set_fn(size - 1 - i, 8, 0)
    set_fn(4 * version + 9, 8, 1)

    # Version info for V >= 7
    if version >= 7:
        vbits = _version_bits(version)
        for i in range(18):
            bit = (vbits >> i) & 1
            a, b = size - 11 + (i % 3), i // 3
            set_fn(a, b, bit)
            set_fn(b, a, bit)

    return grid, func


def _place_data_bits(grid: list[list[int]], func: list[list[bool]], bits: list[int]) -> None:
    size = len(grid)
    bit_idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows: Iterable[int] = range(size - 1, -1, -1) if upward else range(size)
        for row in rows:
            for dc in (0, -1):
                c = col + dc
                if not func[row][c]:
                    grid[row][c] = bits[bit_idx] if bit_idx < len(bits) else 0
                    bit_idx += 1
        upward = not upward
        col -= 2


def _apply_mask_and_format(
    base_grid: list[list[int]],
    func: list[list[bool]],
    mask_id: int,
) -> list[list[int]]:
    size = len(base_grid)
    grid = [row[:] for row in base_grid]

    mask_fn = (
        lambda r, c: (r + c) % 2 == 0,
        lambda r, c: r % 2 == 0,
        lambda r, c: c % 3 == 0,
        lambda r, c: (r + c) % 3 == 0,
        lambda r, c: ((r // 2) + (c // 3)) % 2 == 0,
        lambda r, c: ((r * c) % 2 + (r * c) % 3) == 0,
        lambda r, c: (((r * c) % 2) + ((r * c) % 3)) % 2 == 0,
        lambda r, c: (((r + c) % 2) + ((r * c) % 3)) % 2 == 0,
    )[mask_id]

    for r in range(size):
        for c in range(size):
            if not func[r][c] and mask_fn(r, c):
                grid[r][c] ^= 1

    fmt = _format_bits_m(mask_id)
    for i in range(6):
        bit_msb = (fmt >> (14 - i)) & 1
        grid[8][i] = bit_msb
        grid[i][8] = (fmt >> i) & 1
    grid[8][7] = (fmt >> 8) & 1
    grid[8][8] = (fmt >> 7) & 1
    grid[7][8] = (fmt >> 6) & 1

    for i in range(7):
        grid[size - 1 - i][8] = (fmt >> (14 - i)) & 1
    for i in range(8):
        grid[8][size - 8 + i] = (fmt >> (7 - i)) & 1

    return grid


def _penalty_score(grid: list[list[int]]) -> int:
    size = len(grid)
    score = 0

    # Rule 1: 5+ consecutive same-color modules in rows/cols
    for r in range(size):
        run = 1
        for c in range(1, size):
            if grid[r][c] == grid[r][c - 1]:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                run = 1
        if run >= 5:
            score += 3 + (run - 5)

    for c in range(size):
        run = 1
        for r in range(1, size):
            if grid[r][c] == grid[r - 1][c]:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                run = 1
        if run >= 5:
            score += 3 + (run - 5)

    # Rule 2: 2x2 blocks
    for r in range(size - 1):
        for c in range(size - 1):
            v = grid[r][c]
            if v == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                score += 3

    # Rule 3: finder-like 1:1:3:1:1 patterns
    pat1 = [1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0]
    pat2 = [0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1]
    for r in range(size):
        row = grid[r]
        for c in range(size - 10):
            seg = row[c : c + 11]
            if seg == pat1 or seg == pat2:
                score += 40
    for c in range(size):
        for r in range(size - 10):
            seg = [grid[r + k][c] for k in range(11)]
            if seg == pat1 or seg == pat2:
                score += 40

    # Rule 4: dark ratio balance
    dark = sum(sum(row) for row in grid)
    percent = (dark * 100) // (size * size)
    prev_5 = (percent // 5) * 5
    next_5 = prev_5 + 5
    score += min(abs(prev_5 - 50) // 5, abs(next_5 - 50) // 5) * 10
    return score


@dataclass(frozen=True)
class QrMatrix:
    """Generated QR matrix with rendering helpers."""

    version: int
    modules: list[list[int]]

    @property
    def size(self) -> int:
        return len(self.modules)

    def to_svg(self, quiet_zone: int = 4) -> str:
        """Render the QR matrix as a crisp self-contained SVG string."""
        total = self.size + quiet_zone * 2
        rects: list[str] = []
        for r, row in enumerate(self.modules):
            for c, val in enumerate(row):
                if val:
                    rects.append(f'<rect x="{c + quiet_zone}" y="{r + quiet_zone}" width="1" height="1"/>')
        body = "".join(rects)
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
            f'shape-rendering="crispEdges"><rect width="100%" height="100%" fill="#ffffff"/>'
            f'<g fill="#111827">{body}</g></svg>'
        )

    def to_png_bytes(self, box_size: int = 8, quiet_zone: int = 4) -> bytes:
        """Render the QR matrix as PNG bytes."""
        total = (self.size + quiet_zone * 2) * box_size
        img = Image.new("RGB", (total, total), "white")
        draw = ImageDraw.Draw(img)
        for r, row in enumerate(self.modules):
            for c, val in enumerate(row):
                if val:
                    x0 = (c + quiet_zone) * box_size
                    y0 = (r + quiet_zone) * box_size
                    draw.rectangle([x0, y0, x0 + box_size - 1, y0 + box_size - 1], fill=(17, 24, 39))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    def to_data_url(self, box_size: int = 8) -> str:
        """Return base64 PNG data URL."""
        b64 = base64.b64encode(self.to_png_bytes(box_size=box_size)).decode("ascii")
        return f"data:image/png;base64,{b64}"


def generate_qr(text: str) -> QrMatrix:
    """Encode text into an optimal-mask QR Code matrix (ECC M)."""
    payload = text.encode("utf-8")
    version = _choose_version(len(payload))
    data_cw = _encode_data_codewords(payload, version)
    stream_bits = _interleave_blocks(data_cw, version)
    base_grid, func = _draw_function_patterns(version)
    _place_data_bits(base_grid, func, stream_bits)

    best_grid = None
    best_score = 10**9
    for mask_id in range(8):
        candidate = _apply_mask_and_format(base_grid, func, mask_id)
        score = _penalty_score(candidate)
        if score < best_score:
            best_score = score
            best_grid = candidate

    assert best_grid is not None
    return QrMatrix(version=version, modules=best_grid)
