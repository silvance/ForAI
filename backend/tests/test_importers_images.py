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
    assert record.warnings == [
        "the value 'text:big' is longer than is kept of one value (packed into 48,611 bytes; it unpacks "
        "to more than is read): its first 1,000 characters are kept"
    ]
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
    assert [k for k in record.fields if k.startswith("text:")] == ["text:k"] + [
        f"text:k[{n}]" for n in (2, 3, 4, 5)
    ]
    assert record.warnings == ["holds more than 5 named values; 45 further value(s) are not kept"]
    assert record.original["values_not_listed"] == 45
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


# ---- what an independent review of the picture reader found --------------------------------


def _png_with(generator, *chunks: tuple[bytes, bytes]) -> bytes:
    png = generator.png_bytes(generator.canvas(3, 2, (9, 9, 9)))
    return png[:33] + b"".join(_chunk(name, body) for name, body in chunks) + png[33:]


def test_every_value_read_is_in_the_stored_record_and_what_is_not_kept_is_said(
    generator, tmp_path: Path, monkeypatch
) -> None:
    """The values were only in the search text, which is cut at a length: a long value
    pushed a comment behind it out of the case, under a warning that the original record
    was intact."""
    record = one(tmp_path, _png_with(generator, (b"tEXt", b"Comment\x00MEET AT PIER NINE")))
    assert record.original["values"] == {"text:Comment": "MEET AT PIER NINE"}
    assert record.fields["text:Comment"] == "MEET AT PIER NINE"

    monkeypatch.setattr(_image, "_MAX_TEXT", 1000)
    monkeypatch.setattr(_image, "MAX_VALUES_TEXT", 2500)
    record = one(
        tmp_path,
        _png_with(
            generator,
            (b"tEXt", b"long\x00" + b"L" * 5000),
            (b"tEXt", b"second\x00" + b"S" * 1000),
            (b"tEXt", b"third\x00" + b"T" * 900),
            (b"tEXt", b"fourth\x00not kept"),
            (b"tEXt", b"empty\x00"),
        ),
    )
    kept = record.original["values"]
    assert {name: len(value) for name, value in kept.items()} == {
        "text:long": 1000,
        "text:second": 1000,
        "text:third": 500,
        "text:empty": 0,
    }
    assert record.original["values_not_kept"] == 1
    assert record.warnings == [
        "the value 'text:long' is longer than is kept of one value (5,000 bytes): its first 1,000 "
        "characters are kept",
        "the values of this file are longer together than one record holds (2,500 characters): of "
        "'text:third' the first 500 characters are kept",
        "1 value(s) are not kept: the values before them fill the 2,500 characters one record holds",
    ]
    # A comment in a GIF file that is longer than is kept: how long it is, is said.
    gif = generator.gif_bytes(2, 2, comment="c" * 3000 + "THE-END")
    record = one(tmp_path, gif)
    assert record.fields["comment"] == "c" * 1000
    assert record.warnings == [
        "the value 'comment' is longer than is kept of one value (3,007 bytes): its first 1,000 "
        "characters are kept"
    ]
    # A name a file gives a value cannot stand in for the number of a repeated one.
    record = one(
        tmp_path,
        _png_with(
            generator, (b"tEXt", b"k[2]\x00named so"), (b"tEXt", b"k\x00first"), (b"tEXt", b"k\x00second")
        ),
    )
    assert record.original["values"] == {"text:k[2]": "named so", "text:k": "first", "text:k[2]+": "second"}


