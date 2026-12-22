"""Data from legacy wrapper exports must be read the way the old wrapper read it."""

from pathlib import Path

import openpyxl
import pandas as pd
import pytest

from testbench_requirement_service.readers.excel.config import ExcelRequirementReaderConfig
from testbench_requirement_service.readers.excel.utils import (
    _hierarchy_sort_key,
    build_requirement_tree_from_dataframe,
    read_data_frame_from_file_path,
)

NA_LIKE_TEXTS = ["N/A", "None", "NA", "null", "NULL", "NaN", "n/a", "#N/A", "nan", "-nan"]


def make_config(data_path: Path, **extra) -> ExcelRequirementReaderConfig:
    return ExcelRequirementReaderConfig(
        **{
            "requirementsDataPath": str(data_path),
            "columnSeparator": "\t",
            "arrayValueSeparator": ",",
            "baselineFileExtensions": ".tsv",
            "requirement.id": 1,
            "requirement.version": 2,
            "requirement.name": 3,
            **extra,
        }
    )


class TestNaLikeTextIsKept:
    @pytest.mark.parametrize("text", NA_LIKE_TEXTS)
    def test_tsv_keeps_text(self, tmp_path: Path, text: str):
        file_path = tmp_path / "Baseline.tsv"
        file_path.write_text(f"ID\tVersion\tName\nREQ-1\t1\t{text}\n", encoding="utf-8")

        df = read_data_frame_from_file_path(file_path, make_config(tmp_path))

        assert df.loc[0, "name"] == text

    # "#N/A" is left out: openpyxl stores it as an Excel error cell, which is no text.
    @pytest.mark.parametrize("text", [t for t in NA_LIKE_TEXTS if t != "#N/A"])
    def test_xlsx_keeps_text(self, tmp_path: Path, text: str):
        file_path = tmp_path / "Baseline.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["ID", "Version", "Name"])
        ws.append(["REQ-1", "1", text])
        wb.save(file_path)

        df = read_data_frame_from_file_path(file_path, make_config(tmp_path, useExcelDirectly=True))

        assert df.loc[0, "name"] == text

    def test_truly_empty_name_is_still_rejected(self, tmp_path: Path):
        file_path = tmp_path / "Baseline.tsv"
        file_path.write_text("ID\tVersion\tName\nREQ-1\t1\t\n", encoding="utf-8")

        with pytest.raises(ValueError, match=r"'requirement.name': empty at row 2"):
            read_data_frame_from_file_path(file_path, make_config(tmp_path))

    def test_empty_optional_cell_is_empty_string(self, tmp_path: Path):
        file_path = tmp_path / "Baseline.tsv"
        file_path.write_text("ID\tVersion\tName\tOwner\nREQ-1\t1\tName\t\n", encoding="utf-8")

        df = read_data_frame_from_file_path(
            file_path, make_config(tmp_path, **{"requirement.owner": 4})
        )

        assert df.loc[0, "owner"] == ""


class TestHierarchySortKey:
    def test_doors_object_numbers_sort_without_error(self):
        ids = [
            "1.00002.00001",
            "1.00002.00000-00008",
            "1.00002",
            "1.00002.00000-00010",
            "1.00002.00000-00009",
        ]

        assert sorted(ids, key=_hierarchy_sort_key) == [
            "1.00002",
            "1.00002.00000-00008",
            "1.00002.00000-00009",
            "1.00002.00000-00010",
            "1.00002.00001",
        ]

    def test_numeric_segments_sort_naturally(self):
        assert sorted(["3.1.10", "3.1.9", "3.2"], key=_hierarchy_sort_key) == [
            "3.1.9",
            "3.1.10",
            "3.2",
        ]

    def test_mixed_numeric_and_text_siblings_do_not_raise(self):
        assert sorted(["1.B", "1.2", "1.A", "1.1"], key=_hierarchy_sort_key) == [
            "1.1",
            "1.2",
            "1.A",
            "1.B",
        ]

    def test_tree_builds_from_doors_object_numbers(self):
        df = pd.DataFrame(
            [
                {"id": "R3", "version": "1", "name": "c", "hierarchyID": "1.00002.00000-00009"},
                {"id": "R1", "version": "1", "name": "a", "hierarchyID": "1.00002"},
                {"id": "R4", "version": "1", "name": "d", "hierarchyID": "1.00002.00001"},
                {"id": "R2", "version": "1", "name": "b", "hierarchyID": "1.00002.00000-00008"},
            ]
        )
        cfg = type("Cfg", (), {"requirement_folderPattern": ".*folder.*"})()

        tree = build_requirement_tree_from_dataframe(df, cfg)  # type: ignore[arg-type]

        heading = find_node(tree, "R1")
        assert [child.name for child in heading.children] == ["b", "c", "d"]


def find_node(nodes, key_id):
    for node in nodes:
        if node.key.id == key_id:
            return node
        found = find_node(node.children or [], key_id)
        if found:
            return found
    return None
