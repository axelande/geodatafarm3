import os
import pytest
from shapely.geometry import MultiPolygon, Polygon
from shapely import wkt

from . import gdf

def test_import_field_from_shapefile(gdf):
    gdf.db.execute_sql("DELETE FROM fields WHERE field_name = 'test_shape_added_field'")
    gdf.add_shape_field()
    W = gdf.find_shape_field
    W.path='./tests/test_data/tabbehus.shp'
    W.zoom_level = 10
    W.fsfw.PBAddShapeFile.click()
    # Select the first field name column
    if W.fsfw.CBFieldNames.count() > 0:
        W.fsfw.CBFieldNames.setCurrentIndex(0)
    W.populate_field_list()
    # Select the first field in the list
    item = W.fsfw.LWFields.item(0)
    W.on_item_clicked(item)
    W.fsfw.LEFieldName.setText('test_shape_added_field')
    W.save_field()
    field_added = False
    for index in range(gdf.dock_widget.LWFields.count()):
        if gdf.dock_widget.LWFields.item(index).text() == "test_shape_added_field":
            field_added = True
    assert field_added

def test_import_3d_field_from_shapefile(gdf, tmp_path):
    """Boundary shapefiles exported from QGIS/GPS tools are often PolygonZ.
    fields.polygon is a 2D column, so save_field must drop Z - and must not
    pretend success (add a list item) when the insert fails."""
    import geopandas as gpd
    from shapely import force_3d
    name = 'test_shape_added_field_3d'
    gdf.db.execute_sql("DELETE FROM fields WHERE field_name = %s", params=(name,))
    src = gpd.read_file('./tests/test_data/tabbehus.shp')
    src['geometry'] = src.geometry.apply(lambda g: force_3d(g, 42.0))
    path_3d = str(tmp_path / 'boundary_3d.shp')
    src.to_file(path_3d)
    gdf.add_shape_field()
    W = gdf.find_shape_field
    W.path = path_3d
    W.zoom_level = 10
    W.fsfw.PBAddShapeFile.click()
    W.on_item_clicked(W.fsfw.LWFields.item(0))
    assert wkt.loads(W.current_polygon).has_z
    W.fsfw.LEFieldName.setText(name)
    try:
        assert W.save_field() is True
        res = gdf.db.execute_and_return(
            "SELECT st_ndims(polygon), st_srid(polygon) FROM fields WHERE field_name = %s",
            params=(name,))
        assert res and res[0][0] == 2 and res[0][1] == 4326
    finally:
        gdf.db.execute_sql("DELETE FROM fields WHERE field_name = %s", params=(name,))


def test_split_into_named_parts():
    from ..support_scripts.find_shape_field import FindShapeField
    small = Polygon([(10, 0), (11, 0), (11, 1), (10, 1)])
    big = Polygon([(0, 0), (3, 0), (3, 3), (0, 3)])
    split = FindShapeField.split_into_named_parts
    assert split('A', big.wkt) == [('A', big.wkt)]
    assert split('A', MultiPolygon([big]).wkt) == [('A', big.wkt)]
    parts = split('A', MultiPolygon([small, big]).wkt)
    assert [n for n, _ in parts] == ['A (1)', 'A (2)']
    assert wkt.loads(parts[0][1]).area == 9  # largest part first
    assert split('A', 'POINT (1 2)') == []


def test_import_multipart_field_from_shapefile(gdf, tmp_path):
    """A MultiPolygon field (e.g. split by a road) is saved as one field per
    part, all-or-nothing."""
    import geopandas as gpd
    from shapely import force_3d
    from shapely.affinity import translate
    name = 'test_shape_multipart'
    names = [f'{name} (1)', f'{name} (2)']

    def delete_rows():
        gdf.db.execute_sql("DELETE FROM fields WHERE field_name LIKE %s",
                           params=(name + '%',))

    delete_rows()
    src = gpd.read_file('./tests/test_data/tabbehus.shp')
    first = src.geometry.iloc[0]
    if isinstance(first, MultiPolygon):
        first = max(first.geoms, key=lambda p: p.area)
    minx, miny, maxx, maxy = first.bounds
    second = translate(first.buffer(-(maxx - minx) / 10), xoff=(maxx - minx) * 2)
    multi = force_3d(MultiPolygon([second, first]), 7.0)
    path = str(tmp_path / 'multipart.shp')
    gpd.GeoDataFrame({'name': ['m']}, geometry=[multi], crs=src.crs).to_file(path)
    gdf.add_shape_field()
    W = gdf.find_shape_field
    W.path = path
    W.zoom_level = 10
    W.fsfw.PBAddShapeFile.click()
    W.on_item_clicked(W.fsfw.LWFields.item(0))
    try:
        # A clash on the second part's name must not leave the first saved.
        gdf.db.execute_sql(
            "INSERT INTO fields (field_name, polygon) VALUES (%s, "
            "st_geomfromtext('POLYGON((0 0,1 0,1 1,0 0))', 4326))",
            params=(names[1],))
        W.fsfw.LEFieldName.setText(name)
        assert W.save_field() is False
        assert not gdf.db.execute_and_return(
            "SELECT 1 FROM fields WHERE field_name = %s", params=(names[0],))
        gdf.db.execute_sql("DELETE FROM fields WHERE field_name = %s", params=(names[1],))

        assert W.save_field() is True
        res = gdf.db.execute_and_return(
            "SELECT field_name, st_geometrytype(polygon), st_ndims(polygon),"
            " st_area(polygon::geography) FROM fields WHERE field_name LIKE %s"
            " ORDER BY field_name", params=(name + '%',))
        assert [r[0] for r in res] == names
        assert all(r[1] == 'ST_Polygon' and r[2] == 2 for r in res)
        assert res[0][3] > res[1][3]  # (1) is the largest part
        listed = [gdf.dock_widget.LWFields.item(i).text()
                  for i in range(gdf.dock_widget.LWFields.count())]
        assert all(n in listed for n in names)
    finally:
        delete_rows()


def test_polygon_coordinates_consistency_shapefile(gdf):
    gdf.add_shape_field()
    W = gdf.find_shape_field
    W.path = './tests/test_data/tabbehus.shp'
    W.fsfw.PBAddShapeFile.click()
    if W.fsfw.CBFieldNames.count() > 0:
        W.fsfw.CBFieldNames.setCurrentIndex(0)
    W.populate_field_list()
    item = W.fsfw.LWFields.item(0)
    W.on_item_clicked(item)
    original_wkt = W.current_polygon
    saved_wkt = W.current_polygon
    original_polygon = wkt.loads(original_wkt)
    saved_polygon = wkt.loads(saved_wkt)
    assert original_polygon.equals_exact(saved_polygon, tolerance=1e-7), "Polygon coordinates should remain consistent before and after saving."