def test_a_value_of_another_kind_than_its_name_says_does_not_end_an_archive(
    generator, tmp_path: Path, monkeypatch
) -> None:
    """A 215-byte picture whose small copy was described by a fraction where a whole
    number belongs raised TypeError: the import of the archive ended at that member."""
    block = generator.exif_bytes([(0x010F, 2, "Maker")], thumbnail=b"\x01" * 16)
    for tag in (0x0201, 0x0202):
        whole = struct.pack("<HHI", tag, 4, 1)
        assert block.count(whole) == 1
        block = block.replace(whole, struct.pack("<HHI", tag, 5, 1))
    odd = generator.jpeg_bytes(8, 8, [(0xE1, b"Exif\x00\x00" + block)])
    record = one(tmp_path, odd)
    assert record.fields["Make"] == "Maker" and "embedded_thumbnail" not in record.fields
    assert record.fields["width"] == "8" and record.warnings == []
    # A pointer to the camera's values that is no whole number is no pointer.
    block = generator.exif_bytes([(0x010F, 2, "Maker")], exif=[(0x9286, 7, b"ASCII\x00\x00\x00said")])
    pointer = struct.pack("<HHI", 0x8769, 4, 1)
    assert block.count(pointer) == 1
    record = one(
        tmp_path,
        generator.jpeg_bytes(
            8, 8, [(0xE1, b"Exif\x00\x00" + block.replace(pointer, pointer[:2] + b"\x02\x00" + pointer[4:]))]
        ),
    )
    assert record.fields["Make"] == "Maker" and "UserComment" not in record.fields

    # Whatever else a reader was not written for: the member is a record that says so, and
    # the members behind it are read.
    png = generator.png_bytes(generator.canvas(2, 2, (1, 2, 3)))

    def unforeseen(data: bytes, picture: _image.Picture) -> None:
        picture.size(2, 2)
        raise TypeError("not foreseen")

    path = tmp_path / "three.zip"
    generator.write_zip(path, {"a.png": png, "b.gif": generator.gif_bytes(2, 2), "c.png": png})
    monkeypatch.setitem(_image._READERS, "gif", unforeseen)
    got = read(path)
    assert [r.locator for r in got] == ["member:1", "member:2", "member:3", "archive"]
    assert got[1].warnings == ["damaged: not read to its end (TypeError)"]
    assert got[1].fields["sha256"] == hashlib.sha256(generator.gif_bytes(2, 2)).hexdigest()


def test_one_more_value_costs_the_same_however_many_came_before(
    generator, tmp_path: Path, monkeypatch
) -> None:
    """Every value after the thousandth cost a thousand attempts at a name: 240 KB of
    empty comments took 18 seconds, and a GIF file's blocks had no limit at all."""
    import time

    def seconds(data: bytes) -> float:
        started = time.perf_counter()
        picture = _image.read(data)
        assert picture is not None and len(picture.fields) <= 1001
        return time.perf_counter() - started

    jpeg = generator.jpeg_bytes(8, 8)
    png = generator.png_bytes(generator.canvas(2, 2, (0, 0, 0)))
    gif = generator.gif_bytes(2, 2)
    for name, make in (
        ("jpeg", lambda n: jpeg[:2] + b"\xff\xfe\x00\x02" * n + jpeg[2:]),
        ("png", lambda n: png[:33] + _chunk(b"tEXt", b"k\x00") * n + png[33:]),
        ("gif", lambda n: gif[:19] + b"\x21\xfe\x00" * n + gif[19:]),
    ):
        seconds(make(100))
        small, large = seconds(make(20_000)), seconds(make(80_000))
        # (Measured before the change: 4 and 18 seconds. Linear, with room for a busy machine.)
        assert large < 2.0 and large < max(12 * small, 0.5), (name, small, large)
    record = one(tmp_path, gif[:19] + b"\x21\xfe\x00" * 3000 + gif[19:])
    assert record.warnings == ["holds more than 1000 named values; 2,000 further value(s) are not kept"]
    # (The limits as they are, not lowered ones: a limit that no test meets can be lost.)
    record = one(tmp_path, gif[:19] + b"\x21\xf9\x04\x00\x00\x00\x00\x00" * 200_050 + gif[19:])
    assert record.warnings == ["holds more than 200,000 blocks; not read further"]
    record = one(tmp_path, jpeg[:2] + b"\xff\xe5\x00\x02" * 200_050 + jpeg[2:])
    assert record.warnings == [
        "holds more than 200,000 segments; not read further",
        "the size of the picture could not be read",  # (its header lies behind them)
    ]
    # Warnings are limited too, and looked up, not searched: each of these has its own.
    bad = b"".join(_chunk(b"zTXt", f"k{n}".encode() + b"\x00\x00not zlib") for n in range(130))
    record = one(tmp_path, png[:33] + bad + png[33:])
    assert record.warnings[:100] == [
        f"the text 'k{n}' cannot be unpacked; it is not read" for n in range(100)
    ]
    assert record.warnings[100:] == ["30 further warning(s) about this file are not listed"]
    # And all the values of one file together, at the limit as it is.
    full = b"".join(_chunk(b"tEXt", f"v{n}".encode() + b"\x00" + b"x" * 262_144) for n in range(5))
    record = one(tmp_path, png[:33] + full + png[33:])
    assert [len(v) for v in record.original["values"].values()] == [262_144] * 4
    assert record.warnings == [
        "1 value(s) are not kept: the values before them fill the 1,048,576 characters one record holds"
    ]


