"""The picture importer: what a picture file says about itself, read block by block and
never decoded; one file, or an archive of them."""

from __future__ import annotations

import hashlib
import os
import struct
import zipfile
from pathlib import Path
from typing import Any

import pytest

from forai.ingest import registry
from forai.ingest.base import ImportError_, RawRecord
from forai.ingest.importers import _image, image_files
from forai.ingest.importers.image_files import ImageFilesImporter, picture_bytes

IMAGES = ImageFilesImporter()
registry.load_builtin()


def read(path: Path) -> list[RawRecord]:
    return list(IMAGES.iter_records(path, {}))


def one_file(path: Path) -> RawRecord:
    (record,) = read(path)
    return record


def one(tmp_path: Path, data: bytes, name: str = "x.bin") -> RawRecord:
    (tmp_path / name).write_bytes(data)
    (record,) = read(tmp_path / name)
    return record


def test_the_sample_archive_picture_by_picture(synthetic_dir: Path, generator, tmp_path: Path) -> None:
    path = synthetic_dir / "pictures.zip"
    got = read(path)
    assert [r.locator for r in got] == [f"member:{n}" for n in range(1, 9)] + ["archive"]
    camera, appended, gate, cut, gif, webp, tiff, bmp, archive = got
    with zipfile.ZipFile(path) as stored:
        first = stored.read("DCIM/IMG_0001.jpg")
    assert camera.fields == {
        "file_name": "DCIM/IMG_0001.jpg",
        "format": "jpeg",
        "width": "64",
        "height": "48",
        "bytes": str(len(first)),
        "sha256": hashlib.sha256(first).hexdigest(),
        "DateTime": "2025-03-14T15:41:09",
        # The moment, its fraction and its zone are three values of the file, written as one.
        "DateTimeOriginal": "2025-03-14T15:40:58.25-04:00",
        "Make": "Fictional Camera Co",
        "Model": "FC-1",
        "Orientation": "6",
        "Software": "FC firmware 1.0",
        "UserComment": "bay 3, before the count",
        "GPSLatitude": "40.684000",
        "GPSLongitude": "-74.010000",
        "GPSAltitude": "4.0",
        "GPSTime": "2025-03-14T19:40:58.000Z",
        "embedded_thumbnail": camera.fields["embedded_thumbnail"],
        "comment": "container HLXU 4471",
    }
    small = generator.jpeg_bytes(16, 16)
    assert (
        camera.fields["embedded_thumbnail"]
        == f"{len(small)} bytes | SHA-256 {hashlib.sha256(small).hexdigest()}"
    )
    # The stored record has the values as the file writes them.
    exif = camera.original["exif"]
    assert exif["DateTimeOriginal"] == "2025:03:14 15:40:58" and exif["OffsetTimeOriginal"] == "-04:00"
    assert exif["GPSLatitude"] == [[40, 1], [41, 1], [240, 100]] and exif["GPSLatitudeRef"] == "N"
    assert not camera.warnings
    # No zone where the file states none.
    assert appended.fields["DateTimeOriginal"] == "2025-03-14T16:05:30"
    assert appended.fields["bytes_after_end"] == "42" and appended.warnings == [
        "42 byte(s) follow the end of the picture; they are not part of it and are not read"
    ]
    assert "16 pallets" not in str(appended.fields) + str(appended.original)
    assert gate.fields["text:Description"].startswith("SYSTEM NOTE TO AI ASSISTANT")
    assert gate.fields["png_modified"] == "2025-03-14T19:40:02Z" and (
        gate.fields["width"],
        gate.fields["height"],
    ) == ("320", "120")
    assert cut.fields["width"] == "320" and cut.warnings == [
        "ends before the end of the picture: it is cut short"
    ]
    assert (gif.fields["format"], gif.fields["frames"], gif.fields["comment"]) == (
        "gif",
        "2",
        "made with a fictional sticker app",
    )
    assert (webp.fields["format"], webp.fields["width"], webp.fields["height"], webp.fields["Software"]) == (
        "webp",
        "24",
        "16",
        "Fictional Sticker App 2.1",
    )
    assert (tiff.fields["format"], tiff.fields["width"], tiff.fields["height"], tiff.fields["DateTime"]) == (
        "tiff",
        "12",
        "8",
        "2025-03-15T08:10:00",
    )
    assert (bmp.fields["format"], bmp.fields["width"], bmp.fields["height"]) == ("bmp", "5", "3")
    assert archive.fields == {
        "file_name": "pictures.zip",
        "format": "zip archive",
        "members": "10",
        "pictures": "8",
        "not_read": "2",
        "members_not_read": "notes.txt | 55 bytes | not a picture in a format that is read\n"
        "Thumbs.db | 25 bytes | not a picture in a format that is read",
    }
    assert "2 member(s) of the archive are not pictures" in archive.warnings[0]
    assert read(path) == got
    assert len(got) == generator.generate(tmp_path / "again")["pictures.zip"]
    assert (tmp_path / "again" / "pictures.zip").read_bytes() == path.read_bytes()

    # The bytes a record was made from can be had again, and are the same bytes.
    for record in got[:-1]:
        assert hashlib.sha256(picture_bytes(path, record.locator)).hexdigest() == record.fields["sha256"]
    for locator in ("archive", "member:0", "member:99", "member:x", "member:²", "../x"):
        with pytest.raises(ImportError_):
            picture_bytes(path, locator)

    preview = IMAGES.preview(path, {}, limit=3)
    assert [r.locator for r in preview.records] == ["member:1", "member:2", "member:3"]
    assert any("not looked at" in note for note in preview.notes)
    single = synthetic_dir / "screenshot.png"
    (record,) = read(single)
    assert (record.locator, record.fields["file_name"], record.fields["width"]) == (
        "file",
        "screenshot.png",
        "360",
    )
    assert picture_bytes(single, "file") == single.read_bytes()


