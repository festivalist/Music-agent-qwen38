"""Dropped-line and clipboard path parsing."""
from musik.intake import parse_line, validate_paths


def test_parse_quoted_path():
    assert parse_line(r'"F:\Downloads\My Album"') == [r"F:\Downloads\My Album"]


def test_parse_multiple_paths_one_line():
    # Quoted paths keep their spaces; bare tokens split on whitespace.
    line = r'"C:\a b\album" D:\plain E:\top'
    assert parse_line(line) == [r"C:\a b\album", "D:\\plain", "E:\\top"]


def test_parse_empty():
    assert parse_line("") == []
    assert parse_line("   ") == []


def test_validate_splits_existing_and_missing(tmp_path):
    existing = tmp_path / "here"
    existing.mkdir()
    result = validate_paths([str(existing), str(tmp_path / "nope"), str(existing)])
    assert result.existing == [str(existing)]  # de-duplicated
    assert result.missing == [str(tmp_path / "nope")]
    assert result.ok


def test_validate_all_missing():
    result = validate_paths(["/definitely/not/here"])
    assert result.missing == ["/definitely/not/here"]
    assert not result.ok
