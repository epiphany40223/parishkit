"""Synthetic ParishSoft search rows and paging envelopes for tests."""


def family(identifier=1, *, total=1, row=1):
    """Include the documented matching-total/row ordinal fields."""
    return {"familyDUID": identifier, "totalResults": total, "rowNumber": row}


def member(identifier=1, *, total=1, row=1):
    """A member search row uses different count and ordinal field names."""
    return {"memberDUID": identifier, "recordCount": total, "rowNum": row}


def page(rows, *, position=1, size=500, total=None):
    """Create a complete published paging envelope with no permissive defaults."""
    total = len(rows) if total is None else total
    return {
        "data": rows,
        "pagingInfo": {
            "pageNumber": position,
            "pageSize": size,
            "totalRecords": total,
            "totalPages": (total + size - 1) // size,
        },
    }