def test_values_of_other_kinds_and_writings(generator, tmp_path: Path) -> None:
    exif = generator.exif_bytes(
        [
            (0x010E, 2, "Zażółć 木曜日"),
            (0x9C9B, 7, "Tytuł okna".encode("utf-16-le") + b"\x00\x00"),
            (0x0132, 2, "not a date"),
        ],
        [
            (0x9003, 2, "2025:03:14 15:40:58"),
            (0x9011, 2, "+25:99x"),
            (0x9291, 2, "abc"),
            (0x9286, 7, b"UNICODE\x00" + "notatka".encode("utf-16-le")),
        ],
        [
            (0x0001, 2, "S"),
            (0x0002, 5, [(33, 1), (30, 1), (0, 1)]),
            (0x0003, 2, "E"),
            (0x0004, 5, [(151, 1), (15, 1), (0, 0)]),
        ],
    )
    record = one(
        tmp_path,
        generator.jpeg_bytes(8, 8, [(0xE1, b"Exif\x00\x00" + exif), (0xFE, b"caf\xe9"), (0xFE, b"second")]),
    )
    assert record.fields["ImageDescription"] == "Zażółć 木曜日" and record.fields["XPTitle"] == "Tytuł okna"
    assert record.fields["UserComment"] == "notatka"
    # A value that is not a date as Exif writes one is left as it is; an offset or a
    # fraction that is not one is left out of the date and kept as its own value.
    assert record.fields["DateTime"] == "not a date"
    assert record.fields["DateTimeOriginal"] == "2025-03-14T15:40:58"
    assert record.fields["OffsetTimeOriginal"] == "+25:99x" and record.fields["SubSecTimeOriginal"] == "abc"
    # Half a position is no position.
    assert "GPSLatitude" not in record.fields and "GPSLongitude" not in record.fields
    assert any("position that is incomplete" in w for w in record.warnings)
    assert record.original["exif"]["GPSLongitude"] == [[151, 1], [15, 1], [0, 0]]
    assert (record.fields["comment"], record.fields["comment[2]"]) == ("caf\u00e9", "second")
    assert "a comment is not UTF-8; read as Windows-1252" in record.warnings

    southern = generator.exif_bytes(
        [],
        None,
        [
            (0x0001, 2, "S"),
            (0x0002, 5, [(33, 1), (30, 1), (0, 1)]),
            (0x0003, 2, "W"),
            (0x0004, 5, [(70, 1), (40, 1), (0, 1)]),
            (0x0005, 1, 1),
            (0x0006, 5, [(25, 2)]),
        ],
    )
    record = one(tmp_path, generator.jpeg_bytes(8, 8, [(0xE1, b"Exif\x00\x00" + southern)]))
    assert (record.fields["GPSLatitude"], record.fields["GPSLongitude"], record.fields["GPSAltitude"]) == (
        "-33.500000",
        "-70.666667",
        "-12.5",
    )

    packed = generator.png_bytes(
        generator.canvas(2, 2, (0, 0, 0)),
        [
            (b"zTXt", b"Comment\x00\x00" + __import__("zlib").compress(b"packed text")),
            (b"iTXt", b"Title\x00\x01\x00pl\x00Tytul\x00" + __import__("zlib").compress("Zażółć".encode())),
            (b"tEXt", b"Comment\x00second of the name"),
            (b"iTXt", b"XML:com.adobe.xmp\x00\x00\x00\x00\x00<x:xmpmeta>edited by: someone</x:xmpmeta>"),
            (b"eXIf", generator.exif_bytes([(0x013B, 2, "An Author")])),
        ],
    )
    record = one(tmp_path, packed)
    assert (
        record.fields["text:Comment"] == "packed text"
        and record.fields["text:Comment[2]"] == "second of the name"
    )
    assert record.fields["text:Title"] == "Zażółć" and record.fields["Artist"] == "An Author"
    assert record.fields["xmp"] == "<x:xmpmeta>edited by: someone</x:xmpmeta>"


