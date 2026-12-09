from datetime import UTC, datetime

from picframe3.media import metadata


def test_reads_exif(photo_dir):
    meta = metadata.read(str(photo_dir / "2024" / "exif.jpg"))
    assert meta is not None
    assert meta.make == "Canon" and meta.model == "EOS R6"
    assert meta.f_number == 2.8
    assert meta.exposure_time == "1/250s"
    assert meta.iso == 400
    assert meta.focal_length == 50.0


def test_timezone_offset_is_applied(photo_dir):
    meta = metadata.read(str(photo_dir / "2024" / "exif.jpg"))
    taken = datetime.fromtimestamp(meta.taken_at, tz=UTC)
    assert (taken.hour, taken.minute) == (16, 22)      # 18:22 at +02:00


def test_gps_is_signed_correctly(photo_dir):
    meta = metadata.read(str(photo_dir / "2024" / "exif.jpg"))
    assert round(meta.latitude, 3) == 48.142
    assert round(meta.longitude, 3) == 11.570


def test_orientation_swaps_display_size(photo_dir):
    meta = metadata.read(str(photo_dir / "2024" / "exif.jpg"))
    assert meta.orientation == 6
    assert meta.display_size == (800, 1200)
    assert meta.is_portrait


def test_missing_file_returns_none(tmp_path):
    assert metadata.read(str(tmp_path / "nope.jpg")) is None


def test_falls_back_to_mtime(photo_dir):
    meta = metadata.read(str(photo_dir / "2023" / "img00.jpg"))
    assert meta.taken_at is not None


def test_extension_classification():
    assert metadata.is_supported("/x/a.HEIC")
    assert metadata.is_video("/x/a.MP4")
    assert not metadata.is_supported("/x/notes.txt")


# -- keywords from every place a program puts them ---------------------------
# Windows Explorer's "Tags", Lightroom and digiKam keep keywords in XMP, and
# Windows also in EXIF XPKeywords.  Without defusedxml Pillow read no XMP at
# all, and with it only the first keyword of a list was kept: a frame filtered
# by tags showed nothing for a library tagged on Windows.

_WINDOWS_XMP = """<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="uuid:faf5bdd5-ba3d-11da-ad31-d33d75182f1b"
 xmlns:MicrosoftPhoto="http://ns.microsoft.com/photo/1.0/"><MicrosoftPhoto:Rating>75</MicrosoftPhoto:Rating></rdf:Description>
<rdf:Description rdf:about="uuid:faf5bdd5-ba3d-11da-ad31-d33d75182f1b"
 xmlns:xmp="http://ns.adobe.com/xap/1.0/"><xmp:Rating>4</xmp:Rating></rdf:Description>
<rdf:Description rdf:about="uuid:faf5bdd5-ba3d-11da-ad31-d33d75182f1b"
 xmlns:dc="http://purl.org/dc/elements/1.1/">
 <dc:subject><rdf:Bag><rdf:li>favourite</rdf:li><rdf:li>Holmans Farm</rdf:li><rdf:li>Wiesn 2026</rdf:li></rdf:Bag></dc:subject>
 <dc:title><rdf:Alt><rdf:li xml:lang="x-default">Harvest evening</rdf:li></rdf:Alt></dc:title>
</rdf:Description>
<rdf:Description rdf:about="uuid:faf5bdd5-ba3d-11da-ad31-d33d75182f1b"
 xmlns:MicrosoftPhoto="http://ns.microsoft.com/photo/1.0/"><MicrosoftPhoto:LastKeywordXMP><rdf:Bag><rdf:li>old tag</rdf:li></rdf:Bag></MicrosoftPhoto:LastKeywordXMP></rdf:Description>
<rdf:Description rdf:about="" xmlns:lr="http://ns.adobe.com/lightroom/1.0/"><lr:hierarchicalSubject><rdf:Bag><rdf:li>Places|England</rdf:li></rdf:Bag></lr:hierarchicalSubject></rdf:Description>
</rdf:RDF></x:xmpmeta><?xpacket end="w"?>""".encode()


def _xp(text):
    return (text + "\x00").encode("utf-16-le")


def _with_iptc_keywords(path, keywords):
    """Put an IPTC keyword record (APP13) into a JPEG, as Photoshop does."""
    iptc = b"".join(b"\x1c\x02\x19" + len(k.encode()).to_bytes(2, "big") + k.encode()
                    for k in keywords)
    if len(iptc) % 2:
        iptc += b"\x00"
    irb = b"8BIM\x04\x04\x00\x00" + len(iptc).to_bytes(4, "big") + iptc
    body = b"Photoshop 3.0\x00" + irb
    segment = b"\xff\xed" + (len(body) + 2).to_bytes(2, "big") + body
    data = path.read_bytes()
    path.write_bytes(data[:2] + segment + data[2:])


def test_defusedxml_is_installed_with_the_frame():
    import defusedxml  # noqa: F401  -- without it Pillow reads no XMP at all


def test_windows_explorer_tags_are_read(tmp_path):
    from PIL import Image

    exif = Image.Exif()
    exif[0x9C9E] = _xp("favourite;Holmans Farm;Wiesn 2026")
    path = tmp_path / "windows.jpg"
    Image.new("RGB", (64, 48)).save(path, exif=exif, xmp=_WINDOWS_XMP)
    meta = metadata.read(str(path))
    assert meta.tags == ["Holmans Farm", "Wiesn 2026", "favourite"]
    assert meta.rating == 4                   # xmp:Rating, not the 75 percent
    assert meta.title == "Harvest evening"


def test_xpkeywords_alone_are_enough(tmp_path):
    from PIL import Image

    exif = Image.Exif()
    exif[0x9C9E] = _xp("favourite; Familie ;")
    path = tmp_path / "xp_only.jpg"
    Image.new("RGB", (64, 48)).save(path, exif=exif)
    assert metadata.read(str(path)).tags == ["Familie", "favourite"]


def test_keywords_from_iptc_xmp_and_exif_are_merged(tmp_path):
    from PIL import Image

    exif = Image.Exif()
    exif[0x9C9E] = _xp("from windows")
    path = tmp_path / "all_three.jpg"
    Image.new("RGB", (64, 48)).save(path, exif=exif, xmp=_WINDOWS_XMP)
    _with_iptc_keywords(path, ["from iptc", "favourite"])
    meta = metadata.read(str(path))
    assert meta.tags == ["Holmans Farm", "Wiesn 2026", "favourite",
                         "from iptc", "from windows"]


def test_iptc_keywords_alone_still_work(tmp_path):
    from PIL import Image

    path = tmp_path / "iptc.jpg"
    Image.new("RGB", (64, 48)).save(path)
    _with_iptc_keywords(path, ["Urlaub", "Italien"])
    assert metadata.read(str(path)).tags == ["Italien", "Urlaub"]
