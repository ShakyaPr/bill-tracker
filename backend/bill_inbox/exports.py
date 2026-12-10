import csv
from collections.abc import Iterable, Sequence
from decimal import Decimal
from io import StringIO

from fastapi import Response


def spreadsheet_cell(value: object) -> object:
    if isinstance(value, Decimal):
        return f"{value:.2f}"
    if isinstance(value, str) and (
        value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@"))
    ):
        return "'" + value
    return value


def csv_download(
    filename: str, headers: Sequence[str], rows: Iterable[Sequence[object]]
) -> Response:
    content = StringIO(newline="")
    content.write("\ufeff")
    writer = csv.writer(content)
    writer.writerow(headers)
    writer.writerows([spreadsheet_cell(value) for value in row] for row in rows)
    return Response(
        content.getvalue(),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )
