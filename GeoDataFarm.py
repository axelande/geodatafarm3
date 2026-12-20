# -*- coding: utf-8 -*-
"""
***************************************************************************

 GeoDataFarm - A QGIS plugin
 This is a plugin that aims to determine the yield impact of different factors

 * begin                : 2016-05-13
 * copyright            : (C) 2016 by Axel Horteborn
 * email                : geodatafarm@gmail.com

***************************************************************************

This program is free software; you can redistribute it and/or modify
it under the terms of the GNU AFFERO GENERAL PUBLIC LICENSE.

***************************************************************************

"""
try:
    from typing import TYPE_CHECKING, Self
except ImportError:
    from qgis.PyQt.QtWidgets import QMessageBox
    QMessageBox.information(None, "Import Error",
                            "Your python version within QGIS is too old, please update to python 3.11 or higher")
if TYPE_CHECKING:
    import pytest_qgis.qgis_interface
# TODO: ensure that no calls to the database within tasks handel errors correctly
#import pydevd
#pydevd.settrace('localhost', port=53100, stdoutToServer=True, stderrToServer=True)
# Initialize Qt resources from file resources.py
# Import the code for the dialog
import os.path
from .GeoDataFarm_dockwidget import GeoDataFarmDockWidget
import sys
if sys.platform == 'win32':
    sys.path.append('C:\\OSGeo4W\\apps\\qgis\\python')
else:
    sys.path.append('/usr/lib/qgis')
    sys.path.append('/usr/share/qgis/python/plugins')
from qgis.core import QgsApplication, QgsTask

from qgis.PyQt import QtCore
from qgis.PyQt.QtCore import QSettings, QTranslator, qVersion, QCoreApplication
from qgis.PyQt.QtWidgets import QAction, QMessageBox, QApplication, QListWidgetItem, QScrollArea, QFrame
from qgis.PyQt.QtGui import QIcon, QImage, QPixmap

# Qt5/Qt6 compat: ensure the unscoped Yes/No aliases exist as attributes
if not hasattr(QMessageBox, 'Yes'):
    setattr(QMessageBox, 'Yes', QMessageBox.StandardButton.Yes)
    setattr(QMessageBox, 'No', QMessageBox.StandardButton.No)
from psycopg2 import IntegrityError, sql as pgsql
import os

import webbrowser
from . import resources  # noqa: F401 - registers the compiled Qt resource paths (:/plugins/GeoDataFarm/...) as an import side effect
plugin_dir = os.path.dirname(__file__)

# Import the code for the dock_widget and the subwidgets
from .database_scripts.create_new_farm import CreateFarm
from .database_scripts.db import DB, ensure_ferti_nutrient_column
from .database_scripts.mean_analyse import Analyze
from .database_scripts.plan_ahead import PlanAhead
from .database_scripts.crop_simulation import CropSimulation
from .database_scripts import weather_migration
from .database_scripts.table_managment import TableManagement
from .import_data.handle_irrigation import IrrigationHandler
from .import_data.save_planting_data import SavePlanting
from .import_data.save_fertilizing_data import SaveFertilizing
from .import_data.save_spraying_data import SaveSpraying
from .import_data.save_other_data import SaveOther
from .import_data.save_harvest_data import SaveHarvesting
from .import_data.save_plowing_data import SavePlowing
from .import_data.save_harrowing_data import SaveHarrowing
from .import_data.save_soil_data import SaveSoil
from .import_data.convert_harvest_to_area import ConvertToAreas
from .import_data.satellite_data import SatelliteData
from .import_data.handle_weather import WeatherData
from .import_data.handle_text_data import InputTextHandler
from .import_data.handle_iso11783 import Iso11783
from .import_data.handle_input_shp_data import InputShpHandler
from .import_data.handle_raster import ImportRaster
from .widgets.add_data_form import AddDataForm, FieldSpec
from .widgets.fertility_index_page import FertilityIndexPage
from .widgets.journal_fields_dialog import JournalFieldsDialog
from .widgets.pesticide_search_dialog import PesticideSearchDialog
from .support_scripts import combo_arrow
from .support_scripts import hjalpredan_client as hjalpredan
from .support_scripts import journal_fields as jf
from .support_scripts import is_placeholder
from .support_scripts import pesticide_client as pesticides
from .support_scripts.__init__ import isint, TR
from .support_scripts.notifier import (
    MessageBarNotifier, GeoDataFarmError, set_active_notifier,
    report_info, report_success, report_warning, report_error)
from .support_scripts.notifier import log as gdf_log
from .support_scripts.qt_data import _check_state, _item_flag
from .support_scripts.add_field import AddField
from .support_scripts.add_layer_to_canvas import AddLayerToCanvas
from .support_scripts.create_layer import CreateLayer
from .support_scripts.create_guiding_file import CreateGuideFile
from .support_scripts.find_iso_field import FindIsoField
from .support_scripts.find_shape_field import FindShapeField
from .support_scripts.fix_rows import RowFixer
from .support_scripts.drop_unreal import DropUnReal
from .support_scripts.generate_reports import RapportGen
from .support_scripts.multiedit import MultiEdit
from .support_scripts.populate_lists import Populate
from .support_scripts.rescale_values import RescaleValues
from .support_scripts.pyagriculture.generate_taskdata_commands import GenerateTaskCommands

