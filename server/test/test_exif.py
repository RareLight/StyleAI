"""Exercise location extraction with JPEG bytes, including real APP13 and GPS data."""

import io
import struct

import pytest
from PIL import Image
from PIL.ExifTags import IFD, GPS
from PIL.TiffImagePlugin import IFDRational

from services.exif import extract_location_tags, format_location_for_prompt


def jpeg_with_gps():
    exif = Image.Exif()
    exif[IFD.GPSInfo] = {
        GPS.GPSLatitudeRef: "S",
        GPS.GPSLatitude: tuple(map(IFDRational, (33, 51, 35))),
        GPS.GPSLongitudeRef: "W",
        GPS.GPSLongitude: tuple(map(IFDRational, (70, 40, 30))),
    }
    output = io.BytesIO()
    Image.new("RGB", (8, 8)).save(output, "JPEG", exif=exif)
    return output.getvalue()


def test_gps_only_uses_signed_decimal_degrees():
    tags = extract_location_tags(jpeg_with_gps())
    assert tags == {"gps_latitude": -33.859722, "gps_longitude": -70.675}
    assert format_location_for_prompt(tags) == "-33.859722, -70.675000"


def test_photoshop_iptc_place_names_take_priority_over_gps():
    # IPTC IIM application record inside Photoshop's 0x0404 resource.
    fields = {
        92: " Parque ",
        90: "Santiago",
        95: "Región Metropolitana",
        100: "CHL",
        101: "Chile",
    }
    records = b"".join(
        struct.pack(">BBBH", 0x1C, 2, tag, len(value.encode())) + value.encode()
        for tag, value in fields.items()
    )
    resource = b"8BIM\x04\x04\0\0" + struct.pack(">I", len(records)) + records
    segment = b"Photoshop 3.0\0" + resource + b"\0" * (len(records) % 2)
    app13 = b"\xff\xed" + struct.pack(">H", len(segment) + 2) + segment
    jpeg = jpeg_with_gps()
    tags = extract_location_tags(jpeg[:2] + app13 + jpeg[2:])
    assert tags == {
        "location": "Parque",
        "city": "Santiago",
        "state": "Región Metropolitana",
        "country_code": "CHL",
        "country": "Chile",
        "gps_latitude": -33.859722,
        "gps_longitude": -70.675,
    }
    assert (
        format_location_for_prompt(tags)
        == "Parque, Santiago, Región Metropolitana, Chile"
    )


@pytest.mark.parametrize(
    "data",
    [
        b"not a JPEG",
        b"\xff\xd8\xff\xed\0",
        b"\xff\xd8\xff\xed\0\x30Photoshop 3.0\x008BIM\x04\x04",
    ],
)
def test_malformed_jpeg_has_no_location(data):
    assert extract_location_tags(data) is None