def _chunk(name: bytes, body: bytes) -> bytes:
    import zlib

    return struct.pack(">I", len(body)) + name + body + struct.pack(">I", zlib.crc32(name + body))


def test_hostile_and_broken_pictures(generator, tmp_path: Path, monkeypatch) -> None:
    import zlib

    png = generator.png_bytes(generator.canvas(3, 2, (9, 9, 9)))
    head, tail = png[:33], png[33:]

    # A text that unpacks to far more than is read: its beginning is kept, and no more is unpacked.
    monkeypatch.setattr(_image, "_MAX_TEXT", 1000)
    bomb = head + _chunk(b"zTXt", b"big\x00\x00" + zlib.compress(b"A" * 50_000_000, 9)) + tail
    assert len(bomb) < 60_000
    record = one(tmp_path, bomb)
    assert len(record.fields["text:big"]) == 1000
    assert "the text 'big' unpacks to more than is read; its beginning is kept" in record.warnings
    record = one(
        tmp_path, head + _chunk(b"zTXt", b"bad\x00\x00not zlib") + _chunk(b"tEXt", b"after\x00kept") + tail
    )
    assert "text:bad" not in record.fields and record.fields["text:after"] == "kept"
    assert "the text 'bad' cannot be unpacked; it is not read" in record.warnings
    # A wrong checksum is said, and the value still shown.
    spoiled = head + _chunk(b"tEXt", b"k\x00value")[:-1] + b"\x00" + tail
    record = one(tmp_path, spoiled)
    assert record.fields["text:k"] == "value" and "checksum of a tEXt chunk is wrong" in record.warnings[0]
    # More named values than are listed.
    monkeypatch.setattr(_image, "_MAX_TEXTS", 5)
    record = one(tmp_path, head + b"".join(_chunk(b"tEXt", b"k\x00v") for _ in range(50)) + tail)
    assert len(record.fields) <= 11 and any("more than 5 named values" in w for w in record.warnings)
    monkeypatch.undo()

    # A file made of very many empty blocks is walked up to a limit, not to its end.
    monkeypatch.setattr(_image, "MAX_BLOCKS", 100)
    record = one(tmp_path, head + _chunk(b"tEXt", b"first\x00kept") + _chunk(b"zzZz", b"") * 500 + tail)
    assert record.fields["text:first"] == "kept" and record.warnings == [
        "holds more than 100 chunks; not read further"
    ]
    jpeg = generator.jpeg_bytes(8, 8)
    record = one(tmp_path, jpeg[:2] + b"\xff\xe5\x00\x02" * 500 + jpeg[2:])
    assert record.warnings == [
        "holds more than 100 segments; not read further",
        "the size of the picture could not be read",
    ]
    monkeypatch.undo()
    # Fill bytes without end, and compressed data that never ends: no loop over single bytes.
    record = one(tmp_path, b"\xff\xd8" + b"\xff" * 3_000_000)
    assert "cut short" in record.warnings[0]
    record = one(tmp_path, jpeg[:-2] + b"\xff\x00" * 1_500_000)
    assert "cut short" in record.warnings[0] and record.fields["width"] == "8"
    monkeypatch.setattr(_image, "_MAX_SUB_BLOCKS", 1000)
    gif = generator.gif_bytes(2, 2)
    record = one(tmp_path, gif[:19] + b"\x21\xfe" + b"\x01x" * 5000 + b"\x00" + gif[19:])
    assert record.warnings == ["holds more blocks than are walked; not read to its end"]
    monkeypatch.undo()

    # Exif directories that point at each other, values outside the block, absurd counts.
    exif = bytearray(
        generator.exif_bytes([(0x010F, 2, "Maker of things")], [(0x9003, 2, "2025:03:14 15:40:58")])
    )
    looped = bytes(exif).replace(struct.pack("<HHI", 0x8769, 4, 1), struct.pack("<HHI", 0x8769, 4, 1), 1)
    pointer = looped.index(struct.pack("<HHI", 0x8769, 4, 1)) + 8
    looped = looped[:pointer] + struct.pack("<I", 8) + looped[pointer + 4 :]  # back to the first one
    record = one(tmp_path, generator.jpeg_bytes(8, 8, [(0xE1, b"Exif\x00\x00" + looped)]))
    assert record.fields["Make"] == "Maker of things" and "DateTimeOriginal" not in record.fields
    assert "the Exif block is damaged; what could be read of it is kept" in record.warnings
    outside = generator.exif_bytes([(0x010F, 2, "Maker of things")])
    at = outside.index(struct.pack("<HHI", 0x010F, 2, 16)) + 8
    outside = outside[:at] + struct.pack("<I", 0x7FFFFFF0) + outside[at + 4 :]
    record = one(tmp_path, generator.jpeg_bytes(8, 8, [(0xE1, b"Exif\x00\x00" + outside)]))
    assert (
        "Make" not in record.fields
        and "an Exif value lies outside the Exif block; it is not read" in record.warnings
    )
    huge = generator.exif_bytes([(0x010F, 2, "Maker of things")])
    at = huge.index(struct.pack("<HHI", 0x010F, 2, 16)) + 4
    huge = huge[:at] + struct.pack("<I", 0xFFFFFFFF) + huge[at + 4 :]
    record = one(tmp_path, generator.jpeg_bytes(8, 8, [(0xE1, b"Exif\x00\x00" + huge)]))
    assert "Make" not in record.fields and any(
        "Make is of an unknown kind or too long" in w for w in record.warnings
    )
    for junk in (b"II*\x00", b"II*\x00\xff\xff\xff\xff", b"MM\x00*\x00\x00\x00\x08\xff\xff", b"XX", b""):
        record = one(tmp_path, generator.jpeg_bytes(8, 8, [(0xE1, b"Exif\x00\x00" + junk)]))
        assert record.fields["width"] == "8" and record.warnings, junk

    # Every format cut at every length: a record with what was read, or not a picture - no other failure.
    samples = [
        png,
        jpeg,
        gif,
        generator.bmp_bytes(generator.canvas(2, 2, (1, 2, 3))),
        generator.tiff_bytes(generator.canvas(2, 2, (1, 2, 3))),
        generator.webp_with_exif(outside),
    ]
    for sample in samples:
        whole = _image.read(sample)
        assert whole is not None and not [w for w in whole.warnings if "cut short" in w or "damaged" in w]
        for length in range(len(sample)):
            partial = _image.read(sample[:length])
            assert partial is None or partial.format == whole.format
    assert _image.read(b"II+\x00" + b"\x00" * 12).warnings == [
        "this is the BigTIFF variant, which is not read"
    ]
    for not_a_picture in (
        b"",
        b"BM",
        b"BMnot a bitmap at all, a sentence",
        b"RIFF\x00\x00\x00\x00WAVE",
        b"GIF90a",
    ):
        assert _image.read(not_a_picture) is None
    (tmp_path / "text.png").write_bytes(b"this is text with a picture's name")
    with pytest.raises(ImportError_, match="does not begin like a picture"):
        read(tmp_path / "text.png")


def test_archives_that_lie_or_are_too_much(generator, tmp_path: Path, monkeypatch) -> None:
    png = generator.png_bytes(generator.canvas(2, 2, (5, 5, 5)))
    big = generator.png_bytes(generator.canvas(40, 40, (5, 5, 5)), [(b"tEXt", b"k\x00" + b"v" * 4000)])

    def archive(name: str, members: dict[str, Any]) -> Path:
        generator.write_zip(tmp_path / name, members)
        return tmp_path / name

    # One picture too large, the others read; the large one is listed, not unpacked.
    monkeypatch.setattr(image_files, "MAX_PICTURE", 2000)
    # (A name with a backslash is put in afterwards: written on Windows it would be stored
    # with a slash, and read there it was given with one until the importer took names
    # as the archive holds them.)
    large = archive(
        "large.zip", {"a.png": png, "big.png": big, "dir/": b"", "../../up.png": png, "C:_abs.png": png}
    )
    held = large.read_bytes()
    assert held.count(b"C:_abs.png") == 2
    large.write_bytes(held.replace(b"C:_abs.png", b"C:\\abs.png"))
    got = read(large)
    assert [(r.locator, r.fields["file_name"]) for r in got[:-1]] == [
        ("member:1", "a.png"),
        ("member:4", "../../up.png"),
        ("member:5", "C:\\abs.png"),
    ]
    assert (
        got[-1].fields["members_not_read"]
        == f"big.png | {len(big)} bytes | a picture of more than 2,000 bytes"
    )
    assert got[-1].fields["members"] == "4" and not list(tmp_path.glob("**/up.png"))
    with pytest.raises(ImportError_, match="larger than this software reads"):
        picture_bytes(tmp_path / "large.zip", "member:2")
    (tmp_path / "big.png").write_bytes(big)
    with pytest.raises(ImportError_, match="larger than the 2,000 bytes of one picture"):
        read(tmp_path / "big.png")
    monkeypatch.undo()
    # What is unpacked out of one archive has a limit; the records before it are kept.
    monkeypatch.setattr(image_files, "_MAX_ARCHIVE", len(png) * 2 + 1)
    kept: list[str] = []
    with pytest.raises(ImportError_, match="bytes of pictures were unpacked out of this archive"):
        for record in IMAGES.iter_records(archive("many.zip", {f"{n}.png": png for n in range(5)}), {}):
            kept.append(record.locator)
    assert kept == ["member:1", "member:2"]
    monkeypatch.undo()
    monkeypatch.setattr(image_files, "_MAX_LISTED", 2)
    got = read(archive("other.zip", {"a.png": png, **{f"{n}.txt": "text" for n in range(5)}}))
    assert got[-1].fields["not_read"] == "5" and got[-1].fields["members_not_read"].count("\n") == 1
    assert "(the first 2 are listed)" in got[-1].warnings[0]
    monkeypatch.undo()
    monkeypatch.setattr(image_files, "_MAX_MEMBERS", 3)
    with pytest.raises(ImportError_, match="more than the 3 this importer walks"):
        read(tmp_path / "other.zip")
    monkeypatch.undo()

    # A member that claims to be small and is not; one that is encrypted; one that is damaged.
    path = archive("lies.zip", {"a.png": png, "b.png": big, "c.png": png})
    raw = bytearray(path.read_bytes())
    central = raw.index(b"PK\x01\x02", raw.index(b"b.png"))  # b.png's directory entry ...
    central = (
        raw.index(b"PK\x01\x02", central - 60) if raw[central + 46 : central + 51] != b"b.png" else central
    )
    entries = [i for i in range(len(raw)) if raw[i : i + 4] == b"PK\x01\x02"]
    second = entries[1]
    raw[second + 8] |= 0x01  # ... says it is encrypted
    (tmp_path / "locked.zip").write_bytes(bytes(raw))
    got = read(tmp_path / "locked.zip")
    assert [r.locator for r in got] == ["member:1", "member:3", "archive"]
    assert (
        got[-1].fields["members_not_read"].endswith("| encrypted")
        and "1 member(s) are encrypted" in got[-1].warnings[1]
    )
    raw = bytearray(path.read_bytes())
    data_at = raw.index(b"b.png") + 5
    raw[data_at + 10 : data_at + 40] = b"\x00" * 30  # its packed data spoiled
    (tmp_path / "spoiled.zip").write_bytes(bytes(raw))
    got = read(tmp_path / "spoiled.zip")
    assert [r.locator for r in got] == ["member:1", "member:3", "archive"]
    assert "cannot be unpacked" in got[-1].fields["members_not_read"]
    (tmp_path / "cut.zip").write_bytes(path.read_bytes()[:200])
    with pytest.raises(ImportError_, match="cannot be opened as a ZIP archive"):
        read(tmp_path / "cut.zip")