def test_the_largest_size_any_part_of_a_file_declares_is_recorded(generator, tmp_path: Path) -> None:
    """The size was taken from one header. A decoder is not bound to that one: 35 bytes
    of GIF with a screen of 1 x 1 and a frame of 20000 x 20000 were recorded as 1 x 1."""
    gif = (
        b"GIF89a"
        + struct.pack("<HHBBB", 1, 1, 0, 0, 0)
        + b"\x2c"
        + struct.pack("<HHHHB", 0, 0, 20000, 20000, 0)
        + b"\x02\x02\x4c\x01\x00\x3b"
    )
    record = one(tmp_path, gif)
    assert (record.fields["width"], record.fields["height"]) == ("1", "1")
    assert record.original["declared_elements"] == 400_000_000
    assert record.warnings == [
        "another part of the file declares a larger picture than the 1 x 1 of its header: 400,000,000 "
        "picture elements"
    ]
    # A frame is placed: where it ends is what counts.
    placed = gif.replace(
        struct.pack("<HHHHB", 0, 0, 20000, 20000, 0), struct.pack("<HHHHB", 30000, 30000, 2, 2, 0)
    )
    assert one(tmp_path, placed).original["declared_elements"] == 30002 * 30002

    def webp(*chunks: tuple[bytes, bytes]) -> bytes:
        body = b"WEBP" + b"".join(
            name + struct.pack("<I", len(data)) + data + b"\x00" * (len(data) & 1) for name, data in chunks
        )
        return b"RIFF" + struct.pack("<I", len(body)) + body

    lossless = b"\x2f" + struct.pack("<I", (16384 - 1) | ((3100 - 1) << 14))
    canvas = b"\x00\x00\x00\x00" + (0).to_bytes(3, "little") + (0).to_bytes(3, "little")
    for chunks, size in (
        (((b"VP8L", lossless), (b"VP8X", canvas)), ("16384", "3100")),
        (((b"VP8X", canvas), (b"VP8L", lossless)), ("1", "1")),
    ):
        record = one(tmp_path, webp(*chunks))
        assert (record.fields["width"], record.fields["height"]) == size
        picture = _image.read(webp(*chunks))
        assert picture is not None and picture.elements == 16384 * 3100
    frame = (5).to_bytes(3, "little") + (0).to_bytes(3, "little") + (9999).to_bytes(3, "little") * 2
    picture = _image.read(webp((b"VP8X", canvas), (b"ANMF", frame + b"\x00" * 8)))
    assert picture is not None and picture.elements == (10 + 10000) * 10000 and not picture.several
    # PNG: a frame of an animation; JPEG: a second frame header.
    control = struct.pack(">IIIII", 0, 9000, 9000, 0, 0) + b"\x00" * 6
    record = one(tmp_path, _png_with(generator, (b"acTL", struct.pack(">II", 1, 0)), (b"fcTL", control)))
    assert record.original["declared_elements"] == 81_000_000 and record.fields["width"] == "3"
    jpeg = generator.jpeg_bytes(
        8, 8, [(0xC0, b"\x08" + struct.pack(">HH", 9000, 8000) + b"\x01\x01\x11\x00")]
    )
    picture = _image.read(jpeg)
    assert picture is not None and picture.elements == 72_000_000


