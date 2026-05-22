from __future__ import annotations

from pathlib import Path

from ha_state_archive.diff.release_diff import consecutive_couples, scan_anchors, version_key


def _dir(root: Path, name: str) -> Path:
    path = root / name
    path.mkdir()
    return path


def test_d1_folder_with_major_or_minor_release_tag_is_detected_as_anchor(tmp_path):
    _dir(tmp_path, "2026-05-01_10-00_Arsenal_v15_hash")
    _dir(tmp_path, "2026-05-02_10-00_Arsenal_v15.1_hash")

    anchors, duplicates = scan_anchors(tmp_path)

    assert [anchor.tag for anchor in anchors] == ["v15", "v15.1"]
    assert duplicates == {}


def test_d2_duplicate_tags_are_rejected_from_anchors(tmp_path):
    _dir(tmp_path, "2026-05-01_10-00_Arsenal_v15_hash1")
    _dir(tmp_path, "2026-05-02_10-00_Arsenal_v15_hash2")
    _dir(tmp_path, "2026-05-03_10-00_Arsenal_v15.1_hash3")

    anchors, duplicates = scan_anchors(tmp_path)

    assert [anchor.tag for anchor in anchors] == ["v15.1"]
    assert set(duplicates) == {"v15"}
    assert len(duplicates["v15"]) == 2


def test_d3_anchors_are_sorted_by_major_minor_patch(tmp_path):
    _dir(tmp_path, "2026-05-03_10-00_Arsenal_v16_hash")
    _dir(tmp_path, "2026-05-02_10-00_Arsenal_v15.2_hash")
    _dir(tmp_path, "2026-05-01_10-00_Arsenal_v15_hash")
    _dir(tmp_path, "2026-05-04_10-00_Arsenal_v15.1_hash")

    anchors, _ = scan_anchors(tmp_path)

    assert [(anchor.major, anchor.minor, anchor.patch) for anchor in anchors] == [
        (15, 0, 0),
        (15, 1, 0),
        (15, 2, 0),
        (16, 0, 0),
    ]


def test_d4_consecutive_couples_returns_n_minus_one_pairs(tmp_path):
    for name in [
        "2026-05-01_10-00_Arsenal_v15_hash",
        "2026-05-02_10-00_Arsenal_v15.1_hash",
        "2026-05-03_10-00_Arsenal_v15.2_hash",
    ]:
        _dir(tmp_path, name)
    anchors, _ = scan_anchors(tmp_path)

    couples = consecutive_couples(anchors)

    assert len(couples) == len(anchors) - 1
    assert [(left.tag, right.tag) for left, right in couples] == [("v15", "v15.1"), ("v15.1", "v15.2")]


def test_d5_folder_with_patch_release_tag_is_detected_as_anchor(tmp_path):
    _dir(tmp_path, "2026-05-01_10-00_Arsenal_v15.5.1_hash")
    _dir(tmp_path, "2026-05-02_10-00_Arsenal_v15.5_hash")

    anchors, duplicates = scan_anchors(tmp_path)

    assert [anchor.tag for anchor in anchors] == ["v15.5", "v15.5.1"]
    assert [(a.major, a.minor, a.patch) for a in anchors] == [(15, 5, 0), (15, 5, 1)]
    assert duplicates == {}


def test_d6_anchors_with_equivalent_triplet_are_duplicates_regardless_of_spelling(tmp_path):
    _dir(tmp_path, "2026-05-01_10-00_Arsenal_v15_hash1")
    _dir(tmp_path, "2026-05-02_10-00_Arsenal_v15.0_hash2")
    _dir(tmp_path, "2026-05-03_10-00_Arsenal_v15.0.0_hash3")
    _dir(tmp_path, "2026-05-04_10-00_Arsenal_v14.1_hash4")

    anchors, duplicates = scan_anchors(tmp_path)

    assert [anchor.tag for anchor in anchors] == ["v14.1"]
    assert set(duplicates) == {"v15"}
    assert len(duplicates["v15"]) == 3


def test_d7_non_governed_suffix_is_absorbed_into_anchor_tag(tmp_path):
    _dir(tmp_path, "2026-05-01_10-00_Arsenal_v15_rc1_hash1")
    _dir(tmp_path, "2026-05-02_10-00_Arsenal_v16_hash2")

    anchors, duplicates = scan_anchors(tmp_path)

    assert [anchor.tag for anchor in anchors] == ["v15", "v16"]
    assert duplicates == {}


def test_d7b_absorbed_suffix_collides_with_legitimate_anchor(tmp_path):
    _dir(tmp_path, "2026-05-01_10-00_Arsenal_v15_rc1_hash1")
    _dir(tmp_path, "2026-05-02_10-00_Arsenal_v15_hash2")

    anchors, duplicates = scan_anchors(tmp_path)

    assert anchors == []
    assert set(duplicates) == {"v15"}
    assert len(duplicates["v15"]) == 2


def test_d8_four_component_or_dashed_version_is_not_detected(tmp_path):
    _dir(tmp_path, "2026-05-01_10-00_Arsenal_v15.5.1.2_hash")
    _dir(tmp_path, "2026-05-02_10-00_Arsenal_v15-test_hash")

    anchors, duplicates = scan_anchors(tmp_path)

    assert anchors == []
    assert duplicates == {}


def test_d9_version_key_returns_triplet_for_index_sort():
    assert version_key("v14") == (14, 0, 0)
    assert version_key("v15.5") == (15, 5, 0)
    assert version_key("v15.5.1") == (15, 5, 1)
    assert version_key("garbage") == (-1, -1, -1)

    # Critical regression: v15.5.1 must not collapse to the sentinel.
    tags = ["v15.5.1", "v14", "v15", "v14.1", "v15.5"]
    assert sorted(tags, key=version_key, reverse=True) == [
        "v15.5.1", "v15.5", "v15", "v14.1", "v14",
    ]