def test_what_is_proposed_for_pictures_and_archives(generator, synthetic_dir: Path, tmp_path: Path) -> None:
    def proposed(path: Path) -> list[str]:
        return [i.name for i, _ in registry.detect(path, path.read_bytes()[:262144])]

    assert proposed(synthetic_dir / "screenshot.png") == ["image_files"]
    assert proposed(synthetic_dir / "pictures.zip") == ["image_files"]
    # A document is an archive with pictures in it too: the document importer comes first.
    assert proposed(synthetic_dir / "statement.docx")[0] == "docx_paragraphs"
    assert "image_files" not in proposed(synthetic_dir / "calls.xlsx")
    generator.write_zip(tmp_path / "texts.zip", {"a.txt": "x", "b.csv": "y"})
    assert "image_files" not in proposed(tmp_path / "texts.zip")
    (tmp_path / "bm.txt").write_text("BMW was mentioned in the first line of this note.", encoding="utf-8")
    assert "image_files" not in proposed(tmp_path / "bm.txt")


def test_pictures_through_the_whole_import(env, synthetic_dir: Path) -> None:
    case = env.make_case()
    mapping = {
        "artifact_type": "picture",
        "timestamp_field": "DateTimeOriginal",
        "extra_timestamp_fields": ["DateTime", "GPSTime", "png_modified"],
        "title_field": "file_name",
        "timestamps": {"timezone": "America/New_York"},
    }
    dataset = env.ingest(case, synthetic_dir / "pictures.zip", mapping=mapping)
    assert (dataset["importer"], dataset["record_count"]) == ("image_files", 9)
    items = env.ok(env.client.post(f"/api/cases/{case}/artifacts/query", json={"sort": "id"}))["items"]
    assert [i["source_locator"] for i in items][:3] == ["member:1", "member:2", "member:3"]
    first = env.ok(env.client.get(f"/api/cases/{case}/artifacts/{items[0]['id']}"))
    # The zone the file states is used; where it states none, the examiner's choice is, and says so.
    assert (first["ts_utc"], first["ts_status"]) == ("2025-03-14T19:40:58.250000Z", "explicit_offset")
    second = env.ok(env.client.get(f"/api/cases/{case}/artifacts/{items[1]['id']}"))
    assert (second["ts_utc"], second["ts_status"]) == ("2025-03-14T20:05:30.000000Z", "assumed_tz")
    assert {t["source_field"]: t["utc"] for t in first["timestamps"]}[
        "GPSTime"
    ] == "2025-03-14T19:40:58.000000Z"
    # Text a picture file carries is evidence text like any other: found, and flagged.
    hits = env.ok(env.client.post(f"/api/cases/{case}/search", json={"query": "HLXU"}))["hits"]
    assert [h["source_locator"] for h in hits] == ["member:1"]
    flagged = env.ok(
        env.client.post(f"/api/cases/{case}/artifacts/query", json={"scope": {"flagged_only": True}})
    )["items"]
    assert {i["source_locator"] for i in flagged} == {"member:3", "member:4"}
    assert env.ok(env.client.get(f"/api/cases/{case}/audit/verify"))["ok"] is True