def test_more_than_one_picture_in_a_file_is_said_whatever_the_file_counts(generator, tmp_path: Path) -> None:
    """An animated PNG said "1 frame" and held two pictures: the one of its header, which a
    decoder without animation shows, and the frame, which one with animation shows."""
    control = struct.pack(">IIIII", 0, 3, 2, 0, 0) + b"\x00" * 6
    apng = _png_with(
        generator, (b"acTL", struct.pack(">II", 1, 0)), (b"fcTL", control), (b"fdAT", b"\x00\x00\x00\x01xx")
    )
    record = one(tmp_path, apng)
    assert record.fields["frames"] == "1" and record.original["more_than_one_picture"] is True
    assert (
        "more_than_one_picture"
        not in one(tmp_path, generator.png_bytes(generator.canvas(2, 2, (0, 0, 0)))).original
    )
    only_data = _png_with(generator, (b"fdAT", b"\x00\x00\x00\x01xx"))
    assert one(tmp_path, only_data).original["more_than_one_picture"] is True
    several = generator.jpeg_bytes(8, 8, [(0xE2, b"MPF\x00" + b"\x00" * 8)])
    record = one(tmp_path, several)
    assert record.original["more_than_one_picture"] is True
    assert record.warnings == ["the file says it holds more than one picture; only the first is described"]
    assert one(tmp_path, generator.gif_bytes(2, 2, frames=2)).original["more_than_one_picture"] is True
    assert "more_than_one_picture" not in one(tmp_path, generator.gif_bytes(2, 2)).original


def _tiff_of(pages: int, *, loop: bool = False) -> bytes:
    """A TIFF structure of so many directories: the first states a size, the others nothing."""
    first = (
        struct.pack("<H", 2) + struct.pack("<HHII", 0x0100, 4, 1, 7) + struct.pack("<HHII", 0x0101, 4, 1, 5)
    )
    out = b"II*\x00" + struct.pack("<I", 8)
    at = 8 + len(first) + 4
    out += first + struct.pack("<I", at if pages > 1 else 0)
    for page in range(2, pages + 1):
        following = at + 6 if page < pages else (8 if loop else 0)
        out += struct.pack("<H", 0) + struct.pack("<I", following)
        at += 6
    return out


