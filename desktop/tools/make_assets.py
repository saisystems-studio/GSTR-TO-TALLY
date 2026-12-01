"""Writes assets/app.ico (if missing) and the version resources used by the three executables. Standard library only."""
import struct
import sys
import zlib
from pathlib import Path

root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root / "src"))
import desktop_common as common  # noqa: E402


def png(size):
    """The blue rounded square and white 'GT' arrow mark of the web application's brand badge."""
    def inside(x, y):
        r = 0.2
        cx, cy = min(max(x, r), 1 - r), min(max(y, r), 1 - r)
        return (x - cx) ** 2 + (y - cy) ** 2 <= r * r

    def mark(x, y):   # document outline with an arrow into it
        arrow = (0.20 <= x <= 0.56 and 0.45 <= y <= 0.55) or (0.50 <= x <= 0.68 and abs(y - 0.5) <= 0.68 - x)
        frame = 0.40 <= x <= 0.80 and 0.20 <= y <= 0.80 and not (0.48 <= x <= 0.72 and 0.28 <= y <= 0.72) and not (x < 0.5 and 0.36 <= y <= 0.64)
        return arrow or frame
    rows = []
    for j in range(size):
        row = bytearray([0])
        for i in range(size):
            hit = ink = 0
            for a in (0.17, 0.5, 0.83):
                for b in (0.17, 0.5, 0.83):
                    x, y = (i + a) / size, (j + b) / size
                    hit += inside(x, y)
                    ink += mark(x, y)
            t = ink / 9
            row += bytes([round(8 + 247 * t), round(104 + 151 * t), round(209 + 46 * t), round(255 * hit / 9)])
        rows.append(bytes(row))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))


icon = root / "assets" / "app.ico"
if not icon.exists():
    sizes = (16, 24, 32, 48, 64, 128, 256)
    images = [png(s) for s in sizes]
    offset, head, body = 6 + 16 * len(sizes), struct.pack("<HHH", 0, 1, len(sizes)), b""
    for s, data in zip(sizes, images):
        head += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
        body += data
    icon.write_bytes(head + body)

numbers = tuple(int(n) for n in (common.VERSION + ".0").split("."))
build = root / "build"
build.mkdir(exist_ok=True)
for key, exe, text in (("backend", "GSTR2TallyBackend.exe", "GSTR2Tally Desktop Backend"), ("desktop", "GSTR2TallyDesktop.exe", "GSTR2Tally Desktop"),
                       ("connector", "GSTR2TallyDesktopConnector.exe", "GSTR2Tally Desktop Connector")):
    (build / f"version_{key}.txt").write_text(f"""VSVersionInfo(ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, mask=0x3f, flags=0, OS=0x40004, fileType=1, subtype=0, date=(0, 0)),
kids=[StringFileInfo([StringTable('040904B0', [StringStruct('CompanyName', 'Sai Infosys'), StringStruct('FileDescription', '{text}'),
StringStruct('FileVersion', '{common.VERSION}'), StringStruct('ProductName', 'GSTR2Tally Desktop'), StringStruct('ProductVersion', '{common.VERSION}'),
StringStruct('OriginalFilename', '{exe}')])]), VarFileInfo([VarStruct('Translation', [1033, 1200])])])""", encoding="utf-8")
print(common.VERSION)
