import pytest
from qgis.core import (QgsPointXY, QgsGeometry, QgsFeature)

from . import gdf, GeoDataFarm

test_data = [('test_field', [[55.39658060, 13.55289676], [55.39478077, 13.55261314], [55.39429053, 13.55921056], [55.39625846, 13.55940787]]),
             ('test_iso_field', [[55.39185207, 13.53883729], [55.39802257, 13.53983692], [55.39745005, 13.54726151], [55.39066160, 13.54608921]])
             ]
# @pytest.mark.depends(scope='session', name='add_field')
@pytest.mark.parametrize('name, coord_input', test_data)
def test_add_field(gdf: GeoDataFarm, name, coord_input):
    gdf.db.execute_sql("DELETE FROM fields WHERE field_name = %s", params=(name,))
    gdf.add_field.clicked_define_field()
    gdf.add_field.AFD.LEFieldName.setText(name)
    feat = QgsFeature(gdf.add_field.field.fields()) # Create the features
    pointxys = []
    coords = coord_input
    for coord in coords:
        pointxys.append(QgsPointXY(coord[1], coord[0])) 
    geom = QgsGeometry.fromPolygonXY([pointxys])
    feat.setGeometry(geom)
    gdf.add_field.field.addFeature(feat)
    gdf.add_field.field.endEditCommand() # Stop editing
    gdf.add_field.field.commitChanges() # Save changes
    save_suc = gdf.add_field.save()
    assert save_suc


def test_only_a_polygon_is_saved_as_a_field():
    """Users sent an empty shape and two-click LINESTRINGs to the server,
    which refused them with a raw PostGIS error (server log 2026-10/12)."""
    from ..support_scripts.add_field import AddField
    square = [QgsPointXY(13.0, 55.0), QgsPointXY(13.01, 55.0),
              QgsPointXY(13.01, 55.01), QgsPointXY(13.0, 55.01)]
    assert AddField._polygon_wkt(QgsGeometry()) is None
    assert AddField._polygon_wkt(QgsGeometry.fromPolylineXY(square[:2])) is None
    assert AddField._polygon_wkt(
        QgsGeometry.fromPolygonXY([square])).upper().startswith('POLYGON')
    assert AddField._polygon_wkt(
        QgsGeometry.fromMultiPolygonXY([[square]])).upper().startswith('POLYGON')


def _combo_items(box):
    return [box.itemText(i) for i in range(box.count())]


def test_archive_and_bring_back_a_field(gdf: GeoDataFarm):
    """An archived field leaves the field lists but keeps its row; it comes
    back from "Archived fields" (core/field_archive.py, shared with the web)."""
    from ..support_scripts.qt_data import _check_state
    name = 'test_field'
    gdf.populate.reload_fields()
    lw = gdf.dock_widget.LWFields
    items = [lw.item(i) for i in range(lw.count()) if lw.item(i).text() == name]
    if not items:
        pytest.skip('test_field is not on the test farm')
    try:
        items[0].setCheckState(_check_state('Checked'))
        assert gdf.add_field.archive_fields() == [name]
        assert name not in _combo_items(gdf.dock_widget.CBPField)
        assert name not in [lw.item(i).text() for i in range(lw.count())]
        assert gdf.db.execute_and_return(
            "SELECT 1 FROM fields WHERE field_name = %s", params=(name,))   # still there
        # "View fields" leaves it off the map too.
        from unittest import mock
        from ..support_scripts import add_field as add_field_module
        with mock.patch.object(add_field_module, 'add_background'), \
                mock.patch.object(add_field_module.QgsTask, 'fromFunction') as make_task, \
                mock.patch.object(gdf.add_field, 'tsk_mngr', create=True):
            gdf.add_field.view_fields()
        shown = [row[0] for row in make_task.call_args.args[3]]
        assert name not in shown
        # The button opens the list (clicked's checked=False must not become a name).
        with mock.patch.object(gdf.add_field, 'show_archived') as show:
            gdf.dock_widget.PBArchivedFields.click()
        show.assert_called_once_with()
        assert gdf.add_field.show_archived(name) == name
        assert name in _combo_items(gdf.dock_widget.CBPField)
    finally:
        gdf.db.execute_sql("DELETE FROM public.archived_fields WHERE field_name = %s",
                           params=(name,))