def test_values_are_stated_as_the_file_has_them_or_not_at_all(generator, tmp_path: Path, monkeypatch) -> None:
    # Pages: counted to the last (a file of 100 was "64 pages" and "damaged").
    record = one(tmp_path, _tiff_of(100))
    assert record.fields["pages"] == "100" and record.original["pages"] == 100
    assert (record.fields["width"], record.fields["height"]) == ("7", "5") and record.warnings == []
    assert record.original["more_than_one_picture"] is True
    assert "pages" not in one(tmp_path, _tiff_of(1)).fields
    looped = one(tmp_path, _tiff_of(5, loop=True))
    assert looped.fields["pages"] == "at least 5" and looped.warnings == [
        "the file's directory of values is damaged; what could be read of it is kept",
        "the pages of this file were not counted to the last: it holds at least 5",
    ]
    record = one(tmp_path, _tiff_of(100_050))  # (the limit as it is, not a lowered one)
    assert record.fields["pages"] == "at least 100000" and record.original["pages_not_all_counted"] is True
    assert record.warnings == [
        "the pages of this file were not counted to the last: it holds at least 100,000"
    ]

    def with_gps(gps: list, first: list | None = None, exif: list | None = None) -> RawRecord:
        block = generator.exif_bytes(first or [(0x010F, 2, "M")], exif=exif, gps=gps)
        return one(tmp_path, generator.jpeg_bytes(8, 8, [(0xE1, b"Exif\x00\x00" + block)]))

    angle = [(40, 1), (41, 1), (0, 1)]
    wrong = "holds a position that is incomplete or not written as Exif defines it; see the original record"
    # A reference letter of the other axis is not a reference.
    record = with_gps([(1, 2, "W"), (2, 5, angle), (3, 2, "S"), (4, 5, [(74, 1), (0, 1), (0, 1)])])
    assert "GPSLatitude" not in record.fields and record.warnings == [wrong]
    record = with_gps([(1, 2, "S"), (2, 5, angle), (3, 2, "W"), (4, 5, [(74, 1), (0, 1), (0, 1)])])
    assert (record.fields["GPSLatitude"], record.fields["GPSLongitude"]) == ("-40.683333", "-74.000000")
    # The time: a fraction of an hour is not lost, and no sixtieth second is written.
    record = with_gps([(7, 5, [(21, 2), (59, 1), (599996, 10000)]), (0x1D, 2, "2025:03:14")])
    assert record.fields["GPSTime"] == "2025-03-14T11:29:59.999Z" and record.warnings == []
    no_time = "holds a GPS time that is incomplete or not written as Exif defines it; see the original record"
    for stamp, day in (
        ([(10, 1), (0, 1), (0, 1)], "2025:13:99"),
        ([(25, 1), (0, 1), (0, 1)], "2025:03:14"),
        ([(10, 1), (0, 1), (0, 1)], "٢٠٢٥:٠٣:١٤"),
        ([(10, 1), (0, 0), (0, 1)], "2025:03:14"),
    ):
        record = with_gps([(7, 5, stamp), (0x1D, 2, day)])
        assert "GPSTime" not in record.fields and record.warnings == [no_time], (stamp, day)
        assert record.original["exif"]["GPSDateStamp"] == day
    # Digits of another script are not the digits Exif defines: the value stays as it is
    # written, and no zone is taken from such an offset.
    record = with_gps(
        [],
        first=[(0x0132, 2, "٢٠٢٥:٠٣:١٤ ١٥:٤٠:٥٨")],
        exif=[(0x9003, 2, "2025:03:14 15:40:58"), (0x9011, 2, "+٠٤:٠٠")],
    )
    assert record.fields["DateTime"] == "٢٠٢٥:٠٣:١٤ ١٥:٤٠:٥٨"
    assert record.fields["DateTimeOriginal"] == "2025-03-14T15:40:58"
    assert record.fields["OffsetTimeOriginal"] == "+٠٤:٠٠"
    # Text behind the end mark of a text value is kept, and said.
    record = with_gps([], first=[(0x010E, 2, "seen\x00HIDDEN-TEXT-AFTER-NUL")])
    assert record.fields["ImageDescription"] == "seen\nHIDDEN-TEXT-AFTER-NUL"
    assert record.original["exif"]["ImageDescription"] == "seen\nHIDDEN-TEXT-AFTER-NUL"
    assert record.warnings == [
        "the Exif value ImageDescription holds text behind its end mark (a NUL byte); it is kept, each "
        "part on a line of its own"
    ]
    # The limits of a directory: its entries, and the numbers of one value.
    record = with_gps([], first=[(0x0112, 3, list(range(17)))])
    assert "Orientation" not in record.fields and record.warnings == [
        "the Exif value Orientation lists 17 numbers, more than the 16 that are read; it is not read"
    ]
    many = (
        [(0x010F, 2, "Maker")] + [(0x2000 + n, 3, n) for n in range(600)] + [(0x8298, 2, "behind the limit")]
    )
    record = with_gps([], first=many)  # (the limit as it is, not a lowered one)
    assert record.warnings == ["an Exif directory lists 602 entries; the first 512 are read"]
    assert record.original["exif"] == {"Make": "Maker"} and record.original["exif_values_not_listed"] == 511