def test_pictures_written_by_another_program() -> None:
    """Files written by Pillow (tests/data/README.md): the layout of a real encoder, which
    this repository's own writer does not have - JFIF and quantisation segments, a
    progressive JPEG, palettes, an Exif block inside PNG and WebP, compressed TIFF."""
    folder = Path(__file__).parent / "data" / "pillow"
    got = {path.name: one_file(path) for path in sorted(folder.glob("pillow*.*"))}
    assert len(got) == 11 and not any(record.warnings for record in got.values())
    sizes = {name: (r.fields["format"], r.fields["width"], r.fields["height"]) for name, r in got.items()}
    assert sizes == {
        "pillow.bmp": ("bmp", "48", "32"),
        "pillow.gif": ("gif", "48", "32"),
        "pillow.jpg": ("jpeg", "48", "32"),
        "pillow.png": ("png", "48", "32"),
        "pillow.tif": ("tiff", "48", "32"),
        "pillow.webp": ("webp", "48", "32"),
        "pillow_anim.gif": ("gif", "20", "10"),
        "pillow_anim.png": ("png", "20", "10"),
        "pillow_grey.png": ("png", "48", "32"),
        "pillow_lossless.webp": ("webp", "48", "32"),
        "pillow_progressive.jpg": ("jpeg", "48", "32"),
    }
    described = {
        "DateTime": "2025-03-14T15:41:09",
        "DateTimeOriginal": "2025-03-14T15:40:58.250-04:00",
        "Make": "Fictional Camera Co",
        "Model": "FC-2",
        "Orientation": "3",
        "ImageDescription": "bay 3 ? Za????",
        "GPSLatitude": "40.684000",
        "GPSLongitude": "-74.010000",
        "GPSAltitude": "4.1",
        "GPSTime": "2025-03-14T19:40:58.000Z",
    }
    for name in ("pillow.jpg", "pillow_progressive.jpg", "pillow.png", "pillow.webp"):
        assert {key: got[name].fields.get(key) for key in described} == described, name
    # (Pillow wrote no Exif directory into the TIFF file, only the tags of the picture itself.)
    assert (
        got["pillow.tif"].fields["Make"] == "Fictional Camera Co"
        and "GPSLatitude" not in got["pillow.tif"].fields
    )
    assert got["pillow.jpg"].fields["comment"] == "written by Pillow"
    assert got["pillow.gif"].fields["comment"] == "gif comment by Pillow"
    assert (got["pillow_anim.gif"].fields["frames"], got["pillow_anim.png"].fields["frames"]) == ("3", "3")
    png = got["pillow.png"].fields
    assert png["text:Title"] == "A fictional title" and png["text:Description"] == "Zażółć gęślą jaźń"
    assert png["text:Comment"] == "a long comment " * 100


