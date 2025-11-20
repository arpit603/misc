#!/usr/bin/env python3
import argparse, os, math, struct, sys
from PIL import Image
import numpy as np

MAGIC = b"PYIM"  # identifies our payload
# Header: MAGIC (4) + name_len (H) + file_size (I) + filename (name_len)
# struct format for fixed part: >4sHI  (big-endian)

def build_header(src_path, payload: bytes) -> bytes:
    fname = os.path.basename(src_path).encode("utf-8")
    if len(fname) > 65535:
        raise ValueError("Filename too long for header.")
    return struct.pack(">4sHI", MAGIC, len(fname), len(payload)) + fname

def parse_header(blob: bytes):
    if len(blob) < 4 + 2 + 4:
        raise ValueError("Blob too small for header.")
    magic, name_len, file_size = struct.unpack(">4sHI", blob[:10])
    if magic != MAGIC:
        raise ValueError("Magic header not found (not our image).")
    end = 10 + name_len
    if len(blob) < end:
        raise ValueError("Header filename truncated.")
    fname = blob[10:end].decode("utf-8", errors="replace")
    return fname, file_size, end

# ---------- Mode A: Raw pack into a PNG (visible noise) ----------

def encode_raw_to_png(src_path: str, out_png: str):
    data = open(src_path, "rb").read()
    header = build_header(src_path, data)
    payload = header + data
    n_bytes = len(payload)

    # each pixel has 3 channels (RGB) => 3 bytes capacity/pixel
    n_pixels = math.ceil(n_bytes / 3)
    w = math.ceil(math.sqrt(n_pixels))
    h = math.ceil(n_pixels / w)

    # allocate and fill
    buf = np.zeros((h, w, 3), dtype=np.uint8).reshape(-1)
    buf[:n_bytes] = np.frombuffer(payload, dtype=np.uint8)
    img = Image.fromarray(buf.reshape(h, w, 3), mode="RGB")
    img.save(out_png)
    print(f"[OK] Encoded {len(data)} bytes from '{src_path}' into '{out_png}' ({w}x{h}).")

def decode_raw_from_png(png_path: str, out_dir: str = "."):
    img = Image.open(png_path).convert("RGB")
    arr = np.array(img, dtype=np.uint8).reshape(-1)
    blob = bytes(arr)
    # Parse our header, then slice exact file_size
    fname, file_size, header_end = parse_header(blob)
    out_path = os.path.join(out_dir, fname)
    content = blob[header_end:header_end + file_size]
    if len(content) != file_size:
        raise ValueError("Image did not contain full payload (truncated).")
    with open(out_path, "wb") as f:
        f.write(content)
    print(f"[OK] Decoded to '{out_path}' ({file_size} bytes).")

# ---------- Mode B: LSB stego into a cover image ----------

def bytes_to_bits(b: bytes):
    for byte in b:
        for i in range(8)[::-1]:  # msb -> lsb
            yield (byte >> i) & 1

def bits_to_bytes(bits_iter, n_bits):
    out = bytearray()
    val = 0
    cnt = 0
    for _ in range(n_bits):
        bit = next(bits_iter)
        val = (val << 1) | bit
        cnt += 1
        if cnt == 8:
            out.append(val)
            val = 0
            cnt = 0
    return bytes(out)

def encode_lsb_into_cover(src_path: str, cover_img_path: str, out_png: str):
    data = open(src_path, "rb").read()
    header = build_header(src_path, data)
    payload = header + data

    # Serialize as: total_payload_len (32-bit) + payload bytes
    packet = struct.pack(">I", len(payload)) + payload
    bits = list(bytes_to_bits(packet))

    cover = Image.open(cover_img_path).convert("RGB")
    arr = np.array(cover, dtype=np.uint8)
    h, w, c = arr.shape
    capacity_bits = h * w * c
    if len(bits) > capacity_bits:
        need_px = math.ceil(len(bits) / 3)
        need_w = math.ceil(math.sqrt(need_px))
        need_h = math.ceil(need_px / need_w)
        raise ValueError(
            f"Cover too small. Need ~{need_w}x{need_h} or larger (currently {w}x{h})."
        )

    flat = arr.reshape(-1)
    # Toggle LSB to match our bitstream
    for i, bit in enumerate(bits):
        flat[i] = (flat[i] & 0xFE) | bit

    stego = Image.fromarray(flat.reshape(h, w, 3), mode="RGB")
    stego.save(out_png)
    print(f"[OK] Embedded {len(data)} bytes from '{src_path}' into cover '{cover_img_path}' → '{out_png}'.")

def decode_lsb_from_image(stego_path: str, out_dir: str = "."):
    img = Image.open(stego_path).convert("RGB")
    arr = np.array(img, dtype=np.uint8).reshape(-1)

    # Read first 32 bits for payload length
    bitstream = ((arr[i] & 1) for i in range(arr.size))
    length_bytes = bits_to_bytes(bitstream, 32)
    (payload_len,) = struct.unpack(">I", length_bytes)

    total_bits_needed = (payload_len) * 8
    payload_bytes = bits_to_bytes(bitstream, total_bits_needed)

    # Now parse header from payload_bytes
    fname, file_size, header_end = parse_header(payload_bytes)
    content = payload_bytes[header_end:header_end + file_size]
    if len(content) != file_size:
        raise ValueError("Stego image payload truncated.")
    out_path = os.path.join(out_dir, fname)
    with open(out_path, "wb") as f:
        f.write(content)
    print(f"[OK] Extracted to '{out_path}' ({file_size} bytes).")

# ---------- CLI ----------

def main():
    p = argparse.ArgumentParser(
        description="Hide/pack a file into an image and recover it."
    )

    sub = p.add_subparsers(dest="cmd", required=True)

    # Raw pack
    enc_raw = sub.add_parser("encode-raw", help="Pack bytes directly into a PNG (noise-like).")
    enc_raw.add_argument("src_file", help="Path to file to hide (e.g., script.py)")
    enc_raw.add_argument("out_png", help="Output PNG path")

    dec_raw = sub.add_parser("decode-raw", help="Recover file from a raw-packed PNG.")
    dec_raw.add_argument("png_path", help="Input PNG created by encode-raw")
    dec_raw.add_argument("--out-dir", default=".", help="Where to write recovered file")

    # LSB stego
    enc_lsb = sub.add_parser("encode-lsb", help="Hide file inside a cover image using LSB.")
    enc_lsb.add_argument("src_file", help="Path to file to hide (e.g., script.py)")
    enc_lsb.add_argument("cover_image", help="Path to cover image (PNG/JPG)")
    enc_lsb.add_argument("out_png", help="Output stego PNG")

    dec_lsb = sub.add_parser("decode-lsb", help="Recover file from an LSB stego image.")
    dec_lsb.add_argument("stego_path", help="Stego image produced by encode-lsb")
    dec_lsb.add_argument("--out-dir", default=".", help="Where to write recovered file")

    args = p.parse_args()

    try:
        if args.cmd == "encode-raw":
            encode_raw_to_png(args.src_file, args.out_png)
        elif args.cmd == "decode-raw":
            decode_raw_from_png(args.png_path, args.out_dir)
        elif args.cmd == "encode-lsb":
            encode_lsb_into_cover(args.src_file, args.cover_image, args.out_png)
        elif args.cmd == "decode-lsb":
            decode_lsb_from_image(args.stego_path, args.out_dir)
    except Exception as e:
        print(f"[ERROR] {e}", file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__":
    main()
