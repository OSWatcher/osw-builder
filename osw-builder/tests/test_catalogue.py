"""Sanity checks on the shipped image catalogue, and the schema of declared sources."""

from collections import Counter
from datetime import datetime

import pytest

from osw_builder.settings import get_image_source, resolve_image_config, settings

URL = "https://example.com/image.qcow2"
SHA1 = "sha1:" + "0" * 40


def test_each_image_has_its_own_checksum():
    counts = Counter(image["checksum"] for image in settings["images"])
    assert [checksum for checksum, count in counts.items() if count > 1] == []


@pytest.mark.parametrize("image", settings["images"], ids=lambda image: image["name"])
def test_each_image_is_valid(image):
    get_image_source(image)
    datetime.strptime(image["release_date"], "%Y-%m")
    resolve_image_config(image["name"])


def test_only_images_with_a_kind_are_captured_without_a_vm():
    declared = {image["name"] for image in settings["images"] if get_image_source(image)}
    assert {"debian-12", "centos-7.1", "fedora-45"} <= declared
    assert not declared & {"ubuntu-24.04", "win10-ts1-1507"}


@pytest.mark.parametrize(
    "entry",
    [
        {"kind": "disk", "source": URL, "checksum": SHA1},
        {"kind": "rootfs", "source": "/srv/rootfs"},
        {"kind": "deb", "source": "/srv/package.deb"},
    ],
)
def test_valid_source(entry):
    image = get_image_source(entry)
    assert (image.kind, image.source, image.checksum) == (entry["kind"], entry["source"], entry.get("checksum"))


@pytest.mark.parametrize(
    "entry, error",
    [
        ({"kind": "iso", "source": URL, "checksum": SHA1}, "kind"),
        ({"kind": "disk", "source": None, "checksum": SHA1}, "source"),
        ({"kind": "disk", "source": URL}, "needs a checksum"),
        ({"kind": "disk", "source": URL, "checksum": "0" * 40}, "checksum"),
        ({"kind": "disk", "source": URL, "checksum": "sha512:" + "0" * 40}, "checksum"),
    ],
)
def test_invalid_source(entry, error):
    with pytest.raises((TypeError, ValueError), match=error):
        get_image_source(entry)