class GeoDataFarm:
    """QGIS Plugin Implementation."""

    def __init__(self: Self, iface: "pytest_qgis.qgis_interface.QgisInterface", test_mode: bool=False) -> None:
        """Constructor.

        Parameters
        ----------
        iface: QgsInterface, An interface instance that will be passed to this class
            which provides the hook by which you can manipulate the QGIS
            application at run time.

        """
        # Save reference to the QGIS interface
        self.iface = iface

        # Single place that turns errors/warnings into message-bar entries
        # (with a 'Let us know' report button). Installed plugin-wide so any
        # module can call support_scripts.notifier.report_exception().
        self.notifier = MessageBarNotifier(iface)
        set_active_notifier(self.notifier)

        # initialize plugin directory
        self.plugin_dir = os.path.dirname(__file__)
        # Draws the combo box arrow and registers the gdfarrow: search path
        # the .ui stylesheets point at. Has to happen before the first .ui
        # is loaded, since Qt resolves a stylesheet's urls when the sheet is
        # applied - see support_scripts/combo_arrow.py.
        combo_arrow.install()
        translate = TR()
        self.tr = translate.tr
        # initialize locale
        # QSettings().value('locale/userLocale') may be None in test environments
        if test_mode:
            locale = 'en'
        else:
            locale_val = QSettings().value('locale/userLocale')
            if isinstance(locale_val, str) and len(locale_val) >= 2:
                locale = locale_val[0:2]
            else:
                try:
                    locale = str(locale_val)[0:2]
                except Exception:
                    locale = 'en'

        locale_path = os.path.join(
            self.plugin_dir,
            'i18n',
            'GeoDataFarm_{}.qm'.format(locale))

        if os.path.exists(locale_path):
            self.translator = QTranslator()
            self.translator.load(locale_path)

            if qVersion() > '4.3.3':
                QCoreApplication.installTranslator(self.translator)

        # Declare instance attributes
        self.actions = []
        self.menu = self.tr(u'&GeoFarm')
        self.toolbar = self.iface.addToolBar(u'GeoDataFarm')
        self.toolbar.setObjectName(u'GeoDataFarm')
        # Track whether GUI (menu/toolbar) has been initialized
        self.gui_initialized = False
        self.tsk_mngr = QgsApplication.taskManager()

        #print "** INITIALIZING GeoDataFarm"
        self.items_in_table = None
        self.pluginIsActive = False
        self.dock_widget = None
        self.populate = None
        self.db = None
        self.IH = None
        self.df = None
        self.db = None
        self.add_field = None
        self.save_planting = None
        self.save_fertilizing = None
        self.save_spraying = None
        self.save_other = None
        self.save_harvesting = None
        self.save_plowing = None
        self.save_harrowing = None
        self.save_soil = None
        self.plan_ahead = None
        self.report_generator = None
        self.tabel_mgmt = None
        self.guide = None
        self.test_mode = test_mode
        self.find_iso_field = None
        # helper for opening generate dialogs/widgets
        self.generate_commands = GenerateTaskCommands(self)

    # noinspection PyMethodMayBeStatic

    def add_action(self, icon_path, text, callback, enabled_flag=True,
                   add_to_menu=True, add_to_toolbar=True, status_tip=None,
                   whats_this=None, parent=None):
        """Add a toolbar icon to the toolbar.

        Parameters
        ----------
        icon_path: str
            Path to the icon for this action. Can be a resource
            path (e.g. ':/plugins/foo/bar.png') or a normal file system path.
        text: str
            Text that should be shown in menu items for this action.
        callback: function
            Function to be called when the action is triggered.
        enabled_flag: bool
            A flag indicating if the action should be enabled
            by default. Defaults to True.
        add_to_menu: bool
            Flag indicating whether the action should also
            be added to the menu. Defaults to True.
        add_to_toolbar: bool
            Flag indicating whether the action should also
            be added to the toolbar. Defaults to True.
        status_tip: str
            Optional text to show in a popup when mouse pointer
            hovers over the action.
        parent: QWidget
            Parent widget for the new action. Defaults None.
        whats_this: str
            Optional text to show in the status bar when the
            mouse pointer hovers over the action.

        Returns
        -------
        QAction
            The action that was created. Note that the action is also
            added to self.actions list.

        """

        icon = QIcon(icon_path)
        action = QAction(icon, text, parent)
        action.triggered.connect(callback)
        action.setEnabled(enabled_flag)

        if status_tip is not None:
            action.setStatusTip(status_tip)

        if whats_this is not None:
            action.setWhatsThis(whats_this)

        if add_to_toolbar:
            self.toolbar.addAction(action)

        if add_to_menu:
            self.iface.addPluginToMenu(
                self.menu,
                action)

        self.actions.append(action)

        return action

    def initGui(self):
        """Create the menu entries and toolbar icons inside the QGIS GUI."""
        icon_path = ':/plugins/GeoDataFarm/img/icon.png'
        self.add_action(
            icon_path,
            text=self.tr(u'GeoDataFarm'),
            callback=self.run,
            parent=self.iface.mainWindow())
        # plugin action is added here.
        self.gui_initialized = True

    def onClosePlugin(self):
        """Cleanup necessary items here when plugin dock_widget is closed"""
        self.dock_widget.closingPlugin.disconnect(self.onClosePlugin)
        self.pluginIsActive = False

    def unload(self):
        """Removes the plugin menu item and icon from QGIS GUI."""
        #print "** UNLOAD GeoDataFarm"

        for action in self.actions:
            self.iface.removePluginMenu(
                self.tr(u'&GeoFarm'),
                action)
            self.iface.removeToolBarIcon(action)
        # remove the toolbar
        del self.toolbar

    def _log_exception(self, message: str, exception: Exception) -> None:
        """Log an exception and show it to the user with report buttons.

        Routes through the notifier so the user gets a message-bar entry with
        'Open logs' and 'Let us know' (report an issue) buttons instead of a
        silent log line.

        Parameters
        ----------
        message: str
            Context describing what was being attempted.
        exception: Exception
            The exception that was raised.
        """
        error = GeoDataFarmError(log_message=message)
        error.__cause__ = exception
        self.notifier.display_exception(error)


    # Functions create specific for GeoDataFarm-----------------------------
    def add_selected_tables(self):
        """Adds a layer for each "parameter" of all selected tables"""
        add_layer_to_canvas = AddLayerToCanvas(self)
        add_layer_to_canvas.run()

    def add_iso_field(self):
        self.find_iso_field = FindIsoField(self)
        self.find_iso_field.run()

    def add_shape_field(self):
        self.find_shape_field = FindShapeField(self)
        if not self.test_mode:
            self.find_shape_field.run()

    def reload_layer(self):
        """Reloads a layer be create a CreateLayer object and call
        the function repaint_layer"""
        create_layer = CreateLayer(self.db, self.dock_widget)
        create_layer.repaint_layer()

    def reload_range(self: Self) -> None:
        """Reload the range of the lowest and highest value of the layer"""
        cb = self.dock_widget.mMapLayerComboBox
        layer = cb.currentLayer()
        if layer is not None:
            try:
                lv = layer.renderer().ranges()[0].lowerValue()
                hv = layer.renderer().ranges()[-1].upperValue()
                nbr_cat = len(layer.renderer().ranges())
                self.dock_widget.LEMinColor.setText(str(lv))
                self.dock_widget.LEMaxColor.setText(str(hv))
                self.dock_widget.LEMaxNbrColor.setText(str(nbr_cat))
            except AttributeError:
                pass

    def run_analyse(self):
        """Gathers the parameters and start the analyse dialog"""
        names = []
        harvest_file = False
        input_file = False
        self.items_in_table = self.populate.get_items_in_table()
        self.lw_list = self.populate.get_lw_list()
        for i, (lw, schema) in enumerate(self.lw_list):
            for item in (self.items_in_table[i][0] or []):
                if (item.checkState() == 2 and
                        self.db.check_table_exists(item.text(), schema, False)):
                    if schema == 'harvest':
                        harvest_file = True
                    if schema == 'plant' or schema == 'soil' or schema == 'spray' or schema == 'ferti' or schema == 'weather':
                        input_file = True
                    names.append([schema, item.text()])
        if harvest_file and input_file:
            analyse = Analyze(self, names)
            if analyse.check_consistency():
                analyse.default_layout()
                analyse.run()
            else:
                return
        else:
            if self.test_mode:
                return False
            else:
                report_warning(self.tr('You need to have at least one input (activity or soil) and one harvest data set selected.'))

    def _q_replace_db_data(self, tbl=None):
        """Function that might be removed after the full support for shape files
        """
        schema = self.dock_widget.CBDataType.currentText()
        tables_in_db = self.db.get_tables_in_db(schema=schema)
        if tbl is not None:
            tbl_name = tbl
        else:
            tbl_name = str(self.IH.file_name)
        if isint(tbl_name[0]):
            tbl_name = '_' + tbl_name
        if tbl_name in tables_in_db:
            if self.test_mode:
                return False
            else:
                qm = QMessageBox()
                ret = qm.question(None, 'Message',
                                self.tr("The name of the data set already exist in your database, would you like to replace it?"),
                                qm.Yes, qm.No)
                if ret == qm.No:
                    return False
                else:
                    from psycopg2 import sql as pgsql
                    query = pgsql.SQL("DROP TABLE {schema}.{tbl}").format(
                        schema=pgsql.Identifier(schema),
                        tbl=pgsql.Identifier(tbl_name))
                    self.db.execute_sql(query)
                    return True
        else:
            return True

    def tbl_mgmt(self: Self) -> None:
        """Open the table manager widget"""
        self.tabel_mgmt = TableManagement(self)
        self.tabel_mgmt.run()

    def multi_edit(self):
        """Opens the multi edit widget"""
        me = MultiEdit(self)
        me.show()

    def drop_unreal(self):
        du = DropUnReal(self)
        du.show()

    def rescale_values(self):
        rv = RescaleValues(self)
        rv.show()

    def import_irrigation(self):
        """Opens the irrigation handler widget"""
        irr = IrrigationHandler(self)
        irr.run()


    def get_database_connection(self: Self) -> bool:
        """Connects to the database and create the db object"""
        self.db = DB(self.dock_widget, path=self.plugin_dir, test_mode=self.test_mode)
        if self.test_mode:
            return False
        # A failed login (e.g. the password was changed on the web) is
        # reported by set_conn; the dock still opens so "Connect to farm"
        # can be used.
        connected = self.db.set_conn()
        if not connected and self.db.login_error is not None:
            return False
        if not connected:
            report_info(self.tr("Welcome to GeoDataFarm, this is a plugin still under development, if you have any suggestions of imporvements or don't understand some parts please do send a e-mail to me at geodatafarm@gmail.com"))
            return False
        return True

    def add_crop(self: Self) -> None:
        """Adds a crop to the database"""
        crop_name = self.dock_widget.LECropName.text()
        if len(crop_name) == 0:
            if self.test_mode:
                return False
            else:
                report_warning(self.tr('Crop name must be filled in.'))
                return
        sql = "Insert into crops (crop_name) VALUES (%s)"
        r_value = self.db.execute_sql(sql, params=(crop_name,), return_failure=True)
        # return_failure gives [False, <exception type>, <exception>] - the
        # old "r_value is IntegrityError" was never true, so a duplicate
        # crop got no warning and was listed twice
        if not (isinstance(r_value, (list, tuple)) and r_value and r_value[0] is True):
            if self.test_mode:
                return False
            if isinstance(r_value, (list, tuple)) and r_value[1] is IntegrityError:
                report_warning(self.tr('Crop name already exist, please select a new name'))
            elif isinstance(r_value, (list, tuple)):
                report_error(str(r_value[2]), detail=str(r_value[2]))
            return
        _name = QApplication.translate("qadashboard", crop_name, None)
        item = QListWidgetItem(_name, self.dock_widget.LWCrops)
        item.setFlags(item.flags() | _item_flag('ItemIsUserCheckable'))
        item.setCheckState(_check_state('Unchecked'))
        self.populate.reload_crops()

    def remove_crop_name(self: Self) -> None:
        for i in range(self.dock_widget.LWCrops.count()):
            item = self.dock_widget.LWCrops.item(i)
            if item.checkState() == 2:
                sql = "delete from crops where crop_name = %s"
                self.db.execute_sql(sql, params=(item.text(),))
        self.populate.reload_crops()

    def clicked_create_farm(self: Self) -> CreateFarm:
        """Connects the docked widget with the CreateFarm script and starts
        the create_farm widget"""
        create_farm = CreateFarm(self, True)
        if not self.test_mode:
            create_farm.run()
        else:
            return create_farm

    def connect_to_farm(self):
        """Connects the docked widget with the CreateFarm script and starts
        the connect to farm widget"""
        create_farm = CreateFarm(self, False)
        if not self.test_mode:
            create_farm.run()
        else:
            return create_farm

    def fix_rows(self):
        RowFixer(self)

    def run_interpolate_harvest(self):
        cta = ConvertToAreas(self)
        cta.run()

    def _get_generate_tab(self):
        """Get the 'Generate ISO XMLs' tab."""
        dock = self.dock_widget
        return getattr(dock, 'tab_generate_isoxml', None) or getattr(dock, 'tab_17', None)

    def open_generate_menu(self):
        """Show the Generate ISO XMLs tab."""
        tab = self._get_generate_tab()
        if tab is None:
            return

        # Select the tab if possible
        try:
            tab_widget = getattr(self.dock_widget, 'tabWidget', None)
            if tab_widget:
                idx = tab_widget.indexOf(tab)
                if idx != -1:
                    tab_widget.setCurrentIndex(idx)
        except Exception as e:
            self._log_exception("Failed to select tab", e)

        # Show dock
        try:
            self.dock_widget.show()
            self.dock_widget.raise_()
        except Exception as e:
            self._log_exception("Failed to show dock", e)

    def set_buttons(self: Self) -> None:
        """Since most functions are dependent on that a database connections
        exist the buttons are set when a connection is set. If new connections
        are added here do not forget to add them in create_new_farms function
        that resets the database connection"""
        if self.populate is None:
            # Config-driven shared Add-data form. The 'Add data' tab is declared
            # in GeoDataFarm_dockwidget_base.ui (as the empty 'layoutAddData'
            # placeholder); here we just drop the form widget into it. Created
            # before Populate so its field/crop combos get filled too.
            if getattr(self, 'add_data_form', None) is None:
                self.add_data_form = AddDataForm()
                self.add_data_form.save_callback = self.save_add_data
                self.add_data_form.import_callback = self.import_add_data
                self.add_data_form.picker_action_callback = self.handle_add_data_action
                # The manual fields come from this farm's own journal-field
                # configuration rather than OPERATIONS' static list - see
                # support_scripts/journal_fields.py.
                self.add_data_form.field_provider = self.journal_field_specs
                self.add_data_form.journal_settings_callback = self.open_journal_settings
                self.add_data_form.field_changed_callback = self._autofill_add_data_form
                self.add_data_form.value_changed_callback = self._journal_value_changed
            self._set_journal_field_actions()
            self.dock_widget.add_data_form = self.add_data_form
            if self.dock_widget.layoutAddData.count() == 0:
                self.dock_widget.layoutAddData.addWidget(self.add_data_form)
            # Crop simulation tab (Pro): same "build in Python, drop into an
            # empty .ui placeholder" pattern as Add data above - created
            # before Populate so its field combo gets filled too.
            if getattr(self, 'crop_simulation', None) is None:
                self.crop_simulation = CropSimulation(self)
            self.dock_widget.crop_simulation_page = self.crop_simulation.page
            if self.dock_widget.layoutCropSimulation.count() == 0:
                # Wrapped in a scroll area the same way layoutGuideFile is
                # below - this page's content (season estimate, actual-yield
                # and rain/irrigation lines, date slider, stress map, per
                # -application details) routinely runs taller than the dock,
                # and unlike a plain addWidget() a QScrollArea actually lets
                # the user reach what's below the fold instead of just
                # clipping it with no way to scroll.
                _cs_scroll = QScrollArea()
                _cs_scroll.setWidgetResizable(True)
                _cs_scroll.setFrameShape(
                    QFrame.Shape.NoFrame if hasattr(QFrame, 'Shape')
                    else getattr(QFrame, 'NoFrame'))
                _cs_scroll.setWidget(self.crop_simulation.page)
                self.dock_widget.layoutCropSimulation.addWidget(_cs_scroll)
            if getattr(self, 'fertility_index', None) is None:
                self.fertility_index = FertilityIndexPage(self)
                self.dock_widget.fertility_index_page = self.fertility_index
                self.dock_widget.tabWidget.addTab(self.fertility_index, 'Fertility index')
                self.dock_widget.insert_nav_page(
                    2, '🌾   Fertility index', self.fertility_index)
            self.populate = Populate(self)
            self.dock_widget.PBOpenRD.clicked.connect(self.import_irrigation)
            self.dock_widget.PBUpdateLists.clicked.connect(self.populate.update_table_list)
            self.save_planting = SavePlanting(self)
            self.satellite_data = SatelliteData(self)
            self.satellite_data.set_widget_connections()
            self.weather_data = WeatherData(self)
            self.weather_data.set_widget_connections()
            self.crop_simulation.set_widget_connections()
            self.save_planting.set_widget_connections()
            self.save_fertilizing = SaveFertilizing(self)
            self.save_fertilizing.set_widget_connections()
            self.report_generator = RapportGen(self)
            self.report_generator.set_widget_connections()
            self.add_field = AddField(self)
            self.add_field.set_widget_connections()
            self.plan_ahead = PlanAhead(self)
            self.plan_ahead.set_widget_connections()
            self.save_spraying = SaveSpraying(self)
            self.save_spraying.set_widget_connections()
            self.save_other = SaveOther(self)
            self.save_other.set_widget_connections()
            self.save_harvesting = SaveHarvesting(self)
            self.save_harvesting.set_widget_connections()
            self.save_plowing = SavePlowing(self)
            self.save_plowing.set_widget_connections()
            self.save_harrowing = SaveHarrowing(self)
            self.save_harrowing.set_widget_connections()
            self.save_soil = SaveSoil(self)
            self.save_soil.set_widget_connections()
            self.dock_widget.PBAddCrop.clicked.connect(self.add_crop)
            self.dock_widget.PBAddIsoField.clicked.connect(self.add_iso_field)
            self.dock_widget.PBAddShapeField.clicked.connect(self.add_shape_field)
            self.dock_widget.PBRemoveCrop.clicked.connect(self.remove_crop_name)
            self.dock_widget.PBMultiEdit.clicked.connect(self.multi_edit)
            self.dock_widget.PBDropUnReal.clicked.connect(self.drop_unreal)
            self.dock_widget.PBRescaleValues.clicked.connect(self.rescale_values)
            self.dock_widget.PBReloadLayer.clicked.connect(self.reload_layer)
            self.dock_widget.PBEditTables.clicked.connect(self.tbl_mgmt)
            # Embed the guide-file wizard as the 'Guide file' sidebar tab.
            if getattr(self, 'guide', None) is None:
                self.guide = CreateGuideFile(self)
                self.guide.setup()
            if self.dock_widget.layoutGuideFile.count() == 0:
                _gf_scroll = QScrollArea()
                _gf_scroll.setWidgetResizable(True)
                _gf_scroll.setFrameShape(
                    QFrame.Shape.NoFrame if hasattr(QFrame, 'Shape')
                    else getattr(QFrame, 'NoFrame'))
                _gf_scroll.setWidget(self.guide.CGF)
                self.dock_widget.layoutGuideFile.addWidget(_gf_scroll)
            self.dock_widget.PBFixRows.clicked.connect(self.fix_rows)
            self.dock_widget.PBRunAnalyses.clicked.connect(self.run_analyse)
            self.dock_widget.PBAdd2Canvas.clicked.connect(self.add_selected_tables)
            self.dock_widget.PBWebbpage.clicked.connect(lambda: webbrowser.open('https://www.geodatafarm.com/help/qgis/'))
            self.dock_widget.PBSponsor.clicked.connect(lambda: webbrowser.open('https://github.com/sponsors/axelande'))
            self.dock_widget.PBHvInterpolateData.clicked.connect(self.run_interpolate_harvest)
        self._offer_weather_migration()

    def _offer_weather_migration(self) -> None:
        """Offers to move this farm's weather data from the old
        one-table-per-field-per-year layout to three tables per year (see
        database_scripts/weather_migration.py). Asked on every connect while
        old tables are still pending, never done silently. The copy runs in
        a QgsTask; the old tables are kept until the user agrees to remove
        them."""
        if self.test_mode or self.db is None:
            return
        try:
            pending = weather_migration.pending_tables(self.db)
        except Exception as e:
            self._log_exception('Failed to look for old weather tables', e)
            return
        movable = [p for p in pending if p[2] is not None]
        if not movable:
            return
        answer = QMessageBox.question(
            self.dock_widget, self.tr('Update weather data storage'),
            self.tr('This farm stores weather and irrigation data in {n} '
                    'separate tables (one per field and year). GeoDataFarm now '
                    'keeps them in three tables per year instead.\n\n'
                    'Move the data now? The old tables are kept until you '
                    'choose to remove them.').format(n=len(movable)))
        if answer != QMessageBox.StandardButton.Yes:
            return
        task = QgsTask.fromFunction(
            self.tr('Moving weather data to the new storage'),
            self._weather_migration_task,
            on_finished=self._on_weather_migration_finished)
        self._weather_migration_qgs_task = task
        self.tsk_mngr.addTask(task)

    def _weather_migration_task(self, task):
        """Runs on the task's worker thread - plain data back only."""
        return weather_migration.migrate(
            self.db, progress=lambda done, total: task.setProgress(done / total * 100),
            is_canceled=task.isCanceled)

    def _on_weather_migration_finished(self, exception, result=None):
        """Back on the UI thread: reports the outcome and, if everything
        was copied, offers to drop the old tables."""
        if exception is not None:
            self._log_exception('Moving weather data failed', exception)
            return
        if not result:
            return
        if result['failed']:
            report_warning(self.tr(
                'Moved {n} table(s), but {f} could not be moved: {names}. '
                'Their data is unchanged.').format(
                    n=result['migrated'], f=len(result['failed']),
                    names=', '.join(t for t, _e in result['failed'][:5])))
        else:
            report_success(self.tr('Moved weather data from {n} table(s).').format(
                n=result['migrated']))
        if result['unmatched']:
            report_info(self.tr(
                '{n} old weather table(s) belong to fields that no longer exist '
                'and were left as they are: {names}').format(
                    n=len(result['unmatched']),
                    names=', '.join(result['unmatched'][:5])))
        if self.populate is not None:
            self.populate.update_table_list()
        if result['failed'] or not result['migrated']:
            return
        answer = QMessageBox.question(
            self.dock_widget, self.tr('Remove old weather tables?'),
            self.tr('All data has been copied. Remove the {n} old tables now?\n\n'
                    'Choose No if another computer still runs an older '
                    'GeoDataFarm version on this farm.').format(
                        n=result['migrated']),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer == QMessageBox.StandardButton.Yes:
            dropped = weather_migration.drop_migrated_tables(self.db)
            report_success(self.tr('Removed {n} old weather table(s).').format(n=dropped))
            if self.populate is not None:
                self.populate.update_table_list()

    def journal_field_specs(self, operation):
        """The Add-data form's ``field_provider``: this farm's configured
        journal fields for ``operation``, as widget-level FieldSpecs.

        Returns None on any failure so the form falls back to its static
        OPERATIONS list - a farm that can't reach the journal-field table
        should still be able to record a spraying the way it always could.
        """
        if self.db is None or operation not in jf.MANUAL_TABLES:
            return None
        try:
            fields = jf.get_fields(self.db, operation)
        except Exception as e:
            self._log_exception('Failed to read journal fields', e)
            return None
        # History is a convenience, so a failure to read it must not cost
        # the user the form itself - they still get every field, just
        # without the shortcut.
        try:
            history = jf.recent_values(self.db, operation, fields)
        except Exception as e:
            self._log_exception('Failed to read previous journal entries', e)
            history = {}
        return [FieldSpec(f.translated_label(), f.key, f.unit, f.field_type,
                          f.choices, f.required, history.get(f.key, ()))
                for f in fields]

    def _journal_fields_for_save(self, cfg):
        """The JournalField list the save should write, mirroring whatever
        journal_field_specs handed the form.

        Same fallback, for the same reason: if the configuration can't be
        read, the operation's original fixed field list still saves exactly
        the columns it always did.
        """
        operation = cfg['op']
        if self.db is not None and operation in jf.MANUAL_TABLES:
            try:
                fields = jf.get_fields(self.db, operation)
                if fields:
                    return fields
            except Exception as e:
                self._log_exception('Failed to read journal fields', e)
        return [jf.JournalField(operation=operation, key=key, label=label, unit=unit)
                for label, key, unit in cfg['fields']]

    def open_journal_settings(self, operation=None):
        """Opens the journal-field editor (the ⚙ button on the Add-data
        form)."""
        if self.db is None:
            report_warning(self.tr('You must connect to a farm first'))
            return
        dialog = JournalFieldsDialog(
            self.db, operation or 'spray', self.dock_widget)
        dialog.exec()
        # The dialog is where the farm's country is set, and the country
        # decides whether the Hjälpredan button belongs on this farm at
        # all - so the actions are rebuilt before the form is.
        self._set_journal_field_actions()

    def _autofill_add_data_form(self, operation, field_name):
        """Fills in the journal values that follow from the selected field
        (place of application, treated area) and from the farm settings
        (operator) - see journal_fields.autofill_values for why these are
        derived rather than typed.

        Only empty inputs are touched (AddDataForm.set_value), so this can
        run on every field change without ever undoing the user's typing.
        """
        if self.db is None or operation not in jf.MANUAL_TABLES:
            return
        if not field_name or is_placeholder(field_name):
            return
        try:
            values = jf.autofill_values(self.db, operation, field_name)
        except Exception as e:
            self._log_exception('Failed to derive journal values', e)
            return
        for key, value in values.items():
            self.add_data_form.set_value(key, value)

    def _set_journal_field_actions(self):
        """Puts the Hjälpredan button beside the adapted buffer distance -
        but only on a farm the Hjälpredan actually governs.

        It is Swedish law, and it answers with an edition and a page
        reference, which reads as authoritative wherever it is shown. On a
        farm outside Sweden that authority would be misplaced, and a
        confident wrong distance in a journal is worse than an empty box:
        the empty box is visibly the grower's to fill in.

        Re-read on every connection rather than cached, because the farm's
        country is a setting the user can change (see
        journal_fields.farm_country) and the button has to follow it.
        """
        form = getattr(self, 'add_data_form', None)
        if form is None:
            return
        try:
            country = jf.farm_country(self.db) if self.db is not None else ''
        except Exception as e:
            self._log_exception('Failed to read the farm country', e)
            country = ''
        actions = {}
        if hjalpredan.applies_in(country):
            actions['adapted_buffer_m'] = (self.tr('Hjälpredan…'),
                                           self.compute_adapted_buffer)
        if country and country in self._pesticide_countries():
            actions['variety'] = (self.tr('Find product…'),
                                  self.search_pesticide)
        form.field_actions = actions

    def _warn_about_conditions(self, values):
        """Says so when a spraying being saved is outside every approved use
        of its product - and saves it anyway.

        The comparison is the API's (``pesticide_conditions.check_entry``),
        called here rather than copied, so this plugin and the phone app
        give an inspector the same answer. It warns only when the dose or
        the growth stage is outside *every* approved use the decision
        lists; which row applies depends on the crop, and neither side
        guesses that. The message quotes both the entry and the maximum,
        because the journal's dose column carries no unit and the operator
        has to be able to see which of the two numbers is in the unit they
        meant.

        Never blocks. A journal records what was actually sprayed, and
        neither a weekly register export nor a PDF is a good enough reason
        to stop somebody recording it. Silent on a server that cannot be
        reached: the entry the user is saving is not the thing that went
        wrong.
        """
        number = (values.get('reg_number') or '').strip()
        if not number:
            return
        try:
            result = pesticides.PesticideClient(
                timeout=pesticides.CHECK_TIMEOUT_S).check(
                    number, rate=values.get('rate'), bbch=values.get('bbch'))
        except pesticides.PesticideUnavailable as e:
            gdf_log.info(f'Conditions of use not checked: {e}')
            return
        for line in pesticides.warning_lines(result, self._journal_language()):
            report_warning(line)

    def _pesticide_countries(self):
        """Which countries the product register has actually been imported
        for.

        Asked of the server rather than assumed: the API knows how to read
        a Swedish export long before anyone has uploaded one, and a search
        button that can only ever return nothing is worse than no button.
        Read once per connection - the register changes when someone runs
        an import, not while the plugin is open.
        """
        if getattr(self, '_pesticide_countries_cache', None) is None:
            try:
                self._pesticide_countries_cache = pesticides.supported_countries(
                    pesticides.PesticideClient().options())
            except pesticides.PesticideUnavailable as e:
                # No button rather than a broken one, and no message: the
                # user did not ask for anything yet.
                gdf_log.info(f'Product register unavailable: {e}')
                self._pesticide_countries_cache = set()
        return self._pesticide_countries_cache

    def search_pesticide(self):
        """Opens the product search and fills the product name and its
        registration number together.

        Both, because they identify the same thing and only one of them is
        printed in big letters on the can. Filling one and leaving the
        other to be typed is how a journal ends up with a name that does
        not match its number.
        """
        form = self.add_data_form
        values = form.values()
        dialog = PesticideSearchDialog(
            country=jf.farm_country(self.db),
            purpose=values.get('purpose') or '',
            language=self._journal_language(),
            parent=self.dock_widget)
        if not dialog.exec() or dialog.selected is None:
            return
        product = dialog.selected
        form.set_value('variety', product.get('name'), only_if_empty=False)
        form.set_value('reg_number', product.get('registration_number'),
                       only_if_empty=False)
        # The purpose only when the register is unambiguous about it and
        # the form has not already been answered: a product approved for
        # two purposes says nothing about which one this spraying was for,
        # and an unasked answer in a journal that has to be defensible is
        # worse than a blank one. only_if_empty does the second half.
        form.set_value('purpose', pesticides.sole_purpose(product))
        report_success(self._product_summary(product))

    @staticmethod
    def _journal_language():
        """'sv' where the register offers Swedish, else English. The
        disclosure text is the authority's own wording and is worth
        showing in the language it was written in."""
        locale = QSettings().value('locale/userLocale') or ''
        return 'sv' if str(locale).startswith('sv') else 'en'

    def _product_summary(self, product):
        """What was filled in, and whether it may still be sprayed."""
        parts = [self.tr('{name} ({number})').format(
            name=product.get('name'), number=product.get('registration_number'))]
        validity = pesticides.validity(product)
        if validity:
            parts.append(self.tr(validity))
        if not product.get('usable', True):
            # Worth saying out loud rather than leaving to a grey line in a
            # dialog that has already closed.
            parts.append(self.tr('This product may no longer be used.'))
        return ' - '.join(part for part in parts if part)

    def _journal_value_changed(self, key, value):
        """One journal field filling in another.

        Only the buffer-zone pair so far: which object lies downwind
        fixes the minimum distance in law (NFS 2015:2), so once the user
        has named it there is nothing left to decide. Fills only an empty
        box, like every other derived value here - a distance the user
        typed is theirs.
        """
        if key != 'fixed_buffer_object':
            return
        distance = jf.fixed_buffer_distance(value)
        if distance is not None:
            self.add_data_form.set_value('fixed_buffer_m', str(distance))

    def compute_adapted_buffer(self):
        """Looks the adapted buffer distance up in the Hjälpredan and fills
        it in, from what the journal has already recorded.

        Reports what governed the answer rather than just writing a
        number: the tables can give a shorter distance than NFS 2015:2
        allows next to water, in which case the fixed distance wins, and
        an operator has every right to know which rule produced the
        figure now in their journal.
        """
        form = self.add_data_form
        values = form.values()
        variant = hjalpredan.variant_for(values)
        prepared = hjalpredan.from_journal_values(values)
        missing = hjalpredan.missing_inputs(prepared, variant)
        if missing:
            report_warning(self.tr(
                'The Hjälpredan needs these first: {}').format(
                    ', '.join(self.tr(label) for label in missing)))
            return
        client = hjalpredan.HjalpredanClient()
        try:
            if variant == 'orchard':
                reading = client.orchard_sprayer(**prepared)
            else:
                reading = client.boom_sprayer(**prepared)
        except hjalpredan.HjalpredanError as e:
            report_warning(str(e))
            return
        except hjalpredan.HjalpredanUnavailable as e:
            # Never fatal: the distance is a field the user can fill in
            # themselves, and a journal entry must not be blocked by a
            # server being unreachable.
            report_info(str(e))
            return
        form.set_value('adapted_buffer_m', str(reading.get('distance_m')),
                       only_if_empty=False)
        report_success(self._reading_summary(reading))

    def _reading_summary(self, reading):
        """One line saying what the Hjälpredan answered and why.

        The 'why' is the point. A reading can come from the tables or from
        the NFS 2015:2 minimum overriding them, it can have been read at a
        tabulated step next to the one measured, and it is measured to
        different things in the two cases - none of which the bare number
        in the journal would show.
        """
        parts = [self.tr('Adapted buffer zone: {} m').format(reading.get('label'))]
        if reading.get('governed_by') == hjalpredan.GOVERNED_BY_FIXED:
            obj = reading.get('nearest_object')
            parts.append(self.tr('set by the fixed distance to {}').format(
                self.tr(hjalpredan.OBJECT_LABELS.get(obj, obj))))
        else:
            parts.append(self._column_read(reading))
        if reading.get('measured'):
            parts.append(self.tr('measured {}').format(reading['measured']))
        if reading.get('rounded'):
            parts.append(self.tr('rounded to the tabulated {}').format(
                ', '.join(reading['rounded'])))
        parts.append(str(reading.get('edition', '')))
        # The booklet's own caveats - most importantly that a
        # drift-reduction reading still depends on the equipment's approval
        # conditions being met - are too long for the message bar but must
        # not be lost.
        for note in reading.get('notes', []):
            gdf_log.info(f'Hjälpredan: {note}')
        return ' - '.join(part for part in parts if part)

    def _column_read(self, reading):
        """Which of the two column groups the answer came from.

        Worth saying: the journal may hold both a spray quality and a
        drift-reduction class, only one of them can be read (see
        hjalpredan_client._resolve_boom_columns), and the two give
        different distances.
        """
        used = reading.get('table_inputs', {})
        if used.get('drift_reduction_percent') is not None:
            return self.tr('read from the {}% drift-reduction column at {} cm').format(
                used['drift_reduction_percent'], used.get('boom_height_cm'))
        if used.get('spray_quality'):
            return self.tr('read from the {} spray-quality column').format(
                used['spray_quality'])
        return ''

    def save_add_data(self):
        """Generic, config-driven manual save for the shared Add-data form.

        Reads the open operation's journal fields + the form values (keyed
        by field key) and builds the same INSERT the old per-operation
        handlers did, with two additions: fields the user configured that
        aren't real columns go to the row's jsonb ``extra`` column, and any
        field the journal marks required has to be filled in first (see
        support_scripts/journal_fields.py).
        """
        form = self.add_data_form
        cfg = form.config
        if cfg is None:
            return
        if cfg.get('custom_save') == 'other':
            self._save_other_from_form()
            return
        if cfg.get('special'):
            report_info(self.tr(
                'This operation is not yet available in the new Add data form.'))
            return
        v = form.values()
        if not v['field'] or is_placeholder(v['field']):
            report_warning(self.tr('In order to save the data you must select a field'))
            return
        if cfg['needs_crop'] and (not v.get('crop') or is_placeholder(v['crop'])):
            report_warning(self.tr('In order to save the data you must select a crop'))
            return
        if cfg['table'] == 'ferti.manual':
            ensure_ferti_nutrient_column(self.db)
        fields = self._journal_fields_for_save(cfg)
        missing = jf.missing_required(fields, v)
        if missing:
            report_warning(self.tr('These journal fields are required: {}').format(
                ', '.join(missing)))
            return
        if cfg['table'] == 'spray.manual':
            # Advisory only - see the method. The save goes ahead below
            # whatever it says.
            self._warn_about_conditions(v)
        column_values, extra = jf.split_values(fields, v)
        cols = (['field'] + (['crop'] if cfg['needs_crop'] else []) + ['date_']
                + list(column_values) + ['other'])
        params = ([v['field']] + ([v['crop']] if cfg['needs_crop'] else []) + [v['date']]
                  + list(column_values.values()) + [v['other']])
        if extra:
            jf.ensure_extra_column(self.db, cfg['table'])
            cols.append('extra')
            params.append(jf.json_param(extra))
        if cfg.get('table_none'):
            cols.append('table_')
            params.append('None')
        # cfg['table'] is schema-qualified (e.g. "plant.manual"); compose the
        # table and column identifiers safely and keep values parameterized.
        table_id = pgsql.SQL('.').join(
            pgsql.Identifier(part) for part in cfg['table'].split('.'))
        sql = pgsql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
            table_id,
            pgsql.SQL(', ').join(pgsql.Identifier(c) for c in cols),
            pgsql.SQL(', ').join(pgsql.Placeholder() for _ in params))
        try:
            self.db.execute_sql(sql, params=tuple(params))
            report_success(self.tr('The data was stored correctly'))
            form.clear()
            # ...and rebuild, so what was just entered joins the history
            # lists straight away - the second spraying of the day should be
            # able to pick the operator off the list the first one created.
            form.refresh_fields()
        except Exception as e:
            report_error(self.tr('Following error occurred: {}').format(e),
                         detail=str(e))

    def import_add_data(self, key):
        """Generic, config-driven file import for the shared Add-data form.

        Opens the same importer dialog the old per-operation handlers used,
        dispatched on the file type's stable ``key`` (from the clicked button).
        """
        form = self.add_data_form
        cfg = form.config
        if cfg is None or cfg.get('special'):
            return
        if key == 'db':
            report_info(self.tr(
                'Support for databasefiles are not implemented 100% yet'))
            return
        columns = [self.tr(c) for c in cfg.get('import_columns', [])]
        schema = cfg.get('schema')
        if key == 'text':
            InputTextHandler(self, schema, columns=columns).run()
        elif key == 'iso':
            Iso11783(self, schema).run()
        elif key == 'shp':
            InputShpHandler(self, cfg.get('shp_schema', schema), columns).run()
        elif key == 'raster':
            ImportRaster(self, form.dateWhen, form.cbField, schema).run()

    def handle_add_data_action(self, op):
        """Card-click actions for operations without a manual form."""
        if op == 'irrigation':
            self.import_irrigation()
        elif op == 'weather':
            self.weather_data.open_dialog()

    def _save_other_from_form(self):
        """Custom save for the 'Other' operation (dynamic per-operation table),
        reading the shared Add-data form. Ports the old SaveOther logic."""
        from psycopg2 import sql as pgsql
        from .support_scripts.__init__ import check_text
        form = self.add_data_form
        v = form.values()
        field = v['field']
        if not field or is_placeholder(field):
            report_warning(self.tr('In order to save the data you must select a field'))
            return
        crop = v.get('crop')
        if is_placeholder(crop):
            crop = None
        date_ = v['date']
        select_parts = [pgsql.SQL("%s AS field"), pgsql.SQL("%s AS crop"),
                        pgsql.SQL("%s AS date_")]
        params = [field, crop, date_]
        for opt_key, unit_key, val_key in [('opt1', 'unit1', 'val1'),
                                           ('opt2', 'unit2', 'val2'),
                                           ('opt3', 'unit3', 'val3'),
                                           ('opt4', 'unit4', 'val4')]:
            option = check_text(v.get(opt_key) or '')
            if option == '':
                continue
            unit = check_text(v.get(unit_key) or '')
            if unit == '':
                unit = 'Null'
            value = check_text(v.get(val_key) or '')
            if value == '':
                continue
            select_parts.append(pgsql.SQL("%s AS {alias}").format(
                alias=pgsql.Identifier(f"{option}_{unit}")))
            params.append(value)
        select_parts.append(pgsql.SQL("%s AS other"))
        params.append(v.get('other'))
        name = v.get('other_name') or ''
        tbl = f"{check_text(name)}_{check_text(date_)}_{field}"
        exists = self.db.execute_and_return(
            "SELECT EXISTS ("
            " SELECT 1 FROM information_schema.tables"
            " WHERE table_schema = 'other' AND table_name = %s)",
            params=(tbl,))[0][0]
        if exists:
            report_warning(self.tr(
                'That operation, at that field on that day is already stored'))
            return
        query = pgsql.SQL("SELECT {cols} INTO other.{tbl}").format(
            cols=pgsql.SQL(", ").join(select_parts), tbl=pgsql.Identifier(tbl))
        try:
            self.db.execute_sql(query, params=tuple(params))
            report_success(self.tr('The data was stored correctly'))
            form.clear()
        except Exception as e:
            report_error(self.tr('Following error occurred: {}').format(e),
                         detail=str(e))

    def create_guide(self: Self) -> None:
        """(Re)create and wire the guide-file controller. The wizard is embedded
        as the 'Guide file' sidebar tab (set up in set_buttons); this is kept
        for API/test compatibility and refreshes self.guide with the current
        field list."""
        self.guide = CreateGuideFile(self)
        self.guide.setup()

    def run(self: Self, test_mode: bool=False) -> None:
        """Run method that loads and starts the plugin"""
        # Ensure GUI items are initialized (useful when calling `run()` directly)
        if not getattr(self, 'gui_initialized', False):
            try:
                self.initGui()
            except Exception:  # nosec B110
                # best-effort: if initGui fails (e.g., headless tests), continue
                pass
        icon_path = ':/plugins/GeoDataFarm/img/icon.png'
        if not self.pluginIsActive:
            self.pluginIsActive = True

            #print "** STARTING GeoDataFarm"

            # dock_widget may not exist if:
            #    first run of plugin
            #    removed on close (see self.onClosePlugin method)
            if self.dock_widget is None:
                # Create the dock_widget (after translation) and keep reference
                self.dock_widget = GeoDataFarmDockWidget()

                # From now on, plugin messages show in the dock's own
                # message bar instead of the main QGIS window's - see
                # notifier.MessageBarNotifier.set_dock_message_bar.
                self.notifier.set_dock_message_bar(self.dock_widget.message_bar)

                # Set the parent_gdf reference for GenerateTaskDataWidget
                if hasattr(self.dock_widget, 'generate_taskdata_widget'):
                    self.dock_widget.generate_taskdata_widget.parent_gdf = self

                # Set the parent_gdf reference for GenerateIsoxmlController
                if hasattr(self.dock_widget, 'generate_isoxml_controller'):
                    self.dock_widget.generate_isoxml_controller.parent_gdf = self

                img = QImage(icon_path)
                
                if hasattr(QtCore.Qt, "AspectRatioMode"):  # Qt6+
                    KeepAspectRatio = QtCore.Qt.AspectRatioMode.KeepAspectRatio
                    SmoothTransformation = QtCore.Qt.TransformationMode.SmoothTransformation
                else:  # Qt5
                    KeepAspectRatio = getattr(QtCore.Qt, 'KeepAspectRatio')
                    SmoothTransformation = getattr(QtCore.Qt,
                                                   'SmoothTransformation')

                # Now your original line, compatible with both:
                pimg = QPixmap.fromImage(img).scaled(91, 91, KeepAspectRatio, SmoothTransformation)

                self.dock_widget.LIcon.setPixmap(pimg)
            if self.get_database_connection():
                self.set_buttons()
            # Setup the Generate ISO XMLs tab (buttons, tables)
            # Removed: _setup_generate_isoxml_tab() - now using promoted widget in UI
            self.dock_widget.PBAddNewFarm.clicked.connect(self.clicked_create_farm)
            self.dock_widget.PBConnect2Farm.clicked.connect(self.connect_to_farm)
            try:
                self.reload_range()
            except Exception:  # nosec B110
                pass
            self.dock_widget.mMapLayerComboBox.currentIndexChanged.connect(self.reload_range)
            # show the dock_widget
            # connect to provide cleanup on closing of dock_widget
            self.dock_widget.closingPlugin.connect(self.onClosePlugin)
            #self.iface.addDockWidget(Qt.RightDockWidgetArea, self.dock_widget)
            self.dock_widget.show()
