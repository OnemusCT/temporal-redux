from pathlib import Path

import pytest

from practice.dumpimport import (
    DumpParseError,
    parse_dump_file,
    parse_dump_filename,
    load_dump_directory,
)


def test_parse_dump_filename_without_variant():
    assert parse_dump_filename(Path("001.txt")) == (0x001, None)


def test_parse_dump_filename_with_variant():
    assert parse_dump_filename(Path("070-MIDROOM.txt")) == (0x070, "MIDROOM")


def test_parse_dump_filename_rejects_non_hex_name():
    assert parse_dump_filename(Path("Log.txt")) is None


def test_parse_dump_file_reads_header_and_chunks(tmp_path):
    dump_path = tmp_path / "001.txt"
    dump_path.write_text(
        "001 Crono_Kitchen  from Crono_Room  Story:03\n"
        "0x2400,d6c0\n"
        "0x10021,01\n",
        encoding="utf-8",
    )

    dump = parse_dump_file(dump_path)

    assert dump.location_id == 0x001
    assert dump.variant is None
    assert dump.header == "001 Crono_Kitchen  from Crono_Room  Story:03"
    assert len(dump.chunks) == 2
    assert dump.chunks[0].address == 0x7E2400
    assert dump.chunks[0].data == bytes([0xD6, 0xC0])
    assert dump.chunks[1].address == 0x7F0021  # 0x10021 -> bank $7F, the guard flag's own address
    assert dump.chunks[1].data == bytes([0x01])


def test_parse_dump_file_skips_blank_lines(tmp_path):
    dump_path = tmp_path / "002.txt"
    dump_path.write_text("002 Crono_Room  from (Special)  Story:00\n0x2400,d6\n\n", encoding="utf-8")

    dump = parse_dump_file(dump_path)

    assert len(dump.chunks) == 1


def test_parse_dump_file_rejects_malformed_chunk_line(tmp_path):
    dump_path = tmp_path / "003.txt"
    dump_path.write_text("003 Lucca_Stair\nnot a chunk line\n", encoding="utf-8")

    with pytest.raises(DumpParseError):
        parse_dump_file(dump_path)


def test_parse_dump_file_rejects_odd_hex_digit_count(tmp_path):
    dump_path = tmp_path / "004.txt"
    dump_path.write_text("004 Lucca_Shop\n0x2400,abc\n", encoding="utf-8")

    with pytest.raises(DumpParseError):
        parse_dump_file(dump_path)


def test_parse_dump_file_rejects_non_dump_filename(tmp_path):
    log_path = tmp_path / "Log.txt"
    log_path.write_text("some walkthrough index\n", encoding="utf-8")

    with pytest.raises(DumpParseError):
        parse_dump_file(log_path)


def test_load_dump_directory_separates_dumps_ignored_and_errors(tmp_path):
    (tmp_path / "001.txt").write_text("001 Crono_Kitchen\n0x2400,d6\n", encoding="utf-8")
    (tmp_path / "070-MIDROOM.txt").write_text("070 Truce_Bird  from [Mid-room]\n0x2600,00\n", encoding="utf-8")
    (tmp_path / "Log.txt").write_text("001 Crono_Kitchen  from Crono_Room  Story:03\n", encoding="utf-8")
    (tmp_path / "005.txt").write_text("005 Fair_Fountain\nnot a chunk line\n", encoding="utf-8")

    result = load_dump_directory(tmp_path)

    assert {dump.location_id for dump in result.dumps} == {0x001, 0x070}
    assert [path.name for path in result.ignored] == ["Log.txt"]
    assert len(result.errors) == 1
    assert result.errors[0][0].name == "005.txt"
