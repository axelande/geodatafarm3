"""AddLayerToCanvas.get_tables must look up indexes for every checked table.

Regression: the checked names were comma-joined into one string and passed to
db.get_indexes, which matches ``relname = %s`` - so with more than one data
set checked no table matched and the "Add field" dialog came up empty.
"""
from unittest.mock import MagicMock

from ..support_scripts.add_layer_to_canvas import AddLayerToCanvas


def _item(text, checked):
    item = MagicMock()
    item.text.return_value = text
    item.checkState.return_value = 2 if checked else 0
    return item


def test_get_tables_queries_each_checked_table():
    indexes = {
        'a_plant': {0: {'tbl_name': 'a_plant', 'index_col': 'rate', 'schema': 'plant'},
                    1: {'tbl_name': 'a_plant', 'index_col': 'field_row_id', 'schema': 'plant'}},
        'b_plant': {0: {'tbl_name': 'b_plant', 'index_col': 'rate', 'schema': 'plant'}},
        'c_harvest': {0: {'tbl_name': 'c_harvest', 'index_col': 'yield', 'schema': 'harvest'}},
    }
    parent = MagicMock()
    parent.db.get_indexes.side_effect = lambda tbl, schema: indexes[tbl]
    parent.populate.get_items_in_table.return_value = [
        ([_item('a_plant', True), _item('b_plant', True), _item('x_plant', False)], 'plant', None),
        ([_item('c_harvest', True)], 'harvest', None),
        (None, 'soil', None),
    ]
    obj = AddLayerToCanvas.__new__(AddLayerToCanvas)
    obj.parent = parent

    obj.get_tables()

    got = [(p['tbl_name'], p['index_col']) for p in obj.parameters.values()]
    assert got == [('a_plant', 'rate'), ('b_plant', 'rate'), ('c_harvest', 'yield')]
    assert sorted(obj.parameters) == [0, 1, 2]