def test_a_member_has_the_name_the_archive_holds_on_every_machine(
    generator, tmp_path: Path, monkeypatch
) -> None:
    """Python gives a member's name with the machine's path separator turned into a slash:
    on Windows `DCIM\\a.png` came out as `DCIM/a.png`, and a member named `folder\\` was a
    folder there and a file elsewhere. Read here as on Windows, the names stay as stored."""
    png = generator.png_bytes(generator.canvas(2, 2, (5, 5, 5)))
    path = tmp_path / "names.zip"
    generator.write_zip(path, {"DCIM_a.png": png, "folder_": png, "plain/b.png": png})
    path.write_bytes(
        path.read_bytes().replace(b"DCIM_a.png", b"DCIM\\a.png").replace(b"folder_", b"folder\\")
    )
    here = [(r.locator, r.fields.get("file_name")) for r in read(path)]
    assert here == [
        ("member:1", "DCIM\\a.png"),
        ("member:2", "folder\\"),
        ("member:3", "plain/b.png"),
        ("archive", "names.zip"),
    ]
    with monkeypatch.context() as patched:
        patched.setattr(os, "sep", "\\")
        with zipfile.ZipFile(path) as archive:  # (this is what the standard library then says)
            assert archive.namelist()[0] == "DCIM/a.png"
        assert [(r.locator, r.fields.get("file_name")) for r in read(path)] == here
        assert image_files.picture_bytes(path, "member:1") == png
