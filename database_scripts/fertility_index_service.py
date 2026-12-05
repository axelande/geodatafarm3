"""Database-facing orchestration for the fertility-index calculation - the
work is done by core/fertility_index.py (shared with the web site)."""
from ..support_scripts import field_grid
from . import fertility_index


def source_values(db, field_name, source):
    """Read one numeric source value per grid cell for a selected field."""
    return fertility_index.source_values(db, source)


def calculate_fertility_index(db, field_name, sources, weights=None,
                              boundaries=None, class_count=5):
    """Build the field grid and return cells with index and class values."""
    return fertility_index.calculate(
        db, field_name, sources, weights=weights, boundaries=boundaries,
        class_count=class_count)


def drop_fertility_grid(db):
    field_grid.drop_grid(db)
