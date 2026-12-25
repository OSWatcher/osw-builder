"""Sanity checks on the shipped image catalogue."""

from collections import Counter

from osw_builder.settings import settings


def test_each_image_has_its_own_checksum():
    counts = Counter(image["checksum"] for image in settings["images"])
    assert [checksum for checksum, count in counts.items() if count > 1] == []