def test_parts_of_a_file_that_are_counted_or_named_not_read(generator, tmp_path: Path) -> None:
    maker = generator.exif_bytes([(0x010F, 2, "First Maker")])
    other = generator.exif_bytes([(0x010F, 2, "Second Maker")])
    twice = "holds more than one Exif block; the first is read"
    record = one(tmp_path, _png_with(generator, (b"eXIf", maker), (b"eXIf", other)))
    assert record.original["exif"] == {"Make": "First Maker"} and record.warnings == [twice]
    assert record.original["values"] == {"Make": "First Maker"}
    record = one(
        tmp_path,
        generator.jpeg_bytes(8, 8, [(0xE1, b"Exif\x00\x00" + maker), (0xE1, b"Exif\x00\x00" + other)]),
    )
    assert record.original["exif"] == {"Make": "First Maker"} and record.warnings == [twice]
    record = one(tmp_path, generator.jpeg_bytes(8, 8, [(0xED, b"Photoshop 3.0\x00" + b"8BIM" * 10)]))
    assert record.warnings == ["holds a block of an image editor's data (IPTC, 54 bytes), which is not read"]
    # The time a PNG file states for its last change: only a date that can be one.
    stated = one(tmp_path, _png_with(generator, (b"tIME", struct.pack(">HBBBBB", 2025, 3, 14, 15, 40, 58))))
    assert stated.fields["png_modified"] == "2025-03-14T15:40:58Z"
    impossible = one(
        tmp_path, _png_with(generator, (b"tIME", struct.pack(">HBBBBB", 2025, 13, 14, 15, 40, 58)))
    )
    assert "png_modified" not in impossible.fields and impossible.original["png_time"] == [
        7,
        233,
        13,
        14,
        15,
        40,
        58,
    ]
    # Packed text that ends in the middle.
    import zlib

    half = zlib.compress(b"0123456789" * 500, 0)[:2500]
    record = one(tmp_path, _png_with(generator, (b"zTXt", b"half\x00\x00" + half)))
    assert 2000 < len(record.fields["text:half"]) < 5000
    assert record.warnings == [
        "the text 'half' is packed and ends before its end; what could be unpacked is kept"
    ]
    # A file that ends early, and one with something behind its end.
    cut = one(tmp_path, generator.WEBP_BASE[:-40])
    assert cut.warnings == ["ends before the end of the picture: it is cut short"]
    bmp = generator.bmp_bytes(generator.canvas(2, 2, (1, 1, 1)))
    longer = one(tmp_path, bmp + b"xyz")
    assert longer.fields["bytes_after_end"] == "3" and longer.original["bytes_after_end"] == 3
    # A camera's raw file begins like a TIFF file: it is read as one, and that is said.
    raw = one(tmp_path, generator.tiff_bytes(generator.canvas(4, 3, (0, 0, 0)), extra=[(0x014A, 4, 8)]))
    assert raw.fields["width"] == "4" and "looks like a camera's raw file" in raw.warnings[0]
    assert (
        generator.tiff_bytes(generator.canvas(4, 3, (0, 0, 0)))
        and not one(tmp_path, generator.tiff_bytes(generator.canvas(4, 3, (0, 0, 0)))).warnings
    )


def test_archive_members_are_all_read_or_listed_and_no_error_is_the_librarys(
    generator, tmp_path: Path
) -> None:
    png = generator.png_bytes(generator.canvas(2, 2, (5, 5, 5)))
    # A member named like a folder that holds a picture is a member.
    path = tmp_path / "folderlike.zip"
    generator.write_zip(path, {"a.png": png, "hidden.png/": png, "really/": b"", "note.txt/": b"words"})
    got = read(path)
    assert [(r.locator, r.fields["file_name"]) for r in got[:-1]] == [
        ("member:1", "a.png"),
        ("member:2", "hidden.png/"),
    ]
    assert got[-1].original == {
        "members": 3, "pictures": 2, "not_read": 1, "encrypted": 0,
        "members_not_read": ["note.txt/ | 5 bytes | not a picture in a format that is read"],
    }  # fmt: skip
    # A member name that is not the text its entry says it is: the standard library
    # refuses the archive with UnicodeDecodeError, the importer with its own sentence.
    path = tmp_path / "name.zip"
    generator.write_zip(path, {"ab.png": png})
    held = bytearray(path.read_bytes())
    local, central = held.find(b"PK\x03\x04"), held.find(b"PK\x01\x02")
    held[local + 6 : local + 8] = struct.pack(
        "<H", struct.unpack("<H", held[local + 6 : local + 8])[0] | 0x800
    )
    held[central + 8 : central + 10] = struct.pack(
        "<H", struct.unpack("<H", held[central + 8 : central + 10])[0] | 0x800
    )
    path.write_bytes(bytes(held).replace(b"ab.png", b"\xff\xfe.png"))
    with pytest.raises(UnicodeDecodeError):
        zipfile.ZipFile(path).close()
    with pytest.raises(ImportError_, match="cannot be opened as a ZIP archive"):
        read(path)
    assert IMAGES.sniff(path, path.read_bytes()[:64]) is None
    with pytest.raises(ImportError_, match="cannot be read out of the archive"):
        picture_bytes(path, "member:1")
    # An archive that asks for a newer program than this one is refused in the importer's
    # words; a member packed in a way this Python does not have is listed as not read.
    for at_local, at_central, whole in ((4, 6, True), (8, 10, False)):
        path = tmp_path / f"newer{at_local}.zip"
        generator.write_zip(path, {"ab.png": png, "cd.png": png})
        held = bytearray(path.read_bytes())
        local, central = held.find(b"PK\x03\x04"), held.find(b"PK\x01\x02")
        held[local + at_local : local + at_local + 2] = struct.pack("<H", 99)
        held[central + at_central : central + at_central + 2] = struct.pack("<H", 99)
        path.write_bytes(bytes(held))
        if whole:
            with pytest.raises(ImportError_, match="cannot be opened as a ZIP archive: zip file version 9.9"):
                read(path)
            assert IMAGES.sniff(path, path.read_bytes()[:64]) is None
        else:
            got = read(path)
            assert [r.locator for r in got] == ["member:2", "archive"]
            assert got[-1].original["members_not_read"] == [
                f"ab.png | {len(png)} bytes | cannot be unpacked (NotImplementedError)"
            ]


