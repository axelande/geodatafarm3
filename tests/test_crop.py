import pytest
from . import gdf, GeoDataFarm

# @pytest.mark.depends(scope='session', name='add_crop')
def test_add_crop(gdf:GeoDataFarm):
    gdf.dock_widget.LECropName.setText('Potatoes')
    gdf.dock_widget.PBAddCrop.click()


def test_a_crop_is_only_added_once(gdf: GeoDataFarm):
    """A second "Potatoes" hits the unique crop_name constraint. It used to
    be listed again anyway, without a warning (server log, 2026-11)."""
    gdf.dock_widget.LECropName.setText('Potatoes')
    gdf.dock_widget.PBAddCrop.click()
    assert gdf.add_crop() is False
    lw = gdf.dock_widget.LWCrops
    assert [lw.item(i).text() for i in range(lw.count())].count('Potatoes') == 1
