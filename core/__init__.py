"""GeoDataFarm's QGIS-free core.

Plain Python shared by the QGIS plugin, the web site (geodatafarm_web) and
the mobile API. Must never import qgis or PyQt - tests/test_core.py checks
that. Use relative imports inside the package: the plugin imports it as
``<plugin>.core``, everything else as ``geodatafarm_core``.
"""
