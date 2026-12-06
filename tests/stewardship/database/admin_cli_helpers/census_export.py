"""Helpers shared from ``test_admin_census_export_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

import io

from openpyxl import load_workbook


def workbook(body):
    """An XLSX file's sheets (rows of values, by title) and its properties."""
    book = load_workbook(io.BytesIO(body))
    sheets = {
        sheet.title: [list(values) for values in sheet.iter_rows(values_only=True)]
        for sheet in book.worksheets
    }
    return sheets, book.properties