def test_a_note_that_begins_like_a_picture_is_not_proposed_as_one_first(tmp_path: Path) -> None:
    note = tmp_path / "note.txt"
    note.write_text(
        "GIF89a is how such a file begins.\nThe rest of this note is about something else.\n",
        encoding="utf-8",
        newline="\n",
    )
    found = [
        (importer.name, result.confidence) for importer, result in registry.detect(note, note.read_bytes())
    ]
    assert found[0][0] != "image_files" and ("image_files", 0.3) in found


def test_a_long_value_does_not_push_another_out_of_the_case(
    env, generator, tmp_path: Path, monkeypatch
) -> None:
    """Through the whole import: a value of more than a million characters, then a
    comment. The comment was in no row of the case, and nothing said so."""
    import zlib

    from forai.ingest import pipeline

    long = zlib.compress(b"filler " * 160_000, 9)
    png = _png_with(
        generator,
        (b"zTXt", b"Padding\x00\x00" + long),
        (b"tEXt", b"Comment\x00MEET AT PIER NINE ZEBRAFISH 0417"),
    )
    assert len(png) < 5000
    (tmp_path / "padded.png").write_bytes(png)
    batches: list[int] = []
    insert = pipeline._insert_batch
    monkeypatch.setattr(
        pipeline,
        "_insert_batch",
        lambda conn, dataset, batch, counters: (
            batches.append(len(batch)),
            insert(conn, dataset, batch, counters),
        )[1],
    )
    case = env.make_case()
    env.ingest(case, tmp_path / "padded.png")
    hits = env.ok(env.client.post(f"/api/cases/{case}/search", json={"query": "ZEBRAFISH"}))["hits"]
    assert len(hits) == 1
    record = env.ok(env.client.get(f"/api/cases/{case}/artifacts/{hits[0]['id']}"))
    assert record["original"]["values"]["text:Comment"] == "MEET AT PIER NINE ZEBRAFISH 0417"
    assert len(record["original"]["values"]["text:Padding"]) == 256 * 1024
    assert record["parse_warnings"] == [
        "the value 'text:Padding' is longer than is kept of one value (packed into "
        f"{len(long):,} bytes; it unpacks to more than is read): its first 262,144 characters are kept"
    ]
    assert batches == [1]

    # Records are written when a batch holds so many characters, not only so many records:
    # a thousand records of a megabyte each were held in memory before the first was written.
    monkeypatch.setattr(pipeline, "BATCH_CHARS", 200_000)
    batches.clear()
    path = tmp_path / "many.zip"
    generator.write_zip(
        path,
        {f"p{n}.png": _png_with(generator, (b"tEXt", b"k\x00" + bytes([65 + n]) * 60_000)) for n in range(6)},
    )
    env.ingest(case, path)
    assert sum(batches) == 7 and len(batches) >= 3 and max(batches) <= 2
