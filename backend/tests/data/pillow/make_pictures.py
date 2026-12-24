"""Pictures written by Pillow, as fixtures for the picture importer (run with a Python that has Pillow)."""

import sys
from pathlib import Path

import PIL
from PIL import Image, ImageDraw, PngImagePlugin, TiffImagePlugin

out = Path(sys.argv[1])
out.mkdir(exist_ok=True)
im = Image.new("RGB", (48, 32), (30, 60, 120))
ImageDraw.Draw(im).rectangle((8, 8, 24, 20), fill=(240, 240, 235))
exif = Image.Exif()
exif[0x010F] = "Fictional Camera Co"
exif[0x0110] = "FC-2"
exif[0x0112] = 3
exif[0x0132] = "2025:03:14 15:41:09"
exif[0x010E] = "bay 3 — Zażółć"
ifd = exif.get_ifd(0x8769)
ifd[0x9003] = "2025:03:14 15:40:58"
ifd[0x9011] = "-04:00"
ifd[0x9291] = "250"
ifd[0xA002] = 48
ifd[0xA003] = 32
gps = exif.get_ifd(0x8825)
R = TiffImagePlugin.IFDRational
gps[1] = "N"
gps[2] = (R(40), R(41), R(240, 100))
gps[3] = "W"
gps[4] = (R(74), R(0), R(3600, 100))
gps[5] = 0
gps[6] = R(41, 10)
gps[7] = (R(19), R(40), R(58))
gps[29] = "2025:03:14"
im.save(out / "pillow.jpg", quality=80, exif=exif, comment=b"written by Pillow")
im.save(out / "pillow_progressive.jpg", quality=80, progressive=True, exif=exif)
meta = PngImagePlugin.PngInfo()
meta.add_text("Title", "A fictional title")
meta.add_text("Comment", "a long comment " * 100, zip=True)
meta.add_itxt("Description", "Zażółć gęślą jaźń", lang="pl", tkey="Opis")
im.save(out / "pillow.png", pnginfo=meta, exif=exif)
im.convert("P").save(out / "pillow.gif", comment=b"gif comment by Pillow")
frames = []
for n in range(3):
    frame = Image.new("RGB", (20, 10), (250, 250, 250))
    ImageDraw.Draw(frame).rectangle((n * 5, 2, n * 5 + 4, 7), fill=(200, 30, 30))
    frames.append(frame)
frames[0].save(out / "pillow_anim.gif", save_all=True, append_images=frames[1:], duration=100, loop=0)
im.save(out / "pillow.bmp")
im.save(out / "pillow.webp", quality=70, exif=exif)
im.save(out / "pillow_lossless.webp", lossless=True)
im.save(out / "pillow.tif", exif=exif, compression="tiff_deflate")
im.convert("L").save(out / "pillow_grey.png")
frames[0].save(out / "pillow_anim.png", save_all=True, append_images=frames[1:], duration=100)
print(PIL.__version__, sorted(p.name for p in out.iterdir()))